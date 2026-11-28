"""Reconstruct the public urgency results from frozen branches, provider receipts and executed events."""
import argparse
from collections import Counter, defaultdict
from pathlib import Path

from frozen_login_value_world import _read
from run_frozen_login_urgency import ARMS, ENDPOINTS, reconcile
from run_habit_execution_probe import digest, write_json
from run_login_value_pairs import read_trace, require


def audit(frozen, run):
    summary = reconcile(frozen, run)
    require(summary == _read(run / "summary.json"), "Stored summary differs from reconciled native outputs")
    order = _read(run / "preflight.json")["order"]
    decisions = []
    totals = Counter()
    paired = defaultdict(dict)
    for design, row in zip(order, summary["decisions"], strict=True):
        path = run / "trials" / design["trial"]
        events = read_trace(path / "trace")
        calls = _read(path / "calls.json")
        target = _read(path / "target.json")
        activity = _read(path / "export.json")
        route, = [r for r in events if r["kind"] == "hourly_intention"]
        settled = [r for r in events if r["kind"] == "goal_outcome"]
        helper = [r for r in events if (r["kind"], r["module"], r.get("phase")) == ("request", "helper", "initial")]
        choice = (route.get("accepted_choice") or {}).get("kind")
        require(choice == row["task_intent"], "Misattributed task choice")
        if choice is not None:
            operational = bool(settled and settled[0]["operation_started"])
            offline = target["status"] == "resolved_offline" and bool(target["noticeboard_result"])
            require(offline == row["used_noticeboard"] and bool(helper) == row["support_request_sent"],
                    "Offline location or request to a helper differs from executed events")
            if row["operation_started"] is not None:
                require(operational == row["operation_started"], "Reported operation missing from settlement")
            require((choice == "defer_goal") == row["new_plan_appointment"], "Wrong appointment disposition")
        total_by_call = Counter()
        for call in calls:
            token = call["usage"]
            require(token["total_tokens"] == token["prompt_tokens"] + token["completion_tokens"], "Token mismatch")
            total_by_call.update({k: token[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens")})
            total_by_call["requests"] += 1
        totals.update(total_by_call)
        actual_act = [(r.get("outcome_type"), r.get("operation_started")) for r in settled]
        details = {k: row[k] for k in (*design, "displayed_actions", "first_plan_status", "first_plan_low_confidence",
                   "preliminary_plan_action", "decision_confidence", "perceived_control", "task_intent",
                   "technical_failure", *ENDPOINTS, "scheduled_initial_review", "preexisting_appointment",
                   "scheduled_post_outcome_review", "post_outcome_review", "task_outcome", "support_delivery",
                   "needs", "raw_strategy_scores", "samples", "activity_valid", "phone_active", "plan_input_sha256", "calls_sha256")}
        details.update(status_after_hour=target["status"], actual_settlements=actual_act,
                       stated_reason=(route.get("accepted_choice") or {}).get("reason"),
                       noticeboard_receipt=target["noticeboard_result"],
                       phone_opens=activity.get("opens"), phone_category=activity.get("primary"),
                       requests_by_module=row["requests"], repairs_by_module=row["repairs"])
        decisions.append(details)
        paired[row["case"], row["repeat"]][row["condition"]] = row
    require(all(totals[k] == summary["total_usage"][k] for k in totals), "Independent billing audit differs")
    # Restrict the directional comparison to observed pairs. An invalid branch cannot be a behavioral zero.
    directions = {}
    for endpoint in ENDPOINTS:
        counts = Counter()
        for p in paired.values():
            source, urgent = (p[a][endpoint] for a in ARMS)
            if source is None or urgent is None:
                counts["unknown"] += 1
            else:
                counts[f"{int(source)}_to_{int(urgent)}"] += 1
        directions[endpoint] = dict(counts)
    public = {k: v for k, v in summary.items() if k != "decisions"}
    public.update(model=_read(run / "preflight.json")["model"], directions_tomorrow_to_40min=directions,
                  decisions=decisions, private_summary_sha256=digest(run / "summary.json"))
    return public


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("frozen", "run", "output"):
        cli.add_argument(name, type=Path)
    args = cli.parse_args()
    write_json(args.output, audit(args.frozen, args.run))
