"""Ask the resident when to revisit a particular, already settled, unfinished task."""

from __future__ import annotations

import json

from .app_entry.wire import parse_compact_reply
from .llm_trace import LLMQueryTrace, LLMRunInterrupted, TraceWriteError


LEGACY_RETRY_REVIEW_VERSION = "retry_review_v1"
RETRY_REVIEW_VERSION = "retry_review_v2"
OPTIONAL_RETRY_REVIEW_VERSION = "retry_review_v3_optional"
OPTIONAL_RETRY_REVIEW_V4 = "retry_review_v4_optional"
PERSISTENT_RETRY_REVIEW_VERSION = "retry_review_v5_persistent"
OPTIONAL_RETRY_REVIEW_VERSIONS = frozenset({
    OPTIONAL_RETRY_REVIEW_VERSION, OPTIONAL_RETRY_REVIEW_V4, PERSISTENT_RETRY_REVIEW_VERSION,
})
RETRY_REVIEW_VERSIONS = frozenset({LEGACY_RETRY_REVIEW_VERSION, RETRY_REVIEW_VERSION}) | OPTIONAL_RETRY_REVIEW_VERSIONS
_SITUATION = (
    "你是刚刚遇到这次办事经历的居民。根据自己此刻的情况、办理结果、"
    "已经为这件事作过多少次决定和操作、事情是否有已知截止时间，"
)
_SYSTEM = _SITUATION + (
    "决定哪一天几点再考虑这件事。届时仍可重新选择办不办。"
    "从 earliest 至 latest 之间任选一个整点，含两端；可以很快再看，也可以隔久一点。"
    "day 从第1天计，hour 用0至23的整数。不要编造截止时间或外部提醒。"
    "只输出一个完整 JSON 对象，以左花括号开头、右花括号结尾。"
    "对象有两个字段，review_day 填选定的日期数字，review_hour 填选定的整点数字，均为整数。"
)
_OPTIONAL_SYSTEM = _SITUATION + (
    "决定要不要为这件事设一个提醒。你可以选个整点再考虑，届时仍可重新选择办不办；也可以先不设提醒。"
    "不设提醒会把这一项未办完的事情从待提醒事项里移开，其他事项仍可办理。"
    "如果想设提醒，从 earliest 至 latest 之间任选一个整点，含两端。day 从第1天计，hour 用0至23的整数。"
    "不要编造截止时间或外部提醒。只输出一个完整 JSON 对象。"
    '设提醒时填写两个整数 review_day 和 review_hour；不设提醒时只填 {"reminder":"none"}。'
)

_PERSISTENT_SYSTEM = (
    "你刚刚为当前事项做了决定。现在决定接下来如何安排这件未办完的事。"
    "可以约一个时间再看，先保留待办且不设提醒，或明确放弃这件事。"
    "若知道什么时候会有新情况，可参考 known_future_events；它为空表示目前没有已知变动。"
    "家人是否会出现、服务会不会恢复，只能使用已提供的事实。之前得到过帮助只描述当时。"
    "如果想自己在某个时间再试，也可以约自己的时间，包括一小时后。"
    "设提醒时，简短写下到时想做或弄清楚的下一步。只描述自己的意图。"
    "你之后可以在遇到相关事情时自己找回保留的待办。明确放弃后这项任务结束。"
    "只输出一个完整JSON对象。设提醒填 review_day、review_hour、next_step 三个字段，"
    "时间从 earliest 到 latest，含两端，day 从1计、hour 为0至23的整数。"
    '保留待办且不设提醒写 {"reminder":"none"}，明确放弃写 {"reminder":"drop"}。'
)


def _clock(sim_hour: int) -> dict:
    day, hour = divmod(sim_hour, 24)
    return {"day": day + 1, "hour": hour}


def retry_review_dialog(packet: dict, *, version: str = RETRY_REVIEW_VERSION) -> list[dict]:
    """Render the actual call for an observed episode, including archived packet replays."""
    if version not in RETRY_REVIEW_VERSIONS:
        raise ValueError(f"Unsupported retry review version: {version}")
    system = _OPTIONAL_SYSTEM if version in OPTIONAL_RETRY_REVIEW_VERSIONS else _SYSTEM
    if version == PERSISTENT_RETRY_REVIEW_VERSION:
        system = _PERSISTENT_SYSTEM
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps({**packet, "schema_version": version}, ensure_ascii=False)},
    ]


def parse_review_time(raw, earliest: int, latest: int, *, version: str = RETRY_REVIEW_VERSION) -> tuple[dict, int | None] | None:
    """Return the stated time or explicit opt-out. Invalid replies have no parsed payload."""
    if version not in RETRY_REVIEW_VERSIONS:
        raise ValueError(f"Unsupported retry review version: {version}")
    if not isinstance(raw, str):
        return None
    content = raw.strip()
    # GLM can prepend a dangling quote and colon to an otherwise complete object.
    if version != LEGACY_RETRY_REVIEW_VERSION and content.startswith('":'):
        content = content[2:].lstrip()
        if not content.startswith("{"):
            return None
    payload = parse_compact_reply(content)
    if payload is None:
        return None
    if version in OPTIONAL_RETRY_REVIEW_VERSIONS and payload == {"reminder": "none"}:
        return payload, None
    time = payload
    if version == PERSISTENT_RETRY_REVIEW_VERSION:
        if payload == {"reminder": "drop"}:
            return payload, None
        step = payload.get("next_step")
        if not isinstance(step, str) or not 1 <= len(step.strip()) <= 160:
            return None
        time = {k: v for k,v in payload.items() if k != "next_step"}
    if version in (OPTIONAL_RETRY_REVIEW_V4, PERSISTENT_RETRY_REVIEW_VERSION) and time.keys() == {"reminder"}:
        time = time["reminder"]
        if not isinstance(time, dict):
            return None
        if time.keys() == {"day", "hour"}:
            time = {"review_day": time["day"], "review_hour": time["hour"]}
    if time.keys() != {"review_day", "review_hour"}:
        return None
    day, hour = time["review_day"], time["review_hour"]
    if type(day) is not int or type(hour) is not int or day < 1 or not 0 <= hour < 24:
        return None
    sim_hour = (day - 1) * 24 + hour
    return (payload, sim_hour) if earliest <= sim_hour <= latest else None


def persistent_review_context(goal, episode, prior_goal, now):
    """Only use scheduling facts that were already knowable at this decision time."""
    deadline = goal["known_deadline_sim_hour"]
    future = [{"event": "task_deadline", "at": _clock(deadline)}] if deadline is not None and deadline > now else []
    previous = None
    if prior_goal and prior_goal.get("goal_id") == goal["goal_id"]:
        appointment = prior_goal.get("next_review_at_sim_hour")
        if appointment is not None:
            previous = {"at": _clock(appointment)}
            if prior_goal.get("review_next_step"):
                previous["resident_intended_next_step"] = prior_goal["review_next_step"]
    return {"known_future_events": future, "previous_appointment": previous,
            "last_help_delivery": {"episode_id": episode["episode_id"],
                                   "status": episode.get("support_delivery_status", "unknown")}}


async def choose_retry_review(*, llm, goal: dict, episode: dict, resident: dict,
                              sim_hour: int, max_defer_hours: int, timeout: int,
                              version: str = RETRY_REVIEW_VERSION, prior_goal: dict | None = None) -> dict:
    """Use the completed decision's factual outcome. A missing answer schedules nothing."""
    if version not in RETRY_REVIEW_VERSIONS:
        raise ValueError(f"Unsupported retry review version: {version}")
    result = {"version": version, "status": "not_needed", "next_review_at_sim_hour": None}
    if goal["status"] == "completed":
        return result
    if goal["status"] != "needs_review" or goal["last_episode_ids"][-1:] != [episode["episode_id"]]:
        raise ValueError("retry review requires the goal's latest settled, unfinished episode")
    earliest = sim_hour + 1
    latest = sim_hour + max_defer_hours
    deadline = goal["known_deadline_sim_hour"]
    if deadline is not None:
        latest = min(latest, deadline)
    if earliest > latest:
        return {**result, "status": "no_future_hour"}
    if llm is None:
        return {**result, "status": "missing_llm"}
    packet = {
        "schema_version": version,
        "now": _clock(sim_hour), "earliest": _clock(earliest), "latest": _clock(latest),
        "resident": resident,
        "task": {
            "goal_id": goal["goal_id"], "task_id": goal["linked_task_id"],
            "description": goal["visible_description"], "known_deadline_sim_hour": deadline,
            "decision_count": goal["decision_index"], "operation_count": goal["operation_attempt_count"],
        },
        "outcome": {
            **{key: episode[key] for key in ("episode_id", "outcome_type", "strategy_type", "help_used")},
            "operation_started": episode["outcome_type"] != "avoid_without_attempt",
            **{key: episode[key] for key in ("requested_support_style", "support_style", "proxy_completion_level")
               if episode.get(key) is not None},
        },
    }
    if version == PERSISTENT_RETRY_REVIEW_VERSION:
        packet.update(persistent_review_context(goal, episode, prior_goal, sim_hour))
    dialog = retry_review_dialog(packet, version=version)
    trace = LLMQueryTrace("retry_review", llm)
    try:
        raw = await trace.request("initial", 1, dialog=dialog, temperature=0.2,
                                  max_tokens=180 if version == PERSISTENT_RETRY_REVIEW_VERSION else 80,
                                  timeout=timeout, retries=1)
    except (LLMRunInterrupted, TraceWriteError):
        raise
    except Exception:
        return {**result, "status": "request_error"}
    choice = parse_review_time(raw, earliest, latest, version=version)
    if choice is None:
        trace.parsed("invalid_response")
        return {**result, "status": "invalid_response"}
    payload, next_hour = choice
    trace.parsed("ok", payload)
    if next_hour is None:
        return {**result, "status": "dropped" if payload.get("reminder") == "drop" else "no_reminder"}
    scheduled = {**result, "status": "scheduled", "next_review_at_sim_hour": next_hour}
    if version == PERSISTENT_RETRY_REVIEW_VERSION:
        scheduled["next_step"] = payload["next_step"].strip()
    return scheduled
