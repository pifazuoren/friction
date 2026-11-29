"""Reconstruct the actual choices in the frozen experience by channel experiment."""
import argparse
from collections import Counter
from itertools import combinations, product
import json
from pathlib import Path

from check_social_memory_run import request_packet
from frozen_login_value_world import _read
from proto.app_entry.wire import parse_compact_reply, response_fields
from proto.paired_random import PairedRandomProvider
from run_frozen_information_need import CASES, selected
from run_frozen_phone_policy import measure
from run_habit_execution_probe import digest, write_json
from run_login_value_pairs import fingerprint, read_trace, require
from score_login_information_value import pair_disagreement, sum_observed

EXPERIENCES = ("success", "failure")
CHANNELS = ("open", "closed")
REPEATS = (1, 2, 3)
MEASURES = ("independent_start", "help_sent", "offline", "left_pending", "appointment", "drop")
ADMISSIONS = {"engage_goal", "continue_goal"}


def single(rows, module, kind):
    matches = [r for r in rows if (r["module"], r["kind"]) == (module, kind)]
    require(len(matches) <= 1, f"Duplicate {module} {kind}")
    return matches[0] if matches else {}


def execution(case, slot, rows, target, common):
    route = single(rows, "hourly_intention", "hourly_intention")
    decision = single(rows, "task", "decision")
    settlement = single(rows, "hourly_intention", "goal_outcome")
    require(route and target["opportunity_id"] == case["opportunity_id"], "Wrong task or missing hour")
    applied = route.get("accepted_choice") or {}
    choice = applied.get("kind")
    require(choice == common["validated_task_intent"], "Task disposition differs from task/phone split")
    failed = route["technical_failure"] or decision.get("status") == "technical_failure"
    require(choice or failed, "No task disposition or technical failure")
    entered = choice in ADMISSIONS
    if choice:
        require(bool(route["task_started"]) == entered, "Routed and accepted actions differ")
    for event in (decision, settlement):
        if event:
            require(entered and event["task_id"] == target["task_id"] and
                    event["opportunity_id"] == target["opportunity_id"], "Settled another task")
    if entered and not failed:
        require(settlement and decision.get("status") == "completed", "Accepted task was not settled")
    settled = bool(settlement and settlement.get("status") == "completed")
    if settled:
        require(settlement["episode_id"] == decision["episode_id"] and
                settlement["strategy_type"] == decision["action"] and
                settlement["outcome_type"] == decision["outcome"], "Settlement disagrees with actual decision")

    receipt = target["noticeboard_result"]
    require(receipt == route.get("noticeboard_result") and bool(receipt) == (choice == "check_noticeboard"),
            "Location selection disagrees with ledger receipt")
    if receipt:
        require(slot["channel"] == "open" and receipt["task_id"] == target["task_id"] and
                receipt["opportunity_id"] == target["opportunity_id"] and receipt["source"] == "community_noticeboard" and
                receipt["round_trip_minutes"] == 15 and receipt["place"] and
                receipt["sim_hour"] == (case["day"] - 1) * 24 + case["hour"] and
                target["status"] == "resolved_offline" and not settlement, "Invalid offline receipt")
    if choice == "drop_goal" or (settlement.get("retry_review") or {}).get("status") == "dropped":
        require(target["status"] == "dropped", "Abandoned task is still open")
    if choice == "leave_pending":
        require(target["status"] not in {"resolved_offline", "completed", "dropped"}, "Retained task was closed")
    if choice == "defer_goal":
        require(target["status"] == "deferred" and applied["next_review_at_sim_hour"] is not None and
                target["review_hour"] == applied["next_review_at_sim_hour"], "Explicit appointment missing from ledger")
    retry = settlement.get("retry_review") or {}
    if retry.get("status") == "scheduled":
        require(target["status"] == "deferred" and target["review_hour"] == retry["next_review_at_sim_hour"],
                "Post-attempt review missing from ledger")

    helper = [r for r in rows if (r["kind"], r["module"], r.get("phase")) == ("request", "helper", "initial")]
    assigned = single(rows, "helper", "assigned_guidance")
    require(len(helper) + bool(assigned) <= 1, "Duplicate helper request for one branch")
    helper_seen = bool(helper or assigned)
    if helper_seen:
        helper_task = request_packet(helper[0])["task"]["task_id"] if helper else assigned["request"]["task_id"]
        expected = f'{case["agent_id"]}-{case["day"]-1}-{3600 * case["hour"]+1}-{helper_task}'
        require(entered and helper_task == target["task_id"] and decision.get("support_request_id") == expected,
                "Helper request mismatches the resident's task")
    # A missing phone export does not erase an accepted disposition or completed task.
    # Only a finalized task decision or a disposition that excludes an online attempt proves a zero.
    known = bool(settled or (choice and not entered))
    samples = {}
    for event in rows:
        module = event["module"]
        if event["kind"] != "sample" or module not in {"strategy", "outcome"}:
            continue
        expected = PairedRandomProvider(101).rng(event["paired_profile_id"], target["opportunity_id"],
                                                  event["decision_index"], module).random()
        require(module not in samples and event["environment_pair_seed"] == 101 and
                event["task_id"] == target["task_id"] and event["opportunity_id"] == target["opportunity_id"] and
                event["decision_index"] == route["decision_index"] and event["draw"] == expected,
                "Environment sample differs from restored task, seed or decision")
        samples[module] = {"draw": event["draw"], "decision_index": event["decision_index"]}
        if module == "strategy":
            samples[module]["final_weights"] = event["final_weights"]
    parses = {r["module"]: r["parsed"] for r in rows if r["kind"] == "parse" and r.get("parsed")}
    raw_scores = {k: v for k, v in parses.get("strategy", {}).items() if k.endswith("_score")}
    started = settlement.get("operation_started", False) if known else None
    scheduled = choice == "defer_goal" or retry.get("status") == "scheduled"
    dropped = choice == "drop_goal" or retry.get("status") == "dropped"
    return dict(task_intent=choice, technical_failure=bool(failed), entered=entered if choice else None,
                independent_start=(started and decision.get("action") == "attempt_self") if known else None,
                operation_started=started,
                help_sent=True if helper_seen else False if known and not decision.get("support_request_id") else None,
                help_request_created=bool(decision.get("support_request_id")) if known or helper_seen else None,
                offline=bool(receipt) if choice else None, left_pending=(choice == "leave_pending") if choice else None,
                appointment=scheduled if known or scheduled else None,
                review_delay_hours=target["review_hour"] - (24 * (case["day"] - 1) + case["hour"]) if scheduled else None,
                plan_review_hour=applied.get("next_review_at_sim_hour") if choice == "defer_goal" else None,
                post_outcome_review=retry.get("status"), drop=dropped if known or dropped else None,
                selected_strategy=decision.get("action"), requested_strategy=decision.get("requested_strategy_type"),
                help_delivery=decision.get("support_delivery_status"), outcome=decision.get("outcome"),
                receipt=receipt, status_after_hour=target["status"], raw_strategy_scores=raw_scores or None,
                rule_weights=decision.get("rule_weights"), blended_weights=decision.get("blended_weights"),
                samples=samples, needs=parses.get("app_needs", {}).get("need_pressures"),
                appraisal={k: v for k, v in parses.get("task_appraisal", {}).items() if type(v) in (int, float)} or None)


def cell_summary(rows):
    return dict(branches=len(rows), technical_failures=sum(r["technical_failure"] for r in rows),
                task_choices=dict(Counter(r["task_intent"] for r in rows if r["task_intent"])),
                review_delay_hours=dict(Counter(r["review_delay_hours"] for r in rows if r["review_delay_hours"] is not None)),
                endpoints={key: sum_observed(r[key] for r in rows) for key in MEASURES},
                within_cell_repeat_disagreement={
                    key: pair_disagreement((a[key], b[key]) for a, b in combinations(rows, 2))
                    for key in ("task_intent", "independent_start", "help_sent")})


def condition_summary(rows):
    by_id = {(r["case"], r["experience"], r["channel"], r["repeat"]): r for r in rows}
    require(len(rows) == len(by_id) == 36 and set(by_id) == set(product(CASES, EXPERIENCES, CHANNELS, REPEATS)),
            "Each of the three people must have exactly three replicates of all four cells")
    people = {}
    for person in CASES:
        cells = {}
        comparisons = {}
        for channel in CHANNELS:
            panel = [[by_id[person, experience, channel, rep] for rep in REPEATS] for experience in EXPERIENCES]
            for experience, group in zip(EXPERIENCES, panel, strict=True):
                cells[f"{experience}_{channel}"] = cell_summary(group)
            comparisons[channel] = {}
            for key in ("independent_start", "help_sent", "task_intent"):
                pairs = [(a[key], b[key]) for a, b in zip(*panel, strict=True)]
                # The direction labels always start with yesterday's success, then yesterday's failure.
                comparisons[channel][key] = dict(pair_disagreement(pairs), transitions=dict(
                    Counter(f"{a}->{b}" for a, b in pairs if a is not None and b is not None)))
        people[person] = {"cells": cells, "success_to_failure_pairs": comparisons}
    return people


def frozen_message_hash(request, module, slot, case):
    """Exclude only upstream LLM outputs, leaving the frozen context, system prompt and options audited."""
    from frozen_login_experience import normalized_experience_request
    from run_frozen_login_experience_channel import channel_neutral_wire

    neutral = normalized_experience_request(request, slot["experience"], case)
    packet = request_packet(neutral)
    if module == "app_plan":
        # Needs re-runs independently, so its rating and the app candidates it produced can vary.
        packet.pop("digital_needs")
        packet.pop("channels")
    elif module == "strategy":
        packet.pop("task_appraisal")
    for message in neutral["messages"]:
        if message["role"] == "user":
            content = message["content"]
            message["content"] = content[:content.index("{")] + json.dumps(packet, ensure_ascii=False, sort_keys=True)
    return channel_neutral_wire(neutral, slot["channel"])


def first_choice(raw):
    """Describe an explicit first-answer action. Menu items hidden in an echoed input are not choices."""
    fields, partial, duplicate = response_fields(raw)
    echo = "schema_version" in fields and ("inputs" in fields or "inputs" in partial)
    action = fields.get("action")
    intent = fields.get("intent")
    if action is None and isinstance(intent, dict):
        action = intent.get("kind")
    if action is None and not fields and not partial and "{" not in raw:
        action = raw.strip().strip("`").strip('"') or None
    if duplicate or "action" in partial or "intent" in partial:
        return "ambiguous", echo
    if isinstance(action, str):
        base = action.split("@", 1)[0]
        if base in ADMISSIONS | {"leave_pending", "check_noticeboard", "drop_goal", "defer_goal"}:
            return base, echo
        return "ambiguous", echo
    if action is not None or isinstance(intent, dict):
        return "ambiguous", echo
    return "absent", echo


def plan_audit(rows, calls, slot, case, final_choice):
    from frozen_login_experience import assert_wire_experience
    from proto.runtime import SCHEDULED_LOGIN_SCENARIOS
    native = [r for r in rows if r["kind"] == "request"]
    plans = [(r, c) for r, c in zip(native, calls, strict=True) if r["module"] == "app_plan"]
    initials = [c for r, c in plans if r["phase"] == "initial"]
    if not initials:
        return dict(first_choice="not_reached", repair_count=0)
    initial, = initials
    first_parse, = [r for r in rows if (r["module"], r["kind"], r.get("phase")) == ("app_plan", "parse", "initial")]
    token_choice, echoed = first_choice(initial["raw"])
    validated = ((first_parse.get("parsed") or {}).get("intent") or {}).get("kind")
    require(not validated or token_choice in {"ambiguous", "absent", validated}, "Raw and parsed first intentions disagree")
    repairs = []
    for r, c in plans:
        if r["phase"] != "repair":
            continue
        packet = request_packet(c["request"])
        err = packet.get("error")
        public_error = err if err in ("parse_failed", "invalid_schema", "low_confidence") else "other_validation_error"
        # Some repairs carry an actual frozen decision packet; others carry only a format reminder.
        try:
            has_memory = bool(assert_wire_experience(c["request"], slot["experience"], case))
        except ValueError as exc:
            if "No factual prior login" not in str(exc):
                raise
            has_memory = False
        has_channel = SCHEDULED_LOGIN_SCENARIOS[slot["condition"]] in json.dumps(packet, ensure_ascii=False)
        preserved = packet.get("preserve") or {}
        repairs.append(dict(error=public_error, error_sha256=fingerprint(err),
                            prior_experience_visible=has_memory, current_channel_visible=has_channel,
                            preserved_fields=sorted(preserved)))
    return dict(first_choice=validated or token_choice, first_parse_status=first_parse["status"],
                complete_first_json=parse_compact_reply(initial["raw"]) is not None, echoed_input=echoed,
                first_finish_reason=initial["finish_reason"], repair_count=len(repairs), repairs=repairs,
                applied_choice=final_choice)


def trial_audit(slot, case, design, path):
    from frozen_login_experience import assert_wire_experience
    from run_frozen_login_experience_channel import verify_live_inputs
    proof = design["cases"][slot["case"]][slot["experience"]][slot["channel"]]
    receipt = _read(path / "complete.json")
    require(receipt["slot"] == slot and receipt["artifacts"] == {
        n: digest(path / n) for n in ("calls.json", "fixture.json", "export.json", "target.json")},
        "Completed-trial receipt changed")
    evidence = verify_live_inputs(path, case, slot, proof)
    require(receipt["exposure"] == evidence, "Completed exposure receipt changed")
    fixture = _read(path / "fixture.json")
    require(fixture == _read(path.parents[1] / "preflight" / slot["case"] / slot["experience"] /
                             slot["channel"] / "fixture.json"), "Live prior experience differs from the preflight")
    target = _read(path / "target.json")
    require(fixture["task_id"] != target["task_id"] and fixture["opportunity_id"] == target["opportunity_id"] and
            fixture["linked_current_task_id"] in (None, target["task_id"]), "Prior and current tasks are not distinct")
    activity = _read(path / "export.json")
    calls = _read(path / "calls.json")
    rows = read_trace(path / "trace")
    common = measure(case, "separate", rows, activity, calls)
    result = execution(case, slot, rows, target, common)
    plan = plan_audit(rows, calls, slot, case, result["task_intent"])
    reaches = Counter()
    context = {}
    current_inputs = {}
    responses = []
    usage = Counter()
    requests = Counter()
    repairs = Counter()
    stages = {"app_needs", "app_plan", "task_appraisal", "strategy"}
    for native, call in zip((r for r in rows if r["kind"] == "request"), calls, strict=True):
        module = native["module"]
        responses.append(call["response_id"])
        require(call["response_id"], "Provider response lacks an ID")
        requests[module] += 1
        repairs[module] += native["phase"] == "repair"
        tokens = {k: call["usage"][k] for k in ("prompt_tokens", "completion_tokens", "total_tokens")}
        require(tokens["total_tokens"] == tokens["prompt_tokens"] + tokens["completion_tokens"], "Token totals differ")
        usage.update(tokens)
        if native["phase"] != "initial":
            continue
        request = call["request"]
        if module in stages:
            packet = request_packet(request)
            assert_wire_experience(request, slot["experience"], case)
            reaches[module] += 1
            context[module] = frozen_message_hash(request, module, slot, case)
            current_inputs[module] = call["request_sha256"]
            if module in ("task_appraisal", "strategy"):
                task = packet["Current Task"] if module == "task_appraisal" else packet["task"]
                require(task["task_id"] == target["task_id"] and
                        task["visible_description"] == design["conditions"][slot["channel"]],
                        "Appraisal or strategy was attached to another task")
        elif module == "retry_review":
            task = request_packet(request)["task"]
            require(task["task_id"] == target["task_id"] and task["description"] == design["conditions"][slot["channel"]],
                    "Review used a different task or channel")
    require(dict(reaches) == evidence["inspected_initial_stages"] and
            all(count == 1 for count in reaches.values()), "Incorrect stage coverage")
    require(not (result["entered"] and not result["technical_failure"]) or
            {"task_appraisal", "strategy"} <= reaches.keys(), "Admitted task skipped online appraisal or strategy")
    return (dict(**slot, **result, plan_reception=plan, phone_valid=activity["status"] == "valid",
                 input_episode_id=fixture["episode_id"], baseline_sha256=fixture["baseline_sha256"],
                 current_task_id=target["task_id"], prior_task_id=fixture["task_id"],
                 inspected_stages=dict(reaches), normalized_fixed_context_sha256=context,
                 request_sha256=current_inputs, requests=dict(requests),
                 repairs={k: v for k, v in repairs.items() if v}, calls_sha256=receipt["artifacts"]["calls.json"]),
            responses, usage)


def verify_comparability(rows):
    for case in CASES:
        panel = [r for r in rows if r["case"] == case]
        for module in ("app_needs", "app_plan", "task_appraisal", "strategy"):
            hashes = {r["normalized_fixed_context_sha256"][module] for r in panel
                      if module in r["normalized_fixed_context_sha256"]}
            require(len(hashes) <= 1 and (hashes or module not in {"app_needs", "app_plan"}),
                    f"{case} {module}: inputs outside the assigned treatments/upstream judgment differ")
        require(len({fingerprint(r["rule_weights"]) for r in panel if r["rule_weights"]}) <= 1,
                f"{case}: conditional strategy used different rule priors")
        require(len({(r["current_task_id"], r["prior_task_id"], r["input_episode_id"]) for r in panel}) == 1,
                f"{case}: mismatched current or earlier task")
        require(len({r["baseline_sha256"] for r in panel}) == 1,
                f"{case}: prior outcome or channel changed frozen background state")
        for module in ("strategy", "outcome"):
            samples = [r["samples"][module] for r in panel if module in r["samples"]]
            require(len({(s["decision_index"], s["draw"]) for s in samples}) <= 1, f"{case}: unpaired {module} draws")


def reception_summary(group):
    plans = [r["plan_reception"] for r in group]
    repairs = [entry for p in plans for entry in p.get("repairs", [])]
    return dict(branches=len(group), first_choices=dict(Counter(p["first_choice"] for p in plans)),
                first_parse_status=dict(Counter(p.get("first_parse_status", "not_reached") for p in plans)),
                first_finish_reason=dict(Counter(p.get("first_finish_reason", "not_reached") for p in plans)),
                echoed_input=sum(p.get("echoed_input", False) for p in plans),
                branches_requiring_repair=sum(bool(p["repair_count"]) for p in plans),
                repairs=len(repairs), repair_kept_prior_experience=sum(r["prior_experience_visible"] for r in repairs),
                repair_kept_channel=sum(r["current_channel_visible"] for r in repairs))


def audit(frozen, run):
    from run_frozen_login_experience_channel import branch_checks, verify
    pre = verify(frozen, run)
    cases = selected(frozen)
    for case_id, case in cases.items():
        checked = {}
        for exp, channel in product(EXPERIENCES, CHANNELS):
            directory = run / "preflight" / case_id / exp / channel
            recorded = pre["cases"][case_id][exp][channel]
            checked[exp, channel] = branch_checks(_read(directory / "inputs.json"), case, exp, channel, CASES.index(case_id))
            require(checked[exp, channel] == recorded, "Preflight inputs disagree with sealed proof")
        for exp in EXPERIENCES:
            require(checked[exp, "open"]["channel_neutral"] == checked[exp, "closed"]["channel_neutral"],
                    "Preflight channel pair differs beyond the assigned treatment")
        for channel in CHANNELS:
            require(checked["success", channel]["experience_neutral"] == checked["failure", channel]["experience_neutral"],
                    "Preflight experience pair differs beyond the assigned treatment")

    rows, ids, usage = [], [], Counter()
    for slot in pre["order"]:
        path = run / "trials" / slot["trial"]
        row, response_ids, tokens = trial_audit(slot, cases[slot["case"]], pre, path)
        rows.append(row)
        ids.extend(response_ids)
        usage.update(tokens)
    require(len(ids) == len(set(ids)) <= pre["max_http"], "Duplicate independent provider answer or too many requests")
    require(_read(run / "run-complete.json") == {
        "branches": len(rows), "http_requests": len(ids), "preflight_sha256": digest(run / "preflight.json")},
        "Study completion record does not match captured calls")
    verify_comparability(rows)
    people = condition_summary(rows)
    pooled = {}
    for exp, channel in product(EXPERIENCES, CHANNELS):
        group = [r for r in rows if (r["experience"], r["channel"]) == (exp, channel)]
        pooled[f"{exp}_{channel}"] = dict(branches=len(group),
            dispositions=dict(Counter(r["task_intent"] for r in group if r["task_intent"])),
            endpoints={k: sum_observed(r[k] for r in group) for k in MEASURES})
    return dict(model=pre["model"], people=len(people), branches=len(rows), provider_requests=len(ids), usage=dict(usage),
                requests_by_module=dict(sum((Counter(r["requests"]) for r in rows), Counter())),
                repairs_by_module=dict(sum((Counter(r["repairs"]) for r in rows), Counter())),
                measured_stages=dict(sum((Counter(r["inspected_stages"]) for r in rows), Counter())),
                branches_with_observed_rule_weights=sum(r["rule_weights"] is not None for r in rows),
                preflight_sha256=digest(run / "preflight.json"), source_sha256=pre["source_sha256"],
                scorer_sha256=digest(Path(__file__)), manifest_sha256=pre["manifest_sha256"],
                case_results=people, pooled_frozen_branch_counts=pooled, conditions=pre["conditions"],
                plan_reception_by_channel={c: reception_summary([r for r in rows if r["channel"] == c]) for c in CHANNELS},
                decisions=rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("frozen", "run", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    write_json(args.output, audit(args.frozen, args.run))
