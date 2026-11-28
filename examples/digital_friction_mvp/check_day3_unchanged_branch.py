"""Compare unchanged post-checkpoint branches, including sampled actions and technical failures."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from uuid import UUID

EVENTS = {
    ("hourly_intention", "hourly_intention"), ("hourly_intention", "goal_outcome"),
    ("hourly_intention", "opportunity_published"), ("app_entry", "entry"),
    ("app_needs", "phone_use_resolution"), ("strategy", "sample"), ("outcome", "sample"), ("task", "decision"),
}
LOG_METADATA = {"timestamp", "tick_id", "group_id", "code_hash"}


def read(folder, role):
    cfg = json.loads((folder / "resolved_config.json").read_bytes())
    receipt = json.loads((folder / "day4_model_replies.json").read_bytes())
    if receipt.pop("mode") != role or receipt["verified_model_exchanges"] <= 0:
        raise ValueError(f"Missing {role} receipt")
    if cfg["settings"].get("STAGE_DAYS") != "7":
        raise ValueError("This check expects a seven-day run")
    residents = {p["agent_id"] for p in cfg["cohort"]}
    routes = Counter()
    events = defaultdict(list)
    for f in sorted((folder / "trace").glob("*.jsonl")):
        for line in f.open():
            row = json.loads(line)
            module, kind = row.get("module"), row.get("kind")
            if (module, kind) not in EVENTS or row["simulation_day"] < 3:
                continue
            if row["group_id"] != folder.name or row["agent_id"] not in residents:
                raise ValueError("Wrong experiment or resident in the trace")
            k = (row["agent_id"], row["simulation_day"], row["hour"], module, kind)
            if kind == "hourly_intention":
                routes[k[:3]] += 1
            events[k].append({name: value for name, value in row.items() if name not in LOG_METADATA})
    expected = {(person, day, hour) for person in residents for day in range(3, 7) for hour in range(24)}
    if set(routes) != expected or any(n != 1 for n in routes.values()):
        raise ValueError("Missing or duplicated resident-hour routes")
    return cfg, receipt, events


def status_rows(folder, database, residents):
    manifest, = json.loads((folder / f"exp_group_manifest_{folder.name}.json").read_bytes())
    if manifest["group_id"] != folder.name or manifest["status"] != "ok":
        raise ValueError("Expected a completed native experiment")
    table = "as_" + str(UUID(manifest["exp_id"])).replace("-", "_") + "_mvp_status"
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        rows = conn.execute(f"SELECT agent_id,day,t,status_json FROM {table} WHERE day BETWEEN 3 AND 7")
        states = {}
        for agent, day, tick, raw in rows:
            key = (agent, day, tick)
            if key in states or agent not in residents or tick != 1:
                raise ValueError("Unexpected or duplicated daily status")
            states[key] = json.loads(raw)
    if len(states) != 5 * len(residents):
        raise ValueError("Missing daily status after the shared prefix")
    return states


def compare(capture, resume, database=None):
    first, left, a = read(capture, "record")
    second, right, b = read(resume, "replay")
    if left != right or first["cohort"] != second["cohort"]:
        raise ValueError("Different actor assignments or sets of verified model exchanges")
    for source, target in [("PROTO_CAPTURE_DAY3", "PROTO_RESUME_DAY3"),
                           ("PROTO_BRANCH_RECORD_REPLIES", "PROTO_BRANCH_REPLAY_REPLIES")]:
        if Path(first["settings"][source]).resolve() != Path(second["settings"][target]).resolve():
            raise ValueError("The branches used different checkpoint or model recording paths")
    if a != b:
        changed = sorted(k for k in a.keys() | b.keys() if a.get(k) != b.get(k))
        raise ValueError(f"{len(changed)} differing trace groups; first: {changed[0]}")
    counts = Counter()
    for (_, _, _, module, kind), rows in a.items():
        counts[f"{module}/{kind}"] += len(rows)
    result = dict(residents=len(first["cohort"]), matched_hours=counts["hourly_intention/hourly_intention"],
                verified_model_exchanges=left["verified_model_exchanges"], event_counts=dict(sorted(counts.items())),
                model_replay="all recorded exchanges consumed without a new model call",
                scope="unchanged digital decision workflow, days 4 through 7")
    if database is not None:
        residents = {r["agent_id"] for r in first["cohort"]}
        lstate = status_rows(capture, database, residents)
        rstate = status_rows(resume, database, residents)
        if lstate != rstate:
            different = [k for k in lstate if lstate[k] != rstate.get(k)]
            raise ValueError(f"Daily exported state differs for {len(different)} rows; first: {different[0]}")
        result["matched_daily_status_rows"] = len(lstate)
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("capture", type=Path)
    cli.add_argument("resume", type=Path)
    cli.add_argument("--output", type=Path)
    cli.add_argument("--database", type=Path, help="Also compare the native exported daily state of each resident")
    args = cli.parse_args()
    result = json.dumps(compare(args.capture, args.resume, args.database), ensure_ascii=False, indent=2)
    if args.output:
        with args.output.open("x") as out:
            out.write(result + "\n")
    print(result)
