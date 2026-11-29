"""Freeze real predecision hours from an exact replay and run a resident in a restored world."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import asynccontextmanager, nullcontext
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import zipfile

EXAMPLE = Path(__file__).resolve().parent
REPO = EXAMPLE.parent.parent
DEFAULT_STUDY = REPO / "agentsociety_data/runs/task_reminder_comparison/three_arms_7gw7fb85"
SLOTS = [(1, 4, 9), (2, 4, 9), (1, 4, 15), (2, 4, 15), (3, 4, 10), (3, 5, 19)]


def _read(path):
    return json.loads(Path(path).read_bytes())


def _file_hash(path):
    with Path(path).open("rb") as stream:
        import hashlib
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _configure(control, scratch, source_hash):
    settings = dict(_read(control / "resolved_config.json")["settings"])
    settings.setdefault("PROTO_NOTICEBOARD_TARGET_CONTRACT", "legacy_exact")
    for name in list(os.environ):
        if name.startswith(("PROTO_", "PARALLEL_")) or name.lower() in ("http_proxy", "https_proxy", "all_proxy"):
            del os.environ[name]
    for name in ("PROTO_BRANCH_RECORD_REPLIES", "PROTO_CAPTURE_DAY3"):
        settings.pop(name)
    os.environ.update(settings, PARALLEL_GROUP_NAME=scratch.name, EXP_NAME=scratch.name,
                      PROTO_RUN_SOURCE_SHA256=source_hash, PROTO_LLM_TRACE_DIR=str(scratch / "trace"),
                      LLM_API_KEY="offline-native-client", NO_PROXY="localhost,127.0.0.1")
    scratch.mkdir(mode=0o700, parents=True, exist_ok=True)


@asynccontextmanager
async def _world():
    import main
    import ray

    ray_already_initialized = ray.is_initialized()
    sim = main.AgentSociety.create(main.config)
    try:
        await sim.init()
        main.enable_proto_logical_clock(sim)
        yield sim
    finally:
        try:
            await sim.close()
        finally:
            # The native simulation closes the city and actors. The async SQLite
            # writer owns its own worker threads and must also be disposed.
            try:
                writer = getattr(sim, "_database_writer", None)
                if writer is not None:
                    await writer.close()
            finally:
                if not ray_already_initialized and ray.is_initialized():
                    ray.shutdown()


def _case(agent, day, hour):
    from proto.hourly_intention import opportunity_id_for_task

    # All six observations concern the D4 scheduled opportunity. Its stable ID
    # discards the within-day arrival tick, which is not a treatment variable.
    oid = opportunity_id_for_task(f"scheduled_login_account_login_verification_{agent}_3_540_32401")
    return dict(id=f"P{agent:02}-D{day}-{hour:02}", agent_id=agent, day=day, hour=hour, opportunity_id=oid,
                snapshot=f"world-D{day}-{hour:02}.json")


async def _capture(sim):
    import main
    from proto.agent_checkpoint import capture_agent, capture_worker_state
    from proto.world_checkpoint import _engine_state

    return dict(actors=[await capture_agent(a) for a in sim._id2agent.values()],
                engine=_engine_state(sim), worker=capture_worker_state(), experiment_rng=main.RNG.getstate())


async def build_freeze(study, output, slots=SLOTS):
    """Replay all archived D4–D7 requests offline. Capture before dispatch or actor actions."""
    control = Path((study / "control.path").read_text().strip())
    cfg = _read(control / "resolved_config.json")
    archive = control / "experiment_source.zip"
    if _file_hash(archive) != cfg["source_sha256"]:
        raise ValueError("Control code archive checksum differs from its run receipt")
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    sources = output / "control-source"
    with zipfile.ZipFile(archive) as zipped:
        for name in zipped.namelist():
            if Path(name).is_absolute() or ".." in Path(name).parts:
                raise ValueError("Unexpected source archive member")
        zipped.extractall(sources)
    sys.path.insert(0, str(sources / "examples/digital_friction_mvp"))
    scratch = output / "unchanged-replay"
    _configure(control, scratch, cfg["source_sha256"])
    checkpoint, tape_path = study / "day3.json", study / "answers.jsonl"
    os.environ.update(PROTO_RESUME_DAY3=str(checkpoint), PROTO_BRANCH_REPLAY_REPLIES=str(tape_path))

    import main
    from proto.branch_replies import attach_branch_replies
    from proto.world_checkpoint import _write_new, _digest

    if not Path(main.__file__).is_relative_to(sources):
        raise ValueError("Unchanged replay must run from the archived decision code in a fresh process")
    cases = [_case(*slot) for slot in slots]
    clocks = {(c["day"], c["hour"]): c["snapshot"] for c in cases}
    day3 = _read(checkpoint)
    if day3["sha256"] != _digest(day3["data"]):
        raise ValueError("Day-three checkpoint content changed")
    snapshots = {}
    async with _world() as sim:
        tape = attach_branch_replies(sim)
        step = sim.step
        async def checkpoint_before_dispatch(*args, **kwargs):
            day, tick = sim.environment.get_datetime()
            clock = (day + 1, tick // 3600)
            if clock in clocks:
                if (tick % 3600 != 1 or sim._total_steps != day * 24 + tick // 3600):
                    raise ValueError("Logical clock is not at the expected start of the hour")
                data = await _capture(sim)
                file = clocks[clock]
                snapshots[file] = _digest(data)
                _write_new(output / file, dict(data=data, sha256=snapshots[file]))
            return await step(*args, **kwargs)
        sim.step = checkpoint_before_dispatch
        await sim.run()
        tape.finish()
    if set(snapshots) != set(clocks.values()):
        raise ValueError("A requested frozen clock was not reached")
    for case in cases:
        case["state_sha256"] = snapshots[case["snapshot"]]
    _write_new(output / "manifest.json", dict(version=1, cases=cases, study=str(study),
               control=str(control), source_sha256=cfg["source_sha256"], checkpoint_sha256=day3["sha256"],
               replayed_model_exchanges=len(tape.used), tape_sha256=_file_hash(tape_path)))
    return cases


@asynccontextmanager
async def open_value_world(frozen_dir, scratch_dir, *, noticeboard_target_contract=None):
    """Initialize current production actors and native helper bindings exactly once."""
    frozen_dir, scratch_dir = Path(frozen_dir), Path(scratch_dir)
    manifest = _read(frozen_dir / "manifest.json")
    control = Path(manifest["control"])
    # Fingerprint the same source-file set as the historical archive in the local checkout.
    with zipfile.ZipFile(control / "experiment_source.zip") as archive:
        named_hashes = [(name, _file_hash(REPO / name)) for name in sorted(archive.namelist())]
    fingerprint = sha256(json.dumps(named_hashes, separators=(",", ":")).encode()).hexdigest()
    _configure(control, scratch_dir, fingerprint)
    if noticeboard_target_contract is not None:
        os.environ["PROTO_NOTICEBOARD_TARGET_CONTRACT"] = noticeboard_target_contract
    import main
    if Path(main.__file__).resolve() != EXAMPLE / "main.py":
        raise ValueError("Counterfactual probes must run with current production code")
    async with _world() as sim:
        await main.init_status(sim)
        await main.init_family_helper_mapping(sim)
        sim._login_probe_checkpoint = _read(Path(manifest["study"]) / "day3.json")
        from proto.world_checkpoint import _digest
        saved = sim._login_probe_checkpoint
        if saved["sha256"] != manifest["checkpoint_sha256"] or _digest(saved["data"]) != saved["sha256"]:
            raise ValueError("Invalid source checkpoint for the pinned native city")
        sim._login_probe_manifest = manifest
        yield sim


async def _restore_hour(sim, frozen_dir, case):
    import main
    from proto.agent_checkpoint import restore_agent, restore_worker_state
    from proto.world_checkpoint import _digest, _freeze_city, _restore_engine

    if case not in sim._login_probe_manifest["cases"]:
        raise ValueError("Case is absent from the frozen protocol")
    record = _read(frozen_dir / case["snapshot"])
    data = record["data"]
    if record["sha256"] != case["state_sha256"] or _digest(data) != record["sha256"]:
        raise ValueError("Frozen hour checksum mismatch")
    if [r["id"] for r in data["actors"]] != list(sim._id2agent):
        raise ValueError("Actor scheduling order changed")
    for row in data["actors"]:
        await restore_agent(sim._id2agent[row["id"]], row)
    _freeze_city(sim, sim._login_probe_checkpoint["data"]["city"])
    _restore_engine(sim, data["engine"])
    version, state, gaussian = data["experiment_rng"]
    main.RNG.setstate((version, tuple(state), gaussian))
    restore_worker_state(data["worker"])
    if (_digest(await _capture(sim)) != record["sha256"]
            or sim.environment.get_datetime() != (case["day"]-1, case["hour"]*3600+1)):
        raise ValueError("Restored state or clock differs from the predecision checkpoint")


async def _set_description(actor, case, text, *, location_information_source=None):
    from proto.hourly_intention import IntentionLedger
    oid = case["opportunity_id"]
    ledger = IntentionLedger(await actor.status.get("proto_goal_state_json", {}))
    offer = ledger.state["opportunities"].get(oid)
    if offer is None:
        if (case["day"], case["hour"]) != (4, 9) or ledger.goal:
            raise ValueError("Target offer unexpectedly absent")
        return  # Normal production publication at 09:00 will use the configured variant.
    if offer["source"] != "scheduled_login" or offer["task_family"] != "account_login_verification":
        raise ValueError("Value treatment is restricted to the designated scheduled login")
    if actor.id == 3 and (not ledger.goal or ledger.goal["opportunity_id"] != oid
                          or ledger.goal["next_review_at_sim_hour"] != (case["day"]-1)*24+case["hour"]):
        raise ValueError("The selected old goal is not due at this hour")
    offer["visible_description"] = offer["template"]["visible_description"] = text
    if location_information_source is not None:
        offer["location_information_source"] = offer["template"]["location_information_source"] = location_information_source
    if ledger.goal and ledger.goal["opportunity_id"] == oid:
        ledger.goal["visible_description"] = text
        if location_information_source is not None:
            ledger.goal["location_information_source"] = location_information_source
    await actor.status.update("proto_goal_state_json", ledger.state)
    return offer["template"]["task_id"]


async def run_value_case(sim, frozen_dir, case, scenario, transport, trace_dir, *, guidance_condition=None,
                         prepare_resident=None):
    """Run real resident.run()/forward() including downstream help and settlement, without writeback into the next probe."""
    from proto.activity_noticeboard import NOTICEBOARD_DESCRIPTIONS, NOTICEBOARD_SOURCE
    from proto.branch_replies import _identified
    from proto.runtime import SCHEDULED_LOGIN_SCENARIOS
    from proto.support.guidance import GuidanceOffer, assigned_guidance, guidance_description

    frozen_dir, trace_dir = Path(frozen_dir), Path(trace_dir)
    scenario = {"generic":"original", "low":"location_known", "high":"location_unknown"}.get(scenario, scenario)
    text = SCHEDULED_LOGIN_SCENARIOS[scenario]
    if guidance_condition is not None:
        if scenario != "location_unknown":
            raise ValueError("This guidance comparison uses the same unknown-location task in both arms")
        text = guidance_description(text, guidance_condition)
    await _restore_hour(sim, frozen_dir, case)
    actor = sim._id2agent[case["agent_id"]]
    if any(other.llm is not sim.llm for other in sim._id2agent.values()):
        raise ValueError("The resident and the family must share the measurement transport")
    sim.llm.atext_request = transport.atext_request
    if trace_dir.exists() and any(trace_dir.glob("*.jsonl")):
        raise FileExistsError("Each probe requires its own empty trace directory")
    trace_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    resident_context = await prepare_resident(actor, case) if prepare_resident else nullcontext()
    os.environ.update(PROTO_LLM_TRACE_DIR=str(trace_dir), PROTO_SCHEDULED_LOGIN_SCENARIO=scenario,
                      PROTO_NEEDS_SEES_ACTIONABLE_TASKS="true" if text else "false")
    source = NOTICEBOARD_SOURCE if scenario in NOTICEBOARD_DESCRIPTIONS else None
    task_id = await _set_description(actor, case, text, location_information_source=source) if text else None
    assignment = nullcontext()
    if guidance_condition is not None:
        from config_runtime import load_runtime_config
        from proto.agent import SUPPORT_HELPER_REGISTRY_ATTRIBUTE
        from proto.family_helper_agent import FamilyHelperAgent
        helper_id = await actor.status.get("family_helper_agent_id", -1)
        helper = getattr(actor, SUPPORT_HELPER_REGISTRY_ATTRIBUTE, {}).get(helper_id)
        if (not task_id or load_runtime_config().proto_support_ecology_mode != "family_helper_llm"
                or not isinstance(helper, FamilyHelperAgent) or helper is not sim._id2agent.get(helper_id)):
            raise ValueError("The frozen guidance offer requires an existing task and its registered family helper")
        assignment = assigned_guidance(GuidanceOffer(
            guidance_condition, actor.id, helper_id, task_id, case["day"]-1, case["hour"],
        ))
    await sim._message_dispatch()
    with resident_context, assignment:
        await _identified(actor.run, actor.id)()


def _events(trace_dir, case):
    from check_day3_unchanged_branch import EVENTS, LOG_METADATA
    result = []
    for f in sorted(trace_dir.glob("*.jsonl")):
        for line in f.open():
            row = json.loads(line)
            if (row.get("module"),row.get("kind")) not in EVENTS:
                continue
            if (row.get("agent_id"),row.get("simulation_day"),row.get("hour")) == (
                    case["agent_id"],case["day"]-1,case["hour"]):
                result.append({k:v for k,v in row.items() if k not in LOG_METADATA})
    if not any(row["kind"] == "hourly_intention" for row in result):
        raise ValueError("Missing final hourly intention")
    return result


async def check_unchanged(frozen_dir, scratch):
    from types import SimpleNamespace
    from proto.branch_replies import BranchReplies
    from proto.world_checkpoint import _write_new, _digest

    manifest = _read(frozen_dir / "manifest.json")
    tape_path = Path(manifest["study"]) / "answers.jsonl"
    if _file_hash(tape_path) != manifest["tape_sha256"]:
        raise ValueError("Unexpected control response recording")
    records = []
    async with open_value_world(frozen_dir, scratch) as sim:
        for case in manifest["cases"]:
            async def forbidden(*args, **kwargs):
                raise AssertionError("No live request during strict A/A")
            tape = BranchReplies(tape_path, replay=True, clock=sim.environment.get_datetime, original=forbidden)
            expected = {key for key,r in tape.saved.items() if (r["agent_id"],r["day"],r["tick"]) ==
                        (case["agent_id"],case["day"]-1,case["hour"]*3600+1)}
            trace = scratch / case["id"]
            await run_value_case(sim, frozen_dir, case, "original", SimpleNamespace(atext_request=tape.request), trace)
            if not expected or expected != tape.used or tape.live or tape.fault:
                raise ValueError(f'{case["id"]} did not replay exact resident requests at the original time')
            baseline = _events(Path(manifest["control"]) / "trace", case)
            replay = _events(trace, case)
            if baseline != replay:
                diffs = {k for a,b in zip(baseline,replay) for k in a.keys()|b.keys() if a.get(k)!=b.get(k)}
                raise ValueError(f'{case["id"]} execution changed: {len(baseline)} vs {len(replay)}, {sorted(diffs)}')
            records.append(dict(id=case["id"], state_sha256=case["state_sha256"], model_requests=len(tape.used),
                                matched_execution_events=len(replay), execution_sha256=_digest(replay)))
    result = dict(cases=records, provider_requests=0, full_control_replay=manifest["replayed_model_exchanges"])
    receipt = frozen_dir / "aa-verified.json"
    if receipt.exists():
        if _read(receipt) != result:
            raise ValueError("The repeated A/A check differs from the existing certificate")
    else:
        _write_new(receipt, result)
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=("freeze", "aa"))
    cli.add_argument("frozen_dir", type=Path)
    cli.add_argument("--study", type=Path, default=DEFAULT_STUDY)
    cli.add_argument("--scratch", type=Path)
    args = cli.parse_args()
    directory = args.frozen_dir.resolve()
    if args.action == "freeze":
        asyncio.run(build_freeze(args.study.resolve(), directory))
    else:
        print(json.dumps(asyncio.run(check_unchanged(directory, args.scratch or directory/"aa-run")), indent=2))
