"""Replay each archived task settlement and verify its distinct fact, judgment and state records."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

from audit_p03_login_efficacy import INPUTS, read, require
from check_social_memory_run import attempt_rows_table_name, request_packet
from proto import llm_psychology as psychology
from proto.attempt_strategy import compute_rule_strategy_weights
from proto.compat import apply_compatibility_updates
from proto.experience_memory import TASK_FAMILIES
from proto.memory.packet import support_snapshot_for_task
from proto.models import DigitalEmotionState, DigitalTask
from proto.outcome_model import infer_avoid_reason, support_quality_from_env
from proto.state_schema import derive_initial_proto_scores
from proto.support_protocol import classify_support_delivery
from proto.world_checkpoint import _file_digest
from rebuild_efficacy_counterfactual import advance, initial

APPRAISAL = (
    "perceived_task_difficulty",
    "perceived_task_risk",
    "felt_control",
    "expected_help_effectiveness",
    "task_value",
)
SCORES = ("attempt_self_score", "seek_help_score", "avoid_score")
RUNS = (
    "scheduled_login_20261128_210152_5a8a01",
    "scheduled_login_20261128_150446_837442",
)


def grouped_trace(folder):
    events = defaultdict(list)
    modules = {
        "app_plan",
        "app_needs",
        "task_phone_activity",
        "task_appraisal",
        "strategy",
        "task",
        "hourly_intention",
    }
    for path in sorted((folder / "trace").glob("*.jsonl")):
        with path.open() as handle:
            for r in map(json.loads, handle):
                if r.get("module") not in modules or r.get("kind") not in {
                    "request",
                    "response",
                    "parse",
                    "hourly_intention",
                    "decision",
                    "goal_outcome",
                }:
                    continue
                require(r["group_id"] == folder.name, "Foreign trace row")
                if (
                    isinstance(r.get("agent_id"), int)
                    and r.get("simulation_day") is not None
                ):
                    events[
                        r["agent_id"], r["simulation_day"], r["tick_seconds"]
                    ].append(r)
    return events


def accepted_judgment(rows, module, stored, fields):
    relevant = [r for r in rows if r["module"] == module]
    judged = [
        r
        for r in relevant
        if r["kind"] == "parse" and r["status"] in {"ok", "ok_repaired"}
    ]
    first = next(
        r for r in relevant if r["kind"] == "request" and r["phase"] == "initial"
    )
    receipt = {
        "status": stored["status"],
        "source": stored["source"],
        "initial_input_sha256": sha256(
            json.dumps(first["messages"], ensure_ascii=False, sort_keys=True).encode()
        ).hexdigest(),
    }
    if stored["source"].startswith("rule_fallback"):
        require(
            module == "strategy" and stored["final_weights"] == stored["rule_weights"],
            "Rejected response altered strategy weights",
        )
        if stored["status"] == "low_confidence":
            require(
                len(judged) == 1
                and stored["llm_weights"] is not None
                and all(judged[0]["parsed"][k] == stored[k] for k in fields),
                "Low-confidence model scores lost or altered",
            )
        else:
            require(
                stored["status"] == "invalid_schema"
                and not judged
                and stored["llm_weights"] is None,
                "Unexplained strategy fallback",
            )
        raw_scores = []
        for r in relevant:
            if r["kind"] == "response":
                obj = psychology._extract_json_object(r["raw"]) or {}
                raw_scores.append(
                    {
                        "call_id": r["call_id"],
                        "phase": r["phase"],
                        "reported": {
                            k: obj[k] for k in (*fields, "judge_confidence") if k in obj
                        },
                    }
                )
        return request_packet(first), {
            **receipt,
            "valid_scores": None,
            "unadopted_replies": raw_scores,
        }
    require(len(judged) == 1, f"{module} expected one accepted judgment")
    (decision,) = judged
    records = {r["kind"]: r for r in relevant if r["call_id"] == decision["call_id"]}
    source = psychology._extract_json_object(records["response"]["raw"])
    require(source is not None, "Missing original model scores")
    values = {k: decision["parsed"][k] for k in fields}
    require(
        all(source[k] == v == stored[k] for k, v in values.items()),
        f"Changed {module} score",
    )
    return request_packet(first), {
        **receipt,
        "valid_scores": values,
        "phase": decision["phase"],
        "call_id": decision["call_id"],
    }


def audit_settlement(row, data, traces, state, scores, cfg):
    family, eid = row["task_family"], data["episode_id"]
    (source,) = [
        r
        for r in traces
        if (r["module"], r["kind"], r.get("status"))
        == ("task", "decision", "completed")
        and r.get("episode_id") == eid
    ]
    requested, strategy, outcome, delivery = (
        data["requested_strategy_type"],
        row["strategy_type"],
        row["outcome_type"],
        data["support_delivery_status"],
    )
    out = data["outcome"]
    require(
        eid == f"{row['task_id']}@{row['day']}/{float(row['t'])}", "Unlinked episode"
    )
    require(
        (
            source["action"],
            source["outcome"],
            source["help_used"],
            source["support_delivery_status"],
            source["requested_strategy_type"],
        )
        == (strategy, outcome, out["help_used"], delivery, requested)
        and data["strategy"]["strategy_type"] == strategy
        and out["outcome_type"] == outcome,
        "Environment/SQLite settlement differs",
    )
    started = outcome != "avoid_without_attempt"
    attempted_failure = started and not out["success"]
    if delivery == "delivered":
        require(
            bool(data["support_request_id"])
            and classify_support_delivery(data["support_response"]) == delivery
            and requested == "seek_help_then_attempt"
            and out["help_used"],
            "Unverified assisted outcome",
        )
    else:
        require(
            not out["help_used"]
            and outcome not in ("success_with_help", "failure_even_with_help"),
            "Undelivered help counted as implemented",
        )
    require(
        state["helplessness_now"] == row["helplessness_before"],
        "Starting global state mismatch",
    )
    old_domains = {
        k: state["task_domain_memory"][k]["task_self_efficacy"] for k in TASK_FAMILIES
    }
    before_domain = state["task_domain_memory"][family]
    app, judgment = accepted_judgment(
        traces, "task_appraisal", data["task_appraisal"], APPRAISAL
    )
    strat, decision = accepted_judgment(
        traces, "strategy", data["strategy_deliberation"], SCORES
    )
    sd = data["strategy_deliberation"]
    memory = data["memory_features"]
    recomputed_weights = compute_rule_strategy_weights(
        support_quality=support_quality_from_env(app["World / Stage Context"]),
        task_difficulty=data["task"]["difficulty"],
        consecutive_failures=state["consecutive_failures"],
        **{
            k: memory[k]
            for k in (
                "effective_helplessness",
                "task_self_efficacy",
                "help_success_rate_smoothed",
                "recent_negative_feedback_ratio",
                "recent_same_task_failure_count",
            )
        },
    )
    require(
        sd["rule_weights"] == recomputed_weights,
        "Rule strategy weights differ from the decision inputs",
    )
    if sd["llm_weights"] is not None:
        require(
            sd["llm_weights"]
            == psychology._normalize_strategy_score_weights(*(sd[k] for k in SCORES)),
            "Normalized model weights differ from original scores",
        )
    require(
        strat["task_self_efficacy"] == round(old_domains[family], 4)
        and strat["effective_helplessness"]
        == round(data["memory_features"]["effective_helplessness"], 4),
        "State delivered to strategy differs",
    )
    propagated = (
        psychology._blend_strategy_weights(
            rule_weights=sd["rule_weights"], llm_weights=sd["llm_weights"]
        )
        if sd["source"] == "hybrid_blended"
        else sd["rule_weights"]
    )
    require(
        sd["final_weights"] == propagated
        and source["blended_weights"] == sd["final_weights"]
        and source["requested_weights"] == data["requested_strategy"]["weights"],
        "Fused weights disagree",
    )
    label = None
    if not started:
        m, a = data["memory_features"], data["task_appraisal"]
        inferred = infer_avoid_reason(
            task=DigitalTask(**data["task"]),
            env=app["World / Stage Context"],
            helplessness=row["helplessness_before"],
            recent_same_task_failure_count=m["recent_same_task_failure_count"],
            task_self_efficacy=m["task_self_efficacy"],
            felt_control=a["felt_control"],
            perceived_task_risk=a["perceived_task_risk"],
            task_value=a["task_value"],
        )
        require(
            inferred == data["paper_backed_core"]["avoid_reason"]
            and inferred["label"] == out["avoid_reason"]
            and inferred["source"] == out["avoid_reason_source"],
            "Avoid attribution disagrees",
        )
        label = {
            "label": inferred["label"],
            "source": inferred["source"],
            "scores": inferred["scores"],
        }
    advanced = advance(state, row, data, cfg, penalize=True)
    after_domain = state["task_domain_memory"][family]
    require(
        advanced["helplessness_now"] == row["helplessness_after"]
        and advanced["helplessness_delta"] == row["helplessness_delta"]
        and after_domain["attempt_count"] - before_domain["attempt_count"]
        == int(started)
        and after_domain["failure_count"] - before_domain["failure_count"]
        == int(attempted_failure)
        and after_domain["avoid_count"] - before_domain["avoid_count"]
        == int(not started)
        and state["recent_episode_buffer"][-1]["episode_id"] == eid,
        "Inconsistent event increments",
    )
    require(
        support_snapshot_for_task(state["help_effect_memory"], family)
        == data["help_effect_snapshot"],
        "Assistance update differs from stored buckets",
    )
    compat = apply_compatibility_updates(
        trust_now=scores["trust_in_apps"],
        avoidance_now=scores["avoidance_tendency"],
        outcome_type=outcome,
        help_used=out["help_used"],
        help_requested=requested == "seek_help_then_attempt",
        avoid_reason=out["avoid_reason"],
    )
    require(
        compat.to_dict() == data["compat"]
        and compat.failure_increment == int(attempted_failure),
        "Compatibility update differs",
    )
    scores.update(
        trust_in_apps=compat.trust_in_apps, avoidance_tendency=compat.avoidance_tendency
    )
    emotion = data["event_appraisal"]
    recalc = psychology._apply_rule_emotion_update(
        state=DigitalEmotionState.from_dict(emotion["emotion_before"]),
        outcome_type=outcome,
        avoid_reason=out["avoid_reason"],
        day=row["day"],
    ).to_dict()
    # Archive rounds both the pre-event observation and the post-event result to four places.
    require(
        all(
            abs(recalc[k] - v) <= 0.0001000001 for k, v in emotion["rule_after"].items()
        )
        and emotion["rule_after"] == emotion["final_after"],
        "Emotional state was not the archived rule result",
    )
    other = {
        k: state["task_domain_memory"][k]["task_self_efficacy"] - v
        for k, v in old_domains.items()
        if k != family and state["task_domain_memory"][k]["task_self_efficacy"] != v
    }
    require(
        not other or attempted_failure,
        "Cross-family penalty triggered without a failed operation",
    )
    return {
        "episode_id": eid,
        "row_id": row["id"],
        "person": row["agent_id"],
        "day": row["day"] + 1,
        "hour": int(row["t"] // 3600),
        "payload_sha256": sha256(row["payload_json"].encode()).hexdigest(),
        "environment": dict(
            family=family,
            requested=requested,
            delivery=delivery,
            used_help=out["help_used"],
            executed=strategy,
            started=started,
            outcome=outcome,
        ),
        "rule_inferred_avoid_reason": label,
        "model_appraisal": judgment,
        "model_strategy": decision,
        "rule_weights": sd["rule_weights"],
        "fused_weights": sd["final_weights"],
        "rule_state": {
            "h_before": row["helplessness_before"],
            "h_after": row["helplessness_after"],
            "efficacy_before": old_domains[family],
            "efficacy_after": after_domain["task_self_efficacy"],
            "net_cross_family_changes": other,
            "trust": compat.trust_in_apps,
            "avoidance": compat.avoidance_tendency,
            "emotion_source": emotion["source"],
            "outcome_attribution_source": out["event_attribution_source"],
        },
    }


def audit_run(folder, db, *, shared_prefix=None):
    cfg = read(folder / "resolved_config.json")
    require(
        cfg["source_sha256"] == _file_digest(folder / "experiment_source.zip"),
        "Archived source hash mismatch",
    )
    runtime = SimpleNamespace(**cfg["runtime"])
    native = grouped_trace(folder)
    if shared_prefix is not None:
        require(
            all(day >= 3 for _, day, _ in native),
            "Branch unexpectedly contains pre-boundary decisions",
        )
        require(
            all(day < 3 for _, day, _ in shared_prefix),
            "Shared prefix contains prospective decisions",
        )
        native.update(shared_prefix)
    (meta,) = folder.glob("run_meta_*.json")
    table = attempt_rows_table_name(read(meta)["exp_id"])
    db_rows = {}
    for row in db.execute(f"SELECT * FROM {table} ORDER BY agent_id,day,t,id"):
        key = row["agent_id"], row["day"], row["t"]
        require(key not in db_rows, "More than one settlement at person-hour")
        db_rows[key] = row
    profiles = {p["id"]: p for p in read(folder / "inputs/profiles.json")}
    histories = {}
    people = {}
    for p in cfg["cohort"]:
        actor = p["agent_id"]
        profile = {k: profiles[p["selected_rank"]][k] for k in INPUTS}
        starting = derive_initial_proto_scores(**profile)
        histories[actor] = initial(profile, starting["helplessness_score"]), starting
        people[actor] = dict(
            settlements=0, verified_phone_inputs=0, hourly_nonprocessing=Counter()
        )
    seen = set()
    report = []
    for clock in sorted(set(native) | set(db_rows)):
        actor, day, tick = clock
        if actor not in histories:
            continue
        state, scores = histories[actor]
        events = native.get(clock, [])
        for request in (
            e
            for e in events
            if e["kind"] == "request"
            and e["phase"] == "initial"
            and e["module"] in {"app_plan", "app_needs"}
        ):
            psych = request_packet(request)["inputs"]["pre_hour_psychology"]
            require(
                psych
                == dict(
                    helplessness=state["helplessness_now"],
                    trust_in_apps=scores["trust_in_apps"],
                    avoidance_tendency=scores["avoidance_tendency"],
                ),
                "Hourly input does not equal prior settled state",
            )
            people[actor]["verified_phone_inputs"] += 1
        routes = [e for e in events if e["kind"] == "hourly_intention"]
        require(len(routes) <= 1, "Multiple hourly decisions")
        if routes and not routes[0]["task_started"]:
            require(
                clock not in db_rows, "Untaken hourly task changed settlement state"
            )
            people[actor]["hourly_nonprocessing"][
                routes[0]["executed_choice"] or "technical_failure"
            ] += 1
        settlements = [
            e
            for e in events
            if e["module"] == "task"
            and e["kind"] == "decision"
            and e["status"] == "completed"
        ]
        require(
            len(settlements) == int(clock in db_rows),
            "Native execution missing or duplicate in SQLite",
        )
        if clock in db_rows:
            row = db_rows[clock]
            data = json.loads(row["payload_json"])
            event = audit_settlement(row, data, events, state, scores, runtime)
            require((actor, event["episode_id"]) not in seen, "Duplicate episode")
            seen.add((actor, event["episode_id"]))
            people[actor]["settlements"] += 1
            report.append(event)
    require(len(report) == len(db_rows), "Unmatched persisted settlements")

    def exposure(e):
        facts = e["environment"]
        if not facts["started"]:
            return "no_operation"
        delivery = "with_delivered_help" if facts["used_help"] else "unassisted"
        result = (
            "success" if facts["outcome"].startswith("success_") else "unsuccessful"
        )
        return delivery + "_" + result

    return {
        "run": folder.name,
        "source_sha256": cfg["source_sha256"],
        "sqlite_table": table,
        "people": people,
        "outcomes": dict(Counter(e["environment"]["outcome"] for e in report)),
        "operations": dict(Counter(exposure(e) for e in report)),
        "strategy_sources": dict(
            Counter(e["model_strategy"]["source"] for e in report)
        ),
        "cross_domain_events": sum(
            bool(e["rule_state"]["net_cross_family_changes"]) for e in report
        ),
        "avoid_labels": dict(
            Counter(
                e["rule_inferred_avoid_reason"]["label"]
                for e in report
                if e["rule_inferred_avoid_reason"]
            )
        ),
        "events": report,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    with closing(
        sqlite3.connect(
            (args.data / "sqlite.db").resolve().as_uri() + "?mode=ro", uri=True
        )
    ) as db:
        db.row_factory = sqlite3.Row
        results = [
            audit_run(args.data / "runs" / "scheduled_login" / name, db)
            for name in RUNS
        ]
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(
            {"online_requests": 0, "provider_tokens": 0, "runs": results},
            out,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )
        out.write("\n")
