"""Exercise the real hourly decision, repair, ledger and evidence checker without a provider."""
from copy import deepcopy
from dataclasses import replace
import json

import pytest

from check_hourly_choice_evidence import request_payload
from check_hourly_intention_run import check_plan_calls, decode_received_plan
from proto.app_entry import RESIDENT_DECISION_PLAN_VERSION
from proto.app_entry.intention_contract import TASK_DISPOSITION_VERSION
from proto.hourly_intention import IntentionLedger
from test_activity_noticeboard import scheduled
from test_hourly_intention_execution import resident, run_task
from test_phone_use_decision import wire


BARE = "check_noticeboard"


@pytest.fixture
def noticeboard_hour(resident, monkeypatch, tmp_path):
    step, data, llm, helper = resident
    monkeypatch.delenv("PROTO_SCHEDULED_LOGIN_HOUR")
    monkeypatch.setenv("PROTO_GOAL_CONTINUITY", "persistent")
    monkeypatch.setenv("PROTO_TASK_PHONE_POLICY", "separate")
    monkeypatch.setenv("PROTO_HOURLY_CONFIDENCE_CONTRACT", "annotate_v1")
    monkeypatch.setenv("PROTO_APP_ENTRY_PLAN_PROMPT_VERSION", RESIDENT_DECISION_PLAN_VERSION)
    data["proto_app_entry_habit_memory"]["active_by_hour"]["9"] = {"seen": 3, "active": 0}
    original_llm = llm.atext_request

    def run(scenarios, repair=None, initial=BARE, omit_field=None, extra_fields=None):
        ledger = IntentionLedger()
        for index, scenario in enumerate(scenarios):
            task = replace(scheduled(scenario), task_id=f"lookup-{index}")
            ledger.publish(task, source="scheduled_login", sim_hour=80)
        data["proto_goal_state_json"] = ledger.state
        packets = []
        first = {**wire(initial, []), "reason": "我想看看公告栏。", "confidence": 0.32}
        first.update(extra_fields or {})
        if omit_field:
            del first[omit_field]

        async def answer(*, dialog, **kwargs):
            body = request_payload({"messages": dialog})
            if body.get("schema_version") != TASK_DISPOSITION_VERSION:
                return await original_llm(dialog=dialog, **kwargs)
            packets.append(body)
            if len(packets) == 1 or repair is None:
                return json.dumps(first)
            return json.dumps(repair(body, first))

        monkeypatch.setattr(llm, "atext_request", answer)
        step(3, 9, BARE)
        # A second scheduler visit in the same hour cannot choose or settle a second item.
        saved = deepcopy(data["proto_goal_state_json"])
        step(3, 9, BARE)
        assert saved == data["proto_goal_state_json"]
        rows = [json.loads(line) for path in tmp_path.glob("*.jsonl") for line in path.read_text().splitlines()]
        route, = [r for r in rows if r["kind"] == "hourly_intention"]
        check_plan_calls(rows, route)
        assert not helper.requests and not route["task_started"]
        offers = saved["opportunities"]
        return route, offers, packets, first, rows

    return run


@pytest.mark.parametrize("scenarios", [["urgency_tomorrow"], ["original", "urgency_tomorrow"]])
def test_one_advertised_board_binds_the_first_reply_and_executes_once(noticeboard_hour, scenarios):
    route, offers, packets, first, rows = noticeboard_hour(scenarios)
    assert route["executed_choice"] == BARE and not route["technical_failure"]
    packet, = packets
    token, = [a for a in packet["actions"] if a.startswith(BARE + "@")]
    oid = packet["targets"][token.split("@")[1]]
    assert len(offers) == len(scenarios)
    assert route["raw_choice"]["opportunity_id"] is None
    assert route["accepted_choice"]["opportunity_id"] == oid
    assert route["low_confidence"] and route["plan_confidence"] == first["confidence"]
    assert route["noticeboard_result"] == offers[oid]["noticeboard_result"]
    assert all(o["status"] == "offered" for k, o in offers.items() if k != oid)
    validation, = [r for r in rows if r["kind"] == "intent_validation"]
    assert validation["noticeboard_target_resolution"] == "unique_option"
    transport, = [r for r in rows if (r["module"], r["kind"]) == ("app_plan", "response")]
    assert json.loads(transport["raw"]) == first
    old_packet = dict(packet)
    assert old_packet.pop("noticeboard_target_contract") == "menu_target_v1"
    with pytest.raises(ValueError):
        decode_received_plan(json.dumps(first), None, old_packet, compact=True)


@pytest.mark.parametrize("reply_format", ["target", "action", "full"])
def test_two_boards_ask_for_one_identifier_and_execute_only_the_named_target(noticeboard_hour, reply_format):
    def choose_second(clarification, first):
        token = clarification["actions"][-1]
        if reply_format == "target":
            return {"target": token.split("@")[1]}
        return {**(first if reply_format == "full" else {}), "action": token}

    route, offers, packets, first, rows = noticeboard_hour(["urgency_tomorrow", "walk_45min_tomorrow"], choose_second)
    packet, clarification = packets
    targets = [a for a in packet["actions"] if a.startswith(BARE + "@")]
    assert len(targets) == 2 and clarification["actions"] == targets
    assert clarification["repair_field"] == "noticeboard_target"
    chosen = packet["targets"][targets[-1].split("@")[1]]
    assert route["executed_choice"] == BARE and not route["technical_failure"]
    assert route["plan_confidence"] == first["confidence"]
    assert route["accepted_choice"]["reason"] == first["reason"]
    assert route["noticeboard_result"] == offers[chosen]["noticeboard_result"]
    assert route["noticeboard_result"]["opportunity_id"] == chosen
    assert all(o["status"] == "offered" for k, o in offers.items() if k != chosen)
    validation, = [r for r in rows if r["kind"] == "intent_validation"]
    assert validation["noticeboard_target_resolution"] == "clarified"


@pytest.mark.parametrize("replacement", [
    {"action": BARE}, {"action": BARE + "@o99"}, {"action": "leave_pending"},
    {"reason": "不同的理由"}, {"confidence": .9}, {"additional_apps": ["communication_social_context"]},
])
def test_ambiguous_answer_cannot_change_earlier_commitments_or_guess_a_target(noticeboard_hour, replacement):
    def changed_answer(clarification, first):
        return {**first, "action": clarification["actions"][-1], **replacement}

    route, offers, packets, _, _ = noticeboard_hour(["urgency_tomorrow", "urgency_tomorrow"], changed_answer)
    assert len(packets) == 2
    assert route["technical_failure"] and route["executed_choice"] is None
    assert "noticeboard_result" not in route
    assert all(o["status"] == "offered" for o in offers.values())


@pytest.mark.parametrize("scenario,initial", [("original", BARE), ("urgency_tomorrow", BARE + "@o99")])
def test_no_board_or_an_explicit_invalid_identifier_never_executes(noticeboard_hour, scenario, initial):
    route, offers, _, _, _ = noticeboard_hour([scenario], initial=initial)
    assert route["technical_failure"] and route["executed_choice"] is None
    assert all("noticeboard_result" not in o for o in offers.values())


@pytest.mark.parametrize("boards,reply_with_alias", [(1, True), (1, False), (2, True)])
def test_general_repair_can_complete_a_missing_score_and_legal_target(noticeboard_hour, boards, reply_with_alias):
    def repair(packet, first):
        legal = [a for a in packet["actions"] if a.startswith(BARE + "@")]
        return {**first, "action": legal[-1] if reply_with_alias else BARE, "perceived_control": .41}

    route, offers, packets, first, _ = noticeboard_hour(
        ["urgency_tomorrow"] * boards, repair=repair, omit_field="perceived_control",
    )
    initial, followup = packets
    targets = [a for a in initial["actions"] if a.startswith(BARE + "@")]
    assert followup.get("repair_field") == "noticeboard_target_and_format"
    assert followup["noticeboard_actions"] == targets
    selected = targets[-1]
    oid = initial["targets"][selected.split("@")[1]]
    assert route["executed_choice"] == BARE
    assert route["noticeboard_result"] == offers[oid]["noticeboard_result"]
    assert route["raw_choice"]["opportunity_id"] is None and route["plan_confidence"] == first["confidence"]


@pytest.mark.parametrize("replacement", [
    {"action": "leave_pending"}, {"action": BARE}, {"action": BARE + "@o99"},
    {"confidence": .93}, {"reason": "另一个理由"},
])
def test_general_repair_of_missing_score_must_keep_earlier_choice_and_fields(noticeboard_hour, replacement):
    def repair(packet, first):
        selected = next(a for a in packet["actions"] if a.startswith(BARE + "@"))
        return {**first, "action": selected, "perceived_control": .41, **replacement}

    route, offers, _, _, _ = noticeboard_hour(
        ["urgency_tomorrow", "urgency_tomorrow"], repair=repair, omit_field="perceived_control",
    )
    assert route["technical_failure"] and route["executed_choice"] is None
    assert all("noticeboard_result" not in o for o in offers.values())


@pytest.mark.parametrize("initial", [BARE + "@o1", BARE + "@o99"])
def test_general_repair_may_not_replace_an_explicit_identifier(noticeboard_hour, initial):
    def change_target(_packet, first):
        return {**first, "action": BARE + "@o2", "perceived_control": .41}

    route, offers, _, _, _ = noticeboard_hour(
        ["urgency_tomorrow", "urgency_tomorrow"], repair=change_target,
        initial=initial, omit_field="perceived_control",
    )
    assert route["technical_failure"] and route["executed_choice"] is None
    assert all("noticeboard_result" not in o for o in offers.values())


@pytest.mark.parametrize("target_reply", [
    {"target": "o99"}, {"target": None}, {"target": "o2", "action": BARE + "@o1"},
    {"target": "o2", "confidence": .93},
])
def test_target_only_clarification_rejects_invented_or_conflicting_fields(noticeboard_hour, target_reply):
    route, offers, _, _, _ = noticeboard_hour(
        ["urgency_tomorrow", "walk_45min_tomorrow"], repair=lambda packet, first: target_reply,
    )
    assert route["technical_failure"] and route["executed_choice"] is None
    assert all("noticeboard_result" not in o for o in offers.values())


@pytest.mark.parametrize("extra_fields", [
    {"intent": {"kind": "leave_pending"}},
    {"intent": {"kind": BARE, "opportunity_id": "different-opportunity"}},
    {"intent": {"kind": BARE, "next_review_at_sim_hour": 89}},
])
def test_repair_may_not_discard_a_conflicting_first_intent(noticeboard_hour, extra_fields):
    def drop_conflict(packet, first):
        reply = dict(first)
        del reply["intent"]
        reply["action"] = next(a for a in packet["actions"] if a.startswith(BARE + "@"))
        return reply

    route, offers, _, _, _ = noticeboard_hour(
        ["urgency_tomorrow"], repair=drop_conflict, extra_fields=extra_fields,
    )
    assert route["technical_failure"] and route["executed_choice"] is None
    assert all("noticeboard_result" not in o for o in offers.values())
