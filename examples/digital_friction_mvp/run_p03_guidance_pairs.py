"""Test immediate family guidance at two review times for one resident's pending login."""
import argparse
import asyncio
from collections import Counter
from pathlib import Path
from random import Random
from statistics import mean

from frozen_login_value_world import run_value_case
from proto.runtime import SCHEDULED_LOGIN_SCENARIOS
from proto.support.guidance import guidance_description
from proto.support_protocol import classify_support_delivery
from run_login_value_pairs import measured, require, run_frozen_study


ARMS = ("unavailable", "available")
SCENARIOS = {arm: guidance_description(SCHEDULED_LOGIN_SCENARIOS["location_unknown"], arm) for arm in ARMS}
CASE_IDS = ("P03-D4-10", "P03-D5-19")
ORDER_SEED = 2026112803


def schedule(cases):
    selected = {case["id"]: case for case in cases if case["id"] in CASE_IDS}
    require(set(selected) == set(CASE_IDS), "Missing a designated predecision hour")
    rng = Random(ORDER_SEED)
    slots = []
    for repeat in range(1, 6):
        keys = list(CASE_IDS)
        rng.shuffle(keys)
        # Each block of four includes both conditions for both hours.
        # Reverse which condition starts for each time on successive repeats.
        for phase in (0, 1):
            for case_id in keys:
                case = selected[case_id]
                require(case["agent_id"] == 3 and
                        case_id == f"P03-D{case['day']}-{case['hour']:02}", "Unexpected resident or time")
                arm = ARMS[(repeat + phase + CASE_IDS.index(case_id)) % 2]
                slots.append(dict(case=case_id, actor=3, day=case["day"], hour=case["hour"],
                                  target_opportunity_id=case["opportunity_id"], repeat=repeat,
                                  arm=arm, trial_id=f"{len(slots) + 1:03}"))
            keys.reverse()
    return slots


async def guidance_hour(sim, frozen, case, arm, journal, trace):
    await run_value_case(sim, frozen, case, "location_unknown", journal, trace, guidance_condition=arm)


def measure(slot, rows, calls):
    row = measured(slot, rows, calls, description=SCENARIOS[slot["arm"]])
    requested = row["requested_strategy"] == "seek_help_then_attempt"
    exchanges = [e for e in rows if e["module"] == "helper" and e["kind"] == "assigned_guidance"]
    require(len(exchanges) == int(requested), "Selected family request and assigned family exchange disagree")
    delivery = None
    if requested:
        request, response = exchanges[0]["request"], exchanges[0]["response"]
        require(request["request_id"] == response["request_id"] == row["support_request_id"]
                and request["requester_agent_id"] == slot["actor"]
                and request["helper_agent_id"] == response["helper_agent_id"]
                and response["source"] == "assigned_family_guidance", "Wrong family exchange")
        delivery = classify_support_delivery(response)
        expected = "delivered" if slot["arm"] == "available" else "not_delivered"
        require(delivery == row["support_delivery_status"] == expected, "Actual help contradicts the assigned condition")
        if delivery == "delivered":
            require(response["support_style"] == "enabling" and response["instruction_quality"] == "high"
                    and response["proxy_completion_level"] == "none", "Received a different form of help")
    observed = row["operation_started"]
    help_choice_missing = row["target_entered"] is None or (row["target_entered"] and not row["requested_strategy"])
    row["help_requested"] = None if help_choice_missing else requested
    row["guidance_delivered"] = None if help_choice_missing else delivery == "delivered"
    row["independent_operation"] = None if observed is None else observed and row["requested_strategy"] == "attempt_self"
    row["assisted_operation"] = None if observed is None else observed and delivery == "delivered"
    row["unassisted_fallback_operation"] = None if observed is None else observed and requested and delivery == "not_delivered"
    require(observed is None or sum(row[key] for key in (
        "independent_operation", "assisted_operation", "unassisted_fallback_operation")) == int(observed),
        "Actual operation is not accounted for")
    return row


def statistics(rows):
    counts = {}
    for field in ("target_entered", "operation_started", "independent_operation", "unassisted_fallback_operation",
                  "help_requested", "guidance_delivered", "assisted_operation"):
        observed = [r[field] for r in rows if r[field] is not None]
        counts[field] = dict(yes=sum(observed), observed=len(observed))
    for name, field, score in (("raw_avoid", "raw_strategy_scores", "avoid_score"),
                               ("final_avoid_probability", "final_weights", "avoid")):
        scores = [r[field][score] for r in rows if r[field] is not None and
                  r["target_entered"] is True and
                  (field != "raw_strategy_scores" or r["strategy_source"] == "hybrid_blended")]
        counts[name] = dict(n=len(scores), mean=mean(scores) if scores else None, scores=scores)
    return dict(decisions=len(rows), technical_failures=sum(r["technical_failure"] for r in rows),
                plan=dict(Counter(r["hourly_action"] for r in rows)),
                requests=sum(r["request_count"] for r in rows), **counts)


def summarize(rows):
    expected = {(case, arm, rep) for case in CASE_IDS for arm in ARMS for rep in range(1, 6)}
    require(len(rows) == len(expected) and {(r["case"], r["arm"], r["repeat"]) for r in rows} == expected,
            "Unbalanced guidance design")
    for case in CASE_IDS:
        for stage in ("app_needs", "app_plan"):
            hashes = {r["needs_plan_normalized_observation"][stage] for r in rows if r["case"] == case and
                      stage in r["needs_plan_normalized_observation"]}
            require(len(hashes) <= 1, f"The baseline {stage} observation varied across the guidance forks")
    return dict(arms={a: statistics([r for r in rows if r["arm"] == a]) for a in ARMS},
                cases={c: {a: statistics([r for r in rows if r["case"] == c and r["arm"] == a])
                            for a in ARMS} for c in CASE_IDS})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frozen-dir", type=Path, required=True)
    parser.add_argument("--run-dir", type=Path, required=True)
    asyncio.run(run_frozen_study(parser.parse_args(), schedule=schedule, run_case=guidance_hour, measure=measure,
                                 summarize=summarize, scenarios=SCENARIOS, order_seed=ORDER_SEED))
