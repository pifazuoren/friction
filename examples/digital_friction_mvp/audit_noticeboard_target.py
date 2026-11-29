"""Test a single missing target suffix on archived first answers, without executing actions."""
import argparse
from collections import Counter
import json
from pathlib import Path

from check_hourly_choice_evidence import exchanges
from check_hourly_intention_run import decode_received_plan, request_payload
from proto.app_entry.wire import parse_compact_reply
from score_weekly_behavior import DAYS, read, route_details, traces


def decode_error(raw, previous, packet):
    try:
        decode_received_plan(raw, previous, packet, compact=True)
    except (ValueError, TypeError, KeyError) as error:
        return str(error)
    return None


def audit(folder):
    cohort = read(folder / "resolved_config.json")["cohort"]
    people = {p["agent_id"]: f"P{p['selected_rank']:02}" for p in cohort}
    hours, _ = traces(folder, people)
    expected = {(person, day, hour) for person in people for day in DAYS for hour in range(24)}
    if set(hours) != expected:
        raise ValueError("Expected all four days of hourly traces")
    counts = Counter()
    rows = []
    for (person, day, hour), events in sorted(hours.items()):
        route, packet, _, _ = route_details(events)
        if packet is None:
            continue
        options = [action for action in packet["actions"] if action.startswith("check_noticeboard@")]
        if not options:
            continue
        counts["hours_with_noticeboard_option"] += 1
        calls = exchanges(events, "app_plan", route)
        request, response, _ = calls[0]
        if request["phase"] != "initial":
            raise ValueError("Missing first Plan call")
        raw = response.get("raw", "")
        reply = parse_compact_reply(raw)
        if not reply or reply.get("action") != "check_noticeboard":
            continue
        counts["bare_first_answers"] += 1
        original_error = decode_error(raw, None, packet)
        if original_error is None:
            raise ValueError("Unexpected acceptance of a bare action by archived contract")
        row = dict(person=people[person], day=day, hour=hour, options=len(options),
                   original_error=original_error, executed=route.get("executed_choice"))
        rows.append(row)
        if len(options) != 1:
            counts["ambiguous_first_answers"] += 1
            continue
        counts["unique_target_first_answers"] += 1
        candidate = json.dumps({**reply, "action": options[0]}, ensure_ascii=False)
        row["single_edit_error"] = decode_error(candidate, None, packet)
        if row["single_edit_error"] is not None:
            continue
        counts["single_edit_accepted_as_first"] += 1
        if len(calls) > 1:
            repair = request_payload(calls[1][0])
            row["bare_action_locked_in_repair"] = repair["preserve"].get("action") == reply["action"]
            row["single_edit_error_as_repair"] = decode_error(candidate, raw, packet)
            counts["bare_action_locked_in_repair"] += row["bare_action_locked_in_repair"]
            counts["same_edit_rejected_as_repair"] += row["single_edit_error_as_repair"] is not None
    return dict(run=folder.name, counts=dict(counts), cases=rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = audit(args.run_dir)
    args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(result["counts"]))
