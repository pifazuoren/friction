"""One observed reminder-free cue survives a missed Plan answer until the first real choice."""
from copy import deepcopy

import pytest

from check_hourly_intention_run import check_recall_cue_sources
from proto.hourly_intention import IntentionLedger
from test_hourly_intention_execution import resident, run_task
from test_persistent_goals import login, menu, prior_attempt


@pytest.mark.parametrize("source", ["new_related_offer", "own_recent_channel_use", "helper_became_available"])
def test_unanswered_cue_survives_restart_but_expires_after_a_real_choice(monkeypatch, source):
    monkeypatch.setenv("PROTO_GOAL_CONTINUITY", "persistent")
    ledger = IntentionLedger()
    _, gid = prior_attempt(ledger)
    ledger.decline_reminder()
    ledger.observe_cues(78, helper_available=False)
    activity = None
    if source == "new_related_offer":
        ledger.publish(login(4), source="natural_context", sim_hour=78)
    if source == "own_recent_channel_use":
        activity = {"sim_hour": 78, "choice": "habitual_app", "app_context_counts": {"public_service_context": 1}}
    help_now = source == "helper_became_available"
    original, = ledger.observe_cues(79, previous_activity=activity, helper_available=help_now)
    assert original["kind"] == source
    for hour in (80, 81):
        ledger.mark_cues_unanswered()
        ledger = IntentionLedger(ledger.state)
        cue, = ledger.observe_cues(hour, helper_available=help_now)
        assert cue == {**original, "retry_after_unanswered": True}
        assert gid in menu(ledger, hour)["targets"].values()
    # A valid disposition consumes the displayed cues even if ordinary phone measurement failed.
    assert not ledger.observe_cues(82, helper_available=help_now)
    assert gid not in menu(ledger, 82)["targets"].values()


def test_expired_task_and_unconfirmed_current_help_never_get_a_second_cue(monkeypatch):
    monkeypatch.setenv("PROTO_GOAL_CONTINUITY", "persistent")
    ledger = IntentionLedger()
    prior_attempt(ledger, deadline=80)
    ledger.decline_reminder()
    ledger.observe_cues(78, helper_available=False)
    ledger.publish(login(4), source="natural_context", sim_hour=78)
    assert len(ledger.observe_cues(79, helper_available=True)) == 2
    ledger.mark_cues_unanswered()
    notice, = ledger.observe_cues(80, helper_available=None)
    assert notice["kind"] == "new_related_offer"
    ledger.mark_cues_unanswered()
    ledger.expire(81)
    assert not ledger.observe_cues(81)


def test_repeated_cue_requires_evidence_of_each_unanswered_hour():
    cue = {"kind": "new_related_offer", "opportunity_id": "old", "source_opportunity_id": "new", "sim_hour": 81}
    records = [{"kind": "opportunity_published", "module": "hourly_intention", "opportunity_id": "new",
                "task_family": "login", "visible_from_sim_hour": 81}]
    for hour in (9, 10, 11):
        shown = [cue if hour == 9 else {**cue, "retry_after_unanswered": True}]
        records.append({"kind": "hourly_intention", "module": "hourly_intention", "talkingdata_day": 4,
                        "hour": hour, "confidence_contract": "annotate_v1", "executed_choice": None,
                        "technical_failure": True, "goal_cues": shown, "visible_opportunities": [
                            {"opportunity_id": "old", "task_family": "login", "status": "no_reminder",
                             "recall_cues": deepcopy(shown)}]})
    issues = []
    check_recall_cue_sources([], records, issues)
    assert not issues
    records[2]["executed_choice"] = "leave_pending"  # A later phone error cannot erase this answer.
    check_recall_cue_sources([], records, issues)
    assert any("matching source" in issue for issue in issues)


@pytest.mark.parametrize("contract", ["legacy_gate", "annotate_v1"])
def test_forward_retains_only_cues_without_an_executed_task_response(resident, monkeypatch, contract):
    from proto import agent
    from proto.app_entry import RESIDENT_DECISION_PLAN_VERSION
    from proto.app_entry.planner import HourlyIntentionPlanError

    step, data, _, helper = resident
    for key, val in {"PROTO_GOAL_CONTINUITY": "persistent", "PROTO_TASK_PHONE_POLICY": "separate",
                     "PROTO_HOURLY_CONFIDENCE_CONTRACT": contract,
                     "PROTO_APP_ENTRY_PLAN_PROMPT_VERSION": RESIDENT_DECISION_PLAN_VERSION}.items():
        monkeypatch.setenv(key, val)
    ledger = IntentionLedger()
    oid, _ = prior_attempt(ledger)
    ledger.decline_reminder()
    data["proto_goal_state_json"] = ledger.state
    views = []
    async def interrupt(**kwargs):
        views.append(next((o["recall_cues"] for o in kwargs["available_opportunities"]
                           if o["opportunity_id"] == oid), []))
        audit = {}
        if len(views) == 3:
            audit = {"validated_task_intent": {"kind": "leave_pending"},
                     "plan_confidence": 0.7, "low_confidence": False,
                     "task_phone_resolution": {"status": "technical_failure"}}
        raise HourlyIntentionPlanError("Controlled measurement failure", audit)
    monkeypatch.setattr(agent, "run_app_entry_rollout_hour", interrupt)
    for hour in range(9, 13):
        step(4, hour, "bad_id")
    assert len(views[0]) == 1 and views[0][0]["kind"] == "new_related_offer"
    if contract == "annotate_v1":
        assert views[1] == views[2] == [{**views[0][0], "retry_after_unanswered": True}]
    else:
        assert views[1] == views[2] == []
    assert not views[3] and not helper.requests and not data["recent_episode_buffer"]
