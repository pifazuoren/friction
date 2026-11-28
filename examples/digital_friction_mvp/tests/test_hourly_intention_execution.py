import asyncio
import json

import pytest

from proto.models import AttemptStrategy
import test_agent_help_delivery as help_fixtures
from test_agent_help_delivery import FamilyHelper
from test_app_entry_rollout import _habit, _needs_payload


run_task = help_fixtures.run_task


class ResidentLLM:
    """Record actual prompt packets; select only an ID visible in that packet."""

    def __init__(self):
        self.action = "habitual_app"
        self.app = "communication_social_context"
        self.plans = []
        self.needs = []
        self.extra_opens = []
        self.review = None

    async def atext_request(self, *, dialog, **kwargs):
        packet = json.loads(dialog[1]["content"].split("\n", 1)[1])
        if "digital_needs" not in packet:
            if "inputs" in packet:
                self.needs.append(packet["inputs"])
            return json.dumps(_needs_payload())
        self.plans.append(packet)
        obs = packet["inputs"]
        goal = obs["current_intention"]
        offers = obs["available_opportunities"]
        action = self.action
        targeted = action not in {"no_app", "habitual_app"}
        oid = offers[0]["opportunity_id"] if targeted and not goal and offers else None
        gid = goal["goal_id"] if targeted and goal else None
        channel = self.app
        if action in {"continue_goal", "engage_goal"}:
            channel = (goal or offers[0])["required_channel"]
        target = next((alias for alias, stable_id in packet["targets"].items() if stable_id == (gid or oid)), None)
        token = f"{action}@{target}" if target else action
        opens_channel = action in {"engage_goal", "continue_goal", "habitual_app"}
        if opens_channel:
            token += f"@open:{channel}"
        if action == "defer_goal" and self.review is not None:
            token += f"@{self.review}"
        if action == "bad_id":
            token = "engage_goal@invisible"
        additional_apps = [] if action == "no_app" else [channel]
        if opens_channel:
            additional_apps = self.extra_opens
        plan = {
            "action": token,
            "additional_apps": additional_apps,
            "attitude": 0.7,
            "subjective_norm": 0.5,
            "perceived_control": 0.4,
            "confidence": 0.8,
            "reason": "Controlled offline choice.",
        }
        return json.dumps(plan)


@pytest.fixture
def resident(run_task, monkeypatch, tmp_path):
    agent, data = run_task
    data.update(
        proto_assigned_task_json="",
        proto_app_entry_replay_device_id="fixture",
        proto_app_entry_replay_selected_rank=1,
        proto_day4_replay_snapshot={"schema_version": "fixture"},
        proto_app_entry_habit_memory=_habit(),
    )
    for key, value in {
        "PROTO_TASK_ENTRY_MODE": "app_context_replay_then_llm_rollout",
        "STAGE_MODE": "single",
        "PROTO_HOURLY_INTENTION_MODE": "opportunity_v1",
        "PROTO_SCHEDULED_LOGIN_HOUR": "9",
        "PROTO_APP_ENTRY_PLAN_PROMPT_VERSION": "app_entry_plan_v3",
        "PROTO_TASK_OCCURRENCE_GATE_ENABLED": "false",
        "PROTO_APP_ENTRY_ROLLOUT_JSON_ATTEMPTS": "1",
        "PROTO_LLM_TRACE_DIR": str(tmp_path),
    }.items():
        monkeypatch.setenv(key, value)
    llm = ResidentLLM()
    agent._toolbox.llm = llm
    helper = FamilyHelper("enabling")
    agent.set_support_helper_registry({20: helper})

    def step(day, hour, action, *, app="communication_social_context", review=None):
        agent.environment._day, agent.environment._tick_seconds = day, hour * 3600 + 1
        llm.action, llm.app, llm.review = action, app, review
        asyncio.run(agent.forward())

    return step, data, llm, helper


def test_defer_no_app_invalid_and_drop_never_enter_task_or_help(resident, tmp_path):
    step, data, llm, helper = resident
    before = data["helplessness_score"]
    step(3, 9, "defer_goal", review=105)
    goal = data["proto_goal_state_json"]["goal"]
    assert goal["status"] == "deferred" and goal["next_review_at_sim_hour"] == 105
    assert (
        not data["proto_assigned_task_json"]
        and data["proto_last_scheduled_login_day"] == 3
    )
    assert (
        data["proto_app_entry_rollout_rows_json"][-1]["primary_context"]
        == "communication_social_context"
    )
    step(3, 9, "engage_goal")  # repeat the same scheduler tick
    assert len(llm.plans) == 1
    step(3, 10, "no_app")
    assert not llm.plans[-1]["inputs"]["goal_review_due"]
    assert not data["proto_app_entry_rollout_rows_json"][-1]["active"]
    step(4, 9, "bad_id")
    assert data["proto_goal_state_json"]["goal"]["goal_id"] == goal["goal_id"]
    assert (
        data["proto_app_entry_rollout_error_rows_json"][-1]["entry_status"]
        == "llm_rollout_error"
    )
    step(4, 10, "drop_goal")
    assert data["proto_goal_state_json"]["goal"]["status"] == "dropped"
    assert (
        not data["recent_episode_buffer"]
        and not helper.requests
        and data["helplessness_score"] == before
    )
    events = [
        json.loads(line)
        for p in tmp_path.glob("*.jsonl")
        for line in p.read_text().splitlines()
    ]
    choices = [e for e in events if e["kind"] == "hourly_intention"]
    assert [e["executed_choice"] for e in choices] == [
        "defer_goal",
        "no_app",
        None,
        "drop_goal",
    ]
    assert [e["technical_failure"] for e in choices] == [False, False, True, False]
    assert not any(e["module"] in {"strategy", "helper", "outcome"} for e in events)


@pytest.mark.parametrize("scenario", ["location_known", "location_unknown", "urgency_tomorrow", "walk_45min_tomorrow"])
def test_scheduled_login_fact_reaches_all_five_actual_prompts_on_offer_and_retry(resident, monkeypatch, scenario):
    from proto import agent as agent_module
    from proto.app_entry import RESIDENT_DECISION_PLAN_VERSION
    from proto.runtime import SCHEDULED_LOGIN_SCENARIOS
    from test_hourly_strategy_probe import APPRAISAL, STRATEGY

    step, data, llm, _ = resident
    expected = SCHEDULED_LOGIN_SCENARIOS[scenario]
    for key, value in {
        "PROTO_SCHEDULED_LOGIN_SCENARIO": scenario,
        "PROTO_APP_ENTRY_PLAN_PROMPT_VERSION": RESIDENT_DECISION_PLAN_VERSION,
        "PROTO_NEEDS_SEES_ACTIONABLE_TASKS": "true",
        "PROTO_LLM_PSYCHOLOGY_MODE": "hybrid",
        "PROTO_LLM_TASK_APPRAISAL_ENABLED": "true",
        "PROTO_LLM_STRATEGY_DELIBERATION_ENABLED": "true",
        "PROTO_LLM_STRATEGY_PROMPT_FORMAT": "field_rules_no_priors",
        "PROTO_LLM_PSYCHOLOGY_CACHE_ENABLED": "false",
        "PROTO_LLM_EVENT_APPRAISAL_ENABLED": "false",
        "PROTO_LLM_DAILY_REFLECTION_ENABLED": "false",
    }.items():
        monkeypatch.setenv(key, value)
    # Fix the sampled action only to reach the conditional retry prompt in each arm.
    monkeypatch.setattr(agent_module, "choose_attempt_strategy", lambda **_: AttemptStrategy("avoid"))
    ordinary_request = llm.atext_request
    appraisals, strategies, reviews = [], [], []

    async def respond(*, dialog, **kwargs):
        content = dialog[1]["content"]
        packet = json.loads(content[content.index("{"):])
        if "Current Task" in packet:
            appraisals.append(packet["Current Task"])
            return json.dumps(APPRAISAL)
        if "task_appraisal" in packet and "task" in packet:
            strategies.append(packet["task"])
            return json.dumps(STRATEGY)
        if "earliest" in packet and "latest" in packet:
            reviews.append(packet["task"])
            return json.dumps({"review_day": packet["earliest"]["day"], "review_hour": packet["earliest"]["hour"]})
        return await ordinary_request(dialog=dialog, **kwargs)

    monkeypatch.setattr(llm, "atext_request", respond)
    step(3, 9, "engage_goal")
    step(3, 10, "continue_goal")
    assert [p["actionable_task_facts"][0]["visible_description"] for p in llm.needs] == [expected] * 2
    offer, retry = [p["inputs"] for p in llm.plans]
    assert offer["available_opportunities"][0]["visible_description"] == retry["current_intention"]["visible_description"] == expected
    assert [t["visible_description"] for t in appraisals] == [expected] * 2
    assert [t["visible_description"] for t in strategies] == [expected] * 2
    assert [t["description"] for t in reviews] == [expected] * 2
    assert {t["task_id"] for t in appraisals + strategies + reviews} == {data["recent_episode_buffer"][0]["task_id"]}


def test_real_episode_reaches_d5_after_avoid_and_only_a_new_choice_can_retry(
    resident, monkeypatch, tmp_path
):
    import proto.agent as agent_module

    step, data, llm, helper = resident
    calls = []

    def choose(**kwargs):
        calls.append(kwargs)
        return AttemptStrategy("avoid" if len(calls) == 1 else "seek_help_then_attempt")

    monkeypatch.setattr(agent_module, "choose_attempt_strategy", choose)
    step(3, 9, "engage_goal")
    (first,) = data["recent_episode_buffer"]
    assert first["outcome_type"] == "avoid_without_attempt"
    assert (
        data["proto_goal_state_json"]["goal"]["status"] == "needs_review"
        and not data["proto_assigned_task_json"]
    )
    step(3, 10, "habitual_app")
    assert len(calls) == 1 and not helper.requests
    step(4, 9, "continue_goal")
    previous, new = data["recent_episode_buffer"]
    assert new["task_id"] == previous["task_id"] == first["task_id"]
    assert len(calls) == 2 and len(helper.requests) == 1
    assert first["episode_id"] in llm.plans[-1]["inputs"]["related_task_episode_ids"]
    assert first["episode_id"] in [
        r["episode_id"] for r in llm.plans[-1]["inputs"]["recent_task_episodes"]
    ]
    assert data["proto_goal_state_json"]["goal"]["operation_attempt_count"] == 1
    events = [
        json.loads(line)
        for p in tmp_path.glob("*.jsonl")
        for line in p.read_text().splitlines()
    ]
    outcomes = [e for e in events if e["kind"] == "goal_outcome"]
    assert [e["episode_id"] for e in outcomes] == [
        previous["episode_id"],
        new["episode_id"],
    ]
    assert [e["operation_started"] for e in outcomes] == [False, True]


def test_natural_opportunity_reaches_next_plan_then_executes_same_task(
    resident, monkeypatch
):
    step, data, llm, helper = resident
    monkeypatch.delenv("PROTO_SCHEDULED_LOGIN_HOUR")
    step(3, 9, "habitual_app", app="finance_context")
    assert not llm.plans[-1]["inputs"]["available_opportunities"]
    assert "habitual_app@open:finance_context" in llm.plans[-1]["actions"]
    recorded = data["proto_app_entry_rollout_rows_json"][-1]
    assert recorded["app_context_counts"] == {"finance_context": 1}
    assert recorded["active_event_app_exposures"] == 1
    offers = data["proto_goal_state_json"]["opportunities"]
    (natural,) = offers.values()
    assert (
        natural["source"] == "natural_context"
        and natural["visible_from_sim_hour"] == 82
    )
    assert not data["recent_episode_buffer"] and not helper.requests
    step(3, 10, "engage_goal")
    prior, = llm.plans[-1]["inputs"]["recent_simulated_bundles"]
    assert (prior["hour"], prior["app_context_counts"]) == (9, {"finance_context": 1})
    assert (
        llm.plans[-1]["inputs"]["available_opportunities"][0]["opportunity_id"]
        == natural["opportunity_id"]
    )
    assert (
        data["recent_episode_buffer"][-1]["task_id"] == natural["template"]["task_id"]
    )


def test_plan_remembers_delivered_login_help_displaced_by_eight_unrelated_events(resident):
    step, data, llm, _ = resident
    data["proto_active_stage_key"] = "steady"
    login = "account_login_verification"
    help_facts = {
        "episode_id": "prior-login", "requested_strategy_type": "seek_help_then_attempt",
        "strategy_type": "seek_help_then_attempt", "primary_reason": "success_with_help",
        "help_used": True, "support_request_id": "request-1", "support_delivery_status": "delivered",
        "requested_support_style": "guidance", "requested_support_style_source": "llm",
        "support_style": "substituting", "proxy_completion_level": "full",
    }
    recent = [
        {"episode_id": f"other-{h}", "task_family": "payment_risk_confirmation",
         "task_id": f"payment-{h}", "day": 3, "tick_seconds": h * 3600,
         "strategy_type": "attempt_self", "outcome_type": "success_self"}
        for h in range(10, 18)
    ]
    data["recent_episode_buffer"] = recent
    data["event_log"] = [
        {"day": 3, "t": 9 * 3600, "attempt_uid": "login-1", "scenario": login, "decision": help_facts},
        *[{"day": r["day"], "t": r["tick_seconds"], "scenario": r["task_family"],
           "attempt_uid": r["task_id"], "decision": r} for r in recent],
        *[{"day": day, "t": 9 * 3600, "scenario": login,
           "decision": {**help_facts, "episode_id": invalid}} for day, invalid in [(4, "same-hour"), (5, "future")]],
    ]
    step(4, 8, "no_app")
    step(4, 9, "no_app")
    assert len(llm.plans) == 2 and len(llm.needs) == 2
    quiet, offer = [p["inputs"] for p in llm.plans]
    assert quiet["related_task_episode_ids"] == []
    assert offer["related_task_episode_ids"] == ["prior-login"]
    (recalled,) = [r for r in offer["recent_task_episodes"] if r["task_family"] == login]
    assert recalled["task_id"] == "login-1" and recalled["outcome_type"] == "success_with_help"
    for key in help_facts.keys() - {"primary_reason"}:
        assert recalled[key] == help_facts[key]
    assert "prior-login" not in json.dumps([quiet, *llm.needs])


def test_completed_task_fact_reaches_next_stage_after_stage_log_reset(resident, monkeypatch):
    import proto.agent as agent_module

    step, data, llm, _ = resident
    monkeypatch.setattr(agent_module, "choose_attempt_strategy", lambda **kwargs: AttemptStrategy("avoid"))
    step(3, 9, "engage_goal")
    (attempt,) = data["recent_episode_buffer"]
    (fact,) = data["proto_plan_episode_history"][attempt["task_family"]]
    assert fact["episode_id"] == attempt["episode_id"] and fact["outcome_type"] == "avoid_without_attempt"
    assert not {"helplessness_delta", "event_level_uncontrollability"} & fact.keys()
    data["recent_episode_buffer"] = []
    data["proto_active_stage_key"] = "previous_stage"
    step(4, 9, "no_app")
    assert not data["event_log"]
    assert llm.plans[-1]["inputs"]["recent_task_episodes"] == [fact]
    assert llm.plans[-1]["inputs"]["related_task_episode_ids"] == [attempt["episode_id"]]


def test_first_app_in_an_hour_survives_later_openings_idle_and_failed_hours(resident, monkeypatch):
    step, data, llm, _ = resident
    monkeypatch.delenv("PROTO_SCHEDULED_LOGIN_HOUR")
    first, extra = "communication_social_context", "finance_context"
    llm.extra_opens = [extra, extra]
    step(3, 22, "habitual_app", app=first)
    assert not llm.plans[-1]["inputs"]["available_opportunities"]
    row, = data["proto_app_entry_rollout_rows_json"]
    assert row["opened_channel"] == first
    assert row["primary_context"] == extra
    assert row["app_context_counts"] == {first: 1, extra: 2}

    llm.extra_opens = []
    step(3, 23, "no_app")
    assert llm.plans[-1]["inputs"]["available_opportunities"]
    step(4, 0, "bad_id")
    step(4, 1, "habitual_app", app=first)
    for packet in (llm.plans[-1]["inputs"], llm.needs[-1]):
        mixed, idle = packet["recent_simulated_bundles"]
        assert (mixed["talkingdata_day"], mixed["hour"], mixed["opened_channel"]) == (4, 22, first)
        assert mixed["app_context_counts"] == row["app_context_counts"]
        assert (idle["hour"], idle["active"], idle["app_context_counts"]) == (23, False, {})
        assert idle["opened_channel"] is None
    failure, = data["proto_app_entry_rollout_error_rows_json"]
    assert (failure["talkingdata_day"], failure["hour"], failure["bundle_generated"]) == (5, 0, False)


def test_pending_replay_task_is_visible_but_never_bypasses_choice(resident):
    from proto.models import DigitalTask

    step, data, llm, helper = resident
    old = DigitalTask(
        "D3-old",
        "payment_risk_confirmation",
        "payment_risk_popup",
        0.7,
        "daily_task",
        0.7,
        82801,
        1,
    )
    data.update(
        proto_assigned_task_json=json.dumps(old.to_dict()),
        recent_episode_buffer=[
            {
                "episode_id": "from-D3",
                "task_id": "D3-old",
                "day": 2,
                "tick_seconds": 82801,
                "outcome_type": "avoid_without_attempt",
                "strategy_type": "avoid",
                "task_family": old.task_family,
            }
        ],
    )
    step(3, 9, "no_app")
    obs = llm.plans[0]["inputs"]
    assert len(obs["available_opportunities"]) == 2
    goal = data["proto_goal_state_json"]["goal"]
    assert goal["linked_task_id"] == "D3-old" and obs["current_intention"][
        "last_episode_ids"
    ] == ["from-D3"]
    assert (
        not data["proto_assigned_task_json"]
        and len(data["recent_episode_buffer"]) == 1
        and not helper.requests
    )


def test_helper_transport_failure_preserves_goal_without_making_a_failure_episode(
    resident, tmp_path
):
    step, data, _, helper = resident
    helper.reply = "request_error"
    step(3, 9, "engage_goal")
    assert len(helper.requests) == 1
    assert not data["recent_episode_buffer"] and not data["proto_assigned_task_json"]
    goal = data["proto_goal_state_json"]["goal"]
    assert goal["status"] == "needs_review" and goal["operation_attempt_count"] == 0
    events = [
        json.loads(s)
        for f in tmp_path.glob("*.jsonl")
        for s in f.read_text().splitlines()
    ]
    (result,) = [r for r in events if r["kind"] == "goal_outcome"]
    assert result["status"] == "technical_failure" and result["episode_id"] is None


def test_common_randomness_skips_reference_days_and_uses_actual_strategy_and_outcome_draws(
    run_task,
    monkeypatch,
    tmp_path,
):
    from proto import agent as agent_module
    from proto.attempt_strategy import choose_attempt_strategy
    from proto.hourly_intention import opportunity_id_for_task
    from proto.paired_random import PairedRandomProvider

    agent, data = run_task
    agent.paired_random_provider = PairedRandomProvider(41)
    agent.set_support_helper_registry({20: FamilyHelper("enabling")})
    monkeypatch.setenv("PROTO_LLM_TRACE_DIR", str(tmp_path))
    prior_task = data["proto_assigned_task_json"]
    agent.environment._day = 2
    asyncio.run(agent.forward())
    agent.environment._day = 3
    data["proto_assigned_task_json"] = prior_task
    monkeypatch.setattr(
        agent_module, "choose_attempt_strategy", choose_attempt_strategy
    )
    asyncio.run(agent.forward())
    rows = [
        json.loads(s)
        for f in tmp_path.glob("*.jsonl")
        for s in f.read_text().splitlines()
    ]
    (streams,) = [r for r in rows if r["kind"] == "paired_streams"]
    assert streams["talkingdata_day"] == 4 and streams["pair_seed"] == 41
    assert streams["opportunity_id"] == opportunity_id_for_task("help-test")
    for sample in (
        r for r in rows if r["kind"] == "sample" and r["talkingdata_day"] == 4
    ):
        assert (
            sample["draw"]
            == agent.paired_random_provider.rng(
                agent.id, streams["opportunity_id"], 1, sample["module"]
            ).random()
        )


def test_ordinary_activity_failure_keeps_chosen_task_deferral(resident, monkeypatch, tmp_path):
    from proto import agent as agent_module
    from proto.app_entry.planner import HourlyIntentionPlanError

    step, data, llm, helper = resident
    monkeypatch.setenv("PROTO_APP_ENTRY_PLAN_PROMPT_VERSION", "app_entry_plan_v4")
    monkeypatch.setenv("PROTO_TASK_PHONE_POLICY", "separate")

    async def fail_after_deferral(**args):
        offer, = args["available_opportunities"]
        intent = dict(kind="defer_goal", opportunity_id=offer["opportunity_id"], goal_id=None,
                      next_review_at_sim_hour=101, reason="I will return tomorrow.")
        raise HourlyIntentionPlanError("Unusable ordinary activity", dict(
            validated_task_intent=intent, task_phone_resolution={"status": "technical_failure"}))

    monkeypatch.setattr(agent_module, "run_app_entry_rollout_hour", fail_after_deferral)
    step(3, 9, "defer_goal")
    goal = data["proto_goal_state_json"]["goal"]
    assert goal["status"] == "deferred" and goal["next_review_at_sim_hour"] == 101
    assert not data.get("proto_app_entry_rollout_rows_json") and not helper.requests
    assert data["proto_app_entry_rollout_error_rows_json"][-1]["task_phone_resolution"]["status"] == "technical_failure"
    entries = [json.loads(line) for p in tmp_path.glob("*.jsonl") for line in p.read_text().splitlines()]
    route, = [r for r in entries if r["kind"] == "hourly_intention"]
    assert route["status"] == "technical_failure" and route["executed_choice"] == "defer_goal"
    assert not route["task_started"]
