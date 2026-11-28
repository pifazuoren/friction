"""Check the same offline option in both urgency arms, including its actual execution."""
from copy import deepcopy
import json

import pytest

from check_hourly_intention_run import check_goal_step, decode_received_plan
from proto.activity_noticeboard import NOTICEBOARD_SOURCE
from proto.app_entry import RESIDENT_DECISION_PLAN_VERSION
from proto.app_entry.intention_contract import TASK_DISPOSITION_VERSION, compact_menu
from proto.hourly_intention import IntentionLedger
from proto.runtime import scheduled_login_for_day
from test_hourly_intention_execution import resident, run_task
from test_hourly_intention_state import intent
from test_persistent_goals import observation
from test_phone_use_decision import SOCIAL, wire


def scheduled(scenario):
    return scheduled_login_for_day(hour=9, agent_id=3, day=3, tick_seconds=32401, env={}, existing_task=None,
                                   last_scheduled_day=-1, scenario=scenario)


def actions(ledger, hour):
    return compact_menu(observation(ledger, hour), TASK_DISPOSITION_VERSION, ["public_service_context"])["actions"]


def test_walking_cost_changes_only_one_duration_in_the_task():
    short = scheduled("urgency_tomorrow").to_dict()
    long = scheduled("walk_45min_tomorrow").to_dict()
    assert short["visible_description"].count("15分钟") == 1
    assert long == {**short, "visible_description": short["visible_description"].replace("15分钟", "45分钟")}


@pytest.mark.parametrize(("scenario", "minutes"), [
    ("urgency_tomorrow", 15), ("urgency_40min", 15), ("walk_45min_tomorrow", 45),
])
def test_noticeboard_resolves_an_existing_goal_without_another_login(monkeypatch, scenario, minutes):
    monkeypatch.setenv("PROTO_GOAL_CONTINUITY", "persistent")
    ledger = IntentionLedger()
    task = scheduled(scenario)
    assert task.location_information_source == NOTICEBOARD_SOURCE and f"往返约{minutes}分钟" in task.visible_description
    offer = ledger.publish(task, source="scheduled_login", sim_hour=81)
    oid = offer["opportunity_id"]
    assert "check_noticeboard@o1" in actions(ledger, 81)
    ledger.apply(intent("engage_goal", oid=oid), sim_hour=81)
    ledger.settle(success=False, operation_started=True, episode_id="prior-login")
    gid = ledger.goal["goal_id"]
    ledger.schedule_retry(88, sim_hour=81, max_defer_hours=24)
    with pytest.raises(ValueError):
        ledger.apply(intent("check_noticeboard", gid=gid), sim_hour=82)
    assert "check_noticeboard@g1" in actions(ledger, 88)
    assert ledger.apply(intent("check_noticeboard", gid=gid), sim_hour=88) is None
    closed = ledger.state["goal"]
    assert (closed["decision_index"], closed["operation_attempt_count"], closed["last_episode_ids"]) == (1, 1, ["prior-login"])
    assert closed["noticeboard_result"] == ledger.state["opportunities"][oid]["noticeboard_result"]
    assert closed["noticeboard_result"]["round_trip_minutes"] == minutes
    assert closed["status"] == "resolved_offline" and ledger.visible(89) == []
    with pytest.raises(ValueError):
        ledger.apply(intent("check_noticeboard", gid=gid), sim_hour=89)


@pytest.mark.parametrize("scenario,source", [("original","scheduled_login"),("location_unknown","scheduled_login"),
                                              ("urgency_40min","natural_context")])
def test_task_without_posted_location_never_offers_or_executes_lookup(monkeypatch, scenario, source):
    monkeypatch.setenv("PROTO_GOAL_CONTINUITY", "persistent")
    ledger = IntentionLedger()
    task = scheduled(scenario)
    if source == "scheduled_login":
        assert "location_information_source" not in task.to_dict()
    oid = ledger.publish(task, source=source, sim_hour=81)["opportunity_id"]
    assert "check_noticeboard@o1" not in actions(ledger, 82)
    with pytest.raises(ValueError):
        ledger.apply(intent("check_noticeboard", oid=oid), sim_hour=82)
    assert ledger.goal is None and ledger.state["opportunities"][oid]["status"] == "offered"


@pytest.mark.parametrize("valid_ordinary", [True, False])
@pytest.mark.parametrize(("scenario", "minutes"), [("urgency_40min", 15), ("walk_45min_tomorrow", 45)])
def test_actual_forward_records_location_even_if_the_later_phone_choice_fails(
    resident, monkeypatch, tmp_path, valid_ordinary, scenario, minutes,
):
    step, data, llm, helper = resident
    for key, value in {
        "PROTO_GOAL_CONTINUITY": "persistent", "PROTO_TASK_PHONE_POLICY": "separate",
        "PROTO_APP_ENTRY_PLAN_PROMPT_VERSION": RESIDENT_DECISION_PLAN_VERSION,
        "PROTO_SCHEDULED_LOGIN_SCENARIO": scenario,
    }.items():
        monkeypatch.setenv(key, value)
    original = llm.atext_request
    packets = []
    reply = wire("check_noticeboard@o1", [])
    async def respond(*, dialog, **kwargs):
        raw = dialog[1]["content"]
        packet = json.loads(raw[raw.index("{"):])
        if packet.get("schema_version") == TASK_DISPOSITION_VERSION:
            packets.append(packet)
            return json.dumps(reply)
        if packet.get("schema_version") == "ordinary_activity_after_task_v1":
            return json.dumps(dict(action="open:" + (SOCIAL if valid_ordinary else "invented"),
                                   additional_apps=[], reason="同家人联系。"))
        return await original(dialog=dialog, **kwargs)
    llm.atext_request = respond
    before = deepcopy(data["helplessness_score"])
    step(3, 9, "check_noticeboard")
    packet, = packets
    assert "check_noticeboard@o1" in packet["actions"]
    parsed = decode_received_plan(json.dumps(reply), None, packet, True)
    events = [json.loads(line) for path in tmp_path.glob("*.jsonl") for line in path.read_text().splitlines()]
    route, = [e for e in events if e["kind"] == "hourly_intention"]
    assert route["accepted_choice"] == parsed["intent"] and route["executed_choice"] == "check_noticeboard"
    assert route["technical_failure"] is (not valid_ordinary) and route["task_started"] is False
    assert route["task_phone_resolution"]["status"] == ("ordinary_active" if valid_ordinary else "technical_failure")
    result = route["noticeboard_result"]
    assert result == dict(source="community_noticeboard", sim_hour=81, opportunity_id=route["opportunity_id"],
                          task_id=route["goal_state_after"]["linked_task_id"], round_trip_minutes=minutes, place="社区活动中心一楼大厅")
    assert data["proto_goal_state_json"]["goal"]["noticeboard_result"] == result
    assert check_goal_step(route, route["goal_state_after"], packet["inputs"], None, True) is None
    forged = {**route, "noticeboard_result": {**result, "task_id": "unrelated"}}
    with pytest.raises(ValueError, match="receipt"):
        check_goal_step(forged, route["goal_state_after"], packet["inputs"], None, True)
    wrong_time = {**result, "round_trip_minutes": 15 if minutes == 45 else 45}
    forged_goal = {**route["goal_state_after"], "noticeboard_result": wrong_time}
    forged = {**route, "noticeboard_result": wrong_time, "goal_state_after": forged_goal}
    with pytest.raises(ValueError, match="receipt"):
        check_goal_step(forged, forged_goal, packet["inputs"], None, True)
    assert not data["recent_episode_buffer"] and not helper.requests and data["helplessness_score"] == before
    assert not any(e["module"] in {"strategy","helper","outcome"} for e in events)


def test_offline_lookup_token_is_bound_to_its_own_advertised_target(monkeypatch):
    from dataclasses import replace
    from test_phone_use_decision import _habit, run_hour, sent
    from test_task_phone import replies

    monkeypatch.setenv("PROTO_GOAL_CONTINUITY", "persistent")
    ledger = IntentionLedger()
    allowed = ledger.publish(scheduled("urgency_tomorrow"), source="scheduled_login", sim_hour=81)
    other = ledger.publish(replace(scheduled("original"), task_id="unrelated"), source="scheduled_login", sim_hour=81)
    obs = observation(ledger, 81)
    menu = compact_menu(obs, TASK_DISPOSITION_VERSION, ["public_service_context"])
    aliases = {target: alias for alias, target in menu["targets"].items()}
    token = "check_noticeboard@" + aliases[allowed["opportunity_id"]]
    wrong = "check_noticeboard@" + aliases[other["opportunity_id"]]
    assert token in menu["actions"] and wrong not in menu["actions"]
    llm = replies(token)
    run_hour(llm, tick_seconds=9*3600+1, available_opportunities=ledger.visible(81), persistent_goals=True,
             habit_memory={**_habit(), "active_by_hour":{"9":{"seen":3,"active":0}}}, task_phone_policy="separate")
    body = sent(llm, 1)
    with pytest.raises(ValueError):
        decode_received_plan(json.dumps(wire(wrong, [])), None, body, True)
    with pytest.raises(ValueError):
        ledger.apply(intent("check_noticeboard", oid=other["opportunity_id"]), sim_hour=81)
