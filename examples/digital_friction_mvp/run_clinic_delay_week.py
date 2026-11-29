"""Seven-day continuations of one certified cohort with isolated 24 h and 72 h booking opportunities."""
import argparse
import ast
import asyncio
from dataclasses import asdict
import fcntl
from getpass import getpass
import gzip
import hashlib
import json
import os
from pathlib import Path
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

from certify_clinic_prefix import verify_origin
from clinic_delay_intervention import EXPERIENCES, install_experience, publish_booking
from config_runtime import load_runtime_config
from experiment_cohort import MAX_RESIDENTS, resident_ids
from frozen_login_value_world import EXAMPLE, REPO, _capture, _configure, _read, _world
from proto.agent_checkpoint import restore_agent, restore_worker_state
from proto.world_checkpoint import _digest, _freeze_city, _restore_engine, checkpoint_runtime
from run_habit_execution_probe import digest, write_json
from run_login_value_pairs import require

RUNS = REPO / 'agentsociety_data/runs'
CERT = RUNS / 'behavior_validation/week10-board-fix-live-20261129'
SOURCE = RUNS / 'scheduled_login/scheduled_login_20261129_095956_83a8c0'
MAX_HTTP = 8500
HOURS = tuple(range(72, 168))
FORK = 81
PROBES = {105, 153}
CONTINUATION_FLAGS = dict(PROTO_SCHEDULED_LOGIN_HOUR='', PROTO_SCHEDULED_LOGIN_SCENARIO='original',
                          PROTO_LOGIN_DIFFICULTY_ARM='', PROTO_TASK_PHONE_POLICY='separate',
                          PROTO_GOAL_CONTINUITY='persistent', PROTO_PENDING_REVIEW_POLICY='event_v1',
                          PROTO_NEEDS_SEES_ACTIONABLE_TASKS='true')
PROBE_FLAGS = dict(PROTO_TASK_PHONE_POLICY='combined', PROTO_NEEDS_SEES_ACTIONABLE_TASKS='true',
                   PROTO_PENDING_REVIEW_POLICY='every_hour', PROTO_LLM_PSYCHOLOGY_CACHE_ENABLED='false',
                   PROTO_LLM_UNCONTROLLABILITY_CACHE_ENABLED='false')


def clock(step):
    return step // 24 + 1, step % 24


def slot_dir(out, arm, lane, step):
    day, hour = clock(step)
    return out / arm / lane / f'D{day}-{hour:02}'


def verify_file(path, value):
    if path.exists():
        require(_read(path) == value, f'Existing study evidence changed: {path.name}')
    else:
        write_json(path, value)


def save_resume(path, data, receipt):
    payload = dict(data=data, sha256=_digest(data), receipt=receipt)
    temp = path.with_suffix('.partial')
    with gzip.open(temp, 'wt', encoding='utf-8', compresslevel=1) as stream:
        json.dump(payload, stream, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    temp.replace(path)
    return payload['sha256']


def load_resume(path):
    with gzip.open(path, 'rt', encoding='utf-8') as stream:
        record = json.load(stream)
    require(_digest(record['data']) == record['sha256'], 'Saved world checksum differs')
    return record


def study_arguments(parser, default_limit):
    parser.add_argument('--source-run', type=Path, default=SOURCE, help='Native scheduled-login source directory')
    parser.add_argument('--certificate-dir', type=Path, default=CERT, help='Matching day3.json, day3-prefix-check.json and answers.jsonl')
    parser.add_argument('--agents', type=int, choices=range(1, MAX_RESIDENTS+1), metavar='N',
                        help='Require exactly N participants in the supplied checkpoint')
    parser.add_argument('--max-http', type=int, help=f'Lower the physical HTTP attempt cap, including retries. '
                        f'Default {default_limit//10} times the verified resident count.')


def http_budget(n, requested, ten_person_limit, sealed=None):
    maximum = n * (ten_person_limit//10)
    if requested is None and sealed is not None and sealed.is_file():
        requested = _read(sealed)['max_http']
    limit = maximum if requested is None else requested
    require(1 <= limit <= maximum, f'HTTP cap must be between 1 and {maximum} for {n} residents')
    return limit


def confirmed_replay(cert_dir, day3_sha, n, records):
    confirmation = cert_dir/'offline-replay-confirmation.json'
    comparison = cert_dir/'unchanged-replay.json'
    if not records or not confirmation.is_file() or not comparison.is_file():
        return False
    receipt, evidence = _read(confirmation), _read(comparison)
    return (receipt.get('origin_digest') == day3_sha and receipt.get('runner_returncode') == 0 and
            receipt.get('provider_meter_rows') == 0 and evidence.get('residents') == n and
            evidence.get('matched_hours') == 96*n and evidence.get('verified_model_exchanges') == records)


def configure_world(source, scratch, source_hash, checkpoint_design):
    _configure(source, scratch, source_hash)
    os.environ.pop('PROTO_CLINIC_PREFIX_ONLY', None)
    priors = Path(_read(source/'resolved_config.json')['runtime']['proto_task_occurrence_prior_path'])
    map_path = Path(os.environ['MAP_FILE_PATH'])
    if not map_path.is_file():
        map_path = REPO/'agentsociety_data/beijing.pb'
    os.environ.update(DIGITAL_FRICTION_PROFILES_PATH=str(source/'inputs/profiles.json'),
                      PROTO_APP_ENTRY_REPLAY_BUNDLE_PATH=str(source/'inputs/replay.csv'),
                      PROTO_APP_ENTRY_REPLAY_DEVICE_PATH=str(source/'inputs/devices.csv'),
                      PROTO_TASK_OCCURRENCE_PRIOR_PATH=str(REPO/priors), MAP_FILE_PATH=str(map_path),
                      STAGE_DAYS='7')
    actual = checkpoint_runtime(asdict(load_runtime_config()))
    require(_digest(actual) == _digest(checkpoint_design['runtime']) and
            digest(Path(os.environ['MAP_FILE_PATH'])) == checkpoint_design['map_sha256'],
            'Native runtime, map or task priors differ from the frozen source')


def origin_design(out, source, cert_dir, expected_agents, entry_point):
    data, cert, cfg = verify_origin(source, cert_dir, expected_agents)
    with ZipFile(source/'experiment_source.zip') as archive:
        names = set(archive.namelist())
        require(len(names) == len(archive.namelist()) and all(
            not Path(name).is_absolute() and '..' not in Path(name).parts for name in names
        ), 'Ambiguous or non-relative archived source path')
        pending = [entry_point.resolve()]
        visited = set()
        while pending:
            file = pending.pop()
            if file in visited:
                continue
            visited.add(file)
            names.add(str(file.relative_to(REPO)))
            for node in ast.walk(ast.parse(file.read_bytes())):
                modules = ([a.name for a in node.names] if isinstance(node, ast.Import) else
                           [node.module] if isinstance(node, ast.ImportFrom) and node.module else [])
                for module in modules:
                    dep = EXAMPLE/(module.replace('.', '/')+'.py')
                    if dep.exists() and dep not in visited:
                        pending.append(dep)
        names = sorted(names)
        hashes = {name:digest(REPO/name) for name in names}
    bundle = out/'experiment_source.zip'
    if not bundle.exists():
        temp = bundle.with_suffix('.partial')
        with ZipFile(temp, 'w', compression=ZIP_DEFLATED) as archive:
            for name in names:
                archive.write(REPO/name, name)
        temp.replace(bundle)
    with ZipFile(bundle) as archive:
        require(sorted(archive.namelist()) == names and
                all(hashlib.sha256(archive.read(n)).hexdigest() == hashes[n] for n in names),
                'Experiment sources changed after sealing')
    return data, dict(cohort=cfg['cohort'], certified_prefix_hours=cert['hours'], day3_sha256=data['sha256'],
                      replay_inputs_sha256=digest(source/'inputs/replay.csv'), historical_answers_sha256=digest(cert_dir/'answers.jsonl'),
                      original_group=source.name, seed=data['data']['design']['runtime']['proto_paired_environment_seed'],
                      source_sha256=digest(bundle))


def make_design(out, source=SOURCE, cert_dir=CERT, expected_agents=None, max_http=None):
    data, origin = origin_design(out, source, cert_dir, expected_agents, Path(__file__))
    design = dict(**origin, arms=list(EXPERIENCES), common_main_steps=list(range(72,FORK)), arm_main_steps=list(range(FORK,168)),
                  probe_steps=sorted(PROBES), installation_step=FORK,
                  max_http=http_budget(len(origin['cohort']), max_http, MAX_HTTP, out/'design.json'), disabled_postprefix_scheduled_login=True,
                  continuation_flags=CONTINUATION_FLAGS, probe_flags=PROBE_FLAGS)
    verify_file(out/'design.json', design)
    return data, design


async def restore(sim, state, city):
    import main
    require(list(sim._id2agent) == [r['id'] for r in state['actors']], 'Changed world actor order')
    for record in state['actors']:
        await restore_agent(sim._id2agent[record['id']], record)
    _freeze_city(sim,city)
    _restore_engine(sim,state['engine'])
    version, vector, gaussian = state['experiment_rng']
    main.RNG.setstate((version,tuple(vector),gaussian))
    restore_worker_state(state['worker'])
    actual = await _capture(sim)
    expect = {k:state[k] for k in actual}
    require(_digest(actual) == _digest(expect), 'Restored native state differs from saved world')
    return actual


def trace_hash(path):
    files = list((path/'trace').glob('*.jsonl'))
    require(len(files) == 1, 'Expected one hourly native trace')
    return digest(files[0])


def fresh_trace(path):
    path.mkdir(parents=True,exist_ok=True)
    trace = path/'trace'
    if trace.exists():
        trace.rename(path/f"interrupted-trace-{len(list(path.glob('interrupted-trace-*')))+1}")
    trace.mkdir()
    os.environ['PROTO_LLM_TRACE_DIR'] = str(trace)


async def results(actors, day, hour):
    output = []
    for actor in actors:
        async def hour_rows(name):
            return [r for r in await actor.status.get(name, []) if
                    r.get('talkingdata_day') == day and r.get('hour') == hour]
        output.append(dict(id=actor.id, goal_state=await actor.status.get('proto_goal_state_json', {}),
                           rollout_history=await hour_rows('proto_app_entry_rollout_rows_json'),
                           rollout_errors=await hour_rows('proto_app_entry_rollout_error_rows_json')))
    return output


async def test_probe(sim, actors, tape, out, arm, step, before, city):
    day, hour = clock(step)
    path = slot_dir(out,arm,'probe',step)
    before_hash = _digest(before)
    if (path/'complete.json').exists():
        done = _read(path/'complete.json')
        require(done['before_sha256'] == done['rollback_sha256'] == before_hash and
                done['trace_sha256'] == trace_hash(path) and done['target_sha256'] == digest(path/'target.json') and
                done['fixture_sha256'] == digest(path/'fixture.json'), 'Existing probe receipt is invalid')
        return
    # Captures may contain mutable native objects; round-trip before executing the measurement.
    rollback = json.loads(json.dumps(before,ensure_ascii=False,allow_nan=False))
    fresh_trace(path)
    with patch.dict(os.environ, PROBE_FLAGS), tape.lane(arm,day,hour,'probe',path):
        fixtures = [await publish_booking(a,day,hour=hour) for a in actors]
        verify_file(path/'fixture.json',fixtures)
        # Same native before-forward, family bindings, message dispatch and agent.run as sim.step.
        # Avoid the engine's DB and external-effects phase in this discarded same-hour copy.
        await sim._message_dispatch()
        await asyncio.gather(*(a.run() for a in sim._id2agent.values()))
        write_json(path/'target.json',await results(actors,day,hour))
    restored = await restore(sim,rollback,city)
    verify_file(path/'complete.json',dict(arm=arm,day=day,hour=hour,step=step,before_sha256=before_hash,
                rollback_sha256=_digest(restored),trace_sha256=trace_hash(path),
                fixture_sha256=digest(path/'fixture.json'),target_sha256=digest(path/'target.json')))


async def portion(sim, tape, out, arm, first, end, initial, city, residents):
    import main
    actors = [sim._id2agent[i] for i in residents]
    path = out/arm
    path.mkdir(parents=True,exist_ok=True)
    resume = path/'resume.json.gz'
    if resume.exists():
        last = load_resume(resume)
        s = last['receipt']['step']
        require(first <= s < end and last['receipt']['arm']==arm, 'Invalid branch restart')
        slot = slot_dir(out,arm,'main',s)
        require(trace_hash(slot) == last['receipt']['trace_sha256'] and
                digest(slot/'target.json') == last['receipt']['target_sha256'] and
                last['receipt']['after_sha256'] == last['sha256'], 'Restart evidence differs')
        verify_file(slot/'complete.json',last['receipt'])
        state = await restore(sim,last['data'],city)
        start = s+1
    else:
        state = await restore(sim, initial, city)
        start = first
    for step in range(start,end):
        day,hour = clock(step)
        require(sim.environment.get_datetime() == (day-1,hour*3600+1) and sim._total_steps == step,
                'Continuous world clock skipped or repeated an hour')
        if step in PROBES:
            await test_probe(sim,actors,tape,out,arm,step,state,city)
        before_hash = _digest(state)
        if step == FORK:
            exposure = [await install_experience(a,arm,day=day,hour=hour) for a in actors]
            verify_file(path/'experience.json',dict(before_sha256=before_hash,episodes=exposure))
        slot = slot_dir(out,arm,'main',step)
        require(not (slot/'complete.json').exists(), 'Committed hour ahead of the rolling checkpoint')
        fresh_trace(slot)
        with tape.lane(arm,day,hour,'main',slot):
            await main.nudge_mobility_if_stuck(sim)
            await sim.step(3600)
            if hour==23:
                await main.log_step_status(sim)
            write_json(slot/'target.json',await results(actors,day,hour))
        state = await _capture(sim)
        receipt = dict(arm=arm,day=day,hour=hour,step=step,before_sha256=before_hash,after_sha256=_digest(state),
                       trace_sha256=trace_hash(slot),target_sha256=digest(slot/'target.json'))
        save_resume(resume,state,receipt)
        verify_file(slot/'complete.json',receipt)
        if hour%3==0 or hour==23:
            print(f'{arm} D{day} {hour:02} settled.',flush=True)
    return state


async def execute(out, online, max_http=None, source=SOURCE, cert_dir=CERT, expected_agents=None):
    import httpx
    from clinic_delay_transport import WeekTransport
    day3, design = make_design(out, source, cert_dir, expected_agents, max_http)
    residents = resident_ids(design['cohort'])
    n = len(residents)
    print(f'{n} residents. Live provider HTTP attempt cap including retries: {design["max_http"]}.', flush=True)
    setup = out/f"world-{1+len(list(out.glob('world-*')))}"
    configure_world(source,setup,design['source_sha256'],day3['data']['design'])
    os.environ.update(CONTINUATION_FLAGS)
    import main
    require(main.RUNTIME_CONFIG.proto_scheduled_login_hour is None and main.RUNTIME_CONFIG.proto_task_phone_policy=='separate'
            and main.EVENT_DECISION_INTERVAL_TICKS==3600,'Unexpected runtime at study start')
    if online:
        require((out/'preflight.json').exists() and _read(out/'preflight.json')['design_sha256']==digest(out/'design.json'),
                'Complete check before paid run')
    token = (os.getenv('ZHIPUAI_API_KEY') or getpass('智谱 API Key（本机隐藏输入）：')) if online else None
    async with httpx.AsyncClient(trust_env=False,follow_redirects=False) as http, _world() as sim:
        await main.init_status(sim)
        await main.init_family_helper_mapping(sim)
        state = await restore(sim,day3['data'],day3['data']['city'])
        tape = WeekTransport(out,cert_dir/'answers.jsonl',http,token,design['max_http'] if online else 0)
        tape.attach(sim)
        city = day3['data']['city']
        # A complete unchanged-control replay can also verify the nine pre-intervention hours.
        # Other valid recordings may contain only a subset of this continuation's prompts.
        replay_common = confirmed_replay(cert_dir, day3['sha256'], n, len(tape.historical))
        if online or replay_common:
            shared = await portion(sim,tape,out,'common',72,FORK,state,city,residents)
            require(sim._total_steps==FORK,'Common D4 pre-intervention world did not reach 09:00')
            verify_file(out/'common-end.json',dict(steps=FORK-72,person_hours=n*(FORK-72),day=4,hour=9,
                                                  state_sha256=_digest(shared),day3_sha256=day3['sha256']))
        else:
            # Test installation on a discarded clock fixture. The live arm will step the nine
            # common hours exactly once and reuse identical requests from this origin when available.
            sim.environment._tick += (FORK-72)*3600
            sim._total_steps += FORK-72
            shared = await _capture(sim)
        if not online:
            actors=[sim._id2agent[i] for i in residents]
            for arm in EXPERIENCES:
                a=await restore(sim,shared,city)
                rows=[await install_experience(person,arm,day=4,hour=9) for person in actors]
                require([row['agent_id'] for row in rows]==list(residents) and _digest(a)==_digest(shared),
                        'Preflight exposure failed')
            await restore(sim,day3['data'],city)
            scope = 'replayed_common_hours' if replay_common else 'clock_only_at_intervention'
            verify_file(out/'preflight.json',dict(design_sha256=digest(out/'design.json'),
                        scope=scope, checked_state_sha256=_digest(shared),provider_requests=0,checked_people=n,checked_arms=list(EXPERIENCES)))
            print(f'Verified {n} residents and {len(EXPERIENCES)} interventions offline ({scope}).',flush=True)
            return
        for arm in EXPERIENCES:
            await portion(sim,tape,out,arm,FORK,168,shared,city,residents)
            print('Completed',arm,flush=True)
        write_json(out/'run-complete.json',dict(design_sha256=digest(out/'design.json'),source_sha256=design['source_sha256'],
                   day3_sha256=day3['sha256'],common_state_sha256=_digest(shared),arms=list(EXPERIENCES),
                   common_main_person_hours=(FORK-72)*n,unique_postprefix_main_person_hours=((FORK-72)+len(EXPERIENCES)*(168-FORK))*n,
                   probe_person_hours=len(PROBES)*len(EXPERIENCES)*n,
                   transport=tape.summary()))


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=('check','run'))
    p.add_argument('out',type=Path)
    study_arguments(p, MAX_HTTP)
    args=p.parse_args()
    os.umask(0o077)
    out=args.out.resolve()
    out.mkdir(parents=True,exist_ok=True)
    with (out/'run.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        asyncio.run(execute(out,args.action=='run',args.max_http,args.source_run.resolve(),args.certificate_dir.resolve(),args.agents))
