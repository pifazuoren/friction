"""Offer an online follow-up booking and one independently varied past event in a restored hour."""
from contextlib import contextmanager
from copy import deepcopy
import json
import os
from pathlib import Path
from unittest.mock import patch

from frozen_login_experience import BASELINE_KEYS, _fingerprint, _with_episode
from frozen_login_value_world import _read, _restore_hour
from proto.app_entry.task_templates import _build_task_from_template
from proto.hourly_intention import IntentionLedger, opportunity_id_for_task
from proto.memory.packet import compact_recent_episodes
from run_frozen_phone_policy import manifest_and_certificate
from run_habit_execution_probe import write_json

CASES = ("P01-D4-09", "P02-D4-09", "P03-D4-09")
EXPERIENCES = ("self_success", "self_failure", "guided_success")
FAMILY = "service_application_submission"
CHANNEL = "health_service_context"
DESCRIPTION = ("您计划下周回门诊复诊，这次还没有预约。医院手机服务现在可以选复诊时段并提交预约申请，"
               "提交成功会收到确认。您可以自己办、请家人协助，或稍后再决定。")
SCOPE = "这条上次经历单独记录，其他历史统计和反思不包含它。"
_FACTS = {
    "self_success": "本人自己选时段、点提交，页面确认预约成功。",
    "self_failure": "本人自己选时段、点提交，页面提示提交失败。",
    "guided_success": "家人口头说明步骤，本人自己选时段、点提交，页面确认预约成功。",
}


def booking_task(resident_id, env):
    task = _build_task_from_template(normalized_mode="clinic_followup", mapped_task_family=FAMILY,
                                     agent_id=resident_id, day=3, tick_seconds=32401, env=env)
    task.visible_description = DESCRIPTION
    return task


def selected(frozen):
    """The independently checked original resident hours reference a single pre-dispatch world."""
    from proto.world_checkpoint import _digest

    manifest = manifest_and_certificate(frozen)
    source, other = [next(c for c in manifest["cases"] if c["id"] == name) for name in CASES[:2]]
    if (source["snapshot"], source["state_sha256"]) != (other["snapshot"], other["state_sha256"]):
        raise ValueError("The two certified residents do not share their 09:00 world")
    record = _read(frozen / source["snapshot"])
    residents = {a["id"] for a in record["data"]["actors"] if a["role"] == "DigitalHelplessnessAgent"}
    if record["sha256"] != source["state_sha256"] or _digest(record["data"]) != record["sha256"] or residents != {1, 2, 3}:
        raise ValueError("Expected the original whole-world snapshot with all three residents")
    cases = {}
    for resident_id, name in enumerate(CASES, 1):
        task_id = booking_task(resident_id, {}).task_id
        cases[name] = dict(id=name, agent_id=resident_id, day=4, hour=9, snapshot=source["snapshot"],
                           state_sha256=source["state_sha256"], restore_case_id=source["id"],
                           task_id=task_id, opportunity_id=opportunity_id_for_task(task_id))
    return cases


def prior_episode(case, experience):
    """Yesterday's matter has ended in all arms and cannot supply today's booking."""
    if experience not in EXPERIENCES or (case["day"], case["hour"]) != (4, 9):
        raise ValueError("Unexpected booking experience or clock")
    task_id = f"earlier_clinic_booking_p{case['agent_id']:02d}"
    # The late D3 memory follows the last original hourly event. Only its factual outcome and
    # the family member's actual involvement vary. Nobody inherits a confirmation for today.
    tick = 23 * 3600 + 5 * 60
    guided = experience == "guided_success"
    strategy = "seek_help_then_attempt" if guided else "attempt_self"
    result = dict(episode_id=f"{task_id}@2/{tick}", task_id=task_id, day=2, tick_seconds=tick, hour=23,
                  task_family=FAMILY, requested_strategy_type=strategy, strategy_type=strategy,
                  outcome_type={"self_success": "success_self", "self_failure": "failure_after_attempt",
                                "guided_success": "success_with_help"}[experience], help_used=guided,
                  support_delivery_status="delivered" if guided else "not_requested",
                  completion_action="昨天在医院手机服务上办理另一项预约。" + _FACTS[experience] +
                  "上次的事项已经结束，今天的复诊需要重新预约。" + SCOPE)
    if guided:
        result.update(help_source="family")
    return result


@contextmanager
def _factual_view(case, episode):
    from proto import agent

    real_hour = agent.run_app_entry_rollout_hour
    real_packet = agent._build_task_relevant_memory_packet

    async def with_hour_memory(**kwargs):
        if (kwargs["agent_id"], kwargs["simulation_day"], kwargs["tick_seconds"] // 3600) != (
                case["agent_id"], case["day"] - 1, case["hour"]):
            raise ValueError("Booking memory is restricted to the assigned resident hour")
        return await real_hour(**{**kwargs, "recent_task_episodes": _with_episode(kwargs["recent_task_episodes"], episode)})

    def with_task_memory(**kwargs):
        if kwargs["task"].task_id != case["task_id"]:
            raise ValueError("Admitted another task during the booking comparison")
        packet = real_packet(**kwargs)
        return {**packet, "recent_task_episodes": compact_recent_episodes(_with_episode(packet["recent_task_episodes"], episode)),
                "background_history_scope": SCOPE}

    with patch.object(agent, "run_app_entry_rollout_hour", with_hour_memory), \
            patch.object(agent, "_build_task_relevant_memory_packet", with_task_memory):
        yield


async def run_clinic_case(sim, frozen, case, experience, transport, trace_dir, *, fixture_path):
    from proto.branch_replies import _identified

    source = next(r for r in sim._login_probe_manifest["cases"] if r["id"] == case["restore_case_id"])
    if any(case[k] != source[k] for k in ("snapshot", "state_sha256", "day", "hour")):
        raise ValueError("New opportunity does not use the certified predecision world")
    await _restore_hour(sim, frozen, source)
    actor = sim._id2agent[case["agent_id"]]
    if any(other.llm is not sim.llm for other in sim._id2agent.values()):
        raise ValueError("Resident and helper do not share the measurement transport")
    trace_dir = Path(trace_dir)
    if any(trace_dir.glob("*.jsonl")):
        raise FileExistsError("Expected a fresh native trace")
    trace_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    sim.llm.atext_request = transport.atext_request
    baseline = {k: await actor.status.get(k, None) for k in BASELINE_KEYS}
    ledger = IntentionLedger(baseline["proto_goal_state_json"])
    if ledger.goal or ledger.state["opportunities"] or await actor.status.get("proto_assigned_task_json", ""):
        raise ValueError("A fresh booking would displace another task")
    task = booking_task(actor.id, dict(actor.environment.environment))
    episode = prior_episode(case, experience)
    if task.task_id != case["task_id"] or episode["task_id"] in json.dumps(baseline, ensure_ascii=False):
        raise ValueError("Unexpected task identity or duplicate assigned history")
    offer = ledger.publish(task, source="clinic_booking", sim_hour=81, required_channel=CHANNEL)
    if offer["opportunity_id"] != case["opportunity_id"] or ledger.visible(81) != [offer]:
        raise ValueError("The resident cannot see exactly the new clinic booking")
    await actor.status.update("proto_goal_state_json", ledger.state)
    receipt = dict(episode=episode, episode_id=episode["episode_id"], task_id=episode["task_id"],
                   current_task_id=task.task_id, opportunity_id=offer["opportunity_id"],
                   baseline_sha256=_fingerprint(baseline), offer=offer, task_template=task.to_dict(),
                   current_hour=81, snapshot=case["snapshot"], state_sha256=case["state_sha256"])
    write_json(Path(fixture_path), receipt)
    settings = dict(PROTO_LLM_TRACE_DIR=str(trace_dir), PROTO_SCHEDULED_LOGIN_HOUR="",
                    PROTO_SCHEDULED_LOGIN_SCENARIO="original", PROTO_LOGIN_DIFFICULTY_ARM="",
                    PROTO_NEEDS_SEES_ACTIONABLE_TASKS="true")
    with patch.dict(os.environ, settings), _factual_view(case, episode):
        await sim._message_dispatch()
        await _identified(actor.run, actor.id)()


def normalize_experience(request, experience, case):
    """Validate the actual structured fact wherever repeated and mask only the assigned differences."""
    expected = prior_episode(case, experience)
    neutral = prior_episode(case, "self_success")
    occurrences = 0

    def visit(value):
        nonlocal occurrences
        if isinstance(value, dict):
            if str(value.get("episode_id", "")).startswith("earlier_clinic_booking_"):
                if value != expected:
                    raise ValueError("Previous booking in the wire message differs from the assigned facts")
                occurrences += 1
                return dict(neutral)
            return {k: visit(v) for k, v in value.items()}
        if isinstance(value, list):
            return [visit(v) for v in value]
        return value

    masked = deepcopy(request)
    for message in masked["messages"]:
        if message["role"] != "user":
            continue
        text = message["content"]
        start = text.index("{")
        data, used = json.JSONDecoder().raw_decode(text[start:])
        message["content"] = text[:start] + json.dumps(visit(data), ensure_ascii=False, sort_keys=True) + text[start + used:]
    if not occurrences:
        raise ValueError("Previous booking never reached this request as a factual episode")
    return masked
