from __future__ import annotations

import json

import pandas as pd
import pytest

from scripts.talkingdata_cohort_profiles import build_behavior_profiles, render_readme


@pytest.fixture
def reference_inputs():
    device_ids = ("-9007199254740993", "9007199254740993")
    roster = pd.DataFrame({
        "selected_rank": [1, 2], "participant_id": ["P01", "P02"], "device_id": device_ids,
        "age": [50, 61], "gender": ["F", None], "heldout_note": ["private", "private"],
    })
    exposures = {
        (1, 6): {"taxonomy_profile_only": 4, "unknown_or_unmapped": 4,
                 "finance_context": 2, "communication_social_context": 2},
        (2, 6): {"finance_context": 1, "communication_social_context": 1},
        (3, 22): {"navigation_transport_context": 1},
    }
    rows = []
    for device_id in device_ids:
        for day in range(1, 4):
            date = f"2016-05-{day:02d}"
            for hour in range(24):
                counts = exposures.get((day, hour), {}) if device_id == device_ids[0] else {}
                total = sum(counts.values())
                status = "recorded_active_app_exposure" if total else "no_raw_event_recorded"
                if (day, hour) == (1, 0):
                    status = "recorded_events_no_app_details"
                rows.append({
                    "device_id": device_id, "day_index": day, "date": date, "hour": hour,
                    "hour_index": (day - 1) * 24 + hour, "hour_key": f"{date} {hour:02d}:00:00",
                    "phase": "replay_day_1_3", "split_role": "calibration_replay",
                    "active": bool(total), "active_event_app_exposures": total,
                    "task_eligible_exposures": counts.get("finance_context", 0) +
                                               counts.get("navigation_transport_context", 0),
                    "app_context_counts_json": json.dumps(counts),
                    "unique_active_apps": len(counts), "unique_active_events": int(total > 0),
                    "coverage_status": status,
                    "events_missing_app_details": int((day, hour) in {(1, 0), (1, 6)} and
                                                      (hour == 0 or total > 0)),
                })
    return roster, pd.DataFrame(rows)


def test_denominators_tied_labels_and_coverage(reference_inputs):
    roster, reference = reference_inputs
    result = build_behavior_profiles(roster, reference)
    tracked, unobserved = result["devices"]
    assert tracked["registered_age"] == 50 and tracked["device_id"] == "-9007199254740993"
    assert set(tracked["most_common_contexts"]) == {"taxonomy_profile_only", "unknown_or_unmapped"}
    assert set(tracked["most_common_mapped_app_contexts"]) == {"finance_context", "communication_social_context"}
    assert tracked["contexts"]["finance_context"]["share_of_all_exposures"] == 3 / 15
    hour = tracked["by_clock_hour"][6]
    assert hour["active_hour_frequency"] == 2 / 3
    assert hour["mean_exposures_per_grid_hour"] == 14 / 3
    assert len(hour["task_eligible_by_context"]) == 6 and hour["task_eligible_by_context"]["finance_context"] == 3
    assert [row["active_hours"] for row in tracked["daily"]] == [1, 1, 1]
    assert [row["task_eligible_exposures"] for row in tracked["daily"]] == [2, 1, 1]
    assert tracked["periods"]["daytime"]["active_hour_frequency"] == 2 / 48
    assert tracked["periods"]["nighttime"]["active_hour_frequency"] == 1 / 24
    assert tracked["total"]["coverage_status_counts"]["no_raw_event_recorded"] == 68
    assert tracked["total"]["hours_with_any_missing_app_details"] == 2
    assert unobserved["gender"] is None and unobserved["most_common_mapped_app_contexts"] == []
    assert unobserved["contexts"]["finance_context"]["share_of_all_exposures"] is None
    assert result["cohort"]["by_clock_hour"][6]["mean_exposures_per_grid_hour"] == 14 / 6
    assert result["cohort"]["gender_counts"] == {"F": 1, "unreported": 1}


def test_order_and_nonfeature_inputs_do_not_change_bytes(reference_inputs):
    roster, reference = reference_inputs
    result = json.dumps(build_behavior_profiles(roster, reference), allow_nan=False)
    changed = roster.assign(heldout_note="changed", synthetic_age=99)
    permuted = build_behavior_profiles(changed.iloc[::-1], reference.sample(frac=1, random_state=93))
    assert json.dumps(permuted, allow_nan=False) == result
    assert "heldout_note" not in result and "synthetic_age" not in result


@pytest.mark.parametrize(("field", "broken"), [
    ("day_index", 4), ("date", "2016-05-04"), ("hour_key", "2016-05-04 00:00:00"),
    ("phase", "heldout_day_4_7"), ("split_role", "heldout_validation"), ("hour_index", 72),
    ("active_event_app_exposures", 5), ("task_eligible_exposures", 1), ("unique_active_apps", 5),
    ("app_context_counts_json", '{"finance_context": -1}'),
    ("app_context_counts_json", '{"invalid_context": 0}'),
    ("coverage_status", "recorded_active_app_exposure"),
])
def test_inconsistent_reference_coordinate_or_unit_fails(reference_inputs, field, broken):
    roster, reference = reference_inputs
    reference.at[0, field] = broken
    with pytest.raises(ValueError):
        build_behavior_profiles(roster, reference)


def test_reference_grid_requires_each_selected_device_hour_once(reference_inputs):
    roster, reference = reference_inputs
    for broken in (reference.iloc[1:], pd.concat([reference.iloc[1:], reference.iloc[[1]]])):
        with pytest.raises(ValueError, match="72 distinct|Duplicate reference hour"):
            build_behavior_profiles(roster, broken)


def test_readme_reports_measured_scope_and_retains_all_ties(reference_inputs):
    roster, reference = reference_inputs
    profiles = build_behavior_profiles(roster, reference)
    manifest = {
        "min_age": 50, "source_schema_version": "strict-v3-fixture", "source_selected_device_count": 4,
        "overlap_with_10": [{"participant_id": "P02", "original_selected_rank": 9}],
        "row_counts": {
            "reference_hourly_bundle_rows": 144, "validation_hourly_bundle_rows": 192,
            "hourly_app_entry_bundle_rows": 336, "reference_day1_3_event_rows": 15,
            "validation_day4_7_event_rows": 7, "event_app_context": 22,
        },
        "outputs": {"behavior_profiles": "example_behavior_profiles.json"},
    }
    text = render_readme(profiles, manifest)
    assert text.count("| P01 |") == 1 and text.count("| P02 |") == 1
    assert "上游 4 台设备" in text and "至少 48 小时" not in text
    assert "P02 对应原 P09" in text and "金融、通讯社交（20.0%）" in text
    assert "仅分类或画像标签、未知或未映射（26.7%）" in text
    assert "数字能力、求助机会及心理状态独立设定" in text
    assert "(example_behavior_profiles.json)" in text
