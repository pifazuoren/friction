from collections import Counter
import json

import pytest

from proto.activity_noticeboard import NOTICEBOARD_OFFER, NOTICEBOARD_SOURCE, has_noticeboard
from proto.app_entry import NOTICEBOARD_TARGET_CONTRACT
from proto.hourly_intention import IntentionLedger
from proto.runtime import SCHEDULED_LOGIN_SCENARIOS, scheduled_login_for_day
from run_frozen_login_experience_channel import (
    BOARD_INSTRUCTION, CASES, CHANNELS, EXPERIENCES, channel_neutral_wire, schedule,
)


def test_independent_replicates_match_person_hour_and_common_action_order():
    rows = schedule()
    assert rows == schedule()
    assert len({r["trial"] for r in rows}) == len(rows) == 36
    assert Counter((r["case"], r["experience"], r["channel"]) for r in rows) == {
        (name, exp, ch): 3 for name in CASES for exp in EXPERIENCES for ch in CHANNELS
    }
    for index, name in enumerate(CASES):
        assert {r["rotation"] for r in rows if r["case"] == name} == {index}
        for repeat in range(1, 4):
            assert len({(r["experience"], r["channel"]) for r in rows if r["case"] == name and r["repeat"] == repeat}) == 4


@pytest.mark.parametrize("channel", CHANNELS)
def test_matched_channel_is_supported_by_the_task_and_ledger(channel):
    task = scheduled_login_for_day(hour=9, agent_id=1, day=3, tick_seconds=32401, env={},
                                   existing_task=None, last_scheduled_day=-1, scenario=CHANNELS[channel])
    ledger = IntentionLedger()
    ledger.publish(task, source="scheduled_login", sim_hour=81)
    offer, = ledger.visible(81)
    assert has_noticeboard(offer) == (channel == "open")
    assert "还不知道活动地点" in offer["visible_description"]
    assert "可以请家人帮助操作，也可以稍后再决定" in offer["visible_description"]
    if channel == "open":
        assert offer["visible_description"].endswith(NOTICEBOARD_OFFER)
    else:
        assert "不开放" in offer["visible_description"]
        with pytest.raises(ValueError):
            ledger.apply({"kind": "check_noticeboard", "opportunity_id": offer["opportunity_id"]}, sim_hour=81)


def test_channel_mask_does_not_hide_different_backgrounds_or_option_order():
    def wire(channel, **extra):
        opened = channel == "open"
        observation = dict(visible_description=SCHEDULED_LOGIN_SCENARIOS[CHANNELS[channel]], trust=3,
                           **({"location_information_source":NOTICEBOARD_SOURCE} if opened else {}))
        body = {"inputs": observation, "actions": ["leave_pending", *(["check_noticeboard@g1"] if opened else []), "drop_goal@g1"],
                **({"noticeboard_target_contract":NOTICEBOARD_TARGET_CONTRACT} if opened else {}), **extra}
        return {"messages": [{"role":"system","content":"请做决定。" + (BOARD_INSTRUCTION if opened else "")},
                             {"role":"user","content":"Return JSON.\n" + json.dumps(body,ensure_ascii=False)}]}
    assert channel_neutral_wire(wire("open"),"open") == channel_neutral_wire(wire("closed"),"closed")
    assert channel_neutral_wire(wire("open", app="chat"),"open") != channel_neutral_wire(wire("closed"),"closed")
    assert channel_neutral_wire(wire("open"),"open") != channel_neutral_wire(
        wire("closed",actions=["drop_goal@g1", "leave_pending"]),"closed")
