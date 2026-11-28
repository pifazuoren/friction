import asyncio

import pytest

from proto.llm_trace import LLMRunInterrupted
from run_frozen_phone_policy import ARMS, FREE, PANEL, BudgetJournal, schedule


def cases():
    return [dict(id=f"P{actor:02d}-D{day}-{hour:02d}", agent_id=actor, day=day, hour=hour,
                 opportunity_id=None if (actor,day,hour) in FREE else "offered")
            for actor,day,hour in sorted(PANEL)]


def test_interleaved_independent_restarts_do_not_use_day7():
    order = schedule(cases())
    assert len(order)==36
    assert len({(r["case"],r["arm"],r["repeat"]) for r in order})==36
    for case in cases():
        slots=[s for s in order if s["case"]==case["id"]]
        assert slots[0]["arm"]==slots[3]["arm"] and slots[1]["arm"]==slots[2]["arm"]
        assert {s["arm"] for s in slots}==set(ARMS)
    contaminated=cases()
    contaminated[0]["day"]=7
    with pytest.raises(LLMRunInterrupted,match="Different development"):
        schedule(contaminated)


def test_budget_is_checked_before_dispatch_and_does_not_charge_journal_replay(tmp_path):
    journal=BudgetJournal(None,None,tmp_path/"calls.json",{"remaining":0})
    with pytest.raises(LLMRunInterrupted,match="budget"):
        asyncio.run(journal.atext_request([]))
    assert not journal.calls
    journal.calls=[{"state":"answered","request":{"messages":[],"parameters":{}},"raw":"{}"}]
    assert asyncio.run(journal.atext_request([]))=="{}"
    assert journal.budget["remaining"]==0
