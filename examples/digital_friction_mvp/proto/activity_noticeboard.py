"""A simulated offline source of the community activity location."""

NOTICEBOARD_SOURCE = "community_noticeboard"
NOTICEBOARD_MINUTES = {"urgency_tomorrow": 15, "urgency_40min": 15, "walk_45min_tomorrow": 45}
_WALK = "社区门口的活动公告栏也登有地点，可以步行前去查看，往返约{minutes}分钟。"
NOTICEBOARD_OFFER = _WALK.format(minutes=15)
_TOMORROW = "您明天出门去参加活动，晚一小时再查仍来得及准备路线。"
_SOON = "您将在40分钟后出门去参加活动，晚一小时再查可能来不及准备路线。"
_TASK = ("您想参加社区活动，还不知道活动地点。{departure}"
         "您可以登录社区服务平台查地点，可以请家人帮助操作，也可以稍后再决定。" + _WALK)
NOTICEBOARD_DESCRIPTIONS = {
    name: _TASK.format(departure=_SOON if name == "urgency_40min" else _TOMORROW, minutes=minutes)
    for name, minutes in NOTICEBOARD_MINUTES.items()
}
NO_NOTICEBOARD_TOMORROW = NOTICEBOARD_DESCRIPTIONS["urgency_tomorrow"].removesuffix(NOTICEBOARD_OFFER) + "社区门口的活动公告栏今天不开放，无法到那里查地点。"
# The offer already persists this public scenario text through retries and checkpoints.
# Resolve its configured duration without reading a later hour's experiment settings.
_MINUTES_BY_DESCRIPTION = {text: NOTICEBOARD_MINUTES[name] for name, text in NOTICEBOARD_DESCRIPTIONS.items()}


def has_noticeboard(target):
    return (
        target.get("source") == "scheduled_login"
        and target.get("task_family") == "account_login_verification"
        and target.get("location_information_source") == NOTICEBOARD_SOURCE
        and target.get("visible_description") in _MINUTES_BY_DESCRIPTION
    )


def read_noticeboard(opportunity, sim_hour):
    return {
        "source": NOTICEBOARD_SOURCE,
        "opportunity_id": opportunity["opportunity_id"],
        "task_id": opportunity["template"]["task_id"],
        "sim_hour": sim_hour,
        "round_trip_minutes": _MINUTES_BY_DESCRIPTION[opportunity["visible_description"]],
        "place": "社区活动中心一楼大厅",
    }
