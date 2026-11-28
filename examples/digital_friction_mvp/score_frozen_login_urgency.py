"""Reconstruct public departure-time and walking-cost results from actual exchanges and task states."""
import argparse
from collections import Counter, defaultdict
from pathlib import Path

from frozen_login_value_world import _read
from run_frozen_login_urgency import ENDPOINTS, STUDIES, WALK_MINUTES, reconcile
from run_habit_execution_probe import digest, write_json
from run_login_value_pairs import read_trace, require


def audit(frozen, run, study="urgency"):
    arms = STUDIES[study]
    summary = reconcile(frozen, run, study)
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
            require(offline == row["used_noticeboard"], "Offline location differs from executed events")
            if row["support_request_sent"] is not None:
                require(bool(helper) == row["support_request_sent"], "Help request differs from executed events")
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
        if study == "walking_cost":
            task_decisions = [e for e in events if (e["module"], e["kind"]) == ("task", "decision")]
            task = task_decisions[0] if task_decisions else {}
            require(len(task_decisions) <= 1 and all(e["task_id"] == target["task_id"] for e in task_decisions + settled),
                    "Walking-cost outcome belongs to a different task")
            outcome = row["task_outcome"]
            if settled:
                require(settled[0]["outcome_type"] == outcome and task.get("outcome") == outcome,
                        "Strategy outcome and settled goal disagree")
            expected_minutes = WALK_MINUTES[design["condition"]]
            if row["used_noticeboard"]:
                receipt = target["noticeboard_result"]
                require(receipt["round_trip_minutes"] == expected_minutes and receipt["place"] == "社区活动中心一楼大厅",
                        "Walking choice did not return the assigned duration and common place")
            started = row["operation_started"]
            confirmed_result = choice is not None and (row["entered"] is False or bool(settled))
            details.update(assigned_round_trip_minutes=expected_minutes, selected_strategy=task.get("action"),
                           started_independently=None if started is None else started and task.get("action") == "attempt_self",
                           service_goal_met=(target["status"] in {"resolved_offline", "completed"}) if confirmed_result else None)
        decisions.append(details)
        paired[row["case"], row["repeat"]][row["condition"]] = row
    require(all(totals[k] == summary["total_usage"][k] for k in totals), "Independent billing audit differs")
    # Restrict the directional comparison to observed pairs. An invalid branch cannot be a behavioral zero.
    directions = {}
    for endpoint in ENDPOINTS:
        counts = Counter()
        for p in paired.values():
            source, other = (p[a][endpoint] for a in arms)
            if source is None or other is None:
                counts["unknown"] += 1
            else:
                counts[f"{int(source)}_to_{int(other)}"] += 1
        directions[endpoint] = dict(counts)
    public = {k: v for k, v in summary.items() if k != "decisions"}
    public["model"] = _read(run / "preflight.json")["model"]
    direction_label = "directions_15min_to_45min" if study == "walking_cost" else "directions_tomorrow_to_40min"
    public[direction_label] = directions
    public.update(decisions=decisions, private_summary_sha256=digest(run / "summary.json"))
    return public


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("frozen", "run", "output"):
        cli.add_argument(name, type=Path)
    cli.add_argument("--study", choices=STUDIES, default="urgency")
    args = cli.parse_args()
    write_json(args.output, audit(args.frozen, args.run, args.study))
