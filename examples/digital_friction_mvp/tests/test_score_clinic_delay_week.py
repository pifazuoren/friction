import json
from collections import Counter
from itertools import product

import pytest

from clinic_delay_intervention import previous_booking
from proto.hourly_intention import opportunity_id_for_task
from proto.llm_trace import LLMRunInterrupted
import score_clinic_delay_week as score


def wire(packet):
    return [{"role":"user","content":json.dumps(packet, ensure_ascii=False)}]


def test_continue_menu_links_the_current_goal_to_its_own_opportunity():
    menu = {"inputs": {"current_intention": {"opportunity_id": "booking", "goal_id": "active"}},
            "targets": {"g1": "active", "o2": "other"},
            "actions": ["leave_pending", "continue_goal@g1@open:health_service_context", "drop_goal@o2"]}
    assert score.menu_has_booking(menu, "booking")
    assert not score.menu_has_booking(menu, "other")
    assert not score.menu_has_booking({**menu, "inputs": {}}, "booking")
    assert not score.menu_has_booking({**menu, "actions": ["drop_goal@g1"]}, "booking")
    assert score.menu_has_booking(None, "booking") is None


def test_memory_exposure_requires_matching_facts_or_an_identifiable_reference():
    ep = previous_booking(1,"guided_success")
    req = lambda p: {"messages":wire(p)}
    assert score.episode_exposure(req({"family_average":0.6}),ep) == "no_identifiable_reference"
    assert score.episode_exposure(req({"related_ids":[ep["episode_id"]]}),ep) == "text_reference"
    assert score.episode_exposure(req({"past":[ep]}),ep) == "structured_facts"
    with pytest.raises(LLMRunInterrupted, match="contradicted"):
        score.episode_exposure(req({"past":[{**ep, "outcome_type":"failure_after_attempt"}]}),ep)


def test_wrong_task_and_missing_plan_do_not_turn_into_booking_avoidance(monkeypatch):
    monkeypatch.setattr(score, "check_plan_calls", lambda *args:None)
    ep = previous_booking(1, "self_success")
    target = "clinic_delay_followup_p01"
    focal = opportunity_id_for_task(target)
    fixture = dict(agent_id=1,day=7,hour=9,task_id=target,opportunity_id=focal)
    ledger = {"opportunities": {focal:{"status":"offered","source":"clinic_booking","template":{"task_id":target}}}}
    plan = dict(module="app_plan",kind="request",phase="initial",messages=wire({
        "targets":{"o1":focal,"o2":"another"},"actions":["engage_goal@o1","engage_goal@o2"],
        "inputs":{"available_opportunities":[{"opportunity_id":focal},{"opportunity_id":"another"}]}}))
    route = dict(module="hourly_intention",kind="hourly_intention",agent_id=1,talkingdata_day=7,hour=9,
        status="accepted", technical_failure=False,accepted_choice={"kind":"engage_goal","opportunity_id":"another"},
        task_started=True,task_id="unrelated",opportunity_id="another")
    other = dict(module="task",kind="decision",task_id="unrelated",opportunity_id="another",outcome="success_self")
    r = score.disposition([plan,route,other],ledger,fixture,"self_success",ep)
    assert r["target_actionable"] and r["measurement_status"] == "other_task_selected"
    assert r["entered"] is r["success"] is r["lower_avoid"] is False
    missing = dict(route,technical_failure=True,status="technical_failure",accepted_choice=None)
    r = score.disposition([missing],ledger,fixture,"self_success",ep)
    assert r["measurement_status"] == "missing_plan" and r["entered"] is r["success"] is r["lower_avoid"] is None


def test_matching_scoring_reports_only_observed_pairs():
    people = (1,2)
    rows = []
    for day, arm, person in product(score.DAYS, score.ARMS, people):
        known = not (arm == "self_failure" and person==2)
        value = (arm == "guided_success" and person==1) if known else None
        rows.append(dict(day=day,agent_id=person,arm=arm,exposure={},samples={},strategy_source=None,
                         technical_failure=not known,measurement_status="test",target_actionable=True,
                         settlement=None,**{k:value for k in score.ENDPOINTS}))
    result = score.paired(rows,people)
    assert result["5"]["paired"]["self_failure_to_guided_success"]["success"] == {
        "different":1,"comparable":1,"increase":1,"decrease":0}
    assert result["7"]["by_experience"]["self_failure"]["endpoints"]["success"]["valid"] == 1
    difference = score.delay_comparison(rows)
    assert difference["change_in_paired_arm_contrast"]["self_failure_to_guided_success"]["success"] == {
        "complete_people":1,"net_additional_at_24h":1,"net_additional_at_72h":1,"difference_in_net_counts":0}
    with pytest.raises(LLMRunInterrupted, match="Incomplete"):
        score.paired(rows[:-1],people)


def test_count_repeated_exposure_by_resident_hours_without_double_counting_modules():
    history = [
        dict(day=4,hour=9,asked=["app_needs","app_plan"],facts=[],reference=["app_plan"]),
        dict(day=5,hour=8,asked=["app_needs","app_plan"],facts=["app_needs","app_plan"],reference=[]),
        dict(day=5,hour=9,asked=["app_plan"],facts=["app_plan"],reference=[])]
    result = score.exposure_before(history,5)
    assert result["intervening_scheduled_main_hours"] == 2
    assert result["hours_with_identifiable_facts"] == result["hours_with_only_reference"] == 1
    assert result["gap_from_last_fact_exposure_hours"] == 1
    assert result["per_module"]["app_plan"] == {"hours_reached":2,"hours_with_facts":1}


def test_individual_coverage_adds_common_hours_and_uses_exact_thresholds():
    ledger = {}
    for actor in score.IDS:
        ledger["common",actor] = Counter(accepted=9)
        for arm in score.ARMS:
            ledger[arm,actor] = Counter(accepted=87)
    ledger["self_success",4] = Counter(accepted=77,technical_failure=10)
    ledger["self_success",5] = Counter(accepted=78,technical_failure=9)
    result = score.resident_coverage(ledger)["self_success"]
    assert result["overall"]["accepted"] == 941 and result["overall"]["meets_95_percent"]
    assert result["by_person"]["P04"]["accepted"] == 86 and not result["by_person"]["P04"]["meets_90_percent"]
    assert result["by_person"]["P05"]["meets_90_percent"] and not result["by_person"]["P05"]["meets_95_percent"]
    assert result["residents_meeting_95_percent"] == 8 and result["residents_meeting_90_percent"] == 9


@pytest.mark.parametrize("size", [1, 10, 27, 30])
def test_delayed_comparisons_and_coverage_use_the_assigned_panel(size):
    # Sparse IDs leave helper IDs between residents. Rank order is shared across arms.
    people = tuple(2 * rank for rank in range(1, size + 1))
    ledger = {("common", p): Counter(accepted=9) for p in people}
    ledger.update({(arm, p): Counter(accepted=87) for arm, p in product(score.ARMS, people)})
    ledger["self_failure", people[-1]] = Counter(accepted=77, technical_failure=10)
    coverage = score.resident_coverage(ledger, people)["self_failure"]
    assert coverage["overall"]["scheduled"] == 96 * size
    assert coverage["overall"]["accepted"] == 96 * size - 10
    assert coverage["residents_meeting_90_percent"] == size - 1

    rows = []
    for day, arm, person in product(score.DAYS, score.ARMS, people):
        unknown = day == 5 and arm == "self_failure" and person == people[-1]
        endpoints = {k: (None if unknown else arm == "guided_success") for k in score.ENDPOINTS}
        rows.append(dict(day=day, arm=arm, agent_id=person, exposure={}, samples={}, strategy_source=None,
                         technical_failure=unknown, measurement_status="fixture", target_actionable=True,
                         settlement=None, **endpoints))
    report = score.paired(rows, people)
    assert report["5"]["by_experience"]["self_failure"]["scheduled"] == size
    assert report["5"]["paired"]["self_failure_to_guided_success"]["success"]["comparable"] == size - 1
    assert score.delay_comparison(rows, people)["change_in_paired_arm_contrast"][
        "self_failure_to_guided_success"]["success"]["complete_people"] == size - 1

    rows[-1]["agent_id"] = people[-1] + 1
    with pytest.raises(LLMRunInterrupted, match="Incomplete"):
        score.delay_comparison(rows, people)
    ledger["self_failure", people[-1] + 1] = ledger.pop(("self_failure", people[-1]))
    with pytest.raises(LLMRunInterrupted, match="Incomplete"):
        score.resident_coverage(ledger, people)


def test_hourly_evidence_requires_all_residents_and_keeps_helpers_out_of_the_panel(tmp_path):
    trace = tmp_path / "trace"
    trace.mkdir()
    path = trace / "native.jsonl"
    residents, helpers = (11, 28), (3, 8)
    rows = [dict(agent_id=i, talkingdata_day=5, hour=9, module="hourly_intention", code_hash="sealed")
            for i in residents]
    helper = dict(agent_id=8, talkingdata_day=5, hour=9, module="helper", code_hash="sealed")

    def write(records):
        path.write_text("".join(json.dumps(row) + "\n" for row in records))

    write([*rows, helper])
    assert set(score.people_rows(tmp_path, 5, 9, residents, helpers, source_hash="sealed")) == set(residents)
    write([rows[0], helper])
    with pytest.raises(LLMRunInterrupted, match="does not cover"):
        score.people_rows(tmp_path, 5, 9, residents, helpers)
    write([*rows, {**helper, "module": "hourly_intention"}])
    with pytest.raises(LLMRunInterrupted, match="outside"):
        score.people_rows(tmp_path, 5, 9, residents, helpers)
    with pytest.raises(LLMRunInterrupted, match="Missing native ledger"):
        score.index_residents([{"id": 11}, {"id": 11}], residents, "Missing native ledger export", key="id")


def test_empty_certified_tape_has_zero_physical_costs(tmp_path):
    from proto.branch_replies import _digest
    tape = tmp_path / "answers.jsonl"
    tape.write_text(json.dumps(dict(completed_requests=0, records_sha256=_digest([]))) + "\n")
    provider = score.ProviderAccounting(tmp_path, tape, (11, 28), historical_record_count=0).result()
    assert provider["physical_tokens"] == dict(prompt_tokens=0, completion_tokens=0, total_tokens=0)
    assert provider["actual_http_attempts"] == provider["verified_new_answers"] == 0
    with pytest.raises(LLMRunInterrupted, match="record count"):
        score.ProviderAccounting(tmp_path, tape, (11, 28), historical_record_count=1)
