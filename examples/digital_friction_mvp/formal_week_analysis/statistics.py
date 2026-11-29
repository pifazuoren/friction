"""Person-level summaries. Random seeds, hours and repeated opportunities are nested observations."""

from collections import Counter, defaultdict
from itertools import combinations
from statistics import mean

import numpy as np

from score_clinic_formation_worlds import ARMS
from formal_week_analysis.evidence import COUNTS, PSYCH

FIRST_FIELDS = (
    "entered",
    "independent_start",
    "help_sent",
    "help_delivered",
    "assisted_start",
    "scheduled_defer",
    "left_pending",
    "explicit_drop",
    "lower_avoid",
    "midway_exit",
    "success",
)
ACTIONS_ZH = dict(
    entered="进入办理判断",
    independent_start="自主开始",
    help_sent="实际求助",
    help_delivered="实际获助",
    assisted_start="获助后开始",
    scheduled_defer="约定稍后办理",
    left_pending="暂缓",
    explicit_drop="明确放弃",
    lower_avoid="未尝试回避",
    midway_exit="中途退出",
    success="成功",
)
STATE_ZH = dict(
    helplessness_score="无助感",
    trust_in_apps="信任",
    avoidance_tendency="回避倾向",
    mean_domain_efficacy="自我效能（领域等权）",
)
ARM_ZH = dict(zip(("common", *ARMS), ("共同回放", "基准", "高摩擦低辅助", "低摩擦高辅助")))


def grouped(rows, keys):
    data = defaultdict(list)
    for row in rows:
        data[tuple(row[k] for k in keys)].append(row)
    return data


def ratio(n, d):
    return n / d if d else None


def coverage(rows, scheduled, replay):
    n = len(rows)
    valid = sum(r["plan_status"] == "accepted" for r in rows)
    complete = sum(r["task_record_complete"] for r in rows)
    entered = sum(r["entered"] for r in rows)
    settled = sum(r["success"] + r["failure"] + r["midway_exit"] + r["lower_avoid"] for r in rows)
    technical = sum(r["technical_hour"] for r in rows)
    plan_n = 0 if replay else n
    return dict(
        expected_hours=scheduled,
        committed_hours=n,
        uncommitted_hours=scheduled - n,
        replay_hours=n if replay else 0,
        plan_hours=plan_n,
        valid_plans=valid,
        valid_plan_rate=ratio(valid, plan_n),
        meets_95pct_observed=(valid >= 0.95 * plan_n if plan_n else None),
        meets_95pct_complete_schedule=(
            valid >= 0.95 * scheduled if not replay and plan_n == scheduled else None
        ),
        valid_plans_per_scheduled_plan_hour=ratio(valid, scheduled) if not replay else None,
        complete_task_records=complete,
        task_record_rate=ratio(complete, n),
        task_record_coverage_of_schedule=ratio(complete, scheduled),
        entered_tasks=entered,
        settled_tasks=settled,
        entered_task_settlement_rate=ratio(settled, entered),
        technical_hours=technical,
        technical_missing_rate=ratio(technical, n),
    )


def daily_tables(tables, rosters):
    hours = grouped(tables["hours"], ("seed", "arm", "person", "day"))
    for seed, roster in rosters.items():
        for arm in ("common", *ARMS):
            tz = range(1, 4) if arm == "common" else range(4, 8)
            world = []
            for person in roster:
                seq = []
                for day in tz:
                    batch = hours.get((seed, arm, person, day), ())
                    seq.extend(batch)
                    counts = {k: sum(r[k] for r in batch) if batch else None for k in COUNTS}
                    tables["person_day"].append(
                        dict(
                            seed=seed,
                            arm=arm,
                            person=person,
                            day=day,
                            **coverage(batch, 24, arm == "common"),
                            **counts,
                            success_per_start=ratio(counts["success"], counts["operation_started"]),
                        )
                    )
                tables["reliability"].append(
                    dict(seed=seed, arm=arm, person=person, **coverage(seq, 24 * len(tz), arm == "common"))
                )
                world.extend(seq)
            tables["reliability"].append(
                dict(
                    seed=seed,
                    arm=arm,
                    person="ALL",
                    **coverage(world, 24 * len(tz) * len(roster), arm == "common"),
                )
            )
    for (seed, arm, day), rows in grouped(tables["person_day"], ("seed", "arm", "day")).items():
        obs = [r for r in rows if r["committed_hours"]]
        counts = {k: sum(r[k] for r in obs) if obs else None for k in COUNTS}
        tables["world_day"].append(
            dict(
                seed=seed,
                arm=arm,
                day=day,
                assigned_people=len(rows),
                observed_people=len(obs),
                committed_hours=sum(r["committed_hours"] for r in obs),
                expected_hours=24 * len(rows),
                **counts,
                success_per_start=ratio(counts["success"], counts["operation_started"]),
            )
        )


def paired_bootstrap(values, rng):
    """Percentile interval on resident mean differences, conditional on the observed cohort/seeds."""
    if len(values) < 2:
        return None, None
    v = np.asarray(values, dtype=float)
    samples = rng.choice(v, (4000, len(v)), replace=True).mean(axis=1)
    lo, hi = np.quantile(samples, [0.025, 0.975])
    return float(lo), float(hi)


def endpoints(tables):
    """Each metric is defined once per resident/seed/world before matching."""
    out = []
    for row in tables["first_contact"]:
        if row["day"] == 7:
            for k in FIRST_FIELDS:
                out.append((row, "D7_first", k, row[k], 100.0))
                for col, period in (("release_", "D7_09"), ("first_visible_", "D7_first_visible")):
                    if col + k in row:
                        out.append((row, period, k, row[col + k], 100.0))
    for row in tables["focal_daily"]:
        if row["complete_window"]:
            for k in FIRST_FIELDS:
                out.append((row, f"D{row['day']}_by_close", k, row["ascertainable_events"][k], 100.0))
    by_period = grouped(
        [r for r in tables["focal_daily"] if r["day"] in (4, 5, 6)], ("seed", "arm", "person")
    )
    for rows in by_period.values():
        if len(rows) == 3 and all(r["complete_window"] for r in rows):
            for k in FIRST_FIELDS:
                values = [r["ascertainable_events"][k] for r in rows]
                value = None if None in values else mean(values)
                out.append((rows[0], "D4_6_offer_days", k, value, 100.0))
    for r in tables["psychology"]:
        if r["arm"] != "common" and r["day"] == 7 and r["phase"] in ("preoffer", "end"):
            for k in (*PSYCH, "mean_domain_efficacy"):
                out.append((r, "D7_" + r["phase"], k, r[k], 1.0))
    return out


def effects(tables, profiles):
    data = defaultdict(dict)
    groups = defaultdict(set)
    for row, period, metric, value, scale in endpoints(tables):
        person = row["person"]
        data[period, metric, scale][row["arm"], row["seed"], person] = value
        groups["all", "全部"].add(person)
        groups["age", "≥60" if profiles[person]["age"] >= 60 else "50–59"].add(person)
        for field in ("digital_experience_group", "family_group"):
            groups[field, profiles[person][field]].add(person)
    rng = np.random.default_rng(20261129)
    for (period, metric, scale), amounts in sorted(data.items()):
        seeds = sorted({s for a, s, p in amounts})
        for a, b in combinations(ARMS, 2):
            for (stratum, level), people in sorted(groups.items()):
                if stratum != "all" and period != "D7_first":
                    continue
                diffs, n_pairs = [], 0
                for person in sorted(people):
                    pairs = [(amounts.get((a, s, person)), amounts.get((b, s, person))) for s in seeds]
                    valid = [(x, y) for x, y in pairs if x is not None and y is not None]
                    if not valid:
                        continue
                    change = mean(float(y) - float(x) for x, y in valid) * scale
                    n_pairs += len(valid)
                    diffs.append(change)
                    if stratum == "all":
                        tables["paired_person"].append(
                            dict(
                                period=period,
                                metric=metric,
                                person=person,
                                from_arm=a,
                                to_arm=b,
                                paired_seeds=len(valid),
                                mean_change=change,
                                unit="pp" if scale == 100 else "score",
                            )
                        )
                if not diffs:
                    continue
                lo, hi = paired_bootstrap(diffs, rng)
                tables["paired_effects"].append(
                    dict(
                        period=period,
                        metric=metric,
                        from_arm=a,
                        to_arm=b,
                        subgroup=stratum,
                        level=level,
                        n_people=len(diffs),
                        n_seed_pairs=n_pairs,
                        positive=sum(x > 0 for x in diffs),
                        negative=sum(x < 0 for x in diffs),
                        unchanged=diffs.count(0),
                        mean_change=mean(diffs),
                        ci95_low=lo,
                        ci95_high=hi,
                        unit="pp" if scale == 100 else "score",
                    )
                )
    # Per-seed subgroup descriptions retain people with missing/unavailable first-contact evidence in the denominator ledger.
    for (seed, arm), rows in grouped(
        [r for r in tables["first_contact"] if r["day"] == 7], ("seed", "arm")
    ).items():
        for (stratum, level), people in sorted(groups.items()):
            if stratum == "all":
                continue
            members = [r for r in rows if r["person"] in people]
            if not members:
                continue
            for k in FIRST_FIELDS:
                known = [r[k] for r in members if r[k] is not None]
                tables["subgroups"].append(
                    dict(
                        seed=seed,
                        arm=arm,
                        subgroup=stratum,
                        level=level,
                        metric=k,
                        assigned_people=sum(
                            (stratum == "age" and ("≥60" if p["age"] >= 60 else "50–59") == level)
                            or (stratum != "age" and p.get(stratum) == level)
                            for p in profiles.values()
                        ),
                        reached_release=len(members),
                        known=len(known),
                        yes=sum(known),
                        rate=ratio(sum(known), len(known)),
                    )
                )


def phone_summaries(tables):
    rows = [r for r in tables["phone_hours"] if r["day"] >= 4]
    for dims in (("seed", "arm", "coverage_status"), ("seed", "arm", "person", "coverage_status")):
        for values, group in grouped(rows, dims).items():
            valid = [r for r in group if r["simulated_exposures"] is not None]
            for method in ("simulated", "habit"):
                active = sum(r[method + "_exposures"] > 0 for r in valid)
                abs_error = sum(abs(r[method + "_exposures"] - r["recorded_exposures"]) for r in valid)
                matched = sum(r[method + "_context"] == r["recorded_context"] for r in valid)
                tables["phone_coverage"].append(
                    {"person": "ALL", **dict(zip(dims, values))}
                    | dict(
                        method=method,
                        committed_hours=len(group),
                        compared_hours=len(valid),
                        missing_simulation=len(group) - len(valid),
                        recorded_positive_hours=sum(r["recorded_exposures"] > 0 for r in valid),
                        recorded_exposures=sum(r["recorded_exposures"] for r in valid),
                        predicted_positive_hours=active,
                        predicted_positive_rate=ratio(active, len(valid)),
                        observed_active_agreement=ratio(
                            sum(
                                (r[method + "_exposures"] > 0) == (r["recorded_exposures"] > 0) for r in valid
                            ),
                            len(valid),
                        ),
                        exposure_mae=ratio(abs_error, len(valid)),
                        primary_category_agreement=ratio(matched, len(valid)),
                    )
                )


def policy_summaries(tables):
    keys = ("attempt_self", "seek_help_then_attempt", "avoid")
    for (seed, arm, day), rows in grouped(tables["decision_chain"], ("seed", "arm", "day")).items():
        for col, fields in (
            ("raw_llm_scores", ("attempt_self_score", "seek_help_score", "avoid_score")),
            ("rule_probabilities", keys),
            ("llm_probabilities", keys),
            ("final_probabilities", keys),
        ):
            for field in fields:
                known = [r[col][field] for r in rows if r.get(col) and r[col].get(field) is not None]
                if known:
                    tables["strategy_summary"].append(
                        dict(
                            seed=seed,
                            arm=arm,
                            day=day,
                            source=col,
                            metric=field,
                            observations=len(known),
                            mean=mean(known),
                        )
                    )
        for col in ("sampled_strategy", "actual_action", "strategy_source", "outcome"):
            values = Counter(r[col] for r in rows if r.get(col))
            for field, n in sorted(values.items()):
                tables["strategy_summary"].append(
                    dict(
                        seed=seed,
                        arm=arm,
                        day=day,
                        source=col,
                        metric=field,
                        observations=n,
                        mean=n / sum(values.values()),
                    )
                )
