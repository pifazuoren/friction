"""Independently verify the two-window P03 narrative comparison from its actual exchanges."""
import argparse
from collections import Counter, defaultdict
from copy import deepcopy
import json
from math import isclose
from pathlib import Path

from audit_p03_guidance import summarize
from check_social_memory_run import request_packet
from proto.app_entry.wire import parse_compact_reply
from run_habit_execution_probe import digest
from run_login_value_pairs import fingerprint, read_trace
from run_p03_guidance_pairs import measure as measure_guidance


SOURCES = {"P03-D4-10": "001", "P03-D5-19": "003"}
ARMS = ("retained", "removed")
UPSTREAM = ("app_needs", "app_plan", "task_appraisal")
SCORES = {"attempt_self": "attempt_self_score", "seek_help_then_attempt": "seek_help_score", "avoid": "avoid_score"}
FACT = "昨天有人帮也没做成"
FEELING = "，我还是没底"
MANAGEABLE = " The experience still felt manageable."
HARD = " The experience made the task feel hard to control."


def check(condition, problem):
    if not condition:
        raise ValueError(problem)


def _leaf_paths(module):
    if module in ("app_needs", "app_plan"):
        return {("inputs", "latest_reflection", "rule_interpretation"): ((FACT + FEELING, FACT),)}
    if module == "task_appraisal":
        return {("Retrieved Episodic Memory",): ((HARD, ""), (MANAGEABLE, ""))}
    if module == "strategy":
        return {("daily_reflection", "text"): ((FACT + FEELING, FACT),),
                ("retrieved_episodic_memory", "text"): ((HARD, ""), (MANAGEABLE, ""))}
    raise ValueError(f"Unexpected pinned stage {module}")


def check_request(reference, actual, case, module, arm):
    """Compare each request/parameter against the archival wire, only at source-attributed fields."""
    check(arm in ARMS and case in SOURCES, "Unrecognized contrast")
    expected = deepcopy(reference)
    packet = request_packet(expected)
    changed = []
    for path, substitutions in _leaf_paths(module).items():
        obj = packet
        for key in path[:-1]:
            obj = obj[key]
        leaf = obj[path[-1]]
        for old, new in substitutions:
            count = leaf.count(old)
            if count:
                check(count == 1, f"Unexpected repeated narrative at {module}/{path}")
                changed.append(old)
                if arm == "removed":
                    leaf = leaf.replace(old, new)
        obj[path[-1]] = leaf
    target = {
        "app_needs": [FACT + FEELING], "app_plan": [FACT + FEELING],
        "task_appraisal": [MANAGEABLE] + ([HARD] if case == "P03-D5-19" else []),
        "strategy": [FACT + FEELING] + ([HARD] if case == "P03-D5-19" else []),
    }[module]
    check(Counter(changed) == Counter(target), f"Archive contains unexpected narrative for {case}/{module}")
    message = next(m for m in expected["messages"] if m["role"] == "user")
    if arm == "removed":
        prefix = message["content"].split("{", 1)[0]
        message["content"] = prefix + json.dumps(packet, ensure_ascii=False)
    check(actual == expected, f"Wire differs outside designated removal for {case}/{arm}/{module}")
    return len(target)


def check_no_leak(request):
    text = "\n".join(m["content"] for m in request["messages"])
    check(not any(phrase in text for phrase in ("我还是没底", MANAGEABLE.strip(), HARD.strip())),
          "Rule-generated interpretation remains in an ablated outgoing message")


def check_replay(wire, original, trial_id, module):
    check(wire.get("provenance") == "fixed_parent_response" and wire.get("dispatched") is False
          and wire.get("source_trial_id") == trial_id and wire.get("source_module") == module
          and wire.get("source_request_sha256") == original["request_sha256"] == fingerprint(original["request"])
          and wire.get("request_sha256") == fingerprint(wire["request"])
          and all(wire.get(k) == original[k] for k in ("raw", "response_id", "model", "state")),
          "Replayed response differs from its indicated archived provider exchange")


def check_weights(raw, row, prior):
    check(row["rule_weights"] == prior["rule_weights"] and row["strategy_draw"] == prior["strategy_draw"],
          "The pre-existing rule weights or matched random draw changed")
    if row["strategy_source"] != "hybrid_blended":
        return  # A fallback must stay visible and is excluded from accepted model-score summaries.
    scores = {key: raw[field] for key, field in SCORES.items()}
    check(all(type(v) in (int, float) and 0 <= v <= 1 for v in scores.values()),
          "Provider returned a nonnumeric or out-of-range score")
    check(all(row["raw_strategy_scores"][field] == raw[field] for field in SCORES.values()),
          "Accepted strategy scores differ from provider reply")
    total = sum(scores.values())
    weights = {k: v / total if total > 1e-9 else 1 / 3 for k, v in scores.items()}
    check(all(isclose(row["llm_weights"][k], v) for k, v in weights.items()), "Incorrect model weights")
    mixed = {k: max(.05, .7 * v + .3 * row["rule_weights"][k]) for k, v in weights.items()}
    final = {k: v / sum(mixed.values()) for k, v in mixed.items()}
    check(all(isclose(row["final_weights"][k], v) for k, v in final.items()), "Incorrect execution weights")
    cumulative = 0
    for key, prob in final.items():
        cumulative += prob
        if row["strategy_draw"] <= cumulative or key == "avoid":
            check(key == row["requested_strategy"], "Model choice and sampled native action disagree")
            break


def _load(path):
    return json.loads(path.read_bytes())


def audit(folder, source):
    design = _load(folder / "design.json")
    rows = _load(folder / "trials.json")
    source_design = _load(source / "design.json")
    check(design["model"] == source_design["model"] and
          design["frozen_manifest_sha256"] == source_design["frozen_manifest_sha256"],
          "Provider or frozen source changed")
    check(digest(folder / "experiment_source.zip") == design["source_sha256"], "Source archive has changed")
    source_responses = {w["response_id"] for p in (source / "trials").glob("*/calls.json") for w in _load(p)}
    expected = {(c, a, rep) for c in SOURCES for a in ARMS for rep in range(1, 6)}
    check(len(rows) == 20 and {(r["case"], r["arm"], r["repeat"]) for r in rows} == expected,
          "Incomplete two-window, five-repeat comparison")
    decisions = []
    calls_seen = set()
    phases, reused_by_stage = Counter(), Counter()
    changes_by_window = defaultdict(dict)
    strategy_inputs = defaultdict(set)
    for slot, row in zip(design["order"], rows, strict=True):
        check(all(row[k] == v for k, v in slot.items()), "Result differs from its planned assignment")
        case, arm = slot["case"], slot["arm"]
        trial = folder / "trials" / slot["trial_id"]
        ref = source / "trials" / SOURCES[case]
        prior = _load(ref / "result.json")
        check(prior["case"] == case and prior["arm"] == "available" and prior["repeat"] == 1 and
              prior["actor"] == row["actor"] == 3 and prior["target_opportunity_id"] == row["target_opportunity_id"],
              "Incorrect source decision")
        check(SOURCES[case] == slot["source_trial_id"] and
              digest(ref / "calls.json") == prior["calls_sha256"] == slot["source_calls_sha256"],
              "Historical provider journal changed")
        historical = _load(ref / "calls.json")
        source_trace = read_trace(ref / "trace")
        source_by_stage = {r["module"]: w for r, w in zip(
            (e for e in source_trace if e["kind"] == "request"), historical, strict=True) if r["phase"] == "initial"}
        native = read_trace(trial / "trace")
        replay = _load(trial / "recorded_upstream.json")
        live = _load(trial / "calls.json")
        check(digest(trial / "calls.json") == row["calls_sha256"] and row["request_count"] == len(live)
              and row["reused_upstream_count"] == len(replay), "Wrong count or checksum for actual HTTP calls")
        native_requests = [e for e in native if e["kind"] == "request"]
        check(tuple(r["module"] for r in native_requests[:3]) == UPSTREAM and len(replay) == 3,
              "Expected exactly three archived upstream responses")
        check(len(live) + len(replay) == len(native_requests), "Missing dispatch or replay")
        accepted = {r["call_id"] for r in native if r["kind"] == "parse" and r["module"] == "strategy" and r.get("parsed")}
        raw = {}
        initial_strategy_requests = 0
        wires = []
        for i, (req, wire) in enumerate(zip(native_requests, [*replay, *live], strict=True)):
            mod, phase = req["module"], req["phase"]
            if i < len(UPSTREAM):
                original = source_by_stage[mod]
                check(phase == "initial", "Unexpected repair in pinned upstream response")
                check_replay(wire, original, SOURCES[case], mod)
                n = check_request(original["request"], wire["request"], case, mod, arm)
                if arm == "removed":
                    changes_by_window[case][mod] = n
                wires.append(wire)
                reused_by_stage[mod] += 1
            else:
                wires.append(wire)
                rid = wire.get("response_id")
                check(rid and rid not in source_responses and rid not in calls_seen and wire["dispatched"]
                      and wire["state"] == "answered" and wire["model"] == design["model"]
                      and wire["request_sha256"] == fingerprint(wire["request"]), "Missing or reused provider response")
                calls_seen.add(rid)
                phases[mod, phase] += 1
                if mod == "strategy" and phase == "initial":
                    initial_strategy_requests += 1
                    n = check_request(source_by_stage[mod]["request"], wire["request"], case, mod, arm)
                    if arm == "removed":
                        changes_by_window[case][mod] = n
                    strategy_inputs[case, arm].add(wire["request_sha256"])
                if req["call_id"] in accepted:
                    raw = parse_compact_reply(wire["raw"]) or {}
            if arm == "removed":
                check_no_leak(wire["request"])
        check(initial_strategy_requests == 1, "Expected one new initial strategy judgment per decision")
        rebuilt = measure_guidance({**slot, "arm": "available"}, native, wires)
        fields = ("target_entered", "hourly_action", "technical_failure", "rule_weights", "llm_weights",
                  "raw_strategy_scores", "strategy_source", "strategy_status", "final_weights", "strategy_draw",
                  "outcome_draw", "requested_strategy", "strategy", "outcome", "operation_started", "help_requested",
                  "guidance_delivered", "appraisal")
        check(all(rebuilt[k] == row[k] for k in fields), "Summary differs from native execution")
        check(rebuilt["target_entered"] and prior["appraisal"] == rebuilt["appraisal"], "Upstream state changed")
        check_weights(raw, rebuilt, prior)
        decisions.append({
            **{k: rebuilt[k] for k in fields if k != "appraisal"}, "case": case, "arm": arm, "repeat": row["repeat"],
            "expected_help_effectiveness": prior["appraisal"]["expected_help_effectiveness"],
            "raw_avoid_score": raw.get("avoid_score") if row["strategy_source"] == "hybrid_blended" else None,
            "final_avoid_probability": rebuilt["final_weights"]["avoid"],
        })
    check(len(strategy_inputs) == 4 and all(len(v) == 1 for v in strategy_inputs.values()),
          "Independent repeats received different initial strategy requests")
    return {
        "model": design["model"], "source_sha256": design["source_sha256"],
        "frozen_manifest_sha256": design["frozen_manifest_sha256"], "provider_requests": len(calls_seen),
        "provider_requests_by_phase": {f"{m}/{p}": n for (m, p), n in sorted(phases.items())},
        "replayed_upstream": dict(reused_by_stage), "historical_trials": SOURCES,
        "narrative_removals_per_initial_request": dict(changes_by_window),
        "strategy_request_sha256": {c: {a: next(iter(strategy_inputs[c, a])) for a in ARMS} for c in SOURCES},
        "by_arm": {a: summarize([d for d in decisions if d["arm"] == a]) for a in ARMS},
        "by_window": {c: {a: summarize([d for d in decisions if d["case"] == c and d["arm"] == a])
                          for a in ARMS} for c in SOURCES}, "decisions": decisions,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("source_guidance_run", type=Path)
    args = parser.parse_args()
    print(json.dumps(audit(args.run_dir, args.source_guidance_run), ensure_ascii=False, indent=2))
