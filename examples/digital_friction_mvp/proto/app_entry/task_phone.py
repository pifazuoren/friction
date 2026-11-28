"""Resolve ordinary phone use after the resident leaves an actionable task unhandled."""
from collections import Counter
import json

from ..llm_trace import LLMQueryTrace, LLMRunInterrupted, TraceWriteError, trace_record
from .candidate import build_rollout_app_context_candidates
from .phone_policy import replay_activity_counts
from .planner import HourlyIntentionPlanError
from .types import ACTIONABLE_APP_CONTEXTS
from .wire import parse_compact_reply


def decode_ordinary_activity(raw: dict, body: dict) -> dict[str, int]:
    if not isinstance(raw, dict) or set(raw) != {"action", "additional_apps", "reason"}:
        raise ValueError("expected action, additional_apps and reason")
    if not isinstance(raw["reason"], str) or not 1 <= len(raw["reason"].strip()) <= 240:
        raise ValueError("state one reason in 1..240 characters")
    token, extra = raw["action"], raw["additional_apps"]
    if token not in body["actions"] or not isinstance(extra, list):
        raise ValueError("select a listed action and give a list of additional openings")
    if token == "leave_phone" and not extra:
        return {}
    if not isinstance(token, str) or not token.startswith("open:"):
        raise ValueError("using the phone requires a supported channel")
    openings = [token.removeprefix("open:"), *extra]
    if len(openings) > body["exposure_cap"] or any(
        not isinstance(c, str) or c not in body["channels"] or c not in ACTIONABLE_APP_CONTEXTS for c in openings
    ):
        raise ValueError("unsupported category or too many openings")
    return dict(Counter(openings))


def _phone_observation(packet, channels):
    habit = packet["day1_3_habit"]
    recent = [
        {"day": r.get("talkingdata_day"), "hour": r.get("hour"), "active": r.get("active"),
         "app_context_counts": {c: n for c, n in r.get("app_context_counts", {}).items() if c in channels}}
        for r in packet.get("recent_simulated_bundles", [])
    ]
    return {
        "hour": packet["hour"], "profile": packet["stable_profile"], "recent_simulated_activity": recent,
        "same_hour_active": habit["same_hour_active"],
        "same_hour_context_counts": {c: n for c, n in habit["same_hour_context_counts"].items() if c in channels},
        "overall_context_counts": {c: n for c, n in habit["overall_context_counts"].items() if c in channels},
    }


async def resolve_after_task(*, plan, packet, habit_memory, top_k, exposure_cap, llm, timeout, retries):
    intent = plan.intent
    handled = intent["kind"] in {"engage_goal", "continue_goal"}
    habit = packet["day1_3_habit"]
    if any(type(d) is not int or not 1 <= d <= 3 for d in habit.get("replay_days", [])):
        raise ValueError("ordinary activity may only use days 1–3 as its reference")
    counts = replay_activity_counts(habit.get("same_hour_active"))
    seen, active = counts if counts else (None, None)
    r = dict(policy="separate", task_intent=dict(intent), seen=seen, active_days=active,
             phone_choice=None, app_context_counts=dict(plan.app_context_counts), reason="", actual_requests=0, repair_requests=0)
    if handled:
        r.update(status="task_handled", source="task_action", phone_choice="use_phone", reason=plan.reasoning)
    else:
        majority = None if counts is None or 2 * active == seen else 2 * active > seen
        r["source"] = "llm_without_majority" if majority is None else "same_hour_majority"
        if majority is False:
            r.update(status="ordinary_idle", phone_choice="leave_phone",
                     reason=f"前三天同一钟点有记录的 {seen} 天中，{active} 天有 App 活动。")
        else:
            channels = sorted(build_rollout_app_context_candidates(
                habit_memory=habit_memory, hour=packet["hour"], top_k=top_k,
                allow_empty=True, actionable_only=True,
            ))
            actions = [f"open:{c}" for c in channels]
            if majority is None:
                actions.append("leave_phone")
                if not channels:
                    actions.append("use_phone")
            body = dict(schema_version="ordinary_activity_after_task_v1", actions=actions, channels=channels,
                        exposure_cap=exposure_cap, observation=_phone_observation(packet, channels))
            r["candidate_channels"] = channels
            instruction = (
                "根据你本人前三天同一钟点的活动记录，这一小时安排了普通手机活动。选你会先打开的一个可用频道。"
                if majority else "这小时没有明确的同钟点习惯。自己决定是否做普通手机活动。若暂时不用，选 leave_phone。"
            )
            system = (
                instruction + "想用手机时选择 open: 开头的一项。若没有频道可选但仍想用手机，选 use_phone。"
                "最近几小时是模拟过的背景，过去用过某个 App 本身不表示现在有新需要。"
                "只给 JSON：action、additional_apps（额外打开的频道列表，没有就填 []）、reason（一句自己的理由）。"
            )
            trace = LLMQueryTrace("task_phone_activity", llm)
            received = False
            try:
                if not actions:
                    raise ValueError("ordinary use selected by history but no supported category is available")
                r["actual_requests"] = 1
                raw = await trace.request("initial", 1, dialog=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": "Return one JSON object only.\n" + json.dumps(body, ensure_ascii=False)},
                ], temperature=0.1, timeout=timeout, retries=retries, max_tokens=220)
                received = True
                reply = parse_compact_reply(raw)
                activity = decode_ordinary_activity(reply, body)
            except (LLMRunInterrupted, TraceWriteError):
                raise
            except Exception as exc:
                error = str(exc) if isinstance(exc, ValueError) and (
                    not r["actual_requests"] or received
                ) else type(exc).__name__
                r.update(status="technical_failure", reason=error,
                         phone_choice="use_phone" if majority is True else None)
                if received:
                    trace.parsed("technical_failure")
                trace_record("resolution", module="task_phone", resolution=r)
                raise HourlyIntentionPlanError("ordinary activity failed after valid task decision", {
                    **plan.audit, "technical_failure": True, "validated_task_intent": dict(intent),
                    "rejection_reason": error, "task_phone_resolution": r,
                }) from exc
            trace.parsed("ok", reply)
            r.update(status="ordinary_active" if activity else "ordinary_idle",
                     phone_choice="use_phone" if activity else "leave_phone",
                     app_context_counts=activity, reason=reply["reason"])
            plan.active = bool(activity)
            plan.app_context_counts = activity
            plan.active_event_app_exposures = sum(activity.values())
            plan.audit["accepted_opened_channel"] = reply["action"].removeprefix("open:") if activity else None

    trace_record("resolution", module="task_phone", resolution=r)
    return r
