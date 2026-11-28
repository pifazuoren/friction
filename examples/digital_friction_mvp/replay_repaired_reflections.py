"""Rebuild the three-person control from the D3 boundary, using only exact recorded model responses."""
import argparse
import asyncio
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZipFile

from frozen_login_value_world import EXAMPLE, _capture, _configure, _file_hash, _read, _world


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def archive_replay_source(output, baseline):
    archive = output / "experiment_source.zip"
    with ZipFile(baseline / "experiment_source.zip") as reference:
        names = sorted({*reference.namelist(), Path(__file__).name})
    with ZipFile(archive, "x", compression=ZIP_DEFLATED) as bundle:
        for name in names:
            if Path(name).is_absolute() or ".." in Path(name).parts:
                raise ValueError("Invalid source member")
            bundle.write(EXAMPLE / name, name)
    return _file_hash(archive)


def verify_sources(archive, baseline):
    """Pin the actual probe code before rebuilding or opening a checkpoint."""
    design = _read(baseline / "design.json")
    reference = baseline / "experiment_source.zip"
    require(_file_hash(reference) == design["source_sha256"], "Parent probe source checksum differs")
    with ZipFile(archive) as new, ZipFile(reference) as old:
        require(all((EXAMPLE / k).read_bytes() == new.read(k) for k in new.namelist()),
                "The current experiment checkout differs from the reconstruction source")
        changes = sorted(k for k in old.namelist() if old.read(k) != new.read(k))
        require(set(changes) <= {"proto/llm_psychology.py", "proto/agent.py"},
                f"Unexpected changes to parent probe sources: {changes}")
    return changes


async def rebuild_d3(data):
    from proto.agent_checkpoint import _encode, _decode
    from proto.llm_psychology import maybe_generate_daily_reflection, reflection_for_decision

    for actor in data["actors"]:
        if actor["role"] != "DigitalHelplessnessAgent":
            continue
        status = actor["status"]
        get = lambda key: _decode(status[key])
        last = get("proto_last_reflection_day")
        events = get("event_log")
        original_history = get("proto_daily_reflection_history")
        require(last == 1 and all(e["source"] == "rule" for e in original_history),
                "Expected the original two rule-based reflection boundaries before D4")
        history = []
        latest = None
        for day in range(last + 1):
            updates, result = await maybe_generate_daily_reflection(
                llm=None, current_day=day + 1, last_reflection_day=day - 1, event_log=events,
                digital_emotion_state={}, task_domain_memory={}, help_effect_memory={}, reflection_history=history)
            if result is not None:
                latest = updates["proto_daily_reflection"]
                history = updates["proto_daily_reflection_history"]
        require([reflection_for_decision(r) for r in history] == original_history,
                "Parent D3 behavior-visible reflection changed; strict reply replay is inapplicable")
        if latest is not None:
            require(reflection_for_decision(latest) == get("proto_daily_reflection"),
                    "Parent D3 latest statement differs")
            status["proto_daily_reflection"] = _encode(latest)
            status["proto_daily_reflection_history"] = _encode(history)


def verify_original_snapshot(current, frozen, case, prefix):
    """Compare every field, allowing provenance and random IDs of post-boundary vector rows."""
    from proto.agent_checkpoint import _encode, _decode
    from proto.llm_psychology import reflection_for_decision
    from proto.world_checkpoint import _digest

    saved = _read(frozen / case["snapshot"])
    require(_digest(saved["data"]) == saved["sha256"] == case["state_sha256"],
            "Original hour checksum differs")
    projected = deepcopy(current)
    uuid_changes = 0
    for actor, original, initial in zip(projected["actors"], saved["data"]["actors"], prefix, strict=True):
        require(actor["id"] == original["id"] == initial["id"], "Actor order differs")
        # Stream entries do not reference these Qdrant UUIDs. The native store assigns
        # uuid4() at insertion. Compare slot order, deleted flags, payloads and vectors in full.
        offset = len(initial["stream_vectors"])
        for row, prior in zip(actor["stream_vectors"][offset:], original["stream_vectors"][offset:], strict=True):
            new_id, old_id = row["point"]["id"], prior["point"]["id"]
            if old_id != new_id:
                require(UUID(new_id).version == UUID(old_id).version == 4, "Unexpected vector point identifier")
                row["point"]["id"] = old_id
                uuid_changes += 1
        if actor["role"] != "DigitalHelplessnessAgent":
            continue
        status = actor["status"]
        if _decode(status["proto_daily_reflection"]):
            status["proto_daily_reflection"] = _encode(reflection_for_decision(_decode(status["proto_daily_reflection"])))
        history = _decode(status["proto_daily_reflection_history"])
        status["proto_daily_reflection_history"] = _encode([reflection_for_decision(r) for r in history])
    if _digest(projected) != saved["sha256"]:
        details = []
        for a, b in zip(projected["actors"], saved["data"]["actors"]):
            for key in a:
                if _digest(a[key]) != _digest(b[key]):
                    fields = [k for k in a[key] if k not in b[key] or _digest(a[key][k]) != _digest(b[key][k])] if isinstance(a[key], dict) else []
                    details.append((a["id"], key, fields))
        top = [k for k in projected if _digest(projected[k]) != _digest(saved["data"][k])]
        raise ValueError(f"{case['snapshot']}: changed fields {details}, world {top}")
    return uuid_changes


def verify_hourly_events(control_trace, replay_trace):
    from collections import Counter, defaultdict
    from check_day3_unchanged_branch import EVENTS, LOG_METADATA

    def load(folder):
        groups = defaultdict(list)
        for path in sorted(folder.glob("*.jsonl")):
            with path.open() as rows:
                for line in rows:
                    r = json.loads(line)
                    if r.get("simulation_day", -1) >= 3 and (r["module"], r["kind"]) in EVENTS:
                        groups[r["agent_id"], r["simulation_day"], r["hour"], r["module"], r["kind"]].append(
                            {k: v for k, v in r.items() if k not in LOG_METADATA})
        return groups

    expected, observed = load(control_trace), load(replay_trace)
    require(expected == observed, "A recorded hourly execution event differs")
    counts = Counter()
    for (_, _, _, _, kind), rows in observed.items():
        counts[kind] += len(rows)
    require(counts["hourly_intention"] == 3 * 96, "Incomplete four-day replay")
    return counts


async def rebuild(frozen, baseline, dest):
    from proto.world_checkpoint import _digest, _write_new

    manifest = _read(frozen / "manifest.json")
    control, study = Path(manifest["control"]), Path(manifest["study"])
    require(_file_hash(frozen / "manifest.json") == _read(baseline / "design.json")["frozen_manifest_sha256"]
            and _file_hash(control / "experiment_source.zip") == manifest["source_sha256"]
            and _file_hash(study / "answers.jsonl") == manifest["tape_sha256"], "Historical inputs changed")
    saved = _read(study / "day3.json")
    data = saved["data"]
    require(_digest(data) == saved["sha256"] == manifest["checkpoint_sha256"]
            and data["design"]["source_sha256"] == manifest["source_sha256"]
            and data["design"]["runtime"]["proto_llm_daily_reflection_enabled"] is False,
            "Unexpected D3 state, source code, or daily reflection mode")
    dest.mkdir(mode=0o700, parents=True, exist_ok=False)
    source_hash = archive_replay_source(dest, baseline)
    changes = verify_sources(dest / "experiment_source.zip", baseline)
    scratch = dest / "continuous"
    _configure(control, scratch, source_hash)
    os.environ.update(PROTO_RESUME_DAY3=str(dest / "day3.json"), PROTO_BRANCH_REPLAY_REPLIES=str(dest / "answers.jsonl"))
    import main
    from proto.branch_replies import attach_branch_replies
    from proto.world_checkpoint import _design

    current = _design()
    require(_digest(current) == _digest({**data["design"], "source_sha256": source_hash}),
            "Changed experimental configuration or input files at the D3 boundary")
    data["design"] = current
    await rebuild_d3(data)
    migrated_sha = _digest(data)
    _write_new(dest / "day3.json", {"data": data, "sha256": migrated_sha})
    shutil.copyfile(study / "answers.jsonl", dest / "answers.jsonl")
    clocks = {(c["day"], c["hour"]): c for c in manifest["cases"]}
    hashes = {}
    states = {}
    fresh_vector_ids = {}
    async with _world() as sim:
        tape = attach_branch_replies(sim)
        require(tape.replay and not tape.match, "Only exact offline replay is permitted")
        step = sim.step
        async def capture(*args, **kwargs):
            d, tick = sim.environment.get_datetime()
            clock = (d + 1, tick // 3600)
            if clock in clocks:
                case = clocks[clock]
                state = await _capture(sim)
                name = case["snapshot"]
                hashes[name] = _digest(state)
                _write_new(dest / name, {"data": state, "sha256": hashes[name]})
                fresh_vector_ids[name] = verify_original_snapshot(state, frozen, case, data["actors"])
            # The previous simulated day's reflection becomes available in its first forward().
            if tick // 3600 == 1:
                actors = [a for a in sim._id2agent.values() if type(a).__name__ == "DigitalHelplessnessAgent"]
                states[str(d)] = {
                    str(a.id): {k: await a.status.get(k) for k in
                                ("proto_daily_reflection", "proto_daily_reflection_history", "proto_last_reflection_day")}
                    for a in actors}
            return await step(*args, **kwargs)
        sim.step = capture
        await sim.run()
        tape.finish()
        require(len(tape.used) == manifest["replayed_model_exchanges"] and tape.live == 0,
                "Incomplete strict replay")
    require(set(states) == {"3", "4", "5", "6"} and len(hashes) == len(clocks), "Missing a capture")
    totals = verify_hourly_events(control / "trace", scratch / "trace")
    verify_sources(dest / "experiment_source.zip", baseline)
    _write_new(dest / "daily_actor_states.json", states)
    cases = [{**c, "state_sha256": hashes[c["snapshot"]]} for c in manifest["cases"]]
    _write_new(dest / "manifest.json", {**manifest, "cases": cases, "study": str(dest),
               "source_sha256": source_hash, "checkpoint_sha256": migrated_sha})
    result = dict(original_frozen_manifest_sha256=_file_hash(frozen / "manifest.json"),
                  original_checkpoint_sha256=saved["sha256"], derived_checkpoint_sha256=migrated_sha,
                  original_control_source_sha256=manifest["source_sha256"], source_sha256=source_hash,
                  changed_prior_probe_sources=changes, model_exchanges=len(tape.used), provider_requests=0,
                  matched_hourly_events=totals, full_state_checks=len(hashes), equivalent_new_stream_vector_ids=fresh_vector_ids, frozen_snapshots=hashes,
                  daily_actor_states_sha256=_file_hash(dest / "daily_actor_states.json"))
    _write_new(dest / "rebuild_receipt.json", result)
    return result


async def restore(frozen, baseline, dest):
    """Reload the portable derived hours and run the production forward() again."""
    from frozen_login_value_world import check_unchanged
    from proto.agent_checkpoint import _decode
    from proto.llm_psychology import reflection_for_decision
    from proto.world_checkpoint import _write_new
    manifest = _read(dest / "manifest.json")
    require(_file_hash(dest / "experiment_source.zip") == manifest["source_sha256"], "Repair program changed")
    verify_sources(dest / "experiment_source.zip", baseline)
    aa = await check_unchanged(dest, dest / "restore-verification")
    observations = []
    for c in manifest["cases"]:
        if c["agent_id"] != 3:
            continue
        a = next(a for a in _read(dest / c["snapshot"])["data"]["actors"] if a["id"] == 3)
        reflection = _decode(a["status"]["proto_daily_reflection"])
        projection = reflection_for_decision(reflection)
        trace = dest / "restore-verification" / c["id"]
        seen = []
        for file in trace.glob("*.jsonl"):
            with file.open() as lines:
                for line in lines:
                    row = json.loads(line)
                    if row.get("kind") != "request" or row.get("module") != "strategy":
                        continue
                    content = row["messages"][-1]["content"]
                    packet = json.loads(content[content.index("{"):])
                    require(packet["daily_reflection"] == projection, "Strategy input differs from rebuilt state")
                    seen.append(row["module"])
        require(seen == ["strategy"], "No verified strategy request for the frozen P03 hour")
        observations.append(dict(case=c["id"], previous_day=c["day"] - 1,
                                 stored_counts=reflection["event_counts"], strategy_received=projection))
    require(len(observations) == 2, "Missing one of the P03 states")
    result = dict(restored_validation=aa, resident_reads=observations)
    _write_new(dest / "restore_receipt.json", result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("rebuild", "restore"))
    parser.add_argument("frozen", type=Path, help="Original certified control freeze")
    parser.add_argument("baseline", type=Path, help="Parent narrative study with sealed source and frozen manifest digest")
    parser.add_argument("output", type=Path, help="New private directory for the derived run")
    args = parser.parse_args()
    action = rebuild if args.action == "rebuild" else restore
    print(json.dumps(asyncio.run(action(args.frozen.resolve(), args.baseline.resolve(), args.output.resolve())), indent=2))
