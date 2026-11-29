"""Publish a demographically selected TalkingData cohort using the existing hourly contract."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys

import pandas as pd

from scripts.talkingdata_cohort_profiles import COVERAGE_NAMES, build_behavior_profiles, render_readme
from scripts.talkingdata_cohort_quality import source_registry_path


ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples/digital_friction_mvp"
PHASES = ("replay_day_1_3", "heldout_day_4_7")
COVERAGE_COUNTS = ("original_event_count", "events_with_app_details", "events_missing_app_details",
                   "original_active_app_exposures", "original_inactive_app_exposures")


def age_selection(population: pd.DataFrame, source_manifest: dict, min_age: int, count: int) -> pd.DataFrame:
    if source_manifest.get("schema_version") != "talkingdata_elderly_59_event_app_context_v3":
        raise ValueError("Age selection requires the strict v3 source used by 10person_v3")
    if len(population) != source_manifest.get("selected_device_count"):
        raise ValueError("The full device registry disagrees with the cleaning manifest")
    ids = population["device_id"]
    if not ids.str.fullmatch(r"-?(?:0|[1-9][0-9]*)").all() or ids.map(int).duplicated().any():
        raise ValueError("The source registry needs unique signed integer device IDs")
    ages = population["age"]
    if not ages.str.fullmatch(r"[0-9]+").all():
        raise ValueError("Missing or invalid registered age prevents complete age selection")
    selected = sorted(ids[ages.map(int) >= min_age], key=int)
    if len(selected) != count:
        raise ValueError(f"Registered age >= {min_age} selects {len(selected)} distinct devices; expected {count}")
    return pd.DataFrame({
        "selected_rank": range(1, count + 1), "participant_id": [f"P{i:02d}" for i in range(1, count + 1)],
        "device_id": selected, "selection_role": "age_eligible",
        "selection_reason": f"registered_age >= {min_age}",
    })


def add_coverage(grid: pd.DataFrame, coverage: pd.DataFrame) -> pd.DataFrame:
    """Keep the legacy measurement; attach independent device-event evidence to each hour."""
    result = grid.merge(coverage, how="left", on=["device_id", "hour_key"], validate="one_to_one", sort=False)
    for field in COVERAGE_COUNTS:
        result[field] = result[field].fillna(0).astype("int64")
    result["coverage_status"] = result["coverage_status"].fillna("no_raw_event_recorded")
    if not result["active_event_app_exposures"].eq(result["original_active_app_exposures"]).all():
        raise ValueError("Hourly event coverage and strict v3 disagree on active exposures")
    return result


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _write_json(path: Path, content: dict) -> None:
    path.write_text(json.dumps(content, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n",
                    encoding="utf-8")


def _overlap(selected: pd.DataFrame, legacy_path: Path) -> list[dict]:
    old = pd.read_csv(legacy_path, encoding="utf-8-sig", dtype=str, keep_default_na=False,
                      usecols=["selected_rank", "device_id"])
    ranks = old["selected_rank"].map(int)
    if sorted(ranks) != list(range(1, 11)) or old["device_id"].duplicated().any() or old["device_id"].eq("").any():
        raise ValueError("The overlap audit requires the original ten distinct device bindings")
    lookup = dict(zip(old["device_id"], ranks))
    return [{"participant_id": row.participant_id, "original_selected_rank": lookup[row.device_id]}
            for row in selected.itertuples() if row.device_id in lookup]


def _verify_runtime(paths: dict[str, Path], profiles: dict) -> dict:
    from examples.digital_friction_mvp.proto.app_entry.bundle_loader import HourlyBundleReplaySource
    from examples.digital_friction_mvp.proto.app_entry.habit_memory import (
        build_calibrated_intensity_profile, update_habit_memory_from_bundle,
    )

    replay = HourlyBundleReplaySource(bundle_path=str(paths["reference_hourly_bundle_day1_3"]),
                                      device_mapping_path=str(paths["selected_devices"]), replay_days=(1, 2, 3))
    people = profiles["devices"]
    assignments = replay.assignments_for_agent_ids([p["selected_rank"] for p in people])
    for person in people:
        rank, device = person["selected_rank"], person["device_id"]
        if (assignments[rank].selected_rank, assignments[rank].device_id) != (rank, device):
            raise ValueError(f"Incorrect device binding for {person['participant_id']}")
        memory = {}
        for day in (1, 2, 3):
            for hour in range(24):
                bundle = replay.bundle_for_device(device_id=device, talkingdata_day=day, hour=hour)
                memory = update_habit_memory_from_bundle(memory, bundle)
        if (memory["total_hours_seen"], memory["replay_days"], memory["active_event_app_exposures"]) != (
            72, [1, 2, 3], person["total"]["active_event_app_exposures"]
        ):
            raise ValueError(f"Inconsistent replay history for {person['participant_id']}")
        for clock in person["by_clock_hour"]:
            habit = build_calibrated_intensity_profile(memory, hour=clock["hour"])
            if (abs(habit["same_hour_active_rate"] - clock["active_hour_frequency"]) > 1e-6 or
                    abs(habit["same_hour_mean_exposures"] - clock["mean_exposures_per_grid_hour"]) > 1e-6):
                raise ValueError(f"Runtime and reference profile disagree for {person['participant_id']}")
    return {"matched_device_assignments": len(people), "replayed_person_hours": 72 * len(people),
            "validated_clock_profiles": 24 * len(people), "replay_days": [1, 2, 3]}


def finish_age_package(paths: dict[str, Path], source_paths: dict[str, Path], source_manifest: dict,
                       legacy_path: Path, coverage_path: Path, selected: pd.DataFrame, min_age: int,
                       reference: pd.DataFrame, heldout: pd.DataFrame, quality: dict, row_counts: dict,
                       upstream_selection: list[str]) -> dict:
    folder = paths["manifest"].parent
    count = len(selected)
    paths.update(behavior_profiles=folder / f"talkingdata_elderly_{count}_behavior_profiles.json",
                 readme=folder / "README.md", checksums=folder / "SHA256SUMS")
    profiles = build_behavior_profiles(selected, reference)
    _write_json(paths["behavior_profiles"], profiles)

    upstream = source_paths["device_summary"].parent
    sources = {**source_paths, "cleaning_manifest": upstream / "cleaning_manifest.json",
               "original_ten_bindings": legacy_path, "device_event_coverage": coverage_path}
    # The upstream registry and event export inventory are also used when available.
    registry = source_registry_path(upstream, source_manifest)
    if registry is not None:
        sources["upstream_registry"] = registry
    inventory = coverage_path.with_name("talkingdata_59_app_details_summary.json")
    if inventory.is_file():
        sources["coverage_inventory"] = inventory
    sources_info = {}
    for key, source in sources.items():
        resolved = source.resolve()
        name = resolved.relative_to(ROOT).as_posix() if resolved.is_relative_to(ROOT) else source.name
        sources_info[key] = {"file": name, "sha256": _sha256(source)}

    scripts_dir = Path(__file__).resolve().parent
    code_paths = [scripts_dir / name for name in (
        "build_talkingdata_elderly_10_artifact.py", "talkingdata_age_cohort.py", "talkingdata_cohort_profiles.py",
        "talkingdata_cohort_quality.py", "clean_talkingdata_elderly_59.py")]
    code_paths.extend(EXAMPLE / name for name in (
        "clean_talkingdata_event_app_context.py", "audit_talkingdata_app_context.py", "proto/app_entry/types.py",
        "proto/app_entry/bundle_loader.py", "proto/app_entry/bundle.py", "proto/app_entry/habit_memory.py"))
    manifest = {
        "schema_version": f"talkingdata_elderly_{count}_app_entry_bundle_v1",
        "source_schema_version": source_manifest["schema_version"],
        "source_created_at_utc": source_manifest.get("created_at_utc"),
        "source_selected_device_count": source_manifest["selected_device_count"],
        "selected_device_count": count, "min_age": min_age,
        "selection": "All source devices with registered age >= min_age; numeric signed device_id ascending.",
        "upstream_selection": sorted(upstream_selection),
        "registered_demographics": {"age_counts": profiles["cohort"]["age_counts"],
                                    "gender_counts": profiles["cohort"]["gender_counts"]},
        "overlap_with_10": _overlap(selected, legacy_path),
        "sources": sources_info, "upstream_raw_sha256_prefixes": source_manifest["raw_hashes"],
        "code_sha256": {p.relative_to(ROOT).as_posix(): _sha256(p) for p in code_paths},
        "software": {"python": sys.version.split()[0], "pandas": pd.__version__},
        "cleaning_rules": {
            "unit": "One distinct (event_id, app_id) with is_active=1; app labels are not additional exposures.",
            "mapping": "Use the same twelve strict v3 contexts and six task-eligible categories as 10person_v3.",
            "hourly_primary": "Retain the upstream v3 top count; ties use first exposure row order.",
            "empty_hour": "active=false means zero observed active exposures; consult coverage_status for recording coverage.",
            "metadata": "age refers to the registered device user; synthetic people and their ages are maintained separately.",
            "source_time": "Group the 2016-05-01 to 2016-05-07 source timestamps as recorded; no timezone conversion.",
        },
        "phase_definition": source_manifest["phase_definition"],
        "runtime_inputs": {"device_mapping": paths["selected_devices"].name,
                           "replay_bundle": paths["reference_hourly_bundle_day1_3"].name, "replay_days": [1, 2, 3]},
        "behavior_profiles_input_days": [1, 2, 3],
        "outputs": {key: path.name for key, path in paths.items()}, "row_counts": row_counts, "quality": quality,
        "coverage_by_phase": {phase: grid["coverage_status"].value_counts().reindex(COVERAGE_NAMES, fill_value=0).to_dict()
                              for phase, grid in zip(PHASES, (reference, heldout))},
        "source_events_by_phase": {
            phase: {**{field: int(grid[field].sum()) for field in COVERAGE_COUNTS},
                    "active_hours_also_missing_app_details": int(
                        (grid["original_active_app_exposures"].gt(0) & grid["events_missing_app_details"].gt(0)).sum())}
            for phase, grid in zip(PHASES, (reference, heldout))
        },
        "runtime_verification": _verify_runtime(paths, profiles),
    }
    if len(upstream_selection) == 1:
        match = re.search(r"Day1-3\s*>=\s*(\d+)h\s+and\s+Day4-7\s*>=\s*(\d+)h", upstream_selection[0])
        if match:
            manifest["upstream_coverage_thresholds_hours"] = {"reference": int(match[1]), "heldout": int(match[2])}
    paths["readme"].write_text(render_readme(profiles, manifest), encoding="utf-8")
    hashes = {p.name: _sha256(p) for key, p in paths.items() if key not in ("manifest", "checksums")}
    manifest["output_sha256"] = hashes
    _write_json(paths["manifest"], manifest)
    with_manifest = {**hashes, paths["manifest"].name: _sha256(paths["manifest"])}
    paths["checksums"].write_text("".join(f"{digest}  {name}\n" for name, digest in sorted(with_manifest.items())),
                                  encoding="utf-8")
    return manifest


def install_package(staging: Path, output: Path, manifest: dict) -> None:
    """Publish only complete packages. Rebuilds with identical bytes leave existing files alone."""
    parent_fd = os.open(output.parent, os.O_RDONLY)
    try:
        fcntl.flock(parent_fd, fcntl.LOCK_EX)
        if output.is_symlink():
            raise ValueError(f"Refusing to replace a symbolic link: {output}")
        if not output.exists() or (output.is_dir() and not any(output.iterdir())):
            staging.replace(output)
            return
        names = set(manifest["outputs"].values())
        if not output.is_dir() or not (output / manifest["outputs"]["manifest"]).is_file():
            raise ValueError(f"The output is occupied by another file or directory: {output}")
        if all((output / name).is_file() and _sha256(output / name) == _sha256(staging / name) for name in names):
            return
        # Keep local notes or filesystem metadata outside the generated inventory.
        for existing in output.iterdir():
            if existing.name in names:
                continue
            if existing.is_dir() and not existing.is_symlink():
                shutil.copytree(existing, staging / existing.name, symlinks=True)
            else:
                shutil.copy2(existing, staging / existing.name, follow_symlinks=False)
        previous = staging.parent / "previous"
        output.rename(previous)
        try:
            staging.rename(output)
        except BaseException:
            previous.rename(output)
            raise
    finally:
        os.close(parent_fd)
