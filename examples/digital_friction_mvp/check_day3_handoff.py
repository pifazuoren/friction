"""Compare the recorded day-3 boundaries of two completed cohort runs, without reading held-out labels."""

import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
from uuid import UUID

from analysis_login_difficulty import _baseline
from check_scheduled_login import one


def load_boundary(folder, database=None):
    config = json.loads((folder / "resolved_config.json").read_bytes())
    group = folder.name
    manifest = one(json.loads((folder / f"exp_group_manifest_{group}.json").read_bytes()), "run manifest")
    if manifest["group_id"] != group or manifest["status"] != "ok":
        raise ValueError("Expected a completed cohort run")
    inputs = {}
    for name, key in (("profiles.json", "profiles_sha256"), ("devices.csv", "device_mapping_hash"),
                      ("replay.csv", "reference_hash")):
        digest = hashlib.sha256((folder / "inputs" / name).read_bytes()).hexdigest()
        expected = config[key]
        if expected not in (digest, digest[:16]):
            raise ValueError(f"Archived {name} differs from the run configuration")
        inputs[name] = digest
    cohort = config["cohort"]
    exp = str(UUID(manifest["exp_id"]))
    residents = {}
    path = database if database is not None else folder / "run_evidence.sqlite"
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        for person in cohort:
            agent = person["agent_id"]
            if agent in residents:
                raise ValueError(f"Duplicate resident {agent}")
            residents[agent] = _baseline(db, exp, agent, person["device_id"])
    if not residents:
        raise ValueError("Empty cohort")
    return cohort, inputs, (manifest["pair_seed"], config["runtime"]["proto_paired_environment_seed"]), residents


def compare(left, right, database=None):
    people_a, inputs_a, seeds_a, a = load_boundary(left, database)
    people_b, inputs_b, seeds_b, b = load_boundary(right, database)
    if sorted(people_a, key=lambda p: p["agent_id"]) != sorted(people_b, key=lambda p: p["agent_id"]):
        raise ValueError("Different resident, profile or device assignments")
    checks = {"habit": "habit_hash", "replay_snapshot": "baseline_hash",
              "settled_task_facts": "settled_episode_hash", "recorded_handoff": "recorded_handoff_hash"}
    different = {label: [agent for agent in sorted(a) if a[agent][field] != b[agent][field]]
                 for label, field in checks.items()}
    return {
        "runs": [left.name, right.name], "residents": len(a), "inputs_match": inputs_a == inputs_b,
        "seeds": [seeds_a, seeds_b], "seeds_match": seeds_a == seeds_b,
        "different_residents": different,
        "recorded_start_matches": inputs_a == inputs_b and seeds_a == seeds_b and not different["recorded_handoff"],
        "scope": "Compared the saved boundary status and settled task facts; helper private state, native stream and simulator internals are not verified by this comparison.",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("first", type=Path)
    parser.add_argument("second", type=Path)
    parser.add_argument("--require-match", action="store_true", help="Exit 1 if the recorded starts differ")
    parser.add_argument("--database", type=Path, help="Read both experiments from the native SQLite database")
    args = parser.parse_args()
    report = compare(args.first, args.second, args.database)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.require_match and not report["recorded_start_matches"]:
        raise SystemExit(1)
