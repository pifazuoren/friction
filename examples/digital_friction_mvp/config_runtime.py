from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime

if __package__:
    from .proto.runtime import SCHEDULED_LOGIN_SCENARIOS
    from .proto.retry_review import OPTIONAL_RETRY_REVIEW_VERSIONS, PERSISTENT_RETRY_REVIEW_VERSION, RETRY_REVIEW_VERSION
    from .proto.app_entry import (
        DEFAULT_PHONE_USE_NEEDS_VERSION, PHONE_USE_NEEDS_V3, PHONE_USE_NEEDS_VERSION, PHONE_USE_NEEDS_V5,
        NOTICEBOARD_TARGET_CONTRACT, RESIDENT_DECISION_PLAN_VERSION,
    )
else:
    from proto.runtime import SCHEDULED_LOGIN_SCENARIOS
    from proto.retry_review import OPTIONAL_RETRY_REVIEW_VERSIONS, PERSISTENT_RETRY_REVIEW_VERSION, RETRY_REVIEW_VERSION
    from proto.app_entry import (
        DEFAULT_PHONE_USE_NEEDS_VERSION, PHONE_USE_NEEDS_V3, PHONE_USE_NEEDS_VERSION, PHONE_USE_NEEDS_V5,
        NOTICEBOARD_TARGET_CONTRACT, RESIDENT_DECISION_PLAN_VERSION,
    )


VALID_EXPERIMENT_MODES = {"single_world", "parallel_worlds"}
DEFAULT_WORLD_BATCH = (
    "baseline_low_friction",
    "high_friction_low_assist",
    "high_friction_high_assist",
    "low_friction_high_assist",
)
VALID_BAYESIAN_POLICY_LITE_MODES = {"off", "shadow", "gated_lite"}
VALID_BAYESIAN_POLICY_LITE_UTILITY_PROFILES = {"shadow_v1", "theory_v2"}
DEFAULT_BAYESIAN_POLICY_LITE_UTILITY_PROFILE = "shadow_v1"
VALID_BAYESIAN_POLICY_LITE_REFERENCE_MODES = {"hybrid_ref", "semantic_v2"}
DEFAULT_BAYESIAN_POLICY_LITE_REFERENCE_MODE = "hybrid_ref"
VALID_TASK_ENTRY_MODES = {
    "fixed_assignment",
    "mobile_intention_rule",
    "mobile_intention_llm_shadow",
    "mobile_intention_llm_rerank_online_mc",
    "app_context_rule",
    "app_context_llm_rerank_online_mc",
    "app_context_replay_bundle",
    "app_context_replay_then_llm_rollout",
}
VALID_OUTCOME_MODEL_MODES = {
    "rule_v1",
    "appraisal_rule_v2",
    "trajectory_shadow",
    "trajectory_bounded_online_mc",
}
VALID_OUTCOME_TRAJECTORY_INVALID_POLICIES = {
    "fail_run",
    "rule_fallback_with_audit",
}
VALID_MOBILE_INTENTION_RERANK_LOW_CONFIDENCE_POLICIES = {
    "fail_run",
    "accept_with_audit",
}
VALID_HUYS_DAYAN_LITE_CONTROLLABILITY_MODES = {
    "off",
    "shadow",
    "gated_modulate",
    "control_centered_modulate",
}
VALID_HELPLESSNESS_UPDATE_MODES = {"rule_v1", "theory_update_v2"}
VALID_SUPPORT_ECOLOGY_MODES = {"off", "family_helper_llm"}
VALID_H_UPDATE_CALIBRATION_MODES = {
    "original_v2",
    "scaled_nonlinear",
    "scaled_nonlinear_daily_cap",
}
DEFAULT_TASK_OCCURRENCE_PRIOR_PATH = (
    "examples/digital_friction_mvp/analysis/"
    "talkingdata_v2_event_app_context/task_occurrence_prior_by_context.json"
)
DEFAULT_APP_ENTRY_REPLAY_BUNDLE_PATH = (
    "agentsociety_data/elderly/10person_v3/"
    "talkingdata_elderly_10_reference_hourly_bundle_day1_3.csv"
)
DEFAULT_APP_ENTRY_REPLAY_DEVICE_PATH = (
    "agentsociety_data/elderly/10person_v3/"
    "talkingdata_elderly_10_selected_devices.csv"
)
DEFAULT_APP_ENTRY_REPLAY_DAYS = (1, 2, 3)


def _parse_bool_env(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    lowered = value.strip().lower()
    return lowered not in {"0", "false", "no", "off"}


def _parse_replay_days_env(name: str, default: tuple[int, ...]) -> tuple[int, ...]:
    raw_value = os.getenv(name)
    if raw_value is None or not raw_value.strip():
        return default
    values = tuple(
        int(token.strip())
        for token in raw_value.split(",")
        if token.strip()
    )
    if not values:
        raise ValueError(f"{name} must not be empty")
    for day in values:
        if day < 1 or day > 7:
            raise ValueError(f"{name} values must be in TalkingData day range 1..7")
    return values


def _normalize_bayesian_policy_lite_utility_profile(value: str | None) -> str:
    profile = str(
        value or DEFAULT_BAYESIAN_POLICY_LITE_UTILITY_PROFILE
    ).strip().lower()
    if profile not in VALID_BAYESIAN_POLICY_LITE_UTILITY_PROFILES:
        raise ValueError(
            "PROTO_BAYESIAN_POLICY_LITE_UTILITY_PROFILE must be one of: "
            + ", ".join(sorted(VALID_BAYESIAN_POLICY_LITE_UTILITY_PROFILES))
        )
    return profile


def _normalize_bayesian_policy_lite_reference_mode(value: str | None) -> str:
    mode = str(
        value or DEFAULT_BAYESIAN_POLICY_LITE_REFERENCE_MODE
    ).strip().lower()
    if mode not in VALID_BAYESIAN_POLICY_LITE_REFERENCE_MODES:
        raise ValueError(
            "PROTO_BAYESIAN_POLICY_LITE_REFERENCE_MODE must be one of: "
            + ", ".join(sorted(VALID_BAYESIAN_POLICY_LITE_REFERENCE_MODES))
        )
    return mode


@dataclass(frozen=True)
class RuntimeConfig:
    experiment_mode: str
    world_batch: tuple[str, ...]
    parallel_group_name: str
    proto_llm_psychology_mode: str
    proto_llm_task_appraisal_enabled: bool
    proto_llm_event_appraisal_enabled: bool
    proto_llm_daily_reflection_enabled: bool
    proto_llm_strategy_deliberation_enabled: bool
    proto_llm_strategy_prompt_format: str
    proto_llm_stage_interview_enabled: bool
    proto_llm_final_interview_enabled: bool
    proto_llm_psychology_min_confidence: float
    proto_llm_psychology_timeout: int
    proto_llm_psychology_retries: int
    proto_llm_psychology_cache_enabled: bool
    proto_llm_uncontrollability_mode: str
    proto_llm_uncontrollability_min_confidence: float
    proto_llm_uncontrollability_max_shift: int
    proto_llm_uncontrollability_timeout: int
    proto_llm_uncontrollability_retries: int
    proto_llm_uncontrollability_cache_enabled: bool
    proto_helplessness_update_mode: str
    proto_h_update_calibration_mode: str
    proto_h_update_negative_scale: float
    proto_h_update_damping_strength: float
    proto_h_update_damping_power: float
    proto_h_update_damping_floor: float
    proto_h_update_daily_harm_cap: float
    proto_scope_spillover_beta: float
    proto_scope_spillover_threshold: float
    proto_scope_spillover_sigma: float
    proto_stream_episode_recording_enabled: bool
    proto_stream_task_appraisal_retrieval_enabled: bool
    proto_stream_attribution_retrieval_enabled: bool
    proto_bayesian_control_audit_enabled: bool
    proto_bayesian_control_rho: float
    proto_bayesian_control_weight: float
    proto_bayesian_policy_lite_mode: str
    proto_bayesian_policy_lite_tau: float
    proto_bayesian_policy_lite_confidence_k: int
    proto_bayesian_policy_lite_rho: float
    proto_bayesian_policy_lite_weight: float
    proto_bayesian_policy_lite_utility_profile: str
    proto_bayesian_policy_lite_gate_threshold: float
    proto_bayesian_policy_lite_entropy_threshold: float
    proto_bayesian_policy_lite_max_delta: float
    proto_bayesian_policy_lite_prob_floor: float
    proto_bayesian_policy_lite_reference_mode: str
    proto_bayesian_policy_lite_lambda_llm: float
    proto_bayesian_policy_lite_min_llm_confidence: float
    proto_task_entry_mode: str
    proto_needs_sees_actionable_tasks: bool
    proto_goal_continuity: str
    proto_pending_review_policy: str
    proto_hourly_confidence_contract: str
    proto_noticeboard_target_contract: str
    proto_task_phone_policy: str
    proto_hourly_intention_mode: str
    proto_hourly_intention_max_defer_hours: int
    proto_retry_review_version: str
    proto_paired_environment_seed: int | None
    proto_scheduled_login_hour: int | None
    proto_login_difficulty_arm: str | None
    proto_app_entry_replay_bundle_path: str
    proto_app_entry_replay_device_path: str
    proto_app_entry_replay_days: tuple[int, ...]
    proto_app_entry_needs_prompt_version: str
    proto_app_entry_phone_use_needs_version: str
    proto_hourly_evidence_mode: str
    proto_app_entry_plan_prompt_version: str
    proto_app_entry_rollout_json_attempts: int
    proto_app_entry_rollout_min_confidence: float
    proto_app_entry_rollout_top_k: int
    proto_app_entry_rollout_max_exposures: int
    proto_mobile_intention_calibration_path: str
    proto_mobile_intention_mapping_path: str
    proto_mobile_intention_confidence_threshold: float
    proto_mobile_intention_eval_interval_minutes: int
    proto_mobile_intention_world_neutral: bool
    proto_mobile_intention_llm_prompt_version: str
    proto_mobile_intention_llm_min_confidence: float
    proto_mobile_intention_rerank_top_k: int
    proto_mobile_intention_rerank_json_attempts: int
    proto_mobile_intention_rerank_low_confidence_policy: str
    proto_mobile_intention_rerank_schedule_path: str
    proto_mobile_intention_rerank_run_id: str
    proto_app_context_prior_path: str
    proto_task_opportunity_mapping_path: str
    proto_task_occurrence_gate_enabled: bool
    proto_task_occurrence_prior_path: str
    proto_task_occurrence_gate_multiplier: float
    proto_outcome_model_mode: str
    proto_outcome_trajectory_prompt_version: str
    proto_outcome_trajectory_taxonomy_version: str
    proto_outcome_trajectory_alpha: float
    proto_outcome_trajectory_max_outcome_shift: float
    proto_outcome_trajectory_max_tvd: float
    proto_outcome_trajectory_min_confidence: float
    proto_outcome_trajectory_strict_schema: bool
    proto_outcome_trajectory_json_attempts: int
    proto_outcome_trajectory_invalid_policy: str
    proto_huys_dayan_lite_controllability_mode: str
    proto_huys_dayan_lite_confidence_k: int
    proto_huys_dayan_lite_min_action_updates: int
    proto_huys_dayan_lite_global_update_weight: float
    proto_huys_dayan_lite_rho: float
    proto_huys_dayan_lite_use_avoid_in_main_score: bool
    proto_huys_dayan_lite_weight_entropy: float
    proto_huys_dayan_lite_weight_contrast: float
    proto_huys_dayan_lite_weight_chi: float
    proto_huys_dayan_lite_modulation_gate_threshold: float
    proto_huys_dayan_lite_modulation_max_delta: float
    proto_huys_dayan_lite_low_c_threshold: float
    proto_huys_dayan_lite_high_c_threshold: float
    proto_support_ecology_mode: str
    proto_scheduled_login_scenario: str = "original"


def load_runtime_config() -> RuntimeConfig:
    experiment_mode = os.getenv("EXPERIMENT_MODE", "single_world").strip().lower()
    if experiment_mode not in VALID_EXPERIMENT_MODES:
        raise ValueError(
            "EXPERIMENT_MODE must be one of: single_world, parallel_worlds"
        )

    raw_world_batch = os.getenv("WORLD_BATCH", ",".join(DEFAULT_WORLD_BATCH)).strip()
    world_batch = tuple(
        token.strip()
        for token in raw_world_batch.split(",")
        if token.strip()
    ) or DEFAULT_WORLD_BATCH

    parallel_group_name = (
        os.getenv("PARALLEL_GROUP_NAME", "").strip()
        or datetime.now().strftime("%Y%m%d_%H%M%S")
    )

    proto_llm_psychology_mode = (
        os.getenv("PROTO_LLM_PSYCHOLOGY_MODE", "off").strip().lower()
    )
    if proto_llm_psychology_mode not in {"off", "hybrid"}:
        raise ValueError(
            "PROTO_LLM_PSYCHOLOGY_MODE must be one of: off, hybrid"
        )
    proto_llm_task_appraisal_enabled = _parse_bool_env(
        "PROTO_LLM_TASK_APPRAISAL_ENABLED",
        False,
    )
    proto_llm_event_appraisal_enabled = _parse_bool_env(
        "PROTO_LLM_EVENT_APPRAISAL_ENABLED",
        True,
    )
    proto_llm_daily_reflection_enabled = _parse_bool_env(
        "PROTO_LLM_DAILY_REFLECTION_ENABLED",
        True,
    )
    proto_llm_strategy_deliberation_enabled = _parse_bool_env(
        "PROTO_LLM_STRATEGY_DELIBERATION_ENABLED",
        False,
    )
    proto_llm_stage_interview_enabled = _parse_bool_env(
        "PROTO_LLM_STAGE_INTERVIEW_ENABLED",
        False,
    )
    proto_llm_final_interview_enabled = _parse_bool_env(
        "PROTO_LLM_FINAL_INTERVIEW_ENABLED",
        False,
    )
    proto_llm_psychology_min_confidence = max(
        0.0,
        min(
            1.0,
            float(os.getenv("PROTO_LLM_PSYCHOLOGY_MIN_CONFIDENCE", "0.65")),
        ),
    )
    proto_llm_psychology_timeout = max(
        1,
        int(os.getenv("PROTO_LLM_PSYCHOLOGY_TIMEOUT", "45")),
    )
    proto_llm_psychology_retries = max(
        0,
        int(os.getenv("PROTO_LLM_PSYCHOLOGY_RETRIES", "3")),
    )
    proto_llm_psychology_cache_enabled = _parse_bool_env(
        "PROTO_LLM_PSYCHOLOGY_CACHE_ENABLED",
        True,
    )

    raw_uncontrollability_mode = os.getenv("PROTO_LLM_UNCONTROLLABILITY_MODE")
    if raw_uncontrollability_mode is None or not raw_uncontrollability_mode.strip():
        proto_llm_uncontrollability_mode = (
            "hybrid" if proto_llm_psychology_mode == "hybrid" else "off"
        )
    else:
        proto_llm_uncontrollability_mode = raw_uncontrollability_mode.strip().lower()
    if proto_llm_uncontrollability_mode not in {"off", "hybrid"}:
        raise ValueError(
            "PROTO_LLM_UNCONTROLLABILITY_MODE must be one of: off, hybrid"
        )
    proto_llm_uncontrollability_min_confidence = max(
        0.0,
        min(
            1.0,
            float(
                os.getenv("PROTO_LLM_UNCONTROLLABILITY_MIN_CONFIDENCE", "0.60")
            ),
        ),
    )
    proto_llm_uncontrollability_max_shift = max(
        0,
        min(
            2,
            int(os.getenv("PROTO_LLM_UNCONTROLLABILITY_MAX_SHIFT", "1")),
        ),
    )
    proto_llm_uncontrollability_timeout = max(
        1,
        int(os.getenv("PROTO_LLM_UNCONTROLLABILITY_TIMEOUT", "45")),
    )
    proto_llm_uncontrollability_retries = max(
        0,
        int(os.getenv("PROTO_LLM_UNCONTROLLABILITY_RETRIES", "3")),
    )
    proto_llm_uncontrollability_cache_enabled = _parse_bool_env(
        "PROTO_LLM_UNCONTROLLABILITY_CACHE_ENABLED",
        True,
    )
    proto_helplessness_update_mode = (
        os.getenv("PROTO_HELPLESSNESS_UPDATE_MODE", "rule_v1").strip().lower()
    )
    if proto_helplessness_update_mode not in VALID_HELPLESSNESS_UPDATE_MODES:
        raise ValueError(
            "PROTO_HELPLESSNESS_UPDATE_MODE must be one of: "
            + ", ".join(sorted(VALID_HELPLESSNESS_UPDATE_MODES))
        )
    proto_h_update_calibration_mode = (
        os.getenv("PROTO_H_UPDATE_CALIBRATION_MODE", "original_v2")
        .strip()
        .lower()
    )
    if proto_h_update_calibration_mode not in VALID_H_UPDATE_CALIBRATION_MODES:
        raise ValueError(
            "PROTO_H_UPDATE_CALIBRATION_MODE must be one of: "
            + ", ".join(sorted(VALID_H_UPDATE_CALIBRATION_MODES))
        )
    proto_h_update_negative_scale = max(
        0.0,
        float(os.getenv("PROTO_H_UPDATE_NEGATIVE_SCALE", "0.60")),
    )
    proto_h_update_damping_strength = max(
        0.0,
        float(os.getenv("PROTO_H_UPDATE_DAMPING_STRENGTH", "0.80")),
    )
    proto_h_update_damping_power = max(
        0.01,
        float(os.getenv("PROTO_H_UPDATE_DAMPING_POWER", "1.25")),
    )
    proto_h_update_damping_floor = max(
        0.0,
        min(1.0, float(os.getenv("PROTO_H_UPDATE_DAMPING_FLOOR", "0.20"))),
    )
    proto_h_update_daily_harm_cap = max(
        0.0,
        float(os.getenv("PROTO_H_UPDATE_DAILY_HARM_CAP", "5.0")),
    )
    proto_scope_spillover_beta = max(
        0.0,
        float(os.getenv("PROTO_SCOPE_SPILLOVER_BETA", "1.2")),
    )
    proto_scope_spillover_threshold = max(
        0.0,
        min(
            1.0,
            float(os.getenv("PROTO_SCOPE_SPILLOVER_THRESHOLD", "0.15")),
        ),
    )
    proto_scope_spillover_sigma = max(
        0.01,
        float(os.getenv("PROTO_SCOPE_SPILLOVER_SIGMA", "0.45")),
    )
    proto_stream_episode_recording_enabled = _parse_bool_env(
        "PROTO_STREAM_EPISODE_RECORDING_ENABLED",
        True,
    )
    proto_stream_task_appraisal_retrieval_enabled = _parse_bool_env(
        "PROTO_STREAM_TASK_APPRAISAL_RETRIEVAL_ENABLED",
        True,
    )
    proto_stream_attribution_retrieval_enabled = _parse_bool_env(
        "PROTO_STREAM_ATTRIBUTION_RETRIEVAL_ENABLED",
        True,
    )
    proto_bayesian_control_audit_enabled = _parse_bool_env(
        "PROTO_BAYESIAN_CONTROL_AUDIT_ENABLED",
        True,
    )
    proto_bayesian_control_rho = max(
        0.0,
        min(
            1.0,
            float(os.getenv("PROTO_BAYESIAN_CONTROL_RHO", "0.98")),
        ),
    )
    proto_bayesian_control_weight = max(
        0.0,
        float(os.getenv("PROTO_BAYESIAN_CONTROL_WEIGHT", "1.0")),
    )
    proto_bayesian_policy_lite_mode = (
        os.getenv("PROTO_BAYESIAN_POLICY_LITE_MODE", "off").strip().lower()
    )
    if proto_bayesian_policy_lite_mode not in VALID_BAYESIAN_POLICY_LITE_MODES:
        raise ValueError(
            "PROTO_BAYESIAN_POLICY_LITE_MODE must be one of: "
            + ", ".join(sorted(VALID_BAYESIAN_POLICY_LITE_MODES))
        )
    proto_bayesian_policy_lite_tau = max(
        0.000001,
        float(os.getenv("PROTO_BAYESIAN_POLICY_LITE_TAU", "1.0")),
    )
    proto_bayesian_policy_lite_confidence_k = max(
        1,
        int(float(os.getenv("PROTO_BAYESIAN_POLICY_LITE_CONFIDENCE_K", "4"))),
    )
    proto_bayesian_policy_lite_rho = max(
        0.0,
        min(
            1.0,
            float(os.getenv("PROTO_BAYESIAN_POLICY_LITE_RHO", "1.0")),
        ),
    )
    proto_bayesian_policy_lite_weight = max(
        0.0,
        float(os.getenv("PROTO_BAYESIAN_POLICY_LITE_WEIGHT", "1.0")),
    )
    proto_bayesian_policy_lite_utility_profile = (
        _normalize_bayesian_policy_lite_utility_profile(
            os.getenv(
                "PROTO_BAYESIAN_POLICY_LITE_UTILITY_PROFILE",
                DEFAULT_BAYESIAN_POLICY_LITE_UTILITY_PROFILE,
            )
        )
    )
    proto_bayesian_policy_lite_gate_threshold = max(
        0.0,
        min(
            1.0,
            float(os.getenv("PROTO_BAYESIAN_POLICY_LITE_GATE_THRESHOLD", "0.50")),
        ),
    )
    proto_bayesian_policy_lite_entropy_threshold = max(
        0.0,
        min(
            1.0,
            float(os.getenv("PROTO_BAYESIAN_POLICY_LITE_ENTROPY_THRESHOLD", "0.85")),
        ),
    )
    proto_bayesian_policy_lite_max_delta = max(
        0.0,
        float(os.getenv("PROTO_BAYESIAN_POLICY_LITE_MAX_DELTA", "0.05")),
    )
    proto_bayesian_policy_lite_prob_floor = max(
        0.0,
        min(
            0.32,
            float(os.getenv("PROTO_BAYESIAN_POLICY_LITE_PROB_FLOOR", "0.05")),
        ),
    )
    proto_bayesian_policy_lite_reference_mode = (
        _normalize_bayesian_policy_lite_reference_mode(
            os.getenv(
                "PROTO_BAYESIAN_POLICY_LITE_REFERENCE_MODE",
                DEFAULT_BAYESIAN_POLICY_LITE_REFERENCE_MODE,
            )
        )
    )
    proto_bayesian_policy_lite_lambda_llm = max(
        0.0,
        min(
            1.0,
            float(os.getenv("PROTO_BAYESIAN_POLICY_LITE_LAMBDA_LLM", "0.25")),
        ),
    )
    proto_bayesian_policy_lite_min_llm_confidence = max(
        0.0,
        min(
            1.0,
            float(
                os.getenv(
                    "PROTO_BAYESIAN_POLICY_LITE_MIN_LLM_CONFIDENCE",
                    "0.50",
                )
            ),
        ),
    )
    proto_task_entry_mode = (
        os.getenv("PROTO_TASK_ENTRY_MODE", "app_context_replay_bundle").strip().lower()
    )
    if proto_task_entry_mode not in VALID_TASK_ENTRY_MODES:
        raise ValueError(
            "PROTO_TASK_ENTRY_MODE must be one of: "
            + ", ".join(sorted(VALID_TASK_ENTRY_MODES))
        )
    hourly_intention_mode = os.getenv("PROTO_HOURLY_INTENTION_MODE", "legacy").strip().lower()
    if hourly_intention_mode not in {"legacy", "opportunity_v1"}:
        raise ValueError("PROTO_HOURLY_INTENTION_MODE must be legacy or opportunity_v1")
    if hourly_intention_mode == "opportunity_v1" and proto_task_entry_mode != "app_context_replay_then_llm_rollout":
        raise ValueError("opportunity_v1 requires app_context_replay_then_llm_rollout")
    max_defer_hours = int(os.getenv("PROTO_HOURLY_INTENTION_MAX_DEFER_HOURS", "24"))
    retry_review_version = os.getenv("PROTO_RETRY_REVIEW_VERSION", RETRY_REVIEW_VERSION).strip()
    if retry_review_version != RETRY_REVIEW_VERSION and retry_review_version not in OPTIONAL_RETRY_REVIEW_VERSIONS:
        raise ValueError("Unknown PROTO_RETRY_REVIEW_VERSION")
    paired_seed_raw = os.getenv("PROTO_PAIRED_ENVIRONMENT_SEED", "").strip()
    paired_seed = int(paired_seed_raw) if paired_seed_raw else None
    if max_defer_hours < 1:
        raise ValueError("PROTO_HOURLY_INTENTION_MAX_DEFER_HOURS must be positive")
    login_hour_setting = os.getenv("PROTO_SCHEDULED_LOGIN_HOUR", "").strip()
    proto_scheduled_login_hour = int(login_hour_setting) if login_hour_setting else None
    login_scenario = os.getenv("PROTO_SCHEDULED_LOGIN_SCENARIO", "original").strip()
    if login_scenario not in SCHEDULED_LOGIN_SCENARIOS:
        raise ValueError(f"Unknown PROTO_SCHEDULED_LOGIN_SCENARIO: {login_scenario}")
    if login_scenario != "original" and proto_scheduled_login_hour is None:
        raise ValueError("A scheduled login scenario requires PROTO_SCHEDULED_LOGIN_HOUR")
    if proto_scheduled_login_hour is not None:
        if not 0 <= proto_scheduled_login_hour <= 23:
            raise ValueError("PROTO_SCHEDULED_LOGIN_HOUR must be an hour from 0 to 23")
        if proto_task_entry_mode != "app_context_replay_then_llm_rollout":
            raise ValueError("scheduled logins require app_context_replay_then_llm_rollout")
    login_difficulty_arm = os.getenv("PROTO_LOGIN_DIFFICULTY_ARM", "").strip().lower() or None
    if login_difficulty_arm is not None:
        if login_difficulty_arm not in {"standard", "elevated"}:
            raise ValueError("PROTO_LOGIN_DIFFICULTY_ARM must be standard or elevated")
        if proto_scheduled_login_hour != 9:
            raise ValueError("the login difficulty study requires PROTO_SCHEDULED_LOGIN_HOUR=9")
    proto_app_entry_replay_bundle_path = os.getenv(
        "PROTO_APP_ENTRY_REPLAY_BUNDLE_PATH",
        DEFAULT_APP_ENTRY_REPLAY_BUNDLE_PATH,
    ).strip()
    proto_app_entry_replay_device_path = os.getenv(
        "PROTO_APP_ENTRY_REPLAY_DEVICE_PATH",
        DEFAULT_APP_ENTRY_REPLAY_DEVICE_PATH,
    ).strip()
    proto_app_entry_replay_days = _parse_replay_days_env(
        "PROTO_APP_ENTRY_REPLAY_DAYS",
        DEFAULT_APP_ENTRY_REPLAY_DAYS,
    )
    proto_app_entry_plan_prompt_version = os.getenv(
        "PROTO_APP_ENTRY_PLAN_PROMPT_VERSION",
        RESIDENT_DECISION_PLAN_VERSION if hourly_intention_mode == "opportunity_v1" else "app_entry_plan_v3",
    ).strip()
    goal_continuity = os.getenv("PROTO_GOAL_CONTINUITY", "single").strip()
    confidence_contract = os.getenv("PROTO_HOURLY_CONFIDENCE_CONTRACT", "legacy_gate").strip()
    if confidence_contract not in {"legacy_gate", "annotate_v1"}:
        raise ValueError("Unknown PROTO_HOURLY_CONFIDENCE_CONTRACT")
    if confidence_contract == "annotate_v1" and (
        hourly_intention_mode != "opportunity_v1" or proto_app_entry_plan_prompt_version != RESIDENT_DECISION_PLAN_VERSION
    ):
        raise ValueError("Annotated confidence requires the resident opportunity plan")
    if retry_review_version == PERSISTENT_RETRY_REVIEW_VERSION and goal_continuity != "persistent":
        raise ValueError("The persistent review requires persistent goals")
    if goal_continuity == "persistent" and retry_review_version not in {RETRY_REVIEW_VERSION, PERSISTENT_RETRY_REVIEW_VERSION}:
        raise ValueError("Persistent goals include their own review choices; a different optional reminder cannot also apply")
    if goal_continuity not in {"single", "persistent"}:
        raise ValueError("Unknown PROTO_GOAL_CONTINUITY")
    if goal_continuity == "persistent" and (
        hourly_intention_mode != "opportunity_v1" or proto_app_entry_plan_prompt_version != RESIDENT_DECISION_PLAN_VERSION
    ):
        raise ValueError("Persistent goals require the resident opportunity plan")
    task_phone_policy = os.getenv("PROTO_TASK_PHONE_POLICY", "combined").strip()
    noticeboard_contract = os.getenv("PROTO_NOTICEBOARD_TARGET_CONTRACT", NOTICEBOARD_TARGET_CONTRACT).strip()
    if noticeboard_contract not in {"legacy_exact", NOTICEBOARD_TARGET_CONTRACT}:
        raise ValueError("Unknown PROTO_NOTICEBOARD_TARGET_CONTRACT")
    pending_review_policy = os.getenv("PROTO_PENDING_REVIEW_POLICY", "every_hour").strip()
    if pending_review_policy not in {"every_hour", "event_v1"}:
        raise ValueError("Unknown PROTO_PENDING_REVIEW_POLICY")
    if pending_review_policy == "event_v1" and (goal_continuity != "persistent" or task_phone_policy != "separate"):
        raise ValueError("Event-triggered pending review requires persistent goals and separate task decisions")
    if task_phone_policy not in {"combined", "separate"}:
        raise ValueError("Unknown PROTO_TASK_PHONE_POLICY")
    if task_phone_policy == "separate" and (
        hourly_intention_mode != "opportunity_v1" or proto_app_entry_plan_prompt_version != RESIDENT_DECISION_PLAN_VERSION
    ):
        raise ValueError("Separate task and phone decisions require the resident opportunity plan")
    compact_needs = (
        hourly_intention_mode == "opportunity_v1"
        and proto_app_entry_plan_prompt_version != "app_entry_plan_v4_calibrated"
    )
    proto_app_entry_needs_prompt_version = os.getenv(
        "PROTO_APP_ENTRY_NEEDS_PROMPT_VERSION",
        "digital_needs_compact_v2" if compact_needs else "digital_needs_v1",
    ).strip()
    if not proto_app_entry_needs_prompt_version:
        raise ValueError("PROTO_APP_ENTRY_NEEDS_PROMPT_VERSION must not be empty")
    phone_use_needs_version = os.getenv("PROTO_APP_ENTRY_PHONE_USE_NEEDS_VERSION", DEFAULT_PHONE_USE_NEEDS_VERSION).strip()
    if phone_use_needs_version not in (PHONE_USE_NEEDS_V3, PHONE_USE_NEEDS_VERSION, PHONE_USE_NEEDS_V5):
        raise ValueError("Unknown PROTO_APP_ENTRY_PHONE_USE_NEEDS_VERSION")
    labeled_evidence = (hourly_intention_mode == "opportunity_v1"
                        and phone_use_needs_version == PHONE_USE_NEEDS_V5
                        and proto_app_entry_plan_prompt_version == RESIDENT_DECISION_PLAN_VERSION)
    evidence_mode = os.getenv("PROTO_HOURLY_EVIDENCE_MODE", "full" if labeled_evidence else "archived")
    if evidence_mode not in {"full", "archived"}:
        raise ValueError("PROTO_HOURLY_EVIDENCE_MODE must be full or archived for continuous runs")
    if not proto_app_entry_plan_prompt_version:
        raise ValueError("PROTO_APP_ENTRY_PLAN_PROMPT_VERSION must not be empty")
    if retry_review_version in OPTIONAL_RETRY_REVIEW_VERSIONS and (
        hourly_intention_mode != "opportunity_v1" or proto_app_entry_plan_prompt_version != RESIDENT_DECISION_PLAN_VERSION
    ):
        raise ValueError("Optional retry reminders require opportunity_v1 and the resident decision Plan")
    proto_app_entry_rollout_json_attempts = max(
        1,
        min(
            5,
            int(float(os.getenv("PROTO_APP_ENTRY_ROLLOUT_JSON_ATTEMPTS", "5"))),
        ),
    )
    proto_app_entry_rollout_min_confidence = max(
        0.0,
        min(
            1.0,
            float(os.getenv("PROTO_APP_ENTRY_ROLLOUT_MIN_CONFIDENCE", "0.50")),
        ),
    )
    proto_app_entry_rollout_top_k = max(
        1,
        min(
            12,
            int(float(os.getenv("PROTO_APP_ENTRY_ROLLOUT_TOP_K", "5"))),
        ),
    )
    proto_app_entry_rollout_max_exposures = max(
        1,
        int(float(os.getenv("PROTO_APP_ENTRY_ROLLOUT_MAX_EXPOSURES", "12"))),
    )
    replay_modes = {
        "app_context_replay_bundle",
        "app_context_replay_then_llm_rollout",
    }
    if proto_task_entry_mode in replay_modes:
        for artifact_name, artifact_path in (
            (
                "PROTO_APP_ENTRY_REPLAY_BUNDLE_PATH",
                proto_app_entry_replay_bundle_path,
            ),
            (
                "PROTO_APP_ENTRY_REPLAY_DEVICE_PATH",
                proto_app_entry_replay_device_path,
            ),
        ):
            if not artifact_path:
                raise ValueError(f"{artifact_name} is required in replay bundle mode")
            if "validation" in artifact_path.lower():
                raise ValueError(f"{artifact_name} must not point to validation data")
    if proto_task_entry_mode == "app_context_replay_then_llm_rollout":
        if tuple(proto_app_entry_replay_days) != (1, 2, 3):
            raise ValueError(
                "combined app-entry mode requires PROTO_APP_ENTRY_REPLAY_DAYS=1,2,3"
            )
        if os.getenv("STAGE_MODE", "full").strip().lower() != "single":
            raise ValueError("combined app-entry mode requires STAGE_MODE=single")
    proto_mobile_intention_calibration_path = os.getenv(
        "PROTO_MOBILE_INTENTION_CALIBRATION_PATH",
        "",
    ).strip()
    proto_mobile_intention_mapping_path = os.getenv(
        "PROTO_MOBILE_INTENTION_MAPPING_PATH",
        "",
    ).strip()
    for artifact_name, artifact_path in (
        (
            "PROTO_MOBILE_INTENTION_CALIBRATION_PATH",
            proto_mobile_intention_calibration_path,
        ),
        ("PROTO_MOBILE_INTENTION_MAPPING_PATH", proto_mobile_intention_mapping_path),
    ):
        if artifact_path and "validation" in artifact_path.lower():
            raise ValueError(f"{artifact_name} must not point to validation data")
    proto_mobile_intention_confidence_threshold = max(
        0.0,
        min(
            1.0,
            float(os.getenv("PROTO_MOBILE_INTENTION_CONFIDENCE_THRESHOLD", "0.70")),
        ),
    )
    proto_mobile_intention_eval_interval_minutes = max(
        1,
        int(float(os.getenv("PROTO_MOBILE_INTENTION_EVAL_INTERVAL_MINUTES", "60"))),
    )
    proto_mobile_intention_world_neutral = _parse_bool_env(
        "PROTO_MOBILE_INTENTION_WORLD_NEUTRAL",
        True,
    )
    proto_mobile_intention_llm_prompt_version = os.getenv(
        "PROTO_MOBILE_INTENTION_LLM_PROMPT_VERSION",
        "mobile_intention_shadow_v1",
    ).strip()
    proto_mobile_intention_llm_min_confidence = max(
        0.0,
        min(
            1.0,
            float(os.getenv("PROTO_MOBILE_INTENTION_LLM_MIN_CONFIDENCE", "0.70")),
        ),
    )
    proto_mobile_intention_rerank_top_k = max(
        1,
        int(float(os.getenv("PROTO_MOBILE_INTENTION_RERANK_TOP_K", "5"))),
    )
    proto_mobile_intention_rerank_json_attempts = max(
        1,
        min(
            5,
            int(float(os.getenv("PROTO_MOBILE_INTENTION_RERANK_JSON_ATTEMPTS", "5"))),
        ),
    )
    proto_mobile_intention_rerank_low_confidence_policy = (
        os.getenv(
            "PROTO_MOBILE_INTENTION_RERANK_LOW_CONFIDENCE_POLICY",
            "fail_run",
        )
        .strip()
        .lower()
    )
    if (
        proto_mobile_intention_rerank_low_confidence_policy
        not in VALID_MOBILE_INTENTION_RERANK_LOW_CONFIDENCE_POLICIES
    ):
        raise ValueError(
            "PROTO_MOBILE_INTENTION_RERANK_LOW_CONFIDENCE_POLICY must be one of: "
            + ", ".join(sorted(VALID_MOBILE_INTENTION_RERANK_LOW_CONFIDENCE_POLICIES))
        )
    proto_mobile_intention_rerank_schedule_path = os.getenv(
        "PROTO_MOBILE_INTENTION_RERANK_SCHEDULE_PATH",
        "",
    ).strip()
    proto_mobile_intention_rerank_run_id = os.getenv(
        "PROTO_MOBILE_INTENTION_RERANK_RUN_ID",
        "",
    ).strip()
    proto_app_context_prior_path = os.getenv(
        "PROTO_APP_CONTEXT_PRIOR_PATH",
        "",
    ).strip()
    proto_task_opportunity_mapping_path = os.getenv(
        "PROTO_TASK_OPPORTUNITY_MAPPING_PATH",
        "",
    ).strip()
    proto_task_occurrence_gate_enabled = _parse_bool_env(
        "PROTO_TASK_OCCURRENCE_GATE_ENABLED",
        True,
    )
    proto_task_occurrence_prior_path = os.getenv(
        "PROTO_TASK_OCCURRENCE_PRIOR_PATH",
        DEFAULT_TASK_OCCURRENCE_PRIOR_PATH,
    ).strip()
    if proto_task_occurrence_gate_enabled and not proto_task_occurrence_prior_path:
        raise ValueError(
            "PROTO_TASK_OCCURRENCE_PRIOR_PATH is required when "
            "PROTO_TASK_OCCURRENCE_GATE_ENABLED=true"
        )
    proto_task_occurrence_gate_multiplier = float(
        os.getenv("PROTO_TASK_OCCURRENCE_GATE_MULTIPLIER", "1.0")
    )
    if proto_task_occurrence_gate_multiplier < 0.0:
        raise ValueError("PROTO_TASK_OCCURRENCE_GATE_MULTIPLIER must be >= 0")
    for artifact_name, artifact_path in (
        ("PROTO_APP_CONTEXT_PRIOR_PATH", proto_app_context_prior_path),
        ("PROTO_TASK_OPPORTUNITY_MAPPING_PATH", proto_task_opportunity_mapping_path),
    ):
        if artifact_path and "validation" in artifact_path.lower():
            raise ValueError(f"{artifact_name} must not point to validation data")
    if (
        proto_task_occurrence_gate_enabled
        and proto_task_occurrence_prior_path
        and "validation" in proto_task_occurrence_prior_path.lower()
    ):
        raise ValueError("PROTO_TASK_OCCURRENCE_PRIOR_PATH must not point to validation data")
    proto_outcome_model_mode = (
        os.getenv("PROTO_OUTCOME_MODEL_MODE", "rule_v1").strip().lower()
    )
    if proto_outcome_model_mode not in VALID_OUTCOME_MODEL_MODES:
        raise ValueError(
            "PROTO_OUTCOME_MODEL_MODE must be one of: "
            + ", ".join(sorted(VALID_OUTCOME_MODEL_MODES))
        )
    if (
        proto_outcome_model_mode
        in {"trajectory_shadow", "trajectory_bounded_online_mc"}
        and proto_llm_psychology_mode != "hybrid"
    ):
        raise ValueError(
            "PROTO_LLM_PSYCHOLOGY_MODE=hybrid is required when "
            "PROTO_OUTCOME_MODEL_MODE uses trajectory LLM"
        )
    proto_outcome_trajectory_prompt_version = os.getenv(
        "PROTO_OUTCOME_TRAJECTORY_PROMPT_VERSION",
        "trajectory_v1",
    ).strip()
    proto_outcome_trajectory_taxonomy_version = os.getenv(
        "PROTO_OUTCOME_TRAJECTORY_TAXONOMY_VERSION",
        "friction_taxonomy_v1",
    ).strip()
    proto_outcome_trajectory_alpha = max(
        0.0,
        min(1.0, float(os.getenv("PROTO_OUTCOME_TRAJECTORY_ALPHA", "0.10"))),
    )
    proto_outcome_trajectory_max_outcome_shift = max(
        0.0,
        min(
            1.0,
            float(os.getenv("PROTO_OUTCOME_TRAJECTORY_MAX_OUTCOME_SHIFT", "0.08")),
        ),
    )
    proto_outcome_trajectory_max_tvd = max(
        0.0,
        min(1.0, float(os.getenv("PROTO_OUTCOME_TRAJECTORY_MAX_TVD", "0.10"))),
    )
    proto_outcome_trajectory_min_confidence = max(
        0.0,
        min(
            1.0,
            float(os.getenv("PROTO_OUTCOME_TRAJECTORY_MIN_CONFIDENCE", "0.65")),
        ),
    )
    proto_outcome_trajectory_strict_schema = _parse_bool_env(
        "PROTO_OUTCOME_TRAJECTORY_STRICT_SCHEMA",
        True,
    )
    proto_outcome_trajectory_json_attempts = max(
        1,
        min(
            5,
            int(float(os.getenv("PROTO_OUTCOME_TRAJECTORY_JSON_ATTEMPTS", "5"))),
        ),
    )
    proto_outcome_trajectory_invalid_policy = (
        os.getenv("PROTO_OUTCOME_TRAJECTORY_INVALID_POLICY", "fail_run")
        .strip()
        .lower()
    )
    if (
        proto_outcome_trajectory_invalid_policy
        not in VALID_OUTCOME_TRAJECTORY_INVALID_POLICIES
    ):
        raise ValueError(
            "PROTO_OUTCOME_TRAJECTORY_INVALID_POLICY first version only supports: "
            + ", ".join(sorted(VALID_OUTCOME_TRAJECTORY_INVALID_POLICIES))
        )
    proto_huys_dayan_lite_controllability_mode = (
        os.getenv("PROTO_HUYS_DAYAN_LITE_CONTROLLABILITY_MODE", "off")
        .strip()
        .lower()
    )
    if (
        proto_huys_dayan_lite_controllability_mode
        not in VALID_HUYS_DAYAN_LITE_CONTROLLABILITY_MODES
    ):
        raise ValueError(
            "PROTO_HUYS_DAYAN_LITE_CONTROLLABILITY_MODE must be one of: "
            + ", ".join(sorted(VALID_HUYS_DAYAN_LITE_CONTROLLABILITY_MODES))
        )
    proto_huys_dayan_lite_confidence_k = max(
        1,
        int(float(os.getenv("PROTO_HUYS_DAYAN_LITE_CONFIDENCE_K", "6"))),
    )
    proto_huys_dayan_lite_min_action_updates = max(
        0,
        int(float(os.getenv("PROTO_HUYS_DAYAN_LITE_MIN_ACTION_UPDATES", "1"))),
    )
    proto_huys_dayan_lite_global_update_weight = max(
        0.0,
        min(
            1.0,
            float(os.getenv("PROTO_HUYS_DAYAN_LITE_GLOBAL_UPDATE_WEIGHT", "0.05")),
        ),
    )
    proto_huys_dayan_lite_rho = max(
        0.0,
        min(
            1.0,
            float(os.getenv("PROTO_HUYS_DAYAN_LITE_RHO", "1.0")),
        ),
    )
    proto_huys_dayan_lite_use_avoid_in_main_score = _parse_bool_env(
        "PROTO_HUYS_DAYAN_LITE_USE_AVOID_IN_MAIN_SCORE",
        False,
    )
    proto_huys_dayan_lite_weight_entropy = max(
        0.0,
        float(os.getenv("PROTO_HUYS_DAYAN_LITE_WEIGHT_ENTROPY", "0.25")),
    )
    proto_huys_dayan_lite_weight_contrast = max(
        0.0,
        float(os.getenv("PROTO_HUYS_DAYAN_LITE_WEIGHT_CONTRAST", "0.25")),
    )
    proto_huys_dayan_lite_weight_chi = max(
        0.0,
        float(os.getenv("PROTO_HUYS_DAYAN_LITE_WEIGHT_CHI", "0.50")),
    )
    proto_huys_dayan_lite_modulation_gate_threshold = max(
        0.0,
        min(
            1.0,
            float(
                os.getenv(
                    "PROTO_HUYS_DAYAN_LITE_MODULATION_GATE_THRESHOLD",
                    "0.50",
                )
            ),
        ),
    )
    proto_huys_dayan_lite_modulation_max_delta = max(
        0.0,
        min(
            1.0,
            float(os.getenv("PROTO_HUYS_DAYAN_LITE_MODULATION_MAX_DELTA", "0.25")),
        ),
    )
    proto_huys_dayan_lite_low_c_threshold = max(
        0.0,
        min(
            1.0,
            float(os.getenv("PROTO_HUYS_DAYAN_LITE_LOW_C_THRESHOLD", "0.45")),
        ),
    )
    proto_huys_dayan_lite_high_c_threshold = max(
        0.0,
        min(
            1.0,
            float(os.getenv("PROTO_HUYS_DAYAN_LITE_HIGH_C_THRESHOLD", "0.60")),
        ),
    )
    proto_support_ecology_mode = (
        os.getenv("PROTO_SUPPORT_ECOLOGY_MODE", "family_helper_llm")
        .strip()
        .lower()
    )
    if proto_support_ecology_mode not in VALID_SUPPORT_ECOLOGY_MODES:
        raise ValueError(
            "PROTO_SUPPORT_ECOLOGY_MODE must be one of: "
            + ", ".join(sorted(VALID_SUPPORT_ECOLOGY_MODES))
        )

    strategy_format = os.environ.get("PROTO_LLM_STRATEGY_PROMPT_FORMAT", "scored_example").strip()
    if strategy_format not in {"scored_example", "field_rules", "field_rules_no_priors"}:
        raise ValueError(f"Unknown strategy prompt format: {strategy_format!r}")
    return RuntimeConfig(
        experiment_mode=experiment_mode,
        world_batch=world_batch,
        parallel_group_name=parallel_group_name,
        proto_llm_psychology_mode=proto_llm_psychology_mode,
        proto_llm_task_appraisal_enabled=proto_llm_task_appraisal_enabled,
        proto_llm_event_appraisal_enabled=proto_llm_event_appraisal_enabled,
        proto_llm_daily_reflection_enabled=proto_llm_daily_reflection_enabled,
        proto_llm_strategy_deliberation_enabled=proto_llm_strategy_deliberation_enabled,
        proto_llm_strategy_prompt_format=strategy_format,
        proto_llm_stage_interview_enabled=proto_llm_stage_interview_enabled,
        proto_llm_final_interview_enabled=proto_llm_final_interview_enabled,
        proto_llm_psychology_min_confidence=proto_llm_psychology_min_confidence,
        proto_llm_psychology_timeout=proto_llm_psychology_timeout,
        proto_llm_psychology_retries=proto_llm_psychology_retries,
        proto_llm_psychology_cache_enabled=proto_llm_psychology_cache_enabled,
        proto_llm_uncontrollability_mode=proto_llm_uncontrollability_mode,
        proto_llm_uncontrollability_min_confidence=proto_llm_uncontrollability_min_confidence,
        proto_llm_uncontrollability_max_shift=proto_llm_uncontrollability_max_shift,
        proto_llm_uncontrollability_timeout=proto_llm_uncontrollability_timeout,
        proto_llm_uncontrollability_retries=proto_llm_uncontrollability_retries,
        proto_llm_uncontrollability_cache_enabled=proto_llm_uncontrollability_cache_enabled,
        proto_helplessness_update_mode=proto_helplessness_update_mode,
        proto_h_update_calibration_mode=proto_h_update_calibration_mode,
        proto_h_update_negative_scale=proto_h_update_negative_scale,
        proto_h_update_damping_strength=proto_h_update_damping_strength,
        proto_h_update_damping_power=proto_h_update_damping_power,
        proto_h_update_damping_floor=proto_h_update_damping_floor,
        proto_h_update_daily_harm_cap=proto_h_update_daily_harm_cap,
        proto_scope_spillover_beta=proto_scope_spillover_beta,
        proto_scope_spillover_threshold=proto_scope_spillover_threshold,
        proto_scope_spillover_sigma=proto_scope_spillover_sigma,
        proto_stream_episode_recording_enabled=proto_stream_episode_recording_enabled,
        proto_stream_task_appraisal_retrieval_enabled=proto_stream_task_appraisal_retrieval_enabled,
        proto_stream_attribution_retrieval_enabled=proto_stream_attribution_retrieval_enabled,
        proto_bayesian_control_audit_enabled=proto_bayesian_control_audit_enabled,
        proto_bayesian_control_rho=proto_bayesian_control_rho,
        proto_bayesian_control_weight=proto_bayesian_control_weight,
        proto_bayesian_policy_lite_mode=proto_bayesian_policy_lite_mode,
        proto_bayesian_policy_lite_tau=proto_bayesian_policy_lite_tau,
        proto_bayesian_policy_lite_confidence_k=proto_bayesian_policy_lite_confidence_k,
        proto_bayesian_policy_lite_rho=proto_bayesian_policy_lite_rho,
        proto_bayesian_policy_lite_weight=proto_bayesian_policy_lite_weight,
        proto_bayesian_policy_lite_utility_profile=(
            proto_bayesian_policy_lite_utility_profile
        ),
        proto_bayesian_policy_lite_gate_threshold=(
            proto_bayesian_policy_lite_gate_threshold
        ),
        proto_bayesian_policy_lite_entropy_threshold=(
            proto_bayesian_policy_lite_entropy_threshold
        ),
        proto_bayesian_policy_lite_max_delta=proto_bayesian_policy_lite_max_delta,
        proto_bayesian_policy_lite_prob_floor=proto_bayesian_policy_lite_prob_floor,
        proto_bayesian_policy_lite_reference_mode=(
            proto_bayesian_policy_lite_reference_mode
        ),
        proto_bayesian_policy_lite_lambda_llm=proto_bayesian_policy_lite_lambda_llm,
        proto_bayesian_policy_lite_min_llm_confidence=(
            proto_bayesian_policy_lite_min_llm_confidence
        ),
        proto_task_entry_mode=proto_task_entry_mode,
        proto_needs_sees_actionable_tasks=_parse_bool_env("PROTO_NEEDS_SEES_ACTIONABLE_TASKS"),
        proto_goal_continuity=goal_continuity,
        proto_pending_review_policy=pending_review_policy,
        proto_hourly_confidence_contract=confidence_contract,
        proto_noticeboard_target_contract=noticeboard_contract,
        proto_task_phone_policy=task_phone_policy,
        proto_hourly_intention_mode=hourly_intention_mode,
        proto_hourly_intention_max_defer_hours=max_defer_hours,
        proto_retry_review_version=retry_review_version,
        proto_paired_environment_seed=paired_seed,
        proto_scheduled_login_hour=proto_scheduled_login_hour,
        proto_scheduled_login_scenario=login_scenario,
        proto_login_difficulty_arm=login_difficulty_arm,
        proto_app_entry_replay_bundle_path=proto_app_entry_replay_bundle_path,
        proto_app_entry_replay_device_path=proto_app_entry_replay_device_path,
        proto_app_entry_replay_days=proto_app_entry_replay_days,
        proto_app_entry_needs_prompt_version=proto_app_entry_needs_prompt_version,
        proto_app_entry_phone_use_needs_version=phone_use_needs_version,
        proto_hourly_evidence_mode=evidence_mode,
        proto_app_entry_plan_prompt_version=proto_app_entry_plan_prompt_version,
        proto_app_entry_rollout_json_attempts=proto_app_entry_rollout_json_attempts,
        proto_app_entry_rollout_min_confidence=proto_app_entry_rollout_min_confidence,
        proto_app_entry_rollout_top_k=proto_app_entry_rollout_top_k,
        proto_app_entry_rollout_max_exposures=proto_app_entry_rollout_max_exposures,
        proto_mobile_intention_calibration_path=(
            proto_mobile_intention_calibration_path
        ),
        proto_mobile_intention_mapping_path=proto_mobile_intention_mapping_path,
        proto_mobile_intention_confidence_threshold=(
            proto_mobile_intention_confidence_threshold
        ),
        proto_mobile_intention_eval_interval_minutes=(
            proto_mobile_intention_eval_interval_minutes
        ),
        proto_mobile_intention_world_neutral=proto_mobile_intention_world_neutral,
        proto_mobile_intention_llm_prompt_version=(
            proto_mobile_intention_llm_prompt_version
        ),
        proto_mobile_intention_llm_min_confidence=(
            proto_mobile_intention_llm_min_confidence
        ),
        proto_mobile_intention_rerank_top_k=proto_mobile_intention_rerank_top_k,
        proto_mobile_intention_rerank_json_attempts=(
            proto_mobile_intention_rerank_json_attempts
        ),
        proto_mobile_intention_rerank_low_confidence_policy=(
            proto_mobile_intention_rerank_low_confidence_policy
        ),
        proto_mobile_intention_rerank_schedule_path=(
            proto_mobile_intention_rerank_schedule_path
        ),
        proto_mobile_intention_rerank_run_id=(
            proto_mobile_intention_rerank_run_id
        ),
        proto_app_context_prior_path=proto_app_context_prior_path,
        proto_task_opportunity_mapping_path=proto_task_opportunity_mapping_path,
        proto_task_occurrence_gate_enabled=proto_task_occurrence_gate_enabled,
        proto_task_occurrence_prior_path=proto_task_occurrence_prior_path,
        proto_task_occurrence_gate_multiplier=proto_task_occurrence_gate_multiplier,
        proto_outcome_model_mode=proto_outcome_model_mode,
        proto_outcome_trajectory_prompt_version=(
            proto_outcome_trajectory_prompt_version
        ),
        proto_outcome_trajectory_taxonomy_version=(
            proto_outcome_trajectory_taxonomy_version
        ),
        proto_outcome_trajectory_alpha=proto_outcome_trajectory_alpha,
        proto_outcome_trajectory_max_outcome_shift=(
            proto_outcome_trajectory_max_outcome_shift
        ),
        proto_outcome_trajectory_max_tvd=proto_outcome_trajectory_max_tvd,
        proto_outcome_trajectory_min_confidence=(
            proto_outcome_trajectory_min_confidence
        ),
        proto_outcome_trajectory_strict_schema=(
            proto_outcome_trajectory_strict_schema
        ),
        proto_outcome_trajectory_json_attempts=(
            proto_outcome_trajectory_json_attempts
        ),
        proto_outcome_trajectory_invalid_policy=(
            proto_outcome_trajectory_invalid_policy
        ),
        proto_huys_dayan_lite_controllability_mode=(
            proto_huys_dayan_lite_controllability_mode
        ),
        proto_huys_dayan_lite_confidence_k=proto_huys_dayan_lite_confidence_k,
        proto_huys_dayan_lite_min_action_updates=(
            proto_huys_dayan_lite_min_action_updates
        ),
        proto_huys_dayan_lite_global_update_weight=(
            proto_huys_dayan_lite_global_update_weight
        ),
        proto_huys_dayan_lite_rho=proto_huys_dayan_lite_rho,
        proto_huys_dayan_lite_use_avoid_in_main_score=(
            proto_huys_dayan_lite_use_avoid_in_main_score
        ),
        proto_huys_dayan_lite_weight_entropy=(
            proto_huys_dayan_lite_weight_entropy
        ),
        proto_huys_dayan_lite_weight_contrast=(
            proto_huys_dayan_lite_weight_contrast
        ),
        proto_huys_dayan_lite_weight_chi=proto_huys_dayan_lite_weight_chi,
        proto_huys_dayan_lite_modulation_gate_threshold=(
            proto_huys_dayan_lite_modulation_gate_threshold
        ),
        proto_huys_dayan_lite_modulation_max_delta=(
            proto_huys_dayan_lite_modulation_max_delta
        ),
        proto_huys_dayan_lite_low_c_threshold=(
            proto_huys_dayan_lite_low_c_threshold
        ),
        proto_huys_dayan_lite_high_c_threshold=(
            proto_huys_dayan_lite_high_c_threshold
        ),
        proto_support_ecology_mode=proto_support_ecology_mode,
    )
