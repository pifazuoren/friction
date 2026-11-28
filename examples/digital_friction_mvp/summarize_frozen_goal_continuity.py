"""Reconcile native P03 continuity trials against provider journals and report within-case repeated choices."""
import argparse
from collections import Counter
from pathlib import Path

from frozen_login_value_world import _read
from proto.paired_random import PairedRandomProvider
from run_frozen_goal_continuity import ARMS, CASES, assess, choices, load_inputs, slots
from run_habit_execution_probe import digest, write_json
from run_login_value_pairs import read_trace, require


def score(frozen, folder):
    manifest,cases,tape_path = load_inputs(frozen)
    design, summary = _read(folder/"preflight.json"), _read(folder/"summary.json")
    require(design["source_sha256"]==summary["source_sha256"]==digest(folder/"experiment_source.zip")
            and summary["complete"] and design["order"]==slots(), "Incomplete or changed source and schedule")
    require(design["frozen_sha256"]==digest(frozen/"manifest.json"), "Development cases changed")
    provider_ids,usage,rows = set(),Counter(),[]
    for slot in slots():
        path = folder/"trials"/slot["trial"]
        calls,trace = _read(path/"calls.json"),read_trace(path/"trace")
        p = cases[slot["case"]]
        _,_,first = choices(p,tape_path,None)
        dry_plan = design["menus"][p["id"]][slot["arm"]]["request_sha256"]
        measured = assess(p,slot["arm"],trace,_read(path/"export.json"),calls,first,dry_plan)
        row = {**slot,**measured,"calls_sha256":digest(path/"calls.json")}
        require(row==_read(path/"result.json")==summary["results"][int(slot["trial"])-1], "Archived native trial differs")
        samples = [e for e in trace if e["kind"]=="sample" and "draw" in e]
        for sample in samples:
            rng = PairedRandomProvider(sample["environment_pair_seed"]).rng(
                sample["paired_profile_id"], sample["opportunity_id"], sample["decision_index"],sample["module"])
            require(sample["draw"]==rng.random(),"Wrong task-specific paired environment draw")
        for call in calls:
            require(call["response_id"] not in provider_ids,"Provider answer reused")
            provider_ids.add(call["response_id"])
            usage.update({k:call["usage"][k] for k in ("total_tokens","prompt_tokens","completion_tokens")})
        event = row.get("settlement") or {}
        review = event.get("retry_review") or {}
        due = review.get("next_review_at_sim_hour")
        now = (p["day"]-1)*24+p["hour"]
        strategies = [e["parsed"] for e in trace if e["module"]=="strategy" and e["kind"]=="parse" and e.get("parsed")]
        strategy = strategies[-1] if strategies else {}
        raw_scores = {key:strategy.get(key) for key in ("attempt_self_score","seek_help_score","avoid_score")}
        rows.append(dict(trial=slot["trial"], case=slot["case"],baseline_state_sha256=p["state_sha256"],
                         arm=slot["arm"],repeat=slot["repeat"],technical_failure=row["technical_failure"],
                         choice=row["choice"],plan_reason=(row["accepted_choice"] or {}).get("reason"),
                         task_entered=row["entered"],operation_started=row["operation_started"],
                         target_goal_id=event.get("goal_id"),outcome=event.get("outcome_type"),
                         episode_id=event.get("episode_id"),support_delivery=event.get("support_delivery_status"),
                         reminder=review.get("status"),after_hours=due-now if due is not None else None,
                         declared_next_step=review.get("next_step"),raw_strategy_scores=raw_scores,samples=row["samples"],
                         input_episode_ids=row["memory_event_ids"],upstream_needs_sha256=row["upstream_historical_needs_sha256"],
                         plan_sha256=dry_plan,wire_journal_sha256=row["calls_sha256"],http_requests=len(calls)))
    require(summary["http_requests"]==len(provider_ids) and summary["token_usage"]==dict(usage), "Usage differs")
    within = []
    for name in CASES:
        for arm in ARMS:
            r,s = [item for item in rows if item["case"]==name and item["arm"]==arm]
            require(r["plan_sha256"]==s["plan_sha256"] and r["baseline_state_sha256"]==s["baseline_state_sha256"],
                    "Replicate changed its starting state or initial Plan")
            within.append(dict(case=name,arm=arm,same_choice=(r["choice"],r["target_goal_id"])==(s["choice"],s["target_goal_id"]),
                               same_operation=r["operation_started"]==s["operation_started"],
                               same_review=(r["reminder"],r["after_hours"])==(s["reminder"],s["after_hours"])))
    return dict(model=summary["model"], http_requests=len(provider_ids),token_usage=dict(usage),
                historical_reuses=len(rows), source_sha256=design["source_sha256"],
                frozen_sha256=design["frozen_sha256"], preflight=design["menus"], controlled=design["scenarios"],
                independent_trials=rows,same_input_repetitions=within)


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("frozen",type=Path)
    cli.add_argument("folder",type=Path)
    cli.add_argument("output",type=Path)
    args=cli.parse_args()
    if args.output.exists():
        cli.error("Use a new file for the independently reconstructed report")
    write_json(args.output,score(args.frozen,args.folder))
