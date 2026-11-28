"""Seal and score-independent dispatch of three targeted, single-stage person-level diagnostics."""
import argparse
import asyncio
from collections import Counter, defaultdict
import fcntl
from getpass import getpass
import json
import os
from pathlib import Path
import random
import re

import httpx

from run_habit_execution_probe import digest, write_json
from run_login_value_pairs import Journal, MODEL, fingerprint


def jsonl(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def write_lines(path, rows):
    tmp = path.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False, allow_nan=False) + "\n" for r in rows))
    tmp.replace(path)


def design(base):
    cases = defaultdict(dict)
    records, inputs = {}, {}
    for person, expected, arms in [
        ("p01", 45, {"control", "wording", "position"}),
        ("p02", 24, {"control", "treatment"}),
        ("p03", 24, {"control", "treatment"}),
    ]:
        source = base / person / "design.jsonl"
        inputs[person] = digest(source)
        rows = jsonl(source)
        if len(rows) != expected:
            raise ValueError(f"{person}: incomplete design")
        for r in rows:
            key = r["id"]
            if (not re.fullmatch(r"[A-Za-z0-9_-]{1,110}", key) or key in records or
                    r["model"] != MODEL or r["arm"] not in arms or r["repeat"] not in (1,2,3)):
                raise ValueError(f"Duplicate or invalid decision in {person}")
            case = person, r["day"], r["hour"], r.get("case_id", ""), r["repeat"]
            if r["arm"] in cases[case]:
                raise ValueError(f"Duplicate arm in {case}")
            cases[case][r["arm"]] = key
            records[key] = person, r
        if any(set(v) != arms for k,v in cases.items() if k[0] == person):
            raise ValueError(f"Unmatched comparison for {person}")
    # Every repeat includes all cases and all their arms. Interleave arms within a repeat.
    rng = random.Random(2026112903)
    order = []
    for repeat in range(1,4):
        blocks = []
        for case, matched in sorted(cases.items()):
            if case[-1] == repeat:
                block = list(sorted(matched.values()))
                rng.shuffle(block)
                blocks.append(block)
        for phase in range(3):
            rng.shuffle(blocks)
            order.extend(b[phase] for b in blocks if phase < len(b))
    if len(order) != len(set(order)) or set(order) != records.keys() or len(order) != 93:
        raise ValueError("Could not produce the registered 93 distinct calls")
    return records, dict(order=order, model=MODEL, design_sha256=inputs, max_http_requests=93,
                         dispatch_source_sha256=digest(Path(__file__)), journal_source_sha256=digest(Path(JournalFile)))


JournalFile = Path(__file__).with_name("run_login_value_pairs.py")


async def run(base, live):
    records, seal = design(base)
    seal_file = base/"dispatch-design.json"
    if seal_file.exists():
        if json.loads(seal_file.read_text()) != seal:
            raise ValueError("The sealed study differs from the requested design")
    elif live:
        raise ValueError("Run check before dispatch")
    else:
        write_json(seal_file, seal)
    if not live:
        print("Design verified:", len(records), "slots and zero external requests")
        return
    credential = getpass("智谱 API Key（本机隐藏输入）：")
    if not credential:
        raise ValueError("No key supplied")
    by_person, ids, usage = defaultdict(list), set(), Counter()
    total_dispatched = 0
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as http:
        for key in seal["order"]:
            person, row = records[key]
            folder = base/person/"wire"
            folder.mkdir(exist_ok=True)
            journal = Journal(http, credential, folder/f"{key}.json")
            request = dict(messages=row["messages"], parameters=row["parameters"])
            if len(journal.calls)>1 or (journal.calls and journal.calls[0]["request"] != request):
                raise ValueError("Existing slot belongs to another request")
            if not journal.calls:
                try:
                    await journal.atext_request(row["messages"], **row["parameters"])
                except Exception:
                    if not journal.calls or journal.calls[0].get("state") != "error":
                        raise
            call, = journal.calls
            if not call["dispatched"] or call["request_sha256"] != fingerprint(request):
                raise ValueError("Unverified dispatch")
            total_dispatched += 1
            result = dict(id=key, request_sha256=call["request_sha256"])
            if call["state"] == "answered":
                if call["response_id"] in ids or call["model"] != MODEL:
                    raise ValueError("Duplicate or incorrect model response")
                ids.add(call["response_id"])
                result.update(raw=call["raw"], response_id=call["response_id"], usage=call["usage"])
                usage.update({k:call["usage"][k] for k in ("prompt_tokens","completion_tokens","total_tokens")})
            elif call["state"] == "error":
                result.update(error=call["error_type"], http_status=call.get("http_status"))
            else:
                raise ValueError("A prior interrupted dispatch needs reconciliation")
            by_person[person].append(result)
            write_lines(base/person/"answers.jsonl", by_person[person])
            if result.get("http_status") in (401,403,429):
                raise ValueError(f"Provider denied dispatch ({result['http_status']}); stopped")
            if total_dispatched % 10 == 0:
                print(total_dispatched, "of", len(records), flush=True)
    write_json(base/"receipt.json", dict(dispatched=total_dispatched, answered=len(ids),
        failed=total_dispatched-len(ids), model=MODEL, usage=dict(usage), seal_sha256=digest(seal_file)))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=("check","online"))
    cli.add_argument("base",type=Path)
    args = cli.parse_args()
    os.umask(0o077)
    with (args.base/"run.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        asyncio.run(run(args.base, args.action=="online"))
