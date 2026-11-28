"""Certify a repaired D3 checkpoint for a new revision after strict native control replay."""
import argparse
from copy import deepcopy
import json
from pathlib import Path

from certify_day3_decoder import read, require
from check_day3_unchanged_branch import read as read_branch, status_rows
from proto.world_checkpoint import _digest, _file_digest, _write_new


def certify(repair, replay, database, output):
    manifest = read(repair / "manifest.json")
    control = Path(manifest["control"])
    receipt = read(repair / "rebuild_receipt.json")
    original = read(repair / "day3.json")
    old_hash = _digest(original["data"])
    require(old_hash == original["sha256"] == receipt["derived_checkpoint_sha256"] == manifest["checkpoint_sha256"],
            "Repaired checkpoint differs from its reconstruction")
    base_config, old_tape, old_events = read_branch(control, "record")
    config, tape, events = read_branch(replay, "replay")
    base_source = _file_digest(control / "experiment_source.zip")
    repaired_source = _file_digest(repair / "experiment_source.zip")
    new_source = _file_digest(replay / "experiment_source.zip")
    require(base_source == base_config["source_sha256"] == receipt["original_control_source_sha256"] and
            repaired_source == manifest["source_sha256"] == original["data"]["design"]["source_sha256"] and
            new_source == config["source_sha256"], "Unpinned experiment source")
    require(_file_digest(repair / "answers.jsonl") == manifest["tape_sha256"] ==
            _file_digest(Path(base_config["settings"]["PROTO_BRANCH_RECORD_REPLIES"])), "Control answers differ")
    settings = config["settings"]
    for key, name in (("PROTO_RESUME_DAY3", "day3.json"), ("PROTO_BRANCH_REPLAY_REPLIES", "answers.jsonl"),
                      ("PROTO_VERIFY_REPLAY_SOURCE", "experiment_source.zip")):
        require(Path(settings[key]).resolve() == (repair / name).resolve(), f"Unexpected replay file for {key}")
    origin = read(replay / "branch_origin.json")
    require(origin["checkpoint_sha256"] == old_hash and origin["parent_group"] == control.name and
            origin["parent_exp"] == original["data"]["parent_exp"] and origin["restored"] == [3, 1] and
            origin["post_boundary_changes"] == {} and origin["source_verification"] == {
                "parent_source_sha256": repaired_source, "replay_source_sha256": new_source},
            "Replay did not restore the unchanged repaired state")
    require(all(read(p / "acceptance.json")["run_complete"] for p in (control, replay)),
            "Missing completed native control or replay")
    require(tape == old_tape and tape["verified_model_exchanges"] == receipt["model_exchanges"] and
            config["cohort"] == base_config["cohort"] and events == old_events, "Control requests or events differ")
    people = {r["agent_id"] for r in config["cohort"]}
    daily = status_rows(control, database, people)
    require(status_rows(replay, database, people) == daily, "Daily exported state changed")
    hours = sum(len(v) for k, v in events.items() if k[-2:] == ("hourly_intention", "hourly_intention"))
    require(len(people) == 3 and hours == 288 and len(daily) == 15, "Unexpected scope for this control")

    migrated = deepcopy(original["data"])
    migrated["design"]["source_sha256"] = new_source
    checksum = _digest(migrated)
    proof = dict(replay_group=replay.name, checkpoint_before=old_hash, checkpoint_after=checksum,
                 parent_source_sha256=repaired_source, source_sha256=new_source, matched_hours=hours,
                 matched_daily_statuses=len(daily), model_exchanges=tape["verified_model_exchanges"],
                 fresh_requests=0)
    certificate = output.with_suffix(".certificate.json")
    if certificate == output or output.exists() or output.is_symlink():
        raise FileExistsError(output)
    _write_new(certificate, proof)
    try:
        _write_new(output, dict(data=migrated, sha256=checksum))
    except OSError:
        certificate.unlink()
        raise
    return proof


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("repair", "replay", "database", "output"):
        cli.add_argument(name, type=Path)
    args = cli.parse_args()
    print(json.dumps(certify(args.repair, args.replay, args.database, args.output), indent=2))
