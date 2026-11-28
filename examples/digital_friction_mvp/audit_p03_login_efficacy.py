"""Replay P03's task-domain memory from historical settlements, then check two frozen strategy inputs."""
import argparse
from collections import Counter
from contextlib import closing
import json
from math import isclose
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

from check_social_memory_run import request_packet, attempt_rows_table_name
from proto import experience_memory as memory
from proto.agent_checkpoint import _decode
from proto.models import AttemptOutcome, DigitalTask
from proto.outcome_model import infer_avoid_reason
from proto.world_checkpoint import _digest, _file_digest


LOGIN = "account_login_verification"
ACTOR = 3
INPUTS = ("digital_experience", "vision_limit", "past_fraud_experience")
CASES = ("P03-D4-10", "P03-D5-19")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_bytes())


def contribution(before, outcome, *, same_family, failure_streak, recovery_ratio, spill):
    """Explain the increment before and after the 0–100 limit separately."""
    base = streak_penalty = recovery_adjustment = 0.0
    if same_family:
        base = memory._task_self_efficacy_delta(outcome)
        if outcome.success:
            recovery_adjustment = base * (memory._stable_recovery_multiplier(recovery_ratio) - 1)
        elif outcome.outcome_type in memory._FAILURE_OUTCOMES:
            streak_penalty = -float(min(2, failure_streak))
    raw = base + streak_penalty + recovery_adjustment - spill
    unbounded = before + raw
    after = max(0.0, min(100.0, unbounded))
    return dict(before=before, base_event=base, consecutive_failure=streak_penalty,
                recovery_adjustment=recovery_adjustment, cross_task_spillover=-spill,
                nominal_delta=raw, bound_adjustment=after-unbounded, applied_delta=after-before, after=after)


def load_native_events(control, cutoff):
    decisions, appraisals = {}, {}
    for path in sorted((control / "trace").glob("*.jsonl")):
        with path.open() as stream:
            for entry in map(json.loads, stream):
                if entry.get("agent_id") != ACTOR or not entry.get("task_id"):
                    continue
                day_tick = (entry.get("simulation_day"), entry.get("tick_seconds"))
                if None in day_tick or day_tick >= cutoff:
                    continue
                key = (*day_tick, entry["task_id"])
                if entry["kind"] == "decision" and entry["module"] == "task" and entry["status"] == "completed":
                    require(key not in decisions, "Duplicate settled task in native trace")
                    decisions[key] = entry
                if entry["module"] == "task_appraisal" and entry["kind"] == "request" and entry["phase"] == "initial":
                    appraisals[key] = request_packet(entry)
    return decisions, appraisals


def audit(frozen, wire_run, database):
    manifest = read(frozen / "manifest.json")
    control = Path(manifest["control"])
    config = read(control / "resolved_config.json")
    require(config["source_sha256"] == manifest["source_sha256"] == _file_digest(control / "experiment_source.zip"),
            "Control source differs from the frozen history")
    design = read(wire_run / "design.json")
    require(design["frozen_manifest_sha256"] == _file_digest(frozen / "manifest.json"), "Different frozen hours")
    cases = sorted((s for s in manifest["cases"] if s["id"] in CASES), key=lambda s: (s["day"], s["hour"]))
    require(tuple(s["id"] for s in cases) == CASES, "Missing the two requested time points")
    cutoff = (cases[-1]["day"]-1, cases[-1]["hour"]*3600+1)
    native, appraisals = load_native_events(control, cutoff)
    metadata, = control.glob("run_meta_*.json")
    exp_id = str(UUID(read(metadata)["exp_id"]))
    table = attempt_rows_table_name(exp_id)
    with closing(sqlite3.connect(database.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        events = list(db.execute(f"SELECT * FROM {table} WHERE agent_id=? AND (day,t)<(?,?) ORDER BY day,t,id",
                                 (ACTOR, *cutoff)))
    require(len(native) == len(events) and events, "Different counts in native execution and SQLite")
    profile = {k: json.loads(events[0]["payload_json"])["profile_summary"][k] for k in INPUTS}
    state = memory.build_initial_task_domain_memory(**profile)
    initial = state[LOGIN]["task_self_efficacy"]
    verified, ledger, applied = {}, [], Counter()
    pos = 0
    runtime = SimpleNamespace(**config["runtime"])
    for case in cases:
        clock = (case["day"]-1, case["hour"]*3600+1)
        while pos < len(events) and (events[pos]["day"], events[pos]["t"]) < clock:
            event = events[pos]
            pos += 1
            data = json.loads(event["payload_json"])
            key = (event["day"], event["t"], event["task_id"])
            decision = native.pop(key)
            require(decision["episode_id"] == data["episode_id"] and
                    decision["outcome"] == event["outcome_type"] == data["outcome"]["outcome_type"] and
                    decision["action"] == event["strategy_type"] == data["strategy"]["strategy_type"] and
                    decision["help_used"] == data["outcome"]["help_used"] and
                    decision["support_delivery_status"] == data["support_delivery_status"],
                    "Execution and SQLite disagree about a settled attempt")
            task = DigitalTask(**data["task"])
            outcome = AttemptOutcome(**data["outcome"])
            old = state[task.task_family]
            require(old["task_self_efficacy"] == data["memory_features"]["task_self_efficacy"],
                    "Before-event task efficacy differs from the observed decision input")
            reason = None
            if outcome.outcome_type == "avoid_without_attempt":
                a = data["task_appraisal"]
                reason = infer_avoid_reason(
                    task=task, env=appraisals[key]["World / Stage Context"], helplessness=event["helplessness_before"],
                    recent_same_task_failure_count=data["memory_features"]["recent_same_task_failure_count"],
                    task_self_efficacy=old["task_self_efficacy"], felt_control=a["felt_control"],
                    perceived_task_risk=a["perceived_task_risk"], task_value=a["task_value"])
                require(reason == data["paper_backed_core"]["avoid_reason"]
                        and reason["label"] == outcome.avoid_reason and reason["source"] == outcome.avoid_reason_source,
                        "Recalculated rule attribution differs from the stored avoidance reason")
            before = state[LOGIN]["task_self_efficacy"]
            with patch.object(memory, "load_runtime_config", return_value=runtime):
                state = memory.update_task_domain_memory(task=task, outcome=outcome, day=event["day"],
                                                         task_domain_memory=state, task_appraisal_result=data["task_appraisal"])
            require(state[task.task_family] == data["task_domain_snapshot"], "Replayed task-domain snapshot differs")
            archived_spill = json.loads(data["outcome"]["scope_spillover_targets_json"] or "{}")
            regenerated_spill = json.loads(outcome.scope_spillover_targets_json or "{}")
            require(regenerated_spill == archived_spill and outcome.scope_spillover_total == event["scope_spillover_total"],
                    "Cross-task attribution penalty differs from the observed one")
            spill = 0.0
            if LOGIN in regenerated_spill:
                spill = outcome.scope_spillover_total * memory._gaussian_weights(
                    source_task_family=task.task_family, sigma=runtime.proto_scope_spillover_sigma)[LOGIN]
            same = task.task_family == LOGIN
            delta = contribution(before, outcome, same_family=same, failure_streak=old["same_task_failure_streak"],
                                 recovery_ratio=old["recent_stable_attribution_ratio"], spill=spill)
            require(isclose(delta["after"], state[LOGIN]["task_self_efficacy"], abs_tol=1e-10), "Decomposition differs")
            if same or spill:
                kind = "cross_task_spillover" if not same else (
                    outcome.avoid_reason if reason else outcome.outcome_type)
                applied[kind] += delta["applied_delta"]
                ledger.append(dict(day=event["day"]+1, hour=int(event["t"]//3600), family=task.task_family,
                                   settlement=outcome.outcome_type, requested=data["requested_strategy_type"],
                                   delivery=data["support_delivery_status"], actual_help=outcome.help_used,
                                   classification=reason, **delta))
        snapshot = read(frozen / case["snapshot"])
        require(_digest(snapshot["data"]) == snapshot["sha256"] == case["state_sha256"], "Damaged historical snapshot")
        actor, = (a for a in snapshot["data"]["actors"] if a["id"] == ACTOR)
        require(all(actor["status"][k] == v for k,v in profile.items()), "Profile changed")
        require(state == _decode(actor["status"]["task_domain_memory"]), "Frozen full domain memory differs")
        expected = round(state[LOGIN]["task_self_efficacy"], 4)
        recent = _decode(actor["status"]["recent_episode_buffer"])
        pressure = memory._summarize_recent_episode_buffer(task_family=LOGIN, recent_episode_buffer=recent)
        count_helpless = sum(ep["outcome_type"] == "avoid_without_attempt" and ep.get("avoid_reason") == "helpless_avoid"
                             for ep in recent)
        require(count_helpless / len(recent) == pressure["recent_avoid_ratio"], "Different count of labelled avoids")
        efficacy_pressure = max(0, 50-state[LOGIN]["task_self_efficacy"]) * .1
        baseline_h = actor["status"]["helplessness_score"]
        effective_h = round(min(100, baseline_h + efficacy_pressure + pressure["recent_failure_pressure"]), 4)
        actual = []
        for slot in design["order"]:
            if slot["case"] != case["id"]:
                continue
            trial = wire_run / "trials" / slot["trial_id"]
            journal = trial / "calls.json"
            require(read(trial/"result.json")["calls_sha256"] == _file_digest(journal), "Provider journal changed")
            for call in read(journal):
                require(call["dispatched"] and call["state"] == "answered", "Missing actual provider response")
                content = request_packet(call["request"])
                if "allowed_strategies" not in content:
                    continue
                value = content["task_self_efficacy"]
                same_family = content["task_relevant_memory"]
                require(content["task"]["task_family"] == LOGIN and
                        value == same_family["same_task_task_self_efficacy"] == expected, "Strategy saw another efficacy")
                require(content["effective_helplessness"] == effective_h and
                        content["recent_episode_summary"]["recent_avoid_ratio"] == pressure["recent_avoid_ratio"] and
                        content["recent_episode_summary"]["recent_failure_pressure"] == pressure["recent_failure_pressure"],
                        "Recent label pressure differs from the actual strategy prompt")
                reasons = Counter(ep.get("avoid_reason") for ep in same_family["recent_same_task_events_tail"]
                                  if ep["outcome_type"] == "avoid_without_attempt")
                actual.append((value, tuple(sorted(reasons.items()))))
        require(len(actual) == 10 and len(set(actual)) == 1, "Missing or inconsistent frozen strategy messages")
        s = state[LOGIN]
        verified[case["id"]] = dict(before_task_self_efficacy=s["task_self_efficacy"], strategy_received=expected,
                                   independent_strategy_replies=len(actual), same_task_recent_avoid_labels=dict(actual[0][1]),
                                   attempts=s["attempt_count"], failed=s["failure_count"], avoided=s["avoid_count"],
                                   accumulated_applied_delta=dict(applied), zero_floor=0.0,
                                   global_helplessness=baseline_h, efficacy_deficit_pressure=efficacy_pressure,
                                   recent_event_count=len(recent), recent_helpless_avoid_count=count_helpless,
                                   recent_avoid_ratio=pressure["recent_avoid_ratio"],
                                   recent_avoid_pressure_term=2*pressure["recent_avoid_ratio"],
                                   recent_failure_pressure=pressure["recent_failure_pressure"],
                                   strategy_received_effective_helplessness=effective_h,
                                   total_prior_settlements=pos, contributing_login_or_spillover_rows=len(ledger))
    require(not native and pos == len(events), "Unmatched native decisions")
    return dict(experiment_id=exp_id, source_sha256=config["source_sha256"], frozen_manifest_sha256=design["frozen_manifest_sha256"],
                actor="P03", domain=LOGIN, initialization=dict(profile, reference_difficulty=memory._TASK_DEFAULT_DIFFICULTIES[LOGIN],
                  task_self_efficacy=initial), windows=verified, contributing_events=ledger)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("frozen_dir", type=Path)
    p.add_argument("provider_run", type=Path, help="The frozen narrative comparison with actual logged strategy replies")
    p.add_argument("sqlite_database", type=Path)
    args = p.parse_args()
    print(json.dumps(audit(args.frozen_dir, args.provider_run, args.sqlite_database), ensure_ascii=False, indent=2))
