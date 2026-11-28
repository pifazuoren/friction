"""Reconcile public per-person decisions and usage against the private 30-branch journals."""
import argparse
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path
from statistics import mean

from frozen_login_value_world import _read
from proto.app_entry.wire import parse_compact_reply
from run_frozen_information_need import ARMS, CASES, assess, group, schedule, selected, verify_source
from run_habit_execution_probe import digest, write_json
from run_login_value_pairs import read_trace, require
from proto.runtime import SCHEDULED_LOGIN_SCENARIOS
from score_login_information_value import _wire_observation, pair_disagreement


def reconcile(frozen, run):
    cases, summary = selected(frozen), _read(run/"summary.json")
    proof = _read(run/"preflight.json")
    verify_source(run/"experiment_source.zip")
    require(summary["completed_branches"] == 30 and schedule() == proof["order"]
            and digest(run/"experiment_source.zip")==proof["source_sha256"]==summary["source_sha256"]
            and digest(frozen/"aa-verified.json")==proof["aa_sha256"],"Completed sealed experiment required")
    facts = {a:SCHEDULED_LOGIN_SCENARIOS[a] for a in ARMS}
    rows, ids = [], set()
    modules, norm = defaultdict(Counter), defaultdict(set)
    for slot, summary_row in zip(schedule(),summary["results"],strict=True):
        path = run/"trials"/slot["trial"]
        case, arm = cases[slot["case"]], slot["condition"]
        calls, trace = _read(path/"calls.json"), read_trace(path/"trace")
        reqs = [r for r in trace if r["kind"] == "request"]
        activity = _read(path/"export.json")
        row = assess(slot,case,proof["cases"][case["id"]][arm],trace,activity,calls)
        require({**row,"calls_sha256":digest(path/"calls.json")} == summary_row == _read(path/"result.json"),
                "Stored summary differs from raw trace, exchange or activity export")
        raw_action = raw_confidence = None
        for req, call in zip(reqs,calls,strict=True):
            stage, phase = req["module"],req["phase"]
            require(call["response_id"] and call["response_id"] not in ids, "Reused independent answer")
            ids.add(call["response_id"])
            modules[stage].update({k:call["usage"][k] for k in ("prompt_tokens","completion_tokens","total_tokens")})
            modules[stage].update(requests=1, repairs=int(phase=="repair"))
            if phase == "initial" and stage in {"app_needs","app_plan","task_appraisal","strategy","retry_review"}:
                normalized = _wire_observation(call,stage,
                        dict(target_opportunity_id=case["opportunity_id"],arm=arm),facts)
                require(normalized, "Wrong target received treatment")
                if stage in {"app_needs","app_plan"}:
                    norm[case["id"],stage].add(normalized)
            if phase == "initial" and stage=="app_plan":
                raw = parse_compact_reply(call["raw"]) or {}
                raw_action, raw_confidence = raw.get("action"), raw.get("confidence")
        rows.append(dict(**slot, preliminary_action=raw_action, preliminary_confidence=raw_confidence,
                    **{k: row[k] for k in (
                        "task_intent","task_valid","technical_failure","entered","operation_started",
                        "support_request_sent","support_delivery","ordinary_use","phone_active","activity_valid",
                        "perceived_control","decision_confidence","requests","repairs","next_review_at",
                        "task_outcome","retry","raw_strategy_scores","rule_weights","samples","matched_facts","needs")},
                    ordinary_first_category=activity.get("first"), ordinary_opens=activity.get("opens"),
                    phone_use_source=(activity.get("task_phone_resolution") or {}).get("source"),
                    calls_sha256=digest(path/"calls.json")))
    require(all(len(norm[case,stage]) == 1 for case in CASES for stage in ("app_needs","app_plan")),
            "Non-treatment messages or menu differed beyond upstream Needs/candidates")
    totals = {key:sum(v[key] for v in modules.values()) for key in
              ("prompt_tokens","completion_tokens","total_tokens","requests","repairs")}
    require(totals["requests"] == len(ids) == summary["http_calls"]
            and all(totals[key]==value for key,value in summary["usage"].items()), "Model usage mismatch")

    panels = {}
    for c in CASES:
        selected_rows = [r for r in rows if r["case"]==c]
        arms = {a:sorted([r for r in selected_rows if r["condition"]==a],key=lambda r:r["repeat"]) for a in ARMS}
        panels[c] = {}
        for a, points in arms.items():
            pressures = [p["needs"] for p in points if p["needs"]]
            panels[c][a] = {**group(points),"ordinary_use":dict(Counter(r["ordinary_use"] for r in points)),
                           "means_need_pressures":{k:mean(p[k] for p in pressures) for k in pressures[0]} if pressures else {},
                           "decision_confidence":[r["decision_confidence"] for r in points]}
        comparisons = {}
        for metric in ("task_intent","entered","operation_started","support_request_sent"):
            within = [(x[metric],y[metric]) for a in ARMS for x,y in combinations(arms[a],2)]
            across = [(x[metric],y[metric]) for x,y in zip(arms[ARMS[0]],arms[ARMS[1]],strict=True)]
            comparisons[metric] = dict(within_condition=pair_disagreement(within),across_condition_same_repeat=pair_disagreement(across))
        panels[c]["comparison"] = comparisons
    return dict(branches=len(rows), people=len(CASES), arms=ARMS, design=proof["order"], conditions=facts,
        contract=proof["flags"], model=proof["model"], http_limit=proof["budget"], usage=totals,
        usage_by_module=dict(modules), results_by_case=panels, individual_branches=rows,
        frozen_manifest_sha256=proof["frozen_manifest_sha256"], frozen_aa_sha256=proof["aa_sha256"],
        source_sha256=proof["source_sha256"], source_scope="Private raw native snapshots, HTTP exchanges and source bundle.",
        preflight=dict(offline_provider_requests=proof["provider_requests"],
                       compared_real_inputs={c:{k:list(norm[c,k])[0] for k in ("app_needs","app_plan")} for c in CASES},
                       plan_post_treatment_fields="Fresh Needs and categories derived from Needs may differ."))


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    for name in ("frozen","run","output"):
        cli.add_argument(name,type=Path)
    args=cli.parse_args()
    write_json(args.output,reconcile(args.frozen,args.run))
