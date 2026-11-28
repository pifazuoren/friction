"""A simulated offline source of the community activity location."""

NOTICEBOARD_OFFER = "社区门口的活动公告栏也登有地点，可以步行前去查看，往返约15分钟。"
NOTICEBOARD_SOURCE = "community_noticeboard"
URGENCY_SCENARIOS = frozenset({"urgency_tomorrow", "urgency_40min"})


def has_noticeboard(target):
    return (
        target.get("source") == "scheduled_login"
        and target.get("task_family") == "account_login_verification"
        and target.get("location_information_source") == NOTICEBOARD_SOURCE
    )


def read_noticeboard(opportunity, sim_hour):
    return {
        "source": NOTICEBOARD_SOURCE,
        "opportunity_id": opportunity["opportunity_id"],
        "task_id": opportunity["template"]["task_id"],
        "sim_hour": sim_hour,
        "round_trip_minutes": 15,
        "place": "社区活动中心一楼大厅",
    }
