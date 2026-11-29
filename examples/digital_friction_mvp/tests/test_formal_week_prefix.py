import asyncio
import csv
import json
from types import SimpleNamespace

import pytest

from experiment_cohort import DATA_27, PROFILES_27
from formal_week_fixture import reply_text
from formal_week_prefix import observe_bindings, persist
from proto.state_schema import build_initial_proto_status


class Status(dict):
    async def get(self, key, default=None):
        return super().get(key, default)


def test_observed_family_and_all_domain_scores(monkeypatch):
    devices = DATA_27 / "talkingdata_elderly_27_selected_devices.csv"
    if not devices.is_file():
        pytest.skip("Private ranked device inputs are unavailable")
    monkeypatch.setenv("PROTO_APP_ENTRY_REPLAY_DEVICE_PATH", str(devices))
    with devices.open(encoding="utf-8-sig") as stream:
        device = next(csv.DictReader(stream))
    person = json.loads(PROFILES_27.read_bytes())[0]
    actor = SimpleNamespace(id=person["id"], status=Status(**person, personality=person["persona"],
        proto_app_entry_replay_selected_rank=1, proto_app_entry_replay_device_id=device["device_id"],
        family_helper_agent_id=28))
    helper = SimpleNamespace(status=Status(relationship_profiles={"1": {"requester_agent_id": 1, "helper_agent_id": 28}}))
    sim = SimpleNamespace(_id2agent={1: actor, 28: helper})
    state = build_initial_proto_status(**{k: person[k] for k in ("digital_experience","vision_limit","past_fraud_experience")})
    rows = [dict(agent_id=1, **state)]
    result, = asyncio.run(observe_bindings(sim, [actor], rows))
    assert result["participant"] == "P01" and result["registered_age"] == int(device["age"])
    rows[0]["task_domain_memory"]["account_login_verification"]["task_self_efficacy"] = 100
    with pytest.raises(ValueError, match="task-domain"):
        asyncio.run(observe_bindings(sim, [actor], rows))


def test_snapshot_is_immutable(tmp_path):
    target = tmp_path / "psychology" / "D1-initial.json"
    persist(target, [{"agent_id": 1}])
    persist(target, [{"agent_id": 1}])
    with pytest.raises(ValueError, match="differs"):
        persist(target, [{"agent_id": 2}])


def test_rehearsal_can_exercise_legal_low_confidence():
    messages = [{"role": "system", "content": "plan"},
                {"role": "user", "content": json.dumps({"actions": ["engage_goal@A@channel", "no_app"], "defer_options": {}})}]
    reply = json.loads(reply_text(messages))
    assert (reply["confidence"], reply["action"]) == (0.1, "engage_goal@A@channel")
