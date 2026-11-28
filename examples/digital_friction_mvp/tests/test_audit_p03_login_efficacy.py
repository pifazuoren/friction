from types import SimpleNamespace

import pytest

from audit_p03_login_efficacy import contribution


def test_avoid_at_the_floor_is_not_a_failed_attempt_or_an_extra_streak_penalty():
    outcome = SimpleNamespace(outcome_type="avoid_without_attempt", success=False, avoid_reason="helpless_avoid")
    row = contribution(1.75, outcome, same_family=True, failure_streak=2, recovery_ratio=.3, spill=0.)
    assert (row["base_event"], row["consecutive_failure"], row["nominal_delta"]) == (-2., 0., -2.)
    assert (row["applied_delta"], row["bound_adjustment"], row["after"]) == (-1.75, .25, 0.)


def test_second_abort_costs_five_in_its_own_domain_and_only_spillover_elsewhere():
    outcome = SimpleNamespace(outcome_type="abandon_midway", success=False)
    same = contribution(14., outcome, same_family=True, failure_streak=1, recovery_ratio=0., spill=0.)
    assert (same["base_event"], same["consecutive_failure"], same["after"]) == (-4., -1., 9.)
    other = contribution(14., outcome, same_family=False, failure_streak=1, recovery_ratio=0., spill=.05)
    assert other["base_event"] == other["consecutive_failure"] == other["bound_adjustment"] == 0.
    assert other["applied_delta"] == pytest.approx(-.05)
