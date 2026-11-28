"""Probe the first and last decisions on P03's unfinished login on days 5–7."""
from argparse import ArgumentParser
from collections import Counter
from datetime import datetime
from getpass import getpass
import hashlib
from itertools import permutations
import json
import os
from pathlib import Path
import random
from uuid import uuid4

from proto.retry_review import OPTIONAL_RETRY_REVIEW_VERSION, RETRY_REVIEW_VERSION, parse_review_time, retry_review_dialog
from run_strategy_memory_pairs import ENDPOINT, MODEL


ARMS = {"baseline": RETRY_REVIEW_VERSION, "optional": OPTIONAL_RETRY_REVIEW_VERSION, "repeat": RETRY_REVIEW_VERSION}


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def slot(stamp):
    return (stamp["day"] - 1) * 24 + stamp["hour"]


def design(folder):
    requests = []
    for path in sorted((folder / "trace").glob("*.jsonl")):
        for line in path.open(encoding="utf-8"):
            r = json.loads(line)
            if (r["module"], r["kind"], r["agent_id"]) == ("retry_review", "request", 3) and 5 <= r["talkingdata_day"] <= 7:
                requests.append(r)
    if len(requests) != 26 or len({r["opportunity_id"] for r in requests}) != 1:
        raise ValueError("Expected the frozen pilot's 26 retry appointments on the same unfinished P03 task")
    cases = {}
    for day in (5, 6, 7):
        by_day = sorted((r for r in requests if r["talkingdata_day"] == day), key=lambda r: r["hour"])
        for r in (by_day[0], by_day[-1]):
            key = f"D{day}-{r['hour']:02d}"
            packet = json.loads(r["messages"][1]["content"])
            if key in cases or r["model"] != MODEL or r["phase"] != "initial":
                raise ValueError("Duplicate decision or unexpected model request")
            if r["messages"] != retry_review_dialog(packet):
                raise ValueError("Baseline prompt does not exactly match the actual request")
            case = {"parameters": r["parameters"], "packet": packet}
            cases[key] = case
    orders = list(permutations(ARMS))
    rng = random.Random(731)
    rng.shuffle(orders)
    schedule = []
    for phase in range(3):
        batch = [(key, order[phase]) for key, order in zip(cases, orders)]
        rng.shuffle(batch)
        for key, arm in batch:
            dialog = retry_review_dialog(cases[key]["packet"], version=ARMS[arm])
            schedule.append(dict(case=key, arm=arm, initial_messages_sha256=fingerprint(dialog)))
    if len(schedule) != 18:
        raise ValueError("Expected six appointments and three independent answers per appointment")
    return cases, schedule


def persist(path, data):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def summarize(results):
    rows = []
    for name in sorted({r["case"] for r in results}):
        choices = {r["arm"]: r for r in results if r["case"] == name}
        baseline = choices["baseline"]
        row = {"case": name, "choices": {arm: {k: r[k] for k in ("status", "review_at", "lag_hours", "initial_messages_sha256")}
                                          for arm, r in choices.items()}}
        for arm in ("optional", "repeat"):
            b = choices[arm]
            valid = all(r["status"] in ("no_reminder", "scheduled") for r in (baseline, b))
            row[arm + "_changed"] = ((baseline["status"], baseline["review_at"]) != (b["status"], b["review_at"])) if valid else None
            row[arm + "_minus_baseline_hours"] = (
                b["lag_hours"] - baseline["lag_hours"] if b["status"] == baseline["status"] == "scheduled" else None
            )
        rows.append(row)
    return {"model": MODEL, "person": "P03", "num_distinct_tasks": 1, "http_requests": len(results),
            "applied_to_future_hours": False, "counts_by_arm": {arm: dict(Counter(r["status"] for r in results if r["arm"] == arm))
                                                                 for arm in ARMS}, "cases": rows}


def run(folder, dest):
    import httpx
    from openai import OpenAI

    os.umask(0o077)
    cases, schedule = design(folder)
    dest.mkdir(mode=0o700, parents=True, exist_ok=False)
    persist(dest / "design.json", {"source": folder.name, "person": "P03", "case_selection": "first and last daily decisions on days 5–7",
                                   "order_seed": 731, "schedule": schedule})
    print(f"Verified {len(cases)} frozen cases and {len(schedule)} requests. Results: {dest}", flush=True)
    key = os.environ.get("ZHIPUAI_API_KEY") or getpass("智谱 API Key（隐藏输入）：")
    if not key:
        raise ValueError("Missing API key")
    results = []
    with OpenAI(api_key=key, base_url=ENDPOINT, max_retries=0,
                http_client=httpx.Client(trust_env=False)) as client, (dest / "exchanges.jsonl").open("x", encoding="utf-8") as out:
        for index, spec in enumerate(schedule, 1):
            case, arm = cases[spec["case"]], spec["arm"]
            packet, params = case["packet"], case["parameters"]
            wire = retry_review_dialog(packet, version=ARMS[arm])
            if fingerprint(wire) != spec["initial_messages_sha256"]:
                raise RuntimeError("Data or production prompt changed after preflight")
            raw = None
            private = {"messages": wire, "parameters": params}
            try:
                reply = client.chat.completions.create(model=MODEL, messages=wire, temperature=params["temperature"],
                                                       max_tokens=params["max_tokens"], timeout=params["timeout"])
            except Exception as exc:
                private.update(error_type=type(exc).__name__, http_status=getattr(exc, "status_code", None))
                status = "request_error"
            else:
                raw = reply.choices[0].message.content if reply.choices else None
                private.update(response_id=reply.id, model=reply.model, finish_reason=reply.choices[0].finish_reason if reply.choices else None,
                               raw=raw, usage=reply.usage.model_dump() if reply.usage else None)
                status = "wrong_model" if reply.model != MODEL else "invalid_response"
            answer = None
            if status == "invalid_response":
                answer = parse_review_time(raw, slot(packet["earliest"]), slot(packet["latest"]), version=ARMS[arm])
            when = None
            if answer is not None:
                _, when = answer
                status = "scheduled" if when is not None else "no_reminder"
            day_hour = {"day": when // 24 + 1, "hour": when % 24} if when is not None else None
            row = dict(**spec, status=status, review_at=day_hour, lag_hours=when - slot(packet["now"]) if when is not None else None)
            out.write(json.dumps({**row, **private}, ensure_ascii=False) + "\n")
            out.flush()
            results.append(row)
            print(f"{index}/{len(schedule)}  {spec['case']}  {arm}  {status}", flush=True)
    persist(dest / "summary.json", summarize(results))


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--dest", type=Path)
    args = parser.parse_args()
    dest = args.dest or args.source.parents[1] / "retry_reminder_pairs" / (datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid4().hex[:6])
    run(args.source.resolve(), dest.resolve())
