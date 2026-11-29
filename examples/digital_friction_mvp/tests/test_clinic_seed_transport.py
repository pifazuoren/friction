import asyncio
import json

import pytest

from clinic_seed_transport import MODEL, PROTECTED, SeedTransport
from proto.llm_trace import LLMQueryTrace, LLMRunInterrupted
from run_frozen_phone_policy import BudgetJournal
from run_habit_execution_probe import digest, write_json
from run_login_value_pairs import fingerprint


def dialog(text):
    return [{"role": "user", "content": text}]


def source_trial(base, *, repair=False):
    root = base / "source"
    (root / "trace").mkdir(parents=True)
    stages = [(module, "initial", module) for module in PROTECTED]
    if repair:
        stages.insert(2, ("app_plan", "repair", "restate plan"))
    stages.append(("retry_review", "initial", "retry?"))
    calls = []
    traces = []
    for i, (module, phase, prompt) in enumerate(stages):
        request = dict(messages=dialog(prompt), parameters={"temperature": 0.8, "top_p": 0.7})
        raw = f"source answer {i}"
        calls.append(dict(request=request, request_sha256=fingerprint(request), state="answered", dispatched=True,
                          raw=raw, response_id=f"original-{i}", model=MODEL))
        common = dict(module=module, phase=phase, call_id=f"source-{i}")
        traces.append(dict(common, kind="request", messages=request["messages"], parameters={"temperature": 0.8}, model=MODEL))
        traces.append(dict(common, kind="response", raw=raw))
    (root / "trace" / "native.jsonl").write_text("".join(json.dumps(r) + "\n" for r in traces))
    write_json(root / "calls.json", calls)
    write_json(root / "complete.json", {"artifacts": {"calls.json": digest(root / "calls.json")}})
    return root, stages


def start(monkeypatch, base, source, *, http=None, budget=None):
    branch = base / "branch"
    trace = branch / "trace"
    trace.mkdir(parents=True, exist_ok=True)
    for path in trace.glob("*.jsonl"):
        path.unlink()
    monkeypatch.setenv("PROTO_LLM_TRACE_DIR", str(trace))
    journal = BudgetJournal(http, "unit-test", branch / "physical.json", budget) if http is not None else None
    return SeedTransport(source, branch, journal)


def run(transport, stages, **options):
    async def execute():
        for module, phase, prompt in stages:
            await LLMQueryTrace(module, transport).request(phase, 1, dialog=dialog(prompt),
                                                         **{"temperature": 0.8, "top_p": 0.7, **options})
    asyncio.run(execute())


class LocalHTTP:
    def __init__(self, *, fail=False):
        self.posted = 0
        self.fail = fail

    async def post(self, *args, **kwargs):
        self.posted += 1
        if self.fail:
            raise OSError("uncertain delivery")
        return self

    def raise_for_status(self):
        pass

    def json(self):
        return {"id": "physical-1", "model": MODEL, "choices": [{"message": {"content": "new downstream answer"}}]}


def test_golden_covers_original_and_repair_and_seal(monkeypatch, tmp_path):
    source, stages = source_trial(tmp_path, repair=True)
    transport = start(monkeypatch, tmp_path, source)
    run(transport, stages)
    assert transport.finish(require_all_source=True) == dict(logical=6, original_reuse=6, physical=0)
    assert all(row["source_calls_sha256"] == digest(source / "calls.json") for row in transport.calls)
    assert [r["source_index"] for r in transport.calls] == list(range(1, 7))
    assert not any(r["physical_dispatched"] for r in transport.calls)
    with (source / "calls.json").open("a") as stream:
        stream.write(" ")
    with pytest.raises(LLMRunInterrupted, match="sealed"):
        start(monkeypatch, tmp_path, source)


@pytest.mark.parametrize("mistake", ["changed_dialog", "changed_unlogged_param", "skip_repair", "skip_core", "extra_repair"])
def test_protected_stage_divergence_aborts_without_dispatch(monkeypatch, tmp_path, mistake):
    source, stages = source_trial(tmp_path, repair=True)
    http = LocalHTTP()
    transport = start(monkeypatch, tmp_path, source, http=http, budget={"remaining": 2})
    options = {}
    if mistake == "changed_dialog":
        stages[0] = (*stages[0][:2], "different")
    elif mistake == "changed_unlogged_param":
        options["top_p"] = 0.9
    elif mistake == "skip_repair":
        stages.pop(2)
    elif mistake == "skip_core":
        stages.pop(-2)
    else:
        stages.insert(3, stages[2])
    with pytest.raises(LLMRunInterrupted, match="pre-sample"):
        run(transport, stages, **options)
    assert http.posted == 0


def test_downstream_addition_and_later_source_reuse_restart(monkeypatch, tmp_path):
    source, stages = source_trial(tmp_path)
    stages.insert(-1, ("helper", "initial", "help?"))
    http = LocalHTTP()
    budget = {"remaining": 1}
    for _ in range(2):
        transport = start(monkeypatch, tmp_path, source, http=http, budget=budget)
        run(transport, stages)
        assert transport.finish() == dict(logical=6, original_reuse=5, physical=1)
        assert [r["origin"] for r in transport.calls[-2:]] == ["new", "original"]
        assert transport.calls[-2]["physical_index"] == 1 and transport.calls[-2]["physical_dispatched"]
        assert transport.calls[-1]["source_call_id"] == "source-4"
        with pytest.raises(LLMRunInterrupted, match="Golden"):
            transport.finish(require_all_source=True)
    assert http.posted == 1


def test_downstream_changed_and_uncertain_dispatch_never_reissued(monkeypatch, tmp_path):
    source, stages = source_trial(tmp_path)
    stages[-1] = ("retry_review", "initial", "changed retry reason")
    offline = start(monkeypatch, tmp_path, source)
    with pytest.raises(LLMRunInterrupted, match="Offline"):
        run(offline, stages)
    http = LocalHTTP(fail=True)
    budget = {"remaining": 1}
    for message in ("verified answer", "reconciled"):
        transport = start(monkeypatch, tmp_path, source, http=http, budget=budget)
        with pytest.raises(LLMRunInterrupted, match=message):
            run(transport, stages)
    assert http.posted == 1 and budget["remaining"] == 0


def test_partial_protected_replay_cannot_finish(monkeypatch, tmp_path):
    source, stages = source_trial(tmp_path)
    transport = start(monkeypatch, tmp_path, source)
    run(transport, stages[:2])
    with pytest.raises(LLMRunInterrupted, match="Incomplete"):
        transport.finish()
