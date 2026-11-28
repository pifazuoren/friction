import json

import pytest

from score_login_information_value import ARMS, _wire_observation, window_scores


def test_six_windows_include_nonentry_and_keep_missing_endpoints_separate():
    rows = [
        dict(actor=actor, day=4, hour=hour, arm=arm, repeat=i,
             target_entered=arm == "location_unknown", operation_started=False)
        for actor in (1, 2, 3) for hour in (9, 15) for arm in ARMS for i in (1, 2, 3)
    ]
    rows[0].update(target_entered=None, operation_started=None)
    result = window_scores(rows)
    assert result["target_entered"]["arms"]["location_known"] == {"yes": 0, "valid": 17}
    assert result["target_entered"]["between_conditions"] == {"different": 51, "comparable": 51}
    assert result["target_entered"]["within_condition"] == {"different": 0, "comparable": 34}
    assert result["operation_started"]["arms"]["location_unknown"] == {"yes": 0, "valid": 18}
    with pytest.raises(ValueError, match="three distinct"):
        window_scores(rows[:-1])


def test_message_must_show_the_value_on_the_focal_task_even_with_two_visible_tasks():
    descriptions = dict(location_known="我已经知道地点。", location_unknown="我还不知道地点。")
    slot = dict(arm="location_known", target_opportunity_id="first")
    offers = [
        dict(opportunity_id="first", visible_description="登录获取服务。"),
        dict(opportunity_id="second", visible_description=descriptions[slot["arm"]]),
    ]
    packet = dict(inputs=dict(available_opportunities=offers), digital_needs={}, channels=[], actions=[])
    def request():
        msg = dict(role="user", content=json.dumps(packet, ensure_ascii=False))
        return {"request": {"messages": [msg], "parameters": {"temperature": 0.1}}}
    with pytest.raises(ValueError, match="designated task"):
        _wire_observation(request(), "app_plan", slot, descriptions)
    offers[0]["visible_description"], offers[1]["visible_description"] = (
        offers[1]["visible_description"], offers[0]["visible_description"])
    baseline = _wire_observation(request(), "app_plan", slot, descriptions)
    slot["arm"] = "location_unknown"
    offers[0]["visible_description"] = descriptions[slot["arm"]]
    assert _wire_observation(request(), "app_plan", slot, descriptions) == baseline
    packet["inputs"]["pre_hour_psychology"] = {"helplessness": 65}
    assert _wire_observation(request(), "app_plan", slot, descriptions) != baseline
