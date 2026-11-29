#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from typing import Any

import pandas as pd


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_INPUT_DIR = REPO_ROOT / "agentsociety_data" / "elderly"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "agentsociety_data" / "elderly" / "10person"
STRICT_INPUT_DIR = DEFAULT_INPUT_DIR.with_name("elderly_v3")
LEGACY_V3_DIR = DEFAULT_INPUT_DIR / "10person_v3"
EVENT_COVERAGE_CSV = REPO_ROOT / "outputs/talkingdata_59_phone_prices/talkingdata_59_event_time_summary.csv"

# Also support invoking the file directly, outside the repository working directory.
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

REFERENCE_DATES = ("2016-05-01", "2016-05-02", "2016-05-03")
VALIDATION_DATES = ("2016-05-04", "2016-05-05", "2016-05-06", "2016-05-07")
ALL_DATES = REFERENCE_DATES + VALIDATION_DATES
TASK_ELIGIBLE_CONTEXTS = {
    "finance_context",
    "public_service_context",
    "health_service_context",
    "shopping_lifestyle_context",
    "navigation_transport_context",
    "education_work_context",
}

SELECTION_NAME = "talkingdata_elderly_10_selected_devices.csv"


def _load_selection(input_dir: Path, output_dir: Path, selection_csv: Path | None, count: int = 10) -> pd.DataFrame:
    if selection_csv is None:
        candidates = [output_dir / f"talkingdata_elderly_{count}_selected_devices.csv"]
        if count == 10:
            candidates.extend((
                input_dir / "10person" / SELECTION_NAME,
                DEFAULT_OUTPUT_DIR / SELECTION_NAME,
                LEGACY_V3_DIR / SELECTION_NAME,
            ))
        selection_csv = next((path for path in candidates if path.is_file()), None)
    if selection_csv is None or not selection_csv.is_file():
        raise FileNotFoundError(
            f"Supply the local {count}-device cohort with --selection-csv. Required columns: "
            f"device_id, selection_role, selection_reason. Optional: selected_rank (1..{count})."
        )
    columns = ["device_id", "selection_role", "selection_reason"]
    selected = pd.read_csv(selection_csv, encoding="utf-8-sig", dtype=str, keep_default_na=False)
    if not set(columns).issubset(selected):
        raise ValueError(f"--selection-csv requires columns: {', '.join(columns)}")
    if len(selected) != count or selected["device_id"].nunique() != count or (selected["device_id"] == "").any():
        raise ValueError(f"--selection-csv must contain {count} distinct nonempty device_id values")
    if "selected_rank" in selected:
        selected["selected_rank"] = selected["selected_rank"].map(int)
        if sorted(selected["selected_rank"]) != list(range(1, count + 1)):
            raise ValueError(f"--selection-csv ranks must contain each integer from 1 to {count} once")
        selected = selected.sort_values("selected_rank")
    else:
        selected["selected_rank"] = range(1, count + 1)
    return selected[["selected_rank", *columns]]


def _read_csv(path: Path) -> pd.DataFrame:
    dtype = {
        "device_id": "string",
        "event_id": "string",
        "app_id": "string",
        "hour_key": "string",
        "date": "string",
        "phase": "string",
    }
    return pd.read_csv(path, encoding="utf-8-sig", dtype=dtype)


def _json_loads(value: Any, default: Any) -> Any:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return default
    text = str(value).strip()
    if not text:
        return default
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return default


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _top_context(value: Any) -> str:
    counts = _json_loads(value, {})
    if not counts:
        return ""
    return max(counts.items(), key=lambda item: (int(item[1]), item[0]))[0]


def _count_for_context(value: Any, context: str) -> int:
    counts = _json_loads(value, {})
    return int(counts.get(context, 0))


def _write_csv(df: pd.DataFrame, path: Path) -> None:
    df.to_csv(path, index=False, encoding="utf-8-sig")


def _subset_by_device(df: pd.DataFrame, selected_ids: set[str]) -> pd.DataFrame:
    return df[df["device_id"].astype("string").isin(selected_ids)].copy()


def _build_full_hourly_bundle(
    hourly_observed: pd.DataFrame, selected_order: list[str], *, dates: tuple[str, ...] = ALL_DATES
) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    observed_by_key = {
        (str(row.device_id), str(row.hour_key)): row
        for row in hourly_observed.itertuples(index=False)
    }
    for device_id in selected_order:
        for date in dates:
            day_index = ALL_DATES.index(date) + 1
            phase = "replay_day_1_3" if day_index <= 3 else "heldout_day_4_7"
            split_role = "calibration_replay" if day_index <= 3 else "heldout_validation"
            for hour in range(24):
                hour_key = f"{date} {hour:02d}:00:00"
                observed = observed_by_key.get((device_id, hour_key))
                if observed is None:
                    counts_json = "{}"
                    active_event_app_exposures = 0
                    unique_active_events = 0
                    unique_active_apps = 0
                    task_eligible_exposures = 0
                    primary_context = "no_app_context"
                    primary_context_count = 0
                    source = "talkingdata_inactive_hour"
                    active = False
                else:
                    counts_json = str(observed.app_context_counts_json)
                    active_event_app_exposures = int(observed.active_event_app_exposures)
                    unique_active_events = int(observed.unique_active_events)
                    unique_active_apps = int(observed.unique_active_apps)
                    task_eligible_exposures = int(observed.task_eligible_exposures)
                    primary_context = str(observed.top_app_context or "") or _top_context(counts_json)
                    primary_context_count = _count_for_context(counts_json, primary_context)
                    source = "talkingdata_observed_active_hour"
                    active = active_event_app_exposures > 0

                primary_context_share = (
                    primary_context_count / active_event_app_exposures
                    if active_event_app_exposures
                    else 0.0
                )
                bundle = {
                    "active": active,
                    "active_event_app_exposures": active_event_app_exposures,
                    "unique_active_events": unique_active_events,
                    "unique_active_apps": unique_active_apps,
                    "task_eligible_exposures": task_eligible_exposures,
                    "app_context_counts": _json_loads(counts_json, {}),
                    "primary_context": primary_context,
                    "primary_context_count": primary_context_count,
                    "primary_context_share": round(primary_context_share, 6),
                    "source": source,
                }
                rows.append(
                    {
                        "device_id": device_id,
                        "hour_key": hour_key,
                        "date": date,
                        "hour": hour,
                        "day_index": day_index,
                        "hour_index": (day_index - 1) * 24 + hour,
                        "phase": phase,
                        "split_role": split_role,
                        "active": str(active).lower(),
                        "active_event_app_exposures": active_event_app_exposures,
                        "unique_active_events": unique_active_events,
                        "unique_active_apps": unique_active_apps,
                        "task_eligible_exposures": task_eligible_exposures,
                        "app_context_counts_json": counts_json,
                        "primary_context": primary_context,
                        "primary_context_count": primary_context_count,
                        "primary_context_share": f"{primary_context_share:.6f}",
                        "primary_context_task_eligible": str(primary_context in TASK_ELIGIBLE_CONTEXTS).lower(),
                        "source": source,
                        "app_entry_bundle_json": _json_dumps(bundle),
                    }
                )

    return pd.DataFrame(rows)


def _write_jsonl(df: pd.DataFrame, path: Path) -> None:
    with path.open("w", encoding="utf-8") as handle:
        for row in df.to_dict(orient="records"):
            parsed = dict(row)
            parsed["active"] = str(parsed["active"]).lower() == "true"
            parsed["primary_context_task_eligible"] = (
                str(parsed["primary_context_task_eligible"]).lower() == "true"
            )
            parsed["app_context_counts"] = _json_loads(parsed.pop("app_context_counts_json"), {})
            parsed["app_entry_bundle"] = _json_loads(parsed.pop("app_entry_bundle_json"), {})
            handle.write(json.dumps(parsed, ensure_ascii=False, sort_keys=True) + "\n")


def _load_source_manifest(input_dir: Path) -> dict[str, Any]:
    manifest_path = input_dir / "cleaning_manifest.json"
    if not manifest_path.exists():
        return {}
    return _json_loads(manifest_path.read_text(encoding="utf-8"), {})


def _build_package(
    input_dir: Path, output_dir: Path, selection_csv: Path | None,
    device_count: int, min_age: int | None, legacy_selection_csv: Path, coverage_csv: Path,
) -> dict[str, Any]:
    source_manifest = _load_source_manifest(input_dir)
    source_paths = {key: input_dir / f"talkingdata_elderly_59_{key}.csv" for key in
                    ("device_summary", "event_app_context", "reference_day1_3", "validation_day4_7", "hourly_summary")}

    def read_source(key: str) -> pd.DataFrame:
        if min_age is None:
            return _read_csv(source_paths[key])
        return pd.read_csv(source_paths[key], encoding="utf-8-sig", dtype=str, keep_default_na=False)

    population = read_source("device_summary")
    if min_age is None:
        selected_meta = _load_selection(input_dir, output_dir, selection_csv, device_count)
    else:
        from scripts.talkingdata_age_cohort import age_selection
        selected_meta = age_selection(population, source_manifest, min_age, device_count)
    selected_order = selected_meta["device_id"].tolist()
    selected_ids = set(selected_order)
    output_dir.mkdir(parents=True, exist_ok=True)

    missing = sorted(selected_ids - set(population["device_id"]))
    if missing:
        raise ValueError(f"Selected device_id values not found in 59-person summary: {missing}")

    summary = (
        _subset_by_device(population, selected_ids)
        .merge(selected_meta, on="device_id", validate="one_to_one")
        .sort_values("selected_rank")
    )
    for split in ("reference", "validation"):
        summary[f"{split}_primary_context"] = summary[f"{split}_top_app_contexts_json"].map(_top_context)

    events = _subset_by_device(read_source("event_app_context"), selected_ids)
    reference_events = _subset_by_device(read_source("reference_day1_3"), selected_ids)
    heldout_events = _subset_by_device(read_source("validation_day4_7"), selected_ids)
    observed = _subset_by_device(read_source("hourly_summary"), selected_ids).sort_values(["device_id", "hour_key"])
    if min_age is not None:
        from scripts.talkingdata_cohort_quality import audit_cleaned_cohort, load_hour_coverage
        quality = audit_cleaned_cohort(selected_meta, events, reference_events, heldout_events, observed,
                                       summary, input_dir=input_dir)
        coverage = load_hour_coverage(coverage_csv, events, selected_ids, source_manifest=source_manifest)

    observed["active"] = "true"
    observed["primary_context"] = observed["top_app_context"]
    observed["source"] = "talkingdata_observed_active_hour"

    def build_split(dates: tuple[str, ...]) -> pd.DataFrame:
        grid = _build_full_hourly_bundle(observed[observed["date"].isin(dates)], selected_order, dates=dates)
        if min_age is not None:
            from scripts.talkingdata_age_cohort import add_coverage
            return add_coverage(grid, coverage[coverage["hour_key"].str[:10].isin(dates)])
        return grid

    reference = build_split(REFERENCE_DATES)
    heldout = build_split(VALIDATION_DATES)
    # Full bundle retains the frozen ten-person device-major ordering.
    hourly = pd.concat([reference, heldout], ignore_index=True)
    rank = hourly["device_id"].map(dict(zip(selected_order, range(device_count))))
    hourly = hourly.assign(_rank=rank).sort_values(["_rank", "hour_index"]).drop(columns="_rank")

    context_distribution = (
        events.groupby(["phase", "app_context"], dropna=False)
        .size()
        .reset_index(name="active_event_app_exposures")
    )
    phase_totals = context_distribution.groupby("phase")["active_event_app_exposures"].transform(
        "sum"
    )
    context_distribution["share"] = (
        context_distribution["active_event_app_exposures"] / phase_totals
    ).round(6)

    identity_columns = ["selected_rank", "device_id", "selection_role", "selection_reason",
                        "gender", "age", "talkingdata_group", "phone_brand", "device_model",
                        "launch_price_or_reference_cny"]
    if min_age is None:
        identity_columns.extend(["day1_3_active_hours_cleaned", "day4_7_active_hours_cleaned",
                                 "day1_3_active_event_app_exposures", "day4_7_active_event_app_exposures",
                                 "reference_primary_context", "validation_primary_context"])
    else:
        identity_columns.insert(1, "participant_id")
    selected_devices = summary[identity_columns]
    prefix = f"talkingdata_elderly_{device_count}_"
    tables = {
        "selected_devices": selected_devices, "device_summary": summary, "event_app_context": events,
        "reference_day1_3": reference_events, "validation_day4_7": heldout_events, "hourly_observed": observed,
        "hourly_app_entry_bundle": hourly, "reference_hourly_bundle_day1_3": reference,
        "validation_hourly_bundle_day4_7": heldout, "app_context_distribution": context_distribution,
    }
    paths = {key: output_dir / f"{prefix}{key}.csv" for key in tables}
    paths.update(hourly_app_entry_bundle_jsonl=output_dir / f"{prefix}hourly_app_entry_bundle.jsonl",
                 manifest=output_dir / f"{prefix}manifest.json", readme=output_dir / f"{prefix}README.md")
    for key, table in tables.items():
        _write_csv(table, paths[key])
    _write_jsonl(hourly, paths["hourly_app_entry_bundle_jsonl"])

    row_counts = {
        "selected_devices": len(selected_devices), "event_app_context": len(events),
        "reference_day1_3_event_rows": len(reference_events), "validation_day4_7_event_rows": len(heldout_events),
        "hourly_observed_active_rows": len(observed), "hourly_app_entry_bundle_rows": len(hourly),
        "reference_hourly_bundle_rows": len(reference), "validation_hourly_bundle_rows": len(heldout),
    }
    if min_age is not None:
        from scripts.talkingdata_age_cohort import finish_age_package
        basis = population["selection_basis"].unique().tolist()
        return finish_age_package(paths, source_paths, source_manifest, legacy_selection_csv, coverage_csv,
                                  selected_devices, min_age, reference, heldout, quality, row_counts, basis)

    manifest = {
        "schema_version": f"talkingdata_elderly_{device_count}_app_entry_bundle_v1",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "input_dir": str(input_dir),
        "output_dir": str(output_dir),
        "source_population": "talkingdata_elderly_59_* artifacts generated from cleaned TalkingData active event-app exposures",
        "source_cleaning_manifest": str(input_dir / "cleaning_manifest.json")
        if (input_dir / "cleaning_manifest.json").exists()
        else "",
        "source_schema_version": str(source_manifest.get("schema_version", "")),
        "selected_device_count": len(selected_order),
        "selected_devices": selected_meta.to_dict(orient="records"),
        "selection_criteria": [
            "All selected devices come from the cleaned 59-person elderly TalkingData subset.",
            "Prefer devices with sufficient Day 1-3 and Day 4-7 active-hour coverage.",
            "Cover multiple behavioral types: social, finance, navigation/transport, multi-context/taxonomy-heavy, and one low-mapping-confidence control.",
            "Avoid selecting only the cleanest or most finance-heavy cases, so validation remains more honest.",
        ] if device_count == 10 else ["Membership, role and ordering follow the supplied device selection CSV."],
        "phase_definition": {
            "replay_day_1_3": "2016-05-01 through 2016-05-03; intended for replay/calibration.",
            "heldout_day_4_7": "2016-05-04 through 2016-05-07; intended for held-out baseline validation.",
        },
        "hourly_bundle_schema": {
            "unit": f"one row per device_id per hour for a complete {device_count} devices x 7 days x 24 hours grid",
            "active": "true when TalkingData records at least one active event-app exposure in this hour",
            "active_event_app_exposures": "count of event_id + app_id rows with is_active == 1",
            "app_context_counts_json": "all observed app-context exposure counts within the hour",
            "primary_context": "the top observed app context for active hours; no_app_context for inactive hours",
            "primary_context_task_eligible": "whether primary_context can enter the existing task occurrence gate",
            "app_entry_bundle_json": "runtime-friendly nested representation of the same hourly app-entry bundle",
        },
        "no_leakage_note": "Day 4-7 rows are included only as held-out validation labels. A baseline simulation should not read these rows while generating app entries.",
        "row_counts": row_counts,
        "outputs": {key: str(path) for key, path in paths.items() if key not in {"manifest", "readme"}},
    }
    paths["manifest"].write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )

    if not paths["readme"].exists():
        paths["readme"].write_text(
            "\n".join(
                [
                    f"# TalkingData Elderly {device_count}-Person App Entry Artifact",
                    "",
                    f"This folder contains a frozen {device_count}-person subset derived from the cleaned 59-person TalkingData elderly artifacts.",
                    "",
                    "Use Day 1-3 files for replay/calibration and Day 4-7 files only for held-out app-entry validation.",
                    "",
                    "Key runtime file:",
                    "",
                    f"- `{prefix}hourly_app_entry_bundle.csv`: complete {device_count} x 7 x 24 hourly grid.",
                    f"- `{prefix}hourly_app_entry_bundle.jsonl`: JSONL version of the same bundle.",
                    "",
                    "No-leakage rule: Day 4-7 rows are validation labels, not generation inputs.",
                    "",
                ]
            ),
            encoding="utf-8",
        )

    return manifest


def build_artifacts(
    input_dir: Path, output_dir: Path, selection_csv: Path | None = None, *,
    device_count: int = 10, min_age: int | None = None,
    legacy_selection_csv: Path | None = None, coverage_csv: Path | None = None,
) -> dict[str, Any]:
    """Build an explicitly ranked cohort or all devices meeting an inclusive age threshold."""
    if type(device_count) is not int or device_count < 1:
        raise ValueError("device_count must be a positive integer")
    if min_age is not None and (type(min_age) is not int or min_age < 0 or selection_csv is not None):
        raise ValueError("min_age must be a nonnegative integer and cannot be combined with selection_csv")
    input_dir, output_dir = Path(input_dir), Path(output_dir)
    legacy = Path(legacy_selection_csv) if legacy_selection_csv is not None else LEGACY_V3_DIR / SELECTION_NAME
    coverage = Path(coverage_csv) if coverage_csv is not None else EVENT_COVERAGE_CSV
    if min_age is not None or device_count != 10:
        dest = output_dir.resolve()
        if any(dest.is_relative_to(p.resolve()) for p in (DEFAULT_OUTPUT_DIR, LEGACY_V3_DIR)):
            raise ValueError("A new cohort cannot be written into an original ten-device directory")
    if min_age is None:
        if (output_dir / "SHA256SUMS").is_file() and any(output_dir.glob("talkingdata_elderly_*_behavior_profiles.json")):
            raise ValueError("This output contains an age-selected pack; use its --min-age or a separate output directory")
        return _build_package(input_dir, output_dir, selection_csv, device_count, None, legacy, coverage)

    from scripts.talkingdata_age_cohort import install_package
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output_dir.parent, prefix=f".{output_dir.name}-") as tmp:
        staging = Path(tmp) / "package"
        manifest = _build_package(input_dir, staging, None, device_count, min_age, legacy, coverage)
        install_package(staging, output_dir, manifest)
    return manifest


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input-dir", type=Path, help="Cleaned 59-device directory (age selection defaults to elderly_v3).")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--device-count", type=int, default=10, help="Expected cohort size; age selection never truncates.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--selection-csv", type=Path,
        help="Local cohort metadata; defaults to the existing 10-device selection CSV.",
    )
    group.add_argument("--min-age", type=int, help="Include every device at or above this registered age (v3).")
    parser.add_argument("--legacy-selection-csv", type=Path, help="Original ten-device map for the overlap audit.")
    parser.add_argument("--coverage-csv", type=Path,
                        help="Complete source-population event ledger, including events without App rows.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    input_dir = args.input_dir or (STRICT_INPUT_DIR if args.min_age is not None else DEFAULT_INPUT_DIR)
    suffix = "person_v1" if args.min_age is not None else "person"
    output_dir = args.output_dir or DEFAULT_INPUT_DIR / f"{args.device_count}{suffix}"
    manifest = build_artifacts(input_dir, output_dir, args.selection_csv, device_count=args.device_count,
                               min_age=args.min_age, legacy_selection_csv=args.legacy_selection_csv,
                               coverage_csv=args.coverage_csv)
    if args.min_age is None:
        print(json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(output_dir)
        print(json.dumps(manifest["row_counts"], ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
