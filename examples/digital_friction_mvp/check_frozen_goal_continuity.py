"""Check P03's goal continuity against native snapshots, public menus, decoding, routing and durable goal memory."""
import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
from types import SimpleNamespace

from frozen_login_value_world import _read
from proto.agent_checkpoint import _decode
from proto.app_entry.intention_contract import COMPACT_PLAN_V9, compact_menu, has_actionable_target, intention_observation
from proto.app_entry.planner import decode_compact_plan
from proto.hourly_intention import IntentionLedger
from proto.models import DigitalTask
from proto.world_checkpoint import _digest
from run_frozen_phone_policy import manifest_and_certificate
from run_habit_execution_probe import write_json
from run_login_value_pairs import require


CASES = ("P03-D4-10", "P03-D5-19")
KEYS = ("goal_id", "linked_task_id", "decision_index", "operation_attempt_count", "last_episode_ids")
CHANNELS = ["public_service_context", "communication_social_context"]


def source(frozen, case):
    row = _read(frozen / case["snapshot"])
    require(row["sha256"] == case["state_sha256"] == _digest(row["data"]), "Frozen data changed")
    actor, = (a for a in row["data"]["actors"] if a["id"] == 3)
    return _decode(actor["status"]["proto_goal_state_json"])


def menu(ledger, now, **observed):
    ledger.expire(now)
    ledger.observe_cues(now, **observed)
    inputs = intention_observation(ledger.visible(now), ledger.goal, ledger.review_due(now), now, 24,
                                  persistent=ledger.persistent)
    channels = CHANNELS if has_actionable_target(inputs) else []
    return dict(schema_version=COMPACT_PLAN_V9, inputs=inputs, channels=channels,
                digital_needs={'phone_use_decision': None if channels else 'leave_phone'},
                exposure_cap=2, minimum_confidence=0.5,
                **compact_menu(inputs, COMPACT_PLAN_V9, channels,
                               phone_use_decision=None if channels else "leave_phone"))


def token_for(body, kind, target_id, *, at=None):
    alias, = (alias for alias, value in body["targets"].items() if value == target_id)
    if kind == "defer_goal":
        token = f"{kind}@{alias}@{at}"
        require(token in body["defer_options"][alias], "Reminder time missing from production menu")
        return token
    token, = (token for token in body["actions"] if token.split("@")[:2] == [kind, alias])
    return token


def dispatch(ledger, body, token):
    from proto.agent import DigitalHelplessnessAgent
    raw = dict(action=token, additional_apps=[], reason="本次离线验收指定此行动。",
               attitude=0.7, subjective_norm=0.5, perceived_control=0.6, confidence=0.9)
    plan = decode_compact_plan(raw, body)
    decision = SimpleNamespace(task=None, audit={}, entry_status="no_natural_task")
    routed = DigitalHelplessnessAgent._route_hourly_plan(
        None, SimpleNamespace(plan=SimpleNamespace(intent=plan["intent"]), decision=decision),
        ledger, sim_hour=body["inputs"]["monotonic_sim_hour"], max_defer_hours=24)
    require(decision.task is routed and decision.task_generated == (routed is not None), "Native route mismatch")
    return routed


def stored(ledger, oid):
    current = ledger.state["goal"]
    return (current if current and current["opportunity_id"] == oid
            else ledger.state["opportunities"][oid]["parked_goal"])


def evidence(goal):
    return {key: deepcopy(goal[key]) for key in KEYS}


def run_cases(frozen):
    os.environ["PROTO_GOAL_CONTINUITY"] = "persistent"
    manifest = manifest_and_certificate(frozen)
    cases = {c["id"]:c for c in manifest["cases"] if c["id"] in CASES}
    first, later = [source(frozen, cases[name]) for name in CASES]
    now = 82
    original = first["goal"]
    gid, oid = original["goal_id"], original["opportunity_id"]
    require(original["next_review_at_sim_hour"] == now and len(first["opportunities"]) == 1, "D4 source changed")
    other_id, = set(later["opportunities"]) - {oid}
    other_task = DigitalTask.from_dict(later["opportunities"][other_id]["template"])
    rows = []

    def record(name, body, token, ledger, **notes):
        rows.append(dict(scenario=name, now=body["inputs"]["monotonic_sim_hour"], targets=body["targets"],
                         actions=body["actions"], scripted_choice=token,
                         goal_after=deepcopy(ledger.state["goal"]), **notes))

    ledger = IntentionLedger(first)
    b = menu(ledger, now)
    t = token_for(b, "continue_goal", gid)
    task = dispatch(ledger, b, t)
    require(task.task_id == original["linked_task_id"] and ledger.goal["decision_index"] == original["decision_index"]+1,
            "Due reminder did not route the original task")
    episode = "scenario-D4-10-no-operation"
    ledger.settle(success=False, operation_started=False, episode_id=episode)
    require(ledger.goal["operation_attempt_count"] == original["operation_attempt_count"]
            and ledger.goal["last_episode_ids"] == [*original["last_episode_ids"], episode], "Settlement mismatch")
    record("due", b, t, ledger)
    settled = deepcopy(ledger.state)
    facts = evidence(ledger.goal)
    ledger.schedule_retry(now + 24, sim_hour=now, max_defer_hours=24, next_step="明天再查看步骤。")
    require(ledger.goal["next_review_at_sim_hour"] == now+24 and evidence(ledger.goal) == facts,
            "Appointment overcounted a decision or lost memory")
    record("next_day_reminder", b, None, ledger, scripted_appointment=now+24)
    scheduled = deepcopy(ledger.state)
    ledger = IntentionLedger(json.loads(json.dumps(scheduled)))
    b = menu(ledger, now+1)
    require(gid not in b["targets"].values() and dispatch(ledger,b,"no_app") is None
            and evidence(ledger.goal) == facts, "Reminder re-entered early")
    record("not_due", b, "no_app", ledger)
    b = menu(ledger, now+24)
    t = token_for(b,"continue_goal",gid)
    require(dispatch(ledger,b,t).task_id == facts["linked_task_id"], "Lost next-day appointment")
    record("next_day_due",b,t,ledger)

    ledger = IntentionLedger(scheduled)
    incoming = ledger.publish(other_task,source="scheduled_login",sim_hour=now+1)
    require(incoming["opportunity_id"] == other_id, "Unexpected identity of other task")
    b = menu(ledger,now+1)
    require(gid not in b["targets"].values(), "New offer prematurely reopened an appointment")
    t = token_for(b,"engage_goal",other_id)
    require(dispatch(ledger,b,t).task_id == other_task.task_id and evidence(stored(ledger,oid)) == facts,
            "Old appointment blocked a new task or lost its memory")
    ledger.settle(success=True,operation_started=True,episode_id="scenario-other-completed")
    b2 = menu(IntentionLedger(json.loads(json.dumps(ledger.state))),now+24)
    require(gid in b2["targets"].values() and stored(ledger,oid)["next_review_at_sim_hour"] == now+24,
            "Completing the other task erased the old appointment")
    record("other_task_while_waiting",b,t,ledger,parked_history=evidence(stored(ledger,oid)),
           due_targets_after_other_task=b2["targets"])

    ledger = IntentionLedger(settled)
    ledger.decline_reminder()
    b = menu(ledger,now+1,helper_available=False)
    require(ledger.goal is None and gid not in b["targets"].values(), "Unprompted parked goal appeared")
    require(dispatch(ledger,b,"no_app") is None, "Unexpected action while parked")
    record("parked_without_cue",b,"no_app",ledger)
    parked = deepcopy(ledger.state)
    ledger = IntentionLedger(json.loads(json.dumps(parked)))
    b = menu(ledger,now+2,helper_available=True)
    t = token_for(b,"recall_goal",gid)
    require(dispatch(ledger,b,t) is None and ledger.goal["status"] == "needs_review"
            and evidence(ledger.goal) == facts, "Recall silently started operating or lost episode memory")
    record("voluntary_recall_after_help_became_available",b,t,ledger,cues=ledger.state["goal_cues"]["items"])

    ledger = IntentionLedger(parked)
    b = menu(ledger,now+2,helper_available=True)
    require(dispatch(ledger,b,"no_app") is None and ledger.goal is None, "Cue forced reactivation")
    no_cue = menu(ledger,now+3,helper_available=True)
    require(gid not in no_cue["targets"].values(), "Stale cue repeated the next hour")
    record("ignore_recall_cue",b,"no_app",ledger,next_hour_targets=no_cue["targets"])

    ledger = IntentionLedger(parked)
    b = menu(ledger,now+2,helper_available=False,
             previous_activity={"sim_hour":now+1,"choice":"habitual_app","app_context_counts":{"public_service_context":1}})
    t = token_for(b,"recall_goal",gid)
    require(dispatch(ledger,b,t) is None and evidence(ledger.goal) == facts
            and [cue["kind"] for cue in ledger.state["goal_cues"]["items"]] == ["own_recent_channel_use"],
            "Own channel activity failed to allow recall without an external trigger")
    record("voluntary_recall_after_own_channel_use",b,t,ledger,cues=ledger.state["goal_cues"]["items"])

    ledger = IntentionLedger(settled)
    b = menu(ledger,now)
    t = token_for(b,"drop_goal",gid)
    require(dispatch(ledger,b,t) is None, "Explicit abandonment started operating")
    menu(ledger,now+1,helper_available=False)
    ledger.publish(other_task, source="scheduled_login", sim_hour=now+2)
    next_menu = menu(ledger,now+2,helper_available=True)
    require(ledger.goal is None and ledger.state["opportunities"][oid]["status"] == "dropped"
            and gid not in next_menu["targets"].values() and other_id in next_menu["targets"].values(),
            "Terminal task reopened or hid the later task")
    record("permanent_drop",b,t,ledger,later_targets=next_menu["targets"])
    return dict(provider_requests=0, cases={name:c["state_sha256"] for name,c in cases.items()},
                source_goal=evidence(original), controlled_episode=episode, controlled_secondary_offer_id=other_id,
                note="Public production goal observation, compact Plan decode, native routing, event settlement and JSON restore. Choices, the D4 arrival time, and helper change were scripted.", checks=rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("frozen", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    receipt = run_cases(args.frozen)
    write_json(args.output,receipt)
    print(f"{len(receipt['checks'])} controlled checks, 0 HTTP")
