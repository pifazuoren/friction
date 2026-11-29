import asyncio
import json
from types import SimpleNamespace

import pytest

from proto.branch_replies import attach_branch_replies
from proto.llm_trace import LLMRunInterrupted
from proto.world_checkpoint import _digest


def world(calls):
    async def provide(dialog, **kwargs):
        calls.append(dialog)
        return str(len(calls))
    llm = SimpleNamespace(atext_request=provide)
    agents = {}
    for aid in (1, 2):
        async def run(prompt, temperature=0.1):
            return await llm.atext_request([{"role": "user", "content": prompt}], temperature=temperature)
        agents[aid] = SimpleNamespace(id=aid, llm=llm, run=run)
    return SimpleNamespace(llm=llm, _id2agent=agents,
                           environment=SimpleNamespace(get_datetime=lambda: (3, 1)))


def test_empty_recording_only_finishes_on_the_designated_native_boundary(tmp_path, monkeypatch):
    path = tmp_path/'answers.jsonl'
    monkeypatch.setenv('PROTO_BRANCH_RECORD_REPLIES', str(path))
    monkeypatch.setenv('PARALLEL_GROUP_NAME', 'test-only')
    monkeypatch.setenv('PROTO_LLM_TRACE_DIR', str(tmp_path/'trace'))
    step = tmp_path/'day3.json'
    data = dict(engine=dict(steps=72, tick=259201),parent_group='test-only')
    step.write_text(json.dumps(dict(data=data,sha256=_digest(data))))
    sim = world([])
    tape = attach_branch_replies(sim)
    with pytest.raises(ValueError, match='No post-boundary'):
        tape.finish()
    monkeypatch.setenv('PARALLEL_GROUP_NAME', 'foreign')
    with pytest.raises(ValueError, match='Unverified'):
        tape.finish(prefix_checkpoint=step)
    monkeypatch.setenv('PARALLEL_GROUP_NAME', 'test-only')
    tape.finish(prefix_checkpoint=step)
    receipt = json.loads((tmp_path/'day4_model_replies.json').read_bytes())
    assert receipt['verified_model_exchanges'] == 0 and receipt['stopped_at_step'] == 72
    assert receipt['checkpoint_sha256'] == _digest(data)


def test_each_person_gets_their_own_reply_without_a_second_dispatch(tmp_path, monkeypatch):
    path = tmp_path / "branch.jsonl"
    calls = []
    monkeypatch.setenv("PROTO_BRANCH_RECORD_REPLIES", str(path))
    sim = world(calls)
    a = attach_branch_replies(sim)
    for person in (1, 2):
        asyncio.run(sim._id2agent[person].run("same"))
    a.finish()
    assert len(calls) == 2
    monkeypatch.delenv("PROTO_BRANCH_RECORD_REPLIES")
    monkeypatch.setenv("PROTO_BRANCH_REPLAY_REPLIES", str(path))
    sim = world(calls)
    b = attach_branch_replies(sim)
    assert [asyncio.run(sim._id2agent[i].run("same")) for i in (2, 1)] == ["2", "1"]
    b.finish()
    assert len(calls) == 2
    with pytest.raises(LLMRunInterrupted, match="Unmatched"):
        asyncio.run(sim._id2agent[1].run("different"))
    assert len(calls) == 2
    with pytest.raises(ValueError, match="Unmatched"):
        b.finish()
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    rows[0]["reply"] = "replacement"
    path.write_text("\n".join(map(json.dumps, rows)))
    with pytest.raises(ValueError, match="finalized recording"):
        attach_branch_replies(world(calls))


def test_match_reuses_only_equal_requests_in_the_same_actor_clock_and_occurrence(tmp_path, monkeypatch):
    path = tmp_path / "model.jsonl"
    calls = []
    monkeypatch.setenv("PROTO_BRANCH_RECORD_REPLIES", str(path))
    baseline = world(calls)
    tape = attach_branch_replies(baseline)
    for who, text in ((1, "original"), (1, "original"), (2, "unused")):
        asyncio.run(baseline._id2agent[who].run(text))
    tape.finish()
    original_recording = path.read_bytes()
    baseline_hash = json.loads(original_recording.splitlines()[-1])["records_sha256"]
    monkeypatch.setenv("PROTO_BRANCH_MATCH_REPLIES", str(path))
    with pytest.raises(ValueError, match="single branch"):
        attach_branch_replies(world(calls))
    monkeypatch.delenv("PROTO_BRANCH_RECORD_REPLIES")
    monkeypatch.setenv("PROTO_LLM_TRACE_DIR", str(tmp_path / "trace"))
    sim = world(calls)
    clock = [3, 1]
    sim.environment.get_datetime = lambda: tuple(clock)
    tape = attach_branch_replies(sim)
    person = sim._id2agent[1]
    assert asyncio.run(person.run("original")) == "1"
    assert asyncio.run(person.run("original", temperature=0.2)) == "4"
    assert asyncio.run(person.run("changed")) == "5"
    assert asyncio.run(person.run("original")) == "2"
    assert asyncio.run(person.run("original")) == "6"
    assert asyncio.run(sim._id2agent[2].run("original")) == "7"
    clock[0] = 4
    assert asyncio.run(person.run("original")) == "8"
    clock[:] = [3, 3601]
    assert asyncio.run(person.run("original")) == "9"
    async def unavailable(*args, **kwargs):
        raise OSError("offline")
    tape.original = unavailable
    with pytest.raises(OSError):
        asyncio.run(person.run("other"))
    tape.finish()
    assert path.read_bytes() == original_recording
    receipt = json.loads((tmp_path / "day4_model_replies.json").read_text())
    assert receipt["mode"] == "match" and receipt["baseline_records"] == 3
    assert (receipt["reused"], receipt["live"], receipt["errors"]) == (2, 7, 1)
    assert receipt["records_sha256"] == baseline_hash
    assert len(receipt["branch_exchanges_sha256"]) == 64
