import asyncio
from copy import deepcopy
import json

import pytest

from check_hourly_choice_evidence import request_payload
from config_runtime import load_runtime_config
from probe_hourly_evidence import capture_cell, check_pair, prepare
from probe_hourly_intention import HOUR, load_history
from proto.app_entry.evidence import hourly_evidence_view, TASK_FACT_FIELDS
from proto.app_entry.types import AUDIT_ONLY_APP_CONTEXTS, UNCLASSIFIED_ACTIVITY


def observation():
    return {
        "recent_simulated_bundles": [{"dominant_need": "outcome leaked via another hour"}],
        "pre_hour_psychology": {"helplessness": 67},
        "recent_task_episodes": [{
            "episode_id": "earlier-login", "strategy_type": "attempt_self", "outcome_type": "failure_after_attempt",
            "avoid_reason": "helpless_avoid", "feedback_valence": "negative", "helplessness_delta": 3,
            "event_level_uncontrollability": 2, "negative_feedback": True, "support_quality": 1,
        }],
        "related_task_episode_ids": ["earlier-login"],
        "latest_reflection": {"day": 3, "text": "first-person interpretation"},
    }


@pytest.mark.parametrize(("source", "field"), [
    ("rule", "rule_interpretation"), ("rule_fallback_invalid_schema", "rule_interpretation"),
    ("llm", "llm_evaluation"), (None, "unattributed_text"),
])
def test_full_labels_actual_reflection_origin_without_changing_archived_messages(source, field):
    packet = observation()
    original = deepcopy(packet)
    new = hourly_evidence_view(packet, "full", {"source": source})
    assert new["latest_reflection"] == {"day": 3, "source": source or "unknown", field: "first-person interpretation"}
    assert new["pre_hour_psychology"] == packet["pre_hour_psychology"]
    assert hourly_evidence_view(packet, "archived", {"source": source}) == original == packet


def test_isolated_inputs_exclude_rule_attributions_and_side_channels():
    packet = observation()
    facts = hourly_evidence_view(packet, "facts_only", {})
    assert facts["recent_task_episodes"] == [{
        k: v for k, v in packet["recent_task_episodes"][0].items() if k in {"episode_id", "strategy_type", "outcome_type"}
    }]
    assert facts["related_task_episode_ids"] == ["earlier-login"]
    assert facts["pre_hour_psychology"] == {}
    numeric = hourly_evidence_view(packet, "state_only", {})
    assert numeric["pre_hour_psychology"] == packet["pre_hour_psychology"]
    assert not numeric["recent_task_episodes"] and not numeric["related_task_episode_ids"]
    for projected in (facts, numeric):
        assert projected["latest_reflection"] == {} and projected["recent_simulated_bundles"] == []
    with pytest.raises(ValueError, match="pending goal"):
        hourly_evidence_view({**packet, "current_intention": {"last_episode_ids": ["earlier-login"]}}, "state_only", {})


def test_actual_paired_needs_and_plan_messages_change_only_along_intended_sources():
    rows = asyncio.run(prepare())
    assert len(rows) == 12 and all(len(row["requests"]) == 2 for row in rows)
    pairs = {}
    for row in rows:
        pairs.setdefault((row["window"], row["evidence"]), {})[row["condition"]] = row["requests"]
        if row["evidence"] == "facts_only":
            for call in row["requests"]:
                assert set(request_payload(call)["inputs"]["recent_task_episodes"][0]) <= TASK_FACT_FIELDS
    pair = pairs["task", "state_only"]
    broken = deepcopy(pair["failure"])
    broken[1]["messages"][0]["content"] += " The previous login failed."
    with pytest.raises(ValueError, match="Uncontrolled"):
        check_pair(pair["success"], broken, "state_only")


def test_unverified_categories_preserve_activity_but_do_not_reach_new_messages_or_actions():
    history = load_history(None)
    hour = str(HOUR)
    counts = {"communication_social_context": 4, **dict.fromkeys(AUDIT_ONLY_APP_CONTEXTS, 2)}
    history.habits["context_by_hour"][hour] = counts
    history.habits["primary_context_by_hour"][hour] = {"finance_candidate_review": 3}
    history.habits["context_total_counts"] = counts
    for mode in ("full", "facts_only", "state_only"):
        for window in ("free", "task"):
            calls = asyncio.run(capture_cell("success", window, mode, history))
            for call in calls:
                wire = json.dumps(call["messages"])
                assert not any(label in wire for label in AUDIT_ONLY_APP_CONTEXTS)
            plan = request_payload(calls[1])
            shares = plan["inputs"]["day1_3_habit"]["same_hour_historical_share"]
            assert shares == {"communication_social_context": 0.4, UNCLASSIFIED_ACTIVITY: 0.6}
            assert UNCLASSIFIED_ACTIVITY not in plan["channels"]
            if window == "task":
                observed = request_payload(calls[0])["inputs"]["day1_3_habit"]
                assert observed["same_hour_primary_counts"] == {UNCLASSIFIED_ACTIVITY: 3}
                assert sum(observed["overall_context_counts"].values()) == 10
    old = asyncio.run(capture_cell("success", "task", "archived", history))
    assert all("finance_candidate_review" in json.dumps(call["messages"]) for call in old)
    packet = observation()
    packet["recent_simulated_bundles"] = [dict(
        primary_context="unknown_or_unmapped", app_context_counts=counts, opened_channel="taxonomy_profile_only",
    )]
    row, = hourly_evidence_view(packet, "full", {})["recent_simulated_bundles"]
    assert row["primary_context"] == row["opened_channel"] == UNCLASSIFIED_ACTIVITY
    assert row["app_context_counts"][UNCLASSIFIED_ACTIVITY] == 6


def test_continuous_mode_uses_labeled_hourly_inputs_and_allows_historical_replay(monkeypatch):
    monkeypatch.setenv("STAGE_MODE", "single")
    monkeypatch.setenv("STAGE_DAYS", "7")
    monkeypatch.setenv("PROTO_TASK_ENTRY_MODE", "app_context_replay_then_llm_rollout")
    monkeypatch.setenv("PROTO_HOURLY_INTENTION_MODE", "opportunity_v1")
    monkeypatch.delenv("PROTO_HOURLY_EVIDENCE_MODE", raising=False)
    assert load_runtime_config().proto_hourly_evidence_mode == "full"
    monkeypatch.setenv("PROTO_HOURLY_EVIDENCE_MODE", "archived")
    assert load_runtime_config().proto_hourly_evidence_mode == "archived"
    monkeypatch.setenv("PROTO_HOURLY_EVIDENCE_MODE", "facts_only")
    with pytest.raises(ValueError, match="continuous runs"):
        load_runtime_config()
