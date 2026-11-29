"""Measure voluntary online follow-up booking from the same frozen 09:00 world."""
import argparse
import asyncio
from collections import Counter
import fcntl
from getpass import getpass
import json
import os
from pathlib import Path
from random import Random
from zipfile import ZipFile

from check_social_memory_run import request_packet
from frozen_clinic_booking import (
    CASES, CHANNEL, DESCRIPTION, EXPERIENCES, normalize_experience, run_clinic_case, selected,
)
from frozen_login_value_world import EXAMPLE, _read, open_value_world
from proto.app_entry.intention_contract import COMPACT_PLAN_V9
from run_frozen_information_need import FLAGS, FixtureNeeds, PlanCaptured
from run_frozen_login_urgency import export_target
from run_frozen_phone_policy import BudgetJournal, archive_source, exports, verify_source
from run_habit_execution_probe import digest, write_json
from run_login_value_pairs import MODEL, fingerprint, read_trace, require

SEED = 2026112927
BUDGET = 216
STAGES = ('app_needs', 'app_plan', 'task_appraisal', 'strategy')
PROTOCOL = {**FLAGS, 'PROTO_TASK_PHONE_POLICY': 'combined', 'PROTO_PENDING_REVIEW_POLICY': 'every_hour',
            'PROTO_LLM_PSYCHOLOGY_CACHE_ENABLED': 'false', 'PROTO_LLM_UNCONTROLLABILITY_CACHE_ENABLED': 'false'}


def schedule():
    rng = Random(SEED)
    arms = list(EXPERIENCES)
    rng.shuffle(arms)
    rows = []
    for repeat in range(1, 4):
        for phase in range(3):
            people = list(enumerate(CASES))
            rng.shuffle(people)
            for index, name in people:
                rows.append(dict(trial=f'{len(rows) + 1:02}', case=name, repeat=repeat,
                                 experience=arms[(index + phase + repeat) % 3]))
    return rows


def joint_menu(packet, case):
    alias, = packet['targets']
    actions = packet['actions']
    require(packet['schema_version'] == COMPACT_PLAN_V9 and packet['targets'][alias] == case['opportunity_id']
            and packet['confidence_contract'] == 'annotate_v1' and packet['defer_options'][alias],
            'The joint choice protocol or the focal opportunity changed')
    engage = f'engage_goal@{alias}@open:{CHANNEL}'
    require(engage in actions and f'drop_goal@{alias}' in actions and 'no_app' in actions
            and any(action.startswith('habitual_app@') for action in actions)
            and not any(action.startswith('check_noticeboard') for action in actions),
            'The resident cannot make the planned voluntary choice')
    return engage


class FourStageFixture(FixtureNeeds):
    """Only for offline wire inspection. End before sampling any strategy."""
    def __init__(self, case):
        super().__init__()
        self.case = case

    async def atext_request(self, dialog, **parameters):
        if not self.requests:
            return await super().atext_request(dialog, **parameters)
        req = dict(messages=dialog, parameters=parameters)
        self.requests.append(req)
        if len(self.requests) == 2:
            return json.dumps(dict(action=joint_menu(request_packet(req), self.case), additional_apps=[],
                                   attitude=0.5, subjective_norm=0.5, perceived_control=0.5, confidence=0.8,
                                   reason='Fixed offline choice to inspect the next two messages.'))
        if len(self.requests) == 3:
            return json.dumps(dict(perceived_task_difficulty=50, perceived_task_risk=50, felt_control=50,
                                   expected_help_effectiveness=50, task_value=50, judge_confidence=0.8,
                                   reason='Fixed offline appraisal for message inspection.'))
        raise PlanCaptured('All four initial native requests captured; zero provider dispatches')


def check_request(req, case, experience):
    require(DESCRIPTION in json.dumps(req, ensure_ascii=False), 'Current booking facts missing in actual request')
    return fingerprint(normalize_experience(req, experience, case))


def check_inputs(requests, case, experience):
    require(len(requests) == len(STAGES), 'Missing wire inspection stages')
    masked = [check_request(req, case, experience) for req in requests]
    packet = request_packet(requests[1])
    joint_menu(packet, case)
    return dict(frozen_context_sha256=masked, needs_sha256=fingerprint(requests[0]),
                fixture_plan_sha256=fingerprint(requests[1]), plan_background_sha256=fingerprint(packet['inputs']),
                actions=packet['actions'], targets=packet['targets'], defer_options=packet['defer_options'])


def design(frozen, out):
    return dict(order=schedule(), flags=PROTOCOL, seed=SEED, model=MODEL, max_http=BUDGET,
                source_sha256=digest(out / 'experiment_source.zip'), manifest_sha256=digest(frozen / 'manifest.json'),
                aa_sha256=digest(frozen / 'aa-verified.json'), provider_requests=0)


def verify(frozen, out):
    pre = _read(out / 'preflight.json')
    require(all(pre[k] == v for k, v in design(frozen, out).items()), 'Sealed study design changed')
    verify_source(out / 'experiment_source.zip')
    return pre


async def check(frozen, out):
    if (out / 'preflight.json').exists():
        return verify(frozen, out)
    require(not (out / 'trials').exists(), 'Refusing to overwrite an existing live experiment')
    checked = {}
    cases = selected(frozen)
    async with open_value_world(frozen, out / 'preflight-world') as sim:
        os.environ.update(PROTOCOL)
        for name, case in cases.items():
            checks = {}
            for exp in EXPERIENCES:
                path = out / 'preflight' / name / exp
                path.mkdir(parents=True, exist_ok=True)
                transport = FourStageFixture(case)
                try:
                    await run_clinic_case(sim, frozen, case, exp, transport, path / 'trace', fixture_path=path / 'fixture.json')
                except PlanCaptured:
                    pass
                actual = [(e['module'], e['phase']) for e in read_trace(path / 'trace') if e['kind'] == 'request']
                require(actual == [(s, 'initial') for s in STAGES], f'Unexpected offline requests: {actual}')
                write_json(path / 'inputs.json', transport.requests)
                checks[exp] = check_inputs(transport.requests, case, exp)
            require(len({tuple(v['frozen_context_sha256']) for v in checks.values()}) == 1,
                    f'{name}: initial input differed beyond assigned experience')
            checked[name] = checks
    archive_source(out)
    with ZipFile(out / 'experiment_source.zip', 'a') as archive:
        for name in (Path(__file__).name, 'frozen_clinic_booking.py', 'frozen_login_experience.py',
                     'run_frozen_information_need.py', 'run_frozen_login_urgency.py'):
            archive.write(EXAMPLE / name, name)
    write_json(out / 'preflight.json', {**design(frozen, out), 'cases': checked})
    verify(frozen, out)
    print('Verified nine native four-stage inputs; no model requests.', flush=True)


def live_receipt(slot, path, case, proof):
    calls = _read(path / 'calls.json')
    trace = read_trace(path / 'trace')
    reqs = [r for r in trace if r['kind'] == 'request']
    require(calls[0]['request_sha256'] == proof['needs_sha256'], 'Needs input differs from offline wire')
    stages = Counter()
    actions = []
    for event, call in zip(reqs, calls, strict=True):
        module = event['module']
        if event['phase'] != 'initial' or module not in STAGES:
            continue
        request = call['request']
        check_request(request, case, slot['experience'])
        stages[module] += 1
        if module == 'app_plan':
            pkt = request_packet(request)
            joint_menu(pkt, case)
            require(proof['plan_background_sha256'] == fingerprint(pkt['inputs'])
                    and proof['defer_options'] == pkt['defer_options'], 'Frozen Plan background changed')
            actions = pkt['actions']
    return dict(slot=slot, exposure=dict(inspected_initial_stages=dict(stages), live_actions=actions),
                artifacts={name:digest(path / name) for name in ('calls.json', 'fixture.json', 'target.json', 'export.json')})


async def online(frozen, out):
    import httpx
    pre = verify(frozen, out)
    cases = selected(frozen)
    key = os.getenv('ZHIPUAI_API_KEY') or getpass('智谱 API Key（本机隐藏输入）：')
    require(bool(key.strip()), 'Missing provider credential')
    spent = sum(c['dispatched'] for f in (out / 'trials').glob('*/calls.json') for c in _read(f))
    budget = dict(remaining=BUDGET - spent)
    world = out / f"live-world-{1 + len(list(out.glob('live-world-*')))}"
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as http, open_value_world(frozen, world) as sim:
        os.environ.update(PROTOCOL)
        for slot in pre['order']:
            case, exp = cases[slot['case']], slot['experience']
            path = out / 'trials' / slot['trial']
            path.mkdir(parents=True, exist_ok=True)
            if not (path / 'complete.json').exists():
                journal = BudgetJournal(http, key.strip(), path / 'calls.json', budget)
                trace = path / 'trace'
                if trace.exists():
                    trace.rename(path / f"interrupted-{1 + len(list(path.glob('interrupted-*')))}")
                await run_clinic_case(sim, frozen, case, exp, journal, trace, fixture_path=path / 'fixture.json')
                require(journal.cursor == len(journal.calls), 'Unconsumed exchanges on resume')
                write_json(path / 'export.json', await exports(sim, case))
                write_json(path / 'target.json', await export_target(sim, case))
            receipt = live_receipt(slot, path, case, pre['cases'][slot['case']][exp])
            if (path / 'complete.json').exists():
                require(receipt == _read(path / 'complete.json'), 'Saved trial artifacts changed')
            else:
                write_json(path / 'complete.json', receipt)
            print(slot['trial'], slot['case'], exp, 'http', BUDGET - budget['remaining'], flush=True)
    ids = [c['response_id'] for f in sorted((out / 'trials').glob('*/calls.json')) for c in _read(f)]
    require(len(set(ids)) == len(ids) == BUDGET - budget['remaining'], 'Duplicate independent responses')
    verify(frozen, out)
    write_json(out / 'run-complete.json', dict(branches=len(pre['order']), http_requests=len(ids),
                                               preflight_sha256=digest(out / 'preflight.json')))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('check', 'run'))
    parser.add_argument('frozen', type=Path)
    parser.add_argument('out', type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    with (out / 'run.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        asyncio.run((check if args.action == 'check' else online)(args.frozen.resolve(), out))
