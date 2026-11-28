from collections import Counter

import pytest

import run_p03_guidance_pairs as probe


def test_each_clock_is_repeated_five_times_in_each_condition():
    cases = [dict(id=f"P03-D{day}-{hour:02}", agent_id=3, day=day, hour=hour, opportunity_id="a")
             for day, hour in [(4, 10), (5, 19)]]
    order = probe.schedule(cases)
    assert len({r["trial_id"] for r in order}) == 20
    for start in range(0, 20, 4):
        assert {(r["case"], r["arm"]) for r in order[start:start + 4]} == {
            (case, arm) for case in probe.CASE_IDS for arm in probe.ARMS}
    assert Counter((r["case"], r["arm"]) for r in order).most_common()[-1][-1] == 5


def test_an_unavailable_helper_can_trigger_a_programmed_solo_operation(monkeypatch):
    row = dict(target_entered=True, operation_started=True, requested_strategy="seek_help_then_attempt",
               strategy="attempt_self", support_request_id="request", support_delivery_status="not_delivered")
    request = dict(request_id="request", requester_agent_id=3, helper_agent_id=6)
    from proto.support_protocol import SupportResponse
    response = SupportResponse(request_id="request", requester_agent_id=3, helper_agent_id=6,
                               source="assigned_family_guidance", audit_status="ok", confidence=1).to_dict()
    event = dict(module="helper", kind="assigned_guidance", request=request, response=response)
    monkeypatch.setattr(probe, "measured", lambda *args, **kwargs: dict(row))
    out = probe.measure(dict(arm="unavailable", actor=3), [event], [])
    assert out["help_requested"] and out["unassisted_fallback_operation"]
    assert not any(out[k] for k in ("assisted_operation", "independent_operation", "guidance_delivered"))
    with pytest.raises(Exception, match="contradicts"):
        probe.measure(dict(arm="available", actor=3), [event], [])


def test_skipping_a_task_produces_no_strategy_rating(monkeypatch):
    row = dict(target_entered=False, operation_started=False, requested_strategy=None, strategy=None,
               technical_failure=False, hourly_action="defer_goal", request_count=2,
               strategy_source=None, raw_strategy_scores=None, final_weights=None)
    monkeypatch.setattr(probe, "measured", lambda *args, **kwargs: dict(row))
    recorded = probe.measure(dict(arm="available"), [], [])
    summary = probe.statistics([recorded])
    assert summary["raw_avoid"] == {"n": 0, "mean": None, "scores": []}
    assert summary["help_requested"] == summary["operation_started"] == {"yes": 0, "observed": 1}
