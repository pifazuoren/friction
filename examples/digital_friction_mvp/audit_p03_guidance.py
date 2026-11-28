"""Recompute the P03 guidance comparison from provider exchanges and executed hourly events."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
from statistics import mean

from check_social_memory_run import request_packet
from proto.app_entry.wire import parse_compact_reply
from run_habit_execution_probe import digest
from run_login_value_pairs import fingerprint, read_trace
from run_p03_guidance_pairs import measure
from score_login_information_value import _wire_observation


def summarize(rows):
    def endpoint(key):
        values = [row[key] for row in rows if row[key] is not None]
        if any(type(v) is not bool for v in values):
            raise ValueError(f"Invalid boolean endpoint {key}")
        return {"yes": sum(values), "observed": len(values)}

    def distribution(key):
        values = [r[key] for r in rows if r[key] is not None]
        return {"count": len(values), "mean": mean(values) if values else None,
                "minimum": min(values, default=None), "maximum": max(values, default=None)}

    return {
        "planned": len(rows),
        **{k: endpoint(k) for k in ("target_entered", "help_requested", "guidance_delivered",
                                    "operation_started", "technical_failure")},
        **{k: distribution(k) for k in ("expected_help_effectiveness", "raw_avoid_score", "final_avoid_probability")},
        "requested_strategies": dict(Counter(r["requested_strategy"] for r in rows if r["requested_strategy"])),
        "outcomes": dict(Counter(r["outcome"] for r in rows if r["outcome"])),
    }


def audit(folder):
    design = json.loads((folder / "design.json").read_bytes())
    rows = json.loads((folder / "trials.json").read_bytes())
    if digest(folder / "experiment_source.zip") != design["source_sha256"]:
        raise ValueError("Experiment source archive has changed")
    cases = ("P03-D4-10", "P03-D5-19")
    arms = ("unavailable", "available")
    expected = {(case, arm, rep) for case in cases for arm in arms for rep in range(1, 6)}
    if len(rows) != len(expected) or {(r["case"], r["arm"], r["repeat"]) for r in rows} != expected:
        raise ValueError("Incomplete two-window, five-repeat experiment")
    ids, decisions = set(), []
    baseline = defaultdict(set)
    stages = defaultdict(Counter)
    phases = Counter()
    for slot, row in zip(design["order"], rows, strict=True):
        if any(row[k] != v for k, v in slot.items()) or row["actor"] != 3:
            raise ValueError("Unexpected scheduled resident decision")
        trial = folder / "trials" / slot["trial_id"]
        journal = trial / "calls.json"
        if digest(journal) != row["calls_sha256"]:
            raise ValueError("Provider journal has changed")
        calls = json.loads(journal.read_bytes())
        trace = read_trace(trial / "trace")
        rebuilt = measure(slot, trace, calls)
        if any(row.get(k) != v for k, v in rebuilt.items()):
            raise ValueError("Published decision differs from recorded execution")
        accepted_strategy_calls = {t["call_id"] for t in trace if t["module"] == "strategy"
                                   and t["kind"] == "parse" and t.get("parsed")}
        for req, wire in zip((t for t in trace if t["kind"] == "request"), calls, strict=True):
            rid = wire["response_id"]
            if not rid or rid in ids or not wire["dispatched"] or wire["model"] != design["model"]:
                raise ValueError("Missing or reused provider response")
            ids.add(rid)
            module = req["module"]
            phases[module, req["phase"]] += 1
            if req["call_id"] in accepted_strategy_calls and row["raw_strategy_scores"]:
                raw = parse_compact_reply(wire["raw"])
                if raw is None or any(raw.get(k) != v for k, v in row["raw_strategy_scores"].items()):
                    raise ValueError("The original strategy scores differ from the accepted scores")
            if req["phase"] != "initial" or module not in ("app_needs", "app_plan", "task_appraisal", "strategy", "retry_review"):
                continue
            observed = _wire_observation(wire, module, slot, design["scenarios"])
            if not observed:  # A different task could be selected in this hour.
                continue
            stages[slot["arm"]][module] += 1
            if module in ("app_needs", "app_plan"):
                baseline[slot["case"], module].add(observed)
            elif module in ("task_appraisal", "strategy"):
                packet = request_packet(wire["request"])
                task = packet["Current Task"] if module == "task_appraisal" else packet["task"]
                task.pop("visible_description")
                if module == "strategy":
                    appraisal = packet.pop("task_appraisal")  # Generated independently this hour.
                    if (rebuilt["appraisal"].get("expected_help_effectiveness") is not None
                            and appraisal["expected_help_effectiveness"] != rebuilt["appraisal"]["expected_help_effectiveness"]):
                        raise ValueError("The help evaluation sent to strategy differs from the recorded appraisal")
                baseline[slot["case"], module].add(fingerprint(packet))
        if row["target_entered"] and row["rule_weights"]:
            baseline[slot["case"], "rule_weights"].add(fingerprint(row["rule_weights"]))
            baseline[slot["case"], "strategy_draw"].add(row["strategy_draw"])

        fields = ("case", "arm", "repeat", "hourly_action", "target_entered", "technical_failure", "help_requested",
                  "guidance_delivered", "requested_strategy", "strategy", "operation_started", "outcome", "appraisal",
                  "raw_strategy_scores", "final_weights", "strategy_draw", "support_delivery_status")
        observed = {k: row[k] for k in fields}
        if row["target_entered"] is True:
            observed["raw_avoid_score"] = (row["raw_strategy_scores"] or {}).get("avoid_score")
            observed["final_avoid_probability"] = (row["final_weights"] or {}).get("avoid")
            observed["expected_help_effectiveness"] = (row["appraisal"] or {}).get("expected_help_effectiveness")
        else:
            observed.update(raw_avoid_score=None, final_avoid_probability=None, expected_help_effectiveness=None)
        decisions.append(observed)
    if any(len(x) != 1 for x in baseline.values()):
        raise ValueError(f"Common inputs or environment draws varied: {[k for k, v in baseline.items() if len(v) != 1]}")
    return {
        "model": design["model"], "provider_requests": len(ids), "source_sha256": design["source_sha256"],
        "frozen_manifest_sha256": design["frozen_manifest_sha256"],
        "scenarios": design["scenarios"], "initial_prompt_exposures": dict(stages),
        "provider_calls_by_phase": {f"{m}/{p}": n for (m, p), n in sorted(phases.items())},
        "by_arm": {arm: summarize([r for r in decisions if r["arm"] == arm]) for arm in arms},
        "by_window": {c: {a: summarize([r for r in decisions if (r["case"], r["arm"]) == (c, a)])
                          for a in arms} for c in cases},
        "decisions": decisions,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    print(json.dumps(audit(parser.parse_args().run_dir), ensure_ascii=False, indent=2))
