import asyncio

import pytest

from proto.llm_psychology import (
    _build_reflection_summary,
    maybe_generate_daily_reflection,
    reflection_for_decision,
)


def event(outcome, day=0, **decision):
    return {
        "day": day, "scenario": "account_login_verification",
        "decision": {"primary_reason": outcome, **decision},
    }


def test_channel_counts_include_only_delivered_assistance():
    solo = dict(requested_strategy_type="attempt_self", strategy_type="attempt_self",
                support_delivery_status="not_requested", help_used=False)
    fallback = dict(requested_strategy_type="seek_help_then_attempt", strategy_type="attempt_self",
                    support_delivery_status="not_delivered", support_request_id="first", help_used=False)
    assisted = dict(requested_strategy_type="seek_help_then_attempt", strategy_type="seek_help_then_attempt",
                    support_delivery_status="delivered", support_request_id="second", help_used=True)
    data = [
        event("abandon_midway", **solo),
        event("failure_after_attempt", **fallback),
        event("abandon_midway", **assisted),
        event("success_with_help", **{**assisted, "support_request_id": "third"}),
        event("avoid_without_attempt", requested_strategy_type="avoid", support_delivery_status="not_requested"),
        event("failure_even_with_help", support_request_id="bad", support_delivery_status="technical_failure"),
    ]
    counts = _build_reflection_summary(target_day=0, day_events=data)
    expected = dict(event_count=5, help_choice_count=4, help_request_count=4, help_delivered_count=2,
                    help_not_delivered_count=1, help_technical_failure_count=1, self_failure_count=2,
                    self_chosen_failure_count=1, self_failure_after_request_count=1,
                    help_failure_count=1, success_with_help_count=1, negative_count=3, avoid_count=1)
    assert {k: counts[k] for k in expected} == expected


@pytest.mark.parametrize(("row", "expected"), [
    ({"day": 0, "message": "login:abandon_midway"}, "unknown_failure_count"),
    (event("failure_even_with_help", help_used=True), "unknown_failure_count"),
    (event("success_with_help", help_used=True, support_delivery_status="generic"), "unknown_success_count"),
    (event("success_with_help", support_delivery_status="not_delivered"), "unknown_success_count"),
    (event("abandon_midway", support_delivery_status="delivered", help_used=False), "unknown_failure_count"),
    (event("abandon_midway", strategy_type="attempt_self"), "self_failure_count"),
    (event("success_self"), "success_self_count"),
    (event("avoid_without_attempt", requested_strategy_type="seek_help_then_attempt"), "help_choice_count"),
])
def test_incomplete_or_conflicting_history_requires_evidence(row, expected):
    counts = _build_reflection_summary(target_day=0, day_events=[row])
    assert counts[expected] == 1
    assert counts["help_failure_count"] == counts["success_with_help_count"] == 0
    if row.get("decision", {}).get("support_delivery_status") == "generic":
        assert counts["generic_help_count"] == 1
        assert counts["help_request_count"] == counts["help_delivered_count"] == 0


@pytest.mark.parametrize("response", [
    {"request_id": "a", "audit_status": "parse_failed"},
    {"request_id": "unrelated", "audit_status": "ok", "responded": True, "confidence": 1},
])
def test_failed_exchange_overrides_historical_success_label(response):
    row = event("success_with_help", support_request_id="a", support_delivery_status="delivered",
                help_used=True, support_response=response)
    counts = _build_reflection_summary(target_day=0, day_events=[row])
    assert counts["help_request_count"] == counts["help_technical_failure_count"] == 1
    assert counts["event_count"] == counts["help_delivered_count"] == counts["success_with_help_count"] == 0


def test_counts_survive_daily_state_updates_without_entering_resident_input(monkeypatch):
    monkeypatch.setenv("PROTO_LLM_PSYCHOLOGY_MODE", "off")
    log = [
        event("success_with_help", support_delivery_status="delivered", help_used=True),
        event("abandon_midway", support_delivery_status="not_requested", strategy_type="attempt_self"),
        event("abandon_midway", day=1, support_delivery_status="delivered", help_used=True),
    ]
    def generate(current_day, history):
        return asyncio.run(maybe_generate_daily_reflection(
            llm=None, current_day=current_day, last_reflection_day=current_day - 2,
            event_log=log, digital_emotion_state={}, task_domain_memory={},
            help_effect_memory={}, reflection_history=history,
        ))

    updates, first = generate(1, [{"day": -1, "text": "旧记录"}])
    stored = updates["proto_daily_reflection"]
    assert first.help_effective and "有人帮也没做成" not in first.text
    assert stored["event_counts"]["help_failure_count"] == 0
    assert stored["event_counts"]["self_failure_count"] == 1
    assert reflection_for_decision(stored) == first.to_dict()
    updates, second = generate(2, updates["proto_daily_reflection_history"])
    legacy, previous, current = updates["proto_daily_reflection_history"]
    assert "event_counts" not in legacy
    assert previous == stored
    assert current == updates["proto_daily_reflection"]
    assert current["event_counts"]["help_failure_count"] == 1
    assert "有人帮也没做成" in second.text
