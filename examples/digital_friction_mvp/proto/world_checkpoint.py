"""Portable D3 boundary of the scheduled digital world with a logical clock and static city observations."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from copy import deepcopy
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile

from .agent_checkpoint import capture_agent, capture_worker_state, restore_agent, restore_worker_state
from .logical_clock import is_proto_logical_clock_enabled
from .runtime import SCHEDULED_LOGIN_SCENARIOS

FORMAT = "scheduled_digital_world_d3_v1"


def _digest(data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=True,
                                     allow_nan=False).encode()).hexdigest()


def _file_digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def checkpoint_runtime(settings):
    """Identify frozen inputs by bytes and preserve the legacy representation of the default login."""
    runtime = dict(settings)
    runtime.pop("parallel_group_name", None)
    if runtime.get("proto_scheduled_login_scenario") == "original":
        runtime.pop("proto_scheduled_login_scenario")
    if runtime.get("proto_task_phone_policy") == "combined":
        runtime.pop("proto_task_phone_policy")
    if runtime.get("proto_goal_continuity") == "single":
        runtime.pop("proto_goal_continuity")
    if runtime.get("proto_pending_review_policy") == "every_hour":
        runtime.pop("proto_pending_review_policy")
    if runtime.get("proto_hourly_confidence_contract") == "legacy_gate":
        runtime.pop("proto_hourly_confidence_contract")
    if runtime.get("proto_noticeboard_target_contract") == "legacy_exact":
        runtime.pop("proto_noticeboard_target_contract")
    for key in list(runtime):
        if key.endswith("_path") and runtime[key] and Path(runtime[key]).is_file():
            runtime[key] = _file_digest(runtime[key])
    return runtime


def _design():
    from config_runtime import load_runtime_config

    runtime = checkpoint_runtime(asdict(load_runtime_config()))
    settings = {k: os.environ[k] for k in (
        "AGENT_COUNT", "WORLD_NAME", "EXP_SEED", "STAGE_DAYS", "STAGE_MODE", "STAGE_SINGLE_NAME",
        "PROTO_LOGICAL_CLOCK_ENABLED", "ECONOMY_BLOCK_ENABLED", "EVENT_DECISION_INTERVAL_MINUTES",
        "LLM_MODEL", "EXPERIMENT_ENGINE",
    )}
    source = os.environ.get("PROTO_RUN_SOURCE_SHA256")
    if not source or settings["ECONOMY_BLOCK_ENABLED"] != "0" or settings["EXPERIMENT_ENGINE"] != "proto":
        raise ValueError("Only the archived, economy-disabled digital research configuration can resume")
    return dict(runtime=runtime, settings=settings, source_sha256=source,
                map_sha256=_file_digest(os.environ["MAP_FILE_PATH"]),
                profiles_sha256=_file_digest(os.environ["DIGITAL_FRICTION_PROFILES_PATH"]))


def _write_new(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", dir=path.parent, delete=False, encoding="utf-8") as tmp:
        try:
            json.dump(data, tmp, allow_nan=False, ensure_ascii=False, separators=(",", ":"))
            tmp.flush()
            os.fsync(tmp.fileno())
            os.link(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def continuation_changes(saved, current):
    """Allow a designated comparison or the prespecified phone-and-goal final validation."""
    if _digest(saved) == _digest(current):
        return {}
    adjusted = deepcopy(current)
    changes = {}
    for key, control, treatment in (
        ("proto_needs_sees_actionable_tasks", False, True),
        ("proto_retry_review_version", "retry_review_v2", "retry_review_v3_optional"),
        ("proto_retry_review_version", "retry_review_v2", "retry_review_v4_optional"),
    ):
        before = saved.get("runtime", {}).get(key)
        after = current.get("runtime", {}).get(key)
        if before == control and after == treatment:
            adjusted["runtime"][key] = before
            changes[key] = {"control": before, "treatment": after}
    scenario = "proto_scheduled_login_scenario"
    phone = "proto_task_phone_policy"
    if phone not in saved["runtime"] and current["runtime"].get(phone) == "separate":
        adjusted["runtime"].pop(phone)
        changes[phone] = {"control": "combined", "treatment": "separate"}
    goals = "proto_goal_continuity"
    review = "proto_pending_review_policy"
    old_review = saved["runtime"].get(review, "every_hour")
    new_review = current["runtime"].get(review, "every_hour")
    if {old_review, new_review} == {"every_hour", "event_v1"}:
        if review in saved["runtime"]:
            adjusted["runtime"][review] = old_review
        else:
            adjusted["runtime"].pop(review)
        changes[review] = {"control": old_review, "treatment": new_review}
    confidence = "proto_hourly_confidence_contract"
    if confidence not in saved["runtime"] and current["runtime"].get(confidence) == "annotate_v1":
        adjusted["runtime"].pop(confidence)
        changes[confidence] = {"control": "legacy_gate", "treatment": "annotate_v1"}
    if goals not in saved["runtime"] and current["runtime"].get(goals) == "persistent":
        adjusted["runtime"].pop(goals)
        changes[goals] = {"control": "single", "treatment": "persistent"}
    before = saved.get("runtime", {}).get(scenario, "original")
    after = current.get("runtime", {}).get(scenario, "original")
    if before != after and before in SCHEDULED_LOGIN_SCENARIOS and after in SCHEDULED_LOGIN_SCENARIOS:
        if scenario in saved["runtime"]:
            adjusted["runtime"][scenario] = before
        else:
            adjusted["runtime"].pop(scenario, None)
        changes[scenario] = {"control": before, "treatment": after}
    permitted = len(changes) == 1 or set(changes) in ({phone, goals}, {phone, goals, confidence})
    if not permitted or _digest(saved) != _digest(adjusted):
        raise ValueError("D3 checkpoint sources, inputs or decision settings changed beyond one designated treatment")
    return changes


def verify_replay_source(saved, current):
    """Allow a different source archive only for verification using the strict offline replay transport."""
    path = os.getenv("PROTO_VERIFY_REPLAY_SOURCE")
    if not path:
        return None
    if (not os.getenv("PROTO_BRANCH_REPLAY_REPLIES") or os.getenv("PROTO_BRANCH_RECORD_REPLIES")
            or os.getenv("PROTO_BRANCH_MATCH_REPLIES") or not os.getenv("PROTO_RESUME_DAY3")
            or os.getenv("PROTO_CAPTURE_DAY3")):
        raise ValueError("Source verification requires a restored strict replay with no live transport")
    parent_source = _file_digest(path)
    current_source = current["source_sha256"]
    if (parent_source != saved["source_sha256"] or parent_source == current_source
            or _digest({**current, "source_sha256": parent_source}) != _digest(saved)):
        raise ValueError("Cross-source replay requires the original archive and identical decision settings and inputs")
    return {"parent_source_sha256": parent_source, "replay_source_sha256": current_source}


def _actors(sim):
    actors = sim._id2agent
    roles = Counter(type(a).__name__ for a in actors.values())
    if (not is_proto_logical_clock_enabled(sim.environment)
            or set(roles) != {"DigitalHelplessnessAgent", "FamilyHelperAgent"}
            or roles["DigitalHelplessnessAgent"] != roles["FamilyHelperAgent"]
            or roles["DigitalHelplessnessAgent"] != int(os.environ["AGENT_COUNT"])):
        raise ValueError("Day-3 checkpoint requires logical-clock residents and their paired helpers only")
    return actors


def _freeze_city(sim, observations):
    # Native before_forward/update_motion reads this response every hour; the
    # logical clock never advances city motion. Both arms now read the *same*
    # physical observations. No native traffic/economic experiment is resumed.
    if set(observations) != {str(i) for i in sim._id2agent}:
        raise ValueError("Incomplete native city observations")
    if any(not isinstance(v.get("person", {}).get("motion"), dict) for v in observations.values()):
        raise ValueError("Missing native person motion")
    async def pinned_person(person_id):
        return deepcopy(observations[str(person_id)])
    sim.environment.get_person = pinned_person


def _engine_state(sim):
    env = sim.environment
    if sim._message_interceptor is not None:
        raise ValueError("Message interceptors are outside the digital fork protocol")
    return dict(tick=env._tick, steps=sim._total_steps, environment=deepcopy(env.environment),
                context=deepcopy(sim.context),
                aoi_messages=[[a, list(channels.items())] for a, channels in env._aoi_message.items()],
                pending=[m.model_dump(mode="json") for m in sim.messager._pending_messages],
                received=[m.model_dump(mode="json") for m in sim.messager._received_messages])


def _restore_engine(sim, saved):
    from agentsociety.message.messager import Message

    env = sim.environment
    env._tick, sim._total_steps = saved["tick"], saved["steps"]
    env.set_environment(deepcopy(saved["environment"]))
    env._aoi_message = {a: dict(channels) for a, channels in saved["aoi_messages"]}
    sim.context = deepcopy(saved["context"])
    sim.messager._pending_messages = [Message.model_validate(m) for m in saved["pending"]]
    sim.messager._received_messages = [Message.model_validate(m) for m in saved["received"]]


def _status_rows(db_path, table, n):
    # Only these three daily exports are reused for validation of the shared
    # prefix. Accumulated task evidence is preserved in the actors and flushed
    # to each branch's attempt table at stage settlement.
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        columns = [c[1] for c in db.execute(f"PRAGMA table_info({table})")]
        rows = db.execute(f"SELECT * FROM {table} ORDER BY day,t,agent_id").fetchall()
    days = Counter(row[columns.index("day")] for row in rows)
    if days != {1:n, 2:n, 3:n}:
        raise ValueError("Incomplete three-day prefix exports")
    return dict(columns=columns, rows=rows)


def _import_status_rows(db_path, table, history):
    with closing(sqlite3.connect(db_path)) as db, db:
        columns = [c[1] for c in db.execute(f"PRAGMA table_info({table})")]
        if history["columns"] != columns or db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]:
            raise ValueError("Target must have the same empty daily evidence table")
        db.executemany(f"INSERT INTO {table} VALUES ({','.join('?' for _ in columns)})", history["rows"])


async def capture_world(sim, path, rng, db_path, table, cursors):
    actors = _actors(sim)
    if sim.environment.get_datetime() != (3, 1) or sim._total_steps != 72:
        raise ValueError("Not the D3 end boundary before any generated hours")
    design = _design()
    records = [await capture_agent(a) for a in actors.values()]
    city = {str(i): await sim.environment.get_person(i) for i in actors}
    _freeze_city(sim, city)
    data = dict(version=FORMAT, scope="digital decisions, paired helpers, static native city observations; no economy",
                design=design, parent_exp=str(sim.exp_id), parent_group=os.environ["PARALLEL_GROUP_NAME"],
                actor_order=list(actors), actors=records, engine=_engine_state(sim), city=city,
                worker=capture_worker_state(), experiment_rng=rng.getstate(), cursors=cursors,
                prefix=_status_rows(db_path, table, len(records)//2))
    _write_new(path, dict(sha256=_digest(data), data=data))


async def restore_world(sim, path, rng, db_path, table):
    actors = _actors(sim)
    if sim.environment.get_datetime() != (0, 1) or sim._total_steps != 0:
        raise ValueError("Target must be a freshly initialized digital world")
    saved = json.loads(path.read_bytes())
    data = saved["data"]
    if data.get("version") != FORMAT or saved["sha256"] != _digest(data):
        raise ValueError("D3 checkpoint content, sources, inputs or decision settings changed")
    current = _design()
    verification = verify_replay_source(data["design"], current)
    if verification:
        from .branch_replies import BranchReplies
        tape = getattr(sim.llm.atext_request, "__self__", None)
        if (not isinstance(tape, BranchReplies) or not tape.replay or tape.match
                or tape.path.resolve() != Path(os.environ["PROTO_BRANCH_REPLAY_REPLIES"]).resolve()):
            raise ValueError("Cross-source restore requires the active strict offline replay transport")
    changes = {} if verification else continuation_changes(data["design"], current)
    if changes and os.getenv("PROTO_BRANCH_REPLAY_REPLIES"):
        raise ValueError("Strict unchanged replay cannot use a treatment")
    if data["actor_order"] != list(actors) or data["actor_order"] != [r["id"] for r in data["actors"]]:
        raise ValueError("Digital world agent scheduling order changed")
    if data["engine"]["steps"] != 72 or data["engine"]["tick"] != 3 * 86400 + 1:
        raise ValueError("Invalid prefix clock")
    for record in data["actors"]:
        await restore_agent(actors[record["id"]], record)
    _freeze_city(sim, data["city"])
    _restore_engine(sim, data["engine"])
    version, state, gaussian = data["experiment_rng"]
    rng.setstate((version, tuple(state), gaussian))
    restore_worker_state(data["worker"])
    if (sim.environment.get_datetime() != (3, 1)
            or _digest(_engine_state(sim)) != _digest(data["engine"])
            or _digest(capture_worker_state()) != _digest(data["worker"])
            or _digest(rng.getstate()) != _digest(data["experiment_rng"])
            or _digest([await capture_agent(a) for a in actors.values()]) != _digest(data["actors"])):
        raise ValueError("D3 digital-world state did not round-trip exactly")
    _import_status_rows(db_path, table, data["prefix"])
    result_dir = Path(os.environ["PROTO_LLM_TRACE_DIR"]).parent
    _write_new(result_dir / "branch_origin.json", dict(parent_exp=data["parent_exp"], parent_group=data["parent_group"],
               checkpoint_sha256=saved["sha256"], scope=data["scope"], restored=(3, 1),
               post_boundary_changes=changes, shared_replay_person_hours=72*len(actors)//2,
               **({"source_verification": verification} if verification else {})))
    return data["cursors"]
