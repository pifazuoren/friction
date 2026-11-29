"""Verify and count voluntary online follow-up booking actions in frozen production hours."""
import argparse
from collections import Counter
from itertools import combinations, product
import json
from pathlib import Path

from check_social_memory_run import request_packet
from frozen_login_value_world import _read
from proto.app_entry.wire import parse_compact_reply, response_fields
from run_frozen_phone_policy import measure
from run_habit_execution_probe import digest, write_json
from run_login_value_pairs import fingerprint, read_trace, require
from score_frozen_login_experience_channel import ADMISSIONS, execution, single
from score_login_information_value import pair_disagreement, sum_observed

ENDPOINTS = ("entered", "operation_started", "independent_start", "help_request_created", "help_sent", "help_delivered",
             "assisted_start", "midway_exit", "completed", "ordinary_app", "no_app",
             "lower_avoid", "initial_defer", "initial_drop")
STAGES = ("app_needs", "app_plan", "task_appraisal", "strategy")


def booking_action(raw):
    fields, partial, duplicate = response_fields(raw)
    if duplicate or "action" in partial:
        return "ambiguous"
    action = fields.get("action")
    if not isinstance(action, str):
        return "absent"
    return action.split("@", 1)[0]


def actual_endpoints(case, rows, target, common):
    """Verify the applied joint choice against its final parsed Plan and native goal settlement."""
    route = single(rows, "hourly_intention", "hourly_intention")
    decision = single(rows, "task", "decision")
    applied = (route.get("accepted_choice") or {}).get("kind")
    parses = [r for r in rows if (r["module"], r["kind"]) == ("app_plan", "parse") and r.get("parsed")]
    plan = (parses[-1]["parsed"].get("intent") or {}).get("kind") if parses else None
    require(not applied or plan == applied, "Applied action differs from the model's validated joint Plan")
    require(not target.get("noticeboard_result") and applied != "check_noticeboard", "Unplanned offline channel")
    # The joint Plan itself supplies the validated disposition; daily App use and idle are legal alternatives.
    outcome = execution(case, {}, rows, target, {**common, "validated_task_intent": plan if applied else None})
    known = outcome["operation_started"] is not None
    completed = outcome["outcome"] in {"success_self", "success_with_help"}
    delivered = outcome["help_delivery"] == "delivered"
    if known:
        require(completed == (target["status"] == "completed"), "Task success and persisted ledger disagree")
        require(not delivered or outcome["help_sent"], "No matching helper exchange for delivered support")
        require(not completed or outcome["operation_started"], "Success without starting an operation")
    return {**outcome, "completed": completed if known else None,
            "assisted_start": (outcome["operation_started"] and delivered and decision.get("help_used") is True)
            if known else None, "help_delivered": delivered if known else None,
            "midway_exit": (outcome["outcome"] == "abandon_midway") if known else None,
            "lower_avoid": (outcome["outcome"] == "avoid_without_attempt") if known else None,
            "initial_defer": (applied == "defer_goal") if applied else None,
            "initial_drop": (applied == "drop_goal") if applied else None,
            "ordinary_app": (applied == "habitual_app") if applied else None,
            "no_app": (applied == "no_app") if applied else None,
            "strategy_status": decision.get("strategy_status"), "strategy_source": decision.get("strategy_source")}


def fixed_context_sha(request, module, arm, case):
    from frozen_clinic_booking import normalize_experience
    normalized = normalize_experience(request, arm, case)
    # Needs scores and their derived ordinary App options are independent upstream choices.
    # Actual incoming packets remain available by fingerprint, including all upstream outputs.
    packet = request_packet(normalized)
    if module == "app_plan":
        packet.pop("digital_needs")
        packet.pop("channels")
        packet["actions"] = [a for a in packet["actions"] if not a.startswith("habitual_app@")]
    if module == "strategy":
        packet.pop("task_appraisal")
    for msg in normalized["messages"]:
        if msg["role"] == "user":
            start = msg["content"].index("{")
            _, consumed = json.JSONDecoder().raw_decode(msg["content"][start:])
            msg["content"] = msg["content"][:start] + json.dumps(packet, sort_keys=True, ensure_ascii=False) + msg["content"][start+consumed:]
    return fingerprint(normalized)


def gate_reception(rows, calls, arm, case):
    from frozen_clinic_booking import DESCRIPTION, normalize_experience
    requests = [r for r in rows if r["kind"] == "request"]
    plans = [(r, c) for r, c in zip(requests, calls, strict=True) if r["module"] == "app_plan"]
    if not plans:
        return dict(first_choice="not_reached", first_parse_status=None, repairs=[])
    first = plans[0][1]
    initial, = [r for r in rows if (r["module"], r["kind"], r.get("phase")) == ("app_plan", "parse", "initial")]
    first_choice = ((initial.get("parsed") or {}).get("intent") or {}).get("kind") or booking_action(first["raw"])
    fields, partial, _ = response_fields(first["raw"])
    repairs = []
    for r, call in plans[1:]:
        request = call["request"]
        try:
            packet = request_packet(request)
        except (ValueError, KeyError):
            packet = {}
        # Some target-only repair contracts omit the prior record. A present record must always be correct.
        prior = case["_audit_prior_episode_id"] in json.dumps(packet, ensure_ascii=False)
        if prior:
            normalize_experience(request, arm, case)
        repairs.append(dict(phase=r["phase"], prior_visible=prior,
                            task_visible=DESCRIPTION in json.dumps(packet, ensure_ascii=False),
                            preserved_fields=sorted((packet.get("preserve") or {}).keys())))
    return dict(first_choice=first_choice, first_parse_status=initial["status"],
                first_finish_reason=first["finish_reason"], complete_json=parse_compact_reply(first["raw"]) is not None,
                echoed_input="schema_version" in fields and ("inputs" in fields or "inputs" in partial), repairs=repairs)


def audit_branch(slot, case, pre, path):
    from frozen_clinic_booking import DESCRIPTION, FAMILY, prior_episode
    baseline = path.parents[1] / "preflight" / slot["case"] / slot["experience"]
    proof = pre["cases"][slot["case"]][slot["experience"]]
    case = {**case, "_audit_prior_episode_id": prior_episode(case, slot["experience"])["episode_id"]}
    receipt, fixture, target, activity, calls = [_read(path / f) for f in
        ("complete.json", "fixture.json", "target.json", "export.json", "calls.json")]
    require(receipt["slot"] == slot and receipt["artifacts"] == {name: digest(path / name) for name in
            ("calls.json", "fixture.json", "target.json", "export.json")}, "Modified executed branch")
    require(fixture == _read(baseline / "fixture.json"), "Live fixture differs from preflight")
    if "case" in fixture:
        require(fixture["case"] == slot["case"], "Live fixture addresses another person-hour")
    require(fixture["episode_id"] == case["_audit_prior_episode_id"] and
            fixture["opportunity_id"] == case["opportunity_id"] == target["opportunity_id"] and
            fixture["current_task_id"] == case["task_id"] == target["task_id"] != fixture["task_id"],
            "Prior and current booking identities differ from design")
    rows = read_trace(path / "trace")
    common = measure(case, "combined", rows, activity, calls)
    outcome = actual_endpoints(case, rows, target, common)
    decision = single(rows, "task", "decision")
    helper_results = [r["parsed"] for r in rows if (r["module"], r["kind"]) == ("helper", "parse") and r.get("parsed")]
    helper = helper_results[-1] if helper_results else {}
    if outcome["help_delivered"]:
        require(helper.get("responded") is True, "Delivered support lacks the family helper's affirmative response")
    outcome.update(requested_support_style=decision.get("requested_support_style"),
                   family_responded=helper.get("responded"),
                   family_response_style=helper.get("support_style"),
                   family_proxy_completion_level=helper.get("proxy_completion_level"))
    phase_counts, requests, repairs, tokens = Counter(), Counter(), Counter(), Counter()
    prior_mentions = Counter()
    actions = []
    normalized, inputs, provider_ids = {}, {}, []
    native = [r for r in rows if r["kind"] == "request"]
    for event, call in zip(native, calls, strict=True):
        module = event["module"]
        provider_ids.append(call["response_id"])
        require(bool(call["response_id"]), "Missing provider identity")
        usage = {k: call["usage"][k] for k in ("prompt_tokens", "completion_tokens", "total_tokens")}
        require(usage["prompt_tokens"] + usage["completion_tokens"] == usage["total_tokens"], "Token arithmetic differs")
        tokens.update(usage)
        requests[module] += 1
        if fixture["episode_id"] in json.dumps(call["request"], ensure_ascii=False):
            prior_mentions[f"{module}.{event['phase']}"] += 1
        if event["phase"] == "repair":
            repairs[module] += 1
        if event["phase"] != "initial":
            continue
        req = call["request"]
        if module in STAGES:
            phase_counts[module] += 1
            require(DESCRIPTION in json.dumps(req, ensure_ascii=False), "Decision did not receive booking facts")
            normalized[module] = fixed_context_sha(req, module, slot["experience"], case)
            inputs[module] = call["request_sha256"]
            packet = request_packet(req)
            if module == "app_plan":
                require(packet["targets"] == proof["targets"] and packet["defer_options"] == proof["defer_options"],
                        "Live booking or deferral options changed")
                actions = list(packet["actions"])
            if module in {"task_appraisal", "strategy"}:
                task = packet["Current Task"] if module == "task_appraisal" else packet["task"]
                require(task["task_id"] == target["task_id"] and task["task_family"] == FAMILY,
                        "Lower-stage judgment references a different operation")
        elif module == "retry_review":
            task = request_packet(req)["task"]
            require(task["task_id"] == target["task_id"] and task["description"] == DESCRIPTION, "Retry concerns another task")
    require(all(count == 1 for count in phase_counts.values()) and inputs.get("app_needs") == proof["needs_sha256"],
            "Wrong starting input or duplicate initial requests")
    require(dict(phase_counts) == receipt["exposure"]["inspected_initial_stages"], "Independent stage coverage differs")
    require(actions == receipt["exposure"]["live_actions"], "Recorded live menu differs from the wire")
    require(not outcome["entered"] or outcome["technical_failure"] or {"task_appraisal", "strategy"} <= phase_counts.keys(),
            "Admitted completed route skipped lower-stage requests")
    require(outcome["entered"] is not False or not ({"task_appraisal", "strategy"} & phase_counts.keys()),
            "Nonadmitted case unexpectedly invoked strategy")
    reception = gate_reception(rows, calls, slot["experience"], case)
    validation = {module: [r["status"] for r in rows if r["module"] == module and r["kind"] == "parse"]
                  for module in ("app_needs", "app_plan", "task_appraisal", "strategy", "support_preference", "helper")
                  if module in requests}
    return ({**slot, **outcome, "plan_reception": reception, "phone_valid": activity["status"] == "valid",
             "module_parse_statuses": validation, "displayed_actions": actions, "menu_sha256": fingerprint(actions),
             "outcome_model": decision.get("outcome_model"), "llm_weights": decision.get("llm_weights"),
             "success_probability": decision.get("success_probability"), "abandon_probability": decision.get("abandon_probability"),
             "prior_episode_id": fixture["episode_id"], "current_task_id": target["task_id"],
             "baseline_sha256": fixture["baseline_sha256"], "inspected_stages": dict(phase_counts),
             "prior_episode_id_mentions_by_module_phase": dict(prior_mentions),
             "fixed_context_sha256": normalized, "actual_request_sha256": inputs,
             "requests": dict(requests), "repairs": dict(repairs),
             "calls_sha256": digest(path / "calls.json")}, provider_ids, tokens)


def counts(rows):
    def weights(field):
        observed = [r[field] for r in rows if r.get(field)]
        if not observed:
            return dict(n=0, mean={})
        means = {k: sum(values[k] for values in observed) / len(observed) for k in observed[0]}
        return dict(n=len(observed), mean=means)
    return dict(branches=len(rows), final_intents=dict(Counter(r["task_intent"] for r in rows if r["task_intent"])),
                technical_failures=sum(r["technical_failure"] for r in rows),
                stage_reach=dict(sum((Counter(r.get("inspected_stages", {})) for r in rows), Counter())),
                outcomes={e: sum_observed(r[e] for r in rows) for e in ENDPOINTS},
                settlement=dict(Counter(r["outcome"] for r in rows if r["outcome"])),
                strategy_weights={k: weights(k) for k in ("raw_strategy_scores", "llm_weights", "blended_weights")},
                strategy_sources=dict(Counter(r["strategy_source"] for r in rows if r.get("strategy_source"))),
                first_plan_status=dict(Counter(r["plan_reception"]["first_parse_status"] for r in rows)),
                within_cell_disagreement={k: pair_disagreement((a[k], b[k]) for a, b in combinations(rows, 2))
                                          for k in ("task_intent", "independent_start", "help_sent")})


def design_summary(rows, cases, arms):
    repeats = (1, 2, 3)
    index = {(r["case"], r["experience"], r["repeat"]): r for r in rows}
    require(len(rows) == len(index) == 27 and set(index) == set(product(cases, arms, repeats)),
            "Missing or duplicate three-arm replicate")
    persons = {}
    for case in cases:
        panel = [r for r in rows if r["case"] == case]
        require(len({r["baseline_sha256"] for r in panel}) == 1, "Person did not use a common frozen baseline")
        require(len({r["current_task_id"] for r in panel}) == len({r["prior_episode_id"] for r in panel}) == 1,
                "Person's task identities changed across arms")
        for mod in STAGES:
            hashes = {r["fixed_context_sha256"][mod] for r in panel if mod in r["fixed_context_sha256"]}
            require(len(hashes) <= 1, f"{case} {mod}: non-treatment inputs differ")
        weights = {fingerprint(r["rule_weights"]) for r in panel if r["rule_weights"] is not None}
        require(len(weights) <= 1, "An admitted branch received different strategy rule priors")
        for stage in ("strategy", "outcome"):
            draws = {r["samples"][stage]["draw"] for r in panel if stage in r["samples"]}
            require(len(draws) <= 1, "Environment draw changed within a person")
        cells = {arm: counts([index[case, arm, rep] for rep in repeats]) for arm in arms}
        pairs = {}
        for a, b in combinations(arms, 2):
            pairs[f"{a}_to_{b}"] = {m: pair_disagreement((index[case, a, rep][m], index[case, b, rep][m])
                for rep in repeats) for m in ("task_intent", "independent_start", "help_sent", "completed")}
        persons[case] = dict(cells=cells, paired_disagreement=pairs,
                             distinct_live_menus=len({r["menu_sha256"] for r in panel if r["displayed_actions"]}))
    pooled = {arm: {k: v for k, v in counts([r for r in rows if r["experience"] == arm]).items()
                    if k != "within_cell_disagreement"} for arm in arms}
    return persons, pooled


def audit(frozen, run):
    from frozen_clinic_booking import EXPERIENCES, selected
    from run_frozen_clinic_booking import check_inputs, verify
    pre, cases = verify(frozen, run), selected(frozen)
    for name, case in cases.items():
        proofs = []
        for arm in EXPERIENCES:
            captured = _read(run / "preflight" / name / arm / "inputs.json")
            proof = check_inputs(captured, case, arm)
            require(proof == pre["cases"][name][arm], "Preflight no longer matches the sealed comparison")
            proofs.append(proof["frozen_context_sha256"])
        require(len(set(map(fingerprint, proofs))) == 1, "Offline comparisons differ outside the prior facts")
    rows, ids, usage = [], [], Counter()
    for slot in pre["order"]:
        row, responses, tokens = audit_branch(slot, cases[slot["case"]], pre, run / "trials" / slot["trial"])
        rows.append(row)
        ids.extend(responses)
        usage.update(tokens)
    require(len(ids) == len(set(ids)) <= pre["max_http"], "Duplicate provider responses or budget exceeded")
    complete = _read(run / "run-complete.json")
    require(complete["branches"] == len(rows) == 27 and complete["http_requests"] == len(ids) and
            complete["preflight_sha256"] == digest(run / "preflight.json"), "Run completion receipt differs")
    persons, pooled = design_summary(rows, cases, EXPERIENCES)
    return dict(people=len(cases), branches=len(rows), model=pre["model"], provider_requests=len(ids),
                usage=dict(usage), requests_by_module=dict(sum((Counter(r["requests"]) for r in rows), Counter())),
                repairs_by_module=dict(sum((Counter(r["repairs"]) for r in rows), Counter())),
                preflight_sha256=digest(run / "preflight.json"), source_sha256=pre["source_sha256"],
                scorer_sha256=digest(Path(__file__)),
                scorer_dependency_sha256={name: digest(Path(__file__).with_name(name)) for name in
                    ("score_frozen_login_experience_channel.py", "score_login_information_value.py",
                     "run_frozen_phone_policy.py", "check_social_memory_run.py", "run_habit_execution_probe.py",
                     "run_login_value_pairs.py", "frozen_clinic_booking.py", "run_frozen_clinic_booking.py")},
                case_results=persons, pooled_frozen_branch_counts=pooled,
                decisions=rows)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("frozen", "run", "output"):
        cli.add_argument(name, type=Path)
    args = cli.parse_args()
    write_json(args.output, audit(args.frozen, args.run))
