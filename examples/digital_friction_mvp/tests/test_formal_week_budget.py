"""Exercise the real native/branch HTTP boundaries without contacting a model provider."""
import asyncio
from copy import deepcopy
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import httpx
import pytest

from agentsociety.llm.formal_budget import (
    DB_ENV, MODEL, MODEL_CONTEXT, SCHEMA, SEED_ENV, FormalBudget, FormalBudgetStopped,
    budget_status, initialize_budget, resume_provider,
)
from agentsociety.llm.http_meter import FormalNativeTransport
from clinic_delay_transport import WeekTransport, read_lines
from proto.branch_replies import _digest
from proto.llm_trace import LLMRunInterrupted


ENDPOINT = 'https://open.bigmodel.cn/api/paas/v4/chat/completions'
QUESTION = [{'role':'user','content':'audit the test choice'}]
BODY = dict(model=MODEL, messages=QUESTION, max_tokens=16, stream=False)
USAGE = dict(prompt_tokens=7,completion_tokens=2,total_tokens=9)
CONTEXT = dict(arm='one',lane='main',day=4,hour=9)


def make_db(path, per_seed=None, campaign=None):
    cap = dict(http_attempts=100,total_tokens=10_000_000,cost_cny='1.00')
    plan = dict(schema=SCHEMA, model=MODEL, seeds=[101,102,103], endpoint=ENDPOINT,
                pricing=dict(input_cny_per_million='0.1',output_cny_per_million='0.1'),
                per_seed={**cap,**(per_seed or {})}, campaign={**cap,**(campaign or {})})
    initialize_budget(path,plan)
    return plan


def answer(rid='verified', message='native answer'):
    return dict(id=rid, model=MODEL, system_fingerprint='provider-revision', usage=USAGE,
                choices=[{'message':{'content':message}}])


def empty_tape(path):
    path.write_text(json.dumps({'completed_requests':0,'records_sha256':_digest([])})+'\n')
    return path


@pytest.mark.parametrize(('status','code','reason'), [(429,'1113','provider_insufficient_balance_or_quota'),
                                                      (401,'1003','provider_authentication_or_permission')])
def test_native_first_error_stops_parallel_workers_restarts_and_branches(tmp_path, status, code, reason):
    path = tmp_path/'campaign.sqlite'
    make_db(path)
    actual_sends = []
    async def endpoint(request):
        actual_sends.append(request)
        await asyncio.sleep(.04)
        return httpx.Response(status,json={'error':{'code':code,'message':'secret-provider-detail'}})

    async def worker():
        meter = FormalNativeTransport(httpx.MockTransport(endpoint),tmp_path/'native',FormalBudget(path,101,'prefix'))
        async with httpx.AsyncClient(transport=meter) as client:
            await client.post(ENDPOINT,json=BODY,headers={'Authorization':'Bearer secret-api-credential'})

    async def compete():
        results = await asyncio.gather(*(worker() for _ in range(6)), return_exceptions=True)
        assert all(isinstance(r,FormalBudgetStopped) and str(r)==reason for r in results)
    asyncio.run(compete())
    assert len(actual_sends)==1
    old = empty_tape(tmp_path/'history.jsonl')
    branch = WeekTransport(tmp_path/'branch',old,object(),'secret-api-credential',100,budget=FormalBudget(path,102,'branches'))
    with pytest.raises(LLMRunInterrupted,match=reason):
        asyncio.run(branch.obtain('question',dict(messages=QUESTION,parameters={'max_tokens':16}),CONTEXT))
    assert not branch.path.exists()
    files = list((tmp_path/'native').glob('worker-*'))
    assert len(files)==1
    assert len(read_lines(files[0]))==2 and read_lines(files[0])[-1]['provider_code']==code
    assert 'secret-' not in files[0].read_text() and b'secret-' not in path.read_bytes()
    info = budget_status(path)
    assert info['campaign']['http_attempts']==info['campaign']['http_errors']==1
    assert info['campaign']['confirmed_tokens']==0 and info['campaign']['uncertain_reserved_tokens']==MODEL_CONTEXT+16
    assert info['campaign']['stop_reason']==reason and info['seeds']['103']['stop_reason']==reason
    resume_provider(path)
    assert budget_status(path)['stops'][0]['resolved_at'] and budget_status(path)['campaign']['stop_reason'] is None


def test_native_reply_audits_generation_parameters_and_response_while_hiding_credentials(tmp_path):
    path = tmp_path/'campaign.sqlite'
    make_db(path)
    secret = 'key-hidden-from-evidence'
    payload = answer(message='answer echoes '+secret)
    async def exercise():
        inner = httpx.MockTransport(lambda request:httpx.Response(200,json=payload))
        wrapper = FormalNativeTransport(inner,tmp_path/'native',FormalBudget(path,101,'prefix'))
        async with httpx.AsyncClient(transport=wrapper) as client:
            res = await client.post(ENDPOINT,json={**BODY,'temperature':.6},headers={'Authorization':'Bearer '+secret})
            assert res.json()==payload
    asyncio.run(exercise())
    file, = (tmp_path/'native').glob('worker-*')
    sent,replied = read_lines(file)
    assert sent['id']==replied['id'] and sent['messages']==QUESTION
    assert sent['parameters']=={'max_tokens':16,'stream':False,'temperature':.6}
    assert replied['choices'][0]['message']['content']=='answer echoes [redacted]'
    assert replied['system_fingerprint']==payload['system_fingerprint'] and replied['usage']==USAGE
    assert secret not in file.read_text() and secret.encode() not in path.read_bytes()
    status = budget_status(path)['seeds']['101']
    assert status['confirmed_tokens']==9 and status['uncertain_reserved_tokens']==0
    assert status['returned_models']==[dict(model=MODEL,system_fingerprint='provider-revision',responses=1)]


@pytest.mark.parametrize(('caps','which'), [({'http_attempts':1},'attempt'),
                                           ({'total_tokens':2*(MODEL_CONTEXT+16)-1},'token'),
                                           ({'cost_cny':'0.02'},'cost')])
def test_uncertain_native_send_remains_reserved_for_branch_and_total_caps(tmp_path, caps, which):
    path = tmp_path/'campaign.sqlite'
    original = make_db(path, campaign=caps)
    first = FormalBudget(path,101,'prefix')
    async def lost():
        async with first.attempt(BODY,'hash','native'):
            raise httpx.ReadTimeout('lost provider response')
    with pytest.raises(httpx.ReadTimeout):
        asyncio.run(lost())
    same = FormalBudget(path,102,'branches')
    async def later():
        async with same.attempt(BODY,'hash','branch'):
            pytest.fail('unreserved physical send')
    with pytest.raises(FormalBudgetStopped,match='campaign_'+which+'_budget_limit'):
        asyncio.run(later())
    report = budget_status(path)
    assert report['campaign']['http_attempts']==1 and report['campaign']['uncertain_or_invalid_attempts']==1
    assert report['campaign']['uncertain_reserved_tokens']==MODEL_CONTEXT+16
    assert report['stops'][-1]['scope']=='campaign'
    with pytest.raises(ValueError,match='No provider account stop'):
        resume_provider(path)
    changed = deepcopy(original)
    changed['per_seed']['cost_cny']='2'
    with pytest.raises(ValueError,match='Cannot change'):
        initialize_budget(path,changed)


def test_process_death_does_not_hold_first_request_lock_or_release_tokens(tmp_path):
    path = tmp_path/'campaign.sqlite'
    make_db(path,per_seed={'http_attempts':1})
    code = """
import asyncio, os
from agentsociety.llm.formal_budget import FormalBudget, MODEL
async def die():
    async with FormalBudget.from_environment().attempt({'model':MODEL,'messages':[],'max_tokens':16},'digest','native'):
        os._exit(5)
asyncio.run(die())
"""
    run = subprocess.run([sys.executable,'-c',code],env={**os.environ,DB_ENV:str(path),SEED_ENV:'101'},timeout=20)
    assert run.returncode==5
    async def resume(seed):
        meter = FormalBudget(path,seed,'branches')
        async with meter.attempt(BODY,'digest2','branch') as uid:
            meter.settle(uid,200,answer())
    with pytest.raises(FormalBudgetStopped,match='101_attempt_budget_limit'):
        asyncio.run(asyncio.wait_for(resume(101),2))
    asyncio.run(asyncio.wait_for(resume(102),2))
    s=budget_status(path)
    assert s['campaign']['pending_attempts']==1 and s['campaign']['http_attempts']==2
    assert s['seeds']['101']['uncertain_reserved_tokens']==MODEL_CONTEXT+16 and s['seeds']['102']['confirmed_tokens']==9


def test_branch_replays_sqlite_response_when_local_jsonl_ended_at_send(tmp_path):
    path = tmp_path/'campaign.sqlite'
    make_db(path)
    budget = FormalBudget(path,101,'branches')
    old = empty_tape(tmp_path/'history.jsonl')
    http_calls = []
    async def endpoint(request):
        http_calls.append(request)
        return httpx.Response(200,json=answer())
    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(endpoint)) as client:
            tape = WeekTransport(tmp_path/'branch',old,client,'local-test-key',100,budget=budget)
            await tape.obtain('source-1',dict(messages=QUESTION,parameters={'max_tokens':16}),CONTEXT)
            sent, answered = read_lines(tape.path)
            assert sent['budget_id']==answered['budget_id'] and sent['body']==BODY
            assert answered['model']==MODEL and answered['system_fingerprint']=='provider-revision'
            tape.path.write_text(json.dumps(sent)+'\n')
            restored = WeekTransport(tmp_path/'branch',old,None,None,100,budget=budget)
            assert restored.answers['source-1']==answered and read_lines(tape.path)[1]==answered
            return answered
    receipt=asyncio.run(exercise())
    assert len(http_calls)==1
    with sqlite3.connect(path) as conn:
        assert conn.execute('SELECT state FROM attempts WHERE id=?',(receipt['budget_id'],)).fetchone()==('answered',)
    assert budget_status(path)['seeds']['101']['stages']['branches']['confirmed_tokens']==9


def test_concurrent_reservations_observe_one_shared_aggregate_cap(tmp_path):
    path=tmp_path/'campaign.sqlite'
    make_db(path,campaign={'http_attempts':3})
    async def attempt(i, delay=0):
        budget=FormalBudget(path,101+(i%3),'branches')
        async with budget.attempt(BODY,'digest',str(i)) as uid:
            await asyncio.sleep(delay)
            budget.settle(uid,200,answer(str(i)))
    async def exercise():
        await attempt(0)
        return await asyncio.gather(*(attempt(i,.015) for i in range(1,10)),return_exceptions=True)
    got=asyncio.run(exercise())
    assert sum(isinstance(x,FormalBudgetStopped) for x in got)==7
    report=budget_status(path)['campaign']
    assert report['successes']==report['http_attempts']==3 and report['confirmed_tokens']==27


def test_native_openai_sdk_and_outer_actor_retry_loop_stop_on_account_error(tmp_path,monkeypatch):
    # Invoke the production Ray actor implementation locally with the actual OpenAI SDK. Replace only the wire.
    from types import SimpleNamespace
    from agentsociety.llm.llm import LLMActor
    import openai._base_client as sdk

    path=tmp_path/'campaign.sqlite'
    make_db(path)
    monkeypatch.setenv(DB_ENV,str(path))
    monkeypatch.setenv(SEED_ENV,'101')
    monkeypatch.setenv('FRICTION_FORMAL_PREFIX_MODE','production')
    monkeypatch.setenv('AGENTSOCIETY_LLM_HTTP_METER_DIR',str(tmp_path/'native'))
    requests=[]
    def reject(request):
        requests.append(request)
        return httpx.Response(429,json={'error':{'code':'1113','message':'余额不足'}})
    monkeypatch.setattr(httpx,'AsyncHTTPTransport',lambda **kwargs:httpx.MockTransport(reject))
    monkeypatch.setattr(sdk.BaseClient,'_calculate_retry_timeout',lambda *args,**kwargs:0)
    async def exercise():
        actor=LLMActor.__ray_metadata__.modified_class()
        cfg=SimpleNamespace(api_key='mock-test-key',timeout=3,base_url=ENDPOINT.removesuffix('chat/completions'),model=MODEL)
        try:
            with pytest.raises(FormalBudgetStopped,match='insufficient_balance'):
                await actor.call(cfg,QUESTION,retries=3)
        finally:
            await actor._http_client.aclose()
    asyncio.run(exercise())
    assert len(requests)==1 and budget_status(path)['campaign']['http_attempts']==1


@pytest.mark.parametrize('seed',(101,102,103))
def test_native_cli_freezes_both_seeds_and_forwards_seed_to_world_runner(tmp_path,seed):
    example=Path(__file__).resolve().parents[1]
    data=example.parents[1]/'agentsociety_data/elderly/27person_v1'
    if not data.is_dir():
        pytest.skip('Private 27-device native integration bundle is absent')
    # Stop at the child process boundary. No simulator/provider is started.
    code="""
import json, pathlib, sys
sys.path.insert(0,sys.argv.pop(1))
import run_social_memory_week as week
class Captured(Exception): pass
def capture(command,**kwargs):
    folder=pathlib.Path(command[command.index('--analysis-dir')+1]); expected=sys.argv[sys.argv.index('--experiment-seed')+1]
    cfg=json.loads((folder/'resolved_config.json').read_bytes())
    assert cfg['settings']['EXP_SEED']==cfg['settings']['PROTO_PAIRED_ENVIRONMENT_SEED']==expected
    assert command[command.index('--seed-list')+1]==expected
    assert folder.parent.resolve()==pathlib.Path(sys.argv[sys.argv.index('--output-dir')+1]).resolve()
    raise Captured
week.subprocess.Popen=capture
try: week.main()
except Captured: pass
else: raise AssertionError('native runner was not reached')
"""
    args=[sys.executable,'-c',code,str(example),'--scheduled-login','--clinic-prefix',str(tmp_path/'certificate'),
          '--experiment-seed',str(seed),'--paired-environment-seed',str(seed),'--output-dir',str(tmp_path/'native'),
          '--agents','2','--data-dir',str(data),'--profiles',str(example/'cohorts/27person_v1/profiles_27.json')]
    env={**os.environ,'LLM_API_KEY':'offline-integration-test-key'}
    env.pop('FRICTION_FORMAL_PREFIX_MODE',None)
    result=subprocess.run(args,env=env,capture_output=True,text=True,timeout=20)
    assert result.returncode==0, result.stderr
