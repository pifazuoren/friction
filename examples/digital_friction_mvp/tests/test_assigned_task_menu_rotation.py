"""An assigned display order changes only how legal task choices appear on the wire."""

from copy import deepcopy
import json

import pytest

from check_hourly_choice_evidence import request_payload
from check_hourly_intention_run import check_compact_repair_request, decode_received_plan
from proto.app_entry import RESIDENT_DECISION_PLAN_VERSION
from proto.app_entry.intention_contract import TASK_DISPOSITION_VERSION, assigned_task_menu_rotation
from test_hourly_intention_execution import resident, run_task
from test_task_phone import FakeLLM, _habit, _payload, run_task as simulate_task_hour, sent, wire


@pytest.mark.parametrize("rotation", [0, 1, 2])
@pytest.mark.parametrize("choice", ["leave_pending", "engage_goal", "defer_goal"])
def test_assigned_order_routes_an_uncertain_choice_in_native_forward(
    resident, monkeypatch, tmp_path, rotation, choice
):
    step, data, llm, helper = resident
    monkeypatch.setenv("PROTO_APP_ENTRY_PLAN_PROMPT_VERSION", RESIDENT_DECISION_PLAN_VERSION)
    monkeypatch.setenv("PROTO_TASK_PHONE_POLICY", "separate")
    monkeypatch.setenv("PROTO_HOURLY_CONFIDENCE_CONTRACT", "annotate_v1")
    data["proto_app_entry_habit_memory"]["active_by_hour"]["9"] = {"seen": 3, "active": 0}
    previous = llm.atext_request
    displayed = []

    async def respond(*, dialog, **settings):
        body = request_payload({"messages": dialog})
        if body.get("schema_version") != TASK_DISPOSITION_VERSION:
            return await previous(dialog=dialog, **settings)
        displayed.append(body)
        select = (
            "defer_goal@o1@85"
            if choice == "defer_goal"
            else next(a for a in body["actions"] if a.split("@")[0] == choice)
        )
        return json.dumps({**wire(select, []), "confidence": 0.4})

    monkeypatch.setattr(llm, "atext_request", respond)
    with assigned_task_menu_rotation(rotation):
        step(3, 9, choice)
    (body,) = displayed
    standard = ["leave_pending", "engage_goal@o1@open:public_service_context", "drop_goal@o1"]
    assert body["actions"] == standard[rotation:] + standard[:rotation]
    assert body["task_menu_order"] == {"version": "cyclic_v1", "rotation": rotation}
    events = [
        json.loads(line) for path in tmp_path.glob("*.jsonl") for line in path.read_text().splitlines()
    ]
    (route,) = (r for r in events if r["kind"] == "hourly_intention")
    assert route["executed_choice"] == choice and route["low_confidence"] and route["repair_count"] == 0
    assert route["task_started"] == (choice == "engage_goal")
    assert bool(helper.requests) == (choice == "engage_goal")
    if choice == "defer_goal":
        assert data["proto_goal_state_json"]["goal"]["next_review_at_sim_hour"] == 85


def test_repair_and_offline_decode_bind_the_same_order_targets_and_windows():
    response = {**wire("leave_pending", []), "confidence": 0.4}
    broken = json.dumps({k: v for k, v in response.items() if k != "reason"})
    llm = FakeLLM([json.dumps(_payload()), broken, json.dumps(response)])
    idle = {**_habit(), "active_by_hour": {"9": {"seen": 3, "active": 0}}}
    with assigned_task_menu_rotation(1):
        result = simulate_task_hour(llm, habit_memory=idle, confidence_contract="annotate_v1")
    assert result.plan.intent["kind"] == "leave_pending" and result.plan.audit["repair_requests"] == 1
    initial, repair = sent(llm, 1), sent(llm, 2)
    assert initial["actions"] == repair["actions"]
    assert initial["task_menu_order"] == repair["task_menu_order"]
    check_compact_repair_request({"messages": llm.requests[2]["dialog"]}, broken, initial)
    wrong_repair = {**repair, "task_menu_order": {"version": "cyclic_v1", "rotation": 2}}
    with pytest.raises(ValueError, match="repair prompt changed"):
        check_compact_repair_request(
            {"messages": [{"role": "user", "content": json.dumps(wrong_repair)}]}, broken, initial
        )
    raw = json.dumps(response)
    assert decode_received_plan(raw, broken, initial, True)["intent"]["kind"] == "leave_pending"
    for change in [
        {"actions": initial["actions"][::-1]},
        {"actions": initial["actions"] + [initial["actions"][0]]},
        {"targets": {"o1": "another"}},
        {"defer_options": {"o1": []}},
        {"task_menu_order": None},
        {"task_menu_order": {"version": "cyclic_v1", "rotation": True}},
        {"task_menu_order": {"version": "cyclic_v1", "rotation": len(initial["actions"])}},
        {"task_menu_order": {"version": "cyclic_v1", "rotation": 2}},
        {"task_menu_order": {"version": "other", "rotation": 1}},
        {"task_menu_order": {"version": "cyclic_v1", "rotation": 1, "actions": initial["actions"]}},
    ]:
        with pytest.raises(ValueError):
            decode_received_plan(raw, None, {**initial, **change}, True)
    old = deepcopy(initial)
    del old["task_menu_order"]
    with pytest.raises(ValueError, match="inconsistent"):
        decode_received_plan(raw, None, old, True)
    valid = FakeLLM([json.dumps(_payload()), raw])
    simulate_task_hour(valid, habit_memory=idle, confidence_contract="annotate_v1")
    assert "task_menu_order" not in sent(valid, 1)
