"""Freeze prespecified development hours from a verified, repaired three-resident baseline."""
import argparse
import asyncio
import json
import os
from pathlib import Path

from frozen_login_value_world import SLOTS, _capture, _case, _configure, _file_hash, _read, _world
from proto.world_checkpoint import _digest, _write_new
from replay_repaired_reflections import verify_hourly_events


async def freeze(repair, certified, replay, output):
    proof = _read(certified.with_suffix(".certificate.json"))
    checkpoint = _read(certified)
    manifest = _read(repair / "manifest.json")
    control = Path(manifest["control"])
    source = _file_hash(replay / "experiment_source.zip")
    if not (proof["replay_group"] == replay.name and proof["source_sha256"] == source
            and proof["checkpoint_after"] == _digest(checkpoint["data"]) == checkpoint["sha256"]
            and manifest["tape_sha256"] == _file_hash(repair / "answers.jsonl")):
        raise ValueError("Checkpoint or model answers differ from the certified replay")
    # Add one hour before the first scheduled opportunity for each resident.
    cases = [_case(*slot) for slot in [*((i, 4, 6) for i in range(1, 4)), *SLOTS]]
    for case in cases:
        if case["hour"] == 6:
            case["opportunity_id"] = None
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    scratch = output / "control"
    _configure(control, scratch, source)
    os.environ.update(PROTO_RESUME_DAY3=str(certified), PROTO_BRANCH_REPLAY_REPLIES=str(repair / "answers.jsonl"))
    from proto.branch_replies import attach_branch_replies
    clocks = {(c["day"], c["hour"]): c["snapshot"] for c in cases}
    hashes = {}
    async with _world() as sim:
        tape = attach_branch_replies(sim)
        step = sim.step

        async def capture_before_step(*args, **kwargs):
            day, tick = sim.environment.get_datetime()
            name = clocks.get((day + 1, tick // 3600))
            if name:
                data = await _capture(sim)
                hashes[name] = _digest(data)
                _write_new(output / name, {"sha256": hashes[name], "data": data})
            return await step(*args, **kwargs)

        sim.step = capture_before_step
        await sim.run()
        tape.finish()
        if not tape.replay or tape.live or len(tape.used) != proof["model_exchanges"]:
            raise ValueError("Incomplete offline replay")
    verify_hourly_events(control / "trace", scratch / "trace")
    for case in cases:
        case["state_sha256"] = hashes[case["snapshot"]]
    # Native hour restoration needs the city and parent source identity from the repaired D3.
    _write_new(output / "manifest.json", {**manifest, "cases": cases})
    return cases


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("repair", "certified", "replay", "output"):
        cli.add_argument(name, type=Path)
    args = cli.parse_args()
    print(json.dumps(asyncio.run(freeze(*[p.resolve() for p in vars(args).values()])), indent=2))
