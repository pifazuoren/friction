"""Durable physical-request and listed-cost limits for the formal GLM experiment."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, closing, contextmanager
from decimal import Decimal
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from uuid import uuid4


MODEL = "glm-4-flashx"
MODEL_CONTEXT = 128 * 1024
MODEL_OUTPUT = 16 * 1024
PRICE_PER_MILLION = Decimal("0.1")
DB_ENV = "AGENTSOCIETY_FORMAL_BUDGET_DB"
SEED_ENV = "AGENTSOCIETY_FORMAL_BUDGET_SEED"
SCHEMA = "formal-provider-budget-v1"


class FormalBudgetStopped(RuntimeError):
    """No further physical sends are permitted under the current ledger state."""


def _json(item):
    return json.dumps(item, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _digest(item):
    return hashlib.sha256(item.encode()).hexdigest()


def _cost(tokens):
    return Decimal(tokens) * PRICE_PER_MILLION / 1_000_000


def redact_credentials(item, credential=''):
    """Preserve the provider payload except for any literal configured API credential echoed in text."""
    secrets = (credential, os.environ.get('LLM_API_KEY'), os.environ.get('ZHIPUAI_API_KEY'))
    encoded = _json(item)
    for secret in secrets:
        if secret and len(secret) >= 6:
            encoded = encoded.replace(_json(secret)[1:-1], '[redacted]')
    return json.loads(encoded)


@contextmanager
def _connection(path, *, create=False, write=False):
    uri = Path(path).resolve().as_uri() + ("?mode=rwc" if create else "?mode=rw" if write else "?mode=ro")
    with closing(sqlite3.connect(uri, uri=True, timeout=30, isolation_level=None)) as conn:
        conn.row_factory = sqlite3.Row
        if write:
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("BEGIN IMMEDIATE")
        with conn:
            yield conn


def _read_plan(conn):
    row = conn.execute("SELECT document,digest FROM design WHERE id=1").fetchone()
    if row is None or _digest(row['document']) != row['digest']:
        raise ValueError("The sealed provider budget is missing or changed")
    plan = json.loads(row['document'])
    if plan['schema'] != SCHEMA or plan['model'] != MODEL:
        raise ValueError("Unexpected provider budget schema or model")
    return plan


def initialize_budget(path, plan):
    """Create once before the first HTTP attempt. Reopening requires the exact same plan."""
    if (plan['schema'] != SCHEMA or plan['model'] != MODEL or tuple(plan['seeds']) != (101, 102, 103)
            or Decimal(plan['pricing']['input_cny_per_million']) != PRICE_PER_MILLION
            or Decimal(plan['pricing']['output_cny_per_million']) != PRICE_PER_MILLION):
        raise ValueError("Invalid provider model, seed list or GLM price")
    for caps in (plan['per_seed'], plan['campaign']):
        if (type(caps.get('http_attempts')) is not int or caps['http_attempts'] <= 0
                or type(caps.get('total_tokens')) is not int or caps['total_tokens'] <= 0
                or not Decimal(caps['cost_cny']).is_finite() or Decimal(caps['cost_cny']) <= 0):
            raise ValueError("Invalid provider limits")
    path = Path(path).resolve()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_WRONLY, 0o600)
    os.close(fd)
    with _connection(path, create=True, write=True) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS design (id INTEGER PRIMARY KEY CHECK(id=1), document TEXT, digest TEXT)")
        conn.execute("CREATE TABLE IF NOT EXISTS totals (seed INTEGER PRIMARY KEY, attempts INTEGER NOT NULL DEFAULT 0,"
                     " tokens INTEGER NOT NULL DEFAULT 0, verified INTEGER NOT NULL DEFAULT 0)")
        conn.execute('CREATE TABLE IF NOT EXISTS authorization (id INTEGER PRIMARY KEY CHECK(id=1), verified INTEGER NOT NULL)')
        conn.execute('INSERT OR IGNORE INTO authorization VALUES (1,0)')
        conn.execute("CREATE TABLE IF NOT EXISTS attempts (id TEXT PRIMARY KEY, seed INTEGER NOT NULL, stage TEXT NOT NULL,"
                     " source TEXT NOT NULL, request_sha256 TEXT NOT NULL, state TEXT NOT NULL, token_charge INTEGER NOT NULL,"
                     " created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, settled_at TEXT, http_status INTEGER,"
                     " provider_code TEXT, response_id TEXT UNIQUE, prompt_tokens INTEGER, completion_tokens INTEGER,"
                     " receipt TEXT, transport_error TEXT)")
        conn.execute("CREATE INDEX IF NOT EXISTS attempts_seed_stage ON attempts(seed, stage)")
        conn.execute("CREATE TABLE IF NOT EXISTS stops (id INTEGER PRIMARY KEY, scope TEXT NOT NULL, reason TEXT NOT NULL,"
                     " attempt_id TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, resolved_at TEXT)")
        if conn.execute("SELECT 1 FROM design").fetchone():
            if _read_plan(conn) != plan:
                raise ValueError("Cannot change an existing campaign's provider budget")
        else:
            document = _json(plan)
            conn.execute("INSERT INTO design VALUES (1,?,?)", (document, _digest(document)))
            conn.executemany("INSERT INTO totals(seed) VALUES (?)", [(seed,) for seed in plan['seeds']])


def _stop_reason(conn, seed):
    row = conn.execute("SELECT reason FROM stops WHERE resolved_at IS NULL AND scope IN ('campaign', ?) ORDER BY id LIMIT 1",
                       (str(seed),)).fetchone()
    return row['reason'] if row else None


def _halt(conn, reason, attempt_id=None, scope='campaign'):
    conn.execute("INSERT INTO stops(scope, reason, attempt_id) VALUES (?,?,?)", (scope, reason, attempt_id))


def provider_code(data):
    error = data.get('error') if isinstance(data, dict) else None
    code = str(error.get('code', '')) if isinstance(error, dict) else ''
    return code if re.fullmatch(r'[0-9]{3,5}|insufficient_quota|invalid_api_key|insufficient_balance', code) else None


def _provider_stop(status, code, data):
    error = data.get('error')
    message = str(error.get('message', '') if isinstance(error, dict) else '').casefold()
    balance_failure = any(phrase in message for phrase in ('余额不足','已欠费','insufficient balance','insufficient quota','insufficient credit'))
    if status == 402 or code in {'1113', '1316', '1317', 'insufficient_balance', 'insufficient_quota'} or balance_failure:
        return 'provider_insufficient_balance_or_quota'
    if status in (401, 403) or code in {'1000', '1001', '1002', '1003', '1004', '1005', '1220', 'invalid_api_key'}:
        return 'provider_authentication_or_permission'
    if code in {'1308', '1309', '1310', '1311', '1313', '1314', '1315', '1318', '1319', '1320', '1321'}:
        return 'provider_account_limit'
    if not 200 <= status < 300 and status != 429 and status < 500:
        return f'provider_http_{status}'
    return None


def _tokens(data):
    usage = data.get('usage') if isinstance(data, dict) else None
    if not isinstance(usage, dict):
        return None
    counts = [usage.get(k) for k in ('prompt_tokens', 'completion_tokens', 'total_tokens')]
    if any(type(n) is not int or n < 0 for n in counts) or sum(counts[:2]) != counts[2]:
        return None
    return counts


class FormalBudget:
    def __init__(self, path, seed, stage):
        self.path, self.seed, self.stage = Path(path).resolve(), int(seed), stage
        if not self.path.is_file() or stage not in ('prefix', 'branches'):
            raise ValueError('A prepared formal budget and valid stage are required')
        with _connection(self.path) as conn:
            self.plan = _read_plan(conn)
        if self.seed not in self.plan['seeds']:
            raise ValueError('Seed is outside the formal budget')

    @classmethod
    def from_environment(cls):
        path = os.environ.get(DB_ENV)
        return cls(path, int(os.environ[SEED_ENV]), 'prefix') if path else None

    def check_open(self):
        with _connection(self.path) as conn:
            reason = _stop_reason(conn, self.seed)
        if reason:
            raise FormalBudgetStopped(reason)

    def _needs_first_response(self):
        with _connection(self.path) as conn:
            reason = _stop_reason(conn, self.seed)
            if reason:
                raise FormalBudgetStopped(reason)
            return not conn.execute('SELECT verified FROM authorization WHERE id=1').fetchone()[0]

    @asynccontextmanager
    async def attempt(self, body, request_sha256, source):
        """Hold an OS-released lock around the first real request, then reserve every send in SQLite."""
        if body.get('model') != MODEL or body.get('stream') or not isinstance(body.get('messages'), list):
            raise FormalBudgetStopped('Unsupported request for the frozen provider budget')
        maximum = body.get('max_tokens')
        if maximum is not None and (type(maximum) is not int or maximum <= 0 or maximum > MODEL_OUTPUT):
            raise FormalBudgetStopped('Unverified completion-token bound')
        # Context and output are reserved separately. This bound does not rely on an approximate tokenizer.
        reservation = MODEL_CONTEXT + (maximum or MODEL_OUTPUT)
        uid = uuid4().hex
        lock = None
        try:
            if self._needs_first_response():
                lock = os.open(str(self.path) + '.first-request.lock', os.O_CREAT | os.O_RDWR, 0o600)
                while True:
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        await asyncio.sleep(0.05)
            self._reserve(uid, reservation, request_sha256, source)
            try:
                yield uid
            except BaseException as exc:
                with _connection(self.path, write=True) as conn:
                    conn.execute("UPDATE attempts SET state='uncertain', transport_error=?, settled_at=CURRENT_TIMESTAMP "
                                 "WHERE id=? AND state='pending'", (type(exc).__name__, uid))
                raise
        finally:
            if lock is not None:
                os.close(lock)

    def _reserve(self, uid, tokens, request_sha256, source):
        with _connection(self.path, write=True) as conn:
            reason = _stop_reason(conn, self.seed)
            if reason:
                raise FormalBudgetStopped(reason)
            for scope, caps, predicate, args in ((str(self.seed), self.plan['per_seed'], 'WHERE seed=?', (self.seed,)),
                                                  ('campaign', self.plan['campaign'], '', ())):
                used = conn.execute('SELECT SUM(attempts),SUM(tokens) FROM totals '+predicate, args).fetchone()
                limits = ((used[0]+1, caps['http_attempts'], 'attempt'), (used[1]+tokens, caps['total_tokens'], 'token'),
                          (_cost(used[1]+tokens), Decimal(caps['cost_cny']), 'cost'))
                exceeded = next((name for total, cap, name in limits if total > cap), None)
                if exceeded:
                    reason = f'{scope}_{exceeded}_budget_limit'
                    _halt(conn, reason, scope=scope)
                    break
            if not reason:
                conn.execute("INSERT INTO attempts(id,seed,stage,source,request_sha256,state,token_charge) "
                             "VALUES (?,?,?,?,?,'pending',?)", (uid,self.seed,self.stage,source,request_sha256,tokens))
                conn.execute('UPDATE totals SET attempts=attempts+1,tokens=tokens+? WHERE seed=?', (tokens,self.seed))
        if reason:
            raise FormalBudgetStopped(reason)

    def settle(self, uid, status, body):
        """Persist provider evidence before propagating a terminal response to SDK/application retry loops."""
        data = body if isinstance(body, dict) else {}
        code = provider_code(data)
        reason = _provider_stop(status, code, data)
        counts = _tokens(data)
        ok = 200 <= status < 300
        rid = data.get('id')
        with _connection(self.path, write=True) as conn:
            old = conn.execute('SELECT state,token_charge FROM attempts WHERE id=? AND seed=? AND stage=?',
                               (uid,self.seed,self.stage)).fetchone()
            if not old or old['state'] != 'pending':
                raise ValueError('Provider response is missing its unique open reservation')
            duplicate = isinstance(rid, str) and conn.execute('SELECT 1 FROM attempts WHERE response_id=?', (rid,)).fetchone()
            choices = data.get('choices')
            has_choice = isinstance(choices, list) and choices and isinstance(choices[0], dict) and isinstance(choices[0].get('message'), dict)
            if ok and (not counts or not has_choice or data.get('model') != MODEL or not isinstance(rid,str) or not rid or duplicate):
                reason = 'invalid_or_duplicate_provider_receipt'
            if counts and counts[2] > old['token_charge']:
                reason = 'provider_exceeded_documented_context_limit'
            verified = bool(ok and not reason)
            charge = counts[2] if counts else old['token_charge']
            state = ('answered' if verified else 'invalid_receipt') if ok else 'error'
            receipt = ({k:data[k] for k in ('id','model','usage','choices','created','system_fingerprint') if k in data}
                       if ok else dict(code=code, usage=data.get('usage')))
            conn.execute('UPDATE attempts SET state=?,http_status=?,provider_code=?,response_id=?,prompt_tokens=?,'
                         'completion_tokens=?,token_charge=?,receipt=?,settled_at=CURRENT_TIMESTAMP WHERE id=?',
                         (state,status,code,rid if isinstance(rid,str) and not duplicate else None,
                          counts[0] if counts else None,counts[1] if counts else None,charge,_json(receipt),uid))
            conn.execute('UPDATE totals SET tokens=tokens+?,verified=verified+? WHERE seed=?',
                         (charge-old['token_charge'],int(verified),self.seed))
            if reason:
                _halt(conn, reason, uid)
            elif verified:
                conn.execute('UPDATE authorization SET verified=1 WHERE id=1 AND verified=0')
        if reason:
            raise FormalBudgetStopped(reason)

    def saved_reply(self, uid, source, request_sha256):
        with _connection(self.path) as conn:
            row = conn.execute("SELECT receipt FROM attempts WHERE id=? AND seed=? AND stage=? AND source=? "
                               "AND request_sha256=? AND state='answered'", (uid,self.seed,self.stage,source,request_sha256)).fetchone()
        return json.loads(row['receipt']) if row else None


def budget_status(path):
    with _connection(path) as conn:
        plan = _read_plan(conn)
        def summarize(seed=None, stage=None):
            filters, args = [], []
            for column, value in (('seed',seed),('stage',stage)):
                if value is not None:
                    filters.append(column+'=?')
                    args.append(value)
            where = ' WHERE '+' AND '.join(filters) if filters else ''
            row = conn.execute("SELECT COUNT(*), SUM(state='answered'), SUM(state='error'), SUM(state='pending'), "
                               "SUM(state IN ('uncertain','invalid_receipt')), SUM(prompt_tokens), SUM(completion_tokens), "
                               "SUM(token_charge) FROM attempts" + where, args).fetchone()
            attempts, success, errors, pending, uncertain, prompt, completion, charged = [v or 0 for v in row]
            confirmed = prompt+completion
            return dict(http_attempts=attempts, successes=success, http_errors=errors, pending_attempts=pending,
                        uncertain_or_invalid_attempts=uncertain, prompt_tokens=prompt, completion_tokens=completion,
                        confirmed_tokens=confirmed, confirmed_cost_upper_cny=format(_cost(confirmed),'f'),
                        uncertain_reserved_tokens=charged-confirmed, cost_upper_including_reservations_cny=format(_cost(charged),'f'),
                        stop_reason=_stop_reason(conn,seed))
        seeds = {}
        for seed in plan['seeds']:
            models = conn.execute("SELECT json_extract(receipt,'$.model'), json_extract(receipt,'$.system_fingerprint'), COUNT(*) "
                                  "FROM attempts WHERE seed=? AND state='answered' GROUP BY 1,2", (seed,))
            seeds[str(seed)] = dict(**summarize(seed), stages={s:summarize(seed,s) for s in ('prefix','branches')},
                                    returned_models=[dict(model=m,system_fingerprint=f,responses=n) for m,f,n in models])
        return dict(model=MODEL, currency='CNY', plan=plan, campaign=summarize(), seeds=seeds,
                    attempt_basis='Every physical send is reserved before dispatch. A crash in that interval can leave an unconfirmed reservation.',
                    stops=[dict(row) for row in conn.execute('SELECT * FROM stops ORDER BY id')])


def resume_provider(path):
    """After an operator resolves account access, reopen only that stop and retain its timestamp and receipt."""
    with _connection(path, write=True) as conn:
        _read_plan(conn)
        repaired = conn.execute("UPDATE stops SET resolved_at=CURRENT_TIMESTAMP WHERE resolved_at IS NULL AND "
                                "reason IN ('provider_authentication_or_permission','provider_insufficient_balance_or_quota','provider_account_limit')")
        if not repaired.rowcount:
            raise ValueError('No provider account stop is pending')
        conn.execute('UPDATE authorization SET verified=0 WHERE id=1')
