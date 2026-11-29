"""Replay the same 27 clinic decisions under prespecified paired strategy/outcome streams."""
import argparse
import asyncio
from collections import Counter
from contextlib import contextmanager
import fcntl
from getpass import getpass
import os
from pathlib import Path
import shutil
from unittest.mock import patch
from zipfile import ZipFile

import frozen_clinic_booking as clinic
from check_day3_unchanged_branch import LOG_METADATA
from frozen_login_value_world import EXAMPLE, _read, open_value_world
from proto.paired_random import PairedRandomProvider
from run_frozen_clinic_booking import PROTOCOL, STAGES, live_receipt, schedule as original_order, verify as verify_original
from run_frozen_information_need import PlanCaptured
from run_frozen_login_urgency import export_target
from run_frozen_phone_policy import BudgetJournal, exports, verify_source
from run_habit_execution_probe import digest, write_json
from run_login_value_pairs import MODEL, fingerprint, read_trace, require

REFERENCE_SEED = 101
SEEDS = (102, 103, 104)
MAX_HTTP = 324


def schedule():
    rows = []
    for index, slot in enumerate(original_order()):
        rotation = index % len(SEEDS)
        for seed in SEEDS[rotation:] + SEEDS[:rotation]:
            rows.append({**slot, 'original_trial': slot['trial'], 'trial': f'{len(rows)+1:03}', 'seed': seed})
    return rows


@contextmanager
def resident_streams(sim, case, seed):
    """Change only the resident's two paired RNGs after native checkpoint validation."""
    actor = sim._id2agent[case['agent_id']]
    provider = actor.paired_random_provider
    require(provider.pair_seed == REFERENCE_SEED, 'Checkpoint RNG binding changed')
    restore = clinic._restore_hour

    async def restored(*args, **kwargs):
        await restore(*args, **kwargs)
        require(actor.paired_random_provider.pair_seed == REFERENCE_SEED
                and os.environ['PROTO_PAIRED_ENVIRONMENT_SEED'] == str(REFERENCE_SEED),
                'The environment or checkpoint seed changed before the intervention')
        actor.paired_random_provider = PairedRandomProvider(seed)

    with patch.object(clinic, '_restore_hour', restored):
        try:
            yield
        finally:
            actor.paired_random_provider = provider


async def run_hour(sim, frozen, case, slot, transport, path):
    trace = path / 'trace'
    if trace.exists():
        trace.rename(path / f"interrupted-trace-{1+len(list(path.glob('interrupted-trace-*')))}")
    with resident_streams(sim, case, slot['seed']):
        await clinic.run_clinic_case(sim, frozen, case, slot['experience'], transport, trace,
                                     fixture_path=path / 'fixture.json')


def source_seal(frozen, original, cases):
    pre = verify_original(frozen, original)
    run = _read(original / 'run-complete.json')
    require(run['branches'] == len(pre['order']) == 27
            and run['preflight_sha256'] == digest(original / 'preflight.json'), 'Incomplete historical run')
    hashes = {}
    ids = []
    for slot in pre['order']:
        path = original / 'trials' / slot['trial']
        case = cases[slot['case']]
        receipt = live_receipt(slot, path, case, pre['cases'][slot['case']][slot['experience']])
        require(receipt == _read(path / 'complete.json'), 'Original trial receipt mismatch')
        files = list((path / 'trace').glob('*.jsonl'))
        require(len(files) == 1, 'Missing original trial trace')
        hashes[slot['trial']] = dict(receipt=digest(path / 'complete.json'), trace=digest(files[0]))
        ids.extend(row['response_id'] for row in _read(path / 'calls.json'))
    require(len(set(ids)) == len(ids) == run['http_requests'], 'Historical request accounting differs')
    return dict(preflight=digest(original / 'preflight.json'), completed=digest(original / 'run-complete.json'),
                trials=hashes)


def verify_draw(path, source, case, seed):
    def sample(folder):
        single, = [r for r in read_trace(folder / 'trace') if (r['module'], r['kind']) == ('strategy', 'sample')]
        return single
    row, ref = sample(path), sample(source)
    keys = ('paired_profile_id', 'opportunity_id', 'decision_index')
    require(all(row[k] == ref[k] for k in keys) and row['opportunity_id'] == case['opportunity_id']
            and row['paired_profile_id'] == case['agent_id'] and row['decision_index'] == 1
            and row['environment_pair_seed'] == seed and ref['environment_pair_seed'] == REFERENCE_SEED
            and row['final_weights'] == ref['final_weights'], 'Unexpected opportunity, seed, or weights')
    expected = PairedRandomProvider(seed).rng(*(row[k] for k in keys), 'strategy').random()
    require(row['draw'] == expected, 'Native strategy draw does not reproduce the assigned seed')
    return dict(draw=expected, action=row['action'], weights_sha256=fingerprint(row['final_weights']))


def semantic_trace(path):
    # A/A includes parse/fallback, helper responses and all native outcome events.
    return [{k: v for k,v in row.items() if k not in LOG_METADATA | {'call_id','query_id'}}
            for row in read_trace(path / 'trace')]


def proof_trace_hash(path):
    trace, = (path / 'trace').glob('*.jsonl')
    return digest(trace)


def design(frozen, original, out, cases):
    return dict(order=schedule(), seeds=list(SEEDS), reference_seed=REFERENCE_SEED, model=MODEL,
                flags=PROTOCOL, max_http=MAX_HTTP, cases=_read(original / 'preflight.json')['cases'],
                source_sha256=digest(out / 'experiment_source.zip'), frozen_manifest_sha256=digest(frozen / 'manifest.json'),
                original=source_seal(frozen, original, cases), provider_requests=0)


def verify(frozen, original, out, cases):
    pre = _read(out / 'preflight.json')
    require(all(pre.get(k) == v for k,v in design(frozen, original, out, cases).items()), 'Sealed design changed')
    verify_source(out / 'experiment_source.zip')
    require(len(pre['golden']) == 27 and len(pre['upstream']) == 81, 'Incomplete offline certificate')
    return pre


class StopAfterUpstream:
    """Exercise actual cached decisions through strategy sampling without allowing a follow-up request."""
    def __init__(self, transport, limit):
        self.transport = transport
        self.limit = limit

    async def atext_request(self, dialog, **parameters):
        if self.transport.cursor == self.limit:
            raise PlanCaptured('Native sample reached; preflight stopped before downstream requests')
        return await self.transport.atext_request(dialog, **parameters)


async def check(frozen, original, out):
    from clinic_seed_transport import SeedTransport
    cases = clinic.selected(frozen)
    if (out / 'preflight.json').exists():
        return verify(frozen, original, out, cases)
    require(not (out / 'trials').exists(), 'Unsealed experiment already has live trial artifacts')
    source_seal(frozen, original, cases)
    bundle = out / 'experiment_source.zip'
    shutil.copyfile(original / 'experiment_source.zip', bundle)
    with ZipFile(bundle, 'a') as archive:
        for name in (Path(__file__).name, 'clinic_seed_transport.py'):
            archive.write(EXAMPLE / name, name)
    verify_source(bundle)
    golden, upstream = [], []
    async with open_value_world(frozen, out / 'offline-world') as sim:
        os.environ.update(PROTOCOL)
        for slot in original_order():
            case = cases[slot['case']]
            path = out / 'golden' / slot['trial']
            source = original / 'trials' / slot['trial']
            path.mkdir(parents=True, exist_ok=True)
            tape = SeedTransport(source, path)
            await run_hour(sim, frozen, case, {**slot, 'seed': REFERENCE_SEED}, tape, path)
            totals = tape.finish(require_all_source=True)
            require(totals['physical'] == 0 and _read(path / 'fixture.json') == _read(source / 'fixture.json')
                    and await exports(sim, case) == _read(source / 'export.json')
                    and await export_target(sim, case) == _read(source / 'target.json'),
                    'Golden fixture, App activity, target or physical count differs')
            replay, expected = semantic_trace(path), semantic_trace(source)
            require(replay == expected, f"Original execution changed in golden trial {slot['trial']}")
            golden.append(dict(trial=slot['trial'], **totals, events_sha256=fingerprint(replay),
                               trace_sha256=proof_trace_hash(path)))
        print('Verified 27 original-seed native hours.', flush=True)
        for slot in schedule():
            case = cases[slot['case']]
            source = original / 'trials' / slot['original_trial']
            path = out / 'upstream' / slot['trial']
            path.mkdir(parents=True, exist_ok=True)
            requests = [r for r in read_trace(source / 'trace') if r['kind'] == 'request']
            limit = sum(r['module'] in STAGES for r in requests)
            require(all(r['module'] in STAGES for r in requests[:limit])
                    and set(r['module'] for r in requests[:limit]) == set(STAGES), 'Historical prefix is incomplete')
            tape = SeedTransport(source, path)
            try:
                await run_hour(sim, frozen, case, slot, StopAfterUpstream(tape, limit), path)
            except PlanCaptured:
                pass
            require(tape.cursor == limit and all(r['origin'] == 'original' for r in tape.calls)
                    and _read(path / 'fixture.json') == _read(source / 'fixture.json'),
                    'Upstream did not replay all original responses or fixture')
            upstream.append(dict(trial=slot['trial'], logical=limit, trace_sha256=proof_trace_hash(path),
                                 **verify_draw(path, source, case, slot['seed'])))
    write_json(out / 'preflight.json', {**design(frozen, original, out, cases), 'golden': golden, 'upstream': upstream})
    verify(frozen, original, out, cases)
    print('Verified all 81 upstream wire replays and native strategy draws; zero provider requests.', flush=True)


async def online(frozen, original, out):
    import httpx
    from clinic_seed_transport import SeedTransport
    cases = clinic.selected(frozen)
    pre = verify(frozen, original, out, cases)
    key = os.getenv('ZHIPUAI_API_KEY') or getpass('智谱 API Key（本机隐藏输入）：')
    require(bool(key.strip()), 'Missing provider credential')
    spent = sum(row['dispatched'] for p in (out / 'trials').glob('*/physical.json') for row in _read(p))
    budget = dict(remaining=MAX_HTTP - spent)
    require(budget['remaining'] >= 0, 'Previously charged requests exceed budget')
    world = out / f"live-world-{1+len(list(out.glob('live-world-*')))}"
    totals = Counter()
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as http, open_value_world(frozen, world) as sim:
        os.environ.update(PROTOCOL)
        for slot, proof in zip(pre['order'], pre['upstream'], strict=True):
            case = cases[slot['case']]
            source = original / 'trials' / slot['original_trial']
            path = out / 'trials' / slot['trial']
            path.mkdir(parents=True, exist_ok=True)
            saved = path / 'complete.json'
            if not saved.exists():
                journal = BudgetJournal(http, key.strip(), path / 'physical.json', budget)
                tape = SeedTransport(source, path, journal)
                await run_hour(sim, frozen, case, slot, tape, path)
                n = tape.finish()
                write_json(path / 'export.json', await exports(sim, case))
                write_json(path / 'target.json', await export_target(sim, case))
            else:
                n = _read(saved)['transport']
            check_draw = verify_draw(path, source, case, slot['seed'])
            require(proof['trial'] == slot['trial'] and all(proof[k] == v for k,v in check_draw.items())
                    and _read(path / 'fixture.json') == _read(source / 'fixture.json'), 'Live hour differs from preflight')
            receipt = live_receipt(slot, path, case, pre['cases'][slot['case']][slot['experience']])
            receipt.update(transport=n, trace_sha256=proof_trace_hash(path),
                           physical_sha256=digest(path / 'physical.json') if (path / 'physical.json').exists() else None)
            if saved.exists():
                require(receipt == _read(saved), 'Existing sealed branch changed')
            else:
                write_json(saved, receipt)
            totals.update(n)
            print(slot['trial'], slot['case'], slot['seed'], check_draw['action'], 'http', MAX_HTTP-budget['remaining'], flush=True)
    physical = [c for p in (out / 'trials').glob('*/physical.json') for c in _read(p)]
    ids = {c['response_id'] for c in physical}
    require(all(c['state'] == 'answered' and c['dispatched'] for c in physical)
            and len(ids) == len(physical) == totals['physical'] == MAX_HTTP-budget['remaining'],
            'Physical provider accounting differs')
    verify(frozen, original, out, cases)
    receipt = dict(branches=len(pre['order']), http_requests=len(physical), transport=dict(totals),
                   preflight_sha256=digest(out / 'preflight.json'))
    write_json(out / 'run-complete.json', receipt)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('check', 'run'))
    for name in ('frozen', 'original', 'out'):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    frozen, original, out = (p.resolve() for p in (args.frozen, args.original, args.out))
    require(len({frozen, original, out}) == 3 and not out.is_relative_to(frozen) and not out.is_relative_to(original),
            'Run artifacts must use a separate output directory')
    os.umask(0o077)
    out.mkdir(parents=True, exist_ok=True)
    with (out / 'run.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        asyncio.run((check if args.action == 'check' else online)(frozen, original, out))
