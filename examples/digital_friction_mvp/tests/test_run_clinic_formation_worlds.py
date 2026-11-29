import asyncio
from contextlib import nullcontext
from pathlib import Path
import os
import sys
from types import SimpleNamespace

import pytest

import run_clinic_formation_worlds as study


def test_formation_schedule_and_measurement_protocol():
    assert [study.clock(x) for x in study.OFFER_HOURS] == [(4,9),(5,9)]
    assert tuple(study.STEPS) == tuple(range(72,120))
    assert len(study.ARMS)*len(study.STEPS) == 144
    assert study.FLAGS['PROTO_TASK_PHONE_POLICY'] == 'separate'
    assert study.FOCAL_FLAGS['PROTO_TASK_PHONE_POLICY'] == 'combined'


@pytest.mark.parametrize('count', [1,10,27,30])
def test_writes_real_history_across_day5_reset_and_resumes_without_repeating(tmp_path, monkeypatch, count):
    residents = tuple(range(3, 3*count+1, 3))
    tick = {'step': 72, 'history': [], 'world': 'base'}
    calls = []

    async def load(sim, state, city):
        tick.update(step=state['step'], history=list(state['history']), world=state['world'])
        return await snap(sim)

    async def snap(sim):
        return dict(step=tick['step'], history=list(tick['history']), world=tick['world'])

    async def publish(actor, day, hour):
        calls.append(('offer',actor.id,day,tuple(tick['history'])))
        return dict(agent_id=actor.id, day=day)

    def apply(sim, arm, day):
        tick['world'] = arm if day == 4 else 'base'
        calls.append(('environment',day,tuple(tick['history'])))
        return dict(day=day, world=tick['world'])

    async def noop(*args):
        pass

    async def rows(*args):
        return []

    class Sim:
        _id2agent = {i:SimpleNamespace(id=i) for i in residents}
        environment = SimpleNamespace(get_datetime=lambda: (tick['step']//24,tick['step']%24*3600+1))

        @property
        def _total_steps(self):
            return tick['step']

        async def step(self, seconds):
            assert seconds == 3600
            slot = Path(os.environ['PROTO_LLM_TRACE_DIR'])
            (slot/'native.jsonl').write_text('{}\n')
            (slot.parent/'exchanges.jsonl').write_text('{}\n')
            step = tick['step']
            calls.append(('step',step,os.environ['PROTO_TASK_PHONE_POLICY']))
            tick['history'].append(step)
            tick['step'] += 1

    monkeypatch.setitem(sys.modules,'main',SimpleNamespace(nudge_mobility_if_stuck=noop, log_step_status=noop))
    for name, impl in dict(restore=load, _capture=snap, publish_booking=publish,
                           apply_environment=apply, results=rows, psychology=rows).items():
        monkeypatch.setattr(study,name,impl)
    monkeypatch.setenv('PROTO_TASK_PHONE_POLICY','separate')
    monkeypatch.setenv('PROTO_LLM_TRACE_DIR',str(tmp_path))
    day3 = dict(data=dict(city={},step=72,history=[],world='base'))
    tape = SimpleNamespace(requests=0,lane=lambda *args:nullcontext())
    arm = study.ARMS[1]
    sim = Sim()
    asyncio.run(study.run_branch(sim,tmp_path,arm,day3,tape,residents))
    assert [s for s in calls if s[0]=='environment'] == [
        ('environment',4,()), ('environment',5,tuple(range(72,96)))]
    assert [s for s in calls if s[0]=='offer'] == [
        ('offer',i,day,tuple(range(72,step))) for day,step in ((4,81),(5,105)) for i in residents]
    assert [s[1] for s in calls if s[0]=='step' and s[2]=='combined'] == list(study.OFFER_HOURS)
    assert tick['history'] == list(study.STEPS)
    count = len(calls)
    asyncio.run(study.run_branch(sim,tmp_path,arm,day3,tape,residents))
    assert count == len(calls)
