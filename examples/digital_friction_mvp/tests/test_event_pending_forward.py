"""Exercise event-triggered pending work through consecutive production resident hours."""
from copy import deepcopy
import json

import pytest

from check_hourly_choice_evidence import request_payload
from proto.app_entry import PHONE_USE_NEEDS_V5, RESIDENT_DECISION_PLAN_VERSION
from proto.app_entry.intention_contract import TASK_DISPOSITION_VERSION
from proto.hourly_intention import IntentionLedger
from test_hourly_intention_execution import resident, run_task
from test_persistent_goals import prior_attempt
from test_phone_use_decision import _payload, wire


@pytest.fixture
def run_hours(resident, run_task, monkeypatch, tmp_path):
    step, data, llm, helper = resident
    agent, _ = run_task
    for name, value in {
        "PROTO_PENDING_REVIEW_POLICY": "event_v1",
        "PROTO_GOAL_CONTINUITY": "persistent",
        "PROTO_TASK_PHONE_POLICY": "separate",
        "PROTO_HOURLY_CONFIDENCE_CONTRACT": "annotate_v1",
        "PROTO_APP_ENTRY_PLAN_PROMPT_VERSION": RESIDENT_DECISION_PLAN_VERSION,
        "PROTO_APP_ENTRY_PHONE_USE_NEEDS_VERSION": PHONE_USE_NEEDS_V5,
        "PROTO_NEEDS_SEES_ACTIONABLE_TASKS": "true",
    }.items():
        monkeypatch.setenv(name, value)
    plans, needs = [], []
    snapshots = []
    wanted = "leave_pending"
    broken_ordinary = False
    async def answer(*, dialog, **kwargs):
        body = request_payload({"messages": dialog})
        version = body.get("schema_version")
        if version == TASK_DISPOSITION_VERSION:
            plans.append(body)
            token = "invalid" if wanted == "invalid" else next(a for a in body["actions"] if a.split("@")[0] == wanted)
            return json.dumps({**wire(token, []), "confidence": 0.3})
        if version == "ordinary_activity_after_task_v1":
            token = "invalid" if broken_ordinary else body["actions"][0]
            return json.dumps({"action": token, "additional_apps": [], "reason": "日常使用。"})
        if "digital_needs" in body:  # Free phone-hour Plan.
            plans.append(body)
            token = next((a for a in body["actions"] if a == "no_app"), body["actions"][0])
            return json.dumps(wire(token, []))
        if "inputs" in body:
            needs.append(body["inputs"])
            fields = {"phone_use_decision": "leave_phone"} if version == PHONE_USE_NEEDS_V5 else {}
            return json.dumps(_payload(**fields))
        raise ValueError("unexpected module in a test of decisions before login execution")

    monkeypatch.setattr(llm, "atext_request", answer)
    def run(day, hour, *, choice="leave_pending", help_now=False, fail_phone=False):
        nonlocal wanted, broken_ordinary
        wanted, broken_ordinary = choice, fail_phone
        agent.environment.environment["family_help_available"] = help_now
        # Same-hour direct observations keep unrelated ordinary activity from becoming a service-channel cue.
        habit = data["proto_app_entry_habit_memory"]["active_by_hour"]
        habit[str(hour)] = {"seen": 3, "active": 3 if fail_phone else 0}
        plans.clear()
        needs.clear()
        step(day, hour, choice)
        rows = [json.loads(line) for f in tmp_path.glob("*.jsonl") for line in f.read_text().splitlines()]
        route, = [r for r in rows if (r["kind"], r["talkingdata_day"], r["hour"]) == ("hourly_intention", day + 1, hour)]
        snapshots.append({"proto_goal_state_json": deepcopy(data["proto_goal_state_json"])})
        run.rows = rows
        assert len(needs) == 1 and len(plans) == (2 if wanted == "invalid" else 1), route
        return route, plans[0], needs[0]
    run.snapshots = snapshots
    return run, data, helper


@pytest.mark.parametrize("existing,fail_phone", [(False, False), (True, False), (True, True)])
def test_pending_choice_survives_midnight_and_is_reconsidered_on_actual_change(run_hours, existing, fail_phone):
    run, data, helper = run_hours
    if existing:
        ledger = IntentionLedger()
        oid, gid = prior_attempt(ledger)
        ledger.schedule_retry(94, sim_hour=77, max_defer_hours=24)
        data["proto_goal_state_json"] = ledger.state
    first, first_menu, first_needs = run(3, 22, fail_phone=fail_phone)
    visible, = first["visible_opportunities"]
    if existing:
        assert visible["goal_id"] == gid and visible["opportunity_id"] == oid
    else:
        oid = visible["opportunity_id"]
    assert first["low_confidence"] is True and first["plan_confidence"] == 0.3
    assert first["executed_choice"] == "leave_pending" and first["technical_failure"] is fail_phone
    assert first_menu["schema_version"] == TASK_DISPOSITION_VERSION and first_needs["actionable_task_facts"]
    old = data["proto_goal_state_json"]["opportunities"][oid]
    assert old["left_pending_at_sim_hour"] == 94
    if existing:
        prior = deepcopy(data["proto_goal_state_json"]["goal"])
        assert prior["last_episode_ids"] == ["past-login"] and prior["operation_attempt_count"] == 1
    for day, hour in [(3,23), (4,0)]:
        route, menu, inputs = run(day, hour)
        assert route["technical_failure"] is False
        assert route["pending_review_policy"] == "event_v1" and oid in route["suppressed_pending_ids"]
        assert oid not in route["opportunity_ids"]
        assert not menu["targets"] and not menu["inputs"]["current_intention"]
        assert not inputs.get("actionable_task_facts") and not route["task_started"]
        assert data["proto_goal_state_json"]["opportunities"][oid]["left_pending_at_sim_hour"] == 94
    # Only this hour has a change: a named helper was unavailable and is now available.
    arrived, menu, inputs = run(4, 1, choice="drop_goal", help_now=True)
    offer, = arrived["visible_opportunities"]
    assert offer["opportunity_id"] == oid and inputs["actionable_task_facts"]
    if existing:
        for key in ("goal_id", "last_episode_ids", "operation_attempt_count", "decision_index"):
            assert offer[key] == prior[key]
    cue, = offer["reconsideration_cues"]
    assert (cue["kind"], cue["opportunity_id"], cue["sim_hour"]) == ("helper_became_available", oid, 97)
    assert arrived["executed_choice"] == "drop_goal" and arrived["task_started"] is False
    assert not helper.requests and not data["recent_episode_buffer"]
    for hour, help_now in [(2,False), (3,True)]:
        later, menu, _ = run(4, hour, help_now=help_now)
        assert oid not in later["opportunity_ids"] and not menu["targets"]
        assert data["proto_goal_state_json"]["opportunities"][oid]["status"] == "dropped"
    from check_pending_reconsideration import check_pending_reconsideration, check_stored_pending_marks
    issues = []
    check_pending_reconsideration(run.rows, issues)
    check_stored_pending_marks(run.snapshots, run.rows, issues)
    assert not issues
    if not existing:
        from check_hourly_intention_run import audit_hours
        expected = {(4,22), (4,23), (5,0), (5,1), (5,2), (5,3)}
        report = audit_hours(run.rows, {}, expected, set(), False, None, require_resident_choices=True,
                             phone_use_needs_version=PHONE_USE_NEEDS_V5, replay_habit=data["proto_app_entry_habit_memory"],
                             goal_continuity="persistent", task_phone_policy="separate", confidence_contract="annotate_v1",
                             confidence_threshold=.5, pending_review_policy="event_v1")
        assert report["issues"] == []


def test_new_daily_login_opens_itself_and_does_not_revive_yesterdays_task(run_hours):
    run, data, _ = run_hours
    yesterday, _, _ = run(3, 22)
    old, = yesterday["opportunity_ids"]
    quiet, _, _ = run(4, 8)
    assert old in quiet["suppressed_pending_ids"] and not quiet["opportunity_ids"]
    today, menu, _ = run(4, 9)
    new, = today["opportunity_ids"]
    assert new != old and old in today["suppressed_pending_ids"]
    assert menu["targets"] == {"o1": new}
    assert data["proto_goal_state_json"]["opportunities"][old]["left_pending_at_sim_hour"] == 94
    assert data["proto_goal_state_json"]["opportunities"][new]["left_pending_at_sim_hour"] == 105


def test_leaving_newly_visible_work_pending_preserves_another_tasks_future_appointment(run_hours):
    from dataclasses import replace
    from test_hourly_intention_state import login

    run, data, _ = run_hours
    ledger = IntentionLedger()
    old, gid = prior_attempt(ledger)
    ledger.schedule_retry(99, sim_hour=77, max_defer_hours=24)
    fresh = ledger.publish(replace(login(), task_id="independent-task"), source="natural_context",
                           sim_hour=93)["opportunity_id"]
    data["proto_goal_state_json"] = ledger.state
    first, menu, _ = run(3, 22)
    assert menu["targets"] == {"o1": fresh} and first["executed_choice"] == "leave_pending"
    assert old not in first["left_pending_ids"]
    assert data["proto_goal_state_json"]["goal"]["next_review_at_sim_hour"] == 99
    _, early, _ = run(4, 2)
    assert not early["targets"]
    due, menu, _ = run(4, 3, choice="drop_goal")
    assert fresh in due["suppressed_pending_ids"] and menu["targets"] == {"g1": gid}
    assert due["opportunity_id"] == old and due["goal_state_after"]["last_episode_ids"] == ["past-login"]


@pytest.mark.parametrize("event", ["appointment", "available_help"])
def test_unanswered_event_is_delivered_again_with_its_original_evidence(run_hours, event):
    from check_pending_reconsideration import check_pending_reconsideration, check_stored_pending_marks

    run, data, _ = run_hours
    if event == "appointment":
        ledger = IntentionLedger()
        oid, _ = prior_attempt(ledger)
        ledger.schedule_retry(82, sim_hour=77, max_defer_hours=24)
        data["proto_goal_state_json"] = ledger.state
        run(3, 9)
    else:
        first, _, _ = run(3, 9)
        oid, = first["opportunity_ids"]
    actual_help = event == "available_help"
    failed, _, _ = run(3, 10, choice="invalid", help_now=actual_help)
    assert failed["executed_choice"] is None and failed["technical_failure"] and not failed["left_pending_ids"]
    cue, = failed["reconsideration_cues"]
    assert cue["sim_hour"] == 82 and cue["kind"] == ("appointment_due" if event == "appointment" else "helper_became_available")
    repaired, _, _ = run(3, 11, help_now=actual_help)
    assert repaired["reconsideration_cues"] == [{**cue, "retry_after_unanswered": True}]
    assert repaired["executed_choice"] == "leave_pending"
    quiet, _, _ = run(3, 12, help_now=actual_help)
    assert oid in quiet["suppressed_pending_ids"] and not quiet["reconsideration_cues"]
    issues = []
    check_pending_reconsideration(run.rows, issues)
    check_stored_pending_marks(run.snapshots, run.rows, issues)
    assert not issues
    # A full task disposition, including one followed by an ordinary-phone error,
    # disqualifies re-delivery of this same cue at the next hour.
    forged = deepcopy(run.rows)
    previous = next(r for r in forged if (r["kind"],r["hour"]) == ("hourly_intention",10))
    previous["executed_choice"] = "leave_pending"
    check_pending_reconsideration(forged, issues)
    assert issues
    issues.clear()
    forged = deepcopy(run.rows)
    cited = next(r for r in forged if (r["kind"],r["hour"]) == ("hourly_intention",10))
    cited["reconsideration_cues"][0]["kind"] = "new_related_offer"
    cited["visible_opportunities"][0]["reconsideration_cues"] = deepcopy(cited["reconsideration_cues"])
    check_pending_reconsideration(forged, issues)
    assert issues
