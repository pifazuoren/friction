"""Offline audit regressions. Fabricated receiver records are used only as test fixtures."""
import json

import pytest

from audit_pending_hours import lower_decision


def delivered_help():
    route = dict(task_started=True,tick_id="resident-clock",agent_id=1)
    req = dict(request_id="request", task_id="A", helper_agent_id=4, requester_agent_id=1,
               requested_support_style="proxy")
    reply = dict(request_id="request", helper_agent_id=4, requester_agent_id=1, responded=True,support_style="enabling")
    facts = dict(task_id="A",episode_id="A@12",strategy_type="seek_help_then_attempt",outcome_type="abandon_midway",
                 support_request_id="request",support_delivery_status="delivered")
    saved = dict(**facts,support_request=req,support_response=reply)
    common = dict(module="helper",phase="initial",call_id="call",query_id="query",tick_id=route["tick_id"],task_id="A")
    packet = {"task":{"task_id":"A"},"requested_support_style":"proxy"}
    events = [dict(**common,kind="request",messages=[{"role":"user","content":json.dumps(packet)}]),
              dict(**common,kind="response",raw='{"responded":true,"support_style":"enabling"}'),
              dict(**common,kind="parse",status="ok",parsed={"responded":True,"support_style":"enabling"}),
              dict(module="hourly_intention",kind="goal_outcome",operation_started=True,**facts)]
    return route, events, saved


def test_actual_helper_exchange_and_operation_are_separate_from_success():
    route, events, saved = delivered_help()
    result = lower_decision(route, events, saved)
    assert result["help_requested"] and result["help_delivered"] and result["operation_started"]
    assert result["outcome"]=="abandon_midway"


@pytest.mark.parametrize("corruption", ["missing_receiver","changed_preference","changed_reply","changed_raw","invented_operation"])
def test_sqlite_identifier_alone_does_not_prove_help_or_operation(corruption):
    route, events, saved = delivered_help()
    if corruption=="missing_receiver":
        events = events[-1:]
    elif corruption=="changed_preference":
        saved["support_request"]["requested_support_style"]="enabling"
    elif corruption=="changed_reply":
        saved["support_response"]["support_style"]="proxy"
    elif corruption=="changed_raw":
        events[1]["raw"]='{"responded":false,"support_style":"enabling"}'
    else:
        events[-1]["operation_started"]=False
    with pytest.raises(ValueError):
        lower_decision(route,events,saved)


def test_missing_plan_does_not_count_as_asking_for_help():
    result = lower_decision(dict(task_started=False),[],None)
    assert not (result["entered"] or result["help_requested"] or result["operation_started"])
