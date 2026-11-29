import asyncio
from copy import deepcopy
from types import SimpleNamespace

import pytest

from clinic_delay_intervention import (
    EXPERIENCES, FAMILY, PSYCHOLOGY_KEYS, install_experience, previous_booking, publish_booking,
)
from proto.experience_memory import _summarize_recent_episode_buffer
from proto.hourly_intention import IntentionLedger
from proto.memory.packet import compact_recent_episodes, recall_plan_episodes


class Status(dict):
    async def get(self, key, default=None):
        return deepcopy(super().get(key, default))

    async def update(self, key, value):
        self[key] = deepcopy(value)


def actor():
    return SimpleNamespace(id=3, environment=SimpleNamespace(environment={}),
                           status=Status({k: 37 for k in PSYCHOLOGY_KEYS}))


@pytest.mark.parametrize('arm', EXPERIENCES)
def test_assigned_facts_survive_by_family_without_reminding_or_changing_psychology(arm):
    resident = actor()
    baseline = deepcopy(resident.status)
    receipt = asyncio.run(install_experience(resident, arm))
    assert {k: resident.status[k] for k in baseline} == baseline
    assert set(resident.status) - set(baseline) == {'recent_episode_buffer', 'proto_plan_episode_history'}
    past_id = receipt['episode_id']
    assert past_id == 'clinic_history_p03@3/32400' and '昨天' not in receipt['episode']['completion_action']
    assert compact_recent_episodes(resident.status['recent_episode_buffer'], simulation_day=3, tick_seconds=32400) == []
    for day in (4, 6):
        # Simulate eviction from the recent buffer: native recall still finds the dated
        # fact for a related task via the per-family index, unless that too is overwritten.
        [retrieved] = recall_plan_episodes(families={FAMILY}, recent=[], event_log=[],
                                          history=resident.status['proto_plan_episode_history'],
                                          simulation_day=day, tick_seconds=32400)
        assert retrieved['episode_id'] == past_id
        assert retrieved['completion_action'] == receipt['episode']['completion_action']
        assert 'helplessness_delta' not in retrieved
    native = _summarize_recent_episode_buffer(task_family=FAMILY, recent_episode_buffer=resident.status['recent_episode_buffer'])
    assert native['recent_same_task_failure_count'] == (arm == 'self_failure')
    assert native['recent_help_seek_ratio'] == (arm == 'guided_success')
    with pytest.raises(ValueError, match='already installed'):
        asyncio.run(install_experience(resident, 'self_success'))


def test_disjoint_booking_probes_preserve_other_opportunities_and_matched_random_key(monkeypatch):
    monkeypatch.setenv('PROTO_GOAL_CONTINUITY', 'persistent')
    resident = actor()
    asyncio.run(install_experience(resident, 'guided_success'))
    baseline = deepcopy(resident.status)
    short = asyncio.run(publish_booking(resident, 5))
    ledger = IntentionLedger(resident.status['proto_goal_state_json'])
    assert ledger.goal is None and ledger.visible(105) == [short['offer']]
    with pytest.raises(ValueError, match='prior presentation'):
        asyncio.run(publish_booking(resident, 7))
    resident.status = deepcopy(baseline)
    late = asyncio.run(publish_booking(resident, 7))
    assert late['opportunity_id'] == short['opportunity_id'] and late['task_id'] == short['task_id']
    assert late['task_id'] != previous_booking(3, 'guided_success')['task_id']
    assert late['offer']['visible_description'] == short['offer']['visible_description']
    assert late['offer']['offered_at_sim_hour'] - short['offer']['offered_at_sim_hour'] == 48
    another_resident = actor()
    another_resident.id = 4
    another_resident.status['proto_goal_state_json'] = deepcopy(resident.status['proto_goal_state_json'])
    competing = asyncio.run(publish_booking(another_resident, 7))
    assert competing['visible_opportunity_ids'] == [late['opportunity_id'], competing['opportunity_id']]
    assert another_resident.status['proto_goal_state_json']['goal'] is None
