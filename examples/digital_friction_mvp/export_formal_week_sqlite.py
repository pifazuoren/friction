"""Archive only the certified experiments' SQLite observation tables for independent rescoring."""

import argparse
from collections import defaultdict
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
from tempfile import NamedTemporaryFile
from uuid import UUID

from formal_week_prefix import file_sha


def read(path):
    return json.loads(path.read_bytes())


def scope(runs):
    experiments = {}
    days = defaultdict(list)
    provenance = {}
    for folder in runs:
        worlds = folder / "worlds"
        design, final = read(worlds / "design.json"), read(worlds / "run-complete.json")
        if final["evidence_mode"] != "production" or final["design_sha256"] != file_sha(
            worlds / "design.json"
        ):
            raise ValueError("The archive requires completed and verified production runs")
        seed = design["seed"]
        if str(seed) in provenance:
            raise ValueError("Repeated seed")
        provenance[str(seed)] = final["design_sha256"]
        ids = sorted(r["agent_id"] for r in design["cohort"])
        cp = read(folder / "prefix/day3.json")
        if cp["sha256"] != final["day3_sha256"]:
            raise ValueError("The prefix differs from the completed study")
        origin = str(UUID(cp["data"]["parent_exp"]))
        if origin in experiments:
            raise ValueError("A native prefix was reused across seeds")
        experiments[origin] = [seed, "common"]
        days[origin].extend((d, ids) for d in (1, 2, 3))
        for arm in design["arms"]:
            for day in range(4, 8):
                for hour in range(24):
                    receipt = read(worlds / arm / "main" / f"D{day}-{hour:02}" / "complete.json")
                    run_id = str(UUID(receipt["native_experiment_id"]))
                    if experiments.setdefault(run_id, [seed, arm]) != [seed, arm]:
                        raise ValueError("An experiment UUID was reused by different worlds")
                    if hour == 23:
                        days[run_id].append((day, ids))
    return experiments, days, provenance


def archive(source, out, experiments, days, provenance):
    """Source is attached read-only. The global configuration can contain provider credentials."""
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        with closing(sqlite3.connect(out.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            receipt = json.loads(conn.execute("SELECT receipt FROM formal_export").fetchone()[0])
        if receipt["design_sha256"] != provenance or receipt["experiments"] != experiments:
            raise ValueError("The existing evidence database belongs to another set of experiments")
        return receipt
    with NamedTemporaryFile(dir=out.parent, prefix=".formal-sqlite-", delete=False) as handle:
        tmp = Path(handle.name)
    try:
        with closing(sqlite3.connect(tmp, uri=True)) as db:
            db.execute("ATTACH DATABASE ? AS original", (source.resolve().as_uri() + "?mode=ro",))
            db.execute("BEGIN")
            columns = "id, name, num_day, status, cur_day, cur_t, input_tokens, output_tokens, created_at, updated_at"
            db.execute(
                f"CREATE TABLE as_experiment AS SELECT {columns} FROM original.as_experiment WHERE 0"
            )
            tables = {}
            for uid in sorted(experiments):
                uuid = UUID(uid)
                prefix = "as_" + str(uuid).replace("-", "_") + "_"
                inserted = db.execute(
                    f"INSERT INTO as_experiment SELECT {columns} FROM original.as_experiment WHERE id=?",
                    (uuid.hex,),
                ).rowcount
                if inserted != 1:
                    raise ValueError(f"Missing native experiment metadata for {uid}")
                names = [
                    row[0]
                    for row in db.execute(
                        "SELECT name FROM original.sqlite_master WHERE type='table' AND substr(name,1,?)=? ORDER BY name",
                        (len(prefix), prefix),
                    )
                ]
                if not names or not all(re.fullmatch(r"[A-Za-z0-9_]+", n) for n in names):
                    raise ValueError(f"Unexpected native SQLite tables for {uid}")
                for name in names:
                    db.execute(f'CREATE TABLE "{name}" AS SELECT * FROM original."{name}"')
                    tables[name] = db.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
                for day, actors in days.get(uid, []):
                    daily = db.execute(
                        f'SELECT agent_id,t FROM "{prefix}mvp_status" WHERE day=? ORDER BY agent_id', (day,)
                    )
                    if list(daily) != [(i, 1) for i in actors]:
                        raise ValueError(f"SQLite resident/day mismatch for {uid} day {day}")
            receipt = dict(
                schema="formal-week-observations-v1",
                experiments=experiments,
                design_sha256=provenance,
                source_table_rows=tables,
                verified_resident_days=sum(len(ids) for ds in days.values() for _, ids in ds),
                metadata_columns=columns.split(", "),
            )
            db.execute("CREATE TABLE formal_export (receipt TEXT NOT NULL)")
            db.execute("INSERT INTO formal_export VALUES(?)", (json.dumps(receipt, sort_keys=True),))
            db.commit()
            if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise ValueError("Incomplete SQLite observation archive")
        os.link(tmp, out)
        return receipt
    finally:
        tmp.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, nargs="+", required=True)
    parser.add_argument("--source", type=Path, default=Path("agentsociety_data/sqlite.db"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    result = archive(args.source, args.output, *scope(args.runs))
    print(json.dumps(dict(sqlite_sha256=file_sha(args.output), **result), indent=2))
