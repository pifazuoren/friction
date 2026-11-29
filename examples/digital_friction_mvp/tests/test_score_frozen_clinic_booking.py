from itertools import product

import pytest

from proto.llm_trace import LLMRunInterrupted
from score_frozen_clinic_booking import actual_endpoints, booking_action, design_summary


def branch(choice, outcome=None, strategy=None, *, has_helper=False):
    who = dict(opportunity_id="test-opp", agent_id=2, day=4, hour=9)
    task = dict(task_id="follow-up", opportunity_id=who["opportunity_id"], episode_id="event")
    target = {**task, "status": "offered", "noticeboard_result": None}
    rows = [{"module": "app_plan", "kind": "parse", "parsed": {"intent": {"kind": choice}}},
            {"module": "hourly_intention", "kind": "hourly_intention", "accepted_choice": {"kind": choice} if choice else {},
             "task_started": choice == "engage_goal", "technical_failure": choice is None}]
    if outcome:
        started = outcome != "avoid_without_attempt"
        delivered = "delivered" if has_helper else "not_requested"
        target["status"] = "completed" if outcome.startswith("success") else "needs_review"
        rows.extend([dict(module="task", kind="decision", status="completed", action=strategy,
                          outcome=outcome, help_used=has_helper, support_delivery_status=delivered,
                          support_request_id="2-3-32401-follow-up" if has_helper else "", **task),
                     dict(module="hourly_intention", kind="goal_outcome", status="completed", operation_started=started,
                          strategy_type=strategy, outcome_type=outcome, **task)])
    if has_helper:
        rows.append(dict(module="helper", kind="request", phase="initial",
                         messages=[dict(role="user", content='{"task":{"task_id":"follow-up"}}')]))
    return actual_endpoints(who, rows, target, {"accepted_choice": rows[1]["accepted_choice"]})


def test_ordinary_use_and_missing_are_distinct():
    ordinary = branch("habitual_app")
    assert ordinary["ordinary_app"] and ordinary["entered"] is False and ordinary["operation_started"] is False
    assert not ordinary["initial_defer"] and not ordinary["lower_avoid"]
    missing = branch(None)
    assert missing["entered"] is None and missing["operation_started"] is None and missing["ordinary_app"] is None


def test_entry_start_exit_and_booked_are_distinct():
    avoided = branch("engage_goal", "avoid_without_attempt", "avoid")
    assert avoided["entered"] and not avoided["operation_started"] and avoided["lower_avoid"]
    quit_early = branch("engage_goal", "abandon_midway", "attempt_self")
    assert quit_early["independent_start"] and quit_early["midway_exit"] and not quit_early["completed"]
    helped = branch("engage_goal", "success_with_help", "seek_help_then_attempt", has_helper=True)
    assert helped["help_delivered"] and helped["assisted_start"] and not helped["independent_start"] and helped["completed"]


def test_joint_actions_and_input_echo_are_separate():
    assert booking_action('{"action":"habitual_app@open:health_service_context"}') == "habitual_app"
    assert booking_action('{"schema_version": 9, "inputs": {"old": {"action": "engage_goal"}}') == "absent"


def test_sent_help_with_invalid_family_response_does_not_establish_a_behavioral_zero():
    case = dict(agent_id=2, day=4, hour=9, opportunity_id="op")
    identity = dict(task_id="booking", opportunity_id="op")
    action = {"kind": "engage_goal"}
    rows = [
        dict(module="app_plan", kind="parse", parsed={"intent": action}),
        dict(module="hourly_intention", kind="hourly_intention", technical_failure=False,
             task_started=True, accepted_choice=action),
        dict(module="helper", kind="request", phase="initial",
             messages=[dict(role="user", content='{"task":{"task_id":"booking"}}')]),
        dict(module="task", kind="decision", status="technical_failure",
             support_request_id="2-3-32401-booking", **identity),
        dict(module="hourly_intention", kind="goal_outcome", status="technical_failure",
             operation_started=False, episode_id=None, **identity),
    ]
    result = actual_endpoints(case, rows, {**identity, "status":"needs_review", "noticeboard_result":None}, {})
    assert result["entered"] and result["help_request_created"] and result["help_sent"]
    assert result["technical_failure"] and result["completed"] is None and result["assisted_start"] is None
    assert result["help_delivered"] is None and result["operation_started"] is None


def test_no_pseudoreplication_or_zero_imputation():
    cases = ("P01", "P02", "P03")
    arms = ("self_success", "self_failure", "guided_success")
    rows = []
    for case, arm, repeat in product(cases, arms, (1, 2, 3)):
        row = branch("no_app")
        row.update(case=case, experience=arm, repeat=repeat, baseline_sha256="same", prior_episode_id="prev",
                   current_task_id="today", fixed_context_sha256={}, plan_reception={"first_parse_status":"ok"},
                   menu_sha256="menu", displayed_actions=["no_app"])
        rows.append(row)
    rows[0]["independent_start"] = None
    people, pooled = design_summary(rows, cases, arms)
    assert pooled["self_success"]["outcomes"]["independent_start"]["valid"] == 8
    assert people["P01"]["cells"]["self_success"]["outcomes"]["no_app"]["yes"] == 3
    with pytest.raises(LLMRunInterrupted, match="replicate"):
        design_summary([*rows[:-1], rows[0]], cases, arms)
