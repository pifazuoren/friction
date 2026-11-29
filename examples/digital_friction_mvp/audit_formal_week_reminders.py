"""Reproduce the formal week's reminder records from scored hours and native traces."""

import argparse
import csv
from hashlib import sha256
from pathlib import Path

from check_social_memory_run import request_packet
from run_login_value_pairs import fingerprint
from score_clinic_delay_week import lines, menu_has_booking
from score_frozen_login_experience_channel import single


OUTPUT_FIELDS = (
    "seed", "arm", "person", "day", "decision_hour", "due_hour", "task_id", "opportunity_id",
    "continue_menu", "accepted_choice", "task_started", "plan_message_sha256", "hour_receipt_sha256",
    "decision_status", "needs_message_sha256", "due_day", "focal_operation_started",
)


def inspect_reminder(run_root, scheduled, due_day, due_hour, focal):
    slot = (run_root / f"seed-{scheduled['seed']}" / "worlds" / scheduled["arm"]
            / "main" / f"D{due_day}-{due_hour:02d}")
    receipt = slot / "complete.json"
    agent_id = int(scheduled["agent_id"])
    events = [event for trace in sorted((slot / "trace").glob("*.jsonl"))
              for event in lines(trace) if event.get("agent_id") == agent_id]
    route = single(events, "hourly_intention", "hourly_intention")
    initial = [event for event in events if event.get("phase") == "initial"]
    needs = single(initial, "app_needs", "request")
    plan = single(initial, "app_plan", "request")
    accepted = route.get("status") == "accepted"
    if not needs or route.get("status") not in {"accepted", "technical_failure"} or (accepted and not plan):
        raise ValueError(f"Missing native reminder evidence for resident {agent_id} in {slot}")
    menu = None
    if plan:
        packet = request_packet(plan)
        # The production scoring rule resolves both the original offer and its current goal alias.
        menu = "|".join(action for action in packet["actions"]
                        if menu_has_booking({**packet, "actions": [action]}, scheduled["opportunity_id"]))
    return dict(
        seed=scheduled["seed"], arm=scheduled["arm"], person=scheduled["person"],
        day=scheduled["day"], decision_hour=scheduled["hour"], due_hour=due_hour,
        task_id=scheduled["task_id"], opportunity_id=scheduled["opportunity_id"], continue_menu=menu,
        accepted_choice=(route.get("accepted_choice") or {}).get("kind"),
        task_started=int(route["task_started"]) if accepted else None,
        plan_message_sha256=fingerprint(plan["messages"]) if plan else None,
        hour_receipt_sha256=sha256(receipt.read_bytes()).hexdigest(), decision_status=route["status"],
        needs_message_sha256=fingerprint(needs["messages"]), due_day=due_day,
        focal_operation_started=focal.get("operation_started") if accepted else None,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-root", type=Path, required=True, help="Directory containing seed-101 etc.")
    parser.add_argument("--focal-hours", type=Path, required=True, help="Formal scorer's focal_hours.csv")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with args.focal_hours.open(encoding="utf-8-sig", newline="") as stream:
        hours = list(csv.DictReader(stream))
    by_hour = {(r["seed"], r["arm"], r["person"], r["opportunity_id"], int(r["day"]), int(r["hour"])): r
               for r in hours}
    rows = []
    for r in hours:
        if r["post_decision_review_at"]:
            day_index, hour = divmod(int(float(r["post_decision_review_at"])), 24)
            due_day = day_index + 1
            key = (r["seed"], r["arm"], r["person"], r["opportunity_id"], due_day, hour)
            rows.append(inspect_reminder(args.run_root, r, due_day, hour, by_hour.get(key, {})))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=OUTPUT_FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    main()
