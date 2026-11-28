"""Score the frozen success/failure panel by replaying archived GLM answers. No network access."""

import argparse
import asyncio
from collections import Counter
from itertools import combinations
import json
from pathlib import Path
from statistics import fmean

from check_hourly_choice_evidence import request_payload
from probe_frozen_hourly_branches import VERSION, branch_kwargs, comparable_messages, design
from probe_hourly_intention import DAY
from proto.app_entry import PHONE_USE_NEEDS_V5
from proto.app_entry.needs import sanitize_phone_needs, stated_phone_use_decision
from proto.app_entry.wire import parse_compact_reply
from proto.app_entry.phone_policy import PHONE_USE_ODDS_MULTIPLIERS, resolve_phone_use
from proto.app_entry.rollout import run_app_entry_rollout_hour
from proto.llm_trace import LLMRunInterrupted
from run_habit_execution_probe import ExactReplay, ProbeProtocolError, digest, write_json
from select_phone_habit_cases import canonical, sha

CONDITIONS = ("success", "failure")


def read(path):
    return json.loads(path.read_bytes())


def average(values):
    values = [v for v in values if v is not None]
    return fmean(values) if values else None


def free_policies(case, seed):
    return {
        rec: resolve_phone_use(
            recommendation=rec,
            same_hour_active={"active": case["active_replay_days"], "seen": 3},
            agent_id=case["agent_id"],
            talkingdata_day=DAY + 1,
            hour=case["clock_hour"],
            paired_environment_seed=seed,
        )
        for rec in PHONE_USE_ODDS_MULTIPLIERS
    }


def observed(choice, labels):
    return dict(Counter(r[choice] if r[choice] is not None else "unmeasured" for r in labels))


async def audit_case(case, base, frozen_stimulus, decision, calls, model):
    """Exact replay lets the archived Needs response determine the outgoing Plan."""
    if any(decision.get(k) != v for k, v in case.items()) or not 1 <= len(calls) <= 4:
        raise ValueError("Decision identity or request budget differs from the frozen schedule")
    initial = {k: calls[0][k] for k in ("messages", "parameters")}
    if initial != frozen_stimulus["requests"][0]:
        raise ValueError("Initial Needs message/device settings differ from frozen input")
    if comparable_messages(frozen_stimulus["requests"], case) != frozen_stimulus["masked_messages_sha256"]:
        raise ValueError("Frozen pair evidence mismatch")
    groups = {module: [call for call in calls if call["module"] == module] for module in ("needs", "plan")}
    if groups["needs"] + groups["plan"] != calls or not groups["needs"]:
        raise ValueError("Calls do not follow the Needs to Plan order")
    for group in groups.values():
        if group and [c["phase"] for c in group] not in (["initial"], ["initial", "repair"]):
            raise ValueError("Invalid call/repair sequence")
    for call in calls:
        if call["state"] == "ok":
            if (
                not call.get("dispatched")
                or call.get("model") != model
                or not call.get("response_id")
                or not isinstance(call.get("raw"), str)
            ):
                raise ValueError("Completed model call lacks a dispatched request or provider response")
        elif call["state"] != "error" or not call.get("error_type"):
            raise ValueError("Unresolved or undocumented transport outcome")
    # Only terminal errors carry error_type in ExactReplay's transport interface.
    replay = ExactReplay([{k: v for k, v in c.items() if k != "error_type" or v} for c in calls])
    try:
        result = await run_app_entry_rollout_hour(llm=replay, **branch_kwargs(base, case))
    except ProbeProtocolError:
        raise
    except (ValueError, LLMRunInterrupted) as exc:
        reasons = {str(exc)}
        if (
            isinstance(exc, LLMRunInterrupted)
            and calls[-1]["state"] == "error"
            and "http_status" in calls[-1]
        ):
            # A fresh SDK error includes the status. A resumed journal rethrows its saved type.
            reasons.add(f"{exc} (HTTP {calls[-1]['http_status']})")
        if (
            decision["status"] != "technical_failure"
            or decision["failure_type"] != type(exc).__name__
            or decision["reason"] not in reasons
            or decision.get("plan_audit") != getattr(exc, "audit", None)
        ):
            raise ValueError("Raw-response replay failed for a previously successful decision")
        result = None
    if replay.count != len(calls):
        raise ValueError("Extra calls left after replay")
    if result is not None:
        result.bundle.validate()
        fields = dict(
            plan=result.plan.intent,
            plan_detail=result.plan.to_dict(),
            bundle=result.bundle.to_dict(),
            bundle_active=result.bundle.active,
            input_packet=result.input_packet,
            needs=result.needs.to_dict(),
            resolution=result.needs.phone_use_resolution,
        )
        if decision["status"] != "ok" or any(decision.get(k) != v for k, v in fields.items()):
            raise ValueError("Raw responses do not reproduce the saved decision")
    plans = groups["plan"]
    if (
        plans
        and request_payload(plans[0])["inputs"] != request_payload(frozen_stimulus["requests"][1])["inputs"]
    ):
        raise ValueError("Archived Plan changed the pre-hour packet")
    row = dict(
        **case,
        status=decision["status"],
        plan_kind=result.plan.intent["kind"] if result else None,
        engage=None,
        app_active=None,
        first_free_recommendation=None,
        free_recommendation=None,
        free_use_probability=None,
        free_resolved_use=None,
        needs_active_intent=None,
        plan_perceived_control=result.plan.perceived_control if result else None,
        http_requests=sum(bool(c.get("dispatched")) for c in calls),
    )
    # A valid Needs is observable even when a later Plan fails.
    if plans:
        row["needs_active_intent"] = request_payload(plans[0])["digital_needs"]["active_intent"]
    if result:
        row.update(app_active=int(result.bundle.active), engage=int(row["plan_kind"] == "engage_goal"))
    if case["window"] == "free":
        row["first_free_recommendation"] = stated_phone_use_decision(
            calls[0].get("raw") or "", allow_follow_habit=True
        )
        # Plan construction can also fail before a Plan request if no legal channel exists.
        last = groups["needs"][-1]
        parsed, _ = sanitize_phone_needs(parse_compact_reply(last.get("raw") or ""), PHONE_USE_NEEDS_V5)
        if parsed and row["first_free_recommendation"] in (None, parsed["phone_use_decision"]):
            rec = parsed["phone_use_decision"]
            policy = free_policies(case, base["state"]["paired_environment_seed"])[rec]
            row.update(
                free_recommendation=rec,
                free_use_probability=policy["use_probability"],
                free_resolved_use=int(policy["final_choice"] == "use_phone"),
            )
            if result and policy != result.needs.phone_use_resolution:
                raise ValueError("Raw recommendation and fixed draw disagree with the recorded resolver")
        elif result or plans:
            raise ValueError("Free-hour Plan without a valid accepted Needs recommendation")
    for module, group in groups.items():
        row[module + "_calls"] = len(group)
        row[module + "_repair"] = int(len(group) == 2)
        # When no Plan API call is made, channel unavailability is a downstream error.
        accepted = (
            (bool(plans or result) or row["free_recommendation"] is not None)
            if module == "needs"
            else bool(result)
        )
        row[module + "_first_valid"] = int(bool(group) and accepted and len(group) == 1)
        row[module + "_after_repair_valid"] = int(len(group) == 2 and accepted)
    return row


def contrast(rows, metric, *, numeric):
    """Paired repeats compare treatment means; within-arm repeats estimate response variability."""
    by_person = []
    for agent in sorted({r["agent_id"] for r in rows}):
        arms = {
            c: {
                r["repeat"]: r[metric]
                for r in rows
                if r["condition"] == c and r["agent_id"] == agent and r[metric] is not None
            }
            for c in CONDITIONS
        }
        success, failure = (arms[c] for c in CONDITIONS)
        paired = sorted(success.keys() & failure.keys())
        between = [failure[i] != success[i] for i in paired]
        within = [a != b for arm in arms.values() for a, b in combinations(arm.values(), 2)]
        person = dict(
            agent_id=agent,
            paired_repeats=len(paired),
            unequal_between_conditions=sum(between),
            within_condition_pairs=len(within),
            unequal_within_conditions=sum(within),
            between_disagreement_rate=average(between),
            within_disagreement_rate=average(within),
        )
        if numeric:
            person.update(
                failure_minus_success=average(failure[i] - success[i] for i in paired),
                mean_absolute_between=average(abs(failure[i] - success[i]) for i in paired),
                mean_absolute_within=average(
                    abs(a - b) for arm in arms.values() for a, b in combinations(arm.values(), 2)
                ),
            )
        by_person.append(person)
    keys = ["between_disagreement_rate", "within_disagreement_rate"]
    if numeric:
        keys.extend(["failure_minus_success", "mean_absolute_between", "mean_absolute_within"])
    return dict(
        person_equal_weight_mean={k: average(p[k] for p in by_person) for k in keys},
        measured_pairs=sum(p["paired_repeats"] for p in by_person),
        people_with_pairs=sum(bool(p["paired_repeats"]) for p in by_person),
        by_person=by_person,
    )


def summarize(rows):
    windows = {}
    for w in ("task", "free"):
        group = [r for r in rows if r["window"] == w]
        arms = {c: [r for r in group if r["condition"] == c] for c in CONDITIONS}
        metric = "engage" if w == "task" else "app_active"
        tabulation = {}
        for c, arm in arms.items():
            tabulation[c] = dict(
                scheduled=len(arm),
                technical_failures=sum(r["status"] == "technical_failure" for r in arm),
                plan_kinds=observed("plan_kind", arm),
                primary_positive=sum(r[metric] == 1 for r in arm),
                primary_measured=sum(r[metric] is not None for r in arm),
            )
            if w == "free":
                tabulation[c].update(
                    first_recommendations=observed("first_free_recommendation", arm),
                    accepted_recommendations=observed("free_recommendation", arm),
                    mean_use_probability=average(r["free_use_probability"] for r in arm),
                )
        primary = contrast(group, metric, numeric=True)
        if arms["success"] and len(arms["success"]) == len(arms["failure"]):
            n = len(arms["success"])
            lo, hi = (tabulation[c] for c in CONDITIONS)
            diff = hi["primary_positive"] - lo["primary_positive"]
            primary["all_scheduled_difference_bounds"] = [
                (diff - (n - lo["primary_measured"])) / n,
                (diff + n - hi["primary_measured"]) / n,
            ]
        checks = {
            "plan_kind": contrast(group, "plan_kind", numeric=False),
            "needs_active_intent": contrast(group, "needs_active_intent", numeric=True),
        }
        if w == "free":
            checks.update(
                recommendation=contrast(group, "free_recommendation", numeric=False),
                probability=contrast(group, "free_use_probability", numeric=True),
            )
        else:
            checks["plan_perceived_control"] = contrast(group, "plan_perceived_control", numeric=True)
        windows[w] = dict(primary_metric=metric, arms=tabulation, primary=primary, intermediate=checks)
    return dict(
        windows=windows,
        modules={
            m: {
                k: sum(r[m + "_" + k] for r in rows)
                for k in ("calls", "repair", "first_valid", "after_repair_valid")
            }
            for m in ("needs", "plan")
        },
        http_requests=sum(r["http_requests"] for r in rows),
        technical_failures=sum(r["status"] == "technical_failure" for r in rows),
        design="Within-resident paired samples by repeat. Same-arm disagreement uses all distinct repeat pairs. Repairs are part of one observation. Fixed draw; no held-out device labels or downstream task settlement.",
    )


def sensitivity(cases, bases):
    seen = set()
    rows = []
    for case in cases:
        agent = case["agent_id"]
        if agent in seen:
            continue
        seen.add(agent)
        policies = free_policies(case, bases[str(agent)]["state"]["paired_environment_seed"])
        actions = {k: r["final_choice"] for k, r in policies.items()}
        rows.append(
            dict(
                agent_id=agent,
                active_replay_days=case["active_replay_days"],
                clock_hour=case["clock_hour"],
                sample_u=policies["follow_habit"]["sample_u"],
                actions=actions,
            )
        )
    return dict(
        by_person=rows,
        residents_any_recommendation_changes_activity=sum(len(set(r["actions"].values())) > 1 for r in rows),
        residents_less_vs_follow_changes_activity=sum(
            r["actions"]["leave_phone"] != r["actions"]["follow_habit"] for r in rows
        ),
    )


async def score(folder, frozen, rehearsal):
    if (
        frozen["version"] != VERSION
        or len(frozen["bases"]) != 8
        or design(frozen["bases"]) != frozen["cases"]
    ):
        raise ValueError("Unexpected frozen panel or schedule")
    manifest = read(folder / "run.json")
    if (
        rehearsal["source_run"] != frozen["source_run"]
        or len(rehearsal["cases"]) != 96
        or manifest["model"] != "glm-4-flashx"
    ):
        raise ValueError("Expected one frozen 96-case GLM study")
    rows, ids, dispatches = [], set(), []
    for n, (case, reference) in enumerate(zip(frozen["cases"], rehearsal["cases"], strict=True), start=1):
        cid = f"{n:03d}"
        if any(reference.get(k) != v for k, v in case.items()):
            raise ValueError("Rehearsal identity mismatch")
        decision = read(folder / "decisions" / (cid + ".json"))
        if decision["case_id"] != cid:
            raise ValueError("Decision number mismatch")
        calls_path = folder / "calls" / (cid + ".json")
        calls = read(calls_path)
        if decision["requests"] != len(calls) or decision["calls_sha256"] != digest(calls_path):
            raise ValueError("Saved call file has changed")
        for call in calls:
            if call["dispatched"]:
                dispatches.append(call["dispatch_index"])
            if call["state"] == "ok":
                rid = call.get("response_id")
                if not rid or rid in ids:
                    raise ValueError("Duplicate or missing response identity")
                ids.add(rid)
        row = await audit_case(
            case, frozen["bases"][str(case["agent_id"])], reference, decision, calls, manifest["model"]
        )
        rows.append(dict(case_id=cid, **row))
    if len(dispatches) > manifest["cap"] or sorted(dispatches) != list(range(1, len(dispatches) + 1)):
        raise ValueError("HTTP dispatch indices missing, repeated or over budget")
    result = summarize(rows)
    result.update(
        canonical_panel_sha256=sha(canonical(frozen)),
        executed_cases=len(rows),
        free_draw_sensitivity=sensitivity(frozen["cases"], frozen["bases"]),
    )
    return result, rows


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for flag in ("run-dir", "frozen", "rehearsal"):
        p.add_argument("--" + flag, type=Path, required=True)
    args = p.parse_args()
    manifest = read(args.run_dir / "run.json")
    if (
        manifest["frozen_sha256"] != digest(args.frozen)
        or manifest["rehearsal_sha256"] != digest(args.rehearsal)
        or manifest["source_sha256"] != digest(args.run_dir / "experiment_source.zip")
    ):
        raise ValueError("Run sources or frozen stimuli changed")
    summary, cases = asyncio.run(score(args.run_dir, read(args.frozen), read(args.rehearsal)))
    for name, obj in (("score.json", summary), ("scored_cases.json", cases)):
        write_json(args.run_dir / name, obj)
    print(f"Verified {len(cases)} decisions and {summary['http_requests']} HTTP requests.")
