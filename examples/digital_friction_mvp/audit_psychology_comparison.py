"""Reconcile the two archived 24-point D5 login experiments from their raw model exchanges (offline)."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from math import isclose
from pathlib import Path
from statistics import fmean
from zipfile import ZipFile

from analysis_hourly_factorial import summarize
from check_hourly_choice_evidence import request_payload
from proto.app_entry.wire import parse_compact_reply
from proto.attempt_strategy import compute_rule_strategy_weights
from proto.outcome_model import support_quality_from_env

ROOT = Path(__file__).resolve().parents[2]
RUNS = {
    "frozen": "hourly_strategy_20261127_220105_b81644",
    "updated": "hourly_strategy_20261127_231631_bc6d17",
}
SCORES = {
    "attempt_self": "attempt_self_score",
    "seek_help_then_attempt": "seek_help_score",
    "avoid": "avoid_score",
}
RULE_FIELDS = (
    "effective_helplessness",
    "task_self_efficacy",
    "help_success_rate_smoothed",
    "recent_negative_feedback_ratio",
    "recent_same_task_failure_count",
)
MEASURES = ("raw_scores", "rule_weights", "blended_weights")
APPRAISALS = (
    "perceived_task_difficulty",
    "perceived_task_risk",
    "felt_control",
    "expected_help_effectiveness",
    "task_value",
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_text())


def lines(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def agree(calculated, observed):
    return calculated.keys() == observed.keys() and all(
        isclose(v, observed[k], abs_tol=1e-10) for k, v in calculated.items()
    )


def differences(left, right, prefix=""):
    if isinstance(left, dict) and isinstance(right, dict):
        paths = []
        for k in sorted(set(left) | set(right)):
            name = f"{prefix}.{k}" if prefix else k
            paths.extend([name] if k not in left or k not in right else differences(left[k], right[k], name))
        return paths
    if isinstance(left, list) and isinstance(right, list) and len(left) == len(right):
        return [p for a, b in zip(left, right) for p in differences(a, b, prefix + "[]")]
    return [prefix] if left != right else []


def verify_decision(events, row, spec, stimulus, fail_count):
    require(
        len({e["tick_id"] for e in events}) == 1
        and all(e[k] == spec[k] for e in events for k in ("condition", "scene", "member", "pair_id")),
        "Mixed decision identities in trace",
    )
    calls = [e for e in events if e["kind"] == "request"]
    require(
        [c["module"] for c in calls]
        == (["app_plan", "task_appraisal", "strategy"] if row["task_admitted"] else ["app_plan"]),
        "Unexpected measured decision stages",
    )
    require(
        row["http_requests"] == len(calls) and row["returned_models"] == ["glm-4-flashx"] * len(calls),
        "Transport count or model differs",
    )
    bodies, raw, signatures = {}, {}, {}
    for c in calls:
        module = c["module"]
        linked = [e for e in events if e.get("call_id") == c["call_id"]]
        require(
            [e["kind"] for e in linked] == ["request", "response", "parse"]
            and c["phase"] == "initial"
            and all(e["query_id"] == c["query_id"] for e in linked)
            and linked[-1]["status"] == "ok",
            f"Unresolved call {c['call_id']}",
        )
        raw[module] = parse_compact_reply(linked[1]["raw"])
        require(raw[module] is not None, "Raw HTTP reply did not contain one complete object")
        bodies[module] = request_payload(c)
        wire = {"messages": c["messages"], "parameters": c["parameters"]}
        signatures[module] = sha256(json.dumps(wire, sort_keys=True).encode()).hexdigest()
        if module == "app_plan":
            require(wire == stimulus, "Live Plan differs from frozen cell")
    plan = raw["app_plan"]
    kind = plan["action"].split("@")[0]
    require(
        kind == row["policy_choice"]
        and (kind == "engage_goal") is row["task_admitted"]
        and all(plan[k] == v for k, v in row["plan_scores"].items()),
        "Raw Plan differs from route",
    )
    inputs = bodies["app_plan"]["inputs"]
    (episode,) = inputs["recent_task_episodes"]
    require(
        inputs["related_task_episode_ids"] == [episode["episode_id"]]
        and episode["outcome_type"]
        == ("success_self" if spec["condition"] == "success" else "failure_after_attempt")
        and episode["strategy_type"] == "attempt_self"
        and not episode["help_used"],
        "Yesterday's episode is wrong",
    )
    samples = [e for e in events if e["kind"] == "sample"]
    receipts = [e for e in events if e["kind"] == "request_received"]
    lower = row["lower"]
    if not row["task_admitted"]:
        require(not samples and not receipts and lower is None, "Lower-stage record for a declined task")
        return signatures, None
    appraisal, strategy = raw["task_appraisal"], raw["strategy"]
    a, s = bodies["task_appraisal"], bodies["strategy"]
    for memory in (a["Task-Specific Memory"], s["task_relevant_memory"]):
        (remembered,) = memory["recent_task_episodes"]
        require(
            all(
                remembered[k] == episode[k]
                for k in (
                    "episode_id",
                    "task_id",
                    "strategy_type",
                    "outcome_type",
                    "help_used",
                    "negative_feedback",
                )
            ),
            "Misattributed lower-stage episode",
        )
    require(
        all(appraisal[k] == s["task_appraisal"][k] == lower["appraisal"][k] for k in APPRAISALS),
        "Strategy did not see adopted raw appraisal",
    )
    require(s["task"]["task_id"] == a["Current Task"]["task_id"] == row["routed_task_id"], "Wrong task")
    raw_scores = {k: strategy[column] for k, column in SCORES.items()}
    rule = compute_rule_strategy_weights(
        **{k: s[k] for k in RULE_FIELDS},
        support_quality=support_quality_from_env(inputs["environment_cues"]),
        task_difficulty=s["task"]["difficulty"],
        consecutive_failures=fail_count,
    )
    normalized = {k: v / sum(raw_scores.values()) for k, v in raw_scores.items()}
    blended = {k: 0.7 * normalized[k] + 0.3 * rule[k] for k in raw_scores}
    (sample,) = samples
    u = spec["sample_u"]
    action = next(k for k, lim in zip(SCORES, (blended["attempt_self"], 1 - blended["avoid"], 1)) if u < lim)
    require(
        all(
            agree(expected, actual)
            for expected, actual in (
                (raw_scores, lower["raw_scores"]),
                (normalized, lower["llm_weights"]),
                (rule, lower["rule_weights"]),
                (blended, lower["blended_weights"]),
                (blended, lower["final_weights"]),
                (blended, sample["final_weights"]),
            )
        ),
        "Raw scores, rule or 70/30 blend differ from the sampled distribution",
    )
    require(
        u == lower["sample_u"] == sample["draw"]
        and action == lower["sampled_action"] == sample["action"]
        and len(receipts) == int(action == "seek_help_then_attempt") == int(lower["help_request_dispatched"]),
        "Shared draw, sampled action or help receipt differs",
    )
    if receipts:
        require(receipts[0]["task_id"] == row["routed_task_id"], "Wrong help receipt")
    return signatures, {
        "self_efficacy": s["task_self_efficacy"],
        "appraisal_status": a["Current Status"],
        "emotion": a["Digital Emotion State"],
        "recent": a["Recent Experience"],
    }


def read_run(root, mode):
    folder = root / RUNS[mode]
    design = read(folder / "design.json")
    require(
        design["online_requested"]
        and design.get("feedback_mode", "frozen") == mode
        and design["reference_hours"] == 72
        and design["model"] == "glm-4-flashx",
        "Wrong run",
    )
    for filename, field in [
        ("experiment_source.zip", "source_archive_sha256"),
        ("request_manifest.json", "manifest_sha256"),
        ("stimuli.json", "stimuli_sha256"),
    ]:
        require(design[field] == digest(folder / filename), f"Changed {filename}")
    states = {}
    if mode == "updated":
        require(
            design["feedback_states_sha256"] == digest(folder / "feedback_states.json"),
            "Changed feedback states",
        )
        states = read(folder / "feedback_states.json")
    manifest, stimuli = read(folder / "request_manifest.json"), read(folder / "stimuli.json")
    rows = lines(folder / "decisions.jsonl")
    check = summarize(manifest, rows)
    require(
        check["complete"]
        and check["technical"]
        == {"plan_failures": 0, "admitted_without_lower_record": 0, "lower_fallbacks": 0},
        "Missing decision or fallback",
    )
    by_slot = {(r["pair_id"], r["member"]): r for r in rows}
    events = defaultdict(list)
    calls = Counter()
    (trace,) = list((folder / "trace").glob("*.jsonl"))
    raw_events = lines(trace)
    for e in raw_events:
        require(e["group_id"] == folder.name, "Incorrect run in trace")
        events[e["pair_id"], e["member"]].append(e)
        if e["kind"] == "request":
            calls[e["module"]] += 1
    require(
        len(events) == len(manifest) == len({e["tick_id"] for e in raw_events}) == 24,
        "Decision count differs",
    )
    require(
        sum(calls.values()) == len({e["call_id"] for e in raw_events if e["kind"] == "request"}),
        "Duplicate raw request",
    )
    wire, states_seen = {}, {}
    for spec in manifest:
        scene, condition, slot = spec["scene"], spec["condition"], (spec["pair_id"], spec["member"])
        sig, state = verify_decision(
            events[slot],
            by_slot[slot],
            spec,
            stimuli[scene][condition],
            states.get(condition, {}).get("consecutive_failures", 0),
        )
        wire[slot] = sig
        if state:
            require(states_seen.setdefault(condition, state) == state, "Inconsistent base state in cell")
    need_summary = {}
    for key in ("contrast", "repeat"):
        pairs = [(r, by_slot[r["pair_id"], "B"]) for r in rows if r["kind"] == key and r["member"] == "A"]
        lower = [(a["lower"], b["lower"]) for a, b in pairs if a["lower"] and b["lower"]]
        pair_summary = {}
        for scene in ("S0", "S1"):
            r = check["by_scene"][scene][key]
            pair_summary[scene] = {
                "pairs": r["pairs"],
                "admission_changes": r["admission"]["flips"],
                "both_admitted": r["lower_model_valid_both"]["pairs"],
                "sampled_action_changes": r["lower_model_valid_both"]["strategy"]["flips"],
                "strategy_difference": {
                    f: r["lower_model_valid_both"]["mean_score_differences"][f] for f in MEASURES
                },
            }
        need_summary[key] = {
            "by_scene": pair_summary,
            "both_admitted": len(lower),
            "appraisal_difference": {
                k: fmean(
                    (
                        abs(b["appraisal"][k] - a["appraisal"][k])
                        if key == "repeat"
                        else b["appraisal"][k] - a["appraisal"][k]
                    )
                    for a, b in lower
                )
                if lower
                else None
                for k in APPRAISALS
            },
        }
        if key == "repeat":
            for a, b in pairs:
                left, right = wire[a["pair_id"], "A"], wire[b["pair_id"], "B"]
                require(left["app_plan"] == right["app_plan"], "Repeat Plan input was not identical")
                pair_summary[a["scene"]]["identical_request_for_both"] = {
                    m: (left[m] == right[m] if m in left and m in right else None)
                    for m in ("app_plan", "task_appraisal", "strategy")
                }
    exact_repeats = {}
    for module in ("app_plan", "task_appraisal", "strategy"):
        identical = defaultdict(list)
        for slot, signatures in wire.items():
            if module in signatures:
                identical[signatures[module]].append(by_slot[slot])
        groups = []
        for signature, points in sorted(identical.items()):
            if len(points) < 2:
                continue
            if module == "app_plan":
                detail = dict(policy_counts=dict(Counter(p["policy_choice"] for p in points)))
            else:
                field = "appraisal" if module == "task_appraisal" else "raw_scores"
                keys = APPRAISALS if module == "task_appraisal" else SCORES
                detail = {
                    "max_minus_min": {
                        k: max(p["lower"][field][k] for p in points)
                        - min(p["lower"][field][k] for p in points)
                        for k in keys
                    }
                }
            groups.append(
                dict(
                    request_sha256=signature,
                    n=len(points),
                    scenes=sorted({p["scene"] for p in points}),
                    conditions=sorted({p["condition"] for p in points}),
                    **detail,
                )
            )
        exact_repeats[module] = groups
    example = [
        {
            "member": r["member"],
            "condition": r["condition"],
            "sample_u": r["sample_u"],
            "action": r["lower"]["sampled_action"],
            **{k: r["lower"][k] for k in MEASURES},
        }
        for r in rows
        if r["pair_id"] == "S0-contrast-02"
    ]
    cells = {}
    for scene in ("S0", "S1"):
        for cond in ("success", "failure"):
            selected = [
                r for r in rows if r["kind"] == "contrast" and r["scene"] == scene and r["condition"] == cond
            ]
            cells[f"{scene}_{cond}"] = dict(
                Counter(r["lower"]["sampled_action"] if r["lower"] else r["policy_choice"] for r in selected)
            )
    with ZipFile(folder / "experiment_source.zip") as archive:
        core = {
            f: sha256(archive.read(f)).hexdigest()
            for f in (
                "proto/attempt_strategy.py",
                "proto/llm_psychology.py",
                "probe_hourly_strategy.py",
                "proto/experience_memory.py",
            )
        }
    info = dict(
        run=folder.name,
        trace_sha256=digest(trace),
        decisions_sha256=digest(folder / "decisions.jsonl"),
        source_sha256=design["source_archive_sha256"],
        core_source_sha256=core,
        historical_requests=dict(calls),
        decisions=24,
        technical_failures=0,
        help_receipts=sum(e["kind"] == "request_received" for e in raw_events),
        state_seen_at_appraisal=states_seen,
        main_decisions=cells,
        **need_summary,
        identical_request_groups=exact_repeats,
        S0_contrast_02=example,
    )
    return design, stimuli, info


def comparison(root):
    designs, stimuli, reports = {}, {}, {}
    for mode in RUNS:
        designs[mode], stimuli[mode], reports[mode] = read_run(root, mode)
    for k in (
        "model",
        "frozen_runtime",
        "reference_hash",
        "mapping_hash",
        "history_source",
        "manifest_sha256",
        "schema",
    ):
        require(designs["frozen"][k] == designs["updated"][k], f"Cross-run settings differ at {k}")
    paths = {}
    for scene in ("S0", "S1"):
        for mode in RUNS:
            pair = stimuli[mode][scene]
            paths[f"{mode}_{scene}_success_vs_failure"] = differences(
                request_payload(pair["success"]), request_payload(pair["failure"])
            )
        for cond in ("success", "failure"):
            a, b = [stimuli[m][scene][cond] for m in RUNS]
            require(
                a["messages"][0] == b["messages"][0] and a["parameters"] == b["parameters"],
                "Cross-run Plan protocol differs",
            )
            paths[f"{scene}_{cond}_frozen_vs_updated"] = differences(request_payload(a), request_payload(b))
    return dict(
        schema_version=1,
        new_http_requests=0,
        new_model_tokens=0,
        historical_token_usage=None,
        scope="one synthetic resident, D5 09:00; two scenes; 10 contrast and 2 repeat pairs per run",
        shared_manifest_sha256=designs["frozen"]["manifest_sha256"],
        shared_reference_hash=designs["frozen"]["reference_hash"],
        shared_plan_schema=designs["frozen"]["schema"],
        actual_plan_input_difference_paths=paths,
        runs=reports,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root", type=Path, default=ROOT / "agentsociety_data/runs/hourly_strategy_factorial"
    )
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = comparison(args.root)
    args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False) + "\n")
    print(
        f"Verified {sum(sum(r['historical_requests'].values()) for r in result['runs'].values())} historic requests; wrote {args.output}"
    )
