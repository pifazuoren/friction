from copy import deepcopy
from itertools import product

import pytest

from proto.llm_trace import LLMRunInterrupted
from proto.paired_random import PairedRandomProvider
from run_login_value_pairs import fingerprint
from score_frozen_clinic_seed_sweep import (
    ADDITIONAL_SEEDS, ENDPOINTS, ORIGINAL_SEED, STRATEGIES, panel_results, verify_provenance, verify_samples,
)


def test_sample_reconstruction_checks_seed_and_observed_action():
    who = {"agent_id": 2}
    task = {"opportunity_id": "clinic", "task_id": "followup"}
    seed = 103
    draw = PairedRandomProvider(seed).rng(2, "clinic", 1, "strategy").random()
    weights = dict(zip(STRATEGIES, [0.0, 0.0, 1.0]))
    event = dict(**task, kind="sample", module="strategy", paired_profile_id=2, decision_index=1,
                 environment_pair_seed=seed, final_weights=weights, draw=draw, action="avoid")
    route = {"decision_index": 1}
    decision = {"status": "completed", "action": "avoid", "requested_strategy_type": "avoid"}
    assert verify_samples([event], who, task, route, decision, seed, weights)["strategy"]["action"] == "avoid"
    with pytest.raises(LLMRunInterrupted):
        verify_samples([event], who, task, route, decision, seed + 1, weights)
    with pytest.raises(LLMRunInterrupted):
        verify_samples([{**event, "action": "attempt_self"}], who, task, route, decision, seed, weights)


def test_exchange_reuse_requires_same_repair_ordinal_and_matches_physical_receipt():
    source, source_calls, events, calls, physical = [], [], [], [], []
    for index, (mod, phase) in enumerate([("strategy", "initial"), ("strategy", "repair"), ("helper", "initial")], 1):
        def native(prefix, raw):
            pair = dict(call_id=f"{prefix}{index}", module=mod, phase=phase)
            return [{**pair, "kind": "request"}, {**pair, "kind": "response", "raw": raw}]
        answer = dict(request={"x": index}, raw=f"original reply {index}", response_id=f"old-{index}",
                      usage={"total_tokens": 2, "completion_tokens": 1, "prompt_tokens": 1})
        source.extend(native("s", answer["raw"]))
        source_calls.append(answer)
        if mod == "helper":
            exchange = {**answer, "request": {"x": 99}, "raw": "new reply", "response_id": "new-helper"}
            physical.append(exchange)
            row = dict(exchange, origin="new", source_index=None, source_call_id=None, source_calls_sha256=None,
                       source_row_sha256=None, physical_dispatched=True, physical_index=1)
        else:
            row = dict(answer, origin="original", source_index=index, source_call_id=f"s{index}", source_calls_sha256="f",
                       source_row_sha256=fingerprint(answer), physical_dispatched=False, physical_index=None)
        events.extend(native("t", row["raw"]))
        calls.append({**row, "module": mod, "phase": phase, "ordinal": 1})
    counts, usage, ids = verify_provenance(source, source_calls, "f", events, calls, physical)
    assert counts["original"]["strategy"] == 2 and usage["new"]["total_tokens"] == 2 and ids == ["new-helper"]
    with pytest.raises(LLMRunInterrupted):
        verify_provenance(source, source_calls, "f", events, [calls[0], {**calls[1], "source_index": 1}, calls[2]], physical)
    with pytest.raises(LLMRunInterrupted):
        verify_provenance(source, source_calls, "f", events, calls, [*physical, *physical])


def test_complete_panel_preserves_missing_and_averages_only_the_original_judgments():
    seeds, arms = (ORIGINAL_SEED, *ADDITIONAL_SEEDS), ("a", "b")
    rows = []
    for seed, arm, rep in product(seeds, arms, (1, 2, 3)):
        probabilities = {"attempt_self": rep / 4, "seek_help_then_attempt": (4 - rep) / 4, "avoid": 0.0}
        rows.append(dict(case="p", seed=seed, experience=arm, repeat=rep,
                         samples={"strategy": {"draw": 0.4, "probabilities": probabilities}},
                         technical_failure=False, strategy_source="rule" if rep == 3 else "llm",
                         selected_strategy="attempt_self", outcome="success_self", **{k: True for k in ENDPOINTS}))
    rows[-1]["completed"] = None
    result = panel_results(rows, ("p",), arms)
    v = result["by_person_and_experience"]["p"]["a"]["mean_strategy_probability_over_three_original_judgments"]
    assert v == {"attempt_self": 0.5, "seek_help_then_attempt": 0.5, "avoid": 0.0}
    assert result["by_seed"]["104"]["overall"]["endpoints"]["completed"] == {"yes": 5, "valid": 5}
    assert result["by_seed"]["104"]["paired_experience_differences"]["a_to_b"]["completed"]["comparable"] == 2
    with pytest.raises(LLMRunInterrupted):
        panel_results(rows[:-1] + [rows[0]], ("p",), arms)
    changed = deepcopy(rows)
    changed[0]["samples"]["strategy"]["draw"] = 0.6
    with pytest.raises(LLMRunInterrupted):
        panel_results(changed, ("p",), arms)
