import json

import pytest

from audit_final_feedback import inspect_hour


def test_real_hour_schemas_checked_without_imputing_failed_plan():
    state = {"helplessness_score": 51, "trust_in_apps": 36, "avoidance_tendency": 62}
    packet = {
        "inputs": {
            "pre_hour_psychology": {
                "helplessness": 51,
                "trust_in_apps": 36,
                "avoidance_tendency": 62,
            }
        }
    }
    need = dict(
        module="app_needs",
        kind="request",
        phase="initial",
        messages=[{"role": "user", "content": json.dumps(packet)}],
    )
    plan = {**need, "module": "app_plan"}
    route = dict(kind="hourly_intention", technical_failure=True)
    assert inspect_hour([need, route], state)[0] == ["app_needs/inputs_only"]
    route["technical_failure"] = False
    with pytest.raises(ValueError, match="lacks a Plan"):
        inspect_hour([need, route], state)
    with pytest.raises(ValueError, match="duplicate first request"):
        inspect_hour([need, plan, plan, route], state)
    with pytest.raises(ValueError, match="diverged"):
        inspect_hour([need, plan, route], {**state, "helplessness_score": 50})


def test_ordinary_phone_observation_rejects_an_extra_psychology_field():
    state = {"helplessness_score": 51, "trust_in_apps": 36, "avoidance_tendency": 62}
    profile = {"age": 67}
    habit = {
        "same_hour_active": {"seen": 3, "active": 3},
        "same_hour_context_counts": {"communication_social_context": 3},
        "overall_context_counts": {"communication_social_context": 9},
    }
    inputs = {
        "pre_hour_psychology": {
            "helplessness": 51,
            "trust_in_apps": 36,
            "avoidance_tendency": 62,
        },
        "stable_profile": profile,
        "hour": 11,
        "recent_simulated_bundles": [],
        "day1_3_habit": habit,
    }

    def request(module, packet):
        return {
            "kind": "request",
            "module": module,
            "phase": "initial",
            "messages": [{"role": "user", "content": json.dumps(packet)}],
        }

    primary = [
        request("app_needs", {"inputs": inputs}),
        request("app_plan", {"inputs": inputs}),
        {"kind": "hourly_intention", "technical_failure": False},
    ]
    ordinary = {
        "schema_version": "ordinary_activity_after_task_v1",
        "channels": ["communication_social_context"],
        "observation": {
            "hour": 11,
            "profile": profile,
            "recent_simulated_activity": [],
            **habit,
        },
    }
    assert (
        len(
            inspect_hour([*primary, request("task_phone_activity", ordinary)], state)[0]
        )
        == 3
    )
    ordinary["observation"]["helplessness"] = 51
    with pytest.raises(ValueError, match="beyond the permitted observation"):
        inspect_hour([*primary, request("task_phone_activity", ordinary)], state)
