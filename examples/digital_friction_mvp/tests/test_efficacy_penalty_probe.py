import asyncio
from collections import Counter
import pytest

from run_efficacy_penalty_probe import ARMS, CASES, REPEATS, StageClient, changed_fields, comparison, slots


def test_interleaved_schedule_balances_first_arm_and_samples_without_replacement():
    plan = slots()
    assert plan == slots()
    assert len({p["trial_id"] for p in plan}) == len(plan) == 40
    assert Counter((p["case"], p["arm"]) for p in plan) == {(c, a): REPEATS for c in CASES for a in ARMS}
    for repeat in range(1, REPEATS + 1):
        block = [p for p in plan if p["repeat"] == repeat]
        assert len({p["case"] for p in block[:4]}) == 4
        assert {p["case"] for p in block[:4]} == {p["case"] for p in block[4:]}
        assert sum(p["arm"] == "original" for p in block[:4]) == 2


def test_same_message_noise_uses_actual_input_identifiers_and_excludes_fallback_scores():
    rows = []
    for s in slots():
        no_penalty = s["arm"] == "no_penalty"
        rows.append(
            dict(
                **s,
                task_self_efficacy=22 if no_penalty else 12,
                action="avoid",
                final_weights={"avoid": 0.8},
                strategy_judgment={"source": "rule_fallback" if s["repeat"] == 2 else "hybrid_blended"},
                raw_scores={
                    "avoid_score": 1.0 if (s["repeat"] == 1 and no_penalty) or not no_penalty else 0.0
                },
                strategy_request_sha256=f"{s['arm']}:{s['repeat'] % 2}",
            )
        )
    for case in comparison(rows).values():
        assert case["arms"]["original"]["valid_hybrid_scores"] == 4
        assert case["arms"]["no_penalty"]["mean_avoid_score"] == 0.25
        assert case["change_mean_avoid_score"] == -0.75
        assert case["same_strategy_message_pairs"] == 6
        assert case["mean_identical_message_score_gap"] == pytest.approx(2 / 6)


def test_stage_budget_stops_before_third_independent_dispatch():
    class Fake:
        def __init__(self):
            self.count = 0

        async def atext_request(self, *args, **kwargs):
            self.count += 1
            return "ok"

    f = Fake()
    client = StageClient(f)

    async def run():
        await client.atext_request([])
        await client.atext_request([])
        with pytest.raises(ValueError):
            await client.atext_request([])

    asyncio.run(run())
    assert f.count == 2


def test_recursive_differences_include_fields_inside_past_episodes():
    assert changed_fields({"eps": [{"h": 1, "id": "a"}], "x": 2}, {"eps": [{"h": 2, "id": "a"}], "x": 2}) == [
        "eps[0].h"
    ]
