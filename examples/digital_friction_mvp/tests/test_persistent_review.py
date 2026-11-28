import asyncio
import json

import pytest

from proto.retry_review import PERSISTENT_RETRY_REVIEW_VERSION as V5, choose_retry_review, parse_review_time
from test_hourly_intention_execution import resident, run_task
from test_retry_review import Reply, settled


def test_only_observed_cues_and_real_previous_appointment_enter_next_decision():
    ledger, episode = settled(deadline=105)
    goal = ledger.state["goal"]
    previous = {**goal, "next_review_at_sim_hour": 95, "review_next_step": "再看一下验证码在哪一页"}
    episode["support_delivery_status"] = "not_delivered"
    raw = {"review_day": 5, "review_hour": 0, "next_step": "找出登录画面上的语音验证码按钮"}
    llm = Reply(json.dumps(raw))

    def review(prior):
        return asyncio.run(
            choose_retry_review(
                llm=llm,
                goal=goal,
                episode=episode,
                resident={},
                sim_hour=95,
                max_defer_hours=24,
                timeout=15,
                version=V5,
                prior_goal=prior,
            )
        )

    result = review(previous)
    assert result == {
        "version": V5,
        "status": "scheduled",
        "next_review_at_sim_hour": 96,
        "next_step": raw["next_step"],
    }
    time = {"day": 4, "hour": 23}
    assert llm.packets[-1]["previous_appointment"] == {
        "at": time,
        "resident_intended_next_step": previous["review_next_step"],
    }
    assert llm.packets[-1]["last_help_delivery"] == {"episode_id": "test-episode", "status": "not_delivered"}
    assert llm.packets[-1]["known_future_events"] == [{"event": "task_deadline", "at": {"day": 5, "hour": 9}}]
    goal["known_deadline_sim_hour"] = None
    review({**previous, "goal_id": "another"})
    assert llm.packets[-1]["previous_appointment"] is None
    assert llm.packets[-1]["known_future_events"] == []


@pytest.mark.parametrize(
    ("raw", "status"),
    [
        ('{"reminder":"none"}', "no_reminder"),
        ('{"reminder":"drop"}', "dropped"),
        ('{"review_day":5,"review_hour":0}', "invalid_response"),
        ('{"review_day":5,"review_hour":0,"next_step":" "}', "invalid_response"),
        ('{"reminder":"none","review_hour":0}', "invalid_response"),
    ],
)
def test_none_drop_and_unmeasured_are_distinct(raw, status):
    ledger, episode = settled()
    result = asyncio.run(
        choose_retry_review(
            llm=Reply(raw),
            goal=ledger.state["goal"],
            episode=episode,
            resident={},
            sim_hour=95,
            max_defer_hours=24,
            timeout=15,
            version=V5,
        )
    )
    assert result == {"version": V5, "status": status, "next_review_at_sim_hour": None}


def test_unambiguous_nested_appointment_preserves_the_same_resident_intention():
    raw = {"reminder": {"day": 5, "hour": 6}, "next_step": "想先找到上次填错的那一栏"}
    assert parse_review_time(json.dumps(raw), 96, 105, version=V5) == (raw, 102)


@pytest.fixture
def weekly_clock(resident, monkeypatch, tmp_path):
    """Advance the production forward method one hour per call, controlling just the resident replies."""
    from check_hourly_choice_evidence import request_payload
    from proto import agent as agent_module
    from proto.app_entry import DEFAULT_PHONE_USE_NEEDS_VERSION, RESIDENT_DECISION_PLAN_VERSION
    from proto.models import AttemptStrategy

    step, data, llm, _ = resident
    monkeypatch.setenv("PROTO_GOAL_CONTINUITY", "persistent")
    monkeypatch.setenv("PROTO_TASK_PHONE_POLICY", "combined")
    monkeypatch.setenv("PROTO_APP_ENTRY_PLAN_PROMPT_VERSION", RESIDENT_DECISION_PLAN_VERSION)
    habit = data["proto_app_entry_habit_memory"]
    habit["active_by_hour"] = {str(h): {"seen": 3, "active": 0} for h in range(24)}
    original = llm.atext_request
    app_packets, retry_packets, chosen_strategies = [], [], []
    selection = {}

    def choose(**kwargs):
        chosen_strategies.append(kwargs)
        return AttemptStrategy("avoid")

    async def respond(*, dialog, **kwargs):
        packet = request_payload({"messages": dialog})
        if packet.get("schema_version") == V5:
            retry_packets.append(packet)
            return json.dumps(selection["review"])
        if "actions" in packet:
            app_packets.append(packet)
            if selection["kind"] == "ordinary":
                allowed = packet["actions"]
                matches = (
                    ["no_app"] if "no_app" in allowed else ["habitual_app@open:communication_social_context"]
                )
                assert matches[0] in allowed
            else:
                matches = [a for a in packet["actions"] if a.split("@")[0] == selection["kind"]]
            if selection["id"] is not None:
                matches = [a for a in matches if packet["targets"][a.split("@")[1]] == selection["id"]]
            assert len(matches) == 1, (selection, packet["actions"])
            return json.dumps(
                dict(
                    action=matches[0],
                    additional_apps=[],
                    confidence=0.8,
                    attitude=0.6,
                    subjective_norm=0.5,
                    perceived_control=0.7,
                    reason="按自己的安排。",
                )
            )
        reply = await original(dialog=dialog, **kwargs)
        if packet.get("schema_version") == DEFAULT_PHONE_USE_NEEDS_VERSION:
            return json.dumps({**json.loads(reply), "phone_use_decision": "leave_phone"})
        return reply

    monkeypatch.setattr(agent_module, "choose_attempt_strategy", choose)
    monkeypatch.setattr(llm, "atext_request", respond)

    def advance(tick, kind="ordinary", *, goal=None, review=None):
        selection.update(kind=kind, id=goal, review=review)
        day, hour = divmod(tick, 24)
        step(day, hour, kind)
        rows = [
            json.loads(line) for path in tmp_path.glob("*.jsonl") for line in path.read_text().splitlines()
        ]
        here = [r for r in rows if (r.get("talkingdata_day"), r.get("hour")) == (day + 1, hour)]
        (route,) = (r for r in here if r["kind"] == "hourly_intention")
        expected = {"habitual_app", "no_app"} if kind == "ordinary" else {kind}
        assert route["executed_choice"] in expected, (
            tick,
            route.get("rejection_reason"),
            app_packets[-1]["actions"],
        )
        assert not route["technical_failure"]
        if any(r["kind"] == "goal_outcome" for r in here):
            from check_hourly_choice_evidence import check_retry_review

            (outcome,) = (r for r in here if r["kind"] == "goal_outcome")
            raw_store = json.loads(data["proto_stage_attempt_rows_json"])[-1]
            stored = json.loads(raw_store["payload_json"])
            episode = data["recent_episode_buffer"][-1]
            assert outcome["episode_id"] == episode["episode_id"] == stored["episode_id"]
            assert (
                check_retry_review(
                    here,
                    route,
                    [outcome],
                    [{**episode, "retry_review": stored["retry_review"]}],
                    app_packets[-1]["inputs"],
                )
                == stored["retry_review"]["status"]
            )
        return app_packets[-1], route

    return advance, data, retry_packets, chosen_strategies


def test_forward_keeps_appointment_through_23_quiet_hours_and_preserves_the_next_step(weekly_clock):
    advance, data, reviews, choices = weekly_clock
    next_step = "到时再看看登录页面上的操作说明。"
    advance(81, "engage_goal", review={"review_day": 5, "review_hour": 9, "next_step": next_step})
    (first,) = data["recent_episode_buffer"]
    gid = data["proto_goal_state_json"]["goal"]["goal_id"]
    for hour in range(82, 105):
        packet, _ = advance(hour)
        assert packet["inputs"]["current_intention"]["review_next_step"] == next_step
        assert not any(a.startswith("continue_goal@") for a in packet["actions"])
    assert len(reviews) == len(choices) == 1
    packet, route = advance(105, "continue_goal", goal=gid, review={"reminder": "drop"})
    goal = route["goal_state_before"]
    assert goal["next_review_at_sim_hour"] == 105 and goal["review_next_step"] == next_step
    assert any(a.startswith("engage_goal@") for a in packet["actions"])  # Another day's offer can coexist.
    assert reviews[-1]["previous_appointment"] == {
        "at": {"day": 5, "hour": 9},
        "resident_intended_next_step": next_step,
    }
    final = data["proto_goal_state_json"]["goal"]
    assert (
        final["status"] == "dropped"
        and final["decision_index"] == 2
        and final["operation_attempt_count"] == 0
    )
    second = data["recent_episode_buffer"][-1]
    assert first["task_id"] == second["task_id"] and final["last_episode_ids"] == [
        first["episode_id"],
        second["episode_id"],
    ]


@pytest.mark.parametrize(("reminder", "action"), [("none", "recall_goal"), ("drop", "engage_goal")])
def test_forward_requires_a_cue_and_resident_choice_to_recall_no_reminder_but_not_dropped(
    weekly_clock, reminder, action
):
    advance, data, reviews, choices = weekly_clock
    advance(81, "engage_goal", review={"reminder": reminder})
    (first,) = data["recent_episode_buffer"]
    gid = data["proto_goal_state_json"]["goal"]["goal_id"]
    oid = data["proto_goal_state_json"]["goal"]["opportunity_id"]
    for hour in range(82, 105):
        packet, _ = advance(hour)
        assert gid not in packet["targets"].values()
    assert len(reviews) == len(choices) == 1
    packet, route = advance(
        105, action, goal=gid if reminder == "none" else None, review={"reminder": "drop"}
    )
    offers = packet["inputs"]["available_opportunities"]
    if reminder == "drop":
        assert gid not in packet["targets"].values() and all(o["opportunity_id"] != oid for o in offers)
        assert data["recent_episode_buffer"][-1]["task_id"] != first["task_id"]
        return
    recovered = next(o for o in offers if o["opportunity_id"] == oid)
    new = next(o for o in offers if o["opportunity_id"] != oid)
    assert recovered["recall_cues"] == [
        {
            "opportunity_id": oid,
            "kind": "new_related_offer",
            "source_opportunity_id": new["opportunity_id"],
            "sim_hour": 105,
        }
    ]
    assert not route["task_started"] and len(choices) == 1 and len(reviews) == 1
    assert recovered["last_episode_ids"] == [first["episode_id"]]
    assert data["proto_goal_state_json"]["goal"]["decision_index"] == 1
    advance(106, "continue_goal", goal=gid, review={"reminder": "drop"})
    assert (
        data["recent_episode_buffer"][-1]["task_id"] == first["task_id"] and len(choices) == len(reviews) == 2
    )


def test_switching_to_a_new_task_keeps_the_prior_tasks_appointment_and_episode(weekly_clock):
    advance, data, reviews, choices = weekly_clock
    intended = "先看看原先的验证码入口。"
    advance(81, "engage_goal", review={"review_day": 5, "review_hour": 9, "next_step": intended})
    (first,) = data["recent_episode_buffer"]
    old = data["proto_goal_state_json"]["goal"]
    for hour in range(82, 105):
        advance(hour)
    packet, _ = advance(105, "engage_goal", review={"reminder": "none"})
    assert any(a.startswith("continue_goal@") for a in packet["actions"])
    second = data["recent_episode_buffer"][-1]
    assert second["task_id"] != first["task_id"] and reviews[-1]["previous_appointment"] is None
    assert (
        data["proto_goal_state_json"]["opportunities"][old["opportunity_id"]]["parked_goal"][
            "review_next_step"
        ]
        == intended
    )
    packet, route = advance(106, "continue_goal", goal=old["goal_id"], review={"reminder": "drop"})
    target = next(
        o for o in packet["inputs"]["available_opportunities"] if o.get("goal_id") == old["goal_id"]
    )
    assert route["goal_state_before"] is None and target["last_episode_ids"] == [first["episode_id"]]
    assert reviews[-1]["previous_appointment"] == {
        "at": {"day": 5, "hour": 9},
        "resident_intended_next_step": intended,
    }
    third = data["recent_episode_buffer"][-1]
    final = data["proto_goal_state_json"]["goal"]
    assert final["last_episode_ids"] == [first["episode_id"], third["episode_id"]]
    assert first["task_id"] == third["task_id"] and final["decision_index"] == 2 and len(choices) == 3
