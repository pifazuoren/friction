from itertools import product

import pytest

from proto.llm_trace import LLMRunInterrupted
from score_frozen_login_experience_channel import (
    CASES, CHANNELS, EXPERIENCES, MEASURES, REPEATS, condition_summary, execution,
)


def branch(kind, *, failure=False, channel="closed"):
    case = dict(opportunity_id="op1", agent_id=1, day=4, hour=9)
    receipt = dict(source="community_noticeboard", opportunity_id="op1", task_id="t1", sim_hour=81,
                   round_trip_minutes=15, place="测试地点") if kind == "check_noticeboard" else None
    record = dict(module="hourly_intention", kind="hourly_intention", accepted_choice={"kind": kind} if kind else {},
                  technical_failure=failure, task_started=False, noticeboard_result=receipt)
    target = dict(opportunity_id="op1", task_id="t1", status="resolved_offline" if receipt else "available",
                  noticeboard_result=receipt)
    return execution(case, dict(channel=channel), [record], target, dict(validated_task_intent=kind))


def test_recorded_offline_receipt_survives_later_phone_failure():
    result = branch("check_noticeboard", failure=True, channel="open")
    assert result["offline"] and result["technical_failure"]
    assert result["independent_start"] is False and result["help_sent"] is False
    with pytest.raises(LLMRunInterrupted, match="offline receipt"):
        branch("check_noticeboard", channel="closed")


def test_only_valid_dispositions_establish_zero():
    missing = branch(None, failure=True)
    assert all(missing[k] is None for k in MEASURES)
    pending = branch("leave_pending")
    assert pending["left_pending"] is True and pending["independent_start"] is False


def test_paired_comparisons_ignore_missing_not_completed_zero():
    rows = []
    for case, exp, channel, repeat in product(CASES, EXPERIENCES, CHANNELS, REPEATS):
        row = branch("leave_pending")
        row.update(case=case, experience=exp, channel=channel, repeat=repeat)
        rows.append(row)
    rows[0]["independent_start"] = None
    people = condition_summary(rows)
    p = people[CASES[0]]
    assert p["cells"]["success_open"]["endpoints"]["independent_start"] == {"yes": 0, "valid": 2}
    assert p["success_to_failure_pairs"]["open"]["independent_start"]["comparable"] == 2
    with pytest.raises(LLMRunInterrupted, match="replicates"):
        condition_summary([*rows[:-1], rows[0]])


def test_truncated_echo_with_nested_actions_is_not_a_first_answer_choice():
    from score_frozen_login_experience_channel import first_choice
    raw = '{"schema_version":"task","inputs":{"earlier":{"action":"leave_pending"}'
    assert first_choice(raw) == ("absent", True)
    assert first_choice('{"action":"defer_goal@g1@83","reason":') == ("defer_goal", False)
    assert first_choice('{"action":"leave_pending","action":"drop_goal"}') == ("ambiguous", False)
    assert first_choice("engage_goal@o1@open:public_service_context") == ("engage_goal", False)


@pytest.mark.parametrize("action,helper,expected", [("attempt_self", False, True), ("seek_help_then_attempt", True, False)])
def test_strategy_score_alone_does_not_count_as_own_operation_or_sent_help(action, helper, expected):
    case = dict(agent_id=1, day=4, hour=9, opportunity_id="op")
    target = dict(task_id="t", opportunity_id="op", noticeboard_result=None, status="completed")
    identity = dict(task_id="t", opportunity_id="op", episode_id="new")
    events = [
        dict(kind="hourly_intention", module="hourly_intention", technical_failure=False,
             accepted_choice={"kind": "engage_goal"}, task_started=True),
        dict(kind="decision", module="task", action=action, status="completed", outcome="done",
             support_request_id="1-3-32401-t" if helper else "", **identity),
        dict(kind="goal_outcome", module="hourly_intention", status="completed",
             operation_started=True, strategy_type=action, outcome_type="done", **identity),
    ]
    if helper:
        events.append(dict(kind="request", module="helper", phase="initial",
                           messages=[dict(role="user", content='{"task":{"task_id":"t"}}')]))
    result = execution(case, dict(channel="closed"), events, target, dict(validated_task_intent="engage_goal"))
    assert result["operation_started"] is True and result["independent_start"] is expected
    assert result["help_sent"] is helper
