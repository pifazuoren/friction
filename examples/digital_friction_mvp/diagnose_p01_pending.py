"""Isolate the wording and position of one valid Plan action for the first simulated resident."""
import argparse
from collections import Counter, defaultdict
from copy import deepcopy
import json
import os
from pathlib import Path

from audit_hourly_confidence import decoded_status, write_json
from check_hourly_choice_evidence import request_payload
from run_login_value_pairs import MODEL, fingerprint, read_trace
from run_pending_cause_probes import jsonl, write_lines
from score_weekly_behavior import traces

ORIGINAL = "leave_pending 表示本小时先把待办留着，保留已有安排。"
REPHRASED = "leave_pending 表示本小时暂不处理待办，已有安排继续有效。"


def variations(request):
    body = request_payload(request)
    actions = body["actions"]
    if actions[0] != "leave_pending" or actions.count("leave_pending") != 1 or len(actions) < 2:
        raise ValueError("Expected leave_pending as the first legal action among multiple options")
    old = '"actions": ' + json.dumps(actions, ensure_ascii=False)
    new = '"actions": ' + json.dumps(actions[1:] + actions[:1], ensure_ascii=False)
    variants = {}
    for arm in ("control", "wording", "position"):
        messages = deepcopy(request["messages"])
        if arm != "control":
            role, before, after = ("system", ORIGINAL, REPHRASED) if arm == "wording" else ("user", old, new)
            msg, = [m for m in messages if m["role"] == role]
            if msg["content"].count(before) != 1 or after in msg["content"]:
                raise ValueError("Ambiguous single-field replacement")
            msg["content"] = msg["content"].replace(before, after)
            reverted = deepcopy(messages)
            content, = [m for m in reverted if m["role"] == role]
            content["content"] = content["content"].replace(after,before)
            if reverted != request["messages"]:
                raise ValueError("Unregistered change to a request")
        variants[arm] = messages
    return variants


def build(week, menu):
    hourly,_ = traces(week,{1})
    cases = []
    for day in range(4,8):
        req, = [r for r in hourly[1,day,9] if (r["kind"],r["module"],r.get("phase")) ==
                ("request","app_plan","initial")]
        cases.append((f"week-d{day}",day,req))
    expected = {fingerprint(req["messages"]) for _,_,req in cases}
    confirmed = set()
    for log in (week/"provider-http").glob("worker-*.jsonl"):
        events = jsonl(log)
        successful = {e["id"] for e in events if 200 <= e.get("status",0) < 300}
        for event in events:
            if event.get("event")=="send" and event["id"] in successful and event["model"]==MODEL:
                confirmed.add(fingerprint(event["messages"]))
    if not expected <= confirmed:
        raise ValueError("Original weekly messages lack successful matching provider sends")
    # The first prespecified repeat in the task-valued menu comparison.
    summary = json.loads((menu/"summary.json").read_text())
    slot, = [r for r in summary["results"] if (r["case"],r["condition"],r["repeat"]) == ("P01-D4-09","separate",1)]
    folder = menu/"trials"/slot["trial"]
    real_calls = json.loads((folder/"calls.json").read_text())
    req, = [r for r in read_trace(folder/"trace") if (r["kind"],r["module"],r.get("phase")) ==
            ("request","app_plan","initial")]
    if real_calls[0]["request"] != {k:req[k] for k in ("messages","parameters")}:
        raise ValueError("Stored menu Plan differs from the provider request")
    cases.append(("valued-d4",4,req))
    scheduled = []
    for label,day,req in cases:
        if req["model"] != MODEL or req["agent_id"]!=1 or req["talkingdata_day"]!=day or req["hour"]!=9:
            raise ValueError("Incorrect source request")
        variants = variations(req)
        for arm, messages in variants.items():
            for repeat in range(1,4):
                scheduled.append(dict(id=f"p01-{label}-{arm}-{repeat}", case_id=label, day=day, hour=9, arm=arm,
                                      repeat=repeat, model=MODEL, parameters=req["parameters"], messages=messages))
    return scheduled


def tally(rows):
    return dict(slots=len(rows), semantic_choices=dict(Counter(r["action"] for r in rows)),
                accepted_with_displayed_menu=sum(r["accepted_with_displayed_menu"] for r in rows),
                canonical_archive_accepted=sum(r["canonical_archive_accepted"] for r in rows),
                low_confidence=sum(r["low_confidence"] for r in rows))


def interpret(raw, displayed, reference):
    """Score the actual wire contract and the expressed decision without silently accepting menu changes."""
    as_displayed = decoded_status(raw, None, displayed)
    if (Counter(reference["actions"]) != Counter(displayed["actions"])
            or {**displayed,"actions":reference["actions"]} != reference):
        raise ValueError("The original menu cannot validate this presentation")
    as_archived = decoded_status(raw, None, reference)
    annotated_body = dict(reference)
    if "minimum_confidence" in annotated_body:
        annotated_body["low_confidence_threshold"] = annotated_body.pop("minimum_confidence")
        annotated_body["confidence_contract"] = "annotate_v1"
    return as_displayed, as_archived, decoded_status(raw, None, annotated_body)


def score(rows, folder):
    if jsonl(folder/"design.jsonl") != rows:
        raise ValueError("Design differs from original messages")
    delivered = jsonl(folder/"answers.jsonl")
    answers = {r["id"]:r for r in delivered}
    if len(answers)!=len(delivered) or set(answers)!={r["id"] for r in rows}:
        raise ValueError("Differing scheduled and observed slots")
    canonical = {r["case_id"]:request_payload(r) for r in rows if r["arm"]=="control"}
    results, by_case, by_arm, usage = [], defaultdict(list), defaultdict(list), Counter()
    response_ids = set()
    for row in rows:
        ans = answers[row["id"]]
        wire, = json.loads((folder/"wire"/(row["id"]+".json")).read_text())
        request = {k:row[k] for k in ("messages","parameters")}
        if (wire["request"] != request or not wire["dispatched"]
                or ans["request_sha256"] != wire["request_sha256"] or wire["request_sha256"] != fingerprint(request)):
            raise ValueError("Response does not match its input")
        if "error" not in ans:
            if (wire["state"]!="answered" or wire["model"]!=MODEL or ans["raw"]!=wire["raw"]
                    or ans["usage"]!=wire["usage"] or ans["response_id"]!=wire["response_id"]
                    or ans["response_id"] in response_ids):
                raise ValueError("Response differs from provider receipt")
            response_ids.add(ans["response_id"])
        original, canonical_result, annotated = interpret(
            ans.get("raw",""), request_payload(row), canonical[row["case_id"]])
        result = {k:row[k] for k in ("case_id","arm","day","hour","repeat")}
        result.update(action=annotated.get("action","unmeasured"), accepted_with_displayed_menu=original["valid"],
                      displayed_rejection=original.get("error"), canonical_archive_accepted=canonical_result["valid"],
                      confidence=annotated.get("confidence"), low_confidence=annotated.get("low_confidence",False),
                      error=ans.get("error") or annotated.get("error"), request_sha256=ans["request_sha256"])
        results.append(result)
        by_case[row["case_id"],row["arm"]].append(result)
        by_arm[row["arm"]].append(result)
        usage.update({k:v for k,v in ans.get("usage",{}).items() if k in ("prompt_tokens","completion_tokens","total_tokens")})
    return dict(original=ORIGINAL, rephrased=REPHRASED, position="Only moved leave_pending from first to last in actions.",
                decoding="First test the request as displayed. Separately decode the same answer with the original action order after verifying equality of the action multiset and all other body fields. No request is executed in the simulation.",
                old_threshold="Historical decoder run separately; all semantically valid low scores count as expressed choices.",
                requests=len(rows), usage=dict(usage), by_case={f"{k[0]}/{k[1]}":tally(v) for k,v in by_case.items()},
                by_arm={k:tally(v) for k,v in by_arm.items()}, decisions=results)


if __name__ == "__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("mode",choices=("build","score"))
    for key in ("week","menu","working"):
        cli.add_argument(key,type=Path)
    cli.add_argument("--output",type=Path)
    args=cli.parse_args()
    os.umask(0o077)
    rows = build(args.week,args.menu)
    if args.mode=="build":
        args.working.mkdir(parents=True,exist_ok=True)
        design=args.working/"design.jsonl"
        if design.exists() and jsonl(design) != rows:
            raise ValueError("Stored design differs")
        write_lines(design,rows)
    else:
        if not args.output:
            cli.error("score needs --output")
        write_json(args.output,score(rows,args.working))
