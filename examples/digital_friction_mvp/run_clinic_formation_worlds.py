"""Run one certified cohort through paired Day 4 service worlds and a common Day 5 environment."""
import argparse
import asyncio
import fcntl
from getpass import getpass
import os
from pathlib import Path
from unittest.mock import patch

from check_social_memory_run import request_packet
from clinic_delay_transport import WeekTransport
from clinic_formation_prompt import neutral_stage_labels
from clinic_formation_intervention import ARMS, DESCRIPTIONS, FAMILY, apply_environment, publish_booking
from experiment_cohort import resident_ids
from frozen_login_value_world import _capture, _read, _world
from proto.world_checkpoint import _digest
from run_clinic_delay_week import (
    CERT, SOURCE, CONTINUATION_FLAGS, clock, configure_world, fresh_trace, http_budget, load_resume,
    origin_design, restore, results, save_resume, slot_dir, study_arguments, trace_hash, verify_file,
)
from run_frozen_information_need import FixtureNeeds, PlanCaptured
from run_habit_execution_probe import digest, write_json
from run_login_value_pairs import MODEL, fingerprint, require

STEPS = tuple(range(72, 120))
OFFER_HOURS = (81, 105)
MAX_HTTP = 6000
FLAGS = dict(**CONTINUATION_FLAGS, PROTO_LLM_PSYCHOLOGY_CACHE_ENABLED='false',
             PROTO_LLM_UNCONTROLLABILITY_CACHE_ENABLED='false')

FOCAL_FLAGS = dict(PROTO_TASK_PHONE_POLICY='combined', PROTO_PENDING_REVIEW_POLICY='every_hour')


def design(out, source=SOURCE, cert_dir=CERT, expected_agents=None, max_http=None):
    """Use the same certified native prefix and dependency inventory as the delayed-booking study."""
    baseline, origin = origin_design(out, source, cert_dir, expected_agents, Path(__file__))
    state = {k: baseline['data'][k] for k in ('actors','engine','worker','experiment_rng')}
    manifest = dict(**origin, arms=list(ARMS), model=MODEL, day3_world_sha256=_digest(state),
                    steps=list(STEPS), offer_steps=list(OFFER_HOURS), flags=FLAGS, focal_flags=FOCAL_FLAGS,
                    max_http=http_budget(len(origin['cohort']), max_http, MAX_HTTP, out/'design.json'))
    verify_file(out/'design.json', manifest)
    return baseline, manifest


async def psychology(actors):
    observed = []
    for actor in actors:
        fields = {k:await actor.status.get(k, None) for k in
                  ('helplessness_score','avoidance_tendency','trust_in_apps','task_domain_memory',
                   'proto_plan_episode_history','recent_episode_buffer','digital_emotion_state')}
        domain = fields.pop('task_domain_memory')
        fields['task_self_efficacy'] = domain[FAMILY]['task_self_efficacy']
        fields['domain_state'] = domain[FAMILY]
        fields['same_family_history'] = fields.pop('proto_plan_episode_history').get(FAMILY, [])
        observed.append(dict(agent_id=actor.id, **fields))
    return observed


def verify_slot(path, receipt):
    require(receipt['trace_sha256'] == trace_hash(path), 'Committed trace checksum differs')
    for filename, sha in receipt['artifacts'].items():
        require(digest(path/filename) == sha, f'Committed {filename} checksum differs')


async def run_branch(sim, out, arm, day3, tape, residents, *, protocol=None):
    import main
    steps = protocol.STEPS if protocol else STEPS
    offers = protocol.OFFER_HOURS if protocol else OFFER_HOURS
    set_environment = protocol.apply_environment if protocol else apply_environment
    publish = protocol.publish_booking if protocol else publish_booking
    snapshot = protocol.psychology if protocol else psychology
    hour_results = protocol.results if protocol else results
    city = day3['data']['city']
    actors = [sim._id2agent[i] for i in residents]
    directory = out/arm
    directory.mkdir(exist_ok=True)
    resume = directory/'resume.json.gz'
    if resume.exists():
        last = load_resume(resume)
        r = last['receipt']
        require(r['arm'] == arm and r['step'] in steps and r['after_sha256'] == last['sha256'],
                'Restart is outside this formation branch')
        path = slot_dir(out, arm, 'main', r['step'])
        verify_slot(path, r)
        verify_file(path/'complete.json', r)
        state = await restore(sim,last['data'],city)
        first = r['step']+1
    else:
        state = await restore(sim,day3['data'],city)
        first = steps[0]
    for step in range(first,steps[-1]+1):
        day, hour = clock(step)
        require((sim._total_steps, sim.environment.get_datetime()) == (step, (day-1,hour*3600+1)),
                'An hour was skipped or repeated')
        path = slot_dir(out, arm, 'main', step)
        require(not (path/'complete.json').exists(), 'Committed hour ahead of checkpoint')
        fresh_trace(path)
        before = _digest(state)
        names = ['target.json','exchanges.jsonl']
        if hour == 0:
            verify_file(path/'psychology-before.json', await snapshot(actors))
            verify_file(path/'environment.json', set_environment(sim,arm,day))
            names.extend(('psychology-before.json','environment.json'))
        if step in offers:
            if protocol:
                verify_file(path/'psychology-preoffer.json', await snapshot(actors))
                names.append('psychology-preoffer.json')
            fixtures = [await publish(actor,day=day,hour=hour) for actor in actors]
            verify_file(path/'fixture.json',fixtures)
            names.append('fixture.json')
        with patch.dict(os.environ, FOCAL_FLAGS if step in offers else {}), tape.lane(arm,day,hour,'main',path):
            await main.nudge_mobility_if_stuck(sim)
            await sim.step(3600)
            if hour == 23:
                await main.log_step_status(sim)
            write_json(path/'target.json', await hour_results(actors,day,hour))
        if step == steps[-1] or (protocol and hour == 23):
            verify_file(path/'psychology-after.json', await snapshot(actors))
            names.append('psychology-after.json')
        state = await _capture(sim)
        artifacts = {n:digest(path/n) for n in names}
        receipt = dict(arm=arm,day=day,hour=hour,step=step, before_sha256=before,after_sha256=_digest(state),
                       trace_sha256=trace_hash(path), target_sha256=artifacts['target.json'], artifacts=artifacts)
        if protocol:
            receipt['evidence_mode'] = tape.evidence_mode
            receipt['native_experiment_id'] = str(sim.exp_id)
        for name in ('fixture','environment'):
            if f'{name}.json' in artifacts:
                receipt[f'{name}_sha256'] = artifacts[f'{name}.json']
        save_resume(resume,state,receipt)
        verify_file(path/'complete.json',receipt)
        if hour % 3 == 0 or hour == 23:
            print(arm, f'D{day}-{hour:02}', 'settled', 'HTTP',tape.requests,flush=True)


async def check_wiring(sim, day3, out, residents, *, protocol=None):
    """Exercise native admission-menu construction offline; the clock offsets are fixtures only."""
    days = protocol.DAYS if protocol else (4, 5)
    set_environment = protocol.apply_environment if protocol else apply_environment
    publish = protocol.publish_booking if protocol else publish_booking
    descriptions = protocol.DESCRIPTIONS if protocol else DESCRIPTIONS
    checked = {}
    city, data = day3['data']['city'], day3['data']
    for arm in ARMS:
        checked[arm] = {}
        for day in days:
            await restore(sim,data,city)
            before = _digest(await _capture(sim))
            for effective_day in range(4, day + 1):
                environment = set_environment(sim, arm, effective_day)
            # Native offers and prompts need a current 09:00 clock. Online arms always step through every hour.
            sim.environment._tick += ((day-4)*24+9)*3600
            sim._total_steps += (day-4)*24+9
            actors = [sim._id2agent[i] for i in residents]
            fixtures = [await publish(a,day=day) for a in actors]
            path = out/'offline-wire'/arm/f'D{day}-09'
            fresh_trace(path)
            await sim._message_dispatch()
            wires = {}
            menus = {}
            for index in (range(len(actors)) if protocol else sorted({0, len(actors)-1})):
                fixture = FixtureNeeds()
                sim.llm.atext_request = fixture.atext_request
                try:
                    await actors[index].run()
                except PlanCaptured:
                    pass
                require(len(fixture.requests) == 2,'Probe failed to render Needs and Plan')
                pkt = request_packet(fixture.requests[1])
                aliases = {k for k,v in pkt['targets'].items() if v == fixtures[index]['opportunity_id']}
                require(len(aliases) == 1 and descriptions[day] in str(fixture.requests[0]) and
                        descriptions[day] in str(pkt), 'Focal task not supplied to both native prompts')
                alias = next(iter(aliases))
                require(any(s.startswith(f'engage_goal@{alias}@') for s in pkt['actions']) and
                        bool(pkt['defer_options'][alias]) and f'drop_goal@{alias}' in pkt['actions'] and
                        'no_app' in pkt['actions'], 'Native actor lacks a voluntary action, defer or refusal')
                wires[str(actors[index].id)] = fingerprint(fixture.requests)
                if protocol:
                    channel = fixtures[index]['offer']['required_channel']
                    require(pkt.get('confidence_contract') == 'annotate_v1' and
                            f'engage_goal@{alias}@open:{channel}' in pkt['actions'] and
                            any(a.startswith('habitual_app@open:') for a in pkt['actions']),
                            'Native menu lost the registered channel, ordinary activity or confidence contract')
                    for request in fixture.requests:
                        cues = request_packet(request)['inputs']['environment_cues']
                        require(all(cues[k] == v for k,v in environment['environment'].items()),
                                'Incorrect environment in actual Needs or Plan')
                    menus[str(actors[index].id)] = dict(target_alias=alias, actions=pkt['actions'],
                                                       defer_options=pkt['defer_options'][alias])
            checked[arm][str(day)] = dict(before_sha256=before,environment=environment, fixtures=fixtures,
                                          wire_sha256_by_actor=wires)
            if protocol:
                checked[arm][str(day)]['menus'] = menus
    reset_day = str(days[-1])
    reference = checked[ARMS[0]][reset_day]
    for arm in ARMS[1:]:
        treatment = checked[arm][reset_day]
        require(reference['fixtures'] == treatment['fixtures'] and reference['wire_sha256_by_actor'] == treatment['wire_sha256_by_actor'],
                'Common-environment factual offer/menu differs when history is held fixed')
    await restore(sim,data,city)
    return checked


async def execute(out, online, max_http=None, source=SOURCE, cert_dir=CERT, expected_agents=None):
    import httpx
    baseline, manifest = design(out, source, cert_dir, expected_agents, max_http)
    residents = resident_ids(manifest['cohort'])
    print(f'{len(residents)} residents. Live provider HTTP attempt cap including retries: {manifest["max_http"]}.', flush=True)
    if online:
        pre = _read(out/'preflight.json')
        require(pre['design_sha256'] == digest(out/'design.json') and pre['provider_requests'] == 0,
                'Missing matching offline preflight')
    elif (out/'preflight.json').exists():
        require(_read(out/'preflight.json')['design_sha256'] == digest(out/'design.json'),'Inconsistent preflight')
        return
    setup = out/f'world-{len(list(out.glob("world-*")))+1}'
    configure_world(source,setup,manifest['source_sha256'],baseline['data']['design'])
    os.environ.update(FLAGS)
    import main
    require(main.EVENT_DECISION_INTERVAL_TICKS == 3600 and main.RUNTIME_CONFIG.proto_scheduled_login_hour is None,
            'A separate daily scripted task or altered clock is enabled')
    token = (os.environ.get('ZHIPUAI_API_KEY') or getpass('智谱 API Key（本机隐藏输入）：')) if online else None
    async with httpx.AsyncClient(trust_env=False,follow_redirects=False) as http, _world() as sim:
        await main.init_status(sim)
        await main.init_family_helper_mapping(sim)
        if not online:
            with neutral_stage_labels(), patch.dict(os.environ, FOCAL_FLAGS):
                checked = await check_wiring(sim,baseline,out,residents)
            write_json(out/'preflight.json',dict(design_sha256=digest(out/'design.json'),
                       provider_requests=0, scope='clock-only offline interface checks on restored D3; online continuously steps through all hours',
                       cases=checked))
            print(f'Zero-provider preflight verified three worlds and restored {len(residents)} residents for both offer clocks.',flush=True)
            return
        tape = WeekTransport(out,cert_dir/'answers.jsonl',http,token,manifest['max_http'])
        tape.attach(sim)
        with neutral_stage_labels():
            for arm in ARMS:
                await run_branch(sim,out,arm,baseline,tape,residents)
        write_json(out/'run-complete.json',dict(design_sha256=digest(out/'design.json'), source_sha256=manifest['source_sha256'],
                   day3_sha256=manifest['day3_sha256'],day3_world_sha256=manifest['day3_world_sha256'], arms=list(ARMS),
                   branch_steps=len(STEPS), postprefix_person_hours=len(ARMS)*len(STEPS)*len(residents),
                   transport=tape.summary()))


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('action',choices=('check','run'))
    cli.add_argument('out',type=Path)
    study_arguments(cli, MAX_HTTP)
    args = cli.parse_args()
    os.umask(0o077)
    out = args.out.resolve()
    out.mkdir(parents=True,exist_ok=True)
    with (out/'run.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        asyncio.run(execute(out,args.action=='run',args.max_http,args.source_run.resolve(),args.certificate_dir.resolve(),args.agents))
