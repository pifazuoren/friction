import json
from hashlib import sha256

import pytest

from analysis_task_reminder_branches import ARMS, DAYS, canonical_digest, summarize_resident, verify_sources


def request(module, body):
    return {"module": module, "kind": "request", "phase": "initial",
            "messages": [{"role": "user", "content": json.dumps(body)}]}


def test_opt_out_verified_from_reply_and_later_new_task_counted():
    hours = {}
    for day in DAYS:
        for hour in range(24):
            rows = []
            action = "no_app"
            oid = None
            offered = []
            slot = (day - 1) * 24 + hour
            if day in (4, 5) and hour == 9:
                oid = f"offer-{day}"
                rows.append({"module": "hourly_intention", "kind": "opportunity_published",
                             "opportunity_id": oid, "source": "scheduled_login"})
                action = "engage_goal"
                offered = [{"opportunity_id": oid, "visible_description": "Login."}]
            observation = {"monotonic_sim_hour": slot, "available_opportunities": offered, "current_intention": None}
            rows.extend([request("app_needs", {"inputs": {}}),
                         request("app_plan", {"inputs": observation, "actions": ["engage_goal@o1@open:test"] if oid else ["no_app"],
                                              "targets": {"o1": oid} if oid else {}})])
            rows.append({"module": "hourly_intention", "kind": "hourly_intention", "status": "accepted",
                         "executed_choice": action, "technical_failure": False, "task_started": bool(oid),
                         "opportunity_id": oid, "task_id": oid})
            if oid:
                first = day == 4
                review = {"status": "no_reminder" if first else "not_needed", "next_review_at_sim_hour": None}
                common = {"episode_id": f"{oid}-episode", "opportunity_id": oid, "task_id": oid, "retry_review": review}
                outcome = "avoid_without_attempt" if first else "success_self"
                rows.append({**common, "module": "hourly_intention", "kind": "goal_outcome", "outcome_type": outcome,
                             "goal_state_after": {"status": "no_reminder" if first else "completed"}, "operation_started": not first})
                rows.append({**common, "module": "task", "kind": "decision", "outcome": outcome, "status": "completed"})
                if first:
                    rows.extend([{"module": "retry_review", "kind": "response", "call_id": "r1", "raw": '{"reminder":"none"}'},
                                 {"module": "retry_review", "kind": "parse", "call_id": "r1", "parsed": {"reminder":"none"}, "status":"ok"}])
            hours[day, hour] = rows
    person, signature = summarize_resident(hours, False)
    assert len(signature) == person["valid"] == 96
    first, second = person["tasks"]
    assert first["starts"] == 0 and second["starts"] == 1 and first["opt_out_slot"] == 81
    assert first["later_first_entries"] == [{"opportunity_id": "offer-5", "first_entry_slot": 105,
                                             "published_after_opt_out": True}]
    next(r for r in hours[4, 9] if r["kind"] == "response")["raw"] = '{"review_day":4,"review_hour":10}'
    with pytest.raises(ValueError, match="Unverified opted-out"):
        summarize_resident(hours, False)


def test_branches_require_correct_checkpoint_treatment_and_tape(tmp_path):
    def put(path, value):
        path.write_text(json.dumps(value))
    folders = {role: tmp_path / role for role in ("control", *ARMS)}
    for folder in folders.values():
        folder.mkdir()
    checkpoint = tmp_path / "day3.json"
    tape = tmp_path / "model.jsonl"
    data = {"parent_group": "control", "parent_exp": "experiment-1"}
    digest = canonical_digest(data)
    put(checkpoint, {"data": data, "sha256": digest})
    row = {"request": {"messages": []}, "reply": "response"}
    tape_hash = canonical_digest([canonical_digest(row)])
    tape.write_text(json.dumps(row) + "\n" + json.dumps({"completed_requests": 1, "records_sha256": tape_hash}))
    common = {"cohort": [{}, {}, {}], "source_sha256": sha256(b"source").hexdigest(), "reference_hash": "history",
              "evaluation_heldout_sha256": "heldout", "profiles_sha256": "profiles", "device_mapping_hash": "map",
              "task_priors_sha256": "priors"}
    pre = {"proto_needs_sees_actionable_tasks": False, "proto_retry_review_version": "retry_review_v2"}
    for role, folder in folders.items():
        (folder / "experiment_source.zip").write_bytes(b"source")
        settings = {"STAGE_DAYS": "7", "PROTO_CAPTURE_DAY3": str(checkpoint), "PROTO_RESUME_DAY3": str(checkpoint),
                    "PROTO_BRANCH_MATCH_REPLIES": str(tape), "PROTO_BRANCH_RECORD_REPLIES": str(tape)}
        runtime = dict(pre)
        if role == "control":
            put(folder / "exp_group_manifest_control.json", [dict(exp_id="experiment-1", group_id="control", status="ok")])
            receipt = {"mode": "record", "verified_model_exchanges": 1}
        else:
            treatment = ARMS[role]
            runtime.update({k: v["treatment"] for k,v in treatment.items()})
            put(folder / "branch_origin.json", {**data, "restored": [3, 1], "checkpoint_sha256": digest,
                "post_boundary_changes": treatment, "shared_replay_person_hours": 216})
            receipt = {"mode": "match", "baseline_records": 1, "reused": 1, "live": 0, "errors": 0,
                       "branch_exchanges_sha256": tape_hash}
        put(folder / "day4_model_replies.json", {**receipt, "records_sha256": tape_hash})
        put(folder / "resolved_config.json", {**common, "runtime": runtime, "settings": settings})
    assert verify_sources(folders)[0]["checkpoint_sha256"] == digest
    origin = folders["needs"] / "branch_origin.json"
    put(origin, {**json.loads(origin.read_bytes()), "post_boundary_changes": ARMS["reminder"]})
    with pytest.raises(ValueError, match="does not match"):
        verify_sources(folders)


def test_repaired_arm_rechecks_offline_control_state_and_source(tmp_path):
    from analysis_task_reminder_branches import verify_repaired_checkpoint
    from certify_day3_decoder import certify
    from test_certify_day3_decoder import fixture

    control, replay, db, original = fixture(tmp_path)
    updated = tmp_path / "new_checkpoint"
    cert = tmp_path / "decoder_certificate"
    proof = certify(control, replay, db, updated, cert)
    folder = tmp_path / "repaired"
    folder.mkdir()
    (folder / "resolved_config.json").write_text(json.dumps({
        "source_sha256": proof["new_source_sha256"], "settings":{"PROTO_RESUME_DAY3":str(updated)}}))
    assert verify_repaired_checkpoint(control, folder, cert, db) == proof
    bad = tmp_path / "wrong_cert"
    bad.write_text(json.dumps({**proof, "old_checkpoint_sha256": "wrong"}))
    with pytest.raises(ValueError, match="certificate differs"):
        verify_repaired_checkpoint(control, folder, bad, db)
    updated.write_bytes(original.read_bytes())
    with pytest.raises(ValueError, match="different checkpoint"):
        verify_repaired_checkpoint(control, folder, cert, db)
