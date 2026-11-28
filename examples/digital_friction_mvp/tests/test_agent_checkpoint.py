import asyncio
import json
import random
import subprocess
import sys
from pathlib import Path
from collections import deque
from copy import deepcopy
from types import SimpleNamespace

import numpy as np
import pytest

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from proto.agent_checkpoint import CACHES, capture_agent, capture_worker_state, restore_agent, restore_worker_state
from proto.paired_random import PairedRandomProvider


class LocalSparseEmbedding:
    # Equal vectors intentionally exercise insertion-order tie breaking.
    def embed(self, texts):
        return (SimpleNamespace(indices=np.array([1]), values=np.array([1.0])) for _ in texts)

    query_embed = embed


def actor(cls, agent_id):
    from agentsociety.agent.memory_config_generator import MemoryAttribute
    from agentsociety.agent.distribution import ConstantDistribution
    from agentsociety.cityagent.memory_config import DEFAULT_DISTRIBUTIONS, memory_config_societyagent
    from agentsociety.memory import Memory

    env = SimpleNamespace(get_datetime=lambda: (2, 82801))
    distributions = dict(DEFAULT_DISTRIBUTIONS, home_aoi_id=ConstantDistribution(7), work_aoi_id=ConstantDistribution(7))
    config = memory_config_societyagent(distributions, cls.StatusAttributes)
    config.attributes["memory_text"] = MemoryAttribute(
        name="memory_text", description="indexed note", type=str, default_or_value="initial", whether_embedding=True
    )
    memory = Memory(env, LocalSparseEmbedding(), config)
    memory.stream._memories = deque(maxlen=2)
    return cls(agent_id, f"agent-{agent_id}", SimpleNamespace(environment=env, llm=None), memory)


def run_native_actor_check(cls):
    from proto.agent import DigitalHelplessnessAgent
    from proto.family_helper_agent import FamilyHelperAgent

    async def exercise():
        src, dest = actor(cls, 7), actor(cls, 7)
        await src.status.update("position", {"aoi_position": {"aoi_id": 7}})
        await dest.status.update("position", {"aoi_position": {"aoi_id": 7}})
        await src.memory.initialize_embeddings()
        await dest.memory.initialize_embeddings()
        await src.status.update("memory_text", "current")
        queue = await src.status.get("dialog_queue")
        assert isinstance(queue, deque) and queue.maxlen == 3
        queue.extend(["Q1", "Q2", "Q3"])
        await src.status.update("dialog_queue", queue)
        await src.status.update("support_histories", {2: [{"request_id": "r1", "pending": ("login", 20)}]})
        await src.status.update("proto_goal_state_json", {"login": {"review_at": 88}})
        await dest.status.update("branch_local", 9)
        src.context.test = {"active": True}
        if cls is DigitalHelplessnessAgent:
            src.paired_random_provider = dest.paired_random_provider = PairedRandomProvider(101)
            src.set_support_helper_registry({8: actor(FamilyHelperAgent, 8)})
            dest.set_support_helper_registry({8: actor(FamilyHelperAgent, 8)})
            src.step_count = 72
        await src.stream.add("attempt", "first")
        idx = await src.stream.add("attempt", "second")
        await src.stream.add_cognition_to_memory([idx], "reflection")
        await dest.stream.add("attempt", "unrelated")
        saved = json.loads(json.dumps(await capture_agent(src), sort_keys=True))
        original_destination = await capture_agent(dest)
        bad_index = deepcopy(saved)
        bad_index["kv_documents"]["memory_text"] = "absent-doc"
        with pytest.raises(ValueError, match="document"):
            await restore_agent(dest, bad_index)
        assert await capture_agent(dest) == original_destination
        if cls is DigitalHelplessnessAgent:
            # Replay transports belong to the destination process.
            async def branch_local_forward():
                return "branch"
            dest.run = branch_local_forward
        await restore_agent(dest, saved)
        assert await capture_agent(dest) == saved
        assert await dest.stream.get_by_ids([1]) == await src.stream.get_by_ids([1])
        assert await dest.stream.search("anything") == await src.stream.search("anything")
        assert await dest.status.search("anything") == await src.status.search("anything")
        queue = await dest.status.get("dialog_queue")
        queue.append("next")
        assert queue.maxlen == 3 and list(queue) == ["Q2", "Q3", "next"]
        assert await dest.status.get("support_histories") == {2: [{"request_id": "r1", "pending": ("login", 20)}]}
        assert await dest.stream.add("new", "next") == await src.stream.add("new", "next") == 3
        await dest.status.update("memory_text", "branch change")
        assert await src.status.get("memory_text") == "current"
        with pytest.raises(ValueError, match="identity"):
            await restore_agent(actor(cls, 9), saved)
        if cls is DigitalHelplessnessAgent:
            assert dest._support_helper_registry[8] is not src._support_helper_registry[8]
            assert dest.step_count == src.step_count == 72
            assert await dest.run() == "branch"
    asyncio.run(exercise())


def test_worker_rng_and_model_memoization_survive_json_roundtrip():
    before = capture_worker_state()
    try:
        for cache in CACHES.values():
            cache[("person", 3, ("login", False))] = {"decision": "attempt"}
        frozen = json.loads(json.dumps(capture_worker_state(), sort_keys=True))
        expected = [random.random(), np.random.random()]
        for cache in CACHES.values():
            cache.clear()
        restore_worker_state(frozen)
        assert capture_worker_state() == frozen
        assert [random.random(), np.random.random()] == expected
        assert all(cache[("person", 3, ("login", False))] == {"decision": "attempt"} for cache in CACHES.values())
    finally:
        restore_worker_state(before)

def test_native_actor_checkpoint_restores_nodes_vectors_pending_state_and_future_ids():
    # The surrounding legacy unit suite installs SDK stubs. Exercise the actual
    # installed AgentSociety and Qdrant classes in a fresh interpreter.
    subprocess.run([sys.executable, str(Path(__file__).resolve())], check=True,
                   cwd=Path(__file__).resolve().parents[1])


if __name__ == "__main__":
    from proto.agent import DigitalHelplessnessAgent
    from proto.family_helper_agent import FamilyHelperAgent

    for case in (DigitalHelplessnessAgent, FamilyHelperAgent):
        run_native_actor_check(case)
