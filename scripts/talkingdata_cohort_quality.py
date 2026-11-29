"""Verify the selected v3 exposures and the original-event inventory before filling a grid."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

import pandas as pd

if __package__:
    from . import clean_talkingdata_elderly_59 as cleaning
else:  # The artifact builder also runs directly from scripts/.
    import clean_talkingdata_elderly_59 as cleaning


REFERENCE = "replay_day_1_3"
VALIDATION = "heldout_day_4_7"
PHASES = (REFERENCE, VALIDATION)
SCHEMA = "talkingdata_elderly_59_event_app_context_v3"
METADATA = (
    "age", "gender", "talkingdata_group", "phone_brand", "device_model",
    "normalized_phone_model", "launch_price_or_reference_cny", "price_basis", "price_confidence",
)
EVENT_FIELDS = (
    "event_id", "device_id", *METADATA, "timestamp", "date", "hour", "hour_key", "day_index",
    "phase", "longitude", "latitude", "app_id", "is_installed", "is_active", "label_ids_json",
    "categories_json", "app_context", "task_eligible", "matched_contexts_json",
    "context_mapping_basis", "context_review_status",
)
HOUR_KEY = ["device_id", "hour_key"]
COUNT_FIELDS = (
    "active_event_app_exposures", "unique_active_events", "unique_active_apps",
    "task_eligible_exposures",
)
HOUR_FIELDS = (*HOUR_KEY, "date", "hour", "day_index", "phase", *COUNT_FIELDS,
               "app_context_counts_json", "top_app_context")
INTEGER_ID = re.compile(r"(?:0|-?[1-9][0-9]*)")
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


def _require_columns(frame: pd.DataFrame, columns, name: str) -> None:
    if not frame.columns.is_unique:
        raise ValueError(f"{name} contains duplicate column names")
    missing = sorted(set(columns) - set(frame.columns))
    if missing:
        raise ValueError(f"{name} is missing columns {missing}")


def _check_ids(series: pd.Series, name: str) -> None:
    # Never convert a floating-point device/app ID back into a plausible-looking string.
    for value in series.unique():
        if (not isinstance(value, str) or not INTEGER_ID.fullmatch(value)
                or len(value) > 20 or not -(2**63) <= int(value) < 2**63):
            raise ValueError(f"{name} requires exact signed integer strings, found {value!r}")


def _integers(series: pd.Series, name: str) -> pd.Series:
    numbers = pd.to_numeric(_texts(series), errors="coerce")
    if not (numbers.notna() & numbers.ge(0) & numbers.lt(2**63) & numbers.mod(1).eq(0)).all():
        raise ValueError(f"{name} requires a nonnegative integer in every row")
    return numbers.astype("int64")


def _texts(series: pd.Series) -> pd.Series:
    return series.astype("string").fillna("")


def _flags(series: pd.Series, name: str) -> pd.Series:
    values = _texts(series).str.lower()
    if not values.isin(["true", "false"]).all():
        raise ValueError(f"{name} requires true or false in every row")
    return values.eq("true")


def _equal(actual: pd.Series, expected: pd.Series, name: str) -> None:
    different = ~actual.eq(expected).fillna(False)
    if different.any():
        key = different[different].index[0]
        raise ValueError(f"{name} differs at {key!r}: {actual.at[key]!r} vs {expected.at[key]!r}")


def _unique(frame: pd.DataFrame, keys: list[str], name: str) -> None:
    duplicate = frame.duplicated(keys, keep=False)
    if duplicate.any():
        sample = frame.loc[duplicate, keys].iloc[0].to_dict()
        raise ValueError(f"{name} duplicate {', '.join(keys)}: {sample}")


def _timestamps(series: pd.Series, name: str) -> pd.Series:
    values = _texts(series)
    times = pd.to_datetime(values, format=TIME_FORMAT, errors="coerce", exact=True)
    in_window = times.ge(cleaning.REFERENCE_START) & times.lt(cleaning.END_EXCLUSIVE)
    if not (in_window & times.dt.strftime(TIME_FORMAT).eq(values)).all():
        raise ValueError(f"{name} has a missing, invalid, or out-of-window timestamp")
    return times


def _check_clock(frame: pd.DataFrame, *, name: str, clock: str) -> None:
    keys = list(dict.fromkeys([clock, "date", "hour", "hour_key", "day_index", "phase"]))
    data = frame[keys].drop_duplicates().reset_index(drop=True)
    times = _timestamps(data[clock], f"{name}.{clock}")
    _equal(_texts(data["date"]), times.dt.strftime("%Y-%m-%d"), f"{name}.date")
    _equal(_texts(data["hour_key"]), times.dt.strftime("%Y-%m-%d %H:00:00"), f"{name}.hour_key")
    _equal(_integers(data["hour"], f"{name}.hour"), times.dt.hour, f"{name}.hour")
    _equal(_integers(data["day_index"], f"{name}.day_index"), times.dt.day, f"{name}.day_index")
    phase = times.ge(cleaning.VALIDATION_START).map({False: REFERENCE, True: VALIDATION})
    _equal(_texts(data["phase"]), phase, f"{name}.phase")


def _read_manifest(input_dir: Path, selected_count: int) -> tuple[dict, str]:
    path = input_dir / "cleaning_manifest.json"
    raw = path.read_bytes()
    manifest = json.loads(raw)
    if not isinstance(manifest, dict):
        raise ValueError("cleaning_manifest must be a JSON object")
    expected = {
        "schema_version": SCHEMA,
        "reference_start": cleaning.REFERENCE_START,
        "validation_start": cleaning.VALIDATION_START,
        "end_exclusive": cleaning.END_EXCLUSIVE,
        "unit_of_analysis": "event_id + app_id active app exposure where app_events.is_active == 1",
        "phase_definition": {
            REFERENCE: f"{cleaning.REFERENCE_START} <= timestamp < {cleaning.VALIDATION_START}",
            VALIDATION: f"{cleaning.VALIDATION_START} <= timestamp < {cleaning.END_EXCLUSIVE}",
        },
    }
    for key, value in expected.items():
        if manifest.get(key) != value:
            raise ValueError(f"cleaning_manifest.{key} must be {value!r}")
    hashes = manifest.get("raw_hashes", {})
    if not isinstance(hashes, dict):
        raise ValueError("cleaning_manifest.raw_hashes must be a JSON object")
    for filename in ("events.csv", "app_events.csv", "app_labels.csv", "label_categories.csv"):
        if not re.fullmatch(r"[0-9a-f]{16}", str(hashes.get(filename, ""))):
            raise ValueError(f"cleaning_manifest.raw_hashes lacks a valid {filename} fingerprint")
    required_counts = [
        "selected_device_count", "active_event_app_rows", "unique_active_event_app_pairs",
        "reference_active_event_app_rows", "validation_active_event_app_rows",
        "active_event_count", "selected_event_count_in_window",
    ]
    if any(type(manifest.get(field)) is not int or manifest[field] < 0 for field in required_counts):
        raise ValueError("cleaning_manifest has invalid source counts")
    count = manifest["active_event_app_rows"]
    if (manifest["selected_device_count"] < selected_count
            or manifest["unique_active_event_app_pairs"] != count
            or manifest["reference_active_event_app_rows"] + manifest["validation_active_event_app_rows"] != count
            or manifest["active_event_count"] > min(count, manifest["selected_event_count_in_window"])):
        raise ValueError("cleaning_manifest source counts disagree")
    return manifest, hashlib.sha256(raw).hexdigest()


def _comparable_metadata(series: pd.Series, field: str) -> pd.Series:
    values = _texts(series)
    if field in ("age", "launch_price_or_reference_cny"):
        numeric = pd.to_numeric(values, errors="coerce")
        if ((values != "") & numeric.isna()).any():
            raise ValueError(f"Invalid recorded {field}")
        # CSV inference can represent the same price as 999, 999.0 or an empty value.
        return numeric.astype("Float64").astype("string").fillna("")
    return values


def _compare_metadata(rows: pd.DataFrame, profiles: pd.DataFrame, fields, name: str) -> None:
    if rows.empty:
        return
    for field in fields:
        actual = _comparable_metadata(rows[field], field)
        expected = _comparable_metadata(rows["device_id"].map(profiles[field]), field)
        _equal(actual, expected, f"{name}.{field} vs registered metadata")


def source_registry_path(input_dir: Path, manifest: dict) -> Path | None:
    recorded_path = manifest.get("selection_csv")
    if not recorded_path:
        return None
    path = Path(recorded_path)
    candidates = [input_dir / path.name]
    original = cleaning.DEFAULT_SELECTION_CSV
    if path.parts[-2:] == original.parts[-2:]:
        candidates.append(original)
    candidates.append(path if path.is_absolute() else input_dir / path)
    return next((candidate for candidate in candidates if candidate.is_file()), None)


def _registry_metadata(
    summary: pd.DataFrame, selected_ids: set[str], input_dir: Path, manifest: dict,
) -> str | None:
    path = source_registry_path(input_dir, manifest)
    if path is None:
        return None
    metadata = pd.read_csv(path, encoding="utf-8-sig", dtype="string", keep_default_na=False)
    _require_columns(metadata, ["device_id", "age"], "original selection_csv")
    _check_ids(metadata["device_id"], "original selection_csv.device_id")
    _unique(metadata, ["device_id"], "original selection_csv")
    if len(metadata) != manifest["selected_device_count"]:
        raise ValueError("original selection_csv device count differs from the v3 source manifest")
    if not selected_ids.issubset(set(metadata["device_id"])):
        raise ValueError("original selection_csv is missing a selected device_id")
    fields = [field for field in METADATA if field in metadata]
    _compare_metadata(summary, metadata.set_index("device_id"), fields, "device summary")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _string_list(value: str, name: str) -> tuple[str, ...]:
    parsed = json.loads(value)
    if (not isinstance(parsed, list) or not all(isinstance(item, str) and item.strip() for item in parsed)
            or len(set(parsed)) != len(parsed)):
        raise ValueError(f"{name} requires a JSON array of distinct nonempty strings")
    return tuple(parsed)


def _app_mapping(events: pd.DataFrame) -> tuple[int, int]:
    fields = ["app_id", "label_ids_json", "categories_json", "app_context", "task_eligible",
              "matched_contexts_json", "context_mapping_basis", "context_review_status"]
    distinct = events[fields].drop_duplicates()
    if distinct.isna().any().any():
        raise ValueError("v3 app classification contains a missing required field")
    app_facts = {}
    no_categories, no_labels = set(), set()
    for row in distinct.itertuples(index=False):
        try:
            labels = _string_list(row.label_ids_json, "label_ids_json")
            categories = _string_list(row.categories_json, "categories_json")
            matches = _string_list(row.matched_contexts_json, "matched_contexts_json")
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid v3 label/context JSON for app_id {row.app_id}: {exc}") from exc
        if not all(re.fullmatch(r"(?:0|[1-9][0-9]*)", label) for label in labels):
            raise ValueError(f"Invalid label_id for app_id {row.app_id}")
        app = cleaning.classify_categories(categories)
        if (row.app_context != app.app_context or str(row.task_eligible).lower() != str(app.task_eligible).lower()
                or matches != app.matched_contexts or row.context_mapping_basis != app.mapping_basis
                or row.context_review_status != app.review_status):
            raise ValueError(f"Strict v3 classification or task_eligible mismatch for app_id {row.app_id}")
        facts = (labels, categories)
        if app_facts.setdefault(row.app_id, facts) != facts:
            raise ValueError(f"Conflicting labels/categories for app_id {row.app_id}")
        if not categories:
            no_categories.add(row.app_id)
        if not labels:
            no_labels.add(row.app_id)
    return int(events["app_id"].isin(no_categories).sum()), int(events["app_id"].isin(no_labels).sum())


def _check_split(events: pd.DataFrame, split: pd.DataFrame, phase: str) -> None:
    if list(events.columns) != list(split.columns):
        raise ValueError(f"{phase} split columns differ from the complete event table")
    expected = events.loc[events["phase"].eq(phase)].reset_index(drop=True)
    try:
        pd.testing.assert_frame_equal(
            expected, split.reset_index(drop=True), check_dtype=False, check_exact=True,
        )
    except AssertionError as exc:
        raise ValueError(f"{phase} split rows differ from the complete event table: {str(exc)[:280]}") from exc


def _context_counts(value: str, name: str) -> dict[str, int]:
    def unique_keys(pairs):
        counts = dict(pairs)
        if len(counts) != len(pairs):
            raise ValueError(f"Repeated JSON key in {name}")
        return counts

    try:
        counts = json.loads(value, object_pairs_hook=unique_keys)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"Invalid count JSON in {name}: {exc}") from exc
    if not isinstance(counts, dict) or any(
        key not in cleaning.APP_CONTEXTS or type(number) is not int or number <= 0
        for key, number in counts.items()
    ):
        raise ValueError(f"{name} requires a JSON object with positive integer v3 context counts")
    return counts


def _audit_hours(events: pd.DataFrame, hourly: pd.DataFrame) -> Counter:
    _require_columns(hourly, HOUR_FIELDS, "hourly summary")
    _unique(hourly, HOUR_KEY, "hourly summary")
    _check_clock(hourly, name="hourly", clock="hour_key")
    expected = events.groupby(HOUR_KEY, sort=False).agg(
        active_event_app_exposures=("app_id", "size"),
        unique_active_events=("event_id", "nunique"),
        unique_active_apps=("app_id", "nunique"),
        task_eligible_exposures=("eligible", "sum"),
    )
    actual = hourly.set_index(HOUR_KEY)
    missing = expected.index.difference(actual.index)
    extra = actual.index.difference(expected.index)
    if len(missing) or len(extra):
        raise ValueError(f"hourly summary vs active event hours: {len(missing)} missing, {len(extra)} extra")
    actual = actual.reindex(expected.index)
    for field in COUNT_FIELDS:
        _equal(_integers(actual[field], f"hourly.{field}"), expected[field], f"hourly.{field}")

    # sort=False keeps first appearance in the cleaner's event stream, including ties.
    counts_by_hour = {}
    for (device, hour, context), count in events.groupby([*HOUR_KEY, "app_context"], sort=False).size().items():
        counts_by_hour.setdefault((device, hour), {})[context] = int(count)
    ties = Counter()
    for key, row in actual.iterrows():
        counts = counts_by_hour[key]
        if _context_counts(row.app_context_counts_json, "app_context_counts_json") != counts:
            raise ValueError(f"hourly.app_context_counts_json differs from exposure rows at {key}")
        top = max(counts, key=counts.get)
        if pd.isna(row.top_app_context) or row.top_app_context != top:
            raise ValueError(f"hourly.top_app_context differs from the v3 first maximum at {key}")
        if sum(value == counts[top] for value in counts.values()) > 1:
            ties[row.phase] += 1
    return ties


def _summary_counts(sub: pd.DataFrame) -> dict[str, int]:
    return {
        "active_hours_cleaned": int(sub["hour_key"].nunique()),
        "active_event_app_exposures": len(sub),
        "unique_active_events": int(sub["event_id"].nunique()),
        "unique_active_apps": int(sub["app_id"].nunique()),
        "task_eligible_exposures": int(sub["eligible"].sum()),
    }


def _audit_summary(events: pd.DataFrame, summary: pd.DataFrame) -> None:
    grouped = dict(tuple(events.groupby("device_id", sort=False)))
    empty = events.iloc[:0]
    for _, row in summary.iterrows():
        device = row.device_id
        subset = grouped.get(device, empty)
        expected = {}
        top_counts = {"top_app_contexts_json": Counter(subset["app_context"])}
        for prefix, phase, top_name in (
            ("day1_3", REFERENCE, "reference_top_app_contexts_json"),
            ("day4_7", VALIDATION, "validation_top_app_contexts_json"),
        ):
            sub = subset[subset["phase"] == phase]
            expected.update({f"{prefix}_{key}": val for key, val in _summary_counts(sub).items()})
            top_counts[top_name] = Counter(sub["app_context"])
        expected["total_active_hours_cleaned"] = int(subset["hour_key"].nunique())
        expected["total_active_event_app_exposures"] = len(subset)
        _require_columns(summary, [*expected, *top_counts], "device summary")
        observed = _integers(row[list(expected)], "device summary counts")
        _equal(observed, pd.Series(expected), f"device summary counts for {device}")
        for field, counts in top_counts.items():
            if _context_counts(row[field], field) != dict(counts.most_common(8)):
                raise ValueError(f"device summary {field} differs from v3 top eight counts for {device}")


def audit_cleaned_cohort(
    selected: pd.DataFrame,
    events: pd.DataFrame,
    reference_events: pd.DataFrame,
    validation_events: pd.DataFrame,
    hourly: pd.DataFrame,
    summary: pd.DataFrame,
    *,
    input_dir: Path,
) -> dict[str, Any]:
    """Fail on contradictory source rows. Count valid unknowns and missing optional fields."""
    _require_columns(selected, ["device_id", "selected_rank", "participant_id"], "selected")
    _require_columns(summary, ["device_id", *METADATA], "device summary")
    _require_columns(events, EVENT_FIELDS, "event exposures")
    _require_columns(hourly, HOUR_FIELDS, "hourly summary")
    if selected.empty:
        raise ValueError("selected devices are empty")
    selected_ids = set(selected["device_id"])
    for frame, name in ((selected, "selected"), (summary, "device summary"),
                        (events, "event exposures"), (hourly, "hourly summary")):
        _check_ids(frame["device_id"], f"{name}.device_id")
        if not set(frame["device_id"]).issubset(selected_ids):
            raise ValueError(f"unexpected device_id in {name}")
    _unique(selected, ["device_id"], "selected")
    _unique(summary, ["device_id"], "device summary")
    if set(summary["device_id"]) != selected_ids:
        raise ValueError("device summary is missing selected device_id values")
    ranks = _integers(selected["selected_rank"], "selected_rank")
    if sorted(ranks) != list(range(1, len(selected) + 1)):
        raise ValueError("selected_rank must enumerate selected devices once")
    _equal(_texts(selected["participant_id"]), ranks.map(lambda rank: f"P{rank:02d}"), "participant_id")
    _integers(summary["age"], "registered age")
    _compare_metadata(selected, summary.set_index("device_id"),
                      [field for field in METADATA if field in selected], "selected")
    manifest, manifest_hash = _read_manifest(Path(input_dir), len(selected))
    registry_hash = _registry_metadata(summary, selected_ids, Path(input_dir), manifest)

    _check_ids(events["event_id"], "event_id")
    _check_ids(events["app_id"], "app_id")
    _unique(events, ["event_id", "app_id"], "event exposures")
    _check_clock(events, name="event", clock="timestamp")
    if not _integers(events["is_active"], "is_active").eq(1).all():
        raise ValueError("event exposures include is_active other than 1")
    installed = _texts(events["is_installed"])
    if not _integers(installed[installed != ""], "is_installed").isin([0, 1]).all():
        raise ValueError("invalid is_installed")
    for field, limit in (("longitude", 180), ("latitude", 90)):
        values = _texts(events[field])
        positions = pd.to_numeric(values[values != ""], errors="coerce")
        if not positions.between(-limit, limit).fillna(False).all():
            raise ValueError(f"invalid recorded {field}")
    _unique(events[["event_id", "device_id", "timestamp", "longitude", "latitude"]].drop_duplicates(),
            ["event_id"], "event identity")
    _compare_metadata(events[["device_id", *METADATA]].drop_duplicates().reset_index(drop=True),
                      summary.set_index("device_id"), METADATA, "event")
    empty_categories, empty_labels = _app_mapping(events)
    _check_split(events, reference_events, REFERENCE)
    _check_split(events, validation_events, VALIDATION)
    enriched = events.assign(eligible=_flags(events["task_eligible"], "task_eligible"))
    ties = _audit_hours(enriched, hourly)
    _audit_summary(enriched, summary)
    phases = {}
    for phase, total_field in ((REFERENCE, "reference_active_event_app_rows"),
                               (VALIDATION, "validation_active_event_app_rows")):
        sub = enriched[enriched["phase"].eq(phase)]
        if len(sub) > manifest[total_field]:
            raise ValueError(f"{phase} exceeds total rows in the v3 source manifest")
        phases[phase] = {
            "active_hours": int(hourly["phase"].eq(phase).sum()),
            "event_app_exposures": len(sub),
            "unique_events": int(sub["event_id"].nunique()),
            "unique_apps": int(sub["app_id"].nunique()),
            "task_eligible_exposures": int(sub["eligible"].sum()),
            "unknown_context_exposures": int(sub["app_context"].eq("unknown_or_unmapped").sum()),
            "primary_context_tie_hours": ties[phase],
        }
    zero_coordinates = (pd.to_numeric(events["longitude"], errors="coerce").eq(0)
                        & pd.to_numeric(events["latitude"], errors="coerce").eq(0))
    return {
        "status": "passed",
        "source_schema_version": SCHEMA,
        "source_manifest_sha256": manifest_hash,
        "source_registry_metadata_verified": registry_hash is not None,
        "source_registry_sha256": registry_hash,
        "selected_devices": len(selected), "event_app_exposures": len(events),
        "unique_event_app_pairs": len(events), "unique_events": int(events["event_id"].nunique()),
        "active_hours": len(hourly), "primary_context_tie_hours": sum(ties.values()),
        "unknown_context_exposures": int(events["app_context"].eq("unknown_or_unmapped").sum()),
        "taxonomy_only_exposures": int(events["app_context"].eq("taxonomy_profile_only").sum()),
        "empty_category_exposures": empty_categories, "empty_label_id_exposures": empty_labels,
        "zero_coordinate_exposures": int(zero_coordinates.sum()),
        "zero_coordinate_events": int(events.loc[zero_coordinates, "event_id"].nunique()),
        "optional_metadata_missing_devices": {
            field: int(_texts(summary[field]).eq("").sum()) for field in METADATA if field != "age"
        },
        "optional_metadata_missing_exposures": {
            field: int(_texts(events[field]).eq("").sum()) for field in METADATA if field != "age"
        },
        "optional_event_fields_missing_rows": {
            field: int(_texts(events[field]).eq("").sum()) for field in ("longitude", "latitude", "is_installed")
        },
        "phases": phases,
    }


def load_hour_coverage(
    coverage_path: Path, events: pd.DataFrame, selected_ids: set[str], *, source_manifest: dict | None = None,
) -> pd.DataFrame:
    """Validate the original-event inventory, then summarize hours with at least one raw event.

    The upstream event-time CSV left-joins app activity onto *every* device event. Its
    semicolon-separated active_app_ids preserve the integer IDs before v3 classification.
    Unmatched grid hours have no recorded source event. Their telemetry coverage is unknown.
    """
    path = Path(coverage_path)
    fields = ["device_id", "event_id", "timestamp", "hour", "has_app_event_rows",
              "active_app_rows", "inactive_app_rows", "active_app_ids"]
    records = pd.read_csv(path, usecols=fields, dtype="string", keep_default_na=False, encoding="utf-8-sig")
    _check_ids(records["device_id"], "original event.device_id")
    _check_ids(records["event_id"], "original event.event_id")
    _unique(records, ["event_id"], "original event inventory")
    for field in ("active_app_rows", "inactive_app_rows"):
        records[field] = _integers(records[field], f"original event.{field}")
    records["has_app_event_rows"] = _flags(records["has_app_event_rows"], "original event.has_app_event_rows")
    has_details = records["active_app_rows"].gt(0) | records["inactive_app_rows"].gt(0)
    _equal(records["has_app_event_rows"], has_details, "original app-detail flag vs app rows")
    active = records["active_app_rows"].gt(0)
    _equal(records["active_app_ids"].ne(""), active, "original active_app_ids vs app rows")
    times = _timestamps(records["timestamp"], "original event.timestamp")
    _equal(records["hour"], times.dt.strftime("%Y-%m-%d %H:00:00"), "original event.hour")
    if source_manifest is not None:
        before_holdout = times.lt(cleaning.VALIDATION_START)
        expected_totals = {
            "selected_event_count_in_window": len(records), "active_event_count": int(active.sum()),
            "active_event_app_rows": int(records["active_app_rows"].sum()),
            "reference_active_event_app_rows": int(records.loc[before_holdout, "active_app_rows"].sum()),
            "validation_active_event_app_rows": int(records.loc[~before_holdout, "active_app_rows"].sum()),
        }
        for field, value in expected_totals.items():
            if source_manifest.get(field) != value:
                raise ValueError(f"original event inventory disagrees with v3 cleaning_manifest.{field}")

    # The historical 59-device export has an independent count of all raw events. This
    # detects deletion even of a record with no app rows which v3 alone cannot detect.
    details_path = path.with_name("talkingdata_59_app_details_summary.json")
    if details_path.is_file():
        totals = json.loads(details_path.read_bytes())
        checks = {
            "raw_events_may1_7": len(records), "events_with_app_rows": int(has_details.sum()),
            "active_event_app_rows": int(records["active_app_rows"].sum()),
            "inactive_event_app_rows": int(records["inactive_app_rows"].sum()),
        }
        if any(totals.get(field) != value for field, value in checks.items()):
            raise ValueError("original event inventory counts disagree with its source summary")

    records = records.loc[records["device_id"].isin(selected_ids)].copy()
    active_records = records.loc[records["active_app_rows"].gt(0)].set_index("event_id")
    _require_columns(events, ["device_id", "event_id", "timestamp", "app_id"], "v3 event exposures")
    _check_ids(events["device_id"], "v3 event.device_id")
    _check_ids(events["event_id"], "v3 event.event_id")
    _check_ids(events["app_id"], "v3 event.app_id")
    _unique(events, ["event_id", "app_id"], "v3 exposures vs original events")
    _unique(events[["event_id", "device_id", "timestamp"]].drop_duplicates(), ["event_id"], "v3 event identity")
    observed = events.groupby("event_id", sort=False).agg(
        device_id=("device_id", "first"), timestamp=("timestamp", "first"),
        active_app_rows=("app_id", "size"), app_ids=("app_id", frozenset),
    )
    if set(active_records.index) != set(observed.index):
        raise ValueError("original active event_id set differs from v3 exposures")
    active_records = active_records.reindex(observed.index)
    for field in ("device_id", "timestamp", "active_app_rows"):
        _equal(active_records[field], observed[field], f"original event.{field} vs v3")
    for key, text in active_records["active_app_ids"].items():
        listed = text.split(";")
        if len(listed) != observed.at[key, "active_app_rows"] or set(listed) != observed.at[key, "app_ids"]:
            raise ValueError(f"original active_app_ids differ from v3 exposures for event_id {key}")

    hours = records.groupby(["device_id", "hour"], sort=True).agg(
        original_event_count=("event_id", "size"), events_with_app_details=("has_app_event_rows", "sum"),
        original_active_app_exposures=("active_app_rows", "sum"),
        original_inactive_app_exposures=("inactive_app_rows", "sum"),
    ).reset_index().rename(columns={"hour": "hour_key"})
    hours["events_missing_app_details"] = hours["original_event_count"] - hours["events_with_app_details"]
    hours["coverage_status"] = "recorded_inactive_and_missing_app_details"
    hours.loc[hours["events_missing_app_details"].eq(0), "coverage_status"] = "recorded_inactive_apps_only"
    hours.loc[hours["events_with_app_details"].eq(0), "coverage_status"] = "recorded_events_no_app_details"
    hours.loc[hours["original_active_app_exposures"].gt(0), "coverage_status"] = "recorded_active_app_exposure"
    return hours[[*HOUR_KEY, "original_event_count", "events_with_app_details", "events_missing_app_details",
                  "original_active_app_exposures", "original_inactive_app_exposures", "coverage_status"]]
