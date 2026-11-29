import asyncio
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from frozen_login_experience import (
    FAMILY, assert_wire_experience, install_prior_login, normalized_experience_request, prior_episode,
)
from proto.memory.packet import build_task_relevant_memory_packet

CASE = dict(agent_id=3, day=4, hour=10, opportunity_id="community-activity")


class Status(dict):
    async def get(self, key, default=None):
        return super().get(key, default)


def message(data):
    return {"messages": [
        {"role": "system", "content": "One reply."},
        {"role": "user", "content": "Return one JSON object only.\n" + json.dumps(data)},
    ], "parameters": {"temperature": 0.7}}


def test_actual_wire_normalization_is_local_to_assigned_event():
    original = dict(episode_id="real-earlier-failure", outcome_type="failure_after_attempt")
    observed = {}
    for outcome in ("success", "failure"):
        row = prior_episode(CASE, outcome)
        wire = message({"history": [original, row], "prior_ids": [row["episode_id"]]})
        assert assert_wire_experience(wire, outcome, CASE) == 1
        observed[outcome] = normalized_experience_request(wire, outcome, CASE)
        assert row["outcome_type"] in wire["messages"][1]["content"]
    assert observed["success"] == observed["failure"]
    assert "failure_after_attempt" in observed["failure"]["messages"][1]["content"]
    with pytest.raises(ValueError, match="differs"):
        assert_wire_experience(wire, "success", CASE)
    with pytest.raises(ValueError, match="No factual"):
        assert_wire_experience(message({"prior_ids": [row["episode_id"]]}), "failure", CASE)


def test_native_model_views_keep_background_and_numeric_features_separate(monkeypatch):
    import proto
    from proto.experience_memory import extract_memory_features

    current = {"episode_id": "today-at-9", "task_id": "current-task", "day": 3, "hour": 9,
               "task_family": FAMILY, "outcome_type": "avoid_without_attempt"}
    baseline = Status(recent_episode_buffer=[current], task_domain_memory={FAMILY: {"attempt_count": 3}},
                      proto_goal_state_json={"opportunities": {"community-activity": {
                          "template": {"task_id": "current-task"}}}})
    resident = SimpleNamespace(id=3, status=baseline)
    original = deepcopy(baseline)
    async def rendered(**kwargs):
        return kwargs["recent_task_episodes"]
    agent = SimpleNamespace(run_app_entry_rollout_hour=rendered, _build_task_relevant_memory_packet=build_task_relevant_memory_packet,
                            extract_memory_features=extract_memory_features)
    monkeypatch.setattr(proto, "agent", agent, raising=False)
    args = dict(task=SimpleNamespace(task_family=FAMILY), task_domain_memory=baseline["task_domain_memory"],
                help_effect_memory={}, recent_episode_summary={"recent_same_task_failure_count": 2},
                event_log=[], recent_episode_buffer=[current], simulation_day=3, tick_seconds=36001)
    original_packet = build_task_relevant_memory_packet(**args)
    feature_function = agent.extract_memory_features

    async def run():
        fingerprints = []
        for outcome in ("success", "failure"):
            view = await install_prior_login(resident, CASE, outcome)
            fingerprints.append(view.receipt["baseline_sha256"])
            assert view.receipt["task_id"] != view.receipt["linked_current_task_id"]
            with view:
                rows = await agent.run_app_entry_rollout_hour(
                    agent_id=3, simulation_day=3, tick_seconds=36001, recent_task_episodes=[current])
                assert rows == [view.receipt["episode"], current]
                packet = agent._build_task_relevant_memory_packet(**args)
                assert assert_wire_experience(message(packet), outcome, CASE) == 1
                assert {k: packet[k] for k in original_packet if k != "recent_task_episodes"} == {
                    k: v for k, v in original_packet.items() if k != "recent_task_episodes"}
                assert agent.extract_memory_features is feature_function
                assert baseline == original
            assert agent._build_task_relevant_memory_packet(**args) == original_packet
            assert agent.run_app_entry_rollout_hour is rendered
        assert len(set(fingerprints)) == 1
    asyncio.run(run())


def test_reject_existing_location_receipt():
    status = Status(proto_goal_state_json={"opportunities": {"community-activity": {
        "noticeboard_result": {"place": "known"}}}})
    with pytest.raises(ValueError, match="current location"):
        asyncio.run(install_prior_login(SimpleNamespace(id=3, status=status), CASE, "success"))
