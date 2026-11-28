from __future__ import annotations

import pytest

from config_runtime import (
    DEFAULT_APP_ENTRY_REPLAY_BUNDLE_PATH,
    DEFAULT_APP_ENTRY_REPLAY_DEVICE_PATH,
    DEFAULT_TASK_OCCURRENCE_PRIOR_PATH,
    load_runtime_config,
)

from proto.runtime import (
    assign_task_with_entry_decision,
    assign_task_if_missing,
    build_stage_transition_updates,
    build_task_surface_updates,
    scheduled_login_for_day,
)
from proto.task_assignment import TASK_LIBRARY, select_task_for_agent
from world_runner import _build_config_payload

TASK_WINDOW_MORNING = 9 * 60 * 60
TASK_WINDOW_AFTERNOON = 14 * 60 * 60
NON_WINDOW_TICK = 8 * 60 * 60


def test_scheduled_login_offers_one_task_per_target_day_at_first_free_hour():
    last_day = -1
    issued = []
    for day in range(7):
        for hour in range(24):
            pending = issued[0] if day == 4 and hour == 9 else None
            task = scheduled_login_for_day(
                hour=9, agent_id=1, day=day, tick_seconds=hour * 3600 + 1,
                env={}, existing_task=pending, last_scheduled_day=last_day,
            )
            if task is not None:
                assert task.task_family == "account_login_verification"
                assert task.task_id.startswith("scheduled_login_")
                assert (day, hour) == [(3, 9), (4, 10)][len(issued)]
                issued.append(task)
                last_day = day
    assert len({t.task_id for t in issued}) == 2


def test_scheduled_login_is_opt_in_and_only_uses_rollout(monkeypatch):
    monkeypatch.delenv("PROTO_SCHEDULED_LOGIN_HOUR", raising=False)
    assert load_runtime_config().proto_scheduled_login_hour is None
    monkeypatch.setenv("PROTO_SCHEDULED_LOGIN_HOUR", "9")
    monkeypatch.setenv("PROTO_TASK_ENTRY_MODE", "fixed_assignment")
    with pytest.raises(ValueError, match="scheduled logins require"):
        load_runtime_config()
    monkeypatch.setenv("PROTO_TASK_ENTRY_MODE", "app_context_replay_then_llm_rollout")
    monkeypatch.setenv("STAGE_MODE", "single")
    assert load_runtime_config().proto_scheduled_login_hour == 9


def test_scheduled_login_location_changes_only_the_residents_information():
    from proto.hourly_intention import IntentionLedger
    from proto.runtime import SCHEDULED_LOGIN_SCENARIOS

    args = dict(hour=9, agent_id=1, day=3, tick_seconds=9 * 3600 + 1, env={}, existing_task=None, last_scheduled_day=-1)
    original = scheduled_login_for_day(**args)
    assert "visible_description" not in original.to_dict()
    assert scheduled_login_for_day(**args, scenario="original").to_dict() == original.to_dict()
    for scenario in ("location_known", "location_unknown"):
        task = scheduled_login_for_day(**args, scenario=scenario)
        description = SCHEDULED_LOGIN_SCENARIOS[scenario]
        assert task.to_dict() == {**original.to_dict(), "visible_description": description}
        ledger = IntentionLedger()
        ledger.publish(task, source="scheduled_login", sim_hour=81)
        offer, = ledger.visible(81)
        assert offer["visible_description"] == description
        assert offer["known_deadline_sim_hour"] is None
        admitted = ledger.apply({"kind": "engage_goal", "opportunity_id": offer["opportunity_id"]}, sim_hour=81)
        assert admitted.to_dict() == task.to_dict()
        assert ledger.goal["visible_description"] == description
    assert SCHEDULED_LOGIN_SCENARIOS["location_known"].replace("已经知道", "还不知道") == SCHEDULED_LOGIN_SCENARIOS["location_unknown"]
    with pytest.raises(ValueError, match="scenario"):
        scheduled_login_for_day(**args, scenario="typo")


def test_scheduled_login_location_configuration(monkeypatch):
    monkeypatch.setenv("STAGE_MODE", "single")
    monkeypatch.delenv("PROTO_SCHEDULED_LOGIN_HOUR", raising=False)
    monkeypatch.delenv("PROTO_SCHEDULED_LOGIN_SCENARIO", raising=False)
    assert load_runtime_config().proto_scheduled_login_scenario == "original"
    monkeypatch.setenv("PROTO_SCHEDULED_LOGIN_SCENARIO", "location_known")
    with pytest.raises(ValueError, match="PROTO_SCHEDULED_LOGIN_HOUR"):
        load_runtime_config()
    monkeypatch.setenv("PROTO_TASK_ENTRY_MODE", "app_context_replay_then_llm_rollout")
    monkeypatch.setenv("PROTO_SCHEDULED_LOGIN_HOUR", "9")
    assert load_runtime_config().proto_scheduled_login_scenario == "location_known"
    monkeypatch.setenv("PROTO_SCHEDULED_LOGIN_SCENARIO", "typo")
    with pytest.raises(ValueError, match="PROTO_SCHEDULED_LOGIN_SCENARIO"):
        load_runtime_config()


def test_matched_login_difficulty_changes_only_on_exposure_days():
    env = {"friction_level": 1, "malicious_friction_level": 1, "accessibility_level": 1}
    for day in range(7):
        args = dict(hour=9, agent_id=2, day=day, tick_seconds=9 * 3600 + 1, env=env,
                    existing_task=None, last_scheduled_day=-1)
        standard = scheduled_login_for_day(**args, difficulty_arm="standard")
        elevated = scheduled_login_for_day(**args, difficulty_arm="elevated")
        if day < 3:
            assert standard is elevated is None
            continue
        assert standard is not None and elevated is not None
        assert standard.difficulty == pytest.approx(0.69)
        expected_difficulty = standard.difficulty + (0.20 if day < 6 else 0.0)
        assert elevated.difficulty == pytest.approx(expected_difficulty)
        assert elevated.to_dict() == {**standard.to_dict(), "difficulty": elevated.difficulty}
        assert scheduled_login_for_day(**{**args, "existing_task": standard}, difficulty_arm="elevated") is None
        assert scheduled_login_for_day(**{**args, "last_scheduled_day": day}, difficulty_arm="elevated") is None
    capped = scheduled_login_for_day(
        **{**args, "day": 3, "env": {"friction_level": 3, "malicious_friction_level": 3}},
        difficulty_arm="elevated",
    )
    assert capped is not None and capped.difficulty == 1.0


def test_login_difficulty_arm_requires_a_matched_schedule(monkeypatch):
    monkeypatch.setenv("PROTO_TASK_ENTRY_MODE", "app_context_replay_then_llm_rollout")
    monkeypatch.setenv("STAGE_MODE", "single")
    monkeypatch.setenv("PROTO_LOGIN_DIFFICULTY_ARM", "standard")
    monkeypatch.delenv("PROTO_SCHEDULED_LOGIN_HOUR", raising=False)
    with pytest.raises(ValueError, match="PROTO_SCHEDULED_LOGIN_HOUR=9"):
        load_runtime_config()
    monkeypatch.setenv("PROTO_SCHEDULED_LOGIN_HOUR", "9")
    assert load_runtime_config().proto_login_difficulty_arm == "standard"
    monkeypatch.setenv("PROTO_LOGIN_DIFFICULTY_ARM", "unsupported")
    with pytest.raises(ValueError, match="standard or elevated"):
        load_runtime_config()


def test_assign_task_if_missing_seeds_task_and_updates(monkeypatch) -> None:
    monkeypatch.setenv("PARALLEL_PAIR_SEED", "101")
    env = {
        "friction_level": 1,
        "malicious_friction_level": 1,
        "complexity_level": 1,
        "risk_level": 1,
        "assist_level": 1,
        "accessibility_level": 1,
        "human_support_level": 1,
    }
    task, updates, seeded = assign_task_if_missing(
        existing_task=None,
        agent_id=7,
        day=1,
        tick_seconds=float(TASK_WINDOW_MORNING),
        env=env,
    )
    assert seeded is True
    assert task is not None
    assert updates["digital_todo_pending"] == 1
    assert updates["digital_task_hint"] == task.task_family
    assert updates["digital_todo_active_task_id"] == task.task_id
    assert updates["proto_assigned_task_json"]


def test_assign_task_if_missing_returns_none_outside_window(monkeypatch) -> None:
    monkeypatch.setenv("PARALLEL_PAIR_SEED", "101")
    task, updates, seeded = assign_task_if_missing(
        existing_task=None,
        agent_id=7,
        day=1,
        tick_seconds=float(NON_WINDOW_TICK),
        env={},
    )
    assert task is None
    assert updates == {}
    assert seeded is False


def test_assign_task_with_mobile_noop_does_not_write_task_surface(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("PARALLEL_PAIR_SEED", "101")
    calibration = tmp_path / "reference_calibration.json"
    calibration.write_text(
        '{"global_prior":{"p_mobile_intention":{"browse_entertainment":1.0}},'
        '"uses_validation_data":false}',
        encoding="utf-8",
    )
    task, updates, seeded, decision = assign_task_with_entry_decision(
        existing_task=None,
        agent_id=7,
        day=1,
        tick_seconds=float(NON_WINDOW_TICK),
        env={},
        entry_mode="mobile_intention_rule",
        calibration_path=str(calibration),
    )
    assert task is None
    assert updates == {}
    assert seeded is False
    assert decision is not None
    assert decision.entry_status == "browse_context_only"
    assert decision.audit["is_avoidance"] is False


def test_assign_task_with_mobile_mapped_task_writes_surface(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("PARALLEL_PAIR_SEED", "101")
    calibration = tmp_path / "reference_calibration.json"
    calibration.write_text(
        '{"global_prior":{"p_mobile_intention":{"use_payment_or_finance":1.0}},'
        '"uses_validation_data":false}',
        encoding="utf-8",
    )
    task, updates, seeded, decision = assign_task_with_entry_decision(
        existing_task=None,
        agent_id=7,
        day=1,
        tick_seconds=float(NON_WINDOW_TICK),
        env={"risk_level": 2, "malicious_friction_level": 2},
        entry_mode="mobile_intention_rule",
        calibration_path=str(calibration),
    )
    assert seeded is True
    assert task is not None
    assert decision is not None
    assert decision.entry_status == "entered_mapped_digital_task"
    assert updates["proto_assigned_task_json"]
    assert updates["digital_todo_pending"] == 1
    assert updates["digital_task_hint"] == "payment_risk_confirmation"


def test_assign_task_with_app_context_uses_context_paths(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("PARALLEL_PAIR_SEED", "101")
    context_prior = tmp_path / "app_context_reference.json"
    mapping = tmp_path / "task_opportunity.json"
    context_prior.write_text(
        '{"global_prior":{"p_app_context":{"public_service_context":1.0}},'
        '"uses_validation_data":false}',
        encoding="utf-8",
    )
    mapping.write_text(
        '{"uses_validation_data":false,'
        '"task_opportunity_by_context":{'
        '"public_service_context":{"service_application_submission":1.0}}}',
        encoding="utf-8",
    )
    task, updates, seeded, decision = assign_task_with_entry_decision(
        existing_task=None,
        agent_id=7,
        day=1,
        tick_seconds=float(NON_WINDOW_TICK),
        env={"friction_level": 2, "complexity_level": 2},
        entry_mode="app_context_rule",
        app_context_prior_path=str(context_prior),
        task_opportunity_mapping_path=str(mapping),
    )
    assert seeded is True
    assert task is not None
    assert decision is not None
    assert decision.selected_app_context == "public_service_context"
    assert task.task_family == "service_application_submission"
    assert updates["digital_task_hint"] == "service_application_submission"


def test_assign_task_if_missing_keeps_existing_task_and_skips_new_window(monkeypatch) -> None:
    monkeypatch.setenv("PARALLEL_PAIR_SEED", "101")
    env = {
        "friction_level": 2,
        "malicious_friction_level": 2,
        "complexity_level": 2,
        "risk_level": 2,
        "assist_level": 1,
        "accessibility_level": 1,
        "human_support_level": 1,
    }
    existing = select_task_for_agent(
        agent_id=3,
        day=0,
        tick_seconds=float(TASK_WINDOW_MORNING),
        env=env,
    )
    assert existing is not None
    task, updates, seeded = assign_task_if_missing(
        existing_task=existing,
        agent_id=3,
        day=0,
        tick_seconds=float(TASK_WINDOW_AFTERNOON),
        env=env,
    )
    assert seeded is False
    assert task == existing
    assert updates == {}


def test_build_task_surface_updates_matches_task_identity(monkeypatch) -> None:
    monkeypatch.setenv("PARALLEL_PAIR_SEED", "101")
    env = {
        "friction_level": 0,
        "malicious_friction_level": 0,
        "complexity_level": 0,
        "risk_level": 1,
        "assist_level": 3,
        "accessibility_level": 3,
        "human_support_level": 3,
    }
    task = select_task_for_agent(
        agent_id=5,
        day=2,
        tick_seconds=float(TASK_WINDOW_AFTERNOON),
        env=env,
    )
    assert task is not None
    updates = build_task_surface_updates(
        task=task,
        day=2,
        tick_seconds=float(TASK_WINDOW_AFTERNOON),
    )
    assert updates["digital_task_hint"] == task.task_family
    assert updates["digital_task_hint_need"] == task.need_type
    assert updates["digital_todo_active_day"] == 2
    assert updates["digital_todo_active_t"] == float(TASK_WINDOW_AFTERNOON)


def test_task_rotation_can_cover_all_six_task_families(monkeypatch) -> None:
    monkeypatch.setenv("PARALLEL_PAIR_SEED", "101")
    env = {
        "friction_level": 1,
        "malicious_friction_level": 1,
        "complexity_level": 1,
        "risk_level": 1,
        "assist_level": 1,
        "accessibility_level": 1,
        "human_support_level": 1,
    }
    seen = set()
    for day in range(6):
        for tick_seconds in (TASK_WINDOW_MORNING, TASK_WINDOW_AFTERNOON):
            task = select_task_for_agent(
                agent_id=2,
                day=day,
                tick_seconds=float(tick_seconds),
                env=env,
            )
            assert task is not None
            seen.add(task.task_family)
    assert seen == {str(template["task_family"]) for template in TASK_LIBRARY}


def test_build_stage_transition_updates_resets_stage_scoped_state() -> None:
    updates, changed = build_stage_transition_updates(
        current_stage_key="shock",
        previous_stage_key="steady",
        helplessness=62.5,
    )
    assert changed is True
    assert updates["proto_active_stage_key"] == "shock"
    assert updates["event_log"] == []
    assert updates["proto_stage_attempt_rows_json"] == "[]"
    assert updates["proto_stage_start_helplessness"] == 62.5
    assert updates["proto_stage_daily_reflection_count"] == 0
    assert "proto_bayesian_control_memory" not in updates
    assert "proto_bayesian_policy_memory" not in updates


def test_build_stage_transition_updates_noops_when_stage_is_unchanged() -> None:
    updates, changed = build_stage_transition_updates(
        current_stage_key="recovery",
        previous_stage_key="recovery",
        helplessness=48.0,
    )
    assert changed is False
    assert updates == {}


def test_build_stage_transition_updates_noops_for_blank_stage() -> None:
    updates, changed = build_stage_transition_updates(
        current_stage_key="",
        previous_stage_key="steady",
        helplessness=35.0,
    )
    assert changed is False
    assert updates == {}


def test_load_runtime_config_exposes_scope_spillover_defaults_and_overrides(
    monkeypatch,
) -> None:
    monkeypatch.setenv("PROTO_SCOPE_SPILLOVER_BETA", "1.4")
    monkeypatch.setenv("PROTO_SCOPE_SPILLOVER_THRESHOLD", "0.22")
    monkeypatch.setenv("PROTO_SCOPE_SPILLOVER_SIGMA", "0.55")
    config = load_runtime_config()
    assert config.proto_scope_spillover_beta == 1.4
    assert config.proto_scope_spillover_threshold == 0.22
    assert config.proto_scope_spillover_sigma == 0.55


def test_load_runtime_config_exposes_llm_module_timeout_defaults(monkeypatch) -> None:
    for key in (
        "PROTO_LLM_PSYCHOLOGY_TIMEOUT",
        "PROTO_LLM_PSYCHOLOGY_RETRIES",
        "PROTO_LLM_UNCONTROLLABILITY_TIMEOUT",
        "PROTO_LLM_UNCONTROLLABILITY_RETRIES",
    ):
        monkeypatch.delenv(key, raising=False)

    config = load_runtime_config()

    assert config.proto_llm_psychology_timeout == 45
    assert config.proto_llm_psychology_retries == 3
    assert config.proto_llm_uncontrollability_timeout == 45
    assert config.proto_llm_uncontrollability_retries == 3


def test_load_runtime_config_exposes_helplessness_update_default(monkeypatch) -> None:
    monkeypatch.delenv("PROTO_HELPLESSNESS_UPDATE_MODE", raising=False)
    monkeypatch.delenv("PROTO_SUPPORT_ECOLOGY_MODE", raising=False)

    config = load_runtime_config()

    assert config.proto_helplessness_update_mode == "rule_v1"
    assert config.proto_support_ecology_mode == "family_helper_llm"


def test_load_runtime_config_accepts_theory_update_v2(monkeypatch) -> None:
    monkeypatch.setenv("PROTO_HELPLESSNESS_UPDATE_MODE", "theory_update_v2")

    config = load_runtime_config()

    assert config.proto_helplessness_update_mode == "theory_update_v2"


def test_load_runtime_config_exposes_h_update_calibration_defaults(
    monkeypatch,
) -> None:
    for key in (
        "PROTO_H_UPDATE_CALIBRATION_MODE",
        "PROTO_H_UPDATE_NEGATIVE_SCALE",
        "PROTO_H_UPDATE_DAMPING_STRENGTH",
        "PROTO_H_UPDATE_DAMPING_POWER",
        "PROTO_H_UPDATE_DAMPING_FLOOR",
        "PROTO_H_UPDATE_DAILY_HARM_CAP",
    ):
        monkeypatch.delenv(key, raising=False)

    config = load_runtime_config()

    assert config.proto_h_update_calibration_mode == "original_v2"
    assert config.proto_h_update_negative_scale == 0.60
    assert config.proto_h_update_damping_strength == 0.80
    assert config.proto_h_update_damping_power == 1.25
    assert config.proto_h_update_damping_floor == 0.20
    assert config.proto_h_update_daily_harm_cap == 5.0


def test_load_runtime_config_validates_h_update_calibration_mode(
    monkeypatch,
) -> None:
    monkeypatch.setenv("PROTO_H_UPDATE_CALIBRATION_MODE", "scaled_nonlinear")
    config = load_runtime_config()
    assert config.proto_h_update_calibration_mode == "scaled_nonlinear"

    monkeypatch.setenv("PROTO_H_UPDATE_CALIBRATION_MODE", "scaled_nonlinear_daily_cap")
    config = load_runtime_config()
    assert config.proto_h_update_calibration_mode == "scaled_nonlinear_daily_cap"

    monkeypatch.setenv("PROTO_H_UPDATE_CALIBRATION_MODE", "magic_budget")
    with pytest.raises(ValueError, match="PROTO_H_UPDATE_CALIBRATION_MODE"):
        load_runtime_config()


def test_load_runtime_config_clamps_h_update_numeric_parameters(
    monkeypatch,
) -> None:
    monkeypatch.setenv("PROTO_H_UPDATE_NEGATIVE_SCALE", "-1")
    monkeypatch.setenv("PROTO_H_UPDATE_DAMPING_STRENGTH", "-2")
    monkeypatch.setenv("PROTO_H_UPDATE_DAMPING_POWER", "0")
    monkeypatch.setenv("PROTO_H_UPDATE_DAMPING_FLOOR", "3")
    monkeypatch.setenv("PROTO_H_UPDATE_DAILY_HARM_CAP", "-5")

    config = load_runtime_config()

    assert config.proto_h_update_negative_scale == 0.0
    assert config.proto_h_update_damping_strength == 0.0
    assert config.proto_h_update_damping_power == 0.01
    assert config.proto_h_update_damping_floor == 1.0
    assert config.proto_h_update_daily_harm_cap == 0.0


def test_load_runtime_config_rejects_invalid_helplessness_update_mode(
    monkeypatch,
) -> None:
    monkeypatch.setenv("PROTO_HELPLESSNESS_UPDATE_MODE", "full_llm_delta")

    with pytest.raises(ValueError):
        load_runtime_config()


def test_load_runtime_config_accepts_support_ecology_off(monkeypatch) -> None:
    monkeypatch.setenv("PROTO_SUPPORT_ECOLOGY_MODE", "off")

    config = load_runtime_config()

    assert config.proto_support_ecology_mode == "off"


def test_load_runtime_config_rejects_invalid_support_ecology_mode(monkeypatch) -> None:
    monkeypatch.setenv("PROTO_SUPPORT_ECOLOGY_MODE", "random_helper")

    with pytest.raises(ValueError, match="PROTO_SUPPORT_ECOLOGY_MODE"):
        load_runtime_config()


def test_load_runtime_config_exposes_bayesian_control_defaults(monkeypatch) -> None:
    monkeypatch.delenv("PROTO_BAYESIAN_CONTROL_AUDIT_ENABLED", raising=False)
    monkeypatch.delenv("PROTO_BAYESIAN_CONTROL_RHO", raising=False)
    monkeypatch.delenv("PROTO_BAYESIAN_CONTROL_WEIGHT", raising=False)

    config = load_runtime_config()

    assert config.proto_bayesian_control_audit_enabled is True
    assert config.proto_bayesian_control_rho == 0.98
    assert config.proto_bayesian_control_weight == 1.0


def test_load_runtime_config_bayesian_control_overrides_and_clamps(
    monkeypatch,
) -> None:
    monkeypatch.setenv("PROTO_BAYESIAN_CONTROL_AUDIT_ENABLED", "0")
    monkeypatch.setenv("PROTO_BAYESIAN_CONTROL_RHO", "1.7")
    monkeypatch.setenv("PROTO_BAYESIAN_CONTROL_WEIGHT", "-4")

    config = load_runtime_config()

    assert config.proto_bayesian_control_audit_enabled is False
    assert config.proto_bayesian_control_rho == 1.0
    assert config.proto_bayesian_control_weight == 0.0


def test_load_runtime_config_exposes_bayesian_policy_lite_defaults(
    monkeypatch,
) -> None:
    monkeypatch.delenv("PROTO_BAYESIAN_POLICY_LITE_MODE", raising=False)
    monkeypatch.delenv("PROTO_BAYESIAN_POLICY_LITE_TAU", raising=False)
    monkeypatch.delenv("PROTO_BAYESIAN_POLICY_LITE_CONFIDENCE_K", raising=False)
    monkeypatch.delenv("PROTO_BAYESIAN_POLICY_LITE_RHO", raising=False)
    monkeypatch.delenv("PROTO_BAYESIAN_POLICY_LITE_WEIGHT", raising=False)
    monkeypatch.delenv("PROTO_BAYESIAN_POLICY_LITE_UTILITY_PROFILE", raising=False)
    monkeypatch.delenv("PROTO_BAYESIAN_POLICY_LITE_GATE_THRESHOLD", raising=False)
    monkeypatch.delenv("PROTO_BAYESIAN_POLICY_LITE_ENTROPY_THRESHOLD", raising=False)
    monkeypatch.delenv("PROTO_BAYESIAN_POLICY_LITE_MAX_DELTA", raising=False)
    monkeypatch.delenv("PROTO_BAYESIAN_POLICY_LITE_PROB_FLOOR", raising=False)
    monkeypatch.delenv("PROTO_BAYESIAN_POLICY_LITE_REFERENCE_MODE", raising=False)
    monkeypatch.delenv("PROTO_BAYESIAN_POLICY_LITE_LAMBDA_LLM", raising=False)
    monkeypatch.delenv("PROTO_BAYESIAN_POLICY_LITE_MIN_LLM_CONFIDENCE", raising=False)

    config = load_runtime_config()

    assert config.proto_bayesian_policy_lite_mode == "off"
    assert config.proto_bayesian_policy_lite_tau == 1.0
    assert config.proto_bayesian_policy_lite_confidence_k == 4
    assert config.proto_bayesian_policy_lite_rho == 1.0
    assert config.proto_bayesian_policy_lite_weight == 1.0
    assert config.proto_bayesian_policy_lite_utility_profile == "shadow_v1"
    assert config.proto_bayesian_policy_lite_gate_threshold == 0.50
    assert config.proto_bayesian_policy_lite_entropy_threshold == 0.85
    assert config.proto_bayesian_policy_lite_max_delta == 0.05
    assert config.proto_bayesian_policy_lite_prob_floor == 0.05
    assert config.proto_bayesian_policy_lite_reference_mode == "hybrid_ref"
    assert config.proto_bayesian_policy_lite_lambda_llm == 0.25
    assert config.proto_bayesian_policy_lite_min_llm_confidence == 0.50


def test_load_runtime_config_exposes_mobile_entry_defaults(monkeypatch) -> None:
    for key in (
        "PROTO_TASK_ENTRY_MODE",
        "PROTO_APP_ENTRY_REPLAY_BUNDLE_PATH",
        "PROTO_APP_ENTRY_REPLAY_DEVICE_PATH",
        "PROTO_APP_ENTRY_REPLAY_DAYS",
        "PROTO_MOBILE_INTENTION_CALIBRATION_PATH",
        "PROTO_MOBILE_INTENTION_MAPPING_PATH",
        "PROTO_MOBILE_INTENTION_CONFIDENCE_THRESHOLD",
        "PROTO_MOBILE_INTENTION_EVAL_INTERVAL_MINUTES",
        "PROTO_MOBILE_INTENTION_WORLD_NEUTRAL",
        "PROTO_MOBILE_INTENTION_LLM_PROMPT_VERSION",
        "PROTO_MOBILE_INTENTION_LLM_MIN_CONFIDENCE",
        "PROTO_MOBILE_INTENTION_RERANK_TOP_K",
        "PROTO_MOBILE_INTENTION_RERANK_JSON_ATTEMPTS",
        "PROTO_MOBILE_INTENTION_RERANK_LOW_CONFIDENCE_POLICY",
        "PROTO_MOBILE_INTENTION_RERANK_SCHEDULE_PATH",
        "PROTO_MOBILE_INTENTION_RERANK_RUN_ID",
        "PROTO_APP_CONTEXT_PRIOR_PATH",
        "PROTO_TASK_OPPORTUNITY_MAPPING_PATH",
        "PROTO_TASK_OCCURRENCE_GATE_ENABLED",
        "PROTO_TASK_OCCURRENCE_PRIOR_PATH",
        "PROTO_TASK_OCCURRENCE_GATE_MULTIPLIER",
        "PROTO_OUTCOME_MODEL_MODE",
        "PROTO_OUTCOME_TRAJECTORY_PROMPT_VERSION",
        "PROTO_OUTCOME_TRAJECTORY_TAXONOMY_VERSION",
        "PROTO_OUTCOME_TRAJECTORY_ALPHA",
        "PROTO_OUTCOME_TRAJECTORY_MAX_OUTCOME_SHIFT",
        "PROTO_OUTCOME_TRAJECTORY_MAX_TVD",
        "PROTO_OUTCOME_TRAJECTORY_MIN_CONFIDENCE",
        "PROTO_OUTCOME_TRAJECTORY_STRICT_SCHEMA",
        "PROTO_OUTCOME_TRAJECTORY_JSON_ATTEMPTS",
        "PROTO_OUTCOME_TRAJECTORY_INVALID_POLICY",
    ):
        monkeypatch.delenv(key, raising=False)

    config = load_runtime_config()

    assert config.proto_task_entry_mode == "app_context_replay_bundle"
    assert config.proto_app_entry_replay_bundle_path == (
        DEFAULT_APP_ENTRY_REPLAY_BUNDLE_PATH
    )
    assert config.proto_app_entry_replay_device_path == (
        DEFAULT_APP_ENTRY_REPLAY_DEVICE_PATH
    )
    assert config.proto_app_entry_replay_days == (1, 2, 3)
    assert config.proto_mobile_intention_calibration_path == ""
    assert config.proto_mobile_intention_mapping_path == ""
    assert config.proto_mobile_intention_confidence_threshold == 0.70
    assert config.proto_mobile_intention_eval_interval_minutes == 60
    assert config.proto_mobile_intention_world_neutral is True
    assert config.proto_mobile_intention_llm_prompt_version == "mobile_intention_shadow_v1"
    assert config.proto_mobile_intention_llm_min_confidence == 0.70
    assert config.proto_mobile_intention_rerank_top_k == 5
    assert config.proto_mobile_intention_rerank_json_attempts == 5
    assert config.proto_mobile_intention_rerank_low_confidence_policy == "fail_run"
    assert config.proto_mobile_intention_rerank_schedule_path == ""
    assert config.proto_mobile_intention_rerank_run_id == ""
    assert config.proto_app_context_prior_path == ""
    assert config.proto_task_opportunity_mapping_path == ""
    assert config.proto_task_occurrence_gate_enabled is True
    assert config.proto_task_occurrence_prior_path == DEFAULT_TASK_OCCURRENCE_PRIOR_PATH
    assert config.proto_task_occurrence_gate_multiplier == 1.0
    assert config.proto_outcome_model_mode == "rule_v1"
    assert config.proto_outcome_trajectory_prompt_version == "trajectory_v1"
    assert config.proto_outcome_trajectory_taxonomy_version == "friction_taxonomy_v1"
    assert config.proto_outcome_trajectory_alpha == 0.10
    assert config.proto_outcome_trajectory_max_outcome_shift == 0.08
    assert config.proto_outcome_trajectory_max_tvd == 0.10
    assert config.proto_outcome_trajectory_min_confidence == 0.65
    assert config.proto_outcome_trajectory_strict_schema is True
    assert config.proto_outcome_trajectory_json_attempts == 5
    assert config.proto_outcome_trajectory_invalid_policy == "fail_run"


def test_load_runtime_config_validates_outcome_modes(monkeypatch) -> None:
    monkeypatch.setenv("PROTO_OUTCOME_MODEL_MODE", "not_real")
    with pytest.raises(ValueError, match="PROTO_OUTCOME_MODEL_MODE"):
        load_runtime_config()

    monkeypatch.setenv("PROTO_OUTCOME_MODEL_MODE", "trajectory_shadow")
    monkeypatch.setenv("PROTO_LLM_PSYCHOLOGY_MODE", "off")
    with pytest.raises(ValueError, match="hybrid"):
        load_runtime_config()

    monkeypatch.setenv("PROTO_LLM_PSYCHOLOGY_MODE", "hybrid")
    monkeypatch.setenv("PROTO_OUTCOME_TRAJECTORY_INVALID_POLICY", "rule_only")
    with pytest.raises(ValueError, match="INVALID_POLICY"):
        load_runtime_config()

    monkeypatch.setenv(
        "PROTO_OUTCOME_TRAJECTORY_INVALID_POLICY",
        "rule_fallback_with_audit",
    )
    config = load_runtime_config()
    assert (
        config.proto_outcome_trajectory_invalid_policy
        == "rule_fallback_with_audit"
    )

    monkeypatch.setenv("PROTO_OUTCOME_TRAJECTORY_INVALID_POLICY", "fail_run")
    monkeypatch.setenv("PROTO_OUTCOME_TRAJECTORY_JSON_ATTEMPTS", "9")
    config = load_runtime_config()
    assert config.proto_outcome_model_mode == "trajectory_shadow"
    assert config.proto_outcome_trajectory_json_attempts == 5


def test_load_runtime_config_mobile_rerank_low_confidence_policy(monkeypatch) -> None:
    monkeypatch.setenv("PROTO_TASK_ENTRY_MODE", "mobile_intention_llm_rerank_online_mc")
    monkeypatch.setenv(
        "PROTO_MOBILE_INTENTION_RERANK_LOW_CONFIDENCE_POLICY",
        "invent_result",
    )
    with pytest.raises(ValueError, match="LOW_CONFIDENCE_POLICY"):
        load_runtime_config()

    monkeypatch.setenv(
        "PROTO_MOBILE_INTENTION_RERANK_LOW_CONFIDENCE_POLICY",
        "accept_with_audit",
    )
    monkeypatch.setenv("PROTO_MOBILE_INTENTION_RERANK_JSON_ATTEMPTS", "9")
    config = load_runtime_config()
    assert config.proto_task_entry_mode == "mobile_intention_llm_rerank_online_mc"
    assert (
        config.proto_mobile_intention_rerank_low_confidence_policy
        == "accept_with_audit"
    )
    assert config.proto_mobile_intention_rerank_json_attempts == 5


def test_load_runtime_config_accepts_app_context_entry_mode(monkeypatch) -> None:
    monkeypatch.setenv("PROTO_TASK_ENTRY_MODE", "app_context_llm_rerank_online_mc")
    monkeypatch.setenv(
        "PROTO_APP_CONTEXT_PRIOR_PATH",
        "/tmp/app_context_prior_by_bucket_hour_reference.json",
    )
    monkeypatch.setenv(
        "PROTO_TASK_OPPORTUNITY_MAPPING_PATH",
        "/tmp/task_opportunity_prior_by_context.json",
    )

    config = load_runtime_config()

    assert config.proto_task_entry_mode == "app_context_llm_rerank_online_mc"
    assert (
        config.proto_app_context_prior_path
        == "/tmp/app_context_prior_by_bucket_hour_reference.json"
    )
    assert (
        config.proto_task_opportunity_mapping_path
        == "/tmp/task_opportunity_prior_by_context.json"
    )
    assert config.proto_task_occurrence_gate_enabled is True
    assert config.proto_task_occurrence_prior_path == DEFAULT_TASK_OCCURRENCE_PRIOR_PATH


def test_load_runtime_config_validates_task_occurrence_gate(monkeypatch) -> None:
    monkeypatch.setenv("PROTO_TASK_OCCURRENCE_GATE_ENABLED", "true")
    monkeypatch.setenv("PROTO_TASK_OCCURRENCE_PRIOR_PATH", "")
    with pytest.raises(ValueError, match="PROTO_TASK_OCCURRENCE_PRIOR_PATH"):
        load_runtime_config()

    monkeypatch.setenv("PROTO_TASK_OCCURRENCE_GATE_ENABLED", "false")
    config = load_runtime_config()
    assert config.proto_task_occurrence_gate_enabled is False
    assert config.proto_task_occurrence_prior_path == ""

    monkeypatch.setenv("PROTO_TASK_OCCURRENCE_GATE_ENABLED", "true")
    monkeypatch.setenv(
        "PROTO_TASK_OCCURRENCE_PRIOR_PATH",
        "/tmp/task_occurrence_prior_by_context_validation.json",
    )
    with pytest.raises(ValueError, match="validation"):
        load_runtime_config()

    monkeypatch.setenv(
        "PROTO_TASK_OCCURRENCE_PRIOR_PATH",
        "/tmp/task_occurrence_prior_by_context_reference.json",
    )
    monkeypatch.setenv("PROTO_TASK_OCCURRENCE_GATE_MULTIPLIER", "-0.1")
    with pytest.raises(ValueError, match="GATE_MULTIPLIER"):
        load_runtime_config()


def test_load_runtime_config_rejects_validation_artifact_paths(monkeypatch) -> None:
    monkeypatch.setenv("PROTO_TASK_ENTRY_MODE", "mobile_intention_rule")
    monkeypatch.setenv(
        "PROTO_MOBILE_INTENTION_CALIBRATION_PATH",
        "/tmp/elder_validation_targets.json",
    )
    with pytest.raises(ValueError, match="validation"):
        load_runtime_config()

    monkeypatch.delenv("PROTO_MOBILE_INTENTION_CALIBRATION_PATH", raising=False)
    monkeypatch.setenv("PROTO_TASK_ENTRY_MODE", "app_context_rule")
    monkeypatch.setenv(
        "PROTO_APP_CONTEXT_PRIOR_PATH",
        "/tmp/app_context_prior_by_bucket_hour_validation.json",
    )
    with pytest.raises(ValueError, match="validation"):
        load_runtime_config()


def test_world_runner_fingerprint_includes_mobile_entry_env(monkeypatch) -> None:
    payload = _build_config_payload(
        {
            "PROTO_TASK_ENTRY_MODE": "mobile_intention_rule",
            "LLM_MODEL": "glm-4-flashx",
            "LLM_CONCURRENCY": "16",
            "LLM_TIMEOUT": "90",
            "PROTO_MOBILE_INTENTION_CONFIDENCE_THRESHOLD": "0.70",
            "PROTO_MOBILE_INTENTION_EVAL_INTERVAL_MINUTES": "60",
            "PROTO_MOBILE_INTENTION_RERANK_TOP_K": "5",
            "PROTO_MOBILE_INTENTION_RERANK_JSON_ATTEMPTS": "5",
            "PROTO_MOBILE_INTENTION_RERANK_LOW_CONFIDENCE_POLICY": "accept_with_audit",
            "PROTO_MOBILE_INTENTION_RERANK_RUN_ID": "run-1",
            "PROTO_MOBILE_INTENTION_RERANK_SCHEDULE_PATH": "/tmp/schedule.jsonl",
            "PROTO_TASK_OCCURRENCE_GATE_ENABLED": "true",
            "PROTO_TASK_OCCURRENCE_PRIOR_PATH": "/tmp/task_occurrence.json",
            "PROTO_TASK_OCCURRENCE_GATE_MULTIPLIER": "1.0",
            "PROTO_OUTCOME_MODEL_MODE": "trajectory_bounded_online_mc",
            "PROTO_OUTCOME_TRAJECTORY_PROMPT_VERSION": "trajectory_v1",
            "PROTO_OUTCOME_TRAJECTORY_TAXONOMY_VERSION": "friction_taxonomy_v1",
            "PROTO_OUTCOME_TRAJECTORY_ALPHA": "0.10",
            "PROTO_OUTCOME_TRAJECTORY_MAX_OUTCOME_SHIFT": "0.08",
            "PROTO_OUTCOME_TRAJECTORY_MAX_TVD": "0.10",
            "PROTO_OUTCOME_TRAJECTORY_MIN_CONFIDENCE": "0.65",
            "PROTO_OUTCOME_TRAJECTORY_STRICT_SCHEMA": "1",
            "PROTO_OUTCOME_TRAJECTORY_JSON_ATTEMPTS": "5",
            "PROTO_OUTCOME_TRAJECTORY_INVALID_POLICY": "rule_fallback_with_audit",
            "PROTO_H_UPDATE_CALIBRATION_MODE": "scaled_nonlinear",
            "PROTO_H_UPDATE_NEGATIVE_SCALE": "0.60",
            "PROTO_H_UPDATE_DAMPING_STRENGTH": "0.80",
            "PROTO_H_UPDATE_DAMPING_POWER": "1.25",
            "PROTO_H_UPDATE_DAMPING_FLOOR": "0.20",
            "PROTO_H_UPDATE_DAILY_HARM_CAP": "5.0",
        },
        ["baseline_low_friction"],
    )
    assert payload["PROTO_TASK_ENTRY_MODE"] == "mobile_intention_rule"
    assert payload["LLM_MODEL"] == "glm-4-flashx"
    assert payload["LLM_CONCURRENCY"] == "16"
    assert payload["LLM_TIMEOUT"] == "90"
    assert payload["PROTO_MOBILE_INTENTION_CONFIDENCE_THRESHOLD"] == "0.70"
    assert payload["PROTO_MOBILE_INTENTION_EVAL_INTERVAL_MINUTES"] == "60"
    assert payload["PROTO_MOBILE_INTENTION_RERANK_TOP_K"] == "5"
    assert payload["PROTO_MOBILE_INTENTION_RERANK_JSON_ATTEMPTS"] == "5"
    assert (
        payload["PROTO_MOBILE_INTENTION_RERANK_LOW_CONFIDENCE_POLICY"]
        == "accept_with_audit"
    )
    assert payload["PROTO_MOBILE_INTENTION_RERANK_RUN_ID"] == "run-1"
    assert payload["PROTO_MOBILE_INTENTION_RERANK_SCHEDULE_PATH"] == "/tmp/schedule.jsonl"
    assert payload["PROTO_TASK_OCCURRENCE_GATE_ENABLED"] == "true"
    assert payload["PROTO_TASK_OCCURRENCE_PRIOR_PATH"] == "/tmp/task_occurrence.json"
    assert payload["PROTO_TASK_OCCURRENCE_GATE_MULTIPLIER"] == "1.0"
    assert payload["PROTO_OUTCOME_MODEL_MODE"] == "trajectory_bounded_online_mc"
    assert payload["PROTO_OUTCOME_TRAJECTORY_ALPHA"] == "0.10"
    assert payload["PROTO_OUTCOME_TRAJECTORY_JSON_ATTEMPTS"] == "5"
    assert (
        payload["PROTO_OUTCOME_TRAJECTORY_INVALID_POLICY"]
        == "rule_fallback_with_audit"
    )
    assert payload["PROTO_H_UPDATE_CALIBRATION_MODE"] == "scaled_nonlinear"
    assert payload["PROTO_H_UPDATE_NEGATIVE_SCALE"] == "0.60"
    assert payload["PROTO_H_UPDATE_DAMPING_STRENGTH"] == "0.80"
    assert payload["PROTO_H_UPDATE_DAMPING_POWER"] == "1.25"
    assert payload["PROTO_H_UPDATE_DAMPING_FLOOR"] == "0.20"
    assert payload["PROTO_H_UPDATE_DAILY_HARM_CAP"] == "5.0"


def test_load_runtime_config_exposes_huys_dayan_lite_defaults(
    monkeypatch,
) -> None:
    monkeypatch.delenv("PROTO_HUYS_DAYAN_LITE_CONTROLLABILITY_MODE", raising=False)
    monkeypatch.delenv("PROTO_HUYS_DAYAN_LITE_CONFIDENCE_K", raising=False)
    monkeypatch.delenv("PROTO_HUYS_DAYAN_LITE_MIN_ACTION_UPDATES", raising=False)
    monkeypatch.delenv("PROTO_HUYS_DAYAN_LITE_GLOBAL_UPDATE_WEIGHT", raising=False)
    monkeypatch.delenv("PROTO_HUYS_DAYAN_LITE_RHO", raising=False)
    monkeypatch.delenv("PROTO_HUYS_DAYAN_LITE_USE_AVOID_IN_MAIN_SCORE", raising=False)
    monkeypatch.delenv("PROTO_HUYS_DAYAN_LITE_WEIGHT_ENTROPY", raising=False)
    monkeypatch.delenv("PROTO_HUYS_DAYAN_LITE_WEIGHT_CONTRAST", raising=False)
    monkeypatch.delenv("PROTO_HUYS_DAYAN_LITE_WEIGHT_CHI", raising=False)
    monkeypatch.delenv("PROTO_HUYS_DAYAN_LITE_MODULATION_GATE_THRESHOLD", raising=False)
    monkeypatch.delenv("PROTO_HUYS_DAYAN_LITE_MODULATION_MAX_DELTA", raising=False)
    monkeypatch.delenv("PROTO_HUYS_DAYAN_LITE_LOW_C_THRESHOLD", raising=False)
    monkeypatch.delenv("PROTO_HUYS_DAYAN_LITE_HIGH_C_THRESHOLD", raising=False)

    config = load_runtime_config()

    assert config.proto_huys_dayan_lite_controllability_mode == "off"
    assert config.proto_huys_dayan_lite_confidence_k == 6
    assert config.proto_huys_dayan_lite_min_action_updates == 1
    assert config.proto_huys_dayan_lite_global_update_weight == 0.05
    assert config.proto_huys_dayan_lite_rho == 1.0
    assert config.proto_huys_dayan_lite_use_avoid_in_main_score is False
    assert config.proto_huys_dayan_lite_weight_entropy == 0.25
    assert config.proto_huys_dayan_lite_weight_contrast == 0.25
    assert config.proto_huys_dayan_lite_weight_chi == 0.50
    assert config.proto_huys_dayan_lite_modulation_gate_threshold == 0.50
    assert config.proto_huys_dayan_lite_modulation_max_delta == 0.25
    assert config.proto_huys_dayan_lite_low_c_threshold == 0.45
    assert config.proto_huys_dayan_lite_high_c_threshold == 0.60


def test_load_runtime_config_bayesian_policy_lite_overrides_and_clamps(
    monkeypatch,
) -> None:
    monkeypatch.setenv("PROTO_BAYESIAN_POLICY_LITE_MODE", "gated_lite")
    monkeypatch.setenv("PROTO_BAYESIAN_POLICY_LITE_TAU", "-2")
    monkeypatch.setenv("PROTO_BAYESIAN_POLICY_LITE_CONFIDENCE_K", "0")
    monkeypatch.setenv("PROTO_BAYESIAN_POLICY_LITE_RHO", "3")
    monkeypatch.setenv("PROTO_BAYESIAN_POLICY_LITE_WEIGHT", "-4")
    monkeypatch.setenv("PROTO_BAYESIAN_POLICY_LITE_UTILITY_PROFILE", "theory_v2")
    monkeypatch.setenv("PROTO_BAYESIAN_POLICY_LITE_GATE_THRESHOLD", "2")
    monkeypatch.setenv("PROTO_BAYESIAN_POLICY_LITE_ENTROPY_THRESHOLD", "-1")
    monkeypatch.setenv("PROTO_BAYESIAN_POLICY_LITE_MAX_DELTA", "-0.2")
    monkeypatch.setenv("PROTO_BAYESIAN_POLICY_LITE_PROB_FLOOR", "0.7")
    monkeypatch.setenv("PROTO_BAYESIAN_POLICY_LITE_REFERENCE_MODE", "semantic_v2")
    monkeypatch.setenv("PROTO_BAYESIAN_POLICY_LITE_LAMBDA_LLM", "2")
    monkeypatch.setenv("PROTO_BAYESIAN_POLICY_LITE_MIN_LLM_CONFIDENCE", "-1")

    config = load_runtime_config()

    assert config.proto_bayesian_policy_lite_mode == "gated_lite"
    assert config.proto_bayesian_policy_lite_tau == 0.000001
    assert config.proto_bayesian_policy_lite_confidence_k == 1
    assert config.proto_bayesian_policy_lite_rho == 1.0
    assert config.proto_bayesian_policy_lite_weight == 0.0
    assert config.proto_bayesian_policy_lite_utility_profile == "theory_v2"
    assert config.proto_bayesian_policy_lite_gate_threshold == 1.0
    assert config.proto_bayesian_policy_lite_entropy_threshold == 0.0
    assert config.proto_bayesian_policy_lite_max_delta == 0.0
    assert config.proto_bayesian_policy_lite_prob_floor == 0.32
    assert config.proto_bayesian_policy_lite_reference_mode == "semantic_v2"
    assert config.proto_bayesian_policy_lite_lambda_llm == 1.0
    assert config.proto_bayesian_policy_lite_min_llm_confidence == 0.0


def test_load_runtime_config_huys_dayan_lite_overrides_and_clamps(
    monkeypatch,
) -> None:
    monkeypatch.setenv("PROTO_HUYS_DAYAN_LITE_CONTROLLABILITY_MODE", "gated_modulate")
    monkeypatch.setenv("PROTO_HUYS_DAYAN_LITE_CONFIDENCE_K", "0")
    monkeypatch.setenv("PROTO_HUYS_DAYAN_LITE_MIN_ACTION_UPDATES", "-3")
    monkeypatch.setenv("PROTO_HUYS_DAYAN_LITE_GLOBAL_UPDATE_WEIGHT", "2")
    monkeypatch.setenv("PROTO_HUYS_DAYAN_LITE_RHO", "-1")
    monkeypatch.setenv("PROTO_HUYS_DAYAN_LITE_USE_AVOID_IN_MAIN_SCORE", "1")
    monkeypatch.setenv("PROTO_HUYS_DAYAN_LITE_WEIGHT_ENTROPY", "-4")
    monkeypatch.setenv("PROTO_HUYS_DAYAN_LITE_WEIGHT_CONTRAST", "0.7")
    monkeypatch.setenv("PROTO_HUYS_DAYAN_LITE_WEIGHT_CHI", "0.8")
    monkeypatch.setenv("PROTO_HUYS_DAYAN_LITE_MODULATION_GATE_THRESHOLD", "2")
    monkeypatch.setenv("PROTO_HUYS_DAYAN_LITE_MODULATION_MAX_DELTA", "5")
    monkeypatch.setenv("PROTO_HUYS_DAYAN_LITE_LOW_C_THRESHOLD", "-1")
    monkeypatch.setenv("PROTO_HUYS_DAYAN_LITE_HIGH_C_THRESHOLD", "3")

    config = load_runtime_config()

    assert config.proto_huys_dayan_lite_controllability_mode == "gated_modulate"
    assert config.proto_huys_dayan_lite_confidence_k == 1
    assert config.proto_huys_dayan_lite_min_action_updates == 0
    assert config.proto_huys_dayan_lite_global_update_weight == 1.0
    assert config.proto_huys_dayan_lite_rho == 0.0
    assert config.proto_huys_dayan_lite_use_avoid_in_main_score is True
    assert config.proto_huys_dayan_lite_weight_entropy == 0.0
    assert config.proto_huys_dayan_lite_weight_contrast == 0.7
    assert config.proto_huys_dayan_lite_weight_chi == 0.8
    assert config.proto_huys_dayan_lite_modulation_gate_threshold == 1.0
    assert config.proto_huys_dayan_lite_modulation_max_delta == 1.0
    assert config.proto_huys_dayan_lite_low_c_threshold == 0.0
    assert config.proto_huys_dayan_lite_high_c_threshold == 1.0


def test_load_runtime_config_accepts_control_centered_modulate(
    monkeypatch,
) -> None:
    monkeypatch.setenv(
        "PROTO_HUYS_DAYAN_LITE_CONTROLLABILITY_MODE",
        "control_centered_modulate",
    )

    config = load_runtime_config()

    assert (
        config.proto_huys_dayan_lite_controllability_mode
        == "control_centered_modulate"
    )


def test_load_runtime_config_rejects_invalid_bayesian_policy_lite_profile(
    monkeypatch,
) -> None:
    monkeypatch.setenv("PROTO_BAYESIAN_POLICY_LITE_UTILITY_PROFILE", "calibrated_v2")

    with pytest.raises(ValueError):
        load_runtime_config()


def test_load_runtime_config_rejects_invalid_bayesian_policy_lite_reference_mode(
    monkeypatch,
) -> None:
    monkeypatch.setenv("PROTO_BAYESIAN_POLICY_LITE_REFERENCE_MODE", "semantic_v9")

    with pytest.raises(ValueError):
        load_runtime_config()


def test_load_runtime_config_rejects_invalid_huys_dayan_lite_mode(
    monkeypatch,
) -> None:
    monkeypatch.setenv("PROTO_HUYS_DAYAN_LITE_CONTROLLABILITY_MODE", "on")

    with pytest.raises(ValueError):
        load_runtime_config()


def test_world_runner_fingerprint_payload_includes_bayesian_env_keys() -> None:
    payload = _build_config_payload(
        {
            "PROTO_BAYESIAN_CONTROL_AUDIT_ENABLED": "1",
            "PROTO_BAYESIAN_CONTROL_RHO": "0.95",
            "PROTO_BAYESIAN_CONTROL_WEIGHT": "0",
            "PROTO_BAYESIAN_POLICY_LITE_MODE": "shadow",
            "PROTO_BAYESIAN_POLICY_LITE_TAU": "0.7",
            "PROTO_BAYESIAN_POLICY_LITE_CONFIDENCE_K": "5",
            "PROTO_BAYESIAN_POLICY_LITE_RHO": "0.9",
            "PROTO_BAYESIAN_POLICY_LITE_WEIGHT": "1.5",
            "PROTO_BAYESIAN_POLICY_LITE_UTILITY_PROFILE": "theory_v2",
            "PROTO_BAYESIAN_POLICY_LITE_GATE_THRESHOLD": "0.50",
            "PROTO_BAYESIAN_POLICY_LITE_ENTROPY_THRESHOLD": "0.85",
            "PROTO_BAYESIAN_POLICY_LITE_MAX_DELTA": "0.05",
            "PROTO_BAYESIAN_POLICY_LITE_PROB_FLOOR": "0.05",
            "PROTO_BAYESIAN_POLICY_LITE_REFERENCE_MODE": "semantic_v2",
            "PROTO_BAYESIAN_POLICY_LITE_LAMBDA_LLM": "0.25",
            "PROTO_BAYESIAN_POLICY_LITE_MIN_LLM_CONFIDENCE": "0.50",
            "PROTO_HUYS_DAYAN_LITE_CONTROLLABILITY_MODE": "control_centered_modulate",
            "PROTO_HUYS_DAYAN_LITE_CONFIDENCE_K": "6",
            "PROTO_HUYS_DAYAN_LITE_MIN_ACTION_UPDATES": "2",
            "PROTO_HUYS_DAYAN_LITE_GLOBAL_UPDATE_WEIGHT": "0.05",
            "PROTO_HUYS_DAYAN_LITE_RHO": "1.0",
            "PROTO_HUYS_DAYAN_LITE_USE_AVOID_IN_MAIN_SCORE": "false",
            "PROTO_HUYS_DAYAN_LITE_WEIGHT_ENTROPY": "0.25",
            "PROTO_HUYS_DAYAN_LITE_WEIGHT_CONTRAST": "0.25",
            "PROTO_HUYS_DAYAN_LITE_WEIGHT_CHI": "0.50",
            "PROTO_HUYS_DAYAN_LITE_MODULATION_GATE_THRESHOLD": "0.50",
            "PROTO_HUYS_DAYAN_LITE_MODULATION_MAX_DELTA": "0.10",
            "PROTO_HUYS_DAYAN_LITE_LOW_C_THRESHOLD": "0.45",
            "PROTO_HUYS_DAYAN_LITE_HIGH_C_THRESHOLD": "0.60",
            "PROTO_SUPPORT_ECOLOGY_MODE": "family_helper_llm",
        },
        ["baseline_low_friction"],
    )

    assert payload["PROTO_BAYESIAN_CONTROL_AUDIT_ENABLED"] == "1"
    assert payload["PROTO_BAYESIAN_CONTROL_RHO"] == "0.95"
    assert payload["PROTO_BAYESIAN_CONTROL_WEIGHT"] == "0"
    assert payload["PROTO_BAYESIAN_POLICY_LITE_MODE"] == "shadow"
    assert payload["PROTO_BAYESIAN_POLICY_LITE_TAU"] == "0.7"
    assert payload["PROTO_BAYESIAN_POLICY_LITE_CONFIDENCE_K"] == "5"
    assert payload["PROTO_BAYESIAN_POLICY_LITE_RHO"] == "0.9"
    assert payload["PROTO_BAYESIAN_POLICY_LITE_WEIGHT"] == "1.5"
    assert payload["PROTO_BAYESIAN_POLICY_LITE_UTILITY_PROFILE"] == "theory_v2"
    assert payload["PROTO_BAYESIAN_POLICY_LITE_GATE_THRESHOLD"] == "0.50"
    assert payload["PROTO_BAYESIAN_POLICY_LITE_ENTROPY_THRESHOLD"] == "0.85"
    assert payload["PROTO_BAYESIAN_POLICY_LITE_MAX_DELTA"] == "0.05"
    assert payload["PROTO_BAYESIAN_POLICY_LITE_PROB_FLOOR"] == "0.05"
    assert payload["PROTO_BAYESIAN_POLICY_LITE_REFERENCE_MODE"] == "semantic_v2"
    assert payload["PROTO_BAYESIAN_POLICY_LITE_LAMBDA_LLM"] == "0.25"
    assert payload["PROTO_BAYESIAN_POLICY_LITE_MIN_LLM_CONFIDENCE"] == "0.50"
    assert (
        payload["PROTO_HUYS_DAYAN_LITE_CONTROLLABILITY_MODE"]
        == "control_centered_modulate"
    )
    assert payload["PROTO_HUYS_DAYAN_LITE_CONFIDENCE_K"] == "6"
    assert payload["PROTO_HUYS_DAYAN_LITE_MIN_ACTION_UPDATES"] == "2"
    assert payload["PROTO_HUYS_DAYAN_LITE_GLOBAL_UPDATE_WEIGHT"] == "0.05"
    assert payload["PROTO_HUYS_DAYAN_LITE_RHO"] == "1.0"
    assert payload["PROTO_HUYS_DAYAN_LITE_USE_AVOID_IN_MAIN_SCORE"] == "false"
    assert payload["PROTO_HUYS_DAYAN_LITE_WEIGHT_ENTROPY"] == "0.25"
    assert payload["PROTO_HUYS_DAYAN_LITE_WEIGHT_CONTRAST"] == "0.25"
    assert payload["PROTO_HUYS_DAYAN_LITE_WEIGHT_CHI"] == "0.50"
    assert payload["PROTO_HUYS_DAYAN_LITE_MODULATION_GATE_THRESHOLD"] == "0.50"
    assert payload["PROTO_HUYS_DAYAN_LITE_MODULATION_MAX_DELTA"] == "0.10"
    assert payload["PROTO_HUYS_DAYAN_LITE_LOW_C_THRESHOLD"] == "0.45"
    assert payload["PROTO_HUYS_DAYAN_LITE_HIGH_C_THRESHOLD"] == "0.60"
    assert payload["PROTO_SUPPORT_ECOLOGY_MODE"] == "family_helper_llm"
