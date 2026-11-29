"""A factual Day 4 booking event and a later, voluntary online booking opportunity."""

from frozen_clinic_booking import CHANNEL, DESCRIPTION, EXPERIENCES, FAMILY, _FACTS
from frozen_login_experience import _fingerprint, _with_episode
from proto.app_entry.task_templates import _build_task_from_template
from proto.hourly_intention import IntentionLedger, opportunity_id_for_task
from proto.memory.packet import remember_plan_episode


PSYCHOLOGY_KEYS = ("helplessness_score", "trust_in_apps", "avoidance_tendency", "digital_emotion_state",
                   "task_domain_memory", "help_effect_memory", "rationale_memory", "proto_consecutive_failures")


def previous_booking(agent_id, arm):
    if arm not in EXPERIENCES:
        raise ValueError(f"Unknown booking history: {arm}")
    task_id = f"clinic_history_p{agent_id:02d}"
    guided = arm == "guided_success"
    strategy = "seek_help_then_attempt" if guided else "attempt_self"
    outcome = {"self_success": "success_self", "self_failure": "failure_after_attempt",
               "guided_success": "success_with_help"}[arm]
    # Date the fact explicitly: 'yesterday' would describe the wrong lag on Day 7.
    episode = dict(episode_id=f"{task_id}@3/32400", task_id=task_id, day=3, hour=9, tick_seconds=32400,
                   task_family=FAMILY, strategy_type=strategy, requested_strategy_type=strategy,
                   outcome_type=outcome, help_used=guided, negative_feedback=arm == "self_failure",
                   support_delivery_status="delivered" if guided else "not_requested",
                   completion_action="第4天上午，在医院手机服务办理了另一项预约。" + _FACTS[arm] + "该次办理已结束。")
    if guided:
        episode.update(help_source="family_helper", support_style="enabling", proxy_completion_level="none")
    return episode


async def install_experience(actor, arm, *, day=4, hour=9):
    """Store the assigned event once in the native recent buffer and per-family history."""
    if (day, hour) != (4, 9):
        raise ValueError("Booking history must be installed at Day 4 09:00")
    status = actor.status
    episode = previous_booking(int(actor.id), arm)
    recent = await status.get("recent_episode_buffer", [])
    history = await status.get("proto_plan_episode_history", {})
    family_history = history.get(FAMILY, [])
    if any(r.get("task_id") == episode["task_id"] for r in family_history):
        raise ValueError("Assigned booking history already installed")
    new_recent = _with_episode(recent, episode)[-8:]
    new_history = remember_plan_episode(history, episode)
    if episode not in new_recent or not any(r["episode_id"] == episode["episode_id"] for r in new_history[FAMILY]):
        raise ValueError("Time ordering displaced the assigned event at installation")
    psychology = {k: await status.get(k, None) for k in PSYCHOLOGY_KEYS}
    await status.update("recent_episode_buffer", new_recent)
    await status.update("proto_plan_episode_history", new_history)
    if (await status.get("recent_episode_buffer") != new_recent or
            await status.get("proto_plan_episode_history") != new_history):
        raise ValueError("Stored booking history differs from the assigned factual event")
    return dict(agent_id=int(actor.id), arm=arm, day=day, hour=hour, episode_id=episode["episode_id"],
                episode=episode, baseline_psychology_sha256=_fingerprint(psychology),
                previous_recent_sha256=_fingerprint(recent), previous_plan_history_sha256=_fingerprint(history))


async def publish_booking(actor, day, *, hour=9):
    """Publish the same target in disjoint Day 5/7 probe forks while retaining other opportunities."""
    if day not in (5, 7) or hour != 9:
        raise ValueError("Expected a Day 5 or Day 7 09:00 booking probe")
    resident = int(actor.id)
    env = dict(actor.environment.environment)
    task = _build_task_from_template(normalized_mode="clinic_followup", mapped_task_family=FAMILY,
                                     agent_id=resident, day=day - 1, tick_seconds=3600 * hour + 1, env=env)
    # The two probe clocks are alternative presentations of the same offer, so native
    # environment RNG uses the same resident/opportunity key across arms and both lags.
    task.task_id = f"clinic_delay_followup_p{resident:02d}"
    task.visible_description = DESCRIPTION
    sim_hour = (day - 1) * 24 + hour
    ledger = IntentionLedger(await actor.status.get("proto_goal_state_json", {}))
    if opportunity_id_for_task(task.task_id) in ledger.state["opportunities"]:
        raise ValueError("Probe contains a prior presentation of the target booking")
    if ledger.state["last_decided_hour"] >= sim_hour:
        raise ValueError("This probe hour has already been decided")
    offer = ledger.publish(task, source="clinic_booking", sim_hour=sim_hour, required_channel=CHANNEL)
    visible = [o["opportunity_id"] for o in ledger.visible(sim_hour)]
    if offer["opportunity_id"] not in visible:
        raise ValueError("Target booking missing from the visible offer ledger")
    await actor.status.update("proto_goal_state_json", ledger.state)
    return dict(agent_id=resident, day=day, hour=hour, task_id=task.task_id, opportunity_id=offer["opportunity_id"],
                offer=offer, task_template=task.to_dict(), visible_opportunity_ids=visible)
