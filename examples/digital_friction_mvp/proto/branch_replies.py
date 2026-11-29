"""Record and reuse model answers for controlled branches of the day-3 digital experiment."""
from __future__ import annotations

from collections import Counter
from contextvars import ContextVar
from functools import wraps
import hashlib
import json
import os
from pathlib import Path

from .llm_trace import LLMRunInterrupted

_ACTOR = ContextVar("branch_model_actor", default=None)


def _json(item):
    return json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(item):
    return hashlib.sha256(_json(item).encode()).hexdigest()


def _identified(method, agent_id):
    @wraps(method)
    async def wrapped(*args, **kwargs):
        token = _ACTOR.set(agent_id)
        try:
            return await method(*args, **kwargs)
        finally:
            _ACTOR.reset(token)
    return wrapped


class BranchReplies:
    def __init__(self, path, *, replay, clock, original, match=False):
        self.path = Path(path)
        self.replay = replay
        self.match = match
        self.clock = clock
        self.original = original
        self.saved = {}
        self.occurrences = Counter()
        self.used = set()
        self.fault = None
        self.live = self.errors = 0
        self.exchange_hashes = []
        if replay or match:
            rows = [json.loads(line) for line in self.path.read_bytes().splitlines()]
            if not rows or rows[-1].get("completed_requests") != len(rows) - 1:
                raise ValueError("The branch reply recording is incomplete")
            for row in rows[:-1]:
                key = (row["key"], row["occurrence"])
                fingerprint = _digest(row["request"])
                identity = _digest([int(row["agent_id"]), int(row["day"]), float(row["tick"]), fingerprint])
                if key in self.saved or row["request_sha256"] != fingerprint or row["key"] != identity:
                    raise ValueError("Corrupt or duplicate recorded branch request")
                self.saved[key] = row
            if rows[-1].get("records_sha256") != _digest(sorted(_digest(row) for row in self.saved.values())):
                raise ValueError("Branch replies do not match the finalized recording")
        else:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(fd)

    def _append(self, row):
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(_json(row) + "\n")

    def _fail(self, message):
        self.fault = self.fault or message
        raise LLMRunInterrupted(self.fault)

    async def request(self, dialog, **parameters):
        day, tick = self.clock()
        if day < 3:
            if self.replay or self.match:
                self._fail("A restored run requested a model answer before day 4")
            return await self.original(dialog, **parameters)
        actor = _ACTOR.get()
        if actor is None:
            self._fail("Cannot attribute a post-boundary model request to a resident or family member")
        request = dict(messages=dialog, parameters=parameters)
        fingerprint = _digest(request)
        key = _digest([int(actor), int(day), float(tick), fingerprint])
        self.occurrences[key] += 1
        pos = (key, self.occurrences[key])
        if self.replay or self.match:
            row = self.saved.get(pos)
            if row is not None and row["request"] == request:
                self.used.add(pos)
                if self.match:
                    self.exchange_hashes.append(_digest(row))
                return row["reply"]
            if self.replay:
                self._fail(f"Unmatched model request for agent {actor} on day {day + 1} at tick {tick} ({fingerprint[:12]})")
        self.live += 1
        try:
            reply = await self.original(dialog, **parameters)
        except Exception:
            self.errors += 1
            if self.match:
                raise
            self._fail("A provider error prevented an exact unchanged-branch comparison")
        if not isinstance(reply, str):
            self.errors += 1
            self._fail("The digital branch test expects text model responses")
        row = dict(key=key, occurrence=pos[1], agent_id=actor, day=day, tick=tick, request=request,
                   request_sha256=fingerprint, reply=reply)
        if self.match:
            self.exchange_hashes.append(_digest(row))
        else:
            self._append(row)
            self.saved[pos] = row
        return reply

    def finish(self, *, prefix_checkpoint=None):
        stop = {}
        if prefix_checkpoint is not None:
            if self.replay or self.match or self.saved or self.live or self.clock() != (3, 1):
                raise ValueError("A prefix-only tape must stop before the first Day 4 exchange")
            checkpoint = json.loads(Path(prefix_checkpoint).read_bytes())
            data = checkpoint["data"]
            group = os.environ["PARALLEL_GROUP_NAME"]
            if (checkpoint["sha256"] != _digest(data) or data["parent_group"] != group or
                    data["engine"]["steps"] != 72 or data["engine"]["tick"] != 72 * 3600 + 1):
                raise ValueError("Unverified native Day 3 boundary for the empty recording")
            stop = dict(stopped_at_step=72, group=group, checkpoint_sha256=checkpoint["sha256"])
        if self.fault or not (self.saved or stop):
            raise ValueError(self.fault or "No post-boundary model requests were recorded")
        responses_hash = _digest(sorted(_digest(row) for row in self.saved.values()))
        if self.replay:
            if self.used != set(self.saved):
                raise ValueError(f"Restored branch consumed {len(self.used)} of {len(self.saved)} recorded responses")
        elif not self.match:
            self._append(dict(completed_requests=len(self.saved), records_sha256=responses_hash))
        trace = os.getenv("PROTO_LLM_TRACE_DIR")
        if trace:
            receipt = dict(mode="replay" if self.replay else "record", records_sha256=responses_hash,
                           verified_model_exchanges=len(self.saved), **stop)
            if self.match:
                receipt = dict(mode="match", records_sha256=responses_hash, baseline_records=len(self.saved),
                               reused=len(self.used), live=self.live, errors=self.errors,
                               branch_exchanges_sha256=_digest(sorted(self.exchange_hashes)))
            with (Path(trace).parent / "day4_model_replies.json").open("x", encoding="utf-8") as out:
                json.dump(receipt, out, indent=2)


def attach_branch_replies(simulation):
    """Strict replay never dispatches. Matched branches dispatch only when exact reuse is impossible."""
    record = os.getenv("PROTO_BRANCH_RECORD_REPLIES")
    replay = os.getenv("PROTO_BRANCH_REPLAY_REPLIES")
    match = os.getenv("PROTO_BRANCH_MATCH_REPLIES")
    if not any((record, replay, match)):
        return None
    if sum(bool(path) for path in (record, replay, match)) != 1:
        raise ValueError("Choose a single branch reply transport")
    llm = simulation.llm
    tape = BranchReplies(record or replay or match, replay=bool(replay), match=bool(match), clock=simulation.environment.get_datetime,
                         original=llm.atext_request)
    for agent in simulation._id2agent.values():
        if agent.llm is not llm:
            raise ValueError("The experiment requires one shared model transport")
        for name in ("run", "do_survey", "do_interview"):
            method = getattr(agent, name, None)
            if method is not None:
                setattr(agent, name, _identified(method, agent.id))
    llm.atext_request = tape.request
    return tape
