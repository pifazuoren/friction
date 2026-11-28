"""Revalidate archived Plan answers with the original contract and today's production decoder. Offline."""
import argparse
from collections import Counter
from pathlib import Path
import json

from check_hourly_choice_evidence import exchanges
from check_hourly_intention_run import check_plan_calls, decode_received_plan
from proto.app_entry.wire import parse_compact_reply
from score_weekly_behavior import digest, read, route_details, traces


def decoded_status(raw, previous, body):
    try:
        plan = decode_received_plan(raw, previous, body, compact=True)
    except (ValueError, TypeError, KeyError) as error:
        return dict(valid=False, error=str(error))
    return dict(valid=True, action=plan["intent"]["kind"], confidence=plan["confidence"],
                perceived_control=plan["perceived_control"], low_confidence=plan.get("low_confidence", False))


def write_json(path, value):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)+"\n", encoding="utf-8")


def audit(folder):
    ids = {p["agent_id"]: f"P{p['selected_rank']:02}" for p in read(folder/"resolved_config.json")["cohort"]}
    hourly, _ = traces(folder, ids)
    failed, recovered, original_valid = [], Counter(), 0
    for (actor, day, hour), events in sorted(hourly.items()):
        route, body, _, _ = route_details(events)
        check_plan_calls(events, route)
        if not route["technical_failure"]:
            original_valid += 1
            continue
        if not body or body.get("confidence_contract") is not None:
            raise ValueError("Expected ranked historical compact decisions with unversioned confidence gate")
        replies = []
        original = None
        for request, response, parsed in exchanges(events, "app_plan", route):
            raw = response["raw"]
            wire = parse_compact_reply(raw) or {}
            old = decoded_status(raw, original, body)
            annotated = dict(body, confidence_contract="annotate_v1")
            annotated["low_confidence_threshold"] = annotated.pop("minimum_confidence")
            new = decoded_status(raw, original, annotated)
            if old["valid"] != (parsed["status"] in {"ok", "ok_repaired"}):
                raise ValueError("Historical parse differs from archived confidence contract")
            replies.append(dict(phase=request["phase"], messages_sha256=digest(request["messages"]),
                                reply_sha256=digest(raw), recorded_status=parsed["status"], wire_action=wire.get("action"),
                                wire_confidence=wire.get("confidence"), wire_perceived_control=wire.get("perceived_control"),
                                original_contract=old, annotation_contract=new))
            original = raw
            recovered[(request["phase"], "valid" if new["valid"] else new["error"])] += 1
        failed.append(dict(person=ids[actor], day=day, hour=hour,
                           original_technical_failure=route["technical_failure"], original_task_started=route["task_started"],
                           original_executed_choice=route["executed_choice"], answers=replies))
    return dict(group=folder.name, method="Same stored wire replies. Exact legacy decoder and annotation decoder with archived menu, target, score, clock and repair locks. No execution or imputation.",
                original_hours=len(hourly), original_valid_hours=original_valid, original_technical_failures=len(failed),
                revalidation_by_phase={f"{phase}/{outcome}":n for (phase,outcome),n in sorted(recovered.items())},
                offline_requests=0, offline_tokens=0, failed_hours=failed)


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("output", type=Path)
    args=parser.parse_args()
    result=audit(args.run_dir)
    write_json(args.output, result)
    print(json.dumps({k:v for k,v in result.items() if k!="failed_hours"}, ensure_ascii=False))
