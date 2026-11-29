"""Run a continuous five- or seven-day social-memory experiment in one baseline world."""

import argparse
import csv
from dataclasses import asdict
from datetime import datetime
from getpass import getpass
import hashlib
import json
import os
from pathlib import Path
from shutil import copyfile
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from config_runtime import load_runtime_config
from experiment_cohort import MAX_RESIDENTS, resolve_inputs, validate_bindings
from proto.runtime import SCHEDULED_LOGIN_SCENARIOS
from proto.app_entry import (
    DEFAULT_PHONE_USE_NEEDS_VERSION, PHONE_USE_NEEDS_V3, PHONE_USE_NEEDS_VERSION, PHONE_USE_NEEDS_V5,
    NOTICEBOARD_TARGET_CONTRACT, RESIDENT_DECISION_PLAN_VERSION,
)
from proto.app_entry.bundle_loader import get_replay_source


EXAMPLE = Path(__file__).resolve().parent
ROOT = EXAMPLE.parents[1]
DATA = ROOT / "agentsociety_data"
REFERENCE_DIR = DATA / "elderly/10person_v3"
PREFIX = "talkingdata_elderly_10_"
WORLD = "baseline_low_friction"
SEED = "101"
SETTINGS = {
    "AGENT_COUNT": "1", "STAGE_MODE": "single", "STAGE_SINGLE_NAME": "steady",
    "STAGE_DAYS": "7", "EVENT_DECISION_INTERVAL_MINUTES": "60",
    "EXPERIMENT_ENGINE": "proto", "EXPERIMENT_MODE": "parallel_worlds",
    "WORLD_BATCH": WORLD, "WORLD_NAME": WORLD, "EXP_SEED": SEED,
    "PROTO_LOGICAL_CLOCK_ENABLED": "true",
    "PROTO_TASK_ENTRY_MODE": "app_context_replay_then_llm_rollout",
    "PROTO_APP_ENTRY_REPLAY_BUNDLE_PATH": str(REFERENCE_DIR / f"{PREFIX}reference_hourly_bundle_day1_3.csv"),
    "PROTO_APP_ENTRY_REPLAY_DEVICE_PATH": str(REFERENCE_DIR / f"{PREFIX}selected_devices.csv"),
    "PROTO_APP_ENTRY_REPLAY_DAYS": "1,2,3",
    "PROTO_APP_ENTRY_PLAN_PROMPT_VERSION": "app_entry_plan_v3",
    "PROTO_TASK_OCCURRENCE_GATE_ENABLED": "true",
    "PROTO_LLM_PSYCHOLOGY_MODE": "hybrid",
    "PROTO_LLM_TASK_APPRAISAL_ENABLED": "true",
    "PROTO_LLM_STRATEGY_DELIBERATION_ENABLED": "true",
    "PROTO_LLM_PSYCHOLOGY_CACHE_ENABLED": "false",
    "PROTO_LLM_UNCONTROLLABILITY_MODE": "off",
    "PROTO_LLM_EVENT_APPRAISAL_ENABLED": "false",
    "PROTO_LLM_DAILY_REFLECTION_ENABLED": "false",
    "PROTO_LLM_STAGE_INTERVIEW_ENABLED": "false",
    "PROTO_LLM_FINAL_INTERVIEW_ENABLED": "false",
    "PROTO_BAYESIAN_POLICY_LITE_MODE": "off",
    "PROTO_HUYS_DAYAN_LITE_CONTROLLABILITY_MODE": "off",
    "PROTO_SUPPORT_ECOLOGY_MODE": "family_helper_llm",
    "PROTO_OUTCOME_MODEL_MODE": "appraisal_rule_v2",
    "LLM_MODEL": "glm-4-flashx", "LLM_CONCURRENCY": "1",
    "MAP_FILE_PATH": str(DATA / "beijing.pb"),
    "DIGITAL_FRICTION_PROFILES_PATH": str(EXAMPLE / "profiles.json"),
}


def weekly_replay_source(bundle_path, device_path, days):
    # The shared replay loader can filter a full-week table. The weekly experiment
    # archives and hashes the entire input file, so its file must end at day three.
    with Path(bundle_path).open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            day = float(row.get("day_index", row.get("day", "")))
            if (day not in (1, 2, 3) or row.get("phase") in {"heldout_day_4_7", "validation_day_4_7"}
                    or row.get("split_role") == "heldout_validation"):
                raise ValueError("Weekly replay input must contain reference days 1–3 only")
    return get_replay_source(bundle_path=str(bundle_path), device_mapping_path=str(device_path), replay_days=days)


def checked_replay(config):
    replay = weekly_replay_source(config.proto_app_entry_replay_bundle_path, config.proto_app_entry_replay_device_path,
                                  config.proto_app_entry_replay_days)
    return replay, replay.selected_devices[0][1]


matched_cohort = validate_bindings


def file_sha256(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def check_heldout_clock(path, cohort, days):
    """Check only evaluation identities and clocks before launch. Labels are scored after the run."""
    devices = {person["device_id"] for person in cohort}
    expected = {(device, day, hour) for device in devices for day in days for hour in range(24)}
    seen = set()
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            device = row["device_id"]
            if device not in devices:
                continue
            day, hour = int(row["day_index"]), int(row["hour"])
            if not 4 <= day <= 7 or not 0 <= hour < 24:
                raise ValueError("Invalid device clock in the held-out evaluation file")
            if day in days:
                key = (device, day, hour)
                if key in seen:
                    raise ValueError(f"Duplicate held-out evaluation hour {key}")
                seen.add(key)
    if seen != expected:
        raise ValueError(f"Missing {len(expected - seen)} held-out device hours for the selected residents")


def freeze_cohort_inputs(folder, settings):
    inputs = folder / "inputs"
    inputs.mkdir()
    for setting, filename in (
        ("DIGITAL_FRICTION_PROFILES_PATH", "profiles.json"),
        ("PROTO_APP_ENTRY_REPLAY_DEVICE_PATH", "devices.csv"),
        ("PROTO_APP_ENTRY_REPLAY_BUNDLE_PATH", "replay.csv"),
    ):
        frozen = inputs / filename
        copyfile(settings[setting], frozen)
        settings[setting] = str(frozen)


def freeze_run_inputs(folder, settings, cohort, heldout, expected_hashes, shuffle_seed):
    freeze_cohort_inputs(folder, settings)
    inputs = folder / "inputs"
    if heldout is not None:
        copyfile(heldout, inputs / "heldout.csv")
    hashes = {name: file_sha256(inputs / name) for name in expected_hashes}
    if hashes != expected_hashes:
        raise ValueError("The experiment input files changed after preflight")
    effective = inputs / "replay.csv"
    original = effective
    if shuffle_seed is not None:
        from analysis_entry_calibration_comparison import write_shuffled_reference
        original = effective.rename(inputs / "original_replay.csv")
        write_shuffled_reference(original, effective, shuffle_seed)
        hashes[original.name] = hashes[effective.name]
        hashes[effective.name] = file_sha256(effective)
    replay = weekly_replay_source(effective, inputs / "devices.csv", (1, 2, 3))
    if validate_bindings(replay, inputs / "profiles.json", len(cohort)) != cohort:
        raise ValueError("The frozen resident/device bindings differ from preflight")
    return replay, original, hashes


def pending_review_policy(args, saved_runtime=None):
    if args.pending_review_policy is not None:
        return args.pending_review_policy
    if args.resume_day3:
        if saved_runtime is None:
            saved_runtime = json.loads(args.resume_day3.read_bytes())["data"]["design"]["runtime"]
        return saved_runtime.get("proto_pending_review_policy", "every_hour")
    if args.goal_continuity == "persistent" and args.task_phone_policy == "separate":
        return "event_v1"
    return "every_hour"


def checkpoint_design(path):
    from proto.world_checkpoint import FORMAT, _digest
    saved = json.loads(path.read_bytes())
    if saved["data"]["version"] != FORMAT or _digest(saved["data"]) != saved["sha256"]:
        raise ValueError("Invalid day-3 checkpoint checksum or format")
    return saved["data"]["design"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Verify local resources without making model requests")
    parser.add_argument("--meter-http", action="store_true",
                        help="Record private HTTP request messages, retry counts and provider token usage")
    parser.add_argument("--experiment-seed", type=int, default=int(SEED), help="Seed the native simulator and world runner")
    parser.add_argument("--formal-budget-db", type=Path, help="Prepared campaign budget for a live formal prefix")
    parser.add_argument("--output-dir", type=Path, help="Parent of the newly generated native run directory")
    parser.add_argument("--scheduled-login", action="store_true",
                        help="Offer a login daily from 09:00 on day four through the final day")
    parser.add_argument("--scheduled-login-scenario", choices=SCHEDULED_LOGIN_SCENARIOS, default="original",
                        help="Choose whether the resident knows the activity location; original keeps the generic login")
    parser.add_argument("--days", type=int, choices=(5, 7),
                        help="Total simulation days (default: five with scheduled login, otherwise seven)")
    parser.add_argument("--agents", type=int, choices=range(1, MAX_RESIDENTS + 1), metavar=f"1..{MAX_RESIDENTS}",
                        help="Residents in one world (default: one, or the checkpoint count on resume). "
                             "Multiple residents use opportunity_v1")
    parser.add_argument("--profiles", type=Path, help="Resident profile JSON in AgentSociety initialization order")
    parser.add_argument("--data-dir", type=Path, help="TalkingData directory with matching ranked devices and hourly bundles")
    parser.add_argument("--llm-concurrency", type=int, default=1,
                        help="Maximum concurrent provider requests, shared across residents")
    parser.add_argument("--hourly-intention-mode", choices=("legacy", "opportunity_v1"),
                        help="Defaults to opportunity_v1 for multiple residents and Day-3 forks, legacy for one resident")
    parser.add_argument("--max-defer-hours", type=int, default=24, help="Maximum future review interval")
    parser.add_argument("--task-phone-policy", choices=("combined", "separate"), default="combined",
                        help="Choose the hourly joint menu or decide ordinary phone use after task disposition")
    parser.add_argument("--goal-continuity", choices=("single", "persistent"), default="single",
                        help="Keep unfinished tasks independently available for later review or recall")
    parser.add_argument("--pending-review-policy", choices=("every_hour", "event_v1"),
                        help="When to show work left pending. New persistent/separate runs use observed events. "
                             "Continuations inherit their checkpoint's policy unless explicitly changed.")
    parser.add_argument("--hourly-confidence-contract", choices=("legacy_gate", "annotate_v1"), default="legacy_gate",
                        help="Reject low-confidence hourly decisions or accept and flag them")
    changes = parser.add_mutually_exclusive_group()
    changes.add_argument("--needs-sees-actionable-tasks", action="store_true",
                         help="Show available task facts to Needs as well as Plan")
    changes.add_argument("--optional-retry-reminder", action="store_true",
                         help="Let residents leave a settled, unfinished goal without a new reminder")
    changes.add_argument("--optional-retry-reminder-v4", action="store_true",
                         help="Use the optional reminder with the nested-time decoder")
    parser.add_argument("--free-hour-history", choices=("hybrid", "counts", "description"),
                        help="Opportunity mode: sample from personal device history and the LLM recommendation "
                             "(hybrid, default), or reproduce the older counts/description prompts")
    parser.add_argument("--hourly-evidence", choices=("full", "archived"),
                        help="Label hourly evidence sources, or replay the original observation format")
    parser.add_argument("--history-shuffle-seed", type=int,
                        help="Permute day 1–3 hours within each device-day in the natural window")
    parser.add_argument("--paired-environment-seed", type=int,
                        help="Use matching opportunity/decision-keyed environment draws in the scheduled A/B study")
    checkpoints = parser.add_mutually_exclusive_group()
    checkpoints.add_argument("--capture-day3", type=Path, help="Save the digital world's common D3 boundary and continue")
    checkpoints.add_argument("--clinic-prefix", type=Path, metavar="CERT_DIR",
                             help="Capture and certify just the first three native days for the clinic worlds")
    checkpoints.add_argument("--resume-day3", type=Path, help="Restore the saved digital world and execute D4 onward")
    parser.add_argument("--record-branch-replies", type=Path, help="Record post-boundary replies on the capture arm")
    parser.add_argument("--replay-branch-replies", type=Path, help="Replay recorded replies on the continuation arm")
    parser.add_argument("--match-branch-replies", type=Path,
                        help="Reuse identical control requests on a treatment arm and send changed requests to the model")
    parser.add_argument("--verify-replay-source", type=Path,
                        help="Verify the old source archive in an offline unchanged replay before certifying a new decoder")
    args = parser.parse_args()
    formal_mode = os.environ.get('FRICTION_FORMAL_PREFIX_MODE')
    if formal_mode == 'production' and not args.formal_budget_db:
        parser.error('A live formal prefix requires --formal-budget-db')
    if args.formal_budget_db:
        if not args.clinic_prefix or args.paired_environment_seed != args.experiment_seed or formal_mode == 'offline':
            parser.error('A formal provider budget requires a live native prefix and matching experiment and paired seeds')
        from agentsociety.llm.formal_budget import DB_ENV, SEED_ENV, FormalBudget
        budget = FormalBudget(args.formal_budget_db, args.experiment_seed, 'prefix')
        budget.check_open()
        os.environ[DB_ENV] = str(budget.path)
        os.environ[SEED_ENV] = str(budget.seed)
    else:
        os.environ.pop('AGENTSOCIETY_FORMAL_BUDGET_DB', None)
        os.environ.pop('AGENTSOCIETY_FORMAL_BUDGET_SEED', None)
    if args.output_dir:
        args.output_dir = args.output_dir.resolve()
    if args.clinic_prefix:
        args.clinic_prefix = args.clinic_prefix.resolve()
        if args.record_branch_replies or args.replay_branch_replies or args.match_branch_replies or args.days:
            parser.error("--clinic-prefix records its own three-day origin and reply receipt")
        args.capture_day3 = args.clinic_prefix / "day3.json"
        args.record_branch_replies = args.clinic_prefix / "answers.jsonl"
        if (args.clinic_prefix / "day3-prefix-check.json").exists():
            parser.error("The clinic prefix already has a certificate")
    if args.hourly_intention_mode is None:
        use_opportunities = (args.agents or 1) > 1 or args.capture_day3 or args.resume_day3
        args.hourly_intention_mode = "opportunity_v1" if use_opportunities else "legacy"
    if args.scheduled_login_scenario != "original" and not args.scheduled_login:
        parser.error("--scheduled-login-scenario requires --scheduled-login")
    treatment = (args.needs_sees_actionable_tasks or args.optional_retry_reminder or args.optional_retry_reminder_v4
                 or args.task_phone_policy == "separate" or args.goal_continuity == "persistent"
                 or args.hourly_confidence_contract == "annotate_v1")
    # A stored control may itself use persistent goals or separate phone decisions.
    # restore_world checks equality with that checkpoint and enforces the offline reply tape.
    if args.verify_replay_source and (not args.resume_day3 or not args.replay_branch_replies
                                      or not args.verify_replay_source.is_file()):
        parser.error("Source verification requires an unchanged offline replay from a checkpoint and the old source archive")
    if treatment and args.hourly_intention_mode != "opportunity_v1":
        parser.error("The hourly interventions require opportunity_v1")
    has_branch_option = treatment or args.scheduled_login_scenario != "original"
    if args.match_branch_replies and not (args.resume_day3 and has_branch_option and not args.replay_branch_replies
                                          and args.match_branch_replies.is_file()):
        parser.error("Matched replies require a control recording, --resume-day3 and a designated treatment configuration")
    if args.record_branch_replies and not args.capture_day3 or args.replay_branch_replies and not args.resume_day3:
        parser.error("Reply recording requires --capture-day3; reply replay requires --resume-day3")
    if args.capture_day3 or args.resume_day3:
        if not (args.scheduled_login and args.hourly_intention_mode == "opportunity_v1"
                and args.paired_environment_seed is not None):
            parser.error("Day-3 forks require scheduled login, opportunity_v1 and a paired environment seed")
        if args.resume_day3 and not args.resume_day3.is_file():
            parser.error("Missing day-3 checkpoint")
        if args.capture_day3 and args.capture_day3.exists():
            parser.error("The capture path must be new")
        if args.replay_branch_replies and not args.replay_branch_replies.is_file():
            parser.error("Missing reply tape")
        if args.record_branch_replies and args.record_branch_replies.exists():
            parser.error("Recording requires a new reply tape path")
        for field in ("resume_day3", "capture_day3", "replay_branch_replies", "record_branch_replies", "match_branch_replies",
                      "verify_replay_source"):
            if getattr(args, field):
                setattr(args, field, getattr(args, field).resolve())
    try:
        saved_design = checkpoint_design(args.resume_day3) if args.resume_day3 else None
        saved_count = int(saved_design["settings"]["AGENT_COUNT"]) if saved_design else 1
        if args.agents is None:
            args.agents = saved_count
        elif saved_design and args.agents != saved_count:
            parser.error(f"The day-3 checkpoint contains {saved_count} residents, requested {args.agents}")
        saved_runtime = saved_design["runtime"] if saved_design else None
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.error(str(exc))
    if args.llm_concurrency < 1:
        parser.error("--llm-concurrency must be positive")
    if args.free_hour_history and args.hourly_intention_mode != "opportunity_v1":
        parser.error("--free-hour-history requires --hourly-intention-mode opportunity_v1")
    if args.agents > 1 and args.hourly_intention_mode != "opportunity_v1":
        parser.error("Multiple residents require --hourly-intention-mode opportunity_v1")
    if args.max_defer_hours < 1:
        parser.error("--max-defer-hours must be positive")
    if args.history_shuffle_seed is not None and args.scheduled_login:
        parser.error("use the history-shuffle control in the natural window")
    if args.paired_environment_seed is not None and not args.scheduled_login:
        parser.error("--paired-environment-seed requires --scheduled-login")
    pending_review = pending_review_policy(args, saved_runtime)
    if pending_review == "event_v1" and (args.goal_continuity != "persistent" or args.task_phone_policy != "separate"):
        parser.error("event_v1 requires --goal-continuity persistent and --task-phone-policy separate")
    try:
        inputs = resolve_inputs(args.agents, profiles=args.profiles, data_dir=args.data_dir)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.error(str(exc))
    os.chdir(ROOT)
    os.umask(0o077)
    for key in list(os.environ):
        if key.startswith(("PROTO_", "PARALLEL_")) or key.lower() in {"http_proxy", "https_proxy", "all_proxy"}:
            del os.environ[key]
    days = 3 if args.clinic_prefix else args.days or (5 if args.scheduled_login else 7)
    settings = SETTINGS.copy()
    settings.update(EXP_SEED=str(args.experiment_seed), DIGITAL_FRICTION_PROFILES_PATH=str(inputs.profiles),
                    PROTO_APP_ENTRY_REPLAY_DEVICE_PATH=str(inputs.devices),
                    PROTO_APP_ENTRY_REPLAY_BUNDLE_PATH=str(inputs.reference))
    settings["PROTO_NOTICEBOARD_TARGET_CONTRACT"] = (
        saved_runtime.get("proto_noticeboard_target_contract", "legacy_exact") if saved_runtime is not None
        else NOTICEBOARD_TARGET_CONTRACT
    )
    if args.capture_day3 or args.resume_day3:
        settings["ECONOMY_BLOCK_ENABLED"] = "0"
        if args.clinic_prefix:
            settings["PROTO_CLINIC_PREFIX_ONLY"] = "true"
        for value, key in ((args.capture_day3, "PROTO_CAPTURE_DAY3"), (args.resume_day3, "PROTO_RESUME_DAY3"),
                           (args.record_branch_replies, "PROTO_BRANCH_RECORD_REPLIES"),
                           (args.replay_branch_replies, "PROTO_BRANCH_REPLAY_REPLIES"),
                           (args.match_branch_replies, "PROTO_BRANCH_MATCH_REPLIES"),
                           (args.verify_replay_source, "PROTO_VERIFY_REPLAY_SOURCE")):
            if value:
                settings[key] = str(value)
        print("共同起点模式仅运行数字办事与家庭帮助，使用逻辑时钟和第 3 天末的静态城市位置。", flush=True)
    if args.hourly_evidence:
        settings["PROTO_HOURLY_EVIDENCE_MODE"] = args.hourly_evidence
    if args.needs_sees_actionable_tasks:
        settings["PROTO_NEEDS_SEES_ACTIONABLE_TASKS"] = "true"
    if args.goal_continuity == "persistent":
        settings["PROTO_GOAL_CONTINUITY"] = "persistent"
    if pending_review != "every_hour":
        settings["PROTO_PENDING_REVIEW_POLICY"] = pending_review
    if args.hourly_confidence_contract == "annotate_v1":
        settings["PROTO_HOURLY_CONFIDENCE_CONTRACT"] = args.hourly_confidence_contract
    if args.task_phone_policy == "separate":
        settings["PROTO_TASK_PHONE_POLICY"] = args.task_phone_policy
    if args.optional_retry_reminder:
        settings["PROTO_RETRY_REVIEW_VERSION"] = "retry_review_v3_optional"
    if args.optional_retry_reminder_v4:
        settings["PROTO_RETRY_REVIEW_VERSION"] = "retry_review_v4_optional"
    if args.hourly_intention_mode == "opportunity_v1":
        settings["PROTO_APP_ENTRY_PLAN_PROMPT_VERSION"] = RESIDENT_DECISION_PLAN_VERSION
        settings["PROTO_APP_ENTRY_PHONE_USE_NEEDS_VERSION"] = {
            None: DEFAULT_PHONE_USE_NEEDS_VERSION, "hybrid": PHONE_USE_NEEDS_V5,
            "counts": PHONE_USE_NEEDS_V3, "description": PHONE_USE_NEEDS_VERSION,
        }[args.free_hour_history]
    settings.update(AGENT_COUNT=str(args.agents), LLM_CONCURRENCY=str(args.llm_concurrency),
                    STAGE_DAYS=str(days),
                    PROTO_HOURLY_INTENTION_MODE=args.hourly_intention_mode,
                    PROTO_HOURLY_INTENTION_MAX_DEFER_HOURS=str(args.max_defer_hours))
    if args.paired_environment_seed is not None:
        settings["PROTO_PAIRED_ENVIRONMENT_SEED"] = str(args.paired_environment_seed)
    if args.scheduled_login:
        settings.update(PROTO_SCHEDULED_LOGIN_HOUR="9", PROTO_LLM_STRATEGY_PROMPT_FORMAT="field_rules_no_priors")
        if args.scheduled_login_scenario != "original":
            settings["PROTO_SCHEDULED_LOGIN_SCENARIO"] = args.scheduled_login_scenario
        if days == 7:
            settings["PROTO_LOGIN_DIFFICULTY_ARM"] = "standard"
    os.environ.update(settings)
    os.environ["PATH"] = str(Path(sys.executable).parent) + os.pathsep + os.environ.get("PATH", "")
    os.environ["PYTHONUNBUFFERED"] = "1"
    label = "scheduled_login" if args.scheduled_login else "social_memory"
    group = label + "_" + datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid4().hex[:6]
    parent = args.output_dir or DATA / "runs" / ("scheduled_login" if args.scheduled_login else "social_memory_7d")
    folder = parent / group
    if args.meter_http or args.clinic_prefix:
        os.environ["AGENTSOCIETY_LLM_HTTP_METER_DIR"] = str(folder / "provider-http")
    os.environ["PARALLEL_GROUP_NAME"] = group
    os.environ["PROTO_LLM_TRACE_DIR"] = str(folder / "trace")
    config = load_runtime_config()
    heldout = inputs.heldout if days == 7 or not args.scheduled_login else None
    required_files = [Path(settings["MAP_FILE_PATH"]), inputs.profiles, inputs.devices, inputs.reference,
                      Path(config.proto_task_occurrence_prior_path), EXAMPLE / "check_social_memory_run.py"]
    if args.hourly_intention_mode == "opportunity_v1":
        required_files.append(EXAMPLE / "check_hourly_intention_run.py")
    if args.scheduled_login:
        required_files.append(EXAMPLE / "check_scheduled_login.py")
    if heldout is not None:
        required_files.append(heldout)
    for required in required_files:
        if not required.is_file():
            parser.exit(2, f"缺少实验文件 {required}\n")
    if not os.access(DATA / "agentsociety-sim-oss", os.X_OK):
        parser.exit(2, "本地模拟器不存在或不能执行。\n")
    try:
        replay, _ = checked_replay(config)
        cohort = validate_bindings(replay, inputs.profiles, args.agents)
        input_hashes = {"profiles.json": file_sha256(inputs.profiles), "devices.csv": file_sha256(inputs.devices),
                        "replay.csv": file_sha256(inputs.reference)}
        if (replay.bundle_hash != input_hashes["replay.csv"][:16]
                or replay.device_mapping_hash != input_hashes["devices.csv"][:16]):
            raise ValueError("The replay inputs changed during preflight")
        if saved_design and (saved_design["profiles_sha256"] != input_hashes["profiles.json"]
                             or saved_runtime["proto_app_entry_replay_bundle_path"] != input_hashes["replay.csv"]
                             or saved_runtime["proto_app_entry_replay_device_path"] != input_hashes["devices.csv"]):
            raise ValueError("The selected profile, device or replay file differs from the day-3 checkpoint")
        if heldout is not None:
            check_heldout_clock(heldout, cohort, range(4, days + 1))
            input_hashes["heldout.csv"] = file_sha256(heldout)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.error(str(exc))
    print(f"已核对 {args.agents} 位居民与设备的绑定，共 {72 * args.agents} 个回放小时。"
          f"glm-4-flashx，1 个基线世界，配置 {args.agents} 位家庭帮助者，"
          f"{days} 个模拟日，模型并发上限 {args.llm_concurrency}。", flush=True)
    if heldout is not None:
        print(f"第 4 至 {days} 天的留出表已匹配 {(days - 3) * 24 * args.agents} 个设备时点，供运行后评分。", flush=True)
    print(f"小时决策模式 {config.proto_hourly_intention_mode}，延期窗口 {config.proto_hourly_intention_max_defer_hours} 小时。", flush=True)
    if args.hourly_intention_mode == "opportunity_v1":
        if args.goal_continuity == "persistent" and args.task_phone_policy == "separate":
            print(f"暂缓事项的重新呈现规则为 {config.proto_pending_review_policy}。", flush=True)
        print(f"自由时段的用机判断版本为 {config.proto_app_entry_phone_use_needs_version}。", flush=True)
        print(f"小时观察的证据格式为 {config.proto_hourly_evidence_mode}。", flush=True)
    if config.proto_paired_environment_seed is not None:
        print(f"策略与结果的配对环境抽样种子为 {config.proto_paired_environment_seed}。", flush=True)
    if args.clinic_prefix:
        print("第 3 天结束后立即保存并核验共同起点。", flush=True)
    elif args.scheduled_login:
        print(f"第 4 至 {days} 天每天从 09:00 起安排一次普通难度登录机会，求助和办理结果按模拟流程执行。", flush=True)
        if config.proto_scheduled_login_scenario != "original":
            print(SCHEDULED_LOGIN_SCENARIOS[config.proto_scheduled_login_scenario], flush=True)
    if args.check:
        with TemporaryDirectory() as temp:
            freeze_run_inputs(Path(temp), settings.copy(), cohort, heldout, input_hashes, args.history_shuffle_seed)
        if args.history_shuffle_seed is not None:
            print(f"已核对前三天的时段置乱对照，种子 {args.history_shuffle_seed}。")
        return
    key = ("local-reply-tape" if args.replay_branch_replies else
           os.environ.get("LLM_API_KEY") or os.environ.get("ZHIPUAI_API_KEY"))
    if not key or not key.strip() or key.strip() == "<YOUR-API-KEY>":
        if formal_mode == 'production' and not sys.stdin.isatty():
            parser.exit(2, '当前正式实验进程没有可用的智谱密钥，也没有可供隐藏输入的终端。\n')
        key = getpass("智谱 API Key（输入隐藏，回车开始实验）：").strip()
    if not key or key == "<YOUR-API-KEY>":
        parser.exit(2, "未输入有效密钥，实验未启动。\n")
    os.environ["LLM_API_KEY"] = key.strip()
    folder.mkdir(parents=True)
    original_reference_hash = replay.bundle_hash
    replay, original_reference, frozen_hashes = freeze_run_inputs(
        folder, settings, cohort, heldout, input_hashes, args.history_shuffle_seed)
    if heldout is not None:
        heldout = folder / "inputs/heldout.csv"
    os.environ.update(settings)
    config = load_runtime_config()
    print(f"本次结果目录：{folder}", flush=True)
    code_archive = folder / "experiment_source.zip"
    sources = [
        EXAMPLE / name for name in (
            "main.py", "world_runner.py", "persistence.py", "config_runtime.py",
            "analysis_parallel_worlds.py", "analysis_entry_calibration_comparison.py",
            "run_social_memory_week.py", "check_social_memory_run.py",
            "check_hourly_intention_run.py", "check_hourly_choice_evidence.py", "check_pending_reconsideration.py",
            "analysis_app_entry_validation.py", "experiment_cohort.py",
        )
    ]
    sources.extend((EXAMPLE / "proto").rglob("*.py"))
    if args.clinic_prefix:
        sources.extend(EXAMPLE / name for name in ("certify_clinic_prefix.py", "audit_week_provider.py"))
        if os.environ.get("FRICTION_FORMAL_PREFIX_MODE") in ("offline", "production"):
            sources.extend(EXAMPLE / name for name in ("formal_week_prefix.py", "formal_week_fixture.py",
                                                        "formal_week_intervention.py"))
    sources.extend(ROOT / "packages/agentsociety/agentsociety/llm" / name for name in ("llm.py", "http_meter.py"))
    if formal_mode or args.formal_budget_db:
        sources.append(ROOT / "packages/agentsociety/agentsociety/llm/formal_budget.py")
        sources.append(EXAMPLE / "formal_week_budget.py")
    if args.scheduled_login:
        sources.append(EXAMPLE / "check_scheduled_login.py")
    if args.hourly_intention_mode == "opportunity_v1":
        sources.extend(EXAMPLE / name for name in ("analysis_five_day_cohort.py", "score_weekly_behavior.py"))
    with ZipFile(code_archive, "w", compression=ZIP_DEFLATED) as archive:
        for path in sorted(sources):
            archive.write(path, path.relative_to(ROOT))
    snapshot = {
        "settings": settings, "runtime": asdict(config), "cohort": cohort, "input_sha256": frozen_hashes,
        **({"profile_persona_status_field": "personality"} if not args.resume_day3 else {}),
        "history_shuffle_seed": args.history_shuffle_seed, "original_reference_hash": original_reference_hash,
        "reference_hash": replay.bundle_hash, "device_mapping_hash": replay.device_mapping_hash,
        **({"evaluation_heldout_sha256": frozen_hashes["heldout.csv"]} if heldout is not None else {}),
        "profiles_sha256": frozen_hashes["profiles.json"],
        "task_priors_sha256": file_sha256(config.proto_task_occurrence_prior_path),
        "source_sha256": file_sha256(code_archive),
        **({'formal_provider_budget': {'database': str(budget.path), 'seed':budget.seed,
                                      'per_seed':budget.plan['per_seed'], 'campaign':budget.plan['campaign']}}
           if args.formal_budget_db else {}),
    }
    (folder / "resolved_config.json").write_text(json.dumps(snapshot, indent=2, ensure_ascii=False))
    os.environ["PROTO_RUN_SOURCE_SHA256"] = snapshot["source_sha256"]
    runner = [sys.executable, str(EXAMPLE / "world_runner.py"), "--group-id", group,
              "--seed-list", str(args.experiment_seed), "--world-batch", WORLD, "--analysis-dir", str(folder)]
    if args.clinic_prefix and os.environ.get("FRICTION_FORMAL_PREFIX_MODE") == "offline":
        runner.extend(("--script-path", str(EXAMPLE / "formal_week_fixture.py")))
    if not args.clinic_prefix:
        runner.append("--summarize")
    with (folder / "run.log").open("w") as log, subprocess.Popen(
        runner, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
    ) as run:
        for line in run.stdout:
            line = line.replace(key.strip(), "[redacted]")
            sys.stdout.write(line)
            log.write(line)
            log.flush()
        runner_status = run.wait()
    manifest_path = folder / f"exp_group_manifest_{group}.json"
    if not manifest_path.is_file():
        parser.exit(1, f"仿真未写出运行清单，请查看 {folder / 'run.log'}\n")
    if args.clinic_prefix:
        if runner_status:
            parser.exit(1, f"三天运行未完成，日志保存在 {folder / 'run.log'}\n")
        from certify_clinic_prefix import certify
        certificate = certify(folder, args.clinic_prefix, DATA / "sqlite.db")
        if any((folder / "provider-http").glob("worker-*.jsonl")):
            from audit_week_provider import audit
            cost = audit(folder, DATA / "sqlite.db")
            (folder / "prefix_provider_usage.json").write_text(json.dumps(cost, indent=2), encoding="utf-8")
            print(f"前三天共发送 {cost['http_sends']} 次 HTTP 请求，已获回执的成功请求使用 {cost['total_tokens']} tokens。", flush=True)
        print(f"已核验 {certificate['hours']} 个居民回放小时。"
              f"分支参数 --source-run {folder} --certificate-dir {args.clinic_prefix}", flush=True)
        return
    report = folder / "acceptance.json"
    check = subprocess.run([sys.executable, str(EXAMPLE / "check_social_memory_run.py"),
                            "--run-dir", str(folder), "--group-id", group, "--db", str(DATA / "sqlite.db"),
                            "--trace", str(folder / "trace"), "--output", str(report), "--expected-days", str(days),
                            "--expected-agents", str(args.agents)])
    evidence_status = 0
    if args.hourly_intention_mode == "opportunity_v1" and report.is_file() and json.loads(report.read_text()).get("run_complete"):
        evidence_status = subprocess.run([sys.executable, str(EXAMPLE / "analysis_five_day_cohort.py"),
                                          "--run-dir", str(folder), "--db", str(DATA / "sqlite.db"),
                                          *(["--heldout", str(heldout)] if heldout is not None else [])]).returncode
    if args.scheduled_login and args.hourly_intention_mode == "legacy":
        evidence_status = subprocess.run([sys.executable, str(EXAMPLE / "check_scheduled_login.py"),
                                          "--run-dir", str(folder), "--db", str(DATA / "sqlite.db")]).returncode
    rollout = folder / f"app_entry_rollout_hourly_{group}.csv"
    errors = folder / f"app_entry_rollout_errors_{group}.csv"
    if rollout.is_file() and heldout is not None and (not args.scheduled_login or args.hourly_intention_mode == "legacy"):
        from analysis_entry_calibration_comparison import compare, write_csv
        devices = [resident["device_id"] for resident in cohort]
        for day in range(4, days + 1):
            day_dir = folder / f"scores/day{day}"
            day_dir.mkdir(parents=True)
            summary, hourly = compare(original_reference, heldout,
                                      [("glm-4-flashx", rollout, errors if errors.is_file() else None)], devices, day,
                                      shuffle_seed=101 if args.history_shuffle_seed is None else args.history_shuffle_seed)
            write_csv(day_dir / "summary.csv", summary)
            write_csv(day_dir / "hourly.csv", hourly)
    print(f"实验验收与日志：{folder}", flush=True)
    if runner_status or check.returncode or evidence_status:
        sys.exit(1)


if __name__ == "__main__":
    main()
