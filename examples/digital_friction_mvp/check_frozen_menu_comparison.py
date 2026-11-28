"""Reconcile the paired menu probe with raw native traces and provider journals, offline."""
import argparse
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path

from check_hourly_intention_run import check_plan_calls
from frozen_login_value_world import _read
from run_frozen_information_need import CASES
from run_frozen_menu_comparison import BUDGET, MENUS, compare_inputs, design, score, selected, shared_needs
from run_frozen_phone_policy import verify_source
from run_habit_execution_probe import digest, write_json
from run_login_value_pairs import fingerprint, read_trace, require


def checked_summary(frozen, source, out):
    summary = _read(out/"summary.json")
    preview = _read(out/"preview.json")
    cases = selected(frozen)
    require(preview["source_script"] == digest(Path(__file__).with_name("run_frozen_menu_comparison.py"))
            and preview["frozen"] == digest(frozen/"manifest.json") and preview["aa"] == digest(frozen/"aa-verified.json")
            and preview["upstream_batch"] == summary["batch_sha256"] == digest(source/"summary.json")
            and preview["upstream_code"] == digest(source/"experiment_source.zip"), "Source verification failed")
    verify_source(source/"experiment_source.zip")
    order = design()
    require(preview["order"] == order and len(summary["results"]) == len(order) == 30, "Incomplete menu panel")
    paired = {}
    rows, ids = [], set()
    fees, repairs, usage = Counter(), Counter(), Counter()
    usage_by_module = defaultdict(Counter)
    unique_needs_ids = set()
    reused = 0
    for i, slot in enumerate(order):
        arm = slot["condition"]
        key = slot["case"], slot["repeat"]
        path = out/"trials"/slot["trial"]
        upstream = shared_needs(source, slot)
        native = read_trace(path/"trace")
        route, = [r for r in native if (r["module"], r["kind"]) == ("hourly_intention", "hourly_intention")]
        check_plan_calls(native, route)
        settlements = [r for r in native if (r["module"], r["kind"]) == ("hourly_intention", "goal_outcome")]
        require(len(settlements) <= 1, "Multiple hourly settlements")
        settlement = settlements[0] if settlements else {}
        calls = _read(path/"calls.json")
        activity = _read(path/"export.json")
        measured = score(cases[key[0]], slot, native, activity, upstream, calls)
        measured["calls_sha256"] = digest(path/"calls.json")
        require(summary["results"][i] == _read(path/"result.json") == measured, "Published trial differs from execution")
        fixed = preview["cases"][f"{key[0]}-R{key[1]}"]
        require([r["request_sha256"] for r in upstream] == fixed["needs"]
                and [fingerprint(r["raw"]) for r in upstream] == fixed["shared_reply_hashes"]
                and fingerprint(calls[0]["request"]) == fixed["plans"][arm], "Plan or Needs changed")
        paired.setdefault(key, {})[arm] = [upstream[0]["request"], calls[0]["request"]]
        trial_usage = Counter()
        live_requests = [r for r in native if r["kind"] == "request"][len(upstream):]
        stage_tokens = defaultdict(Counter)
        for call, request in zip(calls, live_requests, strict=True):
            require(call["response_id"] not in ids and call["model"] == "glm-4-flashx", "Reused or incorrect paid reply")
            ids.add(call["response_id"])
            charged = {k: call["usage"][k] for k in ("prompt_tokens", "completion_tokens", "total_tokens")}
            trial_usage.update(charged)
            stage_tokens[request["module"]].update(charged)
            usage_by_module[request["module"]].update(charged)
        usage.update(trial_usage)
        unique_needs_ids.update(c["response_id"] for c in upstream)
        reused += len(upstream)
        fees.update(measured["live_by_module"])
        repairs.update(measured["live_repairs"])
        keep = ("trial", "case", "repeat", "condition", "task_intent", "entered", "operation_started",
                "support_request_sent", "delivery", "settlement", "technical_failure", "activity_valid", "active", "live_count")
        rows.append({**{k: measured[k] for k in keep}, "plan_sha256": fixed["plans"][arm],
                     "stage_http_counts":measured["live_by_module"], "stage_format_repairs":measured["live_repairs"],
                     "tokens":dict(trial_usage), "stage_tokens": dict(stage_tokens), "upstream_response_sha256":fixed["shared_reply_hashes"],
                     "upstream_request_sha256":fixed["needs"], "plan_observation_sha256":measured["plan_input_sha256"],
                     "needs_scores_sha256":measured["needs_values_sha256"], "strategy":settlement.get("strategy_type"),
                     "first_channel":activity["first"], "ordinary_activity_status":
                     (activity.get("task_phone_resolution") or {}).get("status")})
    require(not ids.intersection(unique_needs_ids), "Downstream calls reused upstream response identities")
    require(len(ids) == summary["http_calls"] <= BUDGET and reused == summary["reused_needs"]
            and dict(usage) == summary["token_usage"] and dict(fees) == summary["live_by_module"]
            and dict(repairs) == summary["repairs_by_module"], "Usage does not reconcile")
    for pair in paired.values():
        compare_inputs(pair)
    require(len(paired) == 15, "Missing a pair")
    def counts(points):
        actions = Counter(r["task_intent"] for r in points if r["task_intent"] is not None)
        same = [(a,b) for a,b in combinations(points,2) if a["case"] == b["case"]
                and a["plan_sha256"] == b["plan_sha256"] and a["task_intent"] and b["task_intent"]]
        return dict(total=len(points), actions=dict(actions), valid_decisions=sum(actions.values()),
            technical_failures=sum(bool(r["technical_failure"]) for r in points),
            execution={f:dict(yes=sum(r[f] is True for r in points), no=sum(r[f] is False for r in points),
                              unknown=sum(r[f] is None for r in points)) for f in ("entered","operation_started","support_request_sent")},
            identical_plan_pairs=len(same), identical_plan_changed_actions=sum(a["task_intent"] != b["task_intent"] for a,b in same))
    return dict(model="glm-4-flashx", cases=list(CASES), branch_count=len(rows), matched_pairs=len(paired),
                scenario="location_unknown", frozen_sha256=preview["frozen"], aa_sha256=preview["aa"],
                native_source_sha256=preview["upstream_code"], menu_runner_sha256=preview["source_script"],
                upstream_batch_sha256=summary["batch_sha256"], raw_summary_sha256=digest(out/"summary.json"),
                reused_upstream_exchanges=reused, distinct_upstream_provider_replies=len(unique_needs_ids),
                new_requests=len(ids), request_limit=BUDGET, new_requests_by_module=dict(fees), repairs_by_module=dict(repairs),
                tokens=dict(usage), tokens_by_module=dict(usage_by_module),
                by_menu={a:counts([r for r in rows if r["condition"] == a]) for a in MENUS},
                by_resident={c:{a:counts([r for r in rows if (r["case"],r["condition"]) == (c,a)]) for a in MENUS} for c in CASES},
                trials=rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("frozen", "upstream", "result", "output"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    write_json(args.output, checked_summary(args.frozen, args.upstream, args.result))
