"""Account for real and exactly matched model responses in the delayed booking week."""
import asyncio
from collections import Counter
from contextlib import contextmanager
import json
from pathlib import Path

from proto.branch_replies import BranchReplies, _ACTOR, _identified
from proto.llm_trace import LLMRunInterrupted
from run_login_value_pairs import fingerprint, require
from run_strategy_memory_pairs import ENDPOINT, MODEL


def read_lines(path):
    if not path.is_file():
        return []
    with path.open(encoding='utf-8') as stream:
        return [json.loads(line) for line in stream]


def append_line(path, row):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(row, ensure_ascii=False, separators=(',', ':')) + '\n')


class WeekTransport:
    def __init__(self, out, old_tape, http, credential, max_http):
        self.out = Path(out)
        self.historical = BranchReplies(old_tape, replay=True, clock=None, original=None).saved
        self.http, self.credential, self.limit = http, credential, max_http
        self.path = self.out / 'transport' / 'physical.jsonl'
        self.answers = {}
        self.attempts = Counter()
        self.requests = 0
        self.ids = set()
        for row in read_lines(self.path):
            key = row['source_id']
            if row['state'] == 'sent':
                self.requests += 1
                self.attempts[key] += 1
                require(self.attempts[key] == row['attempt'], 'Physical attempt numbering differs')
            elif row['state'] == 'answered':
                require(key not in self.answers and row['response_id'] not in self.ids
                        and self.attempts[key] == row['attempt'], 'Duplicate or unpaired provider receipt')
                self.ids.add(row['response_id'])
                self.answers[key] = row
            else:
                require(row['state'] == 'error' and self.attempts[key] == row['attempt'], 'Invalid provider journal')
        self.semaphore = asyncio.Semaphore(10)
        self.active = None
        self.clock = None

    def attach(self, sim):
        require(self.active is None, 'Cannot change the simulation during a lane')
        self.clock = sim.environment.get_datetime
        for actor in sim._id2agent.values():
            require(actor.llm is sim.llm, 'Resident or helper has another model transport')
            for name in ('run', 'do_survey', 'do_interview'):
                method = getattr(actor, name, None)
                if method and not getattr(method, '_clinic_delay_bound', False):
                    wrapped = _identified(method, actor.id)
                    wrapped._clinic_delay_bound = True
                    setattr(actor, name, wrapped)
        sim.llm.atext_request = self.request

    @contextmanager
    def lane(self, arm, day, hour, lane, directory):
        require(self.active is None and lane in ('main', 'probe'), 'Overlapping or invalid clinic lane')
        path = Path(directory) / 'exchanges.jsonl'
        existing = {}
        for row in read_lines(path):
            require((row['arm'], row['day'], row['hour'], row['lane']) == (arm, day, hour, lane)
                    and row['request_sha256'] == fingerprint(row['request']), 'Lane identity or request changed')
            pos = row['actor'], row['request_sha256'], row['occurrence']
            require(pos not in existing, 'Duplicate logical response')
            existing[pos] = row
        self.active = dict(arm=arm, day=day, hour=hour, lane=lane, path=path,
                           existing=existing, used=set(), occurrences=Counter())
        try:
            yield
            require(set(existing) == self.active['used'], 'Restart did not consume previously recorded responses')
        finally:
            self.active = None

    async def request(self, dialog, **parameters):
        context = self.active
        require(context is not None and _ACTOR.get() is not None, 'Request without a lane or identified actor')
        actor = int(_ACTOR.get())
        day, tick = self.clock()
        require(int(day) + 1 == context['day'] and int(tick // 3600) == context['hour'],
                'Actual model request is outside its assigned hour')
        request = dict(messages=dialog, parameters=parameters)
        digest = fingerprint(request)
        context['occurrences'][actor, digest] += 1
        n = context['occurrences'][actor, digest]
        pos = (actor, digest, n)
        identity = fingerprint([actor, int(day), float(tick), digest])
        old = self.historical.get((identity, n)) if context['lane'] == 'main' else None
        source_id = f'{identity}:{n}' if old else fingerprint([MODEL, context['lane'], identity, n])
        if old is not None:
            require(old['request'] == request, 'Historical request collision')
            raw, origin = old['reply'], 'historical'
        else:
            if source_id not in self.answers:
                await self.obtain(source_id, request, context)
            reply = self.answers[source_id]
            require(reply['request_sha256'] == digest, 'Shared request differs')
            raw = reply['raw']
            origin = 'new' if reply['arm'] == context['arm'] else 'shared'
        row = dict(arm=context['arm'], day=context['day'], hour=context['hour'], lane=context['lane'], tick=tick,
                   actor=actor, occurrence=n, request_sha256=digest, request=request, raw=raw,
                   origin=origin, source_id=source_id)
        previous = context['existing'].get(pos)
        if previous is None:
            append_line(context['path'], row)
        else:
            require(previous == row, 'Previously accepted logical response changed')
            context['used'].add(pos)
        return raw

    async def obtain(self, source_id, request, context):
        require(self.http is not None and self.credential, 'No live transport for an unmatched request')
        params = request['parameters']
        allowed = {'temperature', 'timeout', 'retries', 'max_tokens', 'response_format',
                   'top_p', 'frequency_penalty', 'presence_penalty'}
        require(set(params) <= allowed, 'Unexpected provider parameters')
        body = {k: v for k, v in params.items() if k not in ('timeout', 'retries')}
        body.update(model=MODEL, messages=request['messages'], stream=False)
        async with self.semaphore:
            while self.attempts[source_id] < 4:
                require(self.requests < self.limit, 'Actual provider request limit reached')
                self.attempts[source_id] += 1
                self.requests += 1
                receipt = dict(source_id=source_id, attempt=self.attempts[source_id], arm=context['arm'],
                               lane=context['lane'], day=context['day'], hour=context['hour'],
                               request_sha256=fingerprint(request))
                append_line(self.path, dict(receipt, state='sent'))
                try:
                    response = await self.http.post(ENDPOINT + 'chat/completions', json=body,
                        headers={'Authorization': 'Bearer ' + self.credential}, timeout=params.get('timeout', 60))
                except Exception as exc:
                    append_line(self.path, dict(receipt, state='error', error=type(exc).__name__))
                    if self.attempts[source_id] >= 4:
                        raise LLMRunInterrupted('Provider transport failed four times') from None
                    await asyncio.sleep(2 ** receipt['attempt'])
                    continue
                if response.status_code != 200:
                    append_line(self.path, dict(receipt, state='error', http_status=response.status_code))
                    if response.status_code == 429 or response.status_code >= 500:
                        await asyncio.sleep(2 ** receipt['attempt'])
                        continue
                    raise LLMRunInterrupted(f'Provider returned HTTP {response.status_code}')
                data = response.json()
                raw = data['choices'][0]['message']['content']
                rid = data['id']
                require(data['model'] == MODEL and isinstance(raw, str) and rid and rid not in self.ids,
                        'Unverified or duplicate GLM response')
                row = dict(receipt, state='answered', response_id=rid, usage=data['usage'], model=MODEL, raw=raw)
                append_line(self.path, row)
                self.ids.add(rid)
                self.answers[source_id] = row
                return
            raise LLMRunInterrupted('Provider attempts for this request exhausted')

    def summary(self):
        # A resume may skip entire committed days. Read the durable logical receipts once at completion.
        origins = Counter()
        for journal in self.out.rglob('exchanges.jsonl'):
            with journal.open(encoding='utf-8') as stream:
                origins.update(json.loads(line)['origin'] for line in stream)
        return dict(http_attempts=self.requests, http_answered=len(self.answers), model=MODEL,
                    observed_exchanges=dict(origins), total_tokens=sum(
                        row['usage']['total_tokens'] for row in self.answers.values()))
