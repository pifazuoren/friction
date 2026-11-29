import ast
import asyncio
from copy import deepcopy
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from clinic_formation_intervention import ARMS, DESCRIPTIONS, LEVELS, apply_environment, publish_booking
from proto.hourly_intention import IntentionLedger


class Environment:
    def __init__(self):
        self.environment = dict(digital_stage="baseline_low_friction:steady", world_name=ARMS[0], weather="sunny")

    def set_environment(self, values):
        self.environment = values


class Status(dict):
    async def get(self, key, default=None):
        return deepcopy(super().get(key, default))

    async def update(self, key, value):
        self[key] = deepcopy(value)


@pytest.fixture
def world(monkeypatch):
    # Exercise the shipped preset values without starting or importing a second AgentSociety in pytest.
    source = Path(__file__).resolve().parents[1] / "main.py"
    presets = next(node.value for node in ast.parse(source.read_text()).body if isinstance(node, ast.Assign)
                   and any(isinstance(t, ast.Name) and t.id == "WORLD_PRESETS" for t in node.targets))
    monkeypatch.setitem(sys.modules, "main", SimpleNamespace(WORLD_PRESETS=ast.literal_eval(presets)))
    monkeypatch.setenv("PROTO_GOAL_CONTINUITY", "persistent")
    env = Environment()
    actor = SimpleNamespace(id=2, environment=env,
                            status=Status(event_log=[{"event": "earlier attempt"}], helplessness_score=51))
    family = SimpleNamespace(id=12, environment=env, status=Status(support_histories={"2": ["prior support"]}))
    return SimpleNamespace(environment=env, _id2agent={2: actor, 12: family})


@pytest.mark.parametrize(("arm", "d4_difficulty", "friction", "support"),
                         [(ARMS[0], 0.68, 0, 1), (ARMS[1], 0.87, 2, 0), (ARMS[2], 0.54, 0, 2)])
def test_world_reaches_native_task_and_restores_without_erasing_state(world, arm, d4_difficulty, friction, support):
    person, family = world._id2agent.values()
    d3 = deepcopy(person.status)
    summary = apply_environment(world, arm, 4)
    assert person.status == d3 and summary["world_name"] == ARMS[0]
    d4 = asyncio.run(publish_booking(person, 4))
    assert d4["friction_tier"] == friction and d4["ambient_support_tier"] == support
    assert d4["task_template"]["difficulty"] == pytest.approx(d4_difficulty)
    assert d4["environment"] == summary["environment"] and d4["offer"]["known_deadline_sim_hour"] == 95
    assert d4["preexisting_active_goal"] is None
    person.status["event_log"].append({"event": "day 4 failure"})
    person.status["helplessness_score"] = 52
    family.status["support_histories"]["2"].append("day 4 request")
    d5 = apply_environment(world, arm, 5)
    assert d5["applied_preset"] == ARMS[0] and d5["environment"] == dict.fromkeys(LEVELS, 1)
    assert world.environment.environment["digital_stage"] == "baseline_low_friction:steady"
    assert world.environment.environment["weather"] == "sunny"
    assert person.status["event_log"] == [{"event": "earlier attempt"}, {"event": "day 4 failure"}]
    assert person.status["helplessness_score"] == 52
    assert family.status["support_histories"]["2"] == ["prior support", "day 4 request"]
    new = asyncio.run(publish_booking(person, 5))
    assert new["task_template"]["difficulty"] == pytest.approx(0.68)
    assert d4["task_template"]["task_family"] == new["task_template"]["task_family"]
    assert d4["task_id"] != new["task_id"] and new["task_id"] == "clinic_formation_d5_p02"
    assert new["offer"]["visible_description"] == DESCRIPTIONS[5] and new["offer"]["known_deadline_sim_hour"] == 119
    assert d4["opportunity_id"] not in new["visible_opportunity_ids"]
    ledger = IntentionLedger(person.status["proto_goal_state_json"])
    assert ledger.expire(105) == [d4["opportunity_id"]] and ledger.state["opportunities"][d4["opportunity_id"]]["status"] == "expired"
    with pytest.raises(ValueError, match="Duplicate"):
        asyncio.run(publish_booking(person, 5))


def test_helper_and_resident_must_receive_the_same_environment(world):
    world._id2agent[12].environment = Environment()
    with pytest.raises(ValueError, match="did not receive"):
        apply_environment(world, ARMS[1], 4)


@pytest.mark.parametrize("arm", ARMS)
def test_formal_week_preserves_history_and_checks_report_and_community_service(world, arm):
    import formal_week_intervention as week

    person, helper = world._id2agent.values()
    helper.provide_support = lambda _: None
    person._support_helper_registry = {helper.id: helper}
    person.status["family_helper_agent_id"] = helper.id
    offers = []
    for day in week.DAYS:
        change = week.apply_environment(world, arm, day)
        preset = arm if day < 7 else ARMS[0]
        assert change["environment"] == week.ENVIRONMENTS[preset]
        assert set(change["environment"]) == set(LEVELS)
        previous_memory = deepcopy(person.status["event_log"])
        offer = asyncio.run(week.publish_booking(person, day))
        assert offer["mapped_helper_id"] == helper.id
        assert offer["preexisting_active_goal"] is None
        assert offer["offer"]["visible_description"] == week.DESCRIPTIONS[day]
        assert offer["offer"]["known_deadline_sim_hour"] == day * 24 - 1
        assert offer["visible_opportunity_ids"] == [offer["opportunity_id"]]
        assert person.status["event_log"] == previous_memory
        person.status["event_log"].append({"day": day, "outcome": "unrelated prior activity"})
        offers.append(offer)
    assert len({o["opportunity_id"] for o in offers}) == 4
    assert len(person.status["event_log"]) == 5
    assert [(o["offer"]["task_family"], o["offer"]["required_channel"]) for o in offers] == [
        ("service_application_submission", "health_service_context"),
        ("service_application_submission", "health_service_context"),
        ("information_search_judgment", "health_service_context"),
        ("profile_form_upload", "public_service_context"),
    ]
    with pytest.raises(ValueError, match="Duplicate"):
        asyncio.run(week.publish_booking(person, 7))
    with pytest.raises(ValueError, match="09:00"):
        asyncio.run(week.publish_booking(person, 7, hour=8))
    del person._support_helper_registry[helper.id]
    other_day = deepcopy(person.status)
    other_day.pop("proto_goal_state_json")
    person.status = other_day
    with pytest.raises(ValueError, match="reachable"):
        asyncio.run(week.publish_booking(person, 4))
