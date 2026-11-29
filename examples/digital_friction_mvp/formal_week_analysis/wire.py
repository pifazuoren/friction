"""Match resident trace messages and replies with dispatched model receipts before scoring memory."""

from collections import defaultdict, deque
from proto.llm_trace import _redact
from run_login_value_pairs import fingerprint
from score_clinic_delay_week import lines
from formal_week_analysis.evidence import ensure


def wire_key(messages, raw, secrets=()):
    return fingerprint([_redact(messages, secrets), _redact(raw, secrets)])


def match_calls(events, wire):
    linked = 0
    for rows in events.values():
        answered = {e["call_id"]: e["raw"] for e in rows if e["kind"] == "response"}
        for e in rows:
            if e["kind"] != "request":
                continue
            if e["call_id"] not in answered:
                ensure(
                    any(r["kind"] == "error" and r.get("call_id") == e["call_id"] for r in rows),
                    "Native request lacks a transport result",
                )
                continue
            fingerprint_ = wire_key(e["messages"], answered[e["call_id"]])
            ensure(wire.get(fingerprint_), "Model request/reply missing from actual dispatch receipts")
            e["verified_wire_source"] = wire[fingerprint_].popleft()
            linked += 1
    return linked


def link_prefix(source, events, devices):
    wire = defaultdict(deque)
    sent = {}
    verified = {}
    for path in sorted((source / "provider-http").glob("worker-*.jsonl")):
        for row in lines(path):
            uid = row["id"]
            if row["event"] == "send":
                ensure(uid not in sent, "Duplicate prefix HTTP dispatch")
                sent[uid] = row
            elif row["event"] == "response" and row["status"] == 200:
                ensure(
                    uid in sent and uid not in verified and row["response_id"],
                    "Unpaired prefix model response",
                )
                verified[uid] = row["response_id"]
                # Uninstrumented native surveys may use tool calls with no assistant text.
                for choice in row.get("choices", []):
                    raw = choice["message"].get("content")
                    if isinstance(raw, str):
                        k = wire_key(sent[uid]["messages"], raw, tuple(devices))
                        wire[k].append(
                            dict(
                                origin="prefix_provider",
                                dispatch_id=uid,
                                provider_response_id=row["response_id"],
                            )
                        )
    count = match_calls(events, wire)
    return dict(
        physical_sends=len(sent), confirmed_provider_answers=len(verified), matched_native_calls=count
    )


def offline_answers(run):
    path = run / "transport/offline-fixture-replies.jsonl"
    physical = run / "transport/physical.jsonl"
    ensure(not physical.is_file() or not physical.stat().st_size, "Paid dispatch in an offline study")
    answers = {}
    for r in lines(path) if path.is_file() else ():
        ensure(
            r["mode"] == "offline_rehearsal" and r["source_id"] not in answers,
            "Ambiguous offline fixture reply",
        )
        answers[r["source_id"]] = r
    return answers


def link_lane(path, events, day, hour, arm, fixtures=None):
    wire = defaultdict(deque)
    for r in lines(path / "exchanges.jsonl"):
        ensure(
            (r["arm"], r["day"], r["hour"], r["lane"]) == (arm, day, hour, "main")
            and r["request_sha256"] == fingerprint(r["request"]),
            "Logical dispatch identity or messages changed",
        )
        if fixtures is not None:
            answer = fixtures.get(r["source_id"], {})
            expected_origin = "offline_fixture" if answer.get("arm") == arm else "offline_shared"
            ensure(
                r["origin"] == expected_origin
                and answer.get("request_sha256") == r["request_sha256"]
                and r["raw"] == answer.get("raw"),
                "Offline logical reply has no matching fixture dispatch",
            )
        k = wire_key(r["request"]["messages"], r["raw"])
        wire[k].append(dict(origin=r["origin"], source_id=r["source_id"], request_sha256=r["request_sha256"]))
    return match_calls(events, wire)
