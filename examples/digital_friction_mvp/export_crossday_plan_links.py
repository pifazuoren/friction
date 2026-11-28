"""Export anonymized D4 episodes, actual D5 Plan calls and subsequent simulated actions."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from uuid import UUID

from analysis_login_difficulty import _attempt
from check_hourly_choice_evidence import exchanges
from check_hourly_intention_run import check_plan_calls
from check_scheduled_login import FAMILY, one
from check_social_memory_run import check_run, load_agent_traces, read_attempts
from proto.metrics import attempt_rows_table_name
from select_phone_habit_cases import canonical


ACTIONS = {"habitual_app", "no_app", "engage_goal", "continue_goal", "defer_goal", "drop_goal"}
STRATEGIES = {"attempt_self", "seek_help_then_attempt", "avoid"}
OUTCOMES = {"avoid_without_attempt", "success_self", "success_with_help", "abandon_midway",
            "failure_after_attempt", "failure_even_with_help"}


def category(value, allowed):
    if value is not None and value not in allowed:
        raise ValueError("Unexpected category in a public data field")
    return value


def recalled_ids(packet, prior, aliases):
    if packet is None:
        return []
    ids = []
    for row in packet["recent_task_episodes"]:
        eid = row.get("episode_id")
        if eid not in prior and row.get("day") != 3:
            continue
        if eid not in prior or any(row.get(k) != v for k, v in prior[eid].items()):
            raise ValueError("Day-four memory in the transmitted Plan differs from the source SQLite episode")
        ids.append(aliases[eid])
    if len(set(ids)) != len(ids):
        raise ValueError("Duplicate day-four memory in one Plan")
    return ids


def plan_evidence(rows, route, slot, prior, aliases):
    packet = check_plan_calls(rows, route)
    recalled = recalled_ids(packet, prior, aliases)
    calls = []
    for request, reply, parsed in exchanges(rows, "app_plan", route):
        phase = request["phase"]
        raw_choice = route.get("raw_choice" if phase == "initial" else "repaired_choice") or {}
        calls.append(dict(call=f"{slot}-{'I' if phase == 'initial' else 'R'}", phase=phase,
                          messages_sha256=sha256(canonical(request["messages"])).hexdigest(),
                          raw_reply_sha256=sha256(reply["raw"].encode()).hexdigest() if reply["kind"] == "response" else None,
                          raw_choice=category(raw_choice.get("kind"), ACTIONS),
                          parse=category(parsed["status"], {"ok", "ok_repaired", "invalid_intent", "invalid_schema",
                                         "parse_failed", "low_confidence"}) if parsed else None))
    accepted = (route.get("accepted_choice") or {}).get("kind")
    if route["executed_choice"] != accepted or ((accepted is None) != (route["status"] == "technical_failure")):
        raise ValueError("Plan acceptance and executed action disagree")
    return recalled, calls


def task_record(conn, table, agent, day, fact, task_id, episode_id, rows):
    decision = one((r for r in rows if (r["module"], r["kind"]) == ("task", "decision")), "task decision")
    if (decision["episode_id"], decision["task_id"], decision["tick_seconds"]) != (
        fact["episode_id"], fact["task_id"], fact["tick_seconds"]
    ) or decision["status"] != "completed":
        raise ValueError("Settled episode and task trace disagree")
    raw, = one(conn.execute(f"SELECT payload_json FROM {table} WHERE agent_id=? AND day=? AND t=? AND task_id=?",
                            (agent, day - 1, fact["tick_seconds"], fact["task_id"])), "persisted task")
    saved = json.loads(raw)
    marker = dict(task_id=fact["task_id"], assigned_difficulty=saved["task"]["difficulty"])
    result = _attempt(rows, table, conn, agent, day, marker, decision)
    sample = one((r for r in rows if (r["module"], r["kind"]) == ("strategy", "sample")), "strategy draw")
    weights = saved["strategy_deliberation"]
    if (decision.get("llm_weights") != weights["llm_weights"]
            or any(set(w) != STRATEGIES for w in (sample["final_weights"], weights["rule_weights"]) if w)):
        raise ValueError("Strategy probabilities differ between SQLite and the trace")
    return dict(episode=episode_id, task=task_id, day=day, hour=decision["hour"],
                sampled_strategy=category(result["action"], STRATEGIES),
                executed_strategy=category(fact["strategy_type"], STRATEGIES),
                operation_started=fact["outcome_type"] != "avoid_without_attempt",
                outcome=category(fact["outcome_type"], OUTCOMES),
                help_requested=result["help_requested"], delivery=category(result["delivery"], {
                    "not_requested", "delivered", "not_delivered", "technical_failure"}),
                requested_style=category(fact.get("requested_support_style"), {"guidance", "proxy", "unspecified"}),
                preference_source=category(fact.get("requested_support_style_source"), {"llm", "not_measured"}),
                helper_style=category(fact.get("support_style"), {"enabling", "substituting", "not_applicable"}),
                helper_takeover=category(fact.get("proxy_completion_level"), {"none", "partial", "full"}),
                instruction_quality=category(fact.get("instruction_quality"), {"low", "medium", "high"}),
                autonomy_preservation=category(fact.get("autonomy_preservation"), {"low", "medium", "high"}),
                strategy_source=category(result["strategy_source"], {"hybrid_blended", "rule_fallback_invalid_schema",
                                         "rule_fallback_parse_failed", "rule_fallback_request_error",
                                         "rule_fallback_low_confidence"}),
                rule_weights=weights["rule_weights"], model_weights=weights["llm_weights"],
                final_weights=sample["final_weights"], sample_u=result["draw"])


def export_resident(conn, exp, agent, person, records):
    hours = defaultdict(list)
    tasks = {}
    scheduled_days = set()
    natural_counts = Counter()
    for row in records:
        day = row["talkingdata_day"]
        if day not in (4, 5):
            continue
        hours[day, row["hour"]].append(row)
        if (row["module"], row["kind"]) == ("hourly_intention", "opportunity_published"):
            alias = f"{person}-D{day}"
            if row["source"] == "scheduled_login" and row["task_family"] == FAMILY:
                scheduled_days.add(day)
            elif row["source"] == "natural_context":
                natural_counts[day] += 1
                alias += f"-N{natural_counts[day]:02}"
            else:
                raise ValueError("Unknown source of task opportunity")
            if row["task_id"] in tasks or alias in tasks.values():
                raise ValueError("Duplicate public or internal task identity")
            tasks[row["task_id"]] = alias
    if scheduled_days != {4, 5}:
        raise ValueError("Missing scheduled login")
    attempts = read_attempts(conn, exp, agent, expected_days=5)
    aliases = {}
    sequence = Counter()
    episodes = []
    by_hour = {}
    table = attempt_rows_table_name(exp)
    for day in (4, 5):
        for eid, fact in attempts[day-1].items():  # SQLite order is day, timestamp, then insertion ID
            hour = int(fact["tick_seconds"] // 3600)
            task = tasks[fact["task_id"]]
            sequence[task] += 1
            if eid in aliases or (day, hour) in by_hour:
                raise ValueError("Repeated episode ID or multiple task settlements in one resident-hour")
            alias = f"{task}-E{sequence[task]:02}"
            aliases[eid] = by_hour[day, hour] = alias
            episodes.append(task_record(conn, table, agent, day, fact, task, alias, hours[day, hour]))
    decisions = []
    for hour in range(24):
        rows = hours[5, hour]
        route = one((r for r in rows if (r["module"], r["kind"]) == ("hourly_intention", "hourly_intention")),
                    "day-five hourly decision")
        slot = f"{person}-D5-H{hour:02}"
        recalled, calls = plan_evidence(rows, route, slot, attempts[3], aliases)
        settled = by_hour.get((5, hour))
        goals = [r for r in rows if (r["module"], r["kind"]) == ("hourly_intention", "goal_outcome")]
        task_failure = bool(goals and goals[0]["status"] == "technical_failure")
        started = route["executed_choice"] in {"engage_goal", "continue_goal"}
        if started != bool(settled or task_failure) or (settled and task_failure):
            raise ValueError("Downstream task handling disagrees with the hourly action")
        decisions.append(dict(slot=slot, d4_in_transmitted_plan=recalled, plan_calls=calls,
                              executed=category(route["executed_choice"], ACTIONS),
                              plan_status=category(route["status"], {"accepted", "technical_failure"}),
                              selected_task=tasks.get(route.get("task_id")),
                              settled_episode=settled, downstream_technical_failure=task_failure))
    return episodes, decisions


def build(archive, run_label, database=None):
    if not re.fullmatch(r"R[1-9][0-9]*", run_label):
        raise ValueError("Expected a public run label such as R2")
    group = archive.name
    manifest, = json.loads((archive / f"exp_group_manifest_{group}.json").read_bytes())
    exp = str(UUID(manifest["exp_id"]))
    config = json.loads((archive / "resolved_config.json").read_bytes())
    residents = {str(p["agent_id"]): p["selected_rank"] for p in config["cohort"]}
    db = database if database is not None else archive / "run_evidence.sqlite"
    audit = check_run(archive, group, db, archive / "trace", expected_days=7, expected_agents=len(residents))
    if audit["issues"] or not audit["run_complete"]:
        raise ValueError("Source run failed its seven-day trace and SQLite checks")
    traces = load_agent_traces(archive / "trace", group, residents)
    episodes, decisions = [], []
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        for agent, rank in sorted(residents.items(), key=lambda entry: entry[1]):
            facts, choices = export_resident(conn, exp, agent, f"{run_label}-P{rank:02}", traces[agent])
            episodes.extend(facts)
            decisions.extend(choices)
    visible = [r for r in decisions if r["d4_in_transmitted_plan"]]
    accepted = [r for r in visible if r["plan_status"] == "accepted"]
    return dict(version="crossday_login_links_v1", run=run_label,
                counts=dict(residents=len(residents), d4_episodes=sum(e["day"] == 4 for e in episodes),
                            d5_hours=len(decisions), d5_with_plan_request=sum(bool(r["plan_calls"]) for r in decisions),
                            d5_accepted=sum(r["plan_status"] == "accepted" for r in decisions),
                            d5_with_d4_memory=len(visible), d5_accepted_with_d4_memory=len(accepted),
                            distinct_d4_episodes_in_plan=len({eid for r in visible for eid in r["d4_in_transmitted_plan"]}),
                            d5_settled=sum(e["day"] == 5 for e in episodes),
                            d5_settled_with_d4_memory=sum(bool(r["settled_episode"]) for r in accepted)),
                episodes=episodes, decisions=decisions)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--run-label", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--database", type=Path, help="Use the native experiment SQLite file for a newly completed run")
    args = parser.parse_args()
    report = build(args.archive, args.run_label, args.database)
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(report, out, ensure_ascii=False, indent=2, allow_nan=False)
        out.write("\n")
    print(json.dumps(report["counts"]))
