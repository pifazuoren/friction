import json

import pytest

from audit_p03_narrative import FACT, FEELING, HARD, check_no_leak, check_replay, check_request, check_weights
from run_login_value_pairs import fingerprint


def strategy_request(narrative=True):
    fact = "I tried the login with assistance. The task was not completed."
    packet = {
        "daily_reflection": {"text": FACT + (FEELING if narrative else ""), "mastery_signal": "avoidance"},
        "retrieved_episodic_memory": {"text": fact + (HARD if narrative else ""), "hash": "archival"},
        "task_appraisal": {"expected_help_effectiveness": 40}, "task_self_efficacy": 0,
    }
    return {"messages": [dict(role="system", content="Score three options"),
                         dict(role="user", content="Return JSON.\n" + json.dumps(packet, ensure_ascii=False))],
            "parameters": {"temperature": 0.1}}


def test_only_prior_interpretations_can_change_in_live_strategy_request():
    original = strategy_request()
    ablated = strategy_request(False)
    assert check_request(original, original, "P03-D5-19", "strategy", "retained") == 2
    assert check_request(original, ablated, "P03-D5-19", "strategy", "removed") == 2
    ablated["messages"][1]["content"] = ablated["messages"][1]["content"].replace('"archival"', '"new hash"')
    with pytest.raises(ValueError, match="Wire differs"):
        check_request(original, ablated, "P03-D5-19", "strategy", "removed")
    with pytest.raises(ValueError, match="remains"):
        check_no_leak({"messages": [dict(role="user", content=f"New reminder: {HARD.strip()}")]})


def test_actions_verified_against_original_reply_weights_and_matched_draw():
    rules = {"attempt_self": .2, "seek_help_then_attempt": .5, "avoid": .3}
    raw = {"attempt_self_score": 0., "seek_help_score": 1., "avoid_score": 0.}
    row = {"rule_weights": rules, "strategy_draw": .45, "strategy_source": "hybrid_blended",
           "raw_strategy_scores": dict(raw), "llm_weights": dict(attempt_self=0., seek_help_then_attempt=1., avoid=0.),
           "final_weights": dict(attempt_self=.06, seek_help_then_attempt=.85, avoid=.09),
           "requested_strategy": "seek_help_then_attempt"}
    prior = {"rule_weights": rules, "strategy_draw": .45}
    check_weights(raw, row, prior)
    row["requested_strategy"] = "avoid"
    with pytest.raises(ValueError, match="sampled native action"):
        check_weights(raw, row, prior)


def test_pinned_upstream_reply_cannot_be_counted_as_a_new_exchange():
    request = strategy_request()
    original = dict(response_id="previous", raw="{}", model="model", state="answered",
                    request=request, request_sha256=fingerprint(request))
    replay = dict(**original, dispatched=False, source_trial_id="003", source_module="app_plan",
                  source_request_sha256=fingerprint(request), provenance="fixed_parent_response")
    check_replay(replay, original, "003", "app_plan")
    for change in (dict(dispatched=True), dict(raw='{"x":1}'), dict(source_trial_id="001")):
        with pytest.raises(ValueError, match="archived provider exchange"):
            check_replay({**replay, **change}, original, "003", "app_plan")
