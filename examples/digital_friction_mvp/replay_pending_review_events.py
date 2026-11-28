"""Replay both scheduling policies with the same archived publications, activity and answers."""

import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from unittest.mock import patch
from uuid import UUID

from audit_hourly_confidence import write_json
from audit_pending_hours import activity_export, require
from proto.hourly_intention import IntentionLedger
from proto.models import DigitalTask
from score_weekly_behavior import digest, read, route_details, traces


def load_templates(folder, database):
    manifest, = read(folder / f"exp_group_manifest_{folder.name}.json")
    experiment = str(UUID(manifest["exp_id"])).replace("-", "_")
    table = f"as_{experiment}_mvp_status"
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        rows = conn.execute(f"SELECT agent_id, day, status_json FROM {table} WHERE day IN (3, 7)")
        snapshots = {(actor, day): json.loads(blob)["proto_goal_state_json"] for actor, day, blob in rows}
    return snapshots


def person_hours(actor, hours, activities, snapshots, policy):
    ledger = IntentionLedger(snapshots[actor, 3])
    historical_offers = snapshots[actor, 7]["opportunities"]
    require(not ledger.state["opportunities"], "Expected a baseline without outstanding offers")
    seen = set()
    retained = set()
    output = []
    previous_counts = previous_action = None
    for day in range(4, 8):
        for hour in range(24):
            events = hours[actor, day, hour]
            route, packet, _, _ = route_details(events)
            now = (day - 1) * 24 + hour
            require(route["monotonic_sim_hour"] == now and packet is not None and not route["task_started"]
                    and route["goal_state_before"] is None and route["goal_state_after"] is None,
                    "This replay requires an archived route with no task execution")
            published = [e for e in events if e["kind"] == "opportunity_published"]
            for event in published:
                oid = event["opportunity_id"]
                template = historical_offers[oid]["template"]
                require(event["task_id"] == template["task_id"] and event["offered_at_sim_hour"] == now,
                        "Archive and task template disagree")
                offer = ledger.publish(
                    DigitalTask.from_dict(template), source=event["source"], sim_hour=now,
                    required_channel=event["required_channel"], known_deadline_sim_hour=event["known_deadline_sim_hour"],
                )
                require(all(event[key] == value for key, value in offer.items()),
                        "Rebuilt publication differs from the archived offer")
            prior = route["previous_activity"]
            if output:
                if previous_counts is None:
                    require(prior is None, "A missing ordinary activity was used as evidence of a channel opening")
                else:
                    require(prior == dict(sim_hour=now - 1, choice=previous_action, app_context_counts=previous_counts),
                            "Recent app cue differs from previous executed activity")
            ledger.expire(now)
            ledger.observe_cues(now, helper_available=route["helper_available"], previous_activity=prior)
            visible = ledger.visible(now)
            ids = [o["opportunity_id"] for o in visible]
            archive_ids = [o["opportunity_id"] for o in packet["inputs"]["available_opportunities"]]
            require(len(set(ids)) == len(ids) and set(ids) <= set(archive_ids), "Unseen or duplicate offer")
            require(policy != "every_hour" or ids == archive_ids, "Original schedule differs from archive")
            action = route["executed_choice"]
            previous_action = action
            previous_counts = activities[actor, day, hour]
            if archive_ids:
                require(action == "leave_pending" or action is None and route["technical_failure"],
                        "This archive does not hold behavior fixed at leave-pending or technical missing")
            if ids:
                if action == "leave_pending":
                    ledger.apply({"kind": action}, sim_hour=now)
                else:
                    ledger.mark_cues_unanswered()
            cues = {o["opportunity_id"]: o.get("reconsideration_cues", []) for o in visible}
            cues = {oid: items for oid, items in cues.items() if items}
            output.append(dict(day=day, hour=hour, presented=ids, new=sorted(set(ids) - seen),
                               previously_retained=sorted(set(ids) & retained),
                               archived_presented=archive_ids, archived_action=action, cues=cues))
            seen.update(ids)
            if action == "leave_pending":
                retained.update(ids)
    require(seen == set(historical_offers) == set(ledger.state["opportunities"]), "A real task was lost")
    return output


def summarize(rows):
    first = sum(len(r["new"]) for r in rows)
    presentations = sum(len(r["presented"]) for r in rows)
    return dict(hours=len(rows), hours_with_presentations=sum(bool(r["presented"]) for r in rows),
                tasks=first, task_presentations=presentations, repeated_task_presentations=presentations - first,
                presentations_after_executed_retain=sum(len(r["previously_retained"]) for r in rows),
                presentations_with_review_event=sum(len(r["cues"]) for r in rows),
                hours_with_archived_missing_answer=sum(bool(r["presented"]) and r["archived_action"] is None for r in rows),
                reasons=dict(Counter(c["kind"] for r in rows for cues in r["cues"].values() for c in cues)))


def replay(folder, database):
    cfg = read(folder / "resolved_config.json")
    people = {p["agent_id"]: f"P{p['selected_rank']:02d}" for p in cfg["cohort"]}
    hourly, _ = traces(folder, people)
    activities = activity_export(folder)
    snapshots = load_templates(folder, database)
    result = {}
    for policy in ("every_hour", "event_v1"):
        with patch.dict("os.environ", PROTO_GOAL_CONTINUITY="persistent", PROTO_TASK_PHONE_POLICY="separate",
                        PROTO_PENDING_REVIEW_POLICY=policy):
            panels = {person: person_hours(actor, hourly, activities, snapshots, policy) for actor, person in people.items()}
        combined = [row for rows in panels.values() for row in rows]
        result[policy] = dict(total=summarize(combined), by_person={p: summarize(r) for p, r in panels.items()},
                              person_hour_ids_sha256=digest(panels), rows=panels)
    require(result["every_hour"]["total"]["task_presentations"] == 612 and result["every_hour"]["total"]["tasks"] == 12,
            "Expected the three-person, four-day leave-pending archive")
    return dict(archive=folder.name, model_requests=0,
                method="Recorded task publications, helper notices, previous activities, and actually executed dispositions. "
                       "Original missing answers stay missing. No model calls, counterfactual choices or state estimates.",
                policies=result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("database", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    score = replay(args.archive, args.database)
    write_json(args.output, score)
    for name, policy in score["policies"].items():
        print(name, json.dumps(policy["total"]))
