"""Compare two single-change D4–7 continuations with their common three-person control."""
import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from analysis_five_day_cohort import heldout_activity
from certify_day3_decoder import certify
from check_social_memory_run import load_rows, request_packet
from proto.app_entry.intention_contract import with_actionable_task_facts
from proto.app_entry.wire import parse_compact_reply


ARMS = {
    "needs": {"proto_needs_sees_actionable_tasks": {"control": False, "treatment": True}},
    "reminder": {"proto_retry_review_version": {"control": "retry_review_v2", "treatment": "retry_review_v3_optional"}},
}
REPAIRED = {"proto_retry_review_version": {"control": "retry_review_v2", "treatment": "retry_review_v4_optional"}}
DAYS = (4, 5, 6, 7)


def require(test, message):
    if not test:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_bytes())


def canonical_digest(value):
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return sha256(data.encode()).hexdigest()


def manifest(folder):
    row, = read(folder / f"exp_group_manifest_{folder.name}.json")
    require(row["status"] == "ok" and row["group_id"] == folder.name, "Incomplete or foreign manifest")
    return row


def verify_repaired_checkpoint(control, repaired, certificate_path, database):
    """Recompute the offline replay certificate independently and compare the actual restored file."""
    proof = read(certificate_path)
    replay_name = proof["strict_replay_group"]
    require(isinstance(replay_name, str) and Path(replay_name).name == replay_name
            and replay_name not in ("", ".", ".."), "Invalid strict replay group identifier")
    replay = control.parent / replay_name
    repaired_cfg = read(repaired / "resolved_config.json")
    restored_path = Path(repaired_cfg["settings"]["PROTO_RESUME_DAY3"])
    with TemporaryDirectory() as temporary:
        new_path = Path(temporary) / "verified.json"
        fresh = certify(control, replay, database, new_path, Path(temporary) / "certificate.json")
        require(fresh == proof, "Stored decoder certificate differs from recomputed strict replay evidence")
        require(read(new_path) == read(restored_path), "Repaired reminder restored a different checkpoint")
    require(proof["new_source_sha256"] == repaired_cfg["source_sha256"],
            "Repaired reminder source differs from certified offline replay")
    return proof


def verify_sources(folders, *, certificate=None, database=None):
    control = folders["control"]
    cfg = read(control / "resolved_config.json")
    parent = manifest(control)
    ckpt = Path(cfg["settings"]["PROTO_CAPTURE_DAY3"])
    checkpoint = read(ckpt)
    digest = canonical_digest(checkpoint["data"])
    require(digest == checkpoint["sha256"] and checkpoint["data"]["parent_group"] == control.name
            and checkpoint["data"]["parent_exp"] == parent["exp_id"], "Wrong parent or corrupt D3 checkpoint")
    record = read(control / "day4_model_replies.json")
    tape = Path(cfg["settings"]["PROTO_BRANCH_RECORD_REPLIES"])
    with tape.open() as stream:
        lines = [json.loads(line) for line in stream]
    footer = lines.pop()
    require(record["mode"] == "record" and len(lines) == footer["completed_requests"]
            == record["verified_model_exchanges"] > 0 and record["records_sha256"] == footer["records_sha256"]
            == canonical_digest(sorted(map(canonical_digest, lines))), "Baseline tape/receipt mismatch")
    require(len(cfg["cohort"]) == 3 and cfg["settings"]["STAGE_DAYS"] == "7", "Expected three people for seven days")
    require(("repaired_reminder" in folders) == (certificate is not None),
            "The repaired reminder and its decoder certificate are both required")
    proof = None
    if certificate is not None:
        proof = verify_repaired_checkpoint(control, folders["repaired_reminder"], certificate,
                                           database or control.resolve().parents[2] / "sqlite.db")
    receipts = {"control": {"live": len(lines), "reused": 0, "errors": 0}}
    for role, folder in folders.items():
        current = read(folder / "resolved_config.json")
        repaired = role == "repaired_reminder"
        expected_source = proof["new_source_sha256"] if repaired else cfg["source_sha256"]
        require(current["source_sha256"] == expected_source, f"{role}: different source")
        for key in ("cohort", "reference_hash", "evaluation_heldout_sha256", "profiles_sha256",
                    "device_mapping_hash", "task_priors_sha256"):
            require(current[key] == cfg[key], f"{role}: different {key}")
        require(sha256((folder / "experiment_source.zip").read_bytes()).hexdigest() == current["source_sha256"],
                f"{role}: source archive hash mismatch")
        if role == "control":
            continue
        origin = read(folder / "branch_origin.json")
        expected_digest = proof["new_checkpoint_sha256"] if repaired else digest
        treatment = REPAIRED if repaired else ARMS[role]
        require(origin["checkpoint_sha256"] == expected_digest and origin["parent_group"] == control.name
                and origin["parent_exp"] == parent["exp_id"] and origin["restored"] == [3, 1]
                and origin["shared_replay_person_hours"] == 216 and origin["post_boundary_changes"] == treatment,
                f"{role}: checkpoint, parent or treatment does not match design")
        require((repaired or Path(current["settings"]["PROTO_RESUME_DAY3"]).resolve() == ckpt.resolve())
                and Path(current["settings"]["PROTO_BRANCH_MATCH_REPLIES"]).resolve() == tape.resolve(),
                f"{role}: mismatched checkpoint or reply tape")
        for name, change in {**ARMS["needs"], **ARMS["reminder"]}.items():
            expected = treatment[name]["treatment"] if name in treatment else change["control"]
            require(current["runtime"][name] == expected and cfg["runtime"][name] == change["control"],
                    f"{role}: recorded runtime treatment differs")
        if repaired:
            normalized = dict(current["runtime"])
            normalized.pop("parallel_group_name")
            # The checkpoint identifies frozen inputs by bytes; their per-run paths naturally differ.
            for name, value in normalized.items():
                if name.endswith("_path") and value and Path(value).is_file():
                    normalized[name] = sha256(Path(value).read_bytes()).hexdigest()
            normalized["proto_retry_review_version"] = REPAIRED["proto_retry_review_version"]["control"]
            require(normalized == checkpoint["data"]["design"]["runtime"],
                    "Repaired reminder runtime or frozen inputs changed beyond the certified decoder treatment")
        receipt = read(folder / "day4_model_replies.json")
        require(receipt["mode"] == "match" and receipt["records_sha256"] == record["records_sha256"]
                and receipt["baseline_records"] == len(lines) and 0 <= receipt["reused"] <= len(lines)
                and 0 <= receipt["errors"] <= receipt["live"] and receipt["live"] + receipt["reused"] > 0
                and len(receipt["branch_exchanges_sha256"]) == 64, f"{role}: mismatched transport receipt")
        receipts[role] = {k: receipt[k] for k in ("reused", "live", "errors", "branch_exchanges_sha256")}
    provenance = {"checkpoint_sha256": digest, "baseline_tape_sha256": record["records_sha256"],
                  "source_sha256": cfg["source_sha256"]}
    if proof:
        provenance["verified_decoder_certificate"] = proof
    return provenance, receipts


def event(rows, module, kind, *, initial=False):
    found = [r for r in rows if (r["module"], r["kind"]) == (module, kind)
             and (not initial or r["phase"] == "initial")]
    require(len(found) <= 1, f"Duplicate {module}/{kind} at one person-hour")
    return next(iter(found), None)


def summarize_resident(hourly, needs_visible):
    tasks, choices = {}, Counter()
    signatures = []
    failed_hours = task_failures = needs_exposures = plan_exposures = 0
    for day in DAYS:
        for hour in range(24):
            rows = hourly[day, hour]
            slot = (day - 1) * 24 + hour
            route = event(rows, "hourly_intention", "hourly_intention")
            require(route is not None, f"Missing hourly route at D{day}/{hour}")
            for offer in rows:
                if (offer["module"], offer["kind"]) != ("hourly_intention", "opportunity_published"):
                    continue
                oid = offer["opportunity_id"]
                require(oid not in tasks, "Duplicate published opportunity")
                tasks[oid] = {"opportunity_id": oid, "published_slot": slot, "source": offer["source"],
                              "menu_hours": 0, "first_menu_slot": None, "last_menu_slot": None,
                              "first_entry_slot": None, "entries": 0, "continue_choices": 0,
                              "starts": 0, "settled": 0, "opt_out_slot": None, "last_status": "offered",
                              "technical_failures": 0, "outcomes": Counter(), "retry_reviews": Counter()}
            needs = event(rows, "app_needs", "request", initial=True)
            plan = event(rows, "app_plan", "request", initial=True)
            facts = request_packet(needs)["inputs"].get("actionable_task_facts") if needs else None
            needs_exposures += int(bool(facts))
            if plan:
                body = request_packet(plan)
                inputs = body["inputs"]
                expected = with_actionable_task_facts({}, inputs).get("actionable_task_facts")
                require(facts == (expected if needs_visible else None), "Needs arm differs from available task facts")
                eligible = set()
                for action in body["actions"]:
                    kind, *args = action.split("@")
                    if kind == "engage_goal":
                        eligible.add(body["targets"][args[0]])
                    if kind == "continue_goal":
                        eligible.add(inputs["current_intention"]["opportunity_id"])
                plan_exposures += int(bool(eligible))
                for oid in eligible:
                    require(oid in tasks and tasks[oid]["opt_out_slot"] is None, "Unpublished or silenced task offered")
                    tasks[oid]["menu_hours"] += 1
                    if tasks[oid]["first_menu_slot"] is None:
                        tasks[oid]["first_menu_slot"] = slot
                    tasks[oid]["last_menu_slot"] = slot
            failed = route["status"] == "technical_failure"
            require(route["status"] in {"accepted", "technical_failure"} and failed == route["technical_failure"],
                    "Ambiguous hourly failure")
            require(failed or (plan and needs), "A valid hourly choice lacks its model inputs")
            failed_hours += int(failed)
            action = "technical_failure" if failed else route["executed_choice"]
            choices[action] += 1
            oid = route.get("opportunity_id")
            decision = event(rows, "task", "decision")
            outcome = event(rows, "hourly_intention", "goal_outcome")
            entered = action in {"engage_goal", "continue_goal"}
            require(entered == bool(route["task_started"]), "Plan and execution disagree on task entry")
            if action in {"defer_goal", "drop_goal"}:
                tasks[oid]["last_status"] = route["goal_state_after"]["status"]
            if entered:
                task = tasks[oid]
                require(task["opt_out_slot"] is None, "Silenced task resumed")
                if task["first_entry_slot"] is None:
                    task["first_entry_slot"] = slot
                task["entries"] += 1
                task["continue_choices"] += int(action == "continue_goal")
                require(decision is not None and decision["task_id"] == route["task_id"], "Entered task lacks a matching decision")
                if decision["status"] == "technical_failure":
                    task_failures += 1
                    task["technical_failures"] += 1
                    require(outcome is None or outcome["status"] == "technical_failure", "Failed task counted as settled")
                else:
                    require(outcome is not None and decision["episode_id"] == outcome["episode_id"]
                            and outcome["opportunity_id"] == decision["opportunity_id"] == oid
                            and outcome["outcome_type"] == decision["outcome"], "Unmatched settled task")
                    kind = outcome["outcome_type"]
                    started = outcome["operation_started"]
                    require(type(started) is bool and started == (kind != "avoid_without_attempt"), "Invalid start marker")
                    task["starts"] += int(started)
                    task["settled"] += 1
                    task["outcomes"][kind] += 1
                    review = outcome["retry_review"]
                    require(review == decision["retry_review"], "Inconsistent settled reminder")
                    task["last_status"] = outcome["goal_state_after"]["status"]
                    task["retry_reviews"][review["status"]] += 1
                    if review["status"] == "no_reminder":
                        parsed = event(rows, "retry_review", "parse")
                        reply = event(rows, "retry_review", "response")
                        require(task["last_status"] == "no_reminder" and review["next_review_at_sim_hour"] is None
                                and parsed and parsed["parsed"] == {"reminder": "none"} and parsed["status"] == "ok"
                                and reply and reply["call_id"] == parsed["call_id"]
                                and parse_compact_reply(reply["raw"]) == parsed["parsed"], "Unverified opted-out reminder")
                        task["opt_out_slot"] = slot
            else:
                require(not decision and not outcome, "Task executed without an hourly task entry")
            retry = (outcome or {}).get("retry_review") or {}
            signatures.append((action, oid if entered or action in {"defer_goal", "drop_goal"} else None,
                               route.get("next_review_at") if action == "defer_goal" else None,
                               outcome["outcome_type"] if outcome and outcome.get("outcome_type") else None,
                               retry.get("status"), retry.get("next_review_at_sim_hour")))
    for task in tasks.values():
        stop = task["opt_out_slot"]
        if stop is not None:
            task["other_offers_actionable_after_opt_out"] = [
                other["opportunity_id"] for other in tasks.values()
                if other is not task and (other["last_menu_slot"] or -1) > stop]
            task["later_first_entries"] = [
                {"opportunity_id": next_task["opportunity_id"], "first_entry_slot": next_task["first_entry_slot"],
                 "published_after_opt_out": next_task["published_slot"] > stop}
                for next_task in tasks.values() if (next_task["first_entry_slot"] or -1) > stop]
    return {"hours": 96, "valid": 96 - failed_hours, "hourly_failures": failed_hours, "task_failures": task_failures,
            "plan_hours_with_actionable_task": plan_exposures, "needs_hours_with_task_facts": needs_exposures,
            "offered_tasks": len(tasks), "entered_tasks": sum(t["entries"] > 0 for t in tasks.values()),
            "operation_starts": sum(t["starts"] for t in tasks.values()),
            "repeat_operations_on_same_task": sum(max(0, t["starts"] - 1) for t in tasks.values()),
            "no_reminder": sum(t["opt_out_slot"] is not None for t in tasks.values()),
            "choices": dict(choices), "tasks": list(tasks.values())}, signatures


def summarize_arm(folder, role):
    cfg = read(folder / "resolved_config.json")
    ranks = {p["agent_id"]: p["selected_rank"] for p in cfg["cohort"]}
    events = {i: defaultdict(list) for i in ranks}
    for f in sorted((folder / "trace").glob("*.jsonl")):
        with f.open() as stream:
            for line in stream:
                row = json.loads(line)
                if row.get("talkingdata_day") not in DAYS or row.get("agent_id") not in ranks:
                    continue
                require(row["group_id"] == folder.name, "Foreign trace row")
                events[row["agent_id"]][row["talkingdata_day"], row["hour"]].append(row)
    people, trajectories = {}, {}
    for actor, hours in events.items():
        person = f"P{ranks[actor]:02}"
        people[person], trajectories[person] = summarize_resident(hours, role == "needs")
    tasks = [t for p in people.values() for t in p["tasks"]]
    totals = {"hours": sum(p["hours"] for p in people.values()), "distinct_opportunities": len(tasks),
              "entered_tasks": sum(t["entries"] > 0 for t in tasks), "task_entries": sum(t["entries"] for t in tasks),
              "continues": sum(t["continue_choices"] for t in tasks), "starts": sum(t["starts"] for t in tasks),
              "tasks_with_operations": sum(t["starts"] > 0 for t in tasks),
              "repeat_operations_on_same_task": sum(max(0, t["starts"] - 1) for t in tasks),
              "settled": sum(t["settled"] for t in tasks), "no_reminder": sum(t["opt_out_slot"] is not None for t in tasks),
              "completed_tasks": sum(t["last_status"] == "completed" for t in tasks),
              "hourly_failures": sum(p["hourly_failures"] for p in people.values()),
              "task_failures": sum(p["task_failures"] for p in people.values())}
    totals["outcomes"] = dict(sum((t["outcomes"] for t in tasks), Counter()))
    totals["retry_reviews"] = dict(sum((t["retry_reviews"] for t in tasks), Counter()))
    report = read(folder / "seven_day_cohort_report.json")
    acceptance = read(folder / "acceptance.json")
    require(acceptance["run_complete"] and acceptance["group_id"] == folder.name
            and totals["hours"] == 288 and len(people) == 3, "Incomplete experiment")
    days = report["generated_by_day"].values()
    for key, daily in (("starts","operations"), ("settled","recorded_decisions"),
                       ("hourly_failures","failed_hours"), ("task_failures","task_technical_failures")):
        require(totals[key] == sum(d[daily] for d in days), f"{key} differs from native run report")
    device = heldout_activity(folder, folder / "inputs/heldout.csv", manifest(folder),
                              load_rows(folder, "app_entry_replay_summary", folder.name), DAYS)
    require(device == report["heldout_activity"] and device["heldout_sha256"] == cfg["evaluation_heldout_sha256"],
            "Held-out device evidence differs from native report or input")
    return {"run": folder.name, "accepted": acceptance["acceptance_ok"], "counts": totals,
            "profiles": people, "device_hours": device["total"]}, trajectories


def compare(control, needs, reminder, *, repaired_reminder=None, certificate=None, database=None):
    folders = dict(control=control, needs=needs, reminder=reminder)
    if repaired_reminder is not None:
        folders["repaired_reminder"] = repaired_reminder
    provenance, receipts = verify_sources(folders, certificate=certificate, database=database)
    results, signatures = {}, {}
    for role, folder in folders.items():
        results[role], signatures[role] = summarize_arm(folder, role)
        results[role]["model_transport"] = receipts[role]
    differences = {}
    for role in folders:
        if role == "control":
            continue
        differences[role] = {}
        for person, baseline in signatures["control"].items():
            changed = [index for index, (left, right) in enumerate(zip(baseline, signatures[role][person], strict=True))
                       if left != right]
            differences[role][person] = {
                "different_hourly_task_or_reminder_records": len(changed),
                "first_difference": {"day": 4 + changed[0] // 24, "hour": changed[0] % 24} if changed else None,
            }
    return {"design": provenance, "arms": results, "compared_with_control": differences,
            "interpretation": "Three paired synthetic histories, one trajectory per condition. Equal model requests reuse "
            "the control answer. Changed requests are sampled once; model sampling noise is not independently estimated. "
            "A slot is measured in hours from day 1 at midnight. Later task entries after opt-out can refer to previously queued offers."}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for label in ("control", "needs", "reminder"):
        parser.add_argument(label, type=Path)
    parser.add_argument("--repaired-reminder", type=Path)
    parser.add_argument("--certificate", type=Path)
    parser.add_argument("--database", type=Path, help="Native SQLite evidence used for the decoder replay certificate")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = json.dumps(compare(args.control, args.needs, args.reminder, repaired_reminder=args.repaired_reminder,
                                certificate=args.certificate, database=args.database), indent=2, ensure_ascii=False)
    if args.output:
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(result + "\n")
    else:
        print(result)
