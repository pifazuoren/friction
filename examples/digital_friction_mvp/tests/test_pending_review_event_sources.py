"""Verify the factual source and expiry of a reconsideration after explicitly leaving work pending."""
import pytest

from proto.hourly_intention import IntentionLedger
from test_hourly_intention_state import intent, login


@pytest.fixture
def ledger(monkeypatch):
    monkeypatch.setenv("PROTO_GOAL_CONTINUITY", "persistent")
    monkeypatch.setenv("PROTO_TASK_PHONE_POLICY", "separate")
    monkeypatch.setenv("PROTO_PENDING_REVIEW_POLICY", "event_v1")
    return IntentionLedger()


def leave_login(ledger, deadline=None):
    visible = ledger.publish(login(), source="scheduled_login", sim_hour=80, known_deadline_sim_hour=deadline)
    ledger.observe_cues(80, helper_available=False)
    ledger.apply(intent("leave_pending"), sim_hour=80)
    return visible["opportunity_id"]


@pytest.mark.parametrize("deadline", [83, None])
def test_only_the_known_final_hour_brings_back_a_pending_item(ledger, deadline):
    oid = leave_login(ledger, deadline)
    for hour in (81, 82, 83):
        ledger.expire(hour)
        ledger.observe_cues(hour, helper_available=False)
        if hour != deadline:
            assert not ledger.visible(hour)
            continue
        offer, = ledger.visible(hour)
        assert offer["reconsideration_cues"] == [
            dict(kind="known_deadline_reached", opportunity_id=oid, sim_hour=83, known_deadline_sim_hour=83)
        ]
        # Losing the response on the last available hour cannot extend the deadline.
        ledger.mark_cues_unanswered()
    if deadline is not None:
        ledger = IntentionLedger(ledger.state)
        assert ledger.expire(84) == [oid]
        ledger.observe_cues(84, helper_available=True, previous_activity={
            "sim_hour": 83, "choice": "habitual_app", "app_context_counts": {"public_service_context": 2}
        })
        assert not ledger.visible(84) and not ledger.state["goal_cues"]["pending_items"]
        assert ledger.state["opportunities"][oid]["status"] == "expired"
        with pytest.raises(ValueError, match="invisible"):
            ledger.apply(intent("engage_goal", oid=oid), sim_hour=84)


@pytest.mark.parametrize("previous_hour,choice,channel,openings,expected", [
    (80, "leave_pending", "public_service_context", 2, True),
    (80, "habitual_app", "public_service_context", 1, True),
    (80, "check_noticeboard", "public_service_context", 1, True),
    (79, "habitual_app", "public_service_context", 1, False),
    (80, "habitual_app", "communication_social_context", 1, False),
    (80, "continue_goal", "public_service_context", 1, False),
    (80, "habitual_app", "public_service_context", 0, False),
    (80, "habitual_app", "public_service_context", True, False),
])
def test_only_observed_ordinary_use_of_the_matching_channel_triggers_review(
    ledger, previous_hour, choice, channel, openings, expected,
):
    oid = leave_login(ledger)
    ledger = IntentionLedger(ledger.state)
    activity = dict(sim_hour=previous_hour, choice=choice, app_context_counts={channel: openings})
    ledger.observe_cues(81, previous_activity=activity, helper_available=False)
    if expected:
        offer, = ledger.visible(81)
        assert offer["reconsideration_cues"] == [
            dict(opportunity_id=oid, kind="own_recent_channel_use", sim_hour=81,
                 activity_sim_hour=80, channel=channel, openings=openings)
        ]
        ledger.apply(intent("leave_pending"), sim_hour=81)
    else:
        assert not ledger.visible(81)
    ledger.observe_cues(82, previous_activity=activity, helper_available=False)
    assert not ledger.visible(82)
    assert ledger.state["opportunities"][oid]["status"] == "offered"
