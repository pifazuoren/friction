import pytest

from score_weekly_behavior import compare, scores, split


def sample(hour, observed, simulated, *, habit=0, status="valid", opportunity="free"):
    return {"person": "P01", "day": 7, "hour": hour, "split": split(7), "opportunity": opportunity, "status": status,
            "observed": observed, "simulated": simulated, "habit": habit, "counts": {}, "choice": "no_app",
            "observed_category": "reference", "simulated_category": "model", "habit_category": "habit",
            "phone_resolution": None, "route_changed": False, "task_decision_status": None}


def test_balanced_accuracy_uses_valid_device_hours_and_both_classes():
    result = scores([sample(0, 5, 2, habit=5), sample(1, 6, 0), sample(2, 0, 0),
                     sample(3, 0, None, status="technical_failure")])
    assert result["scored"] == 3
    assert result["status"] == {"valid": 3, "technical_failure": 1}
    assert result["simulated"]["balanced_accuracy"] == 0.75
    assert result["simulated"]["predicted_idle"] == 2
    assert result["simulated"]["exposure_count_mae"] == 3
    assert scores([sample(0, 5, 0)])["simulated"]["balanced_accuracy"] is None


def test_comparison_uses_same_valid_clock_and_keeps_opportunity_changes_visible():
    def run(name, *hours):
        return dict(group=name, checkpoint_sha256="one-clock", input_sha256={"heldout.csv": "same"},
                    split={"sha256": "one-split"}, hours=hours)
    base = run("old", sample(0, 5, 1), sample(1, 0, None, status="technical_failure"))
    new = run("new", sample(0, 5, 0, opportunity="actionable"), sample(1, 0, 0))
    result = compare(base, new)
    assert result["identical_checkpoint"]
    assert result["task_availability_baseline_to_treatment"] == {"free/actionable": 1, "free/free": 1}
    part = result["compared_on_common_valid_hours"]["P01"]["internal_evaluation"]
    assert part["different_activity"] == part["common_hours"] == 1
    new["hours"][0]["observed"] = 3
    with pytest.raises(ValueError, match="matched device hour"):
        compare(base, new)
    assert [split(day) for day in range(4, 8)] == ["development"] * 3 + ["internal_evaluation"]


def test_count_pending_activity_and_preserve_deferral_if_ordinary_activity_failed():
    active = {**sample(0, 1, 1), "choice": "leave_pending", "task_disposition": "leave_pending",
              "after_task_activity_status": "ordinary_active", "phone_resolution": "same_hour_majority"}
    failed = {**sample(1, 0, None, status="technical_failure"), "choice": "defer_goal",
              "task_disposition": "defer_goal", "after_task_activity_status": "technical_failure"}
    invalid = {**sample(2, 0, None, status="technical_failure"), "choice": None,
               "task_disposition": None, "after_task_activity_status": None}
    report = scores([active, failed, invalid])
    assert report["scored"] == report["valid_non_processing_hours"] == report["active_non_processing_hours"] == 1
    assert report["simulated"]["predicted_idle"] == 0
    assert report["phone_resolution_sources"] == {"same_hour_majority": 1}
    assert report["first_stage_task_choices"] == {"leave_pending": 1, "defer_goal": 1}
    assert report["first_stage_missing_choices"] == 1
    assert report["after_task_activity_status"] == {"ordinary_active": 1, "technical_failure": 1}
