"""Derive daily reflection state from completed November cohort runs, keeping their recorded actions fixed."""
import argparse
import asyncio
from collections import Counter, defaultdict
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import UUID

from proto.llm_psychology import maybe_generate_daily_reflection


def read_events(db, experiment, residents, duration):
    prefix = "as_" + str(UUID(experiment)).replace("-", "_")
    boundaries = set(db.execute(f'SELECT agent_id, day FROM "{prefix}_mvp_status"'))
    if not all((a, day) in boundaries for a in residents for day in range(1, duration + 1)):
        raise ValueError("Missing archived daily status boundaries")
    events = defaultdict(list)
    seen = set()
    source = hashlib.sha256()
    sql = (f'SELECT agent_id,day,t,task_id,task_family,strategy_type,outcome_type,payload_json '
           f'FROM "{prefix}_proto_attempt_rows" ORDER BY day,t,id')
    for actor, day, tick, task_id, family, strategy, result, raw in db.execute(sql):
        key = (actor, day, tick, task_id)
        if key in seen or actor not in residents or not 0 <= day < duration:
            raise ValueError("Duplicate or out-of-range recorded task")
        seen.add(key)
        payload = json.loads(raw)
        outcome = payload["outcome"]
        if outcome["outcome_type"] != result or payload["strategy"]["strategy_type"] != strategy:
            raise ValueError("SQLite outcome or strategy contradicts its recorded payload")
        decision = {k: payload[k] for k in ("requested_strategy_type", "support_request_id", "support_request",
                    "support_response", "support_delivery_status") if k in payload}
        decision.update({k: outcome[k] for k in ("help_used", "avoid_reason") if k in outcome},
                        primary_reason=result, strategy_type=strategy, task_family=family)
        event = dict(day=day, t=tick, attempt_uid=task_id, scenario=family, decision=decision)
        events[actor, day].append(event)
        source.update(json.dumps([key, raw], ensure_ascii=False).encode())
        source.update(b"\n")
    return events, source.hexdigest()


async def rebuild(db, manifest, config):
    if config["runtime"]["proto_llm_daily_reflection_enabled"] or manifest["stage_count"] != 1:
        raise ValueError("Replay requires one continuous stage with archived rule-generated reflections")
    residents = range(1, manifest["agent_count"] + 1)
    duration = manifest["total_days"]
    events, evidence_hash = read_events(db, manifest["exp_id"], residents, duration)
    days = defaultdict(dict)
    counters = Counter()
    changes = []
    for actor in residents:
        state = dict(proto_daily_reflection={}, proto_last_reflection_day=-1, proto_daily_reflection_history=[])
        for current_day in range(1, duration):
            yesterday = events[actor, current_day - 1]
            updates, reflection = await maybe_generate_daily_reflection(
                llm=None, current_day=current_day, last_reflection_day=state["proto_last_reflection_day"],
                event_log=yesterday, digital_emotion_state={}, task_domain_memory={}, help_effect_memory={},
                reflection_history=state["proto_daily_reflection_history"],
            )
            state.update(updates)
            days[current_day][actor] = deepcopy(state)
            if reflection is None:
                continue
            if reflection.source != "rule":
                raise ValueError("Unexpected reflection source during an offline reconstruction")
            counts = state["proto_daily_reflection"]["event_counts"]
            counters["reflections"] += 1
            old_labels = Counter(e["decision"]["primary_reason"] for e in yesterday)
            previous = old_labels["failure_even_with_help"] + old_labels["abandon_midway"]
            if previous != counts["help_failure_count"]:
                changes.append(dict(actor=actor, event_day=current_day, legacy_help_failure_count=previous,
                                    corrected_help_failure_count=counts["help_failure_count"]))
            counters["settled_events_used"] += len(yesterday)
            counters["unknown_failure_count"] += counts["unknown_failure_count"]
    return {"group": manifest["group_id"], "experiment": manifest["exp_id"],
            "attempt_rows_sha256": evidence_hash, "days": days,
            "changed_help_failure_counts": changes, "counts": dict(counters)}


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


async def run(data, output):
    if output.exists():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    inventory = []
    # Publish the derivatives together; a failed scan leaves earlier runs intact.
    with TemporaryDirectory(dir=output.parent) as scratch:
        dest = Path(scratch) / "derived"
        dest.mkdir(mode=0o700)
        db = sqlite3.connect((data / "sqlite.db").resolve().as_uri() + "?mode=ro", uri=True)
        try:
            db.execute("BEGIN")
            with patch.dict(os.environ, {"PROTO_LLM_DAILY_REFLECTION_ENABLED": "false"}):
                for cohort in ("scheduled_login", "social_memory_7d"):
                    for cfg in sorted((data / "runs" / cohort).glob("*/resolved_config.json")):
                        files = list(cfg.parent.glob("exp_group_manifest_*.json"))
                        manifest = json.loads(files[0].read_bytes()) if len(files) == 1 else []
                        if len(manifest) != 1 or manifest[0].get("status") != "ok" or not manifest[0].get("exp_id"):
                            inventory.append(dict(group=cfg.parent.name, status="no_completed_manifest"))
                            continue
                        archive = await rebuild(db, manifest[0], json.loads(cfg.read_bytes()))
                        group = cfg.parent.name
                        if group != archive["group"]:
                            raise ValueError("Group directory and experiment manifest disagree")
                        write(dest / f"{group}.json", archive)
                        changed = archive["changed_help_failure_counts"]
                        inventory.append(dict(group=group, status="rebuilt", counts=archive["counts"],
                                              person_days_with_count_change=len(changed),
                                              legacy_minus_corrected=sum(x["legacy_help_failure_count"]
                                                  - x["corrected_help_failure_count"] for x in changed)))
        finally:
            db.close()
        write(dest / "index.json", inventory)
        dest.rename(output)
    return inventory


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--data", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args()
    print(json.dumps(asyncio.run(run(args.data, args.out)), ensure_ascii=False, indent=2))
