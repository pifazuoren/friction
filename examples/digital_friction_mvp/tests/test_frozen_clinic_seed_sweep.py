import asyncio
from collections import Counter
from types import SimpleNamespace

import pytest

import run_frozen_clinic_seed_sweep as sweep
from proto.llm_trace import LLMRunInterrupted
from proto.paired_random import PairedRandomProvider


def test_each_original_trial_is_reused_once_per_seed_with_rotating_order():
    rows = sweep.schedule()
    assert rows == sweep.schedule()
    assert [row['trial'] for row in rows] == [f'{i:03}' for i in range(1, 82)]
    for index, original in enumerate(sweep.original_order()):
        block = rows[3*index:3*index+3]
        assert {r['seed'] for r in block} == set(sweep.SEEDS)
        assert all(r['original_trial'] == original['trial'] and all(
            r[k] == original[k] for k in ('experience', 'repeat', 'case')
        ) for r in block)
    assert Counter(r['seed'] for r in rows[::3]) == {s: 9 for s in sweep.SEEDS}


def test_only_focal_resident_gets_new_seed_after_restore_and_cleanup_survives_interrupt(monkeypatch):
    old = PairedRandomProvider(101)
    actor = SimpleNamespace(paired_random_provider=old)
    helper = SimpleNamespace(paired_random_provider=old)
    sim = SimpleNamespace(_id2agent={1: actor, 10: helper})
    monkeypatch.setenv('PROTO_PAIRED_ENVIRONMENT_SEED', '101')

    async def restore(*args):
        assert actor.paired_random_provider is old

    monkeypatch.setattr(sweep.clinic, '_restore_hour', restore)
    with pytest.raises(InterruptedError):
        with sweep.resident_streams(sim, {'agent_id': 1}, 102):
            asyncio.run(sweep.clinic._restore_hour(sim, None, {}))
            assert actor.paired_random_provider.pair_seed == 102
            assert helper.paired_random_provider is old
            raise InterruptedError
    assert actor.paired_random_provider is old
    assert sweep.clinic._restore_hour is restore


def test_changed_weights_fail_even_when_the_assigned_draw_is_valid(monkeypatch, tmp_path):
    source = tmp_path / 'source'
    experiment = tmp_path / 'case'
    offer = 'booking.test'
    def sample(seed, weights):
        return dict(module='strategy', kind='sample', paired_profile_id=3, opportunity_id=offer, decision_index=1,
                    environment_pair_seed=seed, final_weights=weights, action='attempt_self',
                    draw=PairedRandomProvider(seed).rng(3, offer, 1, 'strategy').random())
    original = sample(101, {'attempt_self': 1})
    actual = sample(104, {'attempt_self': 1})
    monkeypatch.setattr(sweep, 'read_trace', lambda folder: [original if folder.parent == source else actual])
    case = {'agent_id': 3, 'opportunity_id': offer}
    assert sweep.verify_draw(experiment, source, case, 104)['draw'] == actual['draw']
    actual['final_weights'] = {'avoid': 1}
    with pytest.raises(LLMRunInterrupted):
        sweep.verify_draw(experiment, source, case, 104)
