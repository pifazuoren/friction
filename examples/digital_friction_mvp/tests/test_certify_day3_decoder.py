import json
import sqlite3
from copy import deepcopy
from uuid import uuid4
from zipfile import ZipFile

import pytest

from certify_day3_decoder import certify
from proto import world_checkpoint as world


def save(path, value):
    path.write_text(json.dumps(value))


def test_cross_source_gate_requires_unmodified_design_and_offline_replay(tmp_path, monkeypatch):
    path = tmp_path / "archive"
    path.write_bytes(b"old")
    base = {"source_sha256": world._file_digest(path), "runtime": {"pressure": 0.5}, "input_sha256": "original"}
    current = {**base, "source_sha256": "new"}
    assert world.verify_replay_source(base, current) is None
    monkeypatch.setenv("PROTO_VERIFY_REPLAY_SOURCE", str(path))
    with pytest.raises(ValueError, match="strict replay"):
        world.verify_replay_source(base, current)
    monkeypatch.setenv("PROTO_RESUME_DAY3", "checkpoint")
    monkeypatch.setenv("PROTO_BRANCH_REPLAY_REPLIES", "tape")
    verified = world.verify_replay_source(base, current)
    assert verified["parent_source_sha256"] == base["source_sha256"] and verified["replay_source_sha256"] == "new"
    for field, value in [("runtime", {"pressure": 0.9}), ("input_sha256", "different")]:
        with pytest.raises(ValueError, match="identical decision"):
            world.verify_replay_source(base, {**current, field: value})
    monkeypatch.setenv("PROTO_BRANCH_MATCH_REPLIES", "match")
    with pytest.raises(ValueError, match="strict replay"):
        world.verify_replay_source(base, current)
    monkeypatch.delenv("PROTO_BRANCH_MATCH_REPLIES")
    path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="original archive"):
        world.verify_replay_source(base, current)


def fixture(tmp_path):
    control, replay = (tmp_path / n for n in ("control", "replay"))
    db, checkpoint, tape = (tmp_path / n for n in ("states.sqlite", "day3.json", "tape.jsonl"))
    ids, hashes = {}, {}
    for folder in (control, replay):
        folder.mkdir()
        ids[folder] = str(uuid4())
        with ZipFile(folder / "experiment_source.zip", "w") as z:
            z.writestr("decoder.py", folder.name)
        hashes[folder] = world._file_digest(folder / "experiment_source.zip")
        with sqlite3.connect(db) as conn:
            table = "as_" + ids[folder].replace("-", "_") + "_mvp_status"
            conn.execute(f"CREATE TABLE {table}(agent_id INT, day INT, t INT, status_json TEXT)")
            conn.executemany(f"INSERT INTO {table} VALUES(?,?,1,?)",
                             [(i, d, json.dumps({"day": d})) for i in (1,2,3) for d in range(3, 8)])
        save(folder / f"exp_group_manifest_{folder.name}.json", [dict(status="ok", group_id=folder.name, exp_id=ids[folder])])
        save(folder / "acceptance.json", dict(run_complete=True, group_id=folder.name))
        trace = folder / "trace"
        trace.mkdir()
        with (trace / "hours.jsonl").open("w") as stream:
            for aid in (1, 2, 3):
                for day in range(3, 7):
                    for hour in range(24):
                        for module, kind in (("app_entry","entry"), ("hourly_intention","hourly_intention")):
                            row = dict(agent_id=aid, simulation_day=day, hour=hour, module=module,
                                       kind=kind, group_id=folder.name, choice="same")
                            stream.write(json.dumps(row) + "\n")
    data = dict(version=world.FORMAT, parent_group=control.name, parent_exp=ids[control],
                design={"source_sha256": hashes[control]}, actors=[{"habit":"h"}])
    save(checkpoint, dict(data=data, sha256=world._digest(data)))
    request = {"messages": [], "parameters": {}}
    fp = world._digest(request)
    row = dict(agent_id=1, day=3, tick=1, request=request, request_sha256=fp,
               key=world._digest([1,3,1.0,fp]), occurrence=1, reply="saved")
    footer = {"completed_requests":1, "records_sha256":world._digest([world._digest(row)])}
    tape.write_text(json.dumps(row) + "\n" + json.dumps(footer))
    save(replay / "branch_origin.json", dict(parent_group=control.name, parent_exp=ids[control],
         checkpoint_sha256=world._digest(data), restored=[3,1], shared_replay_person_hours=216, post_boundary_changes={},
         source_verification={"parent_source_sha256":hashes[control],"replay_source_sha256":hashes[replay]}))
    for folder in (control, replay):
        cfg = {"STAGE_DAYS":"7"}
        if folder == control:
            cfg.update(PROTO_CAPTURE_DAY3=str(checkpoint), PROTO_BRANCH_RECORD_REPLIES=str(tape))
        else:
            cfg.update(PROTO_RESUME_DAY3=str(checkpoint), PROTO_BRANCH_REPLAY_REPLIES=str(tape),
                       PROTO_VERIFY_REPLAY_SOURCE=str(control/"experiment_source.zip"))
        save(folder / "day4_model_replies.json", {"mode":"record" if folder == control else "replay",
             "records_sha256":footer["records_sha256"], "verified_model_exchanges":1})
        save(folder / "resolved_config.json", {"settings":cfg, "source_sha256":hashes[folder],
             "cohort":[{"agent_id":i} for i in (1,2,3)]})
    return control, replay, db, checkpoint


def test_certifies_only_after_comparing_every_hour_and_daily_state(tmp_path):
    control, replay, db, original = fixture(tmp_path)
    new, certificate = tmp_path / "new.json", tmp_path / "certificate.json"
    original_data = original.read_bytes()
    proof = certify(control, replay, db, new, certificate)
    assert proof["verified_comparison"]["matched_hours"] == 288 and proof["verified_comparison"]["matched_daily_status_rows"] == 15
    assert original.read_bytes() == original_data
    old = json.loads(original_data)
    migrated = json.loads(new.read_bytes())
    old["data"]["design"]["source_sha256"] = proof["new_source_sha256"]
    assert migrated["data"] == old["data"] and world._digest(migrated["data"]) == migrated["sha256"]
    with pytest.raises(FileExistsError):
        certify(control, replay, db, original, tmp_path / "alt_cert")
    f = replay / "trace/hours.jsonl"
    f.write_text(f.read_text().replace('"choice": "same"', '"choice": "changed"', 1))
    with pytest.raises(ValueError, match="differing trace"):
        certify(control, replay, db, tmp_path/"bad", tmp_path/"bad_cert")
    assert not (tmp_path / "bad").exists()
