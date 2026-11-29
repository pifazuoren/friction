import asyncio
from contextlib import asynccontextmanager, nullcontext
from copy import deepcopy
from pathlib import Path
import json
import os
import sys
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

import formal_week_intervention as protocol
import run_clinic_formation_worlds as native
import run_formal_week_worlds as study
from proto.branch_replies import _ACTOR
from proto.llm_trace import LLMRunInterrupted
from proto.state_schema import build_initial_proto_status
from proto.world_checkpoint import _digest


def test_rehearsal_and_production_cannot_share_a_prefix_provenance(tmp_path):
    source, cert = tmp_path / "native", tmp_path / "cert"
    source.mkdir()
    (cert / "psychology").mkdir(parents=True)
    (cert / "bindings.json").write_text("[]")
    hashes = {}
    for name in ("D1-initial.json", "D1-end.json", "D2-end.json", "D3-end.json"):
        path = cert / "psychology" / name
        path.write_text("[]")
        hashes[name] = study.digest(path)
    marker = dict(mode="offline", seed=101, group=source.name, checkpoint_sha256="checkpoint",
                  source_sha256="source", bindings_sha256=study.digest(cert / "bindings.json"),
                  initialization_and_daily_sha256=hashes, physical_http_attempts=0, provider_answered=0, total_tokens=0)
    design = dict(source_sha256="source", settings=dict(EXP_SEED="101", LLM_MODEL=study.MODEL),
                  runtime=dict(proto_hourly_confidence_contract="annotate_v1", proto_support_ecology_mode="family_helper_llm"))
    baseline, origin = dict(sha256="checkpoint", data=dict(design=design)), dict(seed=101, cohort=[{}]*27)
    path = cert / "prefix-provenance.json"
    study.write_json(path, marker)
    assert study.verified_provenance(source, cert, baseline, origin) == "offline_rehearsal"
    study.write_json(path, {**marker, "mode": "production"})
    with pytest.raises(LLMRunInterrupted, match="physical provider"):
        study.verified_provenance(source, cert, baseline, origin)
    study.write_json(path, marker)
    journal = source / "provider-http" / "worker-a.jsonl"
    journal.parent.mkdir()
    journal.write_text("{}\n")
    with pytest.raises(LLMRunInterrupted, match="Offline prefix"):
        study.verified_provenance(source, cert, baseline, origin)
    journal.unlink()
    (cert / "psychology" / "D2-end.json").write_text("[{}]")
    with pytest.raises(LLMRunInterrupted, match="psychology"):
        study.verified_provenance(source, cert, baseline, origin)


def test_fresh_native_simulators_have_distinct_sqlite_experiment_uuids(monkeypatch):
    from uuid import UUID, uuid4

    class Experiment(BaseModel):
        id: UUID

    class SimulatorConfig(BaseModel):
        exp: Experiment

    async def noop(*args):
        pass

    main = SimpleNamespace(config=SimulatorConfig(exp=Experiment(id=uuid4())),
                           init_status=noop, init_family_helper_mapping=noop)
    source_id = main.config.exp.id

    @asynccontextmanager
    async def open_native():
        yield SimpleNamespace(exp_id=main.config.exp.id)

    async def run():
        observations = []
        for _ in protocol.ARMS:
            async with study.new_native_world() as sim:
                observations.append(sim.exp_id)
        return observations

    monkeypatch.setitem(sys.modules, "main", main)
    monkeypatch.setattr(study, "_world", open_native)
    assert len(set(asyncio.run(run())) | {source_id}) == 4
    assert main.config.exp.id == source_id


def test_snapshot_keeps_domain_scores_and_different_control_measures():
    data = build_initial_proto_status(digital_experience=0.5, vision_limit=0.15, past_fraud_experience=0.45)

    async def get(field, default):
        return deepcopy(data.get(field, default))

    person = SimpleNamespace(id=1, status=SimpleNamespace(get=get))
    before, = asyncio.run(protocol.psychology([person]))
    assert before["task_domain_memory"] == data["task_domain_memory"]
    assert len({d["task_self_efficacy"] for d in before["task_domain_memory"].values()}) > 1
    assert before["last_plan_control"] is None and before["proto_task_appraisal"] == {}
    data["proto_app_entry_rollout_rows_json"] = [dict(talkingdata_day=7, hour=8, perceived_control=0.2)]
    data["proto_task_appraisal"] = dict(felt_control=67.5)
    preoffer, = asyncio.run(protocol.psychology([person]))
    assert preoffer["last_plan_control"] == dict(talkingdata_day=7, hour=8, perceived_control=0.2)
    assert preoffer["proto_task_appraisal"]["felt_control"] == 67.5
    assert preoffer["helpless_control_loss"] == data["helpless_control_loss"]
    assert preoffer["digital_emotion_state"] == before["digital_emotion_state"]
    data["task_domain_memory"].pop(next(iter(data["task_domain_memory"])))
    with pytest.raises(ValueError, match="Incomplete domain"):
        asyncio.run(protocol.psychology([person]))


def test_hourly_target_keeps_only_current_native_settlements():
    marker = {"payload_json": '{"strategy":"from-native-actor"}', "day": 3, "t": 32401.0}
    data = {
        "proto_stage_attempt_rows_json": json.dumps([{**marker, "day": 2}, marker, {**marker, "t": 36001.0}]),
        "proto_app_entry_rollout_error_rows_json": [dict(talkingdata_day=4, hour=9)],
    }

    async def get(name, default):
        return data.get(name, default)

    row, = asyncio.run(protocol.results([SimpleNamespace(id=9, status=SimpleNamespace(get=get))], 4, 9))
    assert row["id"] == 9 and row["attempts"] == [marker]
    assert row["rollout_errors"] == data["proto_app_entry_rollout_error_rows_json"]


def test_offline_fixture_reuses_identical_prompts_and_restarts_without_real_sends(tmp_path):
    empty_tape = tmp_path / "answers.jsonl"
    empty_tape.write_text(json.dumps(dict(completed_requests=0, records_sha256=_digest([]))) + "\n")
    actors = SimpleNamespace(_id2agent={}, environment=SimpleNamespace(get_datetime=lambda: (3, 32401)),
                             llm=SimpleNamespace())
    message = [dict(role="system", content="offline fixture"), dict(role="user", content="{}")]
    roots = [tmp_path / arm / "main" / "D4-09" for arm in protocol.ARMS]
    for _ in range(2):
        provider = study.OfflineWeekTransport(tmp_path, empty_tape)
        provider.attach(actors)
        for arm, root in zip(protocol.ARMS, roots, strict=True):
            with provider.lane(arm, 4, 9, "main", root):
                token = _ACTOR.set(1)
                try:
                    assert asyncio.run(actors.llm.atext_request(message)) == "{}"
                finally:
                    _ACTOR.reset(token)
        assert provider.summary() == dict(http_attempts=0, http_answered=0, total_tokens=0,
                                          offline_unique_replies=1, observed_exchanges=dict(offline_fixture=1, offline_shared=2))
    assert not (tmp_path / "transport" / "physical.jsonl").exists()


def test_continuous_branches_recover_after_uncommitted_day7_offer_and_verify_earlier_receipts(tmp_path, monkeypatch):
    ids = (2, 5)
    value = dict(steps=72, state="baseline", experienced=[])
    start = deepcopy(value)
    day3 = dict(data=dict(city={}, **start))
    active = {"arm": "", "fail": True}
    completed = {arm: [] for arm in protocol.ARMS}

    async def snap(sim):
        return deepcopy(value)

    async def restore(sim, data, city):
        value.update(deepcopy({k: data[k] for k in value}))
        return await snap(sim)

    async def noop(*args):
        pass

    async def psychology(actors):
        return [dict(agent_id=a.id, history=len(value["experienced"]), env=value["state"]) for a in actors]

    def environment(sim, arm, day):
        preset = protocol.ARMS[0] if day == 7 else arm
        value["state"] = preset
        return dict(applied_preset=preset)

    async def publish(actor, day, hour):
        fact = {"agent_id": actor.id, "day": day, "hour": hour, "environment": value["state"]}
        return dict(task_id=f"{day}-{actor.id}", offer={"day": day}, opportunity_id=f"{day}-{actor.id}",
                    task_template={"family": protocol.TASKS[day][0]}, friction_tier=1, ambient_support_tier=1,
                    mapped_helper_id=20+actor.id, family_help_notice=None, preexisting_active_goal=value["experienced"][-1], **fact)

    async def rows(actors, day, hour):
        return [dict(id=a.id) for a in actors]

    class Simulator:
        _id2agent = {i: SimpleNamespace(id=i) for i in ids}
        environment = SimpleNamespace(get_datetime=lambda: (value["steps"]//24, value["steps"]%24*3600+1))

        @property
        def exp_id(self):
            return "test-" + active["arm"]

        @property
        def _total_steps(self):
            return value["steps"]

        async def step(self, seconds):
            assert seconds == 3600
            step = value["steps"]
            assert os.environ["PROTO_TASK_PHONE_POLICY"] == ("combined" if step in protocol.OFFER_HOURS else "separate")
            trace = Path(os.environ["PROTO_LLM_TRACE_DIR"])
            (trace / "native.jsonl").write_text("{}\n")
            (trace.parent / "exchanges.jsonl").write_text("{}\n")
            if active["arm"] == protocol.ARMS[1] and step == 153 and active["fail"]:
                active["fail"] = False
                raise RuntimeError("simulated interruption")
            value["experienced"].append(value["state"])
            value["steps"] += 1
            completed[active["arm"]].append(step)

    monkeypatch.setitem(sys.modules, "main", SimpleNamespace(nudge_mobility_if_stuck=noop, log_step_status=noop))
    monkeypatch.setattr(native, "_capture", snap)
    monkeypatch.setattr(native, "restore", restore)
    monkeypatch.setenv("PROTO_TASK_PHONE_POLICY", "separate")
    configuration = SimpleNamespace(STEPS=protocol.STEPS, OFFER_HOURS=protocol.OFFER_HOURS, results=rows,
                                    apply_environment=environment, publish_booking=publish, psychology=psychology)
    tape = SimpleNamespace(requests=0, lane=lambda *args: nullcontext(), evidence_mode="offline_rehearsal")
    sim = Simulator()
    for arm in protocol.ARMS:
        active["arm"] = arm
        if arm == protocol.ARMS[1]:
            with pytest.raises(RuntimeError, match="simulated interruption"):
                asyncio.run(native.run_branch(sim, tmp_path, arm, day3, tape, ids, protocol=configuration))
            assert native.load_resume(tmp_path / arm / "resume.json.gz")["receipt"]["step"] == 152
        asyncio.run(native.run_branch(sim, tmp_path, arm, day3, tape, ids, protocol=configuration))
        assert completed[arm] == list(protocol.STEPS)
        assert value["experienced"] == [arm] * 72 + [protocol.ARMS[0]] * 24
        for day in protocol.DAYS:
            path = tmp_path / arm / "main"
            before = study._read(path / f"D{day}-00" / "psychology-before.json")[0]
            pre = study._read(path / f"D{day}-09" / "psychology-preoffer.json")[0]
            post = study._read(path / f"D{day}-23" / "psychology-after.json")[0]
            assert before["history"] == (day-4)*24
            assert (pre["history"], post["history"]) == (before["history"]+9, before["history"]+24)
    manifest = dict(cohort=[dict(agent_id=i, selected_rank=n, profile_id=i, device_id=str(i))
                            for n, i in enumerate(ids, 1)], day3_world_sha256=_digest(start), evidence_mode=tape.evidence_mode)
    assert len(study.verify_branches(tmp_path, manifest)["final_state_sha256"]) == 3
    (tmp_path / protocol.ARMS[0] / "main" / "D4-11" / "target.json").write_text("[]")
    with pytest.raises(LLMRunInterrupted, match="checksum differs"):
        study.verify_branches(tmp_path, manifest)
