"""Resolve resident profiles and their reference devices for the weekly and paired studies."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path


EXAMPLE = Path(__file__).resolve().parent
DATA = EXAMPLE.parents[1] / "agentsociety_data" / "elderly"
DATA_10 = DATA / "10person_v3"
DATA_27 = DATA / "27person_v1"
PROFILES_10 = EXAMPLE / "profiles.json"
PROFILES_27 = EXAMPLE / "cohorts" / "27person_v1" / "profiles_27.json"
AUDIT_27 = PROFILES_27.with_name("profiles_27_audit.csv")
MAX_RESIDENTS = 30
# simulationengine accepts integer, file-supplied citizen IDs in this range.
_MAX_NATIVE_ID = 100_000_000
# The supplied audit identifies its reference devices by rank. Pin those ranks to the
# original pack even if an unrelated roster has matching registered ages and genders.
_RANKED_DEVICE_IDS_27_SHA256 = "0c6f09ce582c3874a96f94e3bcc887df03386efaeb1260bd337ea09806dc4c3e"


@dataclass(frozen=True)
class CohortInputs:
    profiles: Path
    devices: Path
    reference: Path
    heldout: Path
    audit: Path | None


def _check_count(count: int) -> None:
    if type(count) is not int or not 1 <= count <= MAX_RESIDENTS:
        raise ValueError(f"Resident count must be between 1 and {MAX_RESIDENTS}")


def resident_ids(cohort: list[dict]) -> tuple[int, ...]:
    """Read an archived panel in binding order, including archives with nonconsecutive actor IDs."""
    if not isinstance(cohort, list):
        raise ValueError("Expected a resident binding list")
    _check_count(len(cohort))
    for row in cohort:
        if not isinstance(row, dict) or any(type(row.get(k)) is not int for k in
                                            ("agent_id", "profile_id", "selected_rank")):
            raise ValueError("Each binding needs integer actor ID, profile ID and selected rank")
        if not 1 <= row["agent_id"] <= _MAX_NATIVE_ID or row["agent_id"] != row["profile_id"]:
            raise ValueError("The resident and native profile IDs must match")
        if not isinstance(row.get("device_id"), str) or not row["device_id"].strip():
            raise ValueError("Each resident needs a reference device ID")
    ordered = sorted(cohort, key=lambda row: row["selected_rank"])
    if [r["selected_rank"] for r in ordered] != list(range(1, len(ordered) + 1)):
        raise ValueError("Expected distinct resident binding ranks starting at 1")
    ids = tuple(r["agent_id"] for r in ordered)
    if ids != tuple(sorted(set(ids))) or len({r["device_id"] for r in ordered}) != len(ordered):
        raise ValueError("Duplicate or misordered resident bindings or reused reference device")
    return ids


def _profiles(path: Path, count: int) -> list[dict]:
    people = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(people, list) or len(people) < count:
        raise ValueError(f"Not enough distinct profiles for {count} residents in {path.name}")
    if any(not isinstance(p, dict) or type(p.get("id")) is not int or not 1 <= p["id"] <= _MAX_NATIVE_ID for p in people):
        raise ValueError(f"Every native resident profile needs an integer id within 1..{_MAX_NATIVE_ID}")
    # main._load_profile_index indexes the entire file, including the suffix of a subset.
    if len({p["id"] for p in people}) != len(people):
        raise ValueError("Duplicate resident profile IDs")
    return people


def validate_bindings(replay, profiles_path: Path | str, count: int) -> list[dict]:
    _check_count(count)
    people = _profiles(Path(profiles_path), count)
    assignments = replay.assignments_for_agent_ids([p["id"] for p in people[:count]])
    bindings = [dict(agent_id=agent, profile_id=agent, selected_rank=a.selected_rank, device_id=a.device_id)
                for agent, a in assignments.items()]
    resident_ids(bindings)
    return bindings


def _verify_supplied_audit(profiles: list[dict], mapping: Path) -> None:
    with AUDIT_27.open(encoding="utf-8-sig", newline="") as stream:
        audit = list(csv.DictReader(stream))
    with mapping.open(encoding="utf-8-sig", newline="") as stream:
        devices = sorted(csv.DictReader(stream), key=lambda r: int(r["selected_rank"]))
    ids = "\n".join(r["device_id"] for r in devices[:27]).encode()
    if len(audit) != 27 or len(profiles) != 27 or sha256(ids).hexdigest() != _RANKED_DEVICE_IDS_27_SHA256:
        raise ValueError("The supplied 27 profiles require their matching ranked 27-device pack")
    for rank, (p, row, device) in enumerate(zip(profiles, audit, devices[:27], strict=True), 1):
        label = f"P{rank:02d}"
        if not (p["name"] == row["编号"] == device.get("participant_id") == label
                and p["id"] == int(row["绑定排名"]) == int(device["selected_rank"]) == rank
                and row["登记年龄"] == device["age"]
                and row["登记性别"] == {"M": "男", "F": "女"}.get(device["gender"])):
            raise ValueError(f"Reference registration or profile binding disagrees with the audit for {label}")
        for key, column in (("education", "合成学历"), ("occupation", "合成职业"), ("persona", "合成人格")):
            if p.get(key) != row[column]:
                raise ValueError(f"{label} differs from the supplied audit in {column}")
        for key, column in (("digital_experience", "数字经验"), ("vision_limit", "视力受限"),
                            ("past_fraud_experience", "诈骗经历指数")):
            if p.get(key) != float(row[column]):
                raise ValueError(f"{label} differs from the supplied audit in {column}")
        if not row["家庭背景"] or row["家庭背景"] not in p["background_story"]:
            raise ValueError(f"{label} family background differs from the supplied audit")


def resolve_inputs(count: int, *, profiles: Path | str | None = None,
                   data_dir: Path | str | None = None) -> CohortInputs:
    """Keep the historical small-cohort defaults and support larger or explicitly paired inputs."""
    _check_count(count)
    if count > 27 and (profiles is None or data_dir is None):
        raise ValueError(f"当前配套资料只有 27 人。运行 {count} 人请同时指定 --profiles 与 --data-dir。")
    explicit = Path(profiles).expanduser().resolve() if profiles is not None else None
    # Accept the user's original copy outside the repository as well as our bundled copy.
    uses_supplied = explicit == PROFILES_27 or (
        explicit is not None and PROFILES_27.is_file() and explicit.read_bytes() == PROFILES_27.read_bytes()
    )
    folder = Path(data_dir).expanduser().resolve() if data_dir is not None else (
        DATA_27 if count > 10 or uses_supplied else DATA_10
    )
    suffix = "selected_devices.csv"
    mappings = sorted(folder.glob(f"talkingdata_elderly_*_{suffix}"))
    if len(mappings) != 1:
        raise ValueError(f"Expected one TalkingData selected-device file in {folder}, found {len(mappings)}")
    mapping = mappings[0]
    prefix = mapping.name.removesuffix(suffix)
    if explicit is None:
        if prefix == "talkingdata_elderly_27_":
            explicit, uses_supplied = PROFILES_27, True
        elif prefix == "talkingdata_elderly_10_":
            explicit = PROFILES_10
        else:
            raise ValueError("Supply --profiles to select resident profiles for this device pack")
    people = _profiles(explicit, count)
    if uses_supplied:
        _verify_supplied_audit(people, mapping)
    return CohortInputs(profiles=explicit, devices=mapping, reference=folder / (prefix + "reference_hourly_bundle_day1_3.csv"),
                        heldout=folder / (prefix + "validation_hourly_bundle_day4_7.csv"),
                        audit=AUDIT_27 if uses_supplied else None)
