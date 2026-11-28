"""Check where prior-task psychology is visible in actual frozen ordinary-phone decisions."""
import argparse
from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

from check_hourly_choice_evidence import request_payload
from proto.app_entry.task_phone import _phone_observation


def audit(folder):
    counts = Counter()
    receipts = []
    for path in sorted(folder.glob("trials/*/result.json")):
        trial = json.loads(path.read_bytes())
        if trial["arm"] != "separate":
            continue
        tape = path.parent / "calls.json"
        if sha256(tape.read_bytes()).hexdigest() != trial["calls_sha256"]:
            raise ValueError("Frozen replies were changed")
        messages = [row["request"]["messages"] for row in json.loads(tape.read_bytes())]
        calls = {}
        for log in (path.parent / "trace").glob("*.jsonl"):
            for line in log.read_text().splitlines():
                item = json.loads(line)
                if item["kind"] == "request" and item["phase"] == "initial":
                    if item["messages"] not in messages:
                        raise ValueError("Trace differs from provider request")
                    calls[item["module"]] = request_payload(item)
        needs = calls["app_needs"]["inputs"]
        if not needs["pre_hour_psychology"]:
            raise ValueError("Missing psychology in original Needs observation")
        counts["needs_receiving_current_psychology"] += 1
        if "phone_use_context" in needs:
            counts["free_hour_needs_receiving_current_psychology"] += 1
        secondary = calls.get("task_phone_activity")
        if not secondary:
            continue
        packet = {**calls["app_plan"]["inputs"], "day1_3_habit": needs["day1_3_habit"]}
        observed = secondary["observation"]
        if _phone_observation(packet, secondary["channels"]) != observed:
            raise ValueError("Ordinary phone observation differs from its upstream inputs")
        altered = deepcopy(packet)
        # Erase precisely the task-specific evidence in this input projection check.
        for field in ("recent_task_episodes", "related_task_episode_ids", "latest_reflection", "pre_hour_psychology"):
            altered[field] = None
        if _phone_observation(altered, secondary["channels"]) != observed:
            raise ValueError("A past task or its psychological result directly changed ordinary App input")
        counts["secondary_app_inputs_identical_after_removing_task_and_state"] += 1
        receipts.append(dict(trial=trial["trial"], case=trial["case"], source=tape.name,
                             tape_sha256=trial["calls_sha256"]))
    if not receipts or not counts["free_hour_needs_receiving_current_psychology"]:
        raise ValueError("Both task and free-hour inputs are required for this check")
    return {"scope": "Actual P0 revised arm. Offline input projection only, no new model replies.",
            "counts": dict(counts), "checked_secondary_calls": receipts}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path)
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    report = audit(args.folder)
    with args.output.open("x") as stream:
        json.dump(report, stream, indent=2, ensure_ascii=False)
        stream.write("\n")
    print(report["counts"])
