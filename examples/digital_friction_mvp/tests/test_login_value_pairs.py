import asyncio
import json
from collections import Counter

import httpx
import pytest

from run_login_value_pairs import ARMS, MODEL, SCHEDULED_LOGIN_SCENARIOS, Journal, LLMRunInterrupted, measured, schedule


def test_schedule_balances_order_and_uses_every_window_three_times():
    cases = [{"id": f"P{actor}-{hour}", "agent_id": actor, "day": 4, "hour": hour,
              "opportunity_id": f"offer-{actor}"} for actor in (1, 2, 3) for hour in (9, 15)]
    slots = schedule(cases)
    assert schedule(cases) == slots
    assert [r["trial_id"] for r in slots] == [f"{i:03d}" for i in range(1, 37)]
    for rep in (1, 2, 3):
        block = [r for r in slots if r["repeat"] == rep]
        assert Counter(r["arm"] for r in block[:6]) == {a: 3 for a in ARMS}
        assert {(r["case"], r["arm"]) for r in block} == {(c["id"], a) for c in cases for a in ARMS}


def sample(action="habitual_app", target=None, *, plan_failed=False, task_failed=False):
    slot = dict(actor=1, day=4, hour=9, target_opportunity_id="target", arm=ARMS[0])
    events, calls = [], []
    if not plan_failed:
        for mod in ("app_needs", "app_plan"):
            messages = [dict(role="user", content=json.dumps({"inputs": {"fact": SCHEDULED_LOGIN_SCENARIOS[ARMS[0]]}},
                                                           ensure_ascii=False))]
            events.extend([dict(kind="request", module=mod, call_id=mod, model=MODEL, phase="initial", messages=messages),
                           dict(kind="response", module=mod, call_id=mod, raw="{}")])
            calls.append(dict(request={"messages":messages}, response_id=mod, model=MODEL, raw="{}", state="answered"))
    entered = action in ("engage_goal", "continue_goal")
    events.append(dict(kind="hourly_intention", module="hourly_intention", agent_id=1, talkingdata_day=4, hour=9,
                       status="technical_failure" if plan_failed else "accepted", executed_choice=action,
                       technical_failure=plan_failed, task_started=entered, opportunity_id=target))
    if entered:
        status = "technical_failure" if task_failed else "completed"
        events.extend([dict(module="task", kind="decision", agent_id=1, status=status, episode_id="ep"),
                       dict(module="hourly_intention", kind="goal_outcome", agent_id=1, status=status,
                            operation_started=not task_failed, episode_id="ep")])
    return slot, events, calls


@pytest.mark.parametrize("args,kwargs,expected", [
    ((None,None), {"plan_failed":True}, (None,None)),
    (("habitual_app",None), {}, (False,False)),
    (("continue_goal","other"), {}, (False,False)),
    (("continue_goal","target"), {"task_failed":True}, (True,None)),
])
def test_endpoints_require_measured_action_on_designated_target(args, kwargs, expected):
    row = measured(*sample(*args, **kwargs))
    assert (row["target_entered"],row["operation_started"]) == expected


def test_check_uses_dispatched_messages_and_responses():
    slot, events, calls = sample()
    calls[0]["raw"] = "uncorrelated reply"
    with pytest.raises(LLMRunInterrupted, match="audited exchange"):
        measured(slot, events, calls)


def test_identical_independent_repeats_dispatch_but_a_resumed_trial_reuses_its_reply(tmp_path):
    sent = []
    def answer(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"id": str(len(sent)), "model": MODEL,
                              "choices": [{"message": {"content": "reply"}}]})

    async def exercise():
        messages = [{"role": "user", "content": "same prompt"}]
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            for repeat in (1, 1, 2):
                journal = Journal(client, "test-key", tmp_path / f"{repeat}.json")
                assert await journal.atext_request(messages, temperature=0.2) == "reply"
        assert len(sent) == 2 and sent[0] == sent[1]
        assert [json.loads((tmp_path / f"{n}.json").read_text())[0]["response_id"] for n in (1, 2)] == ["1", "2"]

    asyncio.run(exercise())
