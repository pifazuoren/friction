import csv
import json

import pytest

import experiment_cohort as cohort
from proto.app_entry.bundle_loader import HourlyBundleReplaySource


def read_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def test_default_inputs_and_explicit_subset_use_one_pack():
    if not (cohort.DATA_27.is_dir() and cohort.DATA_10.is_dir()):
        pytest.skip("Local TalkingData packs required")
    assert cohort.resolve_inputs(10).profiles == cohort.PROFILES_10
    for inputs in (cohort.resolve_inputs(11), cohort.resolve_inputs(27),
                   cohort.resolve_inputs(3, data_dir=cohort.DATA_27)):
        assert inputs.profiles == cohort.PROFILES_27
        assert inputs.audit == cohort.AUDIT_27
        assert {p.parent for p in (inputs.reference, inputs.devices, inputs.heldout)} == {cohort.DATA_27}
        assert inputs.reference.name.endswith("reference_hourly_bundle_day1_3.csv")
    with pytest.raises(ValueError, match="27"):
        cohort.resolve_inputs(30)
    with pytest.raises(ValueError):
        cohort.resolve_inputs(3, profiles=cohort.PROFILES_27, data_dir=cohort.DATA_10)


@pytest.mark.parametrize("count", [0, 31, -1, True])
def test_out_of_range_count_fails_before_io(count):
    with pytest.raises(ValueError, match="30"):
        cohort.resolve_inputs(count)


def test_full_native_roster_is_checked_even_for_a_subset(tmp_path):
    path = tmp_path / "profiles.json"
    path.write_text(json.dumps([{"id": 9}, {"id": 8}, {"id": 9}]))
    with pytest.raises(ValueError, match="Duplicate"):
        cohort.validate_bindings(None, path, 1)


def test_noncontiguous_actor_ids_are_distinct_from_rank_and_device():
    rows = [dict(agent_id=i*3, profile_id=i*3, selected_rank=i, device_id=str(-150*i)) for i in range(1,31)]
    assert cohort.resident_ids(rows[::-1]) == tuple(range(3,91,3))
    for patch in ({"agent_id": 3}, {"profile_id": 5}, {"selected_rank": 3}, {"device_id": "-150"}):
        broken = [dict(row) for row in rows]
        broken[1].update(patch)
        with pytest.raises(ValueError):
            cohort.resident_ids(broken)


def test_user_audit_matches_reference_behavior_and_runtime_starting_scores():
    from proto.state_schema import build_initial_proto_status
    from proto.experience_memory import build_initial_task_domain_memory
    from proto.task_assignment import TASK_LIBRARY
    from scripts.talkingdata_cohort_profiles import _device_table

    profiles = json.loads(cohort.PROFILES_27.read_bytes())
    audit = read_rows(cohort.AUDIT_27)
    assert len(profiles) == len(audit) == 27
    for p, row in zip(profiles, audit, strict=True):
        values = {k: p[k] for k in ("digital_experience", "vision_limit", "past_fraud_experience")}
        status = build_initial_proto_status(**values, persona=p["persona"])
        assert status["personality"] == row["合成人格"]
        for key, field in (("helplessness_score", "初始无助感"), ("trust_in_apps", "初始信任"),
                           ("avoidance_tendency", "初始回避")):
            assert status[key] == pytest.approx(float(row[field]))
        actual = build_initial_task_domain_memory(**values)
        base = float(row["自我效能基础值"])
        for task in TASK_LIBRARY:
            expected = max(15, min(85, base - 12*(float(task["difficulty"])-0.5)))
            assert actual[task["task_family"]]["task_self_efficacy"] == pytest.approx(expected)
    if not cohort.DATA_27.is_dir():
        pytest.skip("Local TalkingData pack required for the reference cross-check")
    inputs = cohort.resolve_inputs(27)
    source = HourlyBundleReplaySource(bundle_path=str(inputs.reference), device_mapping_path=str(inputs.devices),
                                      replay_days=(1,2,3))
    bindings = cohort.validate_bindings(source, inputs.profiles, 27)
    assert len(bindings) == len({item["device_id"] for item in bindings}) == 27
    behavior = json.loads((cohort.DATA_27 / "talkingdata_elderly_27_behavior_profiles.json").read_bytes())
    for device, row, binding in zip(behavior["devices"], audit, bindings, strict=True):
        assert binding["device_id"] == device["device_id"]
        assert str(device["total"]["active_hours"]) == row["三天活动小时"]
        actual = [t.strip() for t in _device_table([device])[-2].strip("|").split("|")]
        expected = [row[key] for key in ("每日活动小时", "昼夜活动小时", "原始事件及明细覆盖缺口小时",
                                          "每小时暴露与总数", "日志强度峰值钟点", "最高原标签",
                                          "最高可识别类别", "任务相关六类占比")]
        assert actual[2:] == expected
