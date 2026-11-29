"""Prepare/reopen the formal seven-day study budget and inspect its physical provider receipts."""
import argparse
from collections import Counter
from fractions import Fraction
import hashlib
import json
from math import ceil
from pathlib import Path

from agentsociety.llm.formal_budget import MODEL, SCHEMA, budget_status, initialize_budget, resume_provider


ROOT = Path(__file__).resolve().parents[2]
RUNS = ROOT / 'agentsociety_data/runs'
NATIVE = RUNS / 'scheduled_login/scheduled_login_20261129_095956_83a8c0'
TAPE = RUNS / 'behavior_validation/week10-board-fix-live-20261129/answers.jsonl'
CLINIC = RUNS / 'behavior_validation/clinic-formation-10x5'


def _digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _rows(path):
    with path.open(encoding='utf-8') as stream:
        for line in stream:
            yield json.loads(line)


def _messages(messages):
    return hashlib.sha256(json.dumps(messages, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def _usage(rows):
    inputs = sum(r['usage']['prompt_tokens'] for r in rows)
    outputs = sum(r['usage']['completion_tokens'] for r in rows)
    if any(r['usage']['total_tokens'] != r['usage']['prompt_tokens'] + r['usage']['completion_tokens'] for r in rows):
        raise ValueError('Inconsistent historical response token counts')
    return dict(prompt_tokens=inputs, completion_tokens=outputs, total_tokens=inputs+outputs)


def prefix_measurement():
    sends, replies = {}, {}
    files = sorted((NATIVE/'provider-http').glob('worker-*.jsonl'))
    for path in files:
        for row in _rows(path):
            if row.get('event') not in ('send','response'):
                raise ValueError('Unexpected historical native provider event')
            mapping = sends if row['event'] == 'send' else replies
            if row['id'] in mapping:
                raise ValueError('Duplicate native meter ID')
            mapping[row['id']] = row
    tape = list(_rows(TAPE))
    native = json.loads((NATIVE/'day4_model_replies.json').read_bytes())
    if (sends.keys() != replies.keys() or any(r['model'] != MODEL for r in sends.values())
            or any(r['status'] != 200 for r in replies.values()) or len({r['response_id'] for r in replies.values()}) != len(replies)
            or tape[-1]['completed_requests'] != native['verified_model_exchanges'] or len(tape)-1 != tape[-1]['completed_requests']
            or tape[-1]['records_sha256'] != native['records_sha256']):
        raise ValueError('Incomplete or inconsistent native benchmark')
    # This provider's historical IDs start with a wall-clock timestamp. Verify the boundary independently
    # by exact multiset equality with every recorded post-D3 prompt, including identical/repeated prompts.
    ordered = sorted(replies, key=lambda uid: replies[uid]['response_id'][:14])
    boundary = len(ordered)-(len(tape)-1)
    if (not 0 < boundary < len(ordered) or replies[ordered[boundary-1]]['response_id'][:14] >= replies[ordered[boundary]]['response_id'][:14]
            or Counter(_messages(sends[k]['messages']) for k in ordered[boundary:]) != Counter(_messages(r['request']['messages']) for r in tape[:-1])):
        raise ValueError('Cannot identify the exact historical prefix on the provider ledger')
    pre = [replies[k] for k in ordered[:boundary]]
    return dict(group=NATIVE.name, resident_hours=10*72, http_attempts=boundary, successful_receipts=len(pre),
                **_usage(pre), matched_postprefix_requests=len(tape)-1, tape_sha256=_digest(TAPE),
                native_meter_sha256={f.name:_digest(f) for f in files})


def branch_measurement():
    path = CLINIC/'transport/physical.jsonl'
    receipt = json.loads((CLINIC/'run-complete.json').read_bytes())
    wire = list(_rows(path))
    sent = [(r['source_id'],r['attempt']) for r in wire if r['state']=='sent']
    answers = [r for r in wire if r['state']=='answered']
    stats = _usage(answers)
    transport = receipt['transport']
    if (len(wire) != len(sent)+len(answers) or Counter(sent) != Counter((r['source_id'],r['attempt']) for r in answers)
            or len({r['response_id'] for r in answers}) != len(answers) or any(r['model'] != MODEL for r in answers)
            or (len(sent),len(answers),stats['total_tokens']) != (transport['http_attempts'],transport['http_answered'],transport['total_tokens'])):
        raise ValueError('The historical clinic completion receipt does not reconcile to its physical journal')
    return dict(group=CLINIC.name, resident_hours=receipt['postprefix_person_hours'], http_attempts=len(sent),
                successful_receipts=len(answers), logical_replies=sum(transport['observed_exchanges'].values()),
                logical_origins=transport['observed_exchanges'], **stats, physical_journal_sha256=_digest(path),
                completion_sha256=_digest(CLINIC/'run-complete.json'))


def make_plan():
    prefix, branches = prefix_measurement(), branch_measurement()
    pre_scale = Fraction(27*72, prefix['resident_hours'])
    branch_scale = Fraction(27*96*3, branches['resident_hours'])*Fraction(branches['logical_replies'], branches['successful_receipts'])
    metrics = ('http_attempts','prompt_tokens','completion_tokens')
    pre = {k:ceil(prefix[k]*pre_scale) for k in metrics}
    post = {k:ceil(branches[k]*branch_scale) for k in metrics}
    estimate = {k:pre[k]+post[k] for k in metrics}
    estimate['total_tokens'] = estimate['prompt_tokens']+estimate['completion_tokens']
    estimate['list_cost_cny'] = f"{estimate['total_tokens']/10_000_000:.7f}"
    return dict(schema=SCHEMA, model=MODEL, endpoint='https://open.bigmodel.cn/api/paas/v4/chat/completions', seeds=[101,102,103],
                pricing=dict(currency='CNY', published_model='GLM-4-FlashX-250414', request_model=MODEL,
                             input_cny_per_million='0.1', output_cny_per_million='0.1', cached_input_cny_per_million='0.05',
                             verified_on='2026-11-29', price_source='https://docs.bigmodel.cn/cn/guide/start/pricing',
                             model_source='https://docs.bigmodel.cn/cn/guide/start/model-overview',
                             error_source='https://docs.bigmodel.cn/cn/api/api-code',
                             cost_basis='List-price estimate for the documented FlashX family applied to the existing production alias. All input is costed at cache-miss price. Invoice, credits and provider routing are not observed.'),
                evidence={'prefix':prefix,'branches':branches},
                projection=dict(prefix=pre, branches=post, per_seed=estimate,
                                method='Scale the observed native prefix by resident-hours. Scale clinic physical usage by resident-hours and by logical/physical count, allowing every prior reused answer to need a new call. Repairs, prompt lengths and choices may differ.'),
                per_seed=dict(http_attempts=25000,total_tokens=65000000,cost_cny='6.50'),
                campaign=dict(http_attempts=75000,total_tokens=195000000,cost_cny='19.50'),
                reservation='Before each physical send reserve 128 Ki input tokens plus the requested output maximum (up to 16 Ki). A lost response keeps its reservation. Each provider receipt settles verified token counts. Pending reservations and confirmed usage both consume the cap.')


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('action', choices=('prepare','status','resume-provider'),
                     help='Use resume-provider only after correcting account access or funding')
    cli.add_argument('--database',type=Path,required=True)
    args = cli.parse_args()
    if args.action == 'prepare':
        plan = make_plan()
        initialize_budget(args.database,plan)
        print(json.dumps(plan,ensure_ascii=False,indent=2))
    else:
        if args.action == 'resume-provider':
            resume_provider(args.database)
        print(json.dumps(budget_status(args.database),ensure_ascii=False,indent=2))


if __name__ == '__main__':
    main()
