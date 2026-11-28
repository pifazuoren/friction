"""Check goal identity, the actual hourly menu, and the boundary between recall and action."""
from copy import deepcopy
from dataclasses import replace
import json

import pytest

from check_hourly_intention_run import decode_received_plan
from proto.app_entry.intention_contract import compact_menu, intention_observation
from proto.hourly_intention import IntentionLedger
from test_hourly_intention_state import intent, login
from test_phone_use_decision import FakeLLM, _habit, _payload, run_hour, sent, wire


@pytest.fixture
def ledger(monkeypatch):
    monkeypatch.setenv("PROTO_GOAL_CONTINUITY", "persistent")
    return IntentionLedger()


def prior_attempt(ledger, *, deadline=None):
    oid = ledger.publish(login(), source="scheduled_login", sim_hour=77,
                         known_deadline_sim_hour=deadline)["opportunity_id"]
    ledger.apply(intent("engage_goal", oid=oid), sim_hour=77)
    ledger.settle(success=False, operation_started=True, episode_id="past-login")
    return oid, ledger.goal["goal_id"]


def observation(ledger, hour):
    return intention_observation(ledger.visible(hour), ledger.goal, ledger.review_due(hour), hour, 24,
                                 persistent=True)


def menu(ledger, hour):
    return compact_menu(observation(ledger, hour), channels=["public_service_context"])


def test_another_task_can_run_without_erasing_tomorrows_appointment(ledger):
    oid, gid = prior_attempt(ledger)
    ledger.schedule_retry(101, sim_hour=77, max_defer_hours=24, next_step="找出纸上的服务号码")
    old = deepcopy(ledger.goal)
    new = ledger.publish(login(4), source="scheduled_login", sim_hour=78)["opportunity_id"]
    assert menu(ledger, 78)["targets"] == {"o1": new}
    with pytest.raises(ValueError):
        ledger.apply(intent("continue_goal", gid=gid), sim_hour=78)
    assert ledger.goal == old
    task = ledger.apply(intent("engage_goal", oid=new), sim_hour=78)
    assert task.task_id == login(4).task_id
    assert ledger.state["opportunities"][oid]["parked_goal"] == old
    ledger.settle(success=True, operation_started=True, episode_id="other-login")
    ledger = IntentionLedger(ledger.state)
    assert menu(ledger, 100)["targets"] == {}
    assert menu(ledger, 101)["targets"] == {"g1": gid}
    due, = observation(ledger, 101)["available_opportunities"]
    assert due["review_next_step"] == "找出纸上的服务号码"
    assert ledger.apply(intent("continue_goal", gid=gid), sim_hour=101).task_id == login().task_id
    assert ledger.goal["decision_index"] == 2 and ledger.goal["operation_attempt_count"] == 1
    assert ledger.goal["last_episode_ids"] == ["past-login"]


def test_explicit_drop_and_deadline_are_final_even_when_another_related_offer_arrives(ledger):
    oid, gid = prior_attempt(ledger, deadline=79)
    ledger.decline_reminder()
    assert ledger.expire(80) == [oid]
    new = ledger.publish(login(4), source="scheduled_login", sim_hour=80)["opportunity_id"]
    assert not ledger.observe_cues(80)
    assert ledger.state["opportunities"][oid]["parked_goal"]["status"] == "expired"
    ledger.apply(intent("drop_goal", oid=new), sim_hour=80)
    ledger.publish(replace(login(), task_id="another-login"), source="scheduled_login", sim_hour=81)
    assert not ledger.observe_cues(81)
    with pytest.raises(ValueError):
        ledger.apply(intent("recall_goal", gid=gid), sim_hour=81)
    assert {oid, new}.isdisjoint(o["opportunity_id"] for o in ledger.visible(81))


@pytest.mark.parametrize("source", ["new_related_offer", "helper_became_available", "own_recent_channel_use"])
def test_real_cue_last_one_hour_and_a_person_can_ignore_it(ledger, source):
    oid, gid = prior_attempt(ledger)
    ledger.decline_reminder()
    assert ledger.observe_cues(78, helper_available=False) == []
    kwargs = {}
    if source == "new_related_offer":
        ledger.publish(login(4), source="natural_context", sim_hour=78)
    elif source == "helper_became_available":
        kwargs["helper_available"] = True
    else:
        kwargs["previous_activity"] = {"sim_hour": 78, "choice": "habitual_app",
                                       "app_context_counts": {"public_service_context": 1}}
    cue, = ledger.observe_cues(79, **kwargs)
    assert (cue["opportunity_id"], cue["kind"]) == (oid, source)
    actions = menu(ledger, 79)["actions"]
    assert "recall_goal@g1" in actions and not any(a.startswith("continue_goal@g1") for a in actions)
    assert ledger.goal is None and not ledger.apply(intent("no_app"), sim_hour=79)
    ledger.observe_cues(80, helper_available=kwargs.get("helper_available"))
    assert "recall_goal@g1" not in menu(ledger, 80)["actions"]
    with pytest.raises(ValueError):
        ledger.apply(intent("recall_goal", gid=gid), sim_hour=80)


@pytest.mark.parametrize("phone_policy", ["combined", "separate"])
def test_self_initiated_recall_reopens_history_without_operating_or_fabricating_an_app(ledger, monkeypatch, phone_policy):
    oid, gid = prior_attempt(ledger)
    ledger.decline_reminder()
    ledger.observe_cues(81, previous_activity={"sim_hour": 80, "choice": "habitual_app",
                                              "app_context_counts": {"public_service_context": 1}})
    idle = {**_habit(), "active_by_hour": {"9": {"seen": 3, "active": 0}}}
    raw = wire("recall_goal@g1", [])
    llm = FakeLLM([json.dumps(_payload()), json.dumps(raw)])
    result = run_hour(llm, tick_seconds=9*3600+1, available_opportunities=ledger.visible(81),
                      current_intention=ledger.goal, persistent_goals=True, habit_memory=idle,
                      task_phone_policy=phone_policy)
    first = sent(llm, 1)
    displayed, = first["inputs"]["available_opportunities"]
    assert displayed["last_episode_ids"] == ["past-login"]
    assert displayed["recall_cues"][0]["channel"] == "public_service_context"
    assert not result.bundle.active and result.plan.intent["goal_id"] == gid
    assert ledger.apply(result.plan.intent, sim_hour=81) is None
    assert ledger.goal["status"] == "needs_review" and ledger.goal["last_episode_ids"] == ["past-login"]
    assert (ledger.goal["decision_index"], ledger.goal["operation_attempt_count"]) == (1, 1)
    assert menu(ledger, 82)["targets"] == {"g1": gid}
    # Independent readers decode the archived observation with either run policy in their environment.
    monkeypatch.delenv("PROTO_GOAL_CONTINUITY")
    assert decode_received_plan(json.dumps(raw), None, first, True)["intent"] == result.plan.intent


def test_no_recall_from_stale_unrelated_or_task_only_openings(ledger):
    _, gid = prior_attempt(ledger)
    ledger.decline_reminder()
    for now, prior_hour, action, channel in [(78, 75, "habitual_app", "public_service_context"),
        (79, 78, "habitual_app", "communication_social_context"), (80, 79, "continue_goal", "public_service_context")]:
        activity = dict(sim_hour=prior_hour, choice=action, app_context_counts={channel: 1})
        assert not ledger.observe_cues(now, previous_activity=activity)
        with pytest.raises(ValueError):
            ledger.apply(intent("recall_goal", gid=gid), sim_hour=now)
