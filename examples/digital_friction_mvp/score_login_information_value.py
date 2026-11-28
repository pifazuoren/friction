"""Validate the six frozen windows and summarize decisions without pooling them as independent people."""
import argparse
from collections import Counter, defaultdict
from copy import deepcopy
from itertools import combinations, product
import hashlib
import json
from pathlib import Path

from check_social_memory_run import request_packet
from proto.hourly_intention import opportunity_id_for_task

ARMS = ("location_known", "location_unknown")


def sum_observed(values):
    values = [v for v in values if v is not None]
    if any(type(v) is not bool for v in values):
        raise ValueError("An endpoint must be true, false, or unobserved")
    return {"yes": sum(values), "valid": len(values)}


def pair_disagreement(pairs):
    observed = [(a, b) for a, b in pairs if a is not None and b is not None]
    return {"different": sum(a != b for a, b in observed), "comparable": len(observed)}


def window_scores(rows):
    groups = defaultdict(lambda: defaultdict(dict))
    for r in rows:
        slot = (r["actor"], r["day"], r["hour"])
        if r["arm"] not in ARMS or r["repeat"] in groups[slot][r["arm"]]:
            raise ValueError("Unexpected arm or duplicate replicate")
        groups[slot][r["arm"]][r["repeat"]] = r
    if len(groups) != 6 or sorted(Counter(p for p, _, _ in groups).values()) != [2, 2, 2]:
        raise ValueError("Expected two windows per person for three residents")
    scores = {}
    for endpoint in ("target_entered", "operation_started"):
        windows = []
        by_arm = defaultdict(list)
        within, between = [], []
        for (actor, day, hour), arms in sorted(groups.items()):
            if any(set(arms[a]) != {1, 2, 3} for a in ARMS):
                raise ValueError("Every arm must include three distinct replicates at each window")
            values = {a: [arms[a][rep][endpoint] for rep in (1, 2, 3)] for a in ARMS}
            for a, outcomes in values.items():
                by_arm[a].extend(outcomes)
                within.extend(combinations(outcomes, 2))
            between.extend(product(values[ARMS[0]], values[ARMS[1]]))
            windows.append({"actor": actor, "day": day, "hour": hour,
                            **{a: sum_observed(v) for a, v in values.items()}})
        scores[endpoint] = {
            "windows": windows, "arms": {a: sum_observed(v) for a, v in by_arm.items()},
            "within_condition": pair_disagreement(within), "between_conditions": pair_disagreement(between),
        }
    return scores


def _wire_observation(wire, module, slot, descriptions):
    """Check where the treatment appears on the wire. Compare all inputs upstream of Needs."""
    packet = request_packet(wire["request"])
    text = descriptions[slot["arm"]]
    target_id = slot["target_opportunity_id"]
    fields = []
    if module == "app_needs":
        fields = [(f, "visible_description") for f in packet["inputs"]["actionable_task_facts"]
                  if f.get("visible_description") == text]
        if len(fields) != 1:
            raise ValueError("Needs must expose the focal description exactly once")
    elif module == "app_plan":
        obs = packet["inputs"]
        offers = [x for x in obs["available_opportunities"] if x["opportunity_id"] == target_id]
        if len(offers) != 1:
            raise ValueError("Plan did not see the designated opportunity")
        fields = [(offers[0], "visible_description")]
        goal = obs.get("current_intention") or {}
        if goal.get("opportunity_id") == target_id:
            fields.append((goal, "visible_description"))
    else:
        task = packet["Current Task"] if module == "task_appraisal" else packet["task"]
        if opportunity_id_for_task(task["task_id"]) != target_id:
            return None
        fields = [(task, "description" if module == "retry_review" else "visible_description")]
    for obj, name in fields:
        if obj.get(name) != text:
            raise ValueError(f"{module} omitted or changed the designated task's description")
        obj[name] = "<focal description>"
    if any(d and d in json.dumps(packet, ensure_ascii=False) for d in descriptions.values()):
        raise ValueError(f"{module} received a treatment outside the designated current task")
    if module not in ("app_needs", "app_plan"):
        return True
    # Plan legitimately receives the independently sampled Needs reply, and the
    # corresponding daily App candidates. Task options and all other inputs must match.
    if module == "app_plan":
        packet.pop("digital_needs")
        packet.pop("channels")
        packet["actions"] = [a for a in packet["actions"] if not a.startswith("habitual_app@")]
    norm = deepcopy(wire["request"])
    msg = next(m for m in norm["messages"] if m["role"] == "user")
    prefix = msg["content"].split("{", 1)[0]
    msg["content"] = prefix + json.dumps(packet, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(json.dumps(norm, sort_keys=True).encode()).hexdigest()


def verify_run(folder):
    """Score the recorded actions and check the actual model messages before comparing arms."""
    from run_login_value_pairs import measured, read_trace
    design = json.loads((folder / "design.json").read_bytes())
    if hashlib.sha256((folder / "experiment_source.zip").read_bytes()).hexdigest() != design["source_sha256"]:
        raise ValueError("The experiment source differs from the design")
    rows = json.loads((folder / "trials.json").read_bytes())
    if len(rows) != 36 or len(design["order"]) != 36:
        raise ValueError("Expected 36 planned and completed trials")
    fingerprints = defaultdict(lambda: defaultdict(set))
    observed_draws = defaultdict(set)
    response_ids = set()
    stages = defaultdict(Counter)
    phase_counts = Counter()
    decisions = []
    for row, slot in zip(rows, design["order"], strict=True):
        if any(row[k] != v for k, v in slot.items()):
            raise ValueError("A result does not match the scheduled trial")
        trial = folder / "trials" / str(slot["trial_id"])
        journal = (trial / "calls.json").read_bytes()
        if hashlib.sha256(journal).hexdigest() != row["calls_sha256"]:
            raise ValueError("Provider journal differs from the completed trial")
        calls = json.loads(journal)
        if len(calls) != row["request_count"]:
            raise ValueError("Provider request count differs from the result")
        trace = read_trace(trial / "trace")
        rebuilt = measured(slot, trace, calls)
        if any(row.get(k) != v for k, v in rebuilt.items()):
            raise ValueError("Reported result differs from the underlying requests and executed events")
        plan = next((r for r in trace if r["module"] == "app_plan" and r["kind"] == "intent_validation"), {})
        fields = (
            "case", "arm", "repeat", "hourly_action", "target_entered", "operation_started", "technical_failure",
            "needs", "appraisal", "raw_strategy_scores", "rule_weights", "llm_weights", "final_weights",
            "strategy_draw", "outcome_draw", "strategy", "outcome", "retry_review", "requests_by_module",
        )
        decision = {k: row[k] for k in fields}
        decision["opened_channel"] = plan.get("accepted_opened_channel")
        decisions.append(decision)
        native_requests = [r for r in trace if r["kind"] == "request"]
        for native, call in zip(native_requests, calls, strict=True):
            rid = call.get("response_id")
            if not rid or rid in response_ids or call["model"] != design["model"] or not call["dispatched"]:
                raise ValueError("Missing or duplicated provider reply")
            response_ids.add(rid)
            mod = native["module"]
            phase_counts[mod, native["phase"]] += 1
            if native["phase"] == "initial" and mod in {"app_needs","app_plan","task_appraisal","strategy","retry_review"}:
                verified = _wire_observation(call, mod, slot, design["scenarios"])
                if verified:
                    stages[row["arm"]][mod] += 1
                    if mod in ("app_needs", "app_plan"):
                        fingerprints[row["case"]][mod].add(verified)
        for sample in ("strategy_draw", "outcome_draw"):
            if row[sample] is not None:
                key = (row["case"], row["chosen_opportunity_id"], row["decision_index"], sample)
                observed_draws[key].add(row[sample])
    for case, modules in fingerprints.items():
        if set(modules) != {"app_needs", "app_plan"} or any(len(shas) != 1 for shas in modules.values()):
            raise ValueError(f"Inputs besides the focal description differ at {case}")
    if len(fingerprints) != 6 or any(len(draws) != 1 for draws in observed_draws.values()):
        raise ValueError("Case coverage or paired environment draws differ")
    return {"model": design["model"], "provider_requests": len(response_ids),
            "source_sha256": design["source_sha256"], "frozen_manifest_sha256": design["frozen_manifest_sha256"],
            "scenarios": design["scenarios"],
            "requests_by_phase": [{"module": m, "phase": p, "count": n} for (m, p), n in sorted(phase_counts.items())],
            "description_visible_by_stage": {a: dict(v) for a, v in stages.items()},
            "endpoints": window_scores(rows), "decisions": decisions}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path, help="Folder containing the 36 frozen trials and provider journals")
    args = parser.parse_args()
    print(json.dumps(verify_run(args.run_dir), ensure_ascii=False, indent=2))
