"""Verify restored prehistory, hourly psychology exposures and final daily evidence, read-only."""

import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from audit_feedback_paths import audit_run, grouped_trace
from audit_p03_login_efficacy import read, require
from check_day3_unchanged_branch import status_rows
from check_social_memory_run import request_packet
from proto.app_entry.task_phone import _phone_observation
from proto.agent_checkpoint import _decode
from proto.world_checkpoint import _digest
from summarize_final_week import baseline_certificate


def public_state(status):
    return {
        k: status[k]
        for k in ("helplessness_score", "trust_in_apps", "avoidance_tendency")
    }


def inspect_hour(rows, state):
    """Count only actual first requests with the declared psychology fields."""
    psych = {
        "helplessness": state["helplessness_score"],
        "trust_in_apps": state["trust_in_apps"],
        "avoidance_tendency": state["avoidance_tendency"],
    }
    requests = [
        r
        for r in rows
        if r["kind"] == "request"
        and r["phase"] == "initial"
        and r["module"] in ("app_needs", "app_plan")
    ]
    kinds = [r["module"] for r in requests]
    require(
        kinds.count("app_needs") == 1 and kinds.count("app_plan") <= 1,
        "Missing Needs or duplicate first request",
    )
    observed = []
    for r in requests:
        packet = request_packet(r)
        require(
            packet["inputs"]["pre_hour_psychology"] == psych,
            "Branch post-checkpoint psychology diverged",
        )
        observed.append(f"{r['module']}/{packet.get('schema_version', 'inputs_only')}")
    secondary = [
        r
        for r in rows
        if (r.get("module"), r["kind"], r.get("phase"))
        == ("task_phone_activity", "request", "initial")
    ]
    require(len(secondary) <= 1, "Duplicate ordinary activity request")
    if secondary:
        by_module = {r["module"]: request_packet(r)["inputs"] for r in requests}
        plan = by_module["app_plan"]
        ordinary = request_packet(secondary[0])
        reduced = {
            k: plan[k] for k in ("stable_profile", "hour", "recent_simulated_bundles")
        }
        reduced["day1_3_habit"] = by_module["app_needs"]["day1_3_habit"]
        require(
            _phone_observation(reduced, ordinary["channels"])
            == ordinary["observation"],
            "Ordinary activity received data beyond the permitted observation",
        )
        observed.append("task_phone_activity/" + ordinary["schema_version"])
    (route,) = [r for r in rows if r["kind"] == "hourly_intention"]
    if not route["technical_failure"]:
        require("app_plan" in kinds, "Valid hour lacks a Plan request")
    return observed, route


def prior_memories(rows, ledger, actor, day, hour):
    """Verify each compact Plan memory against the persisted outcome available before this hour."""
    for row in rows:
        if (row.get("module"), row["kind"], row.get("phase")) != (
            "app_plan",
            "request",
            "initial",
        ):
            continue
        packet = request_packet(row)["inputs"]
        read_ids = []
        for memory in packet.get("recent_task_episodes", []):
            event = ledger[actor, memory["episode_id"]]
            fact = event["environment"]
            require(
                (event["day"], event["hour"]) == (memory["day"] + 1, memory["hour"])
                and (event["day"], event["hour"]) < (day, hour)
                and (
                    fact["family"],
                    fact["executed"],
                    fact["outcome"],
                    fact["used_help"],
                    fact["delivery"],
                )
                == (
                    memory["task_family"],
                    memory["strategy_type"],
                    memory["outcome_type"],
                    memory["help_used"],
                    memory["support_delivery_status"],
                ),
                "Plan memory differs from prior settled experience",
            )
            read_ids.append(event["episode_id"])
        require(
            set(packet.get("related_task_episode_ids", ())) <= set(read_ids),
            "Plan cites an unverified related experience",
        )
        return row["call_id"], read_ids, bool(packet.get("available_opportunities"))
    return None, [], False


def check(control, candidate, database):
    certificate = baseline_certificate(control, candidate)
    config = read(candidate / "resolved_config.json")
    restored = read(Path(config["settings"]["PROTO_RESUME_DAY3"]))
    require(
        _digest(restored["data"])
        == restored["sha256"]
        == certificate["checkpoint_after"],
        "Restored actor states are not from the certified checkpoint",
    )
    cached = {
        a["id"]: {k: _decode(v) for k, v in a["status"].items()}
        for a in restored["data"]["actors"]
        if a["role"] == "DigitalHelplessnessAgent"
    }
    old_prefix = {
        clock: rows for clock, rows in grouped_trace(control).items() if clock[1] < 3
    }
    with closing(
        sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        db.row_factory = sqlite3.Row
        old_events = audit_run(control, db)["events"]
        audit = audit_run(candidate, db, shared_prefix=old_prefix)
    expected_prefix = [e for e in old_events if e["day"] <= 3]
    prefix = [e for e in audit["events"] if e["day"] <= 3]
    require(
        prefix == expected_prefix,
        "Branch prefix settlements differ from original native trace and SQLite",
    )
    later = [e for e in audit["events"] if e["day"] >= 4]
    daily = status_rows(candidate, database, set(cached))
    trace = grouped_trace(candidate)
    all_schemas = Counter()
    valid_schemas = Counter()
    people = {}
    ledger = {(e["person"], e["episode_id"]): e for e in audit["events"]}
    for actor, snapshot in cached.items():
        who = f"P{actor:02d}"
        state = public_state(snapshot)
        require(
            state == public_state(daily[actor, 3, 1]),
            "Certified checkpoint differs from day 3 daily export",
        )
        actor_events = {(e["day"], e["hour"]): e for e in later if e["person"] == actor}
        login = "account_login_verification"
        start_efficacy = efficacy = snapshot["task_domain_memory"][login][
            "task_self_efficacy"
        ]
        days = []
        invalid = 0
        for day in range(4, 8):
            day_start = dict(state)
            n_valid = n_wait = n_scheduled = read_hours = valid_read_hours = 0
            example = None
            for hour in range(24):
                rows = trace[actor, day - 1, hour * 3600 + 1]
                read_schemas, route = inspect_hour(rows, state)
                all_schemas.update(read_schemas)
                request_id, memories, offered = prior_memories(
                    rows, ledger, actor, day, hour
                )
                if memories:
                    read_hours += 1
                    valid_read_hours += int(not route["technical_failure"])
                    if not route["technical_failure"] and offered and not example:
                        choice = route["accepted_choice"]
                        example = dict(
                            hour=hour,
                            call_id=request_id,
                            episode_ids=memories,
                            action=route["executed_choice"],
                            stated_reason=choice["reason"],
                        )
                if route["technical_failure"]:
                    invalid += 1
                else:
                    valid_schemas.update(read_schemas)
                    n_valid += 1
                entry = actor_events.get((day, hour))
                if not entry:
                    n_wait += int(not route["technical_failure"])
                    continue
                n_scheduled += 1
                require(route["task_started"], "Settlement without task entry")
                after = entry["rule_state"]
                state = dict(
                    helplessness_score=after["h_after"],
                    trust_in_apps=after["trust"],
                    avoidance_tendency=after["avoidance"],
                )
                if entry["environment"]["family"] == login:
                    require(
                        efficacy == after["efficacy_before"],
                        "Login efficacy input differs from history",
                    )
                    efficacy = after["efficacy_after"]
                else:
                    efficacy += after["net_cross_family_changes"].get(login, 0)
            require(
                state == public_state(daily[actor, day, 1]),
                "Day-end status disagrees with settled event updates",
            )
            days.append(
                dict(
                    day=day,
                    valid_hours=n_valid,
                    valid_without_settlement=n_wait,
                    settlements=n_scheduled,
                    plan_hours_with_verified_memories=read_hours,
                    valid_hours_with_verified_memories=valid_read_hours,
                    first_valid_opportunity_with_memory=example,
                    state_start=day_start,
                    state_end=state,
                    login_efficacy_after_settlements=efficacy,
                )
            )
        people[who] = dict(
            invalid_hours=invalid,
            day3_state=public_state(snapshot),
            day3_login_efficacy=start_efficacy,
            days=days,
        )
    return dict(
        control=control.name,
        candidate=candidate.name,
        checkpoint_sha256=restored["sha256"],
        inherited_prefix_settlements=len(prefix),
        prospective_settlements=len(later),
        source_sha256=audit["source_sha256"],
        prospective_sqlite_table=audit["sqlite_table"],
        observed_request_schemas=all_schemas,
        valid_hour_request_schemas=valid_schemas,
        people=people,
        prospective_events=later,
        additional_online_requests=0,
        additional_provider_tokens=0,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for k in ("control", "candidate", "database", "output"):
        parser.add_argument(k, type=Path)
    args = parser.parse_args()
    result = check(args.control, args.candidate, args.database)
    with args.output.open("x", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write("\n")
