from __future__ import annotations

import csv
import hashlib
import json
import shutil
from pathlib import Path

import pandas as pd
import pytest

from proto.app_entry.bundle_loader import HourlyBundleReplaySource
from proto.app_entry.habit_memory import build_calibrated_intensity_profile, update_habit_memory_from_bundle
from proto.app_entry.rollout import build_rollout_input_packet, with_phone_use_habit_fact
from scripts.build_talkingdata_elderly_10_artifact import build_artifacts
from scripts.clean_talkingdata_elderly_59 import run_cleaning


REPO = Path(__file__).resolve().parents[3]
PREFIX = "talkingdata_elderly_27_"
UPSTREAM = "talkingdata_elderly_59_"
LEGACY = "talkingdata_elderly_10_"
REFERENCE = "reference_hourly_bundle_day1_3.csv"
HELDOUT = "validation_hourly_bundle_day4_7.csv"
WEEK = "hourly_app_entry_bundle.csv"
MAPPING = "selected_devices.csv"
PROFILES = "behavior_profiles.json"
DAYS = (1, 2, 3)

# Adjacent large IDs distinguish exact signed-integer sorting from float or lexical sorting.
TIED_DEVICE = "-9007199254740993"
NO_REPLAY_ACTIVITY = "9007199254740993"
ELIGIBLE = [TIED_DEVICE, "-9007199254740992", "-10", "-2", "2", "10",
            "9007199254740992", NO_REPLAY_ACTIVITY, *map(str, range(101, 120))]
UNDER_50 = list(map(str, range(200, 232)))


def read_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def write_rows(path, rows):
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def file_hashes(directory):
    hashes = {}
    for path in sorted(directory.rglob("*")):
        if path.is_file():
            digest = hashlib.sha256()
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1 << 20), b""):
                    digest.update(chunk)
            hashes[str(path.relative_to(directory))] = digest.hexdigest()
    return hashes


def make_source(root, *, change_holdout=False):
    """Build the real v3 CSV schema from a tiny synthetic raw week."""
    raw = root / "raw"
    raw.mkdir(parents=True)
    people, events, apps, coverage = [], [], [], []
    changed_note = "heldout-only-canary" if change_holdout else "original audit note"

    def event(index, device, day, hour, slot, active=(), inactive=()):
        event_id = f"{index + 1}{day}{slot:02}"
        date = f"2016-05-{day:02}"
        timestamp = f"{date} {hour:02}:{slot:02}:12"
        events.append(dict(event_id=event_id, device_id=device, timestamp=timestamp,
                           longitude="117", latitude="38"))
        for app_id in (*active, *inactive):
            apps.append(dict(event_id=event_id, app_id=app_id, is_installed=1, is_active=int(app_id in active)))
        coverage.append(dict(event_id=event_id, device_id=device, timestamp=timestamp, date=date,
                             hour=f"{date} {hour:02}:00:00", day_index=day,
                             phase="reference_day_1_3" if day <= 3 else "validation_day_4_7",
                             active_app_rows=len(active), inactive_app_rows=len(inactive),
                             active_app_ids=";".join(active), has_app_event_rows=bool(active or inactive)))

    for index, device in enumerate([*ELIGIBLE, *UNDER_50]):
        if device in {TIED_DEVICE, NO_REPLAY_ACTIVITY}:
            age = 50
        elif device in ELIGIBLE:
            age = 72 if device == "2" else 56
        else:
            age = 49
        people.append(dict(device_id=device, gender="M", age=age, talkingdata_group="M39+",
                           phone_brand="test brand", device_model="A", normalized_phone_model="test A",
                           launch_price_or_reference_cny=1200, price_basis="fixture", price_confidence="low",
                           day4_7_active_rows_old_cleaned=22 if change_holdout else 11, selection_basis=changed_note))
        if device == TIED_DEVICE:
            # IM appeared before finance. A lexical-max tie break would reverse this observed primary.
            event(index, device, 1, 9, 1, ("11", "12"))
            event(index, device, 2, 9, 1, ("12",))
            event(index, device, 2, 22, 2, ("14",))
            event(index, device, 1, 3, 2, inactive=("14",))
            event(index, device, 1, 4, 3)
            event(index, device, 1, 5, 4, inactive=("14",))
            event(index, device, 1, 5, 5)
        elif device != NO_REPLAY_ACTIVITY:
            event(index, device, 1, index % 24, 1, ("13",))
        if change_holdout:
            event(index, device, 7, 23, 1, ("21", "12"))
        else:
            event(index, device, 4, 11, 1, ("21",))

    heldout_label = "91" if change_holdout else "81"
    labels = {"11": ("1", "IM"), "12": ("2", "Internet Banking"), "13": ("3", "online shopping navigation"),
              "14": ("4", "Relatives 1"), "21": (heldout_label, "Medical" if change_holdout else "Weather")}
    write_rows(raw / "events.csv", events)
    write_rows(raw / "app_events.csv", apps)
    write_rows(raw / "label_categories.csv", [dict(label_id=label, category=name) for label, name in labels.values()])
    write_rows(raw / "app_labels.csv", [dict(app_id=app_id, label_id=labels[app_id][0]) for app_id in labels])
    write_rows(root / "people.csv", people)
    write_rows(root / "coverage.csv", coverage)
    legacy_ids = [*ELIGIBLE[:5], *UNDER_50[:5]]
    write_rows(root / "old-ten.csv", [dict(selected_rank=i, device_id=device, selection_role="old role",
                                          selection_reason=changed_note)
                                      for i, device in enumerate(reversed(legacy_ids), 1)])
    run_cleaning(raw, root / "people.csv", root / "clean")
    if change_holdout:
        # Row order is unrelated to published participant rank.
        summary = root / "clean" / (UPSTREAM + "device_summary.csv")
        write_rows(summary, read_rows(summary)[::-1])
    return root


def build_27(source, output):
    return build_artifacts(source / "clean", output, device_count=27, min_age=50,
                           legacy_selection_csv=source / "old-ten.csv", coverage_csv=source / "coverage.csv")


@pytest.fixture(scope="module")
def source(tmp_path_factory):
    return make_source(tmp_path_factory.mktemp("tiny-v3"))


@pytest.fixture(scope="module")
def artifact(source, tmp_path_factory):
    directory = tmp_path_factory.mktemp("age-50")
    build_27(source, directory)
    return directory


def test_inclusive_selection_grid_and_raw_observation_status(artifact):
    selected = read_rows(artifact / (PREFIX + MAPPING))
    assert [int(row["selected_rank"]) for row in selected] == list(range(1, 28))
    assert [row["device_id"] for row in selected] == sorted(ELIGIBLE, key=int)
    assert min(int(row["age"]) for row in selected) == 50
    assert max(int(row["age"]) for row in selected) == 72
    assert set(selected[0]) <= {
        "participant_id", "selected_rank", "device_id", "selection_role", "selection_reason", "gender", "age",
        "talkingdata_group", "phone_brand", "device_model", "normalized_phone_model", "launch_price_or_reference_cny",
        "price_basis", "price_confidence",
    }
    week = read_rows(artifact / (PREFIX + WEEK))
    ref = read_rows(artifact / (PREFIX + REFERENCE))
    heldout = read_rows(artifact / (PREFIX + HELDOUT))
    assert (len(ref), len(heldout), len(week)) == (1944, 2592, 4536)
    assert ref == [row for row in week if int(row["day_index"]) <= 3]
    assert heldout == [row for row in week if int(row["day_index"]) >= 4]
    assert {(r["device_id"], int(r["day_index"]), int(r["hour"])) for r in week} == {
        (d, day, hour) for d in ELIGIBLE for day in range(1, 8) for hour in range(24)
    }
    hours = {int(r["hour"]): r for r in ref if r["device_id"] == TIED_DEVICE and r["day_index"] == "1"}
    assert hours[9]["primary_context"] == "communication_social_context"
    assert json.loads(hours[9]["app_context_counts_json"]) == {"finance_context": 1, "communication_social_context": 1}
    assert [hours[h]["coverage_status"] for h in (9, 3, 4, 5, 6)] == [
        "recorded_active_app_exposure", "recorded_inactive_apps_only", "recorded_events_no_app_details",
        "recorded_inactive_and_missing_app_details", "no_raw_event_recorded",
    ]
    assert all(hours[h]["active"] == "false" for h in (3, 4, 5, 6))


def runtime_inputs(directory, *, expected_devices):
    source = HourlyBundleReplaySource(bundle_path=str(directory / (PREFIX + REFERENCE)),
                                      device_mapping_path=str(directory / (PREFIX + MAPPING)), replay_days=DAYS)
    assignments = source.assignments_for_agent_ids(list(range(126, 99, -1)))
    assert [assignment.device_id for assignment in assignments.values()] == sorted(expected_devices, key=int)
    assert [assignment.selected_rank for assignment in assignments.values()] == list(range(1, 28))
    snapshots = {}
    for agent_id, assignment in assignments.items():
        device = assignment.device_id
        memory = None
        for day in DAYS:
            for hour in range(24):
                bundle = source.bundle_for_device(device_id=device, talkingdata_day=day, hour=hour)
                memory = update_habit_memory_from_bundle(memory, bundle)
        assert memory["device_id"] == device and memory["replay_days"] == list(DAYS)
        assert memory["total_hours_seen"] == 72
        assert [memory["active_by_hour"][str(hour)]["seen"] for hour in range(24)] == [3] * 24
        packets = []
        for hour in range(24):
            profile = build_calibrated_intensity_profile(memory, hour=hour)
            packet = build_rollout_input_packet(simulation_day=3, talkingdata_day=4, hour=hour, stable_profile={},
                                                habit_memory=memory, recent_rollout_rows=[], recent_task_episodes=[],
                                                latest_reflection={}, helplessness=0, trust=0, avoidance=0,
                                                environment={}, intensity_profile=profile)
            packets.append(with_phone_use_habit_fact(packet, memory["context_by_hour"][str(hour)]))
        snapshots[agent_id] = (assignment.to_dict(), memory, packets)
    with pytest.raises(KeyError):
        source.bundle_for_device(device_id=min(expected_devices, key=int), talkingdata_day=4, hour=0)
    return snapshots


def test_heldout_replacement_cannot_change_bindings_replay_features_or_prompt(artifact, tmp_path):
    changed_source = make_source(tmp_path / "adjusted-source", change_holdout=True)
    changed = tmp_path / "adjusted-cohort"
    build_27(changed_source, changed)
    for suffix in ("validation_day4_7.csv", HELDOUT, WEEK, "device_summary.csv"):
        assert (changed / (PREFIX + suffix)).read_bytes() != (artifact / (PREFIX + suffix)).read_bytes()
    original_event = next(r for r in read_rows(artifact / (PREFIX + "validation_day4_7.csv")) if r["app_id"] == "21")
    changed_event = next(r for r in read_rows(changed / (PREFIX + "validation_day4_7.csv")) if r["app_id"] == "21")
    assert original_event["app_context"] == "unknown_or_unmapped"
    assert changed_event["app_context"] == "health_service_context"
    assert json.loads(original_event["categories_json"]) == ["Weather"]
    assert json.loads(changed_event["categories_json"]) == ["Medical"]
    assert original_event["label_ids_json"] != changed_event["label_ids_json"]
    for suffix in ("reference_day1_3.csv", REFERENCE, MAPPING, PROFILES):
        assert (changed / (PREFIX + suffix)).read_bytes() == (artifact / (PREFIX + suffix)).read_bytes()
    assert "heldout-only-canary" not in (changed / (PREFIX + MAPPING)).read_text(encoding="utf-8-sig")
    assert "heldout-only-canary" not in (changed / (PREFIX + PROFILES)).read_text(encoding="utf-8")
    # Simulate a deployment that contains only the two runtime inputs.
    isolated = tmp_path / "runtime-only"
    isolated.mkdir()
    for suffix in (REFERENCE, MAPPING):
        shutil.copy(artifact / (PREFIX + suffix), isolated)
    assert runtime_inputs(isolated, expected_devices=ELIGIBLE) == runtime_inputs(changed, expected_devices=ELIGIBLE)


def test_per_device_features_and_cross_device_independence(artifact):
    from scripts.talkingdata_cohort_profiles import build_behavior_profiles

    published = json.loads((artifact / (PREFIX + PROFILES)).read_text())
    assert published["reference_dates"] == ["2016-05-01", "2016-05-02", "2016-05-03"]
    serialized = json.dumps(published)
    assert all(token not in serialized for token in ('"day4_7', '"heldout', '"validation', '"old_day'))
    profiles = {p["device_id"]: p for p in published["devices"]}
    assert list(profiles) == sorted(ELIGIBLE, key=int)
    participant = profiles[TIED_DEVICE]
    assert participant["registered_age"] == 50
    assert len(participant["daily"]) == 3
    assert [h["hour"] for h in participant["by_clock_hour"]] == list(range(24))
    assert participant["total"]["active_event_app_exposures"] == 4
    assert participant["total"]["active_hours"] == 3
    assert participant["contexts"]["taxonomy_profile_only"]["exposures"] == 1
    assert participant["contexts"]["finance_context"]["share_of_all_exposures"] == 0.5
    assert participant["periods"]["daytime"]["active_event_app_exposures"] == 3
    assert participant["periods"]["nighttime"]["active_event_app_exposures"] == 1
    assert participant["periods"]["nighttime"]["grid_hours"] + participant["periods"]["daytime"]["grid_hours"] == 72
    clock = participant["by_clock_hour"][9]
    assert clock["grid_hours"] == 3 and clock["active_hour_frequency"] == pytest.approx(2 / 3)
    assert clock["mean_exposures_per_grid_hour"] == 1
    assert clock["task_eligible_by_context"]["finance_context"] == 2
    assert profiles[NO_REPLAY_ACTIVITY]["total"]["active_event_app_exposures"] == 0
    assert profiles[NO_REPLAY_ACTIVITY]["contexts"]["finance_context"]["share_of_all_exposures"] is None
    assert profiles[NO_REPLAY_ACTIVITY]["most_common_contexts"] == []

    mapping = pd.read_csv(artifact / (PREFIX + MAPPING), dtype={"device_id": str})
    ref = pd.read_csv(artifact / (PREFIX + REFERENCE), dtype={"device_id": str})
    replacement = ref[ref.device_id == NO_REPLAY_ACTIVITY].assign(device_id=TIED_DEVICE)
    modified = pd.concat([ref[ref.device_id != TIED_DEVICE], replacement], ignore_index=True)
    result = build_behavior_profiles(mapping, modified)
    altered = {p["device_id"]: p for p in result["devices"]}
    assert altered[TIED_DEVICE]["total"]["active_hours"] == 0
    assert {d: value for d, value in altered.items() if d != TIED_DEVICE} == {
        d: value for d, value in profiles.items() if d != TIED_DEVICE
    }


def test_profile_input_rejects_heldout_and_mixed_weeks(artifact):
    from scripts.talkingdata_cohort_profiles import build_behavior_profiles

    mapping = pd.read_csv(artifact / (PREFIX + MAPPING), dtype={"device_id": str})
    for suffix in (WEEK, HELDOUT):
        data = pd.read_csv(artifact / (PREFIX + suffix), dtype={"device_id": str})
        with pytest.raises(ValueError):
            build_behavior_profiles(mapping, data)
    spoofed = pd.read_csv(artifact / (PREFIX + REFERENCE), dtype={"device_id": str})
    spoofed.loc[0, "phase"] = "heldout_day_4_7"
    with pytest.raises(ValueError):
        build_behavior_profiles(mapping, spoofed)


def test_rebuild_with_same_inputs_is_byte_identical(source, artifact, tmp_path):
    build_27(source, tmp_path / "second-output")
    hashes = file_hashes(artifact)
    assert hashes == file_hashes(tmp_path / "second-output")
    checksums = {}
    for line in (artifact / "SHA256SUMS").read_text().splitlines():
        digest, filename = line.split("  ")
        checksums[filename] = digest
    assert checksums == {name: digest for name, digest in hashes.items() if name != "SHA256SUMS"}
    manifest_name = PREFIX + "manifest.json"
    manifest = json.loads((artifact / manifest_name).read_text())
    assert manifest["output_sha256"] == {name: digest for name, digest in checksums.items() if name != manifest_name}
    assert manifest["runtime_inputs"] == {"device_mapping": PREFIX + MAPPING, "replay_bundle": PREFIX + REFERENCE,
                                          "replay_days": [1, 2, 3]}


def test_age_selection_refuses_to_truncate_eligible_devices(source, tmp_path):
    with pytest.raises(ValueError, match="27 distinct devices"):
        build_artifacts(source / "clean", tmp_path / "short", device_count=26, min_age=50,
                        legacy_selection_csv=source / "old-ten.csv", coverage_csv=source / "coverage.csv")


@pytest.mark.parametrize("constant", ["DEFAULT_OUTPUT_DIR", "LEGACY_V3_DIR"])
def test_age_mode_protects_the_frozen_ten_destinations(source, tmp_path, monkeypatch, constant):
    # Map the protected locations to scratch space so a regression cannot touch the actual data.
    frozen = tmp_path / "frozen"
    frozen.mkdir()
    (frozen / "original").write_text("preserve")
    monkeypatch.setattr(f"scripts.build_talkingdata_elderly_10_artifact.{constant}", frozen)
    with pytest.raises(ValueError, match="ten-device"):
        build_27(source, frozen)
    assert [path.name for path in frozen.iterdir()] == ["original"]
    assert (frozen / "original").read_text() == "preserve"


def test_manual_roster_mode_cannot_overwrite_a_reference_only_age_pack(source, artifact):
    before = file_hashes(artifact)
    with pytest.raises(ValueError, match="age-selected pack"):
        build_artifacts(source / "clean", artifact, artifact / (PREFIX + MAPPING), device_count=27)
    assert file_hashes(artifact) == before


def test_legacy_three_argument_api_keeps_selected_order_and_source_tie(source, artifact, tmp_path):
    manifest = build_artifacts(source / "clean", tmp_path, source / "old-ten.csv")
    assert manifest["selected_device_count"] == 10
    old_rows = read_rows(tmp_path / (LEGACY + MAPPING))
    assert [r["device_id"] for r in old_rows] == [r["device_id"] for r in read_rows(source / "old-ten.csv")]
    assert "day4_7_active_hours_cleaned" in old_rows[0]
    compare_hourly_overlap(tmp_path, artifact, overlap_count=5)


def compare_hourly_overlap(old, new, *, overlap_count):
    earlier = read_rows(old / (LEGACY + WEEK))
    current = {(r["device_id"], r["hour_key"]): r for r in read_rows(new / (PREFIX + WEEK))}
    overlap = {r["device_id"] for r in earlier} & {r["device_id"] for r in current.values()}
    assert len(overlap) == overlap_count
    compared = 0
    for row in earlier:
        if row["device_id"] in overlap:
            match = current[(row["device_id"], row["hour_key"])]
            assert {key: match[key] for key in row} == row
            compared += 1
    assert compared == overlap_count * 168


@pytest.mark.parametrize(("suffix", "corruption", "error"), [
    ("hourly_summary.csv", "missing_active_hour", "missing"),
    ("validation_day4_7.csv", "spoofed_phase", "split"),
    ("event_app_context.csv", "duplicate_pair", "duplicate"),
    ("event_app_context.csv", "wrong_mapping", "v3 classification"),
])
def test_corrupt_upstream_cannot_become_an_inactive_or_misclassified_hour(source, tmp_path, suffix, corruption, error):
    copied = tmp_path / "copied"
    shutil.copytree(source, copied)
    path = copied / "clean" / (UPSTREAM + suffix)
    data = read_rows(path)
    if corruption == "missing_active_hour":
        data = [r for r in data if (r["device_id"], r["day_index"], r["hour"]) != (TIED_DEVICE, "1", "9")]
    elif corruption == "spoofed_phase":
        data[0]["phase"] = "replay_day_1_3"
    elif corruption == "duplicate_pair":
        data.append(data[0].copy())
    else:
        data[0]["app_context"] = "health_service_context"
    write_rows(path, data)
    with pytest.raises(ValueError, match=error):
        build_27(copied, tmp_path / "invalid-output")


def test_mismatched_event_coverage_or_v2_source_is_rejected(source, tmp_path):
    copied = tmp_path / "copied"
    shutil.copytree(source, copied)
    path = copied / "coverage.csv"
    ledger = read_rows(path)
    ledger[0]["active_app_ids"] = "11;21"
    write_rows(path, ledger)
    with pytest.raises(ValueError, match="active_app_ids"):
        build_27(copied, tmp_path / "invalid-output")
    shutil.copy(source / "coverage.csv", path)
    path = copied / "clean/cleaning_manifest.json"
    manifest = json.loads(path.read_text())
    manifest["schema_version"] = "talkingdata_elderly_59_event_app_context_v2"
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="strict v3"):
        build_27(copied, tmp_path / "invalid-output")


def test_missing_event_without_app_rows_cannot_turn_into_unrecorded_hour(source, tmp_path):
    # No companion inventory is present. The cleaner still counted this event in its manifest.
    ledger = read_rows(source / "coverage.csv")
    event = next(r for r in ledger if r["device_id"] == TIED_DEVICE and r["hour"] == "2016-05-01 04:00:00")
    assert event["has_app_event_rows"] == "False" and event["active_app_rows"] == "0"
    missing = tmp_path / "one-event-short.csv"
    write_rows(missing, [r for r in ledger if r["event_id"] != event["event_id"]])
    with pytest.raises(ValueError, match="inventory|selected_event_count_in_window"):
        build_artifacts(source / "clean", tmp_path / "incomplete", device_count=27, min_age=50,
                        legacy_selection_csv=source / "old-ten.csv", coverage_csv=missing)


def test_actual_v3_age_subset_matches_frozen_10_and_source(tmp_path):
    source = REPO / "agentsociety_data/elderly_v3"
    coverage = REPO / "outputs/talkingdata_59_phone_prices/talkingdata_59_event_time_summary.csv"
    old = REPO / "agentsociety_data/elderly/10person_v3"
    required = [coverage, old / (LEGACY + WEEK), old / (LEGACY + MAPPING), source / "cleaning_manifest.json"]
    for name in ("device_summary", "event_app_context", "hourly_summary", "reference_day1_3", "validation_day4_7"):
        required.append(source / f"{UPSTREAM}{name}.csv")
    if not all(path.is_file() for path in required):
        pytest.skip("Private cleaned TalkingData source, event coverage, and frozen v3 reference are required")
    original = file_hashes(old)
    output = tmp_path / "local-artifact"
    build_artifacts(source, output, device_count=27, min_age=50,
                    coverage_csv=coverage, legacy_selection_csv=old / (LEGACY + MAPPING))
    assert file_hashes(old) == original
    registered = read_rows(source / (UPSTREAM + "device_summary.csv"))
    assert len(registered) == 59
    eligible = {r["device_id"]: int(r["age"]) for r in registered if int(r["age"]) >= 50}
    selected = read_rows(output / (PREFIX + MAPPING))
    assert len(eligible) == 27 and sorted(eligible, key=int) == [r["device_id"] for r in selected]
    assert list(eligible.values()).count(50) == 5 and max(eligible.values()) == 72
    assert sum(int(r["active_event_app_exposures"]) for r in read_rows(output / (PREFIX + REFERENCE))) == 29863
    assert sum(int(r["active_event_app_exposures"]) for r in read_rows(output / (PREFIX + HELDOUT))) == 43747
    compare_hourly_overlap(old, output, overlap_count=5)
    published = json.loads((output / (PREFIX + PROFILES)).read_text())["devices"]
    runtime = runtime_inputs(output, expected_devices=eligible)
    for person, (binding, memory, packets) in zip(published, runtime.values(), strict=True):
        assert person["device_id"] == binding["device_id"] == memory["device_id"]
        assert person["total"]["active_event_app_exposures"] == memory["active_event_app_exposures"]
        observed_contexts = {c: v["exposures"] for c, v in person["contexts"].items() if v["exposures"]}
        assert observed_contexts == memory["context_total_counts"]
        for clock, packet in zip(person["by_clock_hour"], packets, strict=True):
            intensity = packet["day1_3_habit"]["intensity_profile"]
            assert clock["active_hour_frequency"] == intensity["same_hour_active_rate"]
            assert clock["mean_exposures_per_grid_hour"] == intensity["same_hour_mean_exposures"]
