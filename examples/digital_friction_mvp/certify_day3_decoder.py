"""Certify a copy of the common D3 checkpoint after a full, offline cross-source control replay."""
import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

from check_day3_unchanged_branch import compare
from proto.branch_replies import BranchReplies
from proto.world_checkpoint import FORMAT, _digest, _file_digest, _write_new


def require(test, message):
    if not test:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_bytes())


def sources(folder, expected):
    archive = folder / "experiment_source.zip"
    require(_file_digest(archive) == expected, "Unexpected source archive checksum")
    with ZipFile(archive) as zip_file:
        names = zip_file.namelist()
        require(names and len(set(names)) == len(names), "Empty or ambiguous source archive")
        return {name: hashlib.sha256(zip_file.read(name)).hexdigest() for name in names}


def certify(control, replay, database, output, certificate):
    require(output.resolve() != certificate.resolve(), "Use separate new paths for checkpoint and certificate")
    if any(p.exists() or p.is_symlink() for p in (output, certificate)):
        raise FileExistsError("The new checkpoint and certificate must not already exist")
    base = read(control / "resolved_config.json")
    new = read(replay / "resolved_config.json")
    settings = new["settings"]
    original_path = Path(base["settings"]["PROTO_CAPTURE_DAY3"])
    require(not any(settings.get(k) for k in ("PROTO_BRANCH_MATCH_REPLIES", "PROTO_BRANCH_RECORD_REPLIES", "PROTO_CAPTURE_DAY3"))
            and settings.get("PROTO_BRANCH_REPLAY_REPLIES") and settings.get("PROTO_VERIFY_REPLAY_SOURCE")
            and Path(settings["PROTO_RESUME_DAY3"]).resolve() == original_path.resolve()
            and Path(settings["PROTO_VERIFY_REPLAY_SOURCE"]).resolve() == (control / "experiment_source.zip").resolve(),
            "Expected strict replay of the parent checkpoint with its original source archive")
    old_source, new_source = base["source_sha256"], new["source_sha256"]
    require(old_source != new_source, "An unchanged source archive needs no new certification")
    old_members, new_members = sources(control, old_source), sources(replay, new_source)
    changed = sorted(k for k in old_members.keys() | new_members.keys() if old_members.get(k) != new_members.get(k))
    archive = read(original_path)
    data = archive["data"]
    old_digest = _digest(data)
    require(data["version"] == FORMAT and archive["sha256"] == old_digest
            and data["design"]["source_sha256"] == old_source, "The signed parent checkpoint is invalid")
    manifest, = read(control / f"exp_group_manifest_{control.name}.json")
    origin = read(replay / "branch_origin.json")
    require(data["parent_group"] == manifest["group_id"] == origin["parent_group"] == control.name
            and data["parent_exp"] == manifest["exp_id"] == origin["parent_exp"]
            and origin["checkpoint_sha256"] == old_digest and origin["restored"] == [3, 1]
            and origin["shared_replay_person_hours"] == 216 and origin["post_boundary_changes"] == {}
            and origin["source_verification"] == {"parent_source_sha256": old_source, "replay_source_sha256": new_source},
            "The replay did not restore the designated unchanged baseline")
    for folder in (control, replay):
        acceptance = read(folder / "acceptance.json")
        require(acceptance["group_id"] == folder.name and acceptance["run_complete"], "Incomplete seven-day run")
    tape = BranchReplies(base["settings"]["PROTO_BRANCH_RECORD_REPLIES"], replay=True, clock=None, original=None)
    footer_hash = _digest(sorted(_digest(r) for r in tape.saved.values()))
    for folder, role in ((control, "record"), (replay, "replay")):
        receipt = read(folder / "day4_model_replies.json")
        require(receipt["mode"] == role and receipt["records_sha256"] == footer_hash
                and receipt["verified_model_exchanges"] == len(tape.saved) > 0, "Incomplete or incorrect model tape receipt")

    # Includes all hourly routes, sampled actions, technical failures and exported SQLite states.
    comparison = compare(control, replay, database)
    require(comparison["residents"] == 3 and comparison["matched_hours"] == 288
            and comparison["event_counts"].get("app_entry/entry") == 288
            and comparison["matched_daily_status_rows"] == 15 and comparison["verified_model_exchanges"] == len(tape.saved),
            "Certification requires 288 matched hours, 15 identical daily states and all recorded replies")

    new_design = {**data["design"], "source_sha256": new_source}
    migrated = {**data, "design": new_design}
    rest = {**data, "design": {k: v for k, v in data["design"].items() if k != "source_sha256"}}
    decoded = {**migrated, "design": {k: v for k, v in new_design.items() if k != "source_sha256"}}
    state_digest = _digest(rest)
    require(_digest(decoded) == state_digest, "State changed beyond design.source_sha256")
    new_digest = _digest(migrated)
    evidence = dict(parent_group=control.name, strict_replay_group=replay.name,
                    old_checkpoint_sha256=old_digest, new_checkpoint_sha256=new_digest,
                    old_source_sha256=old_source, new_source_sha256=new_source,
                    old_source_members_sha256=_digest(old_members), new_source_members_sha256=_digest(new_members),
                    changed_source_files=changed, unchanged_checkpoint_contents_sha256=state_digest,
                    revised_field="design.source_sha256", model_tape_sha256=footer_hash,
                    verified_comparison=comparison)
    # Publish the private proof first. A reader can verify any newly visible checkpoint immediately.
    _write_new(certificate, evidence)
    try:
        _write_new(output, {"data": migrated, "sha256": new_digest})
    except OSError:
        certificate.unlink()
        raise
    return evidence


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("control", type=Path)
    cli.add_argument("strict_replay", type=Path)
    cli.add_argument("--database", type=Path, required=True)
    cli.add_argument("--output", type=Path, required=True, help="New private D3 checkpoint")
    cli.add_argument("--certificate", type=Path, required=True)
    args = cli.parse_args()
    result = certify(args.control, args.strict_replay, args.database, args.output, args.certificate)
    print(json.dumps(result, ensure_ascii=False, indent=2))
