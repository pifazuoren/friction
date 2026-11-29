"""Service-world manipulation and voluntary, dated tasks for the two-day clinic comparison."""
from frozen_clinic_booking import CHANNEL, FAMILY
from proto.app_entry.task_templates import _build_task_from_template
from proto.hourly_intention import IntentionLedger, opportunity_id_for_task
from proto.outcome_model import friction_tier_from_env, support_quality_from_env


ARMS = ("baseline_low_friction", "high_friction_low_assist", "low_friction_high_assist")
LEVELS = ("friction_level", "malicious_friction_level", "complexity_level", "risk_level",
          "assist_level", "accessibility_level", "human_support_level")
DESCRIPTIONS = {
    4: ("您下周需要到医院检验科做一次常规检查，这次还没有预约。"
        "医院手机服务今天可以选择检验时段并提交，成功后会收到确认。本批时段受理到今天结束。"
        "您可以自己办理、请家人协助，或稍后再决定。"),
    5: ("您下周还有一项门诊复诊，需要单独预约看医生的时段。医院对门诊和检验分别受理，"
        "这次门诊还没有预约。医院手机服务今天可以选择门诊时段并提交，成功后会收到确认。"
        "本批时段受理到今天结束。您可以自己办理、请家人协助，或稍后再决定。"),
}


def apply_environment(sim, arm, day):
    """Use the original steady presets, retaining administrative stage keys and all agent state."""
    if arm not in ARMS or day not in DESCRIPTIONS:
        raise ValueError("Expected a declared service world on day 4 or 5")
    return set_service_environment(sim, arm, day, arm if day == 4 else ARMS[0])


def set_service_environment(sim, arm, day, active):
    from main import WORLD_PRESETS

    levels = WORLD_PRESETS[active]
    if set(levels) != set(LEVELS):
        raise ValueError("Native service environment no longer matches the seven-field design")
    before = dict(sim.environment.environment)
    # Changing the stage name clears event_log in build_stage_transition_updates().
    # Set the numeric service conditions without changing stage or the environment RNG identity.
    expected = {**before, **levels}
    sim.environment.set_environment(expected)
    if any(actor.environment.environment != expected for actor in sim._id2agent.values()):
        raise ValueError("Resident or family helper did not receive the assigned environment")
    return dict(arm=arm, day=day, applied_preset=active, environment=dict(levels),
                digital_stage=expected.get("digital_stage"), world_name=expected.get("world_name"),
                family_help_available=expected.get("family_help_available"))


async def publish_booking(actor, day, *, hour=9):
    """Publish an uncompleted new health-service application without displacing existing intentions."""
    if day not in DESCRIPTIONS or hour != 9:
        raise ValueError("Expected a day 4 or 5 09:00 booking")
    return await publish_service(actor, day, hour, family=FAMILY, channel=CHANNEL,
                                 description=DESCRIPTIONS[day], study="clinic_formation", source="clinic_booking")


async def publish_service(actor, day, hour, *, family, channel, description, study, source):
    """Add a dated native offer without modifying or selecting the resident's active goal."""
    resident = int(actor.id)
    env = dict(actor.environment.environment)
    task = _build_task_from_template(normalized_mode=study, mapped_task_family=family,
                                     agent_id=resident, day=day - 1, tick_seconds=hour * 3600 + 1, env=env)
    if task is None:
        raise ValueError(f"Unknown service task family {family}")
    task.task_id = f"{study}_d{day}_p{resident:02d}"
    task.visible_description = description
    sim_hour = (day - 1) * 24 + hour
    ledger = IntentionLedger(await actor.status.get("proto_goal_state_json", {}))
    prior = dict(ledger.goal) if ledger.goal is not None else None
    oid = opportunity_id_for_task(task.task_id)
    if oid in ledger.state["opportunities"] or ledger.state["last_decided_hour"] >= sim_hour:
        raise ValueError("Duplicate or late introduction of the focal booking")
    offer = ledger.publish(task, source=source, sim_hour=sim_hour, required_channel=channel,
                           known_deadline_sim_hour=(day - 1) * 24 + 23)
    visible = [item["opportunity_id"] for item in ledger.visible(sim_hour)]
    if oid not in visible or ledger.goal != prior:
        raise ValueError("Booking publication was not voluntary or visible")
    await actor.status.update("proto_goal_state_json", ledger.state)
    return dict(agent_id=resident, day=day, hour=hour, task_id=task.task_id, opportunity_id=oid,
                offer=offer, task_template=task.to_dict(), visible_opportunity_ids=visible,
                preexisting_active_goal=prior, environment={key: env[key] for key in LEVELS},
                friction_tier=friction_tier_from_env(task, env), ambient_support_tier=support_quality_from_env(env))
