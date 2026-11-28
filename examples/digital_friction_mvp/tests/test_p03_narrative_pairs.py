import asyncio
from copy import deepcopy

from run_p03_narrative_pairs import ARMS, BranchTransport, CASE_IDS, REPLACEMENTS, ablate_dialog, schedule


def test_ablation_preserves_factual_clause_codes_and_every_other_visible_character():
    sentence, fact = REPLACEMENTS[0]
    raw = f'事件：{sentence}；心理效能0；mastery_signal=avoidance。 I sought help.{REPLACEMENTS[1][0]} Next.'
    messages = [{"role": "system", "content": "Evaluate the task"}, {"role":"user", "content":raw}]
    original = deepcopy(messages)
    cleaned = ablate_dialog(messages)
    assert messages == original
    assert cleaned == [messages[0], {"role": "user", "content":
        f'事件：{fact}；心理效能0；mastery_signal=avoidance。 I sought help. Next.'}]
    assert ablate_dialog(cleaned) == cleaned


def test_first_eligible_guidance_records_are_used_for_every_repeat():
    cases = [dict(id=c, agent_id=3, day=d, hour=h, opportunity_id="opp") for c, d, h
             in zip(CASE_IDS, (4, 5), (10, 19), strict=True)]
    sources = {c: dict(calls_sha256=c) for c in CASE_IDS}
    order = schedule(cases, sources)
    assert len(order) == 20
    for start in range(0, 20, 4):
        assert {(r["case"], r["arm"]) for r in order[start:start + 4]} == {(c, a) for c in CASE_IDS for a in ARMS}
    assert all(r["source_trial_id"] == ("001" if r["case"] == CASE_IDS[0] else "003") for r in order)


def test_replay_only_covers_the_three_upstream_calls():
    source = {"calls": [dict(model="frozen", response_id=str(i), raw=str(i), request_sha256="hash") for i in range(5)]}
    class Fresh:
        calls = 0
        async def atext_request(self, dialog, **parameters):
            self.calls += 1
            return "independent decision"

    async def exercise():
        wire = Fresh()
        transport = BranchTransport(CASE_IDS[0], "retained", source, wire)
        answers = [await transport.atext_request([]) for _ in range(5)]
        assert answers == ["0", "1", "2", "independent decision", "independent decision"]
        assert wire.calls == 2
        assert len(transport.upstream) == 3 and all(not e["dispatched"] for e in transport.upstream)

    asyncio.run(exercise())
