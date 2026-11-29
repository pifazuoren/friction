from __future__ import annotations

import json

import pandas as pd
import pytest

from scripts.clean_talkingdata_elderly_59 import run_cleaning
from scripts.talkingdata_cohort_quality import audit_cleaned_cohort, load_hour_coverage


DEVICE = "-9007199254740993"
SECOND = "9007199254740993"
APP = "-9007199254740993"
UNKNOWN_APP = "-9007199254740992"


@pytest.fixture(scope="module")
def v3(tmp_path_factory):
    # The second registered device has no source event. The first has a tied hour,
    # an unlabeled active app and a missing price exactly as written by the cleaner.
    root = tmp_path_factory.mktemp("cohort-quality")
    raw, cleaned = root / "raw", root / "cleaned"
    raw.mkdir()
    profiles = pd.DataFrame({"device_id": [DEVICE, SECOND], "age": [50, 55], "gender": ["F", "M"]})
    people = root / "registration.csv"
    profiles.to_csv(people, index=False)
    pd.DataFrame(
        [("101", DEVICE, "2016-05-01 09:30:00"), ("102", DEVICE, "2016-05-04 10:00:00")],
        columns=["event_id", "device_id", "timestamp"],
    ).to_csv(raw / "events.csv", index=False)
    pd.DataFrame(
        [("101", APP, 1, 1), ("101", UNKNOWN_APP, 1, 1), ("102", APP, 1, 1)],
        columns=["event_id", "app_id", "is_installed", "is_active"],
    ).to_csv(raw / "app_events.csv", index=False)
    pd.DataFrame({"label_id": ["30"], "category": ["Medical"]}).to_csv(raw / "label_categories.csv", index=False)
    pd.DataFrame({"app_id": [APP], "label_id": ["30"]}).to_csv(raw / "app_labels.csv", index=False)
    run_cleaning(raw, people, cleaned)
    selected = profiles[["device_id"]].assign(selected_rank=[1, 2], participant_id=["P01", "P02"])
    names = ["event_app_context", "reference_day1_3", "validation_day4_7", "hourly_summary", "device_summary"]
    frames = [pd.read_csv(cleaned / f"talkingdata_elderly_59_{name}.csv", dtype=str, keep_default_na=False)
              for name in names]
    return cleaned, (selected, *frames)


def test_preserves_unknown_optional_missing_and_registered_zero_exposure_device(v3):
    folder, tables = v3
    quality = audit_cleaned_cohort(*tables, input_dir=folder)
    assert json.loads(json.dumps(quality)) == quality
    assert quality["source_registry_metadata_verified"]
    assert quality["selected_devices"] == 2
    assert quality["primary_context_tie_hours"] == quality["unknown_context_exposures"] == 1
    assert quality["empty_label_id_exposures"] == quality["empty_category_exposures"] == 1
    assert quality["optional_metadata_missing_devices"]["launch_price_or_reference_cny"] == 2
    assert quality["optional_event_fields_missing_rows"]["longitude"] == 3


def test_entire_selected_subset_can_have_no_activity(v3, tmp_path):
    folder, (selected, events, ref, heldout, hourly, summary) = v3
    selected = selected[selected.device_id.eq(SECOND)].assign(selected_rank=1, participant_id="P01")
    tables = [table[table.device_id.eq(SECOND)] for table in (events, ref, heldout, hourly, summary)]
    quality = audit_cleaned_cohort(selected, *tables, input_dir=folder)
    assert quality["event_app_exposures"] == quality["active_hours"] == 0
    path = tmp_path / "coverage.csv"
    coverage_rows().to_csv(path, index=False)
    assert load_hour_coverage(path, tables[0], {SECOND}).empty


@pytest.mark.parametrize(("table", "column", "value", "diagnostic"), [
    (0, "participant_id", "P03", "participant_id"),
    (1, "device_id", DEVICE + ".0", "signed integer strings"),
    (1, "event_id", "", "event_id"),
    (1, "app_id", "-9.007199254740993e15", "app_id"),
    (1, "timestamp", "2016-05-31 09:00:00", "timestamp"),
    (1, "hour", "18", "event.hour"),
    (1, "day_index", "3", "day_index"),
    (1, "gender", "M", "metadata"),
    (1, "latitude", "north", "latitude"),
    (1, "context_review_status", "unknown_needs_review", "classification"),
    (1, "task_eligible", "false", "task_eligible"),
    (1, "matched_contexts_json", "{}", "JSON"),
    (1, "label_ids_json", "[30]", "JSON"),
    (2, "is_installed", "0", "split rows"),
    (4, "top_app_context", "unknown_or_unmapped", "first maximum"),
    (4, "unique_active_events", "2", "hourly.unique_active_events"),
    (4, "task_eligible_exposures", "2", "hourly.task_eligible_exposures"),
    (4, "app_context_counts_json", '{"health_service_context":true}', "context counts"),
    (5, "day1_3_unique_active_apps", "8", "device summary counts"),
    (5, "reference_top_app_contexts_json", '{"health_service_context": 2}', "top eight"),
])
def test_corrupt_source_values_fail_before_grid_fill(v3, table, column, value, diagnostic):
    folder, original = v3
    tables = [frame.copy() for frame in original]
    tables[table].at[0, column] = value
    with pytest.raises(ValueError, match=diagnostic):
        audit_cleaned_cohort(*tables, input_dir=folder)


def test_jointly_corrupted_age_fails_against_registration(v3):
    folder, original = v3
    tables = [frame.copy() for frame in original]
    for table in (tables[1], tables[2], tables[3], tables[5]):
        table.loc[table["device_id"] == DEVICE, "age"] = 59
    with pytest.raises(ValueError, match="registered metadata"):
        audit_cleaned_cohort(*tables, input_dir=folder)


def coverage_rows():
    columns = ["device_id", "event_id", "timestamp", "has_app_event_rows",
               "active_app_rows", "inactive_app_rows", "active_app_ids"]
    rows = [
        (DEVICE, "101", "2016-05-01 09:30:00", True, 2, 0, f"{APP};{UNKNOWN_APP}"),
        (DEVICE, "102", "2016-05-04 10:00:00", True, 1, 0, APP),
        (DEVICE, "103", "2016-05-01 09:45:00", False, 0, 0, ""),
        (DEVICE, "104", "2016-05-01 10:10:00", True, 0, 2, ""),
        (DEVICE, "105", "2016-05-01 10:40:00", False, 0, 0, ""),
        (DEVICE, "106", "2016-05-01 11:05:00", False, 0, 0, ""),
        (DEVICE, "107", "2016-05-01 12:05:00", True, 0, 3, ""),
    ]
    data = pd.DataFrame(rows, columns=columns)
    data["hour"] = data["timestamp"].str[:13] + ":00:00"
    return data


def test_sparse_coverage_preserves_partial_event_detail_within_active_hours(v3, tmp_path):
    _, (_, events, *_) = v3
    path = tmp_path / "coverage.csv"
    coverage_rows().to_csv(path, index=False)
    covered = load_hour_coverage(path, events, {DEVICE, SECOND}).set_index("hour_key")
    partial = covered.loc["2016-05-01 09:00:00"]
    assert partial.coverage_status == "recorded_active_app_exposure"
    assert (partial.original_event_count, partial.events_with_app_details, partial.events_missing_app_details) == (2, 1, 1)
    assert covered.loc["2016-05-01 10:00:00", "coverage_status"] == "recorded_inactive_and_missing_app_details"
    assert covered.loc["2016-05-01 11:00:00", "coverage_status"] == "recorded_events_no_app_details"
    assert covered.loc["2016-05-01 12:00:00", "coverage_status"] == "recorded_inactive_apps_only"
    assert covered.index.size == 5
    assert SECOND not in set(covered.device_id)


@pytest.mark.parametrize(("column", "value", "diagnostic"), [
    ("event_id", "999", "event_id set"),
    ("active_app_rows", "1", "active_app_rows vs v3"),
    ("active_app_ids", f"{APP};{APP}", "active_app_ids differ"),
    ("device_id", SECOND, "device_id vs v3"),
    ("timestamp", "2016-05-01 09:30:01", "timestamp vs v3"),
    ("hour", "2016-05-01 08:00:00", "original event.hour"),
    ("has_app_event_rows", "false", "app-detail flag"),
])
def test_corrupt_original_inventory_is_rejected(v3, tmp_path, column, value, diagnostic):
    _, (_, events, *_) = v3
    inventory = coverage_rows()
    inventory[column] = inventory[column].astype(str)
    inventory.at[0, column] = value
    path = tmp_path / "coverage.csv"
    inventory.to_csv(path, index=False)
    with pytest.raises(ValueError, match=diagnostic):
        load_hour_coverage(path, events, {DEVICE, SECOND})


def test_missing_zero_detail_event_is_detected_by_inventory_totals(v3, tmp_path):
    _, (_, events, *_) = v3
    path = tmp_path / "coverage.csv"
    coverage_rows().drop(index=5).to_csv(path, index=False)
    summary = dict(raw_events_may1_7=7, events_with_app_rows=4, active_event_app_rows=3, inactive_event_app_rows=5)
    (tmp_path / "talkingdata_59_app_details_summary.json").write_text(json.dumps(summary))
    with pytest.raises(ValueError, match="source summary"):
        load_hour_coverage(path, events, {DEVICE, SECOND})
