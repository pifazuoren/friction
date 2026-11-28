import json

import pytest

from proto.app_entry.intention_contract import TASK_DISPOSITION_VERSION
from proto.app_entry.planner import HourlyIntentionPlanError
from check_hourly_intention_run import decode_received_plan
from test_phone_use_decision import FakeLLM, OFFER, SOCIAL, _habit, _payload, run_hour, sent, wire


def run_task(llm, **overrides):
    return run_hour(llm, **{
        "tick_seconds": 9 * 3600 + 1, "available_opportunities": [OFFER],
        "task_phone_policy": "separate", "habit_memory": _habit(), **overrides,
    })


def replies(action, ordinary=None, apps=()):
    data = [_payload(), wire(action, list(apps))]
    if ordinary is not None:
        data.append(ordinary)
    return FakeLLM([json.dumps(row) for row in data])


def ordinary(action, extra=()):
    return {"action": action, "additional_apps": list(extra), "reason": "和家人联系"}


def test_leaving_task_pending_and_personal_majority_idle_generate_no_opening():
    habit = {**_habit(), "active_by_hour": {"9": {"seen": 3, "active": 1}}}
    llm = replies("leave_pending")
    result = run_task(llm, habit_memory=habit)
    task = sent(llm, 1)
    assert task["schema_version"] == TASK_DISPOSITION_VERSION
    assert not any(a.startswith("habitual_app") or a == "no_app" for a in task["actions"])
    assert len(llm.requests) == 2 and not result.bundle.active
    resolution = result.decision.audit["task_phone_resolution"]
    assert resolution["task_intent"]["kind"] == "leave_pending"
    assert (resolution["status"],resolution["source"],resolution["active_days"]) == ("ordinary_idle","same_hour_majority",1)
    assert result.bundle.app_context_counts == {}


def test_valid_deferral_and_personal_use_can_coexist_with_unrelated_channel_and_multiple_opens():
    llm = replies("defer_goal@o1@85", ordinary("open:"+SOCIAL, [SOCIAL]))
    result = run_task(llm)
    assert result.plan.intent["next_review_at_sim_hour"] == 85
    assert result.bundle.app_context_counts == {SOCIAL:2}
    assert result.plan.audit["accepted_opened_channel"] == SOCIAL
    r = result.decision.audit["task_phone_resolution"]
    assert r["task_intent"] == result.plan.intent
    assert r["status"] == "ordinary_active" and r["actual_requests"] == 1
    body = sent(llm,2)
    assert "leave_phone" not in body["actions"]
    assert "pre_hour_psychology" not in body["observation"]
    assert OFFER["required_channel"] not in body["channels"]


def test_task_choice_opens_only_its_named_channel_even_if_habit_idle():
    llm = replies("engage_goal@o1@open:"+OFFER["required_channel"])
    habit = {**_habit(), "active_by_hour": {"9": {"seen":3,"active":0}}}
    result = run_task(llm, habit_memory=habit)
    assert result.bundle.app_context_counts == {OFFER["required_channel"]:1}
    assert result.decision.audit["task_phone_resolution"]["status"] == "task_handled"
    assert len(llm.requests) == 2


@pytest.mark.parametrize("counts,action,active", [({}, "leave_phone", False),
                                   ({"seen":2,"active":1},"open:"+SOCIAL, True)])
def test_undecided_habit_leaves_phone_use_to_resident(counts,action,active):
    llm = replies("drop_goal@o1", ordinary(action))
    result = run_task(llm, habit_memory={**_habit(),"active_by_hour":{"9": counts}})
    assert result.plan.intent["kind"] == "drop_goal" and result.bundle.active is active
    assert "leave_phone" in sent(llm,2)["actions"]
    assert result.decision.audit["task_phone_resolution"]["source"] == "llm_without_majority"


def test_second_step_failure_preserves_disposition_for_ledger_and_is_not_idle():
    llm = replies("defer_goal@o1@85", ordinary("open:invented"))
    with pytest.raises(HourlyIntentionPlanError) as caught:
        run_task(llm)
    audit = caught.value.audit
    assert audit["validated_task_intent"]["next_review_at_sim_hour"] == 85
    assert audit["task_phone_resolution"]["status"] == "technical_failure"
    assert audit["task_phone_resolution"]["app_context_counts"] == {}


def test_high_global_helplessness_cannot_change_ordinary_phone_query():
    clients = [replies("leave_pending", ordinary("open:"+SOCIAL)) for _ in range(2)]
    for h,llm in zip((0,100), clients):
        assert run_task(llm, helplessness=h, avoidance=h,trust=100-h).bundle.active
    assert clients[0].requests[2]["dialog"] == clients[1].requests[2]["dialog"]


def test_free_hour_and_default_have_identical_messages():
    clients = [FakeLLM([json.dumps(_payload(phone_use_decision="leave_phone")),json.dumps(wire("no_app",[]))])
               for _ in range(2)]
    old = run_hour(clients[0])
    new = run_hour(clients[1],task_phone_policy="separate")
    assert new.plan.to_dict() == old.plan.to_dict()
    assert "task_phone_resolution" not in new.decision.audit
    assert clients[0].requests == clients[1].requests


def test_optional_task_schema_and_social_norm_preserve_the_model_answer():
    answer = wire("leave_pending", [])
    answer["social_norm"] = answer.pop("subjective_norm")
    answer["schema_version"] = TASK_DISPOSITION_VERSION
    echo = json.dumps({"inputs": {"action": "drop_goal@o1"}, "schema_version": TASK_DISPOSITION_VERSION})
    responses = [json.dumps(_payload()), echo, json.dumps(answer)]
    llm = FakeLLM(responses)
    idle = {**_habit(), "active_by_hour": {"9": {"seen": 3, "active": 0}}}
    result = run_task(llm, habit_memory=idle)
    assert result.plan.intent["kind"] == "leave_pending"
    assert result.plan.subjective_norm == answer["social_norm"]
    assert result.plan.audit["repair_requests"] == 1 and not result.plan.audit["repair_changed_choice"]
    assert not result.bundle.active
    payload = sent(llm, 1)
    for bad in [
        {**answer, "schema_version": "other"},
        {**answer, "subjective_norm": 0.2},
        {**answer, "subjective_norm": True, "social_norm": 1},
        {**answer, "extra": "invented"},
        {**answer, "additional_apps": [SOCIAL]},
        {**answer, "confidence": 0.01},
        {k: v for k, v in answer.items() if k != "perceived_control"},
    ]:
        with pytest.raises(ValueError):
            decode_received_plan(json.dumps(bad), None, payload, True)
    incomplete = json.dumps({k: v for k, v in answer.items() if k != "reason"})
    with pytest.raises(ValueError, match="repair changed"):
        decode_received_plan(json.dumps({**answer, "social_norm": 0.1}), incomplete, payload, True)
    with pytest.raises(ValueError, match="repair changed"):
        decode_received_plan(json.dumps({**answer, "action": "drop_goal@o1"}), incomplete, payload, True)


@pytest.mark.parametrize("action", [
    "leave_pending", "engage_goal@o1@open:" + OFFER["required_channel"], "defer_goal@o1@85",
])
def test_annotated_low_confidence_dispositions_are_accepted_on_first_reply(action):
    answer = {**wire(action, []), "confidence": 0.4, "perceived_control": 0.2}
    llm = FakeLLM([json.dumps(_payload()), json.dumps(answer)])
    idle = {**_habit(), "active_by_hour": {"9": {"seen": 3, "active": 0}}}
    result = run_task(llm, habit_memory=idle, confidence_contract="annotate_v1")
    assert len(llm.requests) == 2
    body = sent(llm, 1)
    assert body["confidence_contract"] == "annotate_v1" and body["low_confidence_threshold"] == .5
    assert "minimum_confidence" not in body
    assert result.plan.intent["kind"] == action.split("@")[0]
    assert result.plan.confidence == .4 and result.plan.perceived_control == .2
    assert result.plan.to_dict(include_audit=False)["low_confidence"] is True
    assert result.plan.audit["plan_confidence"] == .4 and result.plan.audit["repair_requests"] == 0
    for changed in [
        {**answer, "confidence": 1.1}, {**answer, "confidence": True},
        {**answer, "action": "drop_goal@o99"}, {**answer, "action": "defer_goal@o1@99999"},
    ]:
        with pytest.raises(ValueError):
            decode_received_plan(json.dumps(changed), None, body, True)
    with pytest.raises(ValueError):
        decode_received_plan("???", None, body, True)
    broken = json.dumps({k: v for k, v in answer.items() if k != "reason"})
    for changed in [{**answer, "confidence": .8}, {**answer, "action": "drop_goal@o1"}]:
        with pytest.raises(ValueError, match="repair changed"):
            decode_received_plan(json.dumps(changed), broken, body, True)


def test_low_confidence_deferral_survives_unknown_ordinary_activity():
    answer = {**wire("defer_goal@o1@85", []), "confidence": .4}
    llm = FakeLLM([json.dumps(_payload()), json.dumps(answer), json.dumps(ordinary("open:invented"))])
    with pytest.raises(HourlyIntentionPlanError) as error:
        run_task(llm, confidence_contract="annotate_v1")
    audit = error.value.audit
    assert audit["validated_task_intent"]["next_review_at_sim_hour"] == 85
    assert audit["low_confidence"] is True and audit["plan_confidence"] == .4
    assert audit["task_phone_resolution"]["status"] == "technical_failure"


@pytest.mark.parametrize("confidence", [.5, .8])
def test_confident_resident_executes_the_same_action_with_both_contracts(confidence):
    answer = {**wire("engage_goal@o1@open:" + OFFER["required_channel"], []), "confidence": confidence}
    clients = [FakeLLM([json.dumps(_payload()), json.dumps(answer)]) for _ in range(2)]
    old = run_task(clients[0])
    new = run_task(clients[1], confidence_contract="annotate_v1")
    assert new.plan.intent == old.plan.intent and new.bundle == old.bundle
    assert old.plan.confidence == new.plan.confidence == confidence and not new.plan.audit["low_confidence"]
    assert clients[0].calls == clients[1].calls == 2
