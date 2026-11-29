import asyncio
from copy import deepcopy
import json
import random
import sqlite3
from types import SimpleNamespace

import pytest

from proto import world_checkpoint as world


def test_allow_single_predefined_post_boundary_change_only():
    base = {"runtime": {"proto_needs_sees_actionable_tasks": False, "proto_retry_review_version": "retry_review_v2"},
            "source_sha256": "same", "settings": {"STAGE_DAYS": "7"}}
    assert world.continuation_changes(base, deepcopy(base)) == {}
    changed = deepcopy(base)
    changed["runtime"]["proto_needs_sees_actionable_tasks"] = True
    assert list(world.continuation_changes(base, changed)) == ["proto_needs_sees_actionable_tasks"]
    with pytest.raises(ValueError):
        world.continuation_changes(base, {**changed, "source_sha256": "different"})
    changed["runtime"]["proto_retry_review_version"] = "retry_review_v3_optional"
    with pytest.raises(ValueError):
        world.continuation_changes(base, changed)
    changed["runtime"]["proto_needs_sees_actionable_tasks"] = False
    assert list(world.continuation_changes(base, changed)) == ["proto_retry_review_version"]


def test_login_scenario_shares_legacy_default_checkpoint_and_branches_on_text_only(tmp_path):
    scenario = "proto_scheduled_login_scenario"
    asset = tmp_path / "device_data"
    asset.write_bytes(b"same observations")
    raw = {"device_path": str(asset), "parallel_group_name": "control", "proto_needs_sees_actionable_tasks": True}
    baseline = {"runtime": world.checkpoint_runtime(raw), "source_sha256": "same"}
    assert baseline["runtime"] == {"device_path": world._file_digest(asset), "proto_needs_sees_actionable_tasks": True}
    assert world.checkpoint_runtime({**raw, scenario: "original"}) == baseline["runtime"]
    known = {**baseline, "runtime": world.checkpoint_runtime({**raw, scenario: "location_known"})}
    unknown = {**baseline, "runtime": world.checkpoint_runtime({**raw, scenario: "location_unknown"})}
    assert world.continuation_changes(baseline, known) == {scenario: {"control": "original", "treatment": "location_known"}}
    assert world.continuation_changes(known, unknown) == {scenario: {"control": "location_known", "treatment": "location_unknown"}}
    for override in ({"device_path": "different"}, {"proto_needs_sees_actionable_tasks": False}, {scenario: "other"}):
        with pytest.raises(ValueError, match="one designated treatment"):
            world.continuation_changes(known, {**unknown, "runtime": {**unknown["runtime"], **override}})


class LogicalClock:
    def __init__(self, tick):
        self._tick = tick
        self._proto_logical_clock_enabled = True
        self.environment = {"day_cue": "Tuesday"}
        self._aoi_message = {2: {3: ["a pending notice"]}}

    def get_datetime(self):
        return divmod(self._tick, 86400)

    def set_environment(self, fields):
        self.environment = fields

    async def get_person(self, person_id):
        return {"person": {"id": person_id, "motion": {"position": "original"}}}


def fake_engine(tick):
    residents = {i: type(role, (), {})() for i, role in enumerate(("DigitalHelplessnessAgent", "FamilyHelperAgent"), 1)}
    for i, actor in residents.items():
        actor.id = i
        actor.status = ["earlier successful help"] if tick > 1 else []
    return SimpleNamespace(_id2agent=residents, environment=LogicalClock(tick),
        _message_interceptor=None, messager=SimpleNamespace(_pending_messages=[], _received_messages=[]),
        context={"pending": "check tomorrow"}, _total_steps=72 if tick > 1 else 0, exp_id="exp1")


def test_boundary_equality_fresh_world_and_corrupt_archive(tmp_path, monkeypatch):
    import sys
    # Message conversion is exercised by AgentSociety. Other legacy tests in this
    # example patch its package modules; an empty mailbox needs no message class.
    module = SimpleNamespace(Message=object)
    monkeypatch.setitem(sys.modules, "agentsociety.message.messager", module)
    monkeypatch.setenv("AGENT_COUNT", "1")
    monkeypatch.setenv("PARALLEL_GROUP_NAME", "capture")
    monkeypatch.setenv("PROTO_LLM_TRACE_DIR", str(tmp_path / "trace"))
    monkeypatch.setattr(world, "_design", lambda: {"replay_days": (1, 2, 3)})
    async def capture(actor):
        return {"id": actor.id, "status": deepcopy(actor.status)}
    async def restore(actor, record):
        actor.status = deepcopy(record["status"])
    monkeypatch.setattr(world, "capture_agent", capture)
    monkeypatch.setattr(world, "restore_agent", restore)
    monkeypatch.setattr(world, "capture_worker_state", lambda: {"test": "rng"})
    monkeypatch.setattr(world, "restore_worker_state", lambda _record: None)
    group_db = tmp_path / "sqlite.db"
    with sqlite3.connect(group_db) as db:
        db.execute("CREATE TABLE capture(agent_id,day,t)")
        db.executemany("INSERT INTO capture VALUES (1,?,1)", [(1,), (2,), (3,)])
        db.execute("CREATE TABLE resume(agent_id,day,t)")
    file = tmp_path / "d3.json"
    a, b = fake_engine(259201), fake_engine(1)
    original_rng, restored_rng = random.Random(198), random.Random(222)
    async def exercise():
        await world.capture_world(a, file, original_rng, group_db, "capture", dict(survey=[0,1,1], interview=None))
        with pytest.raises(FileExistsError):
            await world.capture_world(a, file, original_rng, group_db, "capture", {})
        returned = await world.restore_world(b, file, restored_rng, group_db, "resume")
        assert returned["survey"] == [0, 1, 1]
        assert b.environment.get_datetime() == (3, 1) and b._total_steps == 72
        assert b.environment._aoi_message == a.environment._aoi_message
        assert b._id2agent[1].status == ["earlier successful help"]
        assert original_rng.random() == restored_rng.random()
        (await b.environment.get_person(1))["person"]["motion"].clear()
        assert await a.environment.get_person(1) == await b.environment.get_person(1)
        assert (tmp_path / "branch_origin.json").is_file()
        with sqlite3.connect(group_db) as db:
            assert db.execute("SELECT * FROM resume EXCEPT SELECT * FROM capture").fetchall() == []
            assert db.execute("SELECT count(*) FROM resume").fetchone() == (3,)
        saved = json.loads(file.read_bytes())
        saved["data"]["engine"]["tick"] += 3600
        file.write_text(json.dumps(saved))
        with pytest.raises(ValueError, match="changed"):
            await world.restore_world(fake_engine(1), file, restored_rng, group_db, "resume")
    asyncio.run(exercise())


def test_separate_phone_can_branch_from_historical_joint_menu():
    field = "proto_task_phone_policy"
    original = {"runtime": {}, "source_sha256": "same"}
    assert world.checkpoint_runtime({field: "combined"}) == original["runtime"]
    treatment = {**original, "runtime": {field: "separate"}}
    assert world.continuation_changes(original, treatment) == {field: {"control": "combined", "treatment": "separate"}}
    with pytest.raises(ValueError):
        world.continuation_changes(original, {**treatment, "runtime": {field: "separate", "unrelated": True}})


def test_final_combination_preserves_all_other_checkpoint_controls():
    base = {"runtime": world.checkpoint_runtime({"proto_goal_continuity": "single"}), "source_sha256": "same"}
    assert base["runtime"] == {}
    treatment = {"proto_task_phone_policy": "separate", "proto_goal_continuity": "persistent"}
    assert set(world.continuation_changes(base, {**base, "runtime": treatment})) == set(treatment)
    for other in ({"difficulty": 2}, {"proto_scheduled_login_scenario": "location_known"}):
        with pytest.raises(ValueError):
            world.continuation_changes(base, {**base, "runtime": {**treatment, **other}})


def test_confidence_contract_on_shared_or_final_prefix_keeps_other_inputs_identical():
    key = "proto_hourly_confidence_contract"
    base = {"runtime": world.checkpoint_runtime({key: "legacy_gate"}), "source_sha256": "same"}
    assert base["runtime"] == {}
    final = {"proto_task_phone_policy": "separate", "proto_goal_continuity": "persistent"}
    annotated = {**base, "runtime": {**final, key: "annotate_v1"}}
    assert set(world.continuation_changes(base, annotated)) == set(annotated["runtime"])
    assert set(world.continuation_changes({**base, "runtime": final}, annotated)) == {key}
    for bad in ({**annotated, "source_sha256": "different"},
                {**annotated, "runtime": {**annotated["runtime"], "difficulty": 3}}):
        with pytest.raises(ValueError):
            world.continuation_changes(base, bad)


def test_pending_policy_defaults_for_new_week_and_for_existing_checkpoint(tmp_path):
    from argparse import Namespace
    from run_social_memory_week import pending_review_policy

    args = Namespace(pending_review_policy=None, resume_day3=None, goal_continuity="persistent", task_phone_policy="separate")
    assert pending_review_policy(args) == "event_v1"
    for mode, phone in [("single", "separate"), ("persistent", "combined")]:
        assert pending_review_policy(Namespace(**{**vars(args), "goal_continuity": mode, "task_phone_policy": phone})) == "every_hour"
    args.resume_day3 = tmp_path / "day3.json"
    key = "proto_pending_review_policy"
    old = {"runtime": {"proto_goal_continuity": "persistent", "proto_task_phone_policy": "separate"}}
    new = {"runtime": {**old["runtime"], key: "event_v1"}}
    assert world.checkpoint_runtime({**old["runtime"], key: "every_hour"}) == old["runtime"]
    for saved, value in ((old, "every_hour"), (new, "event_v1")):
        args.resume_day3.write_text(json.dumps({"data": {"design": saved}}))
        assert pending_review_policy(args) == value
    args.pending_review_policy = "every_hour"
    assert pending_review_policy(args) == "every_hour"
    for baseline, variant, before, after in ((old, new, "every_hour", "event_v1"), (new, old, "event_v1", "every_hour")):
        assert world.continuation_changes(baseline, variant) == {key: {"control": before, "treatment": after}}
        with pytest.raises(ValueError):
            world.continuation_changes(baseline, {"runtime": {**variant["runtime"], "difficulty": 2}})


def test_noticeboard_contract_is_frozen_and_legacy_checkpoint_is_stable():
    key = "proto_noticeboard_target_contract"
    legacy = {"runtime": {}}
    current = {"runtime": world.checkpoint_runtime({key: "menu_target_v1"})}
    assert current["runtime"] == {key: "menu_target_v1"}
    assert world.checkpoint_runtime({key: "legacy_exact"}) == legacy["runtime"]
    with pytest.raises(ValueError, match="decision settings changed"):
        world.continuation_changes(legacy, current)
