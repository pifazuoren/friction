"""Freeze eight D3 resident backgrounds and rehearse the 96-point factual-memory comparison offline."""

import argparse
import asyncio
from collections import defaultdict
from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import random
import sqlite3
from uuid import UUID

from check_hourly_choice_evidence import request_payload
from check_hourly_intention_run import support_exchange_facts
from check_scheduled_login import one
from probe_hourly_evidence import CaptureHour
from check_stratified_needs_plan import check_pre_hour
from probe_hourly_intention import DAY, ENVIRONMENT, login_offer, prior_episode
from proto.app_entry import PHONE_USE_NEEDS_V5, RESIDENT_DECISION_PLAN_VERSION
from proto.app_entry.bundle_loader import get_replay_source
from proto.app_entry.habit_memory import update_habit_memory_from_bundle
from proto.app_entry.needs import COMPACT_NEEDS_PROMPT_VERSION
from proto.app_entry.rollout import run_app_entry_rollout_hour
from proto.memory.packet import TASK_FACT_FIELDS, remember_plan_episode
from proto.metrics import attempt_rows_table_name
from select_phone_habit_cases import canonical, sha


VERSION = "frozen_hourly_facts_v1"
SEED = 101
PROFILE_FIELDS = ("age", "gender", "education", "digital_experience", "vision_limit", "past_fraud_experience")


def settled_facts(db, table, resident):
    episodes = []
    ids = set()
    for day, tick, task, family, action, outcome, payload in db.execute(
        f"SELECT day,t,task_id,task_family,strategy_type,outcome_type,payload_json FROM {table} "
        "WHERE agent_id=? AND day BETWEEN 0 AND 2 ORDER BY day,t,id", (resident,),
    ):
        row = json.loads(payload)
        episode_id = row["episode_id"]
        if not episode_id or episode_id in ids:
            raise ValueError("Missing or duplicate archived episode ID")
        ids.add(episode_id)
        episodes.append(dict(
            episode_id=episode_id, day=day, tick_seconds=tick, hour=int(tick // 3600),
            task_id=task, task_family=family, strategy_type=action, outcome_type=outcome,
            requested_strategy_type=row["requested_strategy_type"], help_used=row["outcome"]["help_used"],
            support_delivery_status=row.get("support_delivery_status"), support_request_id=row.get("support_request_id"),
            support_mode=row["outcome"].get("support_mode"), **support_exchange_facts(row),
        ))
    return episodes


def select_windows(cohort, replay):
    """Two distinct residents per 0/3, 1/3, 2/3 and 3/3 active stratum, before using any D4 outcome."""
    candidates = defaultdict(list)
    for person in cohort:
        device = person["device_id"]
        for hour in range(6, 23):
            active = sum(replay.bundle_for_device(device_id=device, talkingdata_day=day, hour=hour).active
                         for day in (1, 2, 3))
            candidates[active].append((person, hour))
    for count, group in candidates.items():
        nearest = {}
        for person, hour in sorted(group, key=lambda cell: (abs(cell[1] - 12), cell[0]["selected_rank"], cell[1])):
            nearest.setdefault(person["agent_id"], (person, hour))
        candidates[count] = list(nearest.values())
    counts = [0, 0, 1, 1, 2, 2, 3, 3]

    def assign(chosen, used):
        if len(chosen) == len(counts):
            return chosen
        for person, hour in candidates[counts[len(chosen)]]:
            agent = person["agent_id"]
            if agent not in used:
                result = assign([*chosen, (person, hour)], used | {agent})
                if result is not None:
                    return result
        return None

    windows = assign([], set())
    if windows is None:
        raise ValueError("D1–3 replay does not support two different residents per activity stratum at 06:00–22:00")
    return windows


def freeze(archive):
    config = json.loads((archive / "resolved_config.json").read_bytes())
    manifest = one(json.loads((archive / f"exp_group_manifest_{archive.name}.json").read_bytes()), "run manifest")
    if manifest["group_id"] != archive.name or manifest["status"] != "ok":
        raise ValueError("Expected one successfully completed source run")
    exp = str(UUID(manifest["exp_id"]))
    inputs = archive / "inputs"
    profiles_bytes = (inputs / "profiles.json").read_bytes()
    profiles = {p["id"]: p for p in json.loads(profiles_bytes)}
    replay = get_replay_source(bundle_path=str(inputs / "replay.csv"),
                               device_mapping_path=str(inputs / "devices.csv"), replay_days=(1, 2, 3))
    if (sha(profiles_bytes) != config["profiles_sha256"] or replay.bundle_hash != config["reference_hash"]
            or replay.device_mapping_hash != config["device_mapping_hash"]):
        raise ValueError("Input files differ from the source run")
    cohort = config["cohort"]
    if len(cohort) < 8 or any(len({p[k] for p in cohort}) != len(cohort) for k in
                              ("agent_id", "selected_rank", "device_id", "profile_id")):
        raise ValueError("Distinct archived profiles and devices are required")
    windows = select_windows(cohort, replay)

    bases = {}
    table = f"as_{exp.replace('-', '_')}_mvp_status"
    with closing(sqlite3.connect((archive / "run_evidence.sqlite").resolve().as_uri() + "?mode=ro", uri=True)) as db:
        for person, clock_hour in windows:
            agent, device, rank = person["agent_id"], person["device_id"], person["selected_rank"]
            tick, raw = one(db.execute(f"SELECT t,status_json FROM {table} WHERE agent_id=? AND day=3", (agent,)),
                            "pre-rollout D3 boundary")
            state = json.loads(raw)
            snap = state["proto_day4_replay_snapshot"]
            if (not 0 <= tick < 3600 or (snap["agent_id"], snap["device_id"], snap["selected_rank"]) != (agent, device, rank)
                    or (snap["created_at_talkingdata_day"], snap["created_at_hour"]) != (3, 23)
                    or dict(replay.selected_devices)[rank] != device or state["proto_goal_state_json"]
                    or state["proto_app_entry_rollout_rows_json"] or state["proto_app_entry_rollout_error_rows_json"]):
                raise ValueError("Expected a clean D3 boundary without an ongoing goal or rollout")
            habit = {}
            for day in (1, 2, 3):
                for hour in range(24):
                    bundle = replay.bundle_for_device(device_id=device, talkingdata_day=day, hour=hour)
                    habit = update_habit_memory_from_bundle(habit, bundle)
            if snap["app_entry_habit_memory"] != habit or state["proto_app_entry_habit_memory"] != habit:
                raise ValueError("Archived habits differ from the 72 replay observations")
            episodes = settled_facts(db, attempt_rows_table_name(exp), agent)
            _, ledger, _ = login_offer(scene="S1", profile_id=agent, hour=clock_hour)
            base = dict(agent_id=agent, selected_rank=rank, stable_profile={
                k: profiles[person["profile_id"]][k] for k in PROFILE_FIELDS
            }, boundary=state, boundary_tick=tick, settled_facts=episodes,
                        task_window=ledger.visible(DAY * 24 + clock_hour), environment=dict(ENVIRONMENT),
                        clock_hour=clock_hour, active_replay_days=habit["active_by_hour"][str(clock_hour)]["active"],
                        simulation_day=DAY, tick_seconds=clock_hour * 3600 + 1, paired_environment_seed=SEED)
            bases[str(agent)] = dict(sha256=sha(canonical(base)), state=base)
    return dict(version=VERSION, source_run=archive.name, experiment_id=exp,
                selection="Two distinct residents per D1–3 activity count at 06:00–22:00, preferring the hour nearest noon and then lower archived rank",
                endpoint="D5 hourly Needs, Plan and App bundle after one prescribed D4 login; no downstream task settlement",
                bases=bases, cases=design(bases))


def design(bases):
    # Exact repeats hold the environment draw fixed so future model repeats measure model variation.
    cases = [dict(agent_id=int(key), clock_hour=bases[key]["state"]["clock_hour"],
                  active_replay_days=bases[key]["state"]["active_replay_days"],
                  window=window, condition=condition, repeat=repeat)
             for key in sorted(bases, key=int) for window in ("task", "free")
             for condition in ("success", "failure") for repeat in range(1, 4)]
    random.Random(SEED).shuffle(cases)
    return cases


def prescribed_episode(case):
    event = prior_episode(case["condition"])
    hour = case["clock_hour"]
    tick = hour * 3600 + 1
    task, _, _ = login_offer(day=DAY - 1, profile_id=case["agent_id"], hour=hour)
    # Use production-style event identifiers so the model cannot distinguish
    # the prescribed experience by an experiment label in the ID.
    event.update(task_id=task.task_id, episode_id=f"{task.task_id}@{DAY - 1}/{float(tick)}",
                 hour=hour, tick_seconds=tick, support_mode="not_applicable", help_source="none")
    return event


def branch_kwargs(base, case):
    if (base["sha256"] != sha(canonical(base["state"])) or base["state"]["agent_id"] != case["agent_id"]
            or base["state"]["clock_hour"] != case["clock_hour"]):
        raise ValueError("Frozen baseline hash or resident mismatch")
    state = deepcopy(base["state"])
    if case["window"] not in ("task", "free"):
        raise ValueError("Unknown window")
    day3 = state["boundary"]
    snapshot = day3["proto_day4_replay_snapshot"]
    event = prescribed_episode(case)
    if any(e["episode_id"] == event["episode_id"] for e in state["settled_facts"]):
        raise ValueError("Intervention episode ID collides with an archived event")
    episodes = [*state["settled_facts"], event]
    related = {}
    for row in episodes:
        related = remember_plan_episode(related, row)
    return dict(
        agent_id=state["agent_id"], selected_rank=state["selected_rank"], device_id=snapshot["device_id"],
        simulation_day=state["simulation_day"], tick_seconds=state["tick_seconds"],
        stable_profile=state["stable_profile"], environment=state["environment"],
        habit_memory=snapshot["app_entry_habit_memory"], day4_snapshot=snapshot,
        recent_rollout_rows=[], recent_task_episodes=episodes[-8:], plan_episode_history=related,
        latest_reflection={}, helplessness=day3["helplessness_score"], trust=day3["trust_in_apps"],
        avoidance=day3["avoidance_tendency"], hourly_intention_mode="opportunity_v1", hourly_evidence_mode="facts_only",
        phone_use_needs_version=PHONE_USE_NEEDS_V5, plan_prompt_version=RESIDENT_DECISION_PLAN_VERSION,
        needs_prompt_version=COMPACT_NEEDS_PROMPT_VERSION, current_intention=None,
        available_opportunities=state["task_window"] if case["window"] == "task" else [],
        paired_environment_seed=state["paired_environment_seed"], json_attempts=1, min_confidence=.5, top_k=5, absolute_exposure_cap=12,
        timeout=45, retries=1,
    )


def comparable_messages(requests, case):
    """Strip the prescribed outcome, require everything else (including IDs, controls and instructions) to agree."""
    if len(requests) != 2:
        raise ValueError("Expected one Needs and one Plan call")
    event = prescribed_episode(case)
    masked = []
    for index, request in enumerate(requests):
        body = request_payload(request)
        packet = body["inputs"]
        check_pre_hour(packet, DAY + 1, case["clock_hour"])
        if packet["day1_3_habit"]["same_hour_active"] != {"seen": 3, "active": case["active_replay_days"]}:
            raise ValueError("Personal history stratum missing or changed in the emitted message")
        if any(set(row) - TASK_FACT_FIELDS for row in packet["recent_task_episodes"]):
            raise ValueError("Nonfactual episode fields in a factual branch")
        if any(marker in canonical(request["messages"]).decode().lower()
               for marker in ("controlled-day4", "controlled offline reply", "masked_treatment",
                              "finance_candidate_review", "taxonomy_profile_only", "unknown_or_unmapped")):
            raise ValueError("Diagnostic label in a resident-facing message")
        if packet["pre_hour_psychology"] or packet["latest_reflection"] or packet["recent_simulated_bundles"]:
            raise ValueError("Computed state or generated interpretation leaked into a factual branch")
        if index == 1 and bool(packet["available_opportunities"]) != (case["window"] == "task"):
            raise ValueError("Wrong opportunity menu for this window")
        ep = one((e for e in packet["recent_task_episodes"] if e["episode_id"] == event["episode_id"]), "D4 treatment")
        expected = {k: v for k, v in event.items() if k in TASK_FACT_FIELDS}
        if ep != expected or any(r["day"] > 2 for r in packet["recent_task_episodes"] if r is not ep):
            raise ValueError("Wrong prescribed experience in emitted request")
        ep["outcome_type"] = "MASKED_TREATMENT"
        messages = deepcopy(request["messages"])
        user = one((m for m in messages if m["role"] == "user"), "user message")
        user["content"] = user["content"].split("{", 1)[0] + canonical(body).decode()
        masked.append(dict(messages=messages, parameters=request["parameters"]))
    return sha(canonical(masked))


async def rehearse(frozen):
    if frozen["version"] != VERSION or len(frozen["bases"]) != 8:
        raise ValueError("Expected eight baselines for this protocol")
    if frozen["cases"] != design(frozen["bases"]):
        raise ValueError("Frozen case schedule changed")
    records = []
    pairs = defaultdict(list)
    for case in frozen["cases"]:
        base = frozen["bases"][str(case["agent_id"])]
        transport = CaptureHour()
        result = await run_app_entry_rollout_hour(llm=transport, **branch_kwargs(base, case))
        result.bundle.validate()
        resolution = result.needs.phone_use_resolution
        reference = comparable_messages(transport.requests, case)
        if (case["window"] == "free") != bool(resolution):
            raise ValueError("Wrong hourly decision route")
        if resolution and ((resolution["final_choice"] == "use_phone") != result.bundle.active):
            raise ValueError("The resolved phone decision did not reach execution")
        pairs[case["agent_id"], case["window"]].append((reference, (resolution or {}).get("sample_u")))
        records.append(dict(**case, baseline_sha256=base["sha256"], masked_messages_sha256=reference,
                            requests=transport.requests, input_packet=result.input_packet,
                            plan=result.plan.intent, bundle_active=result.bundle.active, resolution=resolution))
    if len(pairs) != 16 or any(len(values) != 6 or len(set(values)) != 1 for values in pairs.values()):
        raise ValueError("Intervention pairs or exact repeats differ beyond the prescribed outcome")
    windows = [{k: base["state"][k] for k in ("agent_id", "clock_hour", "active_replay_days")}
               for base in frozen["bases"].values()]
    return dict(source_run=frozen["source_run"], residents=8, paired_comparisons=48, rehearsed_hours=len(records),
                captured_messages=sum(len(row["requests"]) for row in records), online_requests=0,
                treatment="one factual outcome field in both emitted requests; each repeat restores the same resident",
                timeline="D3 archived background, one prescribed D4 episode, D5 window at the same clock hour. Intervening hours are not advanced.",
                restore_scope="resident-level inputs for an isolated hourly decision; simulator services, helper internals and global RNG are not restored",
                transport="offline controlled responses, no model effect estimated", windows=windows, cases=records)


def save(path, data):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    prepare = commands.add_parser("freeze")
    prepare.add_argument("--archive", type=Path, required=True)
    prepare.add_argument("--out", type=Path, required=True)
    check = commands.add_parser("rehearse")
    check.add_argument("--frozen", type=Path, required=True)
    check.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.action == "freeze":
        data = freeze(args.archive)
    else:
        data = asyncio.run(rehearse(json.loads(args.frozen.read_bytes())))
    save(args.out, data)
    print(f"{args.action} complete: {args.out}")
