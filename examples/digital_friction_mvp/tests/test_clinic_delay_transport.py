import asyncio
import json
from types import SimpleNamespace

import pytest

from clinic_delay_transport import WeekTransport, append_line, read_lines
from proto.branch_replies import _digest
from proto.llm_trace import LLMRunInterrupted

QUESTION = [{'role': 'user', 'content': 'review booking'}]
PARAMETERS = dict(temperature=0.1, retries=3)


class Server:
    def __init__(self):
        self.requests = []

    async def post(self, endpoint, *, headers, json, timeout):
        self.requests.append(json)
        data = dict(id=str(len(self.requests)), model='glm-4-flashx', usage={'total_tokens': 5},
                    choices=[{'message': {'content': 'received'}}])
        return SimpleNamespace(status_code=200, json=lambda: data)


def prepare(tmp_path):
    tape = tmp_path / 'archived.jsonl'
    request = dict(messages=QUESTION, parameters=PARAMETERS)
    digest = _digest(request)
    row = dict(agent_id=1, day=4, tick=32401, key=_digest([1, 4, 32401., digest]), occurrence=1,
               reply='historical reply', request=request, request_sha256=digest)
    append_line(tape, row)
    append_line(tape, dict(completed_requests=1, records_sha256=_digest([_digest(row)])))
    return tape


def run_hour(transport, path, arm, mode, question=QUESTION):
    llm = SimpleNamespace()
    async def run():
        return await llm.atext_request(question, **PARAMETERS)
    actor = SimpleNamespace(llm=llm, id=1, run=run)
    sim = SimpleNamespace(llm=llm, _id2agent={1: actor},
                          environment=SimpleNamespace(get_datetime=lambda: (4, 32401)))
    transport.attach(sim)
    with transport.lane(arm, 5, 9, mode, path):
        return asyncio.run(actor.run())


def test_archive_requires_same_actor_clock_request_and_lane(tmp_path):
    old = prepare(tmp_path)
    http = Server()
    tape = WeekTransport(tmp_path, old, http, 'test', 1)
    assert run_hour(tape, tmp_path/'a', 'condition_a', 'main') == 'historical reply'
    assert run_hour(tape, tmp_path/'b', 'condition_a', 'probe') == 'received'
    assert run_hour(tape, tmp_path/'c', 'condition_b', 'probe') == 'received'
    assert [read_lines(tmp_path/d/'exchanges.jsonl')[0]['origin'] for d in 'abc'] == ['historical','new','shared']
    assert tape.summary()['http_attempts'] == len(http.requests) == 1
    resumed = WeekTransport(tmp_path, old, None, None, 1)
    assert run_hour(resumed, tmp_path/'b', 'condition_a', 'probe') == 'received'
    assert resumed.summary()['observed_exchanges'] == {'historical':1, 'new':1, 'shared':1}
    assert len(read_lines(tmp_path/'b'/'exchanges.jsonl')) == 1
    with pytest.raises(LLMRunInterrupted):
        run_hour(tape, tmp_path/'d','condition_b','probe',[{'role':'user','content':'changed question'}])


def test_occurrences_and_clock_are_checked(tmp_path):
    old = prepare(tmp_path)
    tape = WeekTransport(tmp_path, old, Server(), 'test', 4)
    llm = SimpleNamespace()
    async def run():
        return [await llm.atext_request(QUESTION, **PARAMETERS) for i in range(2)]
    actor = SimpleNamespace(id=1,llm=llm,run=run)
    tape.attach(SimpleNamespace(llm=llm, _id2agent={1:actor},environment=SimpleNamespace(get_datetime=lambda:(4,32401))))
    with tape.lane('A',5,9,'main',tmp_path/'a'):
        assert asyncio.run(actor.run()) == ['historical reply','received']
    with pytest.raises(LLMRunInterrupted,match='outside its assigned hour'):
        with tape.lane('A',5,10,'main',tmp_path/'b'):
            asyncio.run(actor.run())
