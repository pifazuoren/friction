import json

import pytest

from frozen_clinic_booking import CHANNEL, DESCRIPTION, EXPERIENCES, FAMILY, booking_task, normalize_experience, prior_episode
from proto.hourly_intention import IntentionLedger, opportunity_id_for_task
from proto.memory.packet import compact_recent_episodes

CASE = {"agent_id": 1, "day": 4, "hour": 9}


def make_request(episode, outside=None):
    packet = {"recent_task_episodes": compact_recent_episodes([episode]), "other": outside}
    return {"messages": [{"role": "user", "content": "Use this information.\n" + json.dumps(packet)}],
            "parameters": {"temperature": 0.7}}


def test_three_previous_outcomes_contrast_only_the_single_past_event():
    packets = []
    rows = [prior_episode(CASE, arm) for arm in EXPERIENCES]
    assert len({r["episode_id"] for r in rows}) == 1
    assert len({r["task_id"] for r in rows}) == 1
    assert [r["outcome_type"] for r in rows] == ["success_self", "failure_after_attempt", "success_with_help"]
    assert [r["help_used"] for r in rows] == [False, False, True]
    assert "家人口头说明步骤，本人自己选时段、点提交" in rows[2]["completion_action"]
    for arm, episode in zip(EXPERIENCES, rows):
        assert compact_recent_episodes([episode])[0] == episode
        packets.append(normalize_experience(make_request(episode, outside="prior failure"), arm, CASE))
    assert packets.count(packets[0]) == 3
    assert packets[0] != normalize_experience(make_request(rows[0], outside="prior success"), "self_success", CASE)


@pytest.mark.parametrize("bad", ["change_event", "change_agent", "id_without_facts"])
def test_wire_requires_assigned_past_facts(bad):
    event = prior_episode(CASE, "guided_success")
    if bad == "change_event":
        event["completion_action"] = "Someone did the steps on behalf of the resident."
    if bad == "change_agent":
        event = prior_episode({**CASE, "agent_id": 2}, "guided_success")
    if bad == "id_without_facts":
        event = {"episode_id": event["episode_id"]}
    with pytest.raises(ValueError):
        normalize_experience(make_request(event), "guided_success", CASE)


def test_booking_is_a_new_unaccepted_service_submission_for_the_health_channel(monkeypatch):
    monkeypatch.setenv("PROTO_GOAL_CONTINUITY", "persistent")
    task = booking_task(1, {})
    ledger = IntentionLedger()
    offer = ledger.publish(task, source="clinic_booking", sim_hour=81, required_channel=CHANNEL)
    assert task.task_family == FAMILY == "service_application_submission"
    assert task.friction_type == "form_complexity" and task.visible_description == DESCRIPTION
    assert offer["required_channel"] == "health_service_context"
    assert offer["status"] == "offered" and ledger.goal is None
    assert offer["opportunity_id"] != opportunity_id_for_task(prior_episode(CASE, "self_success")["task_id"])
    assert ledger.visible(81) == [offer]
