"""Registered four-day schedule on a single native three-day prefix."""
import json

from clinic_formation_intervention import (
    ARMS, CHANNEL, DESCRIPTIONS as BOOKING_DESCRIPTIONS, FAMILY, LEVELS, publish_service, set_service_environment,
)
from proto.experience_memory import TASK_FAMILIES
from run_clinic_delay_week import results as native_hourly_results


STEPS = tuple(range(72, 168))
OFFER_HOURS = (81, 105, 129, 153)
DAYS = (4, 5, 6, 7)
ENVIRONMENTS = {arm: dict(zip(LEVELS, values, strict=True)) for arm, values in zip(ARMS, (
    (1, 1, 1, 1, 1, 1, 1), (3, 3, 3, 3, 0, 0, 0), (0, 0, 0, 1, 3, 3, 3),
), strict=True)}
DESCRIPTIONS = {
    **BOOKING_DESCRIPTIONS,
    6: ("医院已发布您上周做完的另一项检查的电子报告，取报告不需要重新预约。"
        "下周就诊时可以带上这份报告。手机服务提供今天有效的取件入口，"
        "可以查找报告，核对姓名和检查日期后保存。今天结束前都可以办理。"
        "您可以自己查看、请家人协助，或稍后再决定。"),
    7: ("社区为您所在的住户预留了一次下周免费的上门用电安全检查，您可以领取电子服务券。"
        "今天结束前可在社区公共服务手机端填写联系信息，上传已保存在您手机里的住户确认单照片，"
        "领取后可凭券和工作人员约定上门时间。您可以自己办理、请家人协助，或稍后再决定。"),
}
TASKS = {
    4: (FAMILY, CHANNEL, "clinic_booking"),
    5: (FAMILY, CHANNEL, "clinic_booking"),
    6: ("information_search_judgment", "health_service_context", "hospital_report"),
    7: ("profile_form_upload", "public_service_context", "community_service_voucher"),
}
PSYCHOLOGY_FIELDS = (
    "helplessness_score", "trust_in_apps", "avoidance_tendency", "digital_emotion_state",
    "task_domain_memory", "proto_task_appraisal", "helpless_control_loss", "help_effect_memory",
    "proto_latest_app_entry_plan",
    "proto_bayesian_control_memory", "proto_bayesian_policy_memory", "proto_bayesian_controllability_lite_memory",
    "recent_episode_buffer", "proto_plan_episode_history", "rationale_memory",
)


def apply_environment(sim, arm, day):
    if arm not in ARMS or day not in DAYS:
        raise ValueError("Expected a registered service world on day 4 through 7")
    preset = ARMS[0] if day == 7 else arm
    applied = set_service_environment(sim, arm, day, preset)
    if applied["environment"] != ENVIRONMENTS[preset]:
        raise ValueError(f"Native preset {preset} differs from the registered seven levels")
    return applied


async def publish_booking(actor, day, *, hour=9):
    if day not in TASKS or hour != 9:
        raise ValueError("Formal service offers occur on days 4 through 7 at 09:00")
    helper_id = await actor.status.get("family_helper_agent_id", -1)
    registry = getattr(actor, "_support_helper_registry", {})
    helper = registry.get(helper_id)
    if helper is None or not callable(getattr(helper, "provide_support", None)):
        raise ValueError(f"Resident {actor.id} has no reachable mapped family helper")
    family, channel, source = TASKS[day]
    offer = await publish_service(actor, day, hour, family=family, channel=channel, source=source,
                                  description=DESCRIPTIONS[day], study="formal_week")
    offer["mapped_helper_id"] = helper_id
    offer["family_help_notice"] = actor.environment.environment.get("family_help_available")
    return offer


async def psychology(actors):
    """Read native state. Situational felt_control exists only after a task appraisal."""
    rows = []
    for actor in actors:
        row = {field: await actor.status.get(field, None) for field in PSYCHOLOGY_FIELDS}
        hours = await actor.status.get("proto_app_entry_rollout_rows_json", [])
        row["last_plan_control"] = ({key: hours[-1][key] for key in ("talkingdata_day", "hour", "perceived_control")}
                                    if hours else None)
        domains = row["task_domain_memory"]
        if set(domains or {}) != set(TASK_FAMILIES) or any(
                "task_self_efficacy" not in domain for domain in domains.values()):
            raise ValueError(f"Incomplete domain psychology for resident {actor.id}")
        rows.append(dict(agent_id=actor.id, **row))
    return rows


async def results(actors, day, hour):
    """Include native settlement payloads, even when several offers share a family."""
    rows = await native_hourly_results(actors, day, hour)
    for actor, row in zip(actors, rows, strict=True):
        attempts = await actor.status.get("proto_stage_attempt_rows_json", "[]")
        if isinstance(attempts, str):
            attempts = json.loads(attempts)
        row["attempts"] = [a for a in attempts if a["day"] == day - 1 and int(a["t"] // 3600) == hour]
    return rows


def common_offer_conditions(fixture):
    """Current external exposure only. Prior goals and endogenous helper history may differ."""
    fields = ("agent_id", "day", "hour", "task_id", "opportunity_id", "offer", "task_template",
              "environment", "friction_tier", "ambient_support_tier", "mapped_helper_id", "family_help_notice")
    return {key: fixture[key] for key in fields}
