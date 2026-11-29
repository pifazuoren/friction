"""Compare archived and revised Plan acceptance on the same hours and unedited model answers."""
import argparse
from collections import Counter
import json
from pathlib import Path

from audit_pending_hours import require
from check_hourly_choice_evidence import exchanges
from check_hourly_intention_run import check_plan_calls, decode_received_plan
from proto.app_entry.intention_contract import NOTICEBOARD_TARGET_CONTRACT, TASK_DISPOSITION_VERSION
from proto.app_entry.planner import noticeboard_target_question
from proto.app_entry.wire import parse_compact_reply
from score_weekly_behavior import DAYS, read, route_details, traces


def decode(raw, previous, packet):
    if raw is None:
        return None
    try:
        return decode_received_plan(raw, previous, packet, compact=True)
    except ValueError:
        return None


def audit(folder):
    config = read(folder / "resolved_config.json")
    people = {p["agent_id"] for p in config["cohort"]}
    hours, _ = traces(folder, people)
    require(set(hours) == {(a, d, h) for a in people for d in DAYS for h in range(24)}, "incomplete week")
    history, revised, bare = Counter(), Counter(), Counter()
    unique_targets = set()
    for (person, _, _), events in sorted(hours.items()):
        route, packet, _, _ = route_details(events)
        require(bool(route), "missing executed hour")
        check_plan_calls(events, route)
        history["noticeboard_receipts"] += bool(route.get("noticeboard_result"))
        if packet is None:
            history["hours_without_plan_call"] += 1
            revised["upstream_no_plan"] += 1
            continue

        calls = exchanges(events, "app_plan", route)
        replies = [response.get("raw") for _, response, _ in calls]
        initial = replies[0]
        last_parse = calls[-1][2] or {}
        archived = last_parse.get("parsed")
        history["plan_calls"] += len(calls)
        history["accepted_hours"] += archived is not None
        if archived is not None:
            history["accepted_at_" + calls[-1][0]["phase"]] += 1

        options = [t for t in packet["actions"] if t.startswith("check_noticeboard@")]
        board_menu = packet["schema_version"] == TASK_DISPOSITION_VERSION and bool(options)
        require("noticeboard_target_contract" not in packet, "expected archived pre-fix packet")
        new_packet = dict(packet, noticeboard_target_contract=NOTICEBOARD_TARGET_CONTRACT) if board_menu else packet
        first_plan = decode(initial, None, new_packet)
        first_fields = parse_compact_reply(initial) if initial is not None else None
        missing_target = (first_fields or {}).get("action") == "check_noticeboard"
        if missing_target and len(options) == 1:
            bare["unique_first_answers"] += 1
            # Compare against the original contract's explicitly named action, including all scores and activity.
            explicit = json.dumps({**first_fields, "action": options[0]}, ensure_ascii=False)
            require(first_plan == decode(explicit, None, packet), "unique target changed other decision fields")
            if first_plan is not None:
                bare["accepted_with_identical_other_fields"] += 1
                unique_targets.add((person, packet["targets"][options[0].split("@")[1]]))
        elif missing_target and len(options) > 1:
            bare["ambiguous_first_answers"] += 1
            question = noticeboard_target_question(initial, new_packet)
            require(first_plan is None and question and question["repair_field"] == "noticeboard_target"
                    and question["actions"] == options, "ambiguous target was not left for clarification")

        result = first_plan
        if result is not None:
            revised["accepted_at_initial"] += 1
        else:
            if len(replies) == 2:
                result = decode(replies[1], initial, new_packet)
            if result is not None:
                revised["accepted_with_archived_repair"] += 1
            elif missing_target and len(options) > 1:
                revised["target_still_unspecified"] += 1
                bare["archived_followups_checked"] += len(replies) - 1
            else:
                revised["other_plan_failure"] += 1
        if archived is not None:
            require(archived == result, "previously accepted decision was changed")
            history["accepted_hours_unchanged"] += 1
        elif result is not None:
            require(missing_target and len(options) == 1 and first_plan is not None,
                    "unexpected new acceptance outside the target fix")

    require(sum(revised.values()) == len(hours), "hour counts do not close")
    offline_accepted = revised["accepted_at_initial"] + revised["accepted_with_archived_repair"]
    return dict(run=folder.name, archived_source_sha256=config["source_sha256"],
                noticeboard_target_contract=NOTICEBOARD_TARGET_CONTRACT, person_hours=len(hours),
                offline_accepted_hours=offline_accepted,
                historical=dict(history), revised_offline=dict(revised),
                bare_noticeboard=dict(bare, distinct_person_target_ids=len(unique_targets),
                                      people_with_unique_matches=len({person for person, _ in unique_targets})),
                execution="Each archived hour was decoded independently, using original answers and menus. Historical follow-ups came from the old prompt. No model calls, receipts or new trajectories were generated.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = audit(args.run_dir)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result["revised_offline"]))
