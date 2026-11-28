"""Score a completed seven-day cohort against the archived device data after execution."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from uuid import UUID

from analysis_entry_calibration_comparison import build_history, load_model, load_observations
from analysis_five_day_cohort import heldout_activity
from check_social_memory_run import load_rows, request_packet
from proto.app_entry.intention_contract import TASK_DISPOSITION_VERSION, has_actionable_target


DAYS = range(4, 8)
INPUT_FILES = {"heldout.csv": "evaluation_heldout_sha256", "replay.csv": "reference_hash",
               "devices.csv": "device_mapping_hash", "profiles.json": "profiles_sha256"}


def read(path):
    return json.loads(path.read_bytes())


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                             allow_nan=False).encode()).hexdigest()


def split(day):
    """Prespecified before treatment. D7 was included in earlier published aggregate analyses."""
    return "internal_evaluation" if day == 7 else "development"


def scores(rows):
    eligible = [r for r in rows if r["status"] == "valid"]
    out = {"hours": len(rows), "status": dict(Counter(r["status"] for r in rows)), "scored": len(eligible),
           "all_reference_active_hours": sum(r["observed"] > 0 for r in rows)}
    for method in ("simulated", "habit"):
        counts = Counter(("active" if r["observed"] else "idle", "active" if r[method] else "idle") for r in eligible)
        tp, tn = counts["active", "active"], counts["idle", "idle"]
        pos, neg = tp + counts["active", "idle"], tn + counts["idle", "active"]
        pos_recall, neg_recall = (tp / pos if pos else None), (tn / neg if neg else None)
        out[method] = {
            "correct_active": tp, "correct_idle": tn, "observed_active": pos, "observed_idle": neg,
            "predicted_active": tp + counts["idle", "active"], "predicted_idle": tn + counts["active", "idle"],
            "active_recall": pos_recall, "idle_recall": neg_recall,
            "balanced_accuracy": None if not pos or not neg else (pos_recall + neg_recall) / 2,
            "exposure_count_mae": sum(abs(r[method] - r["observed"]) for r in eligible) / len(eligible) if eligible else None,
            "correct_primary_context": sum(r[method + "_category"] == r["observed_category"] for r in eligible),
        }
    out["simulated_categories_and_exposures"] = dict(sum((Counter(r["counts"]) for r in eligible), Counter()))
    out["hour_actions"] = dict(Counter(r["choice"] for r in eligible))
    routine = [r for r in eligible if r["choice"] in {"habitual_app", "no_app", "defer_goal", "drop_goal", "leave_pending", "recall_goal"}]
    out["valid_non_processing_hours"] = len(routine)
    out["active_non_processing_hours"] = sum(r["simulated"] > 0 for r in routine)
    out["phone_resolution_sources"] = dict(Counter(r["phone_resolution"] for r in eligible if r["phone_resolution"]))
    out["accepted_vs_executed_disagreements"] = sum(r["route_changed"] for r in eligible)
    out["task_decision_status"] = dict(Counter(r["task_decision_status"] for r in rows if r["task_decision_status"]))
    task_hours = [r for r in rows if "task_disposition" in r]
    if task_hours:
        # A valid disposition survives a failed secondary phone query. Device metrics
        # above still require an independently observed activity for this hour.
        out["first_stage_task_choices"] = dict(Counter(r["task_disposition"] for r in task_hours
                                                       if r["task_disposition"] is not None))
        out["first_stage_missing_choices"] = sum(r["task_disposition"] is None for r in task_hours)
        out["after_task_activity_status"] = dict(Counter(r["after_task_activity_status"] for r in task_hours
                                                         if r["after_task_activity_status"] is not None))
    return out


def summarize(rows):
    return {scope: scores([r for r in rows if scope == "all" or r["opportunity"] == scope])
            for scope in ("all", "actionable", "free", "unobserved")}


def traces(folder, ids):
    hourly = defaultdict(list)
    episodes = {}
    for path in sorted((folder / "trace").glob("*.jsonl")):
        with path.open() as log:
            for raw in log:
                row = json.loads(raw)
                if row["group_id"] != folder.name:
                    raise ValueError("Foreign trace record")
                actor = row.get("agent_id")
                if actor not in ids:
                    continue
                day, hour = row["talkingdata_day"], row["hour"]
                if row["kind"] == "decision" and row["module"] == "task" and row["status"] == "completed":
                    event_id = row["episode_id"]
                    key = actor, event_id
                    if key in episodes:
                        raise ValueError("Duplicate task settlement")
                    episodes[key] = {"day": day, "hour": hour, "task_family": row["task_family"], "outcome": row["outcome"],
                                     "strategy": row["action"], "delivery": row.get("support_delivery_status"),
                                     "episode_id": event_id, "helplessness_change": row.get("helplessness_delta")}
                if day in DAYS:
                    hourly[actor, day, hour].append(row)
    return hourly, episodes


def route_details(events):
    routes = [r for r in events if (r["module"], r["kind"]) == ("hourly_intention", "hourly_intention")]
    if len(routes) > 1:
        raise ValueError("Duplicate hourly execution")
    route = routes[0] if routes else {}
    plans = [r for r in events if (r["module"], r["kind"], r.get("phase")) == ("app_plan", "request", "initial")]
    packet = request_packet(plans[0]) if plans else None
    opportunity = ("actionable" if has_actionable_target(packet["inputs"]) else "free") if packet else "unobserved"
    choices = [r["resolution"] for r in events if r["kind"] == "phone_use_resolution"]
    tasks = [r for r in events if (r["module"], r["kind"]) == ("task", "decision")]
    accepted = route.get("accepted_choice") or {}
    choice = route.get("executed_choice")
    details = dict(opportunity=opportunity, choice=choice,
                   route_changed=bool(accepted and accepted.get("kind") != choice),
                   phone_resolution=choices[-1].get("source") if choices else None,
                   task_decision_status=tasks[-1]["status"] if tasks else None)
    if packet and packet.get("schema_version") == TASK_DISPOSITION_VERSION:
        receipt = route.get("task_phone_resolution") or {}
        details["task_disposition"] = accepted.get("kind")
        details["after_task_activity_status"] = receipt.get("status")
        if receipt:
            if receipt["task_intent"] != accepted or (receipt["status"] == "technical_failure") != route["technical_failure"]:
                raise ValueError("Task disposition and phone-stage receipt disagree")
            details["phone_resolution"] = receipt["source"]
    return route, packet, plans, details


def model_meter(folder, db, uid, hourly):
    transport_path = folder / "day4_model_replies.json"
    tape = read(transport_path) if transport_path.is_file() else None
    calls = Counter((r["module"], r["phase"]) for events in hourly.values() for r in events if r["kind"] == "request")
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as con:
        result = con.execute("SELECT input_tokens,output_tokens,created_at,updated_at FROM as_experiment WHERE id=?",
                             (UUID(uid).hex,)).fetchone()
    if result is None:
        raise ValueError("Missing official token meter")
    in_tokens, out_tokens, start, end = result
    return {"database_input_tokens_entire_run": in_tokens, "database_output_tokens_entire_run": out_tokens,
            "database_start_utc": start, "database_end_utc": end,
            "wall_minutes": (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() / 60,
            "post_boundary_branch_transport": tape,
            "post_boundary_instrumented_requests": {f"{module}/{phase}": count for (module, phase), count in sorted(calls.items())},
            "meter_scope": "Native engine usage for this run. Branch transport counts cover D4–7 only. Instrumented modules form a subset."}


def build(folder, db):
    folder = folder.resolve()
    config = read(folder / "resolved_config.json")
    group = folder.name
    manifest, = read(folder / f"exp_group_manifest_{group}.json")
    if manifest["status"] != "ok" or manifest["group_id"] != group or manifest["total_days"] != 7:
        raise ValueError("Expected one completed seven-day cohort")
    if sha256((folder / "experiment_source.zip").read_bytes()).hexdigest() != config["source_sha256"]:
        raise ValueError("Source archive checksum mismatch")
    hashes = {key: sha256((folder / "inputs" / key).read_bytes()).hexdigest() for key in INPUT_FILES}
    for name, field in INPUT_FILES.items():
        if not hashes[name].startswith(config[field]) or len(config[field]) < 16:
            raise ValueError(f"Input checksum mismatch for {name}")
    people = config["cohort"]
    ids = {p["agent_id"]: p for p in people}
    if len(ids) != len(people) or len({p["device_id"] for p in people}) != len(people):
        raise ValueError("Expected separate agent and reference device per resident")
    replay = load_rows(folder, "app_entry_replay_summary", group)
    if {(r["device_id"], int(r["agent_id"]), int(r["selected_rank"])) for r in replay} != {
            (p["device_id"], p["agent_id"], p["selected_rank"]) for p in people}:
        raise ValueError("Source ranks differ between cohort and replay")
    native = heldout_activity(folder, folder / "inputs/heldout.csv", manifest, replay, DAYS)
    if native != read(folder / "seven_day_cohort_report.json")["heldout_activity"]:
        raise ValueError("Native activity summary disagrees with source exports")
    ref = load_observations(folder / "inputs/replay.csv", (1, 2, 3))
    obs = load_observations(folder / "inputs/heldout.csv", DAYS)
    pred, fail = {}, set()
    for day in DAYS:
        good, bad = load_model(folder / f"app_entry_rollout_hourly_{group}.csv",
                               folder / f"app_entry_rollout_errors_{group}.csv", day)
        pred.update(good)
        fail.update(bad)
    history = build_history(ref, {(p["device_id"], day, h) for p in people for day in DAYS for h in range(24)})
    cats = {(r["device_id"], int(r["talkingdata_day"]), int(r["hour"])): json.loads(r["app_context_counts_json"])
            for r in load_rows(folder, "app_entry_rollout_hourly", group)}
    hourly, episodes = traces(folder, ids)
    rows = []
    reads = []
    for actor, p in sorted(ids.items(), key=lambda pair: pair[1]["selected_rank"]):
        for day in DAYS:
            for hour in range(24):
                key = p["device_id"], day, hour
                actual = pred.get(key)
                expected_status = "valid" if actual is not None else "technical_failure" if key in fail else "missing"
                route, packet, plans, details = route_details(hourly[actor, day, hour])
                if (expected_status == "valid") != (route.get("status") == "accepted"):
                    raise ValueError("Hourly action and exported activity disagree")
                row = dict(person=f"P{p['selected_rank']:02d}", day=day, hour=hour, split=split(day),
                           status=expected_status, observed=obs[key].count, observed_category=obs[key].context,
                           habit=history[key].count, habit_category=history[key].context,
                           simulated=actual.count if actual else None, simulated_category=actual.context if actual else None,
                           counts=cats.get(key, {}), **details)
                if actual is not None and actual.count != sum(row["counts"].values()):
                    raise ValueError("Selected app quantities do not add up to the exported total")
                rows.append(row)
                if packet and route.get("status") == "accepted":
                    recent = packet["inputs"].get("recent_task_episodes", [])
                    wire_episodes = {e.get("episode_id"): e for e in recent}
                    for eid in route.get("input_episode_ids", []):
                        source = episodes.get((actor, eid))
                        if source and source["day"] < day and eid in wire_episodes:
                            item = wire_episodes[eid]
                            fields = {"strategy_type": "strategy", "outcome_type": "outcome", "task_family": "task_family",
                                      "support_delivery_status": "delivery"}
                            if any(item.get(wire) != source[saved] for wire, saved in fields.items()):
                                raise ValueError("Displayed cross-day memory differs from the source settlement")
                            reads.append({"person": row["person"], "settlement": source, "read_at": [day,hour],
                                          "choice": row["choice"], "request_sha256": digest(plans[0]["messages"])})
    totals = scores(rows)
    if (totals["scored"] != native["total"]["scored_hours"] or
            totals["simulated"]["correct_idle"] != native["total"].get("observed_idle_simulated_idle", 0)):
        raise ValueError("Scored hours disagree with native validation")
    roster = [(r["person"],r["day"],r["hour"],r["split"]) for r in rows]
    by_person = {}
    for name in sorted({r["person"] for r in rows}):
        person = [r for r in rows if r["person"] == name]
        by_person[name] = {part: summarize([r for r in person if part == "whole_week_post_boundary" or r["split"] == part])
                           for part in ("whole_week_post_boundary", "development", "internal_evaluation")}
    # Expose up to one genuine cross-day source link per target day and person.
    examples = {}
    for link in reads:
        examples.setdefault((link["person"],link["read_at"][0]), link)
    checkpoint = config["settings"].get("PROTO_RESUME_DAY3") or config["settings"].get("PROTO_CAPTURE_DAY3")
    checkpoint_hash = None
    if checkpoint:
        record = read(Path(checkpoint))
        if digest(record["data"]) != record["sha256"]:
            raise ValueError("Corrupt common starting point")
        checkpoint_hash = record["sha256"]
    return {"group": group, "source_sha256": config["source_sha256"], "input_sha256": hashes,
            "checkpoint_sha256": checkpoint_hash,
            "split": {"sha256": digest(roster), "rule": "D4-6 development, D7 internal evaluation. Prior work used cohort aggregates.",
                      "counts": dict(Counter(r["split"] for r in rows))}, "resident_scores": by_person,
            "all_people": summarize(rows), "model_meter": model_meter(folder, db, manifest["exp_id"], hourly),
            "verified_cross_day_reads": list(examples.values()), "hours": rows}


def compare(baseline, treatment):
    if (baseline["input_sha256"] != treatment["input_sha256"] or
            baseline["split"]["sha256"] != treatment["split"]["sha256"]):
        raise ValueError("Different device inputs or evaluation clock")
    pairs = defaultdict(list)
    transitions = Counter()
    for old, new in zip(baseline["hours"], treatment["hours"], strict=True):
        identifying = ("person", "day", "hour", "split", "observed", "observed_category", "habit", "habit_category")
        if any(old[k] != new[k] for k in identifying):
            raise ValueError("Different matched device hour")
        transitions[old["opportunity"], new["opportunity"]] += 1
        if old["status"] == new["status"] == "valid":
            pairs[old["person"], old["split"]].append((old, new))
    paired = {}
    for key, group in pairs.items():
        left, right = zip(*group)
        paired.setdefault(key[0], {})[key[1]] = {
            "common_hours": len(group), "baseline": scores(left), "treatment": scores(right),
            "different_activity": sum(bool(a["simulated"]) != bool(b["simulated"]) for a,b in group),
            "different_choice": sum(a["choice"] != b["choice"] for a,b in group),
        }
    return {"baseline": baseline["group"], "treatment": treatment["group"],
            "identical_checkpoint": bool(baseline["checkpoint_sha256"] and
                                         baseline["checkpoint_sha256"] == treatment["checkpoint_sha256"]),
            "task_availability_baseline_to_treatment": {f"{a}/{b}": n for (a,b),n in sorted(transitions.items())},
            "compared_on_common_valid_hours": paired}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--compare-to", type=Path, help="Earlier result generated by this same scoring program")
    args = parser.parse_args()
    result = build(args.run_dir, args.database)
    if args.compare_to:
        result["comparison"] = compare(read(args.compare_to), result)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        stream.write("\n")
