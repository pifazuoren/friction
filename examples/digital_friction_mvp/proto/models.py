from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

TaskFamily = Literal[
    "navigation_service_location",
    "account_login_verification",
    "information_search_judgment",
    "profile_form_upload",
    "service_application_submission",
    "payment_risk_confirmation",
]

FrictionType = Literal[
    "verification",
    "form_complexity",
    "payment_risk_popup",
    "information_overload",
]

AttemptStrategyType = Literal[
    "attempt_self",
    "seek_help_then_attempt",
    "avoid",
    "abandon_midway",
]

OutcomeType = Literal[
    "success_self",
    "success_with_help",
    "failure_after_attempt",
    "failure_even_with_help",
    "abandon_midway",
    "avoid_without_attempt",
]

EventAttributionLocus = Literal[
    "self",
    "mixed",
    "situation",
    "not_applicable",
]

EventAttributionStability = Literal[
    "transient",
    "mixed",
    "stable",
    "not_applicable",
]

EventAttributionScope = Literal[
    "task_specific",
    "mixed",
    "family_generalizing",
    "not_applicable",
]


@dataclass(slots=True)
class DigitalTask:
    task_id: str
    task_family: TaskFamily
    friction_type: FrictionType
    difficulty: float
    need_type: str
    support_sensitivity: float
    assigned_tick: int
    defer_count: int = 0
    visible_description: str | None = None
    location_information_source: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        # Existing tasks use the family description. Preserve their archived wire format.
        if self.visible_description is None:
            del payload["visible_description"]
        if self.location_information_source is None:
            del payload["location_information_source"]
        return payload

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "DigitalTask":
        return cls(
            task_id=str(payload.get("task_id", "")),
            task_family=str(payload.get("task_family", "navigation_service_location")),  # type: ignore[arg-type]
            friction_type=str(payload.get("friction_type", "verification")),  # type: ignore[arg-type]
            difficulty=float(payload.get("difficulty", 0.5)),
            need_type=str(payload.get("need_type", "daily_task")),
            support_sensitivity=float(payload.get("support_sensitivity", 0.5)),
            assigned_tick=int(payload.get("assigned_tick", 0)),
            defer_count=int(payload.get("defer_count", 0)),
            visible_description=payload.get("visible_description"),
            location_information_source=payload.get("location_information_source"),
        )


@dataclass(slots=True)
class AttemptStrategy:
    strategy_type: AttemptStrategyType
    support_requested: bool = False
    rationale: str = ""
    weights: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class AttemptOutcome:
    outcome_type: OutcomeType
    success: bool
    help_used: bool
    negative_feedback: bool
    support_quality: int
    event_level_uncontrollability: int
    friction_tier: int
    success_probability: float
    abandon_probability: float
    note: str = ""
    rule_event_level_uncontrollability: int = 0
    uncontrollability_source: str = "rule"
    uncontrollability_llm_value: int | None = None
    uncontrollability_llm_confidence: float = 0.0
    uncontrollability_llm_reason: str = ""
    uncontrollability_status: str = "not_called"
    uncontrollability_cache_hit: bool = False
    avoid_reason: str = "not_applicable"
    avoid_reason_source: str = "not_applicable"
    avoid_reason_confidence: float = 0.0
    avoid_reason_note: str = ""
    support_mode: str = "not_applicable"
    support_mode_source: str = "not_applicable"
    support_response_json: str = ""
    support_ecology_status: str = "off"
    helper_agent_id: int = -1
    event_attribution_locus: EventAttributionLocus = "not_applicable"
    event_attribution_stability: EventAttributionStability = "not_applicable"
    event_attribution_scope: EventAttributionScope = "not_applicable"
    event_attribution_scope_amplitude: float = 0.0
    event_attribution_explanation: str = ""
    event_attribution_confidence: float = 0.0
    event_attribution_source: str = "not_applicable"
    event_attribution_status: str = "not_called"
    event_attribution_cache_hit: bool = False
    scope_spillover_total: float = 0.0
    scope_spillover_targets_json: str = ""
    outcome_model_mode: str = "rule_v1"
    trajectory_status: str = "not_called"
    trajectory_confidence: float = 0.0
    trajectory_prompt_version: str = ""
    trajectory_taxonomy_version: str = ""
    trajectory_friction_points_json: str = ""
    trajectory_tendency_json: str = ""
    rule_distribution_json: str = ""
    final_distribution_json: str = ""
    trajectory_alpha_effective: float = 0.0
    trajectory_tvd_from_rule: float = 0.0
    trajectory_invalid_reason: str = ""
    trajectory_json_attempts_configured: int = 1
    trajectory_json_attempts_used: int = 1
    probability_audit_json: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class OutcomeAppraisalResult:
    mode: str
    status: str
    source: str
    confidence: float
    reason: str
    cache_hit: bool
    perceived_task_difficulty: float
    perceived_task_risk: float
    felt_control: float
    expected_help_effectiveness: float
    task_value: float
    effective_helplessness: float
    task_self_efficacy: float
    controllable_success_memory: float
    recent_negative_feedback_ratio: float
    recent_same_task_failure_count: int
    recent_failure_pressure: float
    friction_tier: int
    difficulty_pressure: float
    risk_pressure: float
    control_deficit: float
    efficacy_deficit: float
    support_effective_quality: float
    abandonment_pressure: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class HelplessnessUpdateInput:
    helplessness_now: float
    outcome_type: OutcomeType
    consecutive_failures: int
    support_quality: int
    event_level_uncontrollability: int
    task_self_efficacy: float
    felt_control: float
    expected_help_effectiveness: float
    avoid_reason: str
    controllable_success_memory: float
    support_mode: str
    helplessness_update_mode: str = "rule_v1"
    event_attribution_locus: EventAttributionLocus = "not_applicable"
    event_attribution_stability: EventAttributionStability = "not_applicable"
    event_attribution_scope: EventAttributionScope = "not_applicable"
    event_attribution_confidence: float = 0.0
    h_update_calibration_mode: str = "original_v2"
    h_update_negative_scale: float = 1.0
    h_update_damping_strength: float = 0.45
    h_update_damping_power: float = 1.0
    h_update_damping_floor: float = 0.55
    h_update_daily_harm_cap: float = 0.0
    h_update_daily_harm_used_before: float = 0.0


@dataclass(slots=True)
class HelplessnessUpdateResult:
    helplessness_before: float
    helplessness_after: float
    delta: float
    base_delta: float
    uncontrollability_delta: float
    efficacy_loss_term: float
    recovery_bonus: float
    mastery_recovery_term: float
    raw_delta_before_damping: float
    damping_factor: float
    avoid_reason_multiplier: float
    controllable_success_protection: float
    next_consecutive_failures: int
    mode: str = "rule_v1"
    status: str = "ok"
    base_failure_signal: float = 0.0
    noncontingency_harm: float = 0.0
    self_efficacy_harm: float = 0.0
    affective_distress_harm: float = 0.0
    attribution_multiplier: float = 1.0
    attribution_recovery_multiplier: float = 1.0
    rule_fallback_reason: str = ""
    calibration_mode_configured: str = "not_applicable"
    calibration_mode_effective: str = "not_applicable"
    negative_scale: float = 1.0
    damping_formula: str = "linear_v1"
    damping_strength: float = 0.45
    damping_power: float = 1.0
    damping_floor: float = 0.55
    delta_before_daily_cap: float = 0.0
    daily_harm_cap: float = 0.0
    daily_harm_used_before: float = 0.0
    daily_harm_remaining_before: float = 0.0
    daily_cap_applied: bool = False
    delta_after_daily_cap: float = 0.0
    daily_harm_used_after: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class EventAttributionResult:
    mode: str
    status: str
    source: str
    event_attribution_locus: EventAttributionLocus
    event_attribution_stability: EventAttributionStability
    event_attribution_scope: EventAttributionScope
    event_attribution_scope_amplitude: float
    event_attribution_explanation: str
    judge_confidence: float
    cache_hit: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class TaskDomainState:
    task_self_efficacy: float
    controllable_success_memory: float = 0.0
    dominant_attribution_stability: str = "mixed"
    dominant_attribution_scope: str = "task_specific"
    recent_stable_attribution_ratio: float = 0.0
    recent_scope_amplitude_ema: float = 0.0
    attribution_summary: str = ""
    attempt_count: int = 0
    success_count: int = 0
    failure_count: int = 0
    avoid_count: int = 0
    same_task_failure_streak: int = 0
    recent_negative_feedback_ema: float = 0.0
    last_outcome: str = ""
    last_updated_day: int = -1

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: dict[str, Any] | None) -> "TaskDomainState":
        payload = payload or {}
        return cls(
            task_self_efficacy=float(payload.get("task_self_efficacy", 50.0)),
            controllable_success_memory=float(
                payload.get("controllable_success_memory", 0.0)
            ),
            dominant_attribution_stability=str(
                payload.get("dominant_attribution_stability", "mixed")
            ),
            dominant_attribution_scope=str(
                payload.get("dominant_attribution_scope", "task_specific")
            ),
            recent_stable_attribution_ratio=float(
                payload.get("recent_stable_attribution_ratio", 0.0)
            ),
            recent_scope_amplitude_ema=float(
                payload.get(
                    "recent_scope_amplitude_ema",
                    payload.get("recent_generalizing_attribution_ratio", 0.0),
                )
            ),
            attribution_summary=str(payload.get("attribution_summary", "")),
            attempt_count=int(payload.get("attempt_count", 0)),
            success_count=int(payload.get("success_count", 0)),
            failure_count=int(payload.get("failure_count", 0)),
            avoid_count=int(payload.get("avoid_count", 0)),
            same_task_failure_streak=int(payload.get("same_task_failure_streak", 0)),
            recent_negative_feedback_ema=float(
                payload.get("recent_negative_feedback_ema", 0.0)
            ),
            last_outcome=str(payload.get("last_outcome", "")),
            last_updated_day=int(payload.get("last_updated_day", -1)),
        )


@dataclass(slots=True)
class HelpEffectState:
    help_attempt_count: int = 0
    help_success_count: int = 0
    help_failure_count: int = 0
    help_success_rate_smoothed: float = 0.5

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: dict[str, Any] | None) -> "HelpEffectState":
        payload = payload or {}
        return cls(
            help_attempt_count=int(payload.get("help_attempt_count", 0)),
            help_success_count=int(payload.get("help_success_count", 0)),
            help_failure_count=int(payload.get("help_failure_count", 0)),
            help_success_rate_smoothed=float(
                payload.get("help_success_rate_smoothed", 0.5)
            ),
        )


@dataclass(slots=True)
class RecentEpisode:
    day: int | None
    task_family: TaskFamily
    strategy_type: AttemptStrategyType
    outcome_type: OutcomeType
    avoid_reason: str
    help_used: bool
    help_source: str
    negative_feedback: bool
    event_level_uncontrollability: int
    helplessness_delta: float
    episode_id: str = ""
    task_id: str = ""
    tick_seconds: float | None = None
    hour: int | None = None
    requested_strategy_type: str = ""
    support_mode: str = ""
    support_request_id: str = ""
    support_delivery_status: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @staticmethod
    def known_time(value: Any) -> float | None:
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return number if math.isfinite(number) and number >= 0 else None

    @classmethod
    def from_dict(cls, payload: dict[str, Any] | None) -> "RecentEpisode":
        payload = payload or {}
        day = cls.known_time(payload.get("day"))
        hour = cls.known_time(payload.get("hour"))
        return cls(
            day=int(day) if day is not None and day.is_integer() else None,
            task_family=str(payload.get("task_family") or ""),  # type: ignore[arg-type]
            strategy_type=str(payload.get("strategy_type") or payload.get("strategy") or ""),  # type: ignore[arg-type]
            outcome_type=str(payload.get("outcome_type") or payload.get("outcome") or ""),  # type: ignore[arg-type]
            avoid_reason=str(payload.get("avoid_reason", "not_applicable")),
            help_used=bool(payload.get("help_used", False)),
            help_source=str(payload.get("help_source", "none")),
            negative_feedback=bool(payload.get("negative_feedback", False)),
            event_level_uncontrollability=int(
                payload.get("event_level_uncontrollability", 0)
            ),
            helplessness_delta=float(payload.get("helplessness_delta", 0.0)),
            episode_id=str(payload.get("episode_id") or ""),
            task_id=str(payload.get("task_id") or ""),
            tick_seconds=cls.known_time(payload.get("tick_seconds")),
            hour=int(hour) if hour is not None and hour.is_integer() and hour < 24 else None,
            requested_strategy_type=str(payload.get("requested_strategy_type") or ""),
            support_mode=str(payload.get("support_mode") or ""),
            support_request_id=str(payload.get("support_request_id") or ""),
            support_delivery_status=str(payload.get("support_delivery_status") or ""),
        )


@dataclass(slots=True)
class MemoryFeatures:
    effective_helplessness: float
    task_self_efficacy: float
    controllable_success_memory: float
    task_specific_pressure: float
    help_success_rate_smoothed: float
    help_confidence_bonus: float
    recent_negative_feedback_ratio: float
    recent_avoid_ratio: float
    recent_help_seek_ratio: float
    recent_same_task_failure_count: int
    recent_failure_pressure: float
    emotion_pressure: float = 0.0
    task_appraisal_shift: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class DigitalEmotionState:
    anxiety: float = 4.0
    frustration: float = 3.0
    relief: float = 2.0
    confidence: float = 5.0
    last_updated_day: int = -1

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: dict[str, Any] | None) -> "DigitalEmotionState":
        payload = payload or {}
        return cls(
            anxiety=float(payload.get("anxiety", 4.0)),
            frustration=float(payload.get("frustration", 3.0)),
            relief=float(payload.get("relief", 2.0)),
            confidence=float(payload.get("confidence", 5.0)),
            last_updated_day=int(payload.get("last_updated_day", -1)),
        )


@dataclass(slots=True)
class EventAppraisalResult:
    mode: str
    status: str
    source: str
    confidence: float
    reason: str
    cache_hit: bool
    emotion_before: dict[str, float]
    rule_after: dict[str, float]
    llm_after: dict[str, float] | None
    final_after: dict[str, float]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class TaskAppraisalResult:
    mode: str
    status: str
    source: str
    confidence: float
    reason: str
    cache_hit: bool
    perceived_task_difficulty: float = 50.0
    perceived_task_risk: float = 50.0
    felt_control: float = 50.0
    expected_help_effectiveness: float = 50.0
    task_value: float = 50.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: dict[str, Any] | None) -> "TaskAppraisalResult":
        payload = payload or {}
        return cls(
            mode=str(payload.get("mode", "off")),
            status=str(payload.get("status", "disabled")),
            source=str(payload.get("source", "rule")),
            confidence=float(payload.get("confidence", 0.0)),
            reason=str(payload.get("reason", "")),
            cache_hit=bool(payload.get("cache_hit", False)),
            perceived_task_difficulty=float(
                payload.get("perceived_task_difficulty", 50.0)
            ),
            perceived_task_risk=float(payload.get("perceived_task_risk", 50.0)),
            felt_control=float(payload.get("felt_control", 50.0)),
            expected_help_effectiveness=float(
                payload.get("expected_help_effectiveness", 50.0)
            ),
            task_value=float(payload.get("task_value", 50.0)),
        )


@dataclass(slots=True)
class DailyReflection:
    day: int
    dominant_task_family: str
    help_effective: bool
    mastery_signal: str
    text: str
    confidence: float = 0.0
    source: str = "rule"
    status: str = "not_called"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: dict[str, Any] | None) -> "DailyReflection":
        payload = payload or {}
        return cls(
            day=int(payload.get("day", -1)),
            dominant_task_family=str(payload.get("dominant_task_family", "")),
            help_effective=bool(payload.get("help_effective", False)),
            mastery_signal=str(payload.get("mastery_signal", "mixed")),
            text=str(payload.get("text", "")),
            confidence=float(payload.get("confidence", 0.0)),
            source=str(payload.get("source", "rule")),
            status=str(payload.get("status", "not_called")),
        )


@dataclass(slots=True)
class StrategyDeliberationResult:
    mode: str
    status: str
    source: str
    confidence: float
    reason: str
    cache_hit: bool
    dominant_strategy: str = ""
    attempt_self_score: float = 0.0
    seek_help_score: float = 0.0
    avoid_score: float = 0.0
    rule_weights: dict[str, float] = field(default_factory=dict)
    llm_weights: dict[str, float] | None = None
    final_weights: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(
        cls, payload: dict[str, Any] | None
    ) -> "StrategyDeliberationResult":
        payload = payload or {}
        rule_weights = (
            {
                str(key): float(value)
                for key, value in payload.get("rule_weights", {}).items()
            }
            if isinstance(payload.get("rule_weights"), dict)
            else {}
        )
        llm_weights = (
            {
                str(key): float(value)
                for key, value in payload.get("llm_weights", {}).items()
            }
            if isinstance(payload.get("llm_weights"), dict)
            else None
        )
        final_weights = (
            {
                str(key): float(value)
                for key, value in payload.get("final_weights", {}).items()
            }
            if isinstance(payload.get("final_weights"), dict)
            else {}
        )
        return cls(
            mode=str(payload.get("mode", "off")),
            status=str(payload.get("status", "disabled")),
            source=str(payload.get("source", "rule")),
            confidence=float(payload.get("confidence", 0.0)),
            reason=str(payload.get("reason", "")),
            cache_hit=bool(payload.get("cache_hit", False)),
            dominant_strategy=str(payload.get("dominant_strategy", "")),
            attempt_self_score=float(payload.get("attempt_self_score", 0.0)),
            seek_help_score=float(payload.get("seek_help_score", 0.0)),
            avoid_score=float(payload.get("avoid_score", 0.0)),
            rule_weights=rule_weights,
            llm_weights=llm_weights,
            final_weights=final_weights,
        )


@dataclass(slots=True)
class StageInterviewResult:
    stage_name: str
    stage_index: int
    main_difficulty_source: str
    support_comment: str
    future_intention: str
    short_quote: str
    confidence: float = 0.0
    source: str = "rule"
    status: str = "not_called"
    raw_answer: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: dict[str, Any] | None) -> "StageInterviewResult":
        payload = payload or {}
        return cls(
            stage_name=str(payload.get("stage_name", "")),
            stage_index=int(payload.get("stage_index", 0)),
            main_difficulty_source=str(payload.get("main_difficulty_source", "")),
            support_comment=str(payload.get("support_comment", "")),
            future_intention=str(payload.get("future_intention", "")),
            short_quote=str(payload.get("short_quote", "")),
            confidence=float(payload.get("confidence", 0.0)),
            source=str(payload.get("source", "rule")),
            status=str(payload.get("status", "not_called")),
            raw_answer=str(payload.get("raw_answer", "")),
        )


@dataclass(slots=True)
class FinalInterviewResult:
    overall_trajectory: str
    main_barrier: str
    support_takeaway: str
    future_orientation: str
    short_quote: str
    confidence: float = 0.0
    source: str = "rule"
    status: str = "not_called"
    raw_answer: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: dict[str, Any] | None) -> "FinalInterviewResult":
        payload = payload or {}
        return cls(
            overall_trajectory=str(payload.get("overall_trajectory", "")),
            main_barrier=str(payload.get("main_barrier", "")),
            support_takeaway=str(payload.get("support_takeaway", "")),
            future_orientation=str(payload.get("future_orientation", "")),
            short_quote=str(payload.get("short_quote", "")),
            confidence=float(payload.get("confidence", 0.0)),
            source=str(payload.get("source", "rule")),
            status=str(payload.get("status", "not_called")),
            raw_answer=str(payload.get("raw_answer", "")),
        )
