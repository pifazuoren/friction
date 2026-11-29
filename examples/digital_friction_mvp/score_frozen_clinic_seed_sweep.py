"""Audit paired environment-seed changes with the original clinical booking judgments held fixed."""
import argparse
from collections import Counter, defaultdict
from itertools import combinations, product
from math import isclose
from pathlib import Path
from types import SimpleNamespace

from frozen_clinic_booking import CASES, EXPERIENCES, selected
from frozen_login_value_world import _read
from proto.llm_trace import _redact
from proto.outcome_model import allowed_outcome_keys_for_strategy
from proto.paired_random import PairedRandomProvider
from run_frozen_phone_policy import measure
from run_habit_execution_probe import digest, write_json
from run_login_value_pairs import fingerprint, read_trace, require
from score_frozen_clinic_booking import STAGES, actual_endpoints, audit as original_audit
from score_frozen_login_experience_channel import single
from score_login_information_value import pair_disagreement, sum_observed

ORIGINAL_SEED = 101
ADDITIONAL_SEEDS = (102, 103, 104)
STRATEGIES = ("attempt_self", "seek_help_then_attempt", "avoid")
ENDPOINTS = ("entered", "operation_started", "independent_start", "help_request_created", "help_sent",
             "help_delivered", "assisted_start", "midway_exit", "completed", "lower_avoid")
TOKEN_KEYS = ("prompt_tokens", "completion_tokens", "total_tokens")


def verify_samples(events, case, target, route, decision, seed, original_weights):
    """Reproduce both random draws and check the corresponding realized routes with their native ordering."""
    samples = {}
    for event in events:
        module = event["module"]
        if event["kind"] != "sample" or module not in {"strategy", "outcome"}:
            continue
        index = route["decision_index"]
        expected = PairedRandomProvider(seed).rng(case["agent_id"], target["opportunity_id"], index, module).random()
        require(module not in samples and event["paired_profile_id"] == case["agent_id"] and
                event["environment_pair_seed"] == seed and event["decision_index"] == index and
                event["opportunity_id"] == target["opportunity_id"] and event["task_id"] == target["task_id"] and
                event["draw"] == expected, "Wrong environment sample identity, seed, decision or draw")
        if module == "strategy":
            keys = STRATEGIES
            weights = event["final_weights"]
            require(weights == original_weights, "Operative strategy probabilities differ from the frozen provider sample")
        else:
            keys = allowed_outcome_keys_for_strategy(SimpleNamespace(strategy_type=decision["action"]))
            weights = event["distribution"]
        require(set(weights) == set(keys) and all(0 <= w <= 1 for w in weights.values()) and
                isclose(sum(weights.values()), 1.0), "Invalid recorded probability distribution")
        action, cumulative = keys[-1], 0.0
        for key in keys:
            cumulative += weights[key]
            if expected < cumulative or (module == "strategy" and expected == cumulative):
                action = key
                break
        require(action == event["action"], "Realized action is inconsistent with the probability draw")
        if module == "outcome":
            require(action == decision["outcome"], "Outcome draw and settled task disagree")
        elif decision.get("requested_strategy_type"):
            require(action == decision["requested_strategy_type"], "Draw and requested strategy disagree")
        samples[module] = dict(draw=expected, action=action, probabilities=weights)
    require("strategy" in samples, "Missing frozen strategy draw")
    if decision.get("status") == "completed":
        require(("outcome" in samples) == (decision["action"] != "avoid"), "Outcome draw missing or unexpected")
    return samples


def exchanges(rows, calls):
    seen = Counter()
    native = [r for r in rows if r["kind"] == "request"]
    for index, (event, call) in enumerate(zip(native, calls, strict=True), start=1):
        group = event["module"], event["phase"]
        seen[group] += 1
        yield (*group, seen[group]), index, event, call


def verify_provenance(source_rows, source_calls, source_hash, rows, calls, physical):
    """Count logical reuse only after matching the same trial, stage, repair ordinal, input and answer."""
    native_replies = [r for r in rows if r["kind"] == "response"]
    replies = {r["call_id"]: r for r in native_replies}
    requests = [r for r in rows if r["kind"] == "request"]
    require(len(replies) == len(native_replies) == len(requests) and {r["call_id"] for r in requests} == set(replies),
            "Missing, duplicate or unpaired native reply")
    original = {key: (index, event, call) for key, index, event, call in exchanges(source_rows, source_calls)}
    upstream = []
    counts = defaultdict(Counter)
    usage = defaultdict(Counter)
    ids = []
    physical_indices = []
    for key, _, event, call in exchanges(rows, calls):
        module = key[0]
        reply = replies[event["call_id"]]
        require(call["response_id"] and (reply["module"], reply["phase"], reply["raw"]) ==
                (*key[:2], _redact(call["raw"], ())), "Native call/response envelope or provider identity differs")
        require(key == (call["module"], call["phase"], call["ordinal"]), "Logical exchange and native stage differ")
        old_index, old_event, old = original.get(key, (None, None, None))
        is_match = old is not None and old["request"] == call["request"]
        origin = call["origin"]
        require(origin == ("original" if is_match else "new"), "Incorrect routing of an exact original request")
        if module in STAGES:
            upstream.append(key)
            require(is_match, "Upstream prompt differs from the original trial")
        if is_match:
            require(call["physical_dispatched"] is False and call["source_index"] == old_index and
                    call["source_call_id"] == old_event["call_id"] and call["source_calls_sha256"] == source_hash and
                    call["source_row_sha256"] == fingerprint(old) and call["physical_index"] is None and
                    all(call[k] == v for k, v in old.items()), "Reused response or source provenance differs")
        else:
            index = call["physical_index"]
            require(call["physical_dispatched"] is True and type(index) is int and 1 <= index <= len(physical)
                    and all(call.get(k) is None for k in
                            ("source_index", "source_call_id", "source_calls_sha256", "source_row_sha256")),
                    "Fresh response has invalid physical provenance")
            receipt = physical[index - 1]
            require(all(call[k] == v for k, v in receipt.items()), "Physical provider receipt and answer differ")
            physical_indices.append(index)
            ids.append(call["response_id"])
        tokens = {k: call["usage"][k] for k in TOKEN_KEYS}
        require(all(type(v) is int and v >= 0 for v in tokens.values()) and
                tokens["total_tokens"] == tokens["prompt_tokens"] + tokens["completion_tokens"],
                "Incorrect provider token arithmetic")
        usage[origin].update(tokens)
        counts[origin][module] += 1
    require(upstream == [key for key in original if key[0] in STAGES], "Missing, reordered or extra upstream exchange")
    require(sorted(physical_indices) == list(range(1, len(physical) + 1)), "Unmatched or duplicated physical receipt")
    return counts, usage, ids


def endpoints(case, rows, target, activity, calls, seed, baseline):
    # Historical endpoint verification also checks the 101 draw. Check all sample rows separately at the current
    # seed, then pass the original route, helper, settlement and ledger to its seed-independent endpoint checks.
    common = measure(case, "combined", rows, activity, calls)
    non_samples = [r for r in rows if not (r["kind"] == "sample" and r["module"] in {"strategy", "outcome"})]
    out = actual_endpoints(case, non_samples, target, common)
    decision = single(rows, "task", "decision")
    route = single(rows, "hourly_intention", "hourly_intention")
    samples = verify_samples(rows, case, target, route, decision, seed, baseline["samples"]["strategy"]["final_weights"])
    require(out["task_intent"] == baseline["task_intent"] and out["raw_strategy_scores"] == baseline["raw_strategy_scores"]
            and out["appraisal"] == baseline["appraisal"] and out["needs"] == baseline["needs"],
            "Validated upstream judgment differs from the original")
    for field in ("strategy_source", "rule_weights", "blended_weights"):
        if decision.get("status") == "completed":
            require(out[field] == baseline[field], "Frozen strategy source or weights changed")
    helpers = [r["parsed"] for r in rows if (r["module"], r["kind"]) == ("helper", "parse") and r.get("parsed")]
    helper = helpers[-1] if helpers else {}
    if out["help_delivered"]:
        require(helper.get("responded") is True, "Settled delivery missing affirmative family response")
    return {**{k: out[k] for k in ENDPOINTS}, "technical_failure": out["technical_failure"], "outcome": out["outcome"],
            "strategy_source": baseline["strategy_source"], "selected_strategy": samples["strategy"]["action"],
            "samples": samples, "requested_support_style": decision.get("requested_support_style"),
            "family_responded": helper.get("responded"), "family_response_style": helper.get("support_style")}


def count(rows):
    return dict(branches=len(rows), endpoints={k: sum_observed(r[k] for r in rows) for k in ENDPOINTS},
                technical_failures=sum(r["technical_failure"] for r in rows),
                strategy_sources=dict(Counter(r["strategy_source"] for r in rows)),
                sampled_strategies=dict(Counter(r["selected_strategy"] for r in rows)),
                settlements=dict(Counter(r["outcome"] for r in rows if r["outcome"] is not None)))


def panel_results(rows, cases=CASES, arms=EXPERIENCES):
    seeds = (ORIGINAL_SEED, *ADDITIONAL_SEEDS)
    by = {(r["seed"], r["case"], r["experience"], r["repeat"]): r for r in rows}
    require(len(rows) == len(by) and set(by) == set(product(seeds, cases, arms, (1, 2, 3))),
            "Incomplete or duplicate seed/person/experience/original-sample panel")
    by_seed = {}
    for seed in seeds:
        seeded = [r for r in rows if r["seed"] == seed]
        for person in cases:
            person_rows = [r for r in seeded if r["case"] == person]
            for module in ("strategy", "outcome"):
                draws = {r["samples"][module]["draw"] for r in person_rows if module in r["samples"]}
                require(len(draws) <= 1, "Draws differ across matched person/seed histories or repeats")
        compared = {}
        for a, b in combinations(arms, 2):
            pairs = [(by[seed, p, a, rep], by[seed, p, b, rep]) for p, rep in product(cases, (1, 2, 3))]
            compared[f"{a}_to_{b}"] = {k: pair_disagreement((x[k], y[k]) for x, y in pairs)
                                      for k in ("selected_strategy", "independent_start", "help_sent", "completed")}
        by_seed[str(seed)] = dict(overall=count(seeded),
            by_person={p: count([r for r in seeded if r["case"] == p]) for p in cases},
            by_experience={a: count([r for r in seeded if r["experience"] == a]) for a in arms},
            paired_experience_differences=compared)
    cells = {}
    for person, arm in product(cases, arms):
        cell = [r for r in rows if (r["case"], r["experience"]) == (person, arm)]
        original = [r for r in cell if r["seed"] == ORIGINAL_SEED]
        probabilities = {k: sum(r["samples"]["strategy"]["probabilities"][k] for r in original) / 3 for k in STRATEGIES}
        cells.setdefault(person, {})[arm] = dict(mean_strategy_probability_over_three_original_judgments=probabilities,
            realized_by_seed={str(s): count([r for r in cell if r["seed"] == s]) for s in seeds})
    vs_original = {}
    for seed in ADDITIONAL_SEEDS:
        pairs = [(by[ORIGINAL_SEED, p, a, rep], by[seed, p, a, rep]) for p, a, rep in product(cases, arms, (1, 2, 3))]
        vs_original[str(seed)] = {k: pair_disagreement((x[k], y[k]) for x, y in pairs)
                                  for k in ("selected_strategy", "operation_started", "help_sent", "outcome", "completed")}
    return dict(by_seed=by_seed, by_person_and_experience=cells, paired_differences_from_original_seed=vs_original)


def audit(frozen, original, sweep):
    from run_frozen_clinic_seed_sweep import proof_trace_hash, semantic_trace, verify

    cases = selected(frozen)
    pre = verify(frozen, original, sweep, cases)
    reference = original_audit(frozen, original)
    source = {}
    rows = []
    original_ids = set()
    for baseline, proof in zip(reference["decisions"], pre["golden"], strict=True):
        trial = baseline["trial"]
        directory = original / "trials" / trial
        source_calls = _read(directory / "calls.json")
        source_rows = read_trace(directory / "trace")
        golden = sweep / "golden" / trial
        semantic = semantic_trace(golden)
        require(proof == dict(trial=trial, logical=len(source_calls), original_reuse=len(source_calls), physical=0,
                              events_sha256=fingerprint(semantic), trace_sha256=proof_trace_hash(golden)) and
                semantic == semantic_trace(directory), "Seed 101 native reproduction disagrees with the sealed baseline")
        source[trial] = (baseline, directory, source_calls, source_rows)
        original_ids.update(c["response_id"] for c in source_calls)
        slot = {k: baseline[k] for k in ("case", "experience", "repeat")}
        target, activity = (_read(directory / n) for n in ("target.json", "export.json"))
        out = endpoints(cases[slot["case"]], source_rows, target, activity, source_calls, ORIGINAL_SEED, baseline)
        require(all(out[k] == baseline[k] for k in ENDPOINTS), "Baseline endpoint reconstruction differs")
        rows.append(dict(**slot, seed=ORIGINAL_SEED, trial=trial, original_trial=trial, **out))
    counts_by_origin = defaultdict(Counter)
    tokens_by_origin = defaultdict(Counter)
    new_ids = []
    fresh_prompt_groups = defaultdict(list)
    for slot, proof in zip(pre["order"], pre["upstream"], strict=True):
        trial = slot["original_trial"]
        baseline, directory, source_calls, source_rows = source[trial]
        path = sweep / "trials" / slot["trial"]
        require(all(slot[k] == baseline[k] for k in ("case", "experience", "repeat")),
                "Replayed provider sample belongs to another frozen condition")
        receipt = _read(path / "complete.json")
        require(receipt["slot"] == slot and all(h == digest(path / n) for n, h in receipt["artifacts"].items()) and
                all(n in receipt["artifacts"] for n in ("calls.json", "fixture.json", "target.json", "export.json")),
                "Completed branch differs from native receipt")
        require(_read(path / "fixture.json") == _read(directory / "fixture.json"), "Frozen task/person/experience changed")
        events = read_trace(path / "trace")
        calls = _read(path / "calls.json")
        physical_path = path / "physical.json"
        trace_sha = digest(next((path / "trace").glob("*.jsonl")))
        require(receipt["trace_sha256"] == trace_sha and receipt["physical_sha256"] ==
                (digest(physical_path) if physical_path.exists() else None), "Sealed trace or HTTP journal changed")
        physical = _read(physical_path) if physical_path.exists() else []
        counts_by, tokens_by, ids = verify_provenance(source_rows, source_calls, digest(directory / "calls.json"),
                                                      events, calls, physical)
        for label in ("new", "original"):
            counts_by_origin[label].update(counts_by[label])
            tokens_by_origin[label].update(tokens_by[label])
        new_ids.extend(ids)
        for c in calls:
            if c["origin"] == "new":
                key = trial, c["module"], c["phase"], c["ordinal"], c["request_sha256"]
                fresh_prompt_groups[key].append(fingerprint(c["raw"]))
        require(receipt["transport"] == {"logical": len(calls), "original_reuse": len(calls) - len(ids),
                                         "physical": len(ids)}, "Branch transport receipt differs")
        case = cases[slot["case"]]
        target, activity = (_read(path / n) for n in ("target.json", "export.json"))
        out = endpoints(case, events, target, activity, calls, slot["seed"], baseline)
        strategy = out["samples"]["strategy"]
        require(proof == dict(trial=slot["trial"], logical=sum(counts_by["original"][m] for m in STAGES),
                              trace_sha256=proof_trace_hash(sweep / "upstream" / slot["trial"]),
                              draw=strategy["draw"], action=strategy["action"],
                              weights_sha256=fingerprint(strategy["probabilities"])),
                "Live branch differs from the offline upstream certificate")
        rows.append(dict(**slot, **out, physical_requests=len(ids), reused_requests=len(calls) - len(ids),
                         calls_sha256=digest(path / "calls.json"),
                         trace_sha256=trace_sha))
    require(len(set(new_ids)) == len(new_ids) and not (original_ids & set(new_ids)),
            "Repeated or previously used provider response billed as new")
    repeats = defaultdict(Counter)
    for (_, module, _, _, _), replies in fresh_prompt_groups.items():
        if len(replies) > 1:
            repeats[module].update(groups=1, physical_answers=len(replies), different_raw_reply_groups=int(len(set(replies)) > 1))
    summary = panel_results(rows)
    complete = _read(sweep / "run-complete.json")
    reuse_count = sum(counts_by_origin["original"].values())
    require(complete["branches"] == len(pre["order"]) == 81 and
            complete["preflight_sha256"] == digest(sweep / "preflight.json") and
            complete["http_requests"] == len(new_ids) and complete["transport"] == {
                "logical": len(new_ids) + reuse_count, "original_reuse": reuse_count, "physical": len(new_ids)},
            "Run completion or physical costs differ from reconstructed provider exchanges")
    return dict(people=len(cases), original_llm_judgment_panel=27, original_seed=ORIGINAL_SEED,
                additional_environment_seeds=ADDITIONAL_SEEDS, baseline_branches=27, additional_branches=81,
                model=reference["model"], original_http_requests=reference["provider_requests"],
                original_http_usage=reference["usage"],
                offline_reproductions=dict(original_seed_whole_native_hours=len(pre["golden"]),
                                           new_seed_upstream_through_strategy_draw=len(pre["upstream"]), http_requests=0),
                new_http_requests=len(new_ids),
                new_http_usage=dict(tokens_by_origin["new"]), reused_logical_exchanges=reuse_count,
                reused_historical_token_counts=dict(tokens_by_origin["original"]),
                new_http_requests_by_module=dict(counts_by_origin["new"]),
                reused_logical_exchanges_by_module=dict(counts_by_origin["original"]),
                exact_new_downstream_prompts_repeated_across_seeds=dict(repeats),
                native_run_source_sha256=pre["source_sha256"],
                baseline_preflight_sha256=reference["preflight_sha256"], preflight_sha256=digest(sweep / "preflight.json"),
                scorer_sha256=digest(Path(__file__)), **summary, decisions=rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("frozen", "original", "sweep", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    write_json(args.output, audit(args.frozen, args.original, args.sweep))
