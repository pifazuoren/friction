from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import os
import random
import re
from pathlib import Path
from typing import Any

from agentsociety.cityagent import SocietyAgent
from config_runtime import RuntimeConfig, load_runtime_config

from .attempt_strategy import choose_attempt_strategy, compute_rule_strategy_weights
from .attribution_inference import infer_event_attribution
from .llm_trace import LLMRunInterrupted, TraceWriteError, bind_trace_context, trace_record, traced_agent_tick
from .bayesian_control import update_bayesian_control_memory
from .bayesian_controllability_lite import (
    apply_controllability_gated_modulation,
    combine_huys_dayan_lite_audits,
    compute_huys_dayan_lite_after_event_audit,
    compute_huys_dayan_lite_before_event_audit,
)
from .bayesian_policy_lite import (
    build_semantic_reference_policy,
    combine_bayesian_policy_audits,
    compute_bayesian_policy_shadow,
    update_bayesian_policy_memory,
)
from .compat import apply_compatibility_updates
from .app_entry import NOTICEBOARD_TARGET_CONTRACT, RESIDENT_DECISION_PLAN_VERSION
from .app_entry.bundle import HourlyAppEntryBundle
from .app_entry.bundle_loader import simulation_day_to_talkingdata_day
from .app_entry.habit_memory import (
    append_context_only_row,
    update_habit_memory_from_bundle,
)
from .app_entry.rollout import AppEntryRolloutResult, run_app_entry_rollout_hour
from .app_entry.snapshot import (
    build_day4_replay_snapshot,
    should_create_day4_replay_snapshot,
)
from .experience_memory import (
    extract_memory_features,
    update_experience_memory,
)
from .models import DigitalTask, HelplessnessUpdateInput
from .llm_psychology import (
    _extract_json_object,
    _query_json_payload,
    maybe_generate_daily_reflection,
    reflection_for_decision,
    prepare_digital_emotion_state_for_day,
    resolve_event_appraisal,
    resolve_final_interview,
    resolve_stage_interview,
    resolve_strategy_deliberation,
    resolve_task_appraisal,
    resolve_trajectory_appraisal,
)
from .hourly_intention import IntentionLedger, opportunity_id_for_task
from .logical_clock import is_proto_logical_clock_enabled, monotonic_sim_hour
from .memory.packet import (
    build_relevant_mastery_summary as _build_relevant_mastery_summary,
    build_task_relevant_memory_packet as _build_task_relevant_memory_packet,
    extract_cross_task_event_tail as _extract_cross_task_event_tail,
    extract_event_log_episodes,
    extract_same_task_event_tail as _extract_same_task_event_tail,
    remember_plan_episode,
    support_snapshot_for_task as _support_snapshot_for_task,
)
from .psychology.helplessness import apply_helplessness_update
from .support.preference import resolve_requested_support_style
from .support.routing import dispatch_family_support_request
from .support.protocol import (
    SupportRequest,
    SupportResponse,
    SupportTechnicalError,
    classify_support_delivery,
)
from .task_flow.outcome import (
    execution_strategy_for_support,
    infer_avoid_reason,
    infer_support_mode,
    resolve_attempt_outcome,
    support_quality_from_env,
)
from .profile_buckets import age_bucket, persona_bucket
from .retry_review import PERSISTENT_RETRY_REVIEW_VERSION, choose_retry_review
from .runtime import (
    assign_task_with_entry_decision,
    build_stage_transition_updates,
    build_task_surface_updates,
    clear_task_surface_updates,
    scheduled_login_difficulty_delta,
    scheduled_login_for_day,
)
from .state_schema import build_proto_status_attributes
from .task_assignment import (
    MobileEntryDecision,
    app_context_candidate_hash,
    decode_task,
    encode_task,
    failed_rollout_entry_decision,
    is_task_window_tick,
    mobile_intention_candidate_hash,
    skipped_mobile_entry_decision,
    top_app_context_candidates,
    top_mobile_intention_candidates,
)
from .uncontrollability_calibrator import calibrate_uncontrollability


_STAGE_INTERVIEW_MARKER = re.compile(
    r"^\[PROTO_STAGE_INTERVIEW_V1\]\[stage=(?P<stage_name>[^\]]+)\]\[index=(?P<stage_index>\d+)\]"
)
_FINAL_INTERVIEW_MARKER = "[PROTO_FINAL_INTERVIEW_V1]"
_SURVEY_SUMMARY_FIELDS = (
    "survey_helplessness_index",
    "survey_withdrawal_index",
    "survey_self_efficacy_index",
    "survey_support_index",
    "survey_usefulness_index",
    "survey_anxiety_index",
)
_MOBILE_ENTRY_LLM_SHADOW_KEYS = {
    "selected_mobile_intention",
    "confidence",
    "reason",
}
_APP_CONTEXT_LLM_RERANK_KEYS = {
    "selected_app_context",
    "confidence",
    "reason",
}
SUPPORT_HELPER_REGISTRY_ATTRIBUTE = "_support_helper_registry"


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        if value is None:
            return default
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _clamp(value: float, lower: float = 0.0, upper: float = 100.0) -> float:
    return max(lower, min(upper, float(value)))


def _compact_status_text(value: Any, default: str = "unknown") -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text or default


def _compact_status_note(
    value: Any,
    *,
    default: str = "unknown",
    max_chars: int = 160,
) -> str:
    text = _compact_status_text(value, default=default)
    if len(text) > max_chars:
        text = text[:max_chars].rstrip()
    return text or default


def _stream_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _stream_bool(value: Any) -> str:
    return "true" if bool(value) else "false"


def _stream_uncontrollability(value: Any) -> str:
    normalized = max(0.0, min(1.0, _safe_float(value) / 2.0))
    return f"{normalized:.2f}"


def _stream_task_label(task_family: Any) -> str:
    labels = {
        "navigation_service_location": "navigation and service location",
        "account_login_verification": "account login and identity verification",
        "information_search_judgment": "information search and judgment",
        "profile_form_upload": "profile forms and material upload",
        "service_application_submission": "service application and submission",
        "payment_risk_confirmation": "payment and risk confirmation",
    }
    task_family_text = str(task_family or "")
    return labels.get(task_family_text, task_family_text.replace("_", " "))


def _stream_packet_hash(text: str) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()[:16]


def _stream_search_count(text: str) -> int:
    if not text or str(text).strip() == "Nothing":
        return 0
    return sum(1 for line in str(text).splitlines() if line.strip().startswith("- ["))


def _sanitize_mobile_entry_shadow(
    payload: Any,
    *,
    allowed_intentions: set[str],
    min_confidence: float,
) -> tuple[dict[str, Any] | None, str]:
    if not isinstance(payload, dict):
        return None, "invalid_schema"
    selected = str(payload.get("selected_mobile_intention", "")).strip()
    if selected not in allowed_intentions:
        return None, "out_of_set_intention"
    confidence = _clamp(
        _safe_float(payload.get("confidence"), 0.0),
        0.0,
        1.0,
    )
    reason = _compact_status_note(payload.get("reason", ""), default="", max_chars=120)
    return (
        {
            "selected_mobile_intention": selected,
            "confidence": confidence,
            "reason": reason,
        },
        "ok",
    )


def _sanitize_app_context_rerank(
    payload: Any,
    *,
    allowed_contexts: set[str],
    min_confidence: float,
) -> tuple[dict[str, Any] | None, str]:
    if not isinstance(payload, dict):
        return None, "invalid_schema"
    selected = str(payload.get("selected_app_context", "")).strip()
    if selected not in allowed_contexts:
        return None, "out_of_set_app_context"
    confidence = _clamp(
        _safe_float(payload.get("confidence"), 0.0),
        0.0,
        1.0,
    )
    reason = _compact_status_note(payload.get("reason", ""), default="", max_chars=120)
    return (
        {
            "selected_app_context": selected,
            "confidence": confidence,
            "reason": reason,
        },
        "ok",
    )


def _append_mobile_entry_rerank_schedule(path: str, payload: dict[str, Any]) -> None:
    schedule_path = str(path or "").strip()
    if not schedule_path:
        return
    target = Path(schedule_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")


def _stream_appraisal_condition(runtime_config: Any) -> str:
    if bool(
        getattr(runtime_config, "proto_stream_task_appraisal_retrieval_enabled", False)
    ):
        return "stream-appraisal"
    if bool(getattr(runtime_config, "proto_stream_episode_recording_enabled", True)):
        return "stream-record-only"
    return "structured-only"


def _stream_attribution_condition(runtime_config: Any) -> str:
    recording_enabled = bool(
        getattr(runtime_config, "proto_stream_episode_recording_enabled", True)
    )
    appraisal_enabled = bool(
        getattr(runtime_config, "proto_stream_task_appraisal_retrieval_enabled", False)
    )
    attribution_enabled = bool(
        getattr(runtime_config, "proto_stream_attribution_retrieval_enabled", False)
    )
    if attribution_enabled and appraisal_enabled:
        return "stream-appraisal-attribution"
    if attribution_enabled:
        return "stream-attribution-only"
    if appraisal_enabled:
        return "stream-appraisal"
    if recording_enabled:
        return "stream-record-only"
    return "structured-only"


def _format_status_time_hhmm(value: Any, default: str = "unknown") -> str:
    text = str(value or "").strip()
    match = re.search(r"(?P<hour>\d{1,2}):(?P<minute>\d{2})", text)
    if not match:
        return default
    hour = _safe_int(match.group("hour"), -1)
    minute = _safe_int(match.group("minute"), -1)
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return default
    return f"{hour:02d}:{minute:02d}"


def _decode_json_list(raw_value: Any) -> list[dict[str, Any]]:
    if isinstance(raw_value, list):
        return [item for item in raw_value if isinstance(item, dict)]
    if raw_value in (None, "", "null"):
        return []
    if isinstance(raw_value, str):
        try:
            payload = json.loads(raw_value)
        except json.JSONDecodeError:
            return []
        if isinstance(payload, list):
            return [item for item in payload if isinstance(item, dict)]
    return []


def _summarize_event_log_for_interview(event_log: list[dict[str, Any]]) -> dict[str, Any]:
    summary = {
        "event_count": 0,
        "negative_count": 0,
        "success_count": 0,
        "avoid_count": 0,
        "help_used_count": 0,
        "mean_scope_amplitude": 0.0,
        "top_task_family": "",
        "top_outcome_type": "",
        "dominant_attribution_locus": "not_applicable",
        "dominant_attribution_stability": "not_applicable",
        "dominant_attribution_scope": "not_applicable",
    }
    if not event_log:
        return summary
    task_counts: dict[str, int] = {}
    outcome_counts: dict[str, int] = {}
    attribution_locus_counts: dict[str, int] = {}
    attribution_stability_counts: dict[str, int] = {}
    attribution_scope_counts: dict[str, int] = {}
    scope_amplitude_values: list[float] = []
    for item in event_log:
        summary["event_count"] += 1
        decision = item.get("decision", {}) if isinstance(item, dict) else {}
        task_family = str(
            item.get("scenario")
            or (decision.get("task_family") if isinstance(decision, dict) else "")
            or ""
        ).strip()
        outcome_type = str(
            (decision.get("primary_reason") if isinstance(decision, dict) else "")
            or ""
        ).strip()
        if task_family:
            task_counts[task_family] = task_counts.get(task_family, 0) + 1
        if outcome_type:
            outcome_counts[outcome_type] = outcome_counts.get(outcome_type, 0) + 1
        locus = str(
            decision.get("event_attribution_locus", "")
            if isinstance(decision, dict)
            else ""
        ).strip()
        stability = str(
            decision.get("event_attribution_stability", "")
            if isinstance(decision, dict)
            else ""
        ).strip()
        scope = str(
            decision.get("event_attribution_scope", "")
            if isinstance(decision, dict)
            else ""
        ).strip()
        scope_amplitude = _safe_float(
            decision.get("event_attribution_scope_amplitude", 0.0)
            if isinstance(decision, dict)
            else 0.0
        )
        if locus and locus != "not_applicable":
            attribution_locus_counts[locus] = attribution_locus_counts.get(locus, 0) + 1
        if stability and stability != "not_applicable":
            attribution_stability_counts[stability] = (
                attribution_stability_counts.get(stability, 0) + 1
            )
        if scope and scope != "not_applicable":
            attribution_scope_counts[scope] = attribution_scope_counts.get(scope, 0) + 1
        if scope_amplitude > 0.0:
            scope_amplitude_values.append(scope_amplitude)
        if outcome_type in {"success_self", "success_with_help"}:
            summary["success_count"] += 1
        if outcome_type == "avoid_without_attempt":
            summary["avoid_count"] += 1
        if outcome_type in {
            "failure_after_attempt",
            "failure_even_with_help",
            "abandon_midway",
        }:
            summary["negative_count"] += 1
        if decision.get("help_used", decision.get("strategy_type") == "seek_help_then_attempt"):
            summary["help_used_count"] += 1
    if task_counts:
        summary["top_task_family"] = max(
            task_counts.items(), key=lambda item: (item[1], item[0])
        )[0]
    if outcome_counts:
        summary["top_outcome_type"] = max(
            outcome_counts.items(), key=lambda item: (item[1], item[0])
        )[0]
    if attribution_locus_counts:
        summary["dominant_attribution_locus"] = max(
            attribution_locus_counts.items(), key=lambda item: (item[1], item[0])
        )[0]
    if attribution_stability_counts:
        summary["dominant_attribution_stability"] = max(
            attribution_stability_counts.items(), key=lambda item: (item[1], item[0])
        )[0]
    if attribution_scope_counts:
        summary["dominant_attribution_scope"] = max(
            attribution_scope_counts.items(), key=lambda item: (item[1], item[0])
        )[0]
    if scope_amplitude_values:
        summary["mean_scope_amplitude"] = round(
            sum(scope_amplitude_values) / float(len(scope_amplitude_values)),
            4,
        )
    return summary


_BACKGROUND_PRIORITY_KEYWORDS = (
    "线下",
    "验证码",
    "支付",
    "挂号",
    "风险",
    "诈骗",
    "被骗",
    "视力",
    "复杂",
    "小字",
    "求助",
    "帮助",
    "家人",
    "志愿者",
    "不敢",
    "焦虑",
    "放弃",
    "尝试",
)


def _compress_background_story(background_story: Any, max_chars: int = 120) -> str:
    text = re.sub(r"\s+", "", str(background_story or "")).strip()
    if not text:
        return ""
    sentences = [
        sentence.strip("，,；;。")
        for sentence in re.split(r"[。！？!?]", text)
        if str(sentence).strip()
    ]
    prioritized = [
        sentence
        for sentence in sentences
        if any(keyword in sentence for keyword in _BACKGROUND_PRIORITY_KEYWORDS)
    ]
    ordered: list[str] = []
    for sentence in prioritized + sentences:
        if sentence and sentence not in ordered:
            ordered.append(sentence)
        candidate = "。".join(ordered)
        if len(candidate) >= max_chars:
            break
    summary = "。".join(ordered[:3]).strip("。")
    if not summary:
        summary = text[:max_chars]
    if len(summary) > max_chars:
        summary = summary[:max_chars].rstrip("，,；;。")
    return summary


def _latest_stage_quote(stage_interview_history: Any) -> str:
    if not isinstance(stage_interview_history, list):
        return ""
    for item in reversed(stage_interview_history):
        if not isinstance(item, dict):
            continue
        quote = str(item.get("short_quote", "")).strip()
        if quote:
            return quote[:120]
    return ""


class DigitalHelplessnessAgent(SocietyAgent):
    StatusAttributes = SocietyAgent.StatusAttributes + build_proto_status_attributes()
    survey_recent_alignment = True

    async def before_forward(self) -> None:
        if is_proto_logical_clock_enabled(getattr(self, "environment", None)):
            # Keep simulator motion/status sync for framework persistence, but skip
            # the heavier SocietyAgent context preparation in logical clock mode.
            await self.update_motion()
            return
        await super().before_forward()

    async def _run_minimal_daily_housekeeping(
        self,
        *,
        current_day: int,
        env: dict[str, Any],
    ) -> None:
        normalized_day = int(current_day)
        last_housekeeping_day = _safe_int(
            await self.memory.status.get("proto_last_housekeeping_day", -1),
            -1,
        )
        if last_housekeeping_day == normalized_day:
            return
        raw_digital_emotion_state = await self.memory.status.get(
            "digital_emotion_state", {}
        )
        digital_emotion_state = prepare_digital_emotion_state_for_day(
            raw_digital_emotion_state,
            target_day=normalized_day,
        )
        if digital_emotion_state.to_dict() != (
            raw_digital_emotion_state
            if isinstance(raw_digital_emotion_state, dict)
            else {}
        ):
            await self.memory.status.update(
                "digital_emotion_state",
                digital_emotion_state.to_dict(),
            )
        helplessness = _clamp(
            _safe_float(await self.memory.status.get("helplessness_score", 0.0))
        )
        current_stage_key = str(
            env.get("digital_stage") or env.get("stage_name") or ""
        ).strip()
        previous_stage_key = str(
            await self.memory.status.get("proto_active_stage_key", "")
        ).strip()
        stage_updates, _ = build_stage_transition_updates(
            current_stage_key=current_stage_key,
            previous_stage_key=previous_stage_key,
            helplessness=helplessness,
        )
        for key, value in stage_updates.items():
            await self.memory.status.update(key, value)
        await self.memory.status.update("proto_last_housekeeping_day", normalized_day)

    async def _write_idle_step_state(self) -> None:
        await DigitalHelplessnessAgent._write_mobile_entry_idle_state(self)

    def set_support_helper_registry(self, registry: dict[int, Any]) -> None:
        setattr(self, SUPPORT_HELPER_REGISTRY_ATTRIBUTE, dict(registry))

    async def _resolve_family_support_response(
        self,
        *,
        task: Any,
        strategy: Any,
        task_appraisal: Any,
        task_relevant_memory_packet: dict[str, Any],
        env: dict[str, Any],
        profile_summary: dict[str, Any],
        day: int,
        tick: float,
    ) -> tuple[SupportRequest | None, SupportResponse | None, str]:
        runtime_config = load_runtime_config()
        if runtime_config.proto_support_ecology_mode == "off":
            return None, None, "off"
        if strategy.strategy_type != "seek_help_then_attempt":
            return None, None, "not_requested"
        style, style_source = await resolve_requested_support_style(
            llm=getattr(self, "llm", None),
            task=task,
            profile_summary=profile_summary,
            task_relevant_memory_packet=task_relevant_memory_packet,
            enabled=(runtime_config.proto_llm_psychology_mode == "hybrid"
                     and runtime_config.proto_llm_strategy_deliberation_enabled),
            timeout=runtime_config.proto_llm_psychology_timeout,
        )
        helper_id = _safe_int(
            await self.memory.status.get("family_helper_agent_id", -1),
            -1,
        )
        registry = getattr(self, SUPPORT_HELPER_REGISTRY_ATTRIBUTE, {})
        request, response, status = await dispatch_family_support_request(
            requester_id=self.id, helper_id=helper_id, registry=registry, task=task,
            strategy=strategy, task_appraisal=task_appraisal, task_relevant_memory_packet=task_relevant_memory_packet,
            env=env, profile_summary=profile_summary, day=day, tick=tick,
            requested_support_style=style, requested_support_style_source=style_source,
        )
        if status != "dispatched":
            return request, response, status
        if (
            not isinstance(response, SupportResponse)
            or response.request_id != request.request_id
            or response.requester_agent_id != request.requester_agent_id
            or response.helper_agent_id != request.helper_agent_id
        ):
            response = SupportResponse.unavailable(
                request=request, source="helper_unavailable", audit_status="invalid_response",
            )
        return request, response, str(response.audit_status)

    async def _write_mobile_entry_idle_state(
        self,
        entry_decision: MobileEntryDecision | None = None,
    ) -> None:
        status_text = "No mobile digital activity entered"
        payload = {
            "step_type": "idle",
            "step_intention": status_text,
            "step_outcome": "none",
            "status_text": status_text,
            "mobile_entry_evaluated": False,
            "entry_status": "skipped_eval",
            "selected_mobile_intention": "",
            "mapped_task_family": None,
            "task_generated": False,
        }
        if entry_decision is not None:
            payload.update(
                {
                    "mobile_entry_evaluated": bool(entry_decision.entry_evaluated),
                    "entry_status": entry_decision.entry_status,
                    "selected_mobile_intention": (
                        entry_decision.selected_mobile_intention
                    ),
                    "selected_app_context": entry_decision.selected_app_context,
                    "mapped_task_family": entry_decision.mapped_task_family,
                    "mapping_confidence": float(entry_decision.mapping_confidence),
                    "task_generated": bool(entry_decision.task_generated),
                    "entry_audit": entry_decision.audit,
                }
            )
            routing = entry_decision.audit.get("hourly_routing")
            if routing:
                kind = routing["executed_choice"]
                status_text = kind or "hourly intention unavailable"
                step_type = "technical_failure" if routing["technical_failure"] else "hourly_intention"
                payload.update(step_type=step_type, step_intention=kind, status_text=status_text,
                               step_outcome="technical_failure" if routing["technical_failure"] else "no_task_execution")
            await self.memory.status.update(
                "proto_mobile_entry_decision",
                entry_decision.to_dict(),
            )
        await self.memory.status.update(
            "current_intention", status_text
        )
        await self.memory.status.update("friction_step_signal", payload)

    async def _persist_completed_replay_hour(
        self,
        entry_decision: MobileEntryDecision | None,
    ) -> None:
        """Count a completed replay hour and freeze the final state at Day 3 close."""
        if entry_decision is None:
            return
        decision_payload = entry_decision.to_dict()
        audit = decision_payload.get("audit", {})
        if not isinstance(audit, dict):
            return
        if str(audit.get("entry_mode", "")).strip() != "app_context_replay_bundle":
            return
        bundle = HourlyAppEntryBundle.from_dict(
            {
                "device_id": audit.get("device_id", ""),
                "day": audit.get("talkingdata_day"),
                "hour": audit.get("hour"),
                "active": audit.get("active", False),
                "active_event_app_exposures": audit.get(
                    "active_event_app_exposures",
                    0,
                ),
                "app_context_counts": audit.get("app_context_counts", {}),
                "primary_context": (
                    audit.get("primary_context")
                    or decision_payload.get("selected_app_context")
                    or ""
                ),
                "source": audit.get("source", "talkingdata_replay"),
            }
        )
        habit_memory = update_habit_memory_from_bundle(
            await self.memory.status.get("proto_app_entry_habit_memory", {}),
            bundle,
        )
        await self.memory.status.update(
            "proto_app_entry_habit_memory",
            habit_memory,
        )
        if not bool(decision_payload.get("task_generated", False)):
            context_only_rows = append_context_only_row(
                await self.memory.status.get(
                    "proto_app_entry_context_only_rows_json",
                    [],
                ),
                decision=decision_payload,
            )
            await self.memory.status.update(
                "proto_app_entry_context_only_rows_json",
                context_only_rows,
            )
        if not should_create_day4_replay_snapshot(decision_payload):
            return
        env = getattr(self.environment, "environment", {})
        if not isinstance(env, dict):
            env = {}
        snapshot = build_day4_replay_snapshot(
            agent_id=int(self.id),
            world_name=str(env.get("world_name") or os.getenv("WORLD_NAME", "")),
            decision=decision_payload,
            app_entry_habit_memory=habit_memory,
            helplessness_score=_clamp(
                _safe_float(
                    await self.memory.status.get("helplessness_score", 0.0)
                )
            ),
            trust_in_apps=_clamp(
                _safe_float(await self.memory.status.get("trust_in_apps", 0.0))
            ),
            avoidance_tendency=_clamp(
                _safe_float(
                    await self.memory.status.get("avoidance_tendency", 0.0)
                )
            ),
            task_domain_memory=await self.memory.status.get(
                "task_domain_memory",
                {},
            ),
            help_effect_memory=await self.memory.status.get(
                "help_effect_memory",
                {},
            ),
            recent_episode_buffer=await self.memory.status.get(
                "recent_episode_buffer",
                [],
            ),
            bayesian_control_memory=await self.memory.status.get(
                "proto_bayesian_control_memory",
                {},
            ),
            bayesian_policy_memory=await self.memory.status.get(
                "proto_bayesian_policy_memory",
                {},
            ),
            bayesian_controllability_lite_memory=await self.memory.status.get(
                "proto_bayesian_controllability_lite_memory",
                {},
            ),
        )
        await self.memory.status.update("proto_day4_replay_snapshot", snapshot)

    def _publish_hourly_offer(
        self, ledger: IntentionLedger, task: DigitalTask, *, source: str, sim_hour: int, channel: str | None = None
    ) -> None:
        new = opportunity_id_for_task(task.task_id) not in ledger.state["opportunities"]
        offer = ledger.publish(task, source=source, sim_hour=sim_hour, required_channel=channel)
        if new:
            trace_record("opportunity_published", module="hourly_intention", **offer,
                         task_id=task.task_id, queued_behind_goal=bool(ledger.goal) and not ledger.persistent)

    async def _prepare_hourly_offers(
        self, ledger: IntentionLedger, *, task: DigitalTask | None, day: int, tick: float,
        env: dict, config: RuntimeConfig, episodes: list[dict], sim_hour: int,
    ) -> None:
        status = self.memory.status
        if task is not None:
            # Day-three pending work retains its original template, identity and prior episode IDs.
            prior = await status.get("proto_mobile_entry_decision", {})
            channel = prior.get("selected_app_context") if isinstance(prior, dict) else None
            if not isinstance(prior, dict) or (prior.get("task") or {}).get("task_id") != task.task_id:
                channel = None
            new = opportunity_id_for_task(task.task_id) not in ledger.state["opportunities"]
            ledger.restore_pending(task, sim_hour, episodes, required_channel=channel)
            if new:
                pending = ledger.state["opportunities"][opportunity_id_for_task(task.task_id)]
                trace_record("opportunity_published", module="hourly_intention",
                             **{k: v for k, v in pending.items() if k != "template"}, task_id=task.task_id)
            await status.update("proto_goal_state_json", ledger.state)
            for key, val in clear_task_surface_updates().items():
                await status.update(key, val)
        if config.proto_scheduled_login_hour is not None:
            # The ledger is authoritative if publication succeeded before the day marker was written.
            if any(o["source"] == "scheduled_login" and o["offered_at_sim_hour"] // 24 == day
                   for o in ledger.state["opportunities"].values()):
                await status.update("proto_last_scheduled_login_day", day)
                return
            login = scheduled_login_for_day(
                hour=config.proto_scheduled_login_hour, agent_id=int(self.id), day=day, tick_seconds=tick,
                env=env, existing_task=None, last_scheduled_day=await status.get("proto_last_scheduled_login_day", -1),
                difficulty_arm=config.proto_login_difficulty_arm,
                scenario=getattr(config, "proto_scheduled_login_scenario", "original"),
            )
            if login is not None:
                self._publish_hourly_offer(ledger, login, source="scheduled_login", sim_hour=sim_hour)
                await status.update("proto_goal_state_json", ledger.state)
                await status.update("proto_last_scheduled_login_day", day)

    def _route_hourly_plan(
        self, result: AppEntryRolloutResult, ledger: IntentionLedger, *, sim_hour: int, max_defer_hours: int,
    ) -> DigitalTask | None:
        decision = result.decision
        # Validate and resolve only the ID exposed before this Plan was sent.
        task = ledger.apply(result.plan.intent, sim_hour=sim_hour, max_defer_hours=max_defer_hours)
        if task is None and decision.task is not None:
            self._publish_hourly_offer(ledger, decision.task, source="natural_context", sim_hour=sim_hour,
                                       channel=result.bundle.primary_context)
        decision.audit["natural_discovery_status"] = decision.entry_status
        decision.audit["hourly_intent"] = dict(result.plan.intent)
        decision.task = task
        decision.task_generated = task is not None
        decision.entry_status = "intention_" + result.plan.intent["kind"]
        decision.mapped_task_family = task.task_family if task else None
        decision.audit.update(task_generated=decision.task_generated, entry_status=decision.entry_status,
                              mapped_task_family=decision.mapped_task_family,
                              task_outcome_may_update_psychology=task is not None)
        return task

    async def _persist_rollout_entry_state(
        self,
        rollout_result: AppEntryRolloutResult,
    ) -> None:
        decision_payload = rollout_result.decision.to_dict()
        audit = decision_payload.get("audit", {})
        if not isinstance(audit, dict):
            raise ValueError("rollout decision audit must be a dictionary")
        if str(audit.get("entry_phase", "")) != "llm_rollout":
            raise ValueError("rollout decision is missing llm_rollout phase audit")
        row = {
            "agent_id": int(self.id),
            "device_id": rollout_result.bundle.device_id,
            "simulation_day": int(audit.get("simulation_day", 0)),
            "talkingdata_day": int(rollout_result.bundle.day),
            "hour": int(rollout_result.bundle.hour),
            "active": bool(rollout_result.bundle.active),
            "active_event_app_exposures": int(
                rollout_result.bundle.active_event_app_exposures
            ),
            "app_context_counts": dict(rollout_result.bundle.app_context_counts),
            "primary_context": rollout_result.bundle.primary_context,
            "source": rollout_result.bundle.source,
            "dominant_need": rollout_result.needs.dominant_need,
            "need_pressures": dict(rollout_result.needs.need_pressures),
            "attitude": float(rollout_result.plan.attitude),
            "subjective_norm": float(rollout_result.plan.subjective_norm),
            "perceived_control": float(rollout_result.plan.perceived_control),
            "plan_confidence": float(rollout_result.plan.confidence),
            "task_generated": bool(rollout_result.decision.task_generated),
            "entry_status": rollout_result.decision.entry_status,
            "needs_prompt_version": str(audit.get("needs_prompt_version", "")),
            "needs_prompt_hash": str(audit.get("needs_prompt_hash", "")),
            "needs_json_attempts_used": int(
                audit.get("needs_json_attempts_used", 0)
            ),
            "needs_actual_requests": int(audit.get("needs_actual_requests", 0)),
            "needs_repair_requests": int(audit.get("needs_repair_requests", 0)),
            "plan_prompt_version": str(audit.get("plan_prompt_version", "")),
            "plan_prompt_hash": str(audit.get("plan_prompt_hash", "")),
            "plan_json_attempts_used": int(audit.get("plan_json_attempts_used", 0)),
            "plan_actual_requests": int(audit.get("plan_actual_requests", 0)),
            "plan_repair_requests": int(audit.get("plan_repair_requests", 0)),
            "input_packet_hash": str(audit.get("input_packet_hash", "")),
            "uses_validation_data": False,
        }
        if "accepted_opened_channel" in rollout_result.plan.audit:
            # The most frequent App can differ from the one the resident chose to open first.
            row["opened_channel"] = rollout_result.plan.audit["accepted_opened_channel"]
        if "confidence_contract" in rollout_result.plan.audit:
            row.update(confidence_contract=rollout_result.plan.audit["confidence_contract"],
                       low_confidence=rollout_result.plan.audit["low_confidence"])
        if "task_phone_resolution" in audit:
            row["task_phone_resolution"] = audit["task_phone_resolution"]
        raw_rows = await self.memory.status.get(
            "proto_app_entry_rollout_rows_json", []
        )
        rows = list(raw_rows) if isinstance(raw_rows, list) else []
        rows.append(row)
        await self.memory.status.update(
            "proto_app_entry_rollout_rows_json",
            rows[-96:],
        )
        await self.memory.status.update(
            "proto_latest_digital_need",
            rollout_result.needs.to_dict(),
        )
        await self.memory.status.update(
            "proto_latest_app_entry_plan",
            rollout_result.plan.to_dict(),
        )

    async def _persist_rollout_error_state(
        self,
        entry_decision: MobileEntryDecision,
    ) -> None:
        audit = entry_decision.audit
        if str(audit.get("entry_status", "")) != "llm_rollout_error":
            raise ValueError("rollout error audit has an invalid entry_status")
        row = {
            "agent_id": int(self.id),
            "device_id": str(audit.get("device_id", "")),
            "simulation_day": int(audit.get("simulation_day", 0)),
            "talkingdata_day": int(audit.get("talkingdata_day", 0)),
            "hour": int(audit.get("hour", 0)),
            "entry_status": "llm_rollout_error",
            "bundle_generated": False,
            "task_generated": False,
            "error_type": str(audit.get("error_type", "")),
            "error_message": str(audit.get("error_message", ""))[:2000],
            "error_hash": str(audit.get("error_hash", "")),
            "uses_validation_data": False,
        }
        row.update({k: audit[k] for k in ("confidence_contract", "plan_confidence", "low_confidence") if k in audit})
        if "task_phone_resolution" in audit:
            row["task_phone_resolution"] = audit["task_phone_resolution"]
        raw_rows = await self.memory.status.get(
            "proto_app_entry_rollout_error_rows_json", []
        )
        rows = list(raw_rows) if isinstance(raw_rows, list) else []
        rows.append(row)
        await self.memory.status.update(
            "proto_app_entry_rollout_error_rows_json",
            rows[-96:],
        )

    async def status_summary(self) -> None:
        try:
            day_value, time_value = self.environment.get_datetime(format_time=True)
        except Exception:
            day_value, time_value = 0, "unknown"
        stage = _compact_status_text(
            await self.memory.status.get("proto_active_stage_key", ""),
            default="",
        )
        if not stage:
            env = getattr(self.environment, "environment", {})
            if not isinstance(env, dict):
                env = {}
            stage = _compact_status_text(
                env.get("digital_stage") or env.get("stage_name"),
                default="unknown",
            )
        friction_step_signal = await self.memory.status.get("friction_step_signal", {})
        if not isinstance(friction_step_signal, dict):
            friction_step_signal = {}
        summary = (
            f"day={_safe_int(day_value, 0)} "
            f"time={_format_status_time_hhmm(time_value)} "
            f"stage={stage or 'unknown'} "
            f"step={_compact_status_text(friction_step_signal.get('step_type'), default='unknown')} "
            f"intention={_compact_status_text(await self.memory.status.get('current_intention', ''), default='unknown')} "
            f"outcome={_compact_status_text(friction_step_signal.get('step_outcome'), default='none')} "
            f"helplessness={_clamp(_safe_float(await self.memory.status.get('helplessness_score', 0.0))):.1f} "
            f"trust={_clamp(_safe_float(await self.memory.status.get('trust_in_apps', 0.0))):.1f} "
            f"avoidance={_clamp(_safe_float(await self.memory.status.get('avoidance_tendency', 0.0))):.1f} "
            f"note={_compact_status_note(friction_step_signal.get('status_text'), default='unknown')}"
        )
        await self.memory.status.update("status_summary", summary)

    async def _build_task_appraisal_profile_summary(self) -> dict[str, Any]:
        background_story = str(
            await self.memory.status.get("background_story", "")
        ).strip()
        persona = str(await self.memory.status.get("persona", "")).strip()
        if not persona:
            persona = str(await self.memory.status.get("personality", "")).strip()
        return {
            "age": _safe_int(await self.memory.status.get("age", -1), -1),
            "education": str(
                await self.memory.status.get("education", "unknown")
            ).strip(),
            "occupation": str(
                await self.memory.status.get("occupation", "unknown")
            ).strip(),
            "persona": persona,
            "background_summary": _compress_background_story(background_story),
            "digital_experience": _clamp(
                _safe_float(await self.memory.status.get("digital_experience", 0.5)),
                0.0,
                1.0,
            ),
            "vision_limit": _clamp(
                _safe_float(await self.memory.status.get("vision_limit", 0.3)),
                0.0,
                1.0,
            ),
            "past_fraud_experience": _clamp(
                _safe_float(
                    await self.memory.status.get("past_fraud_experience", 0.2)
                ),
                0.0,
                1.0,
            ),
        }

    async def _build_stable_mobile_entry_profile(self) -> dict[str, Any]:
        profile = await self._build_task_appraisal_profile_summary()
        gender = str(await self.memory.status.get("gender", "unknown")).strip()
        profile["gender"] = gender or "unknown"
        return profile

    def _is_mobile_entry_eval_tick(
        self,
        *,
        tick_seconds: float,
        interval_minutes: int,
    ) -> bool:
        interval_seconds = max(60, int(interval_minutes) * 60)
        normalized_tick = int(round(float(tick_seconds)))
        if normalized_tick % interval_seconds == 0:
            return True
        # The logical clock records decision ticks one second after the wall-clock
        # boundary, e.g. 3601 instead of 3600. Treat that offset as the same slot.
        return normalized_tick > 0 and (normalized_tick - 1) % interval_seconds == 0

    async def _build_mobile_entry_llm_shadow(
        self,
        *,
        entry_decision: MobileEntryDecision,
        runtime_config: Any,
        stable_profile: dict[str, Any] | None,
        day: int,
        tick_seconds: float,
    ) -> dict[str, Any]:
        candidates = {
            key: float(value)
            for key, value in sorted(
                entry_decision.candidate_intentions.items(),
                key=lambda item: float(item[1]),
                reverse=True,
            )[:5]
        }
        allowed_intentions = set(candidates)
        payload = {
            "llm_shadow_enabled": True,
            "llm_prompt_version": str(
                runtime_config.proto_mobile_intention_llm_prompt_version
            ),
            "llm_cache_key": hashlib.sha256(
                json.dumps(
                    {
                        "prompt_version": (
                            runtime_config.proto_mobile_intention_llm_prompt_version
                        ),
                        "agent_id": int(self.id),
                        "day": int(day),
                        "tick_seconds": int(round(float(tick_seconds))),
                        "profile_bucket": entry_decision.audit.get("profile_bucket", ""),
                        "candidate_intentions": candidates,
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                ).encode("utf-8")
            ).hexdigest()[:16],
            "llm_cache_hit": False,
            "llm_parse_status": "not_called",
            "llm_selected_intention_raw": "",
            "llm_confidence": 0.0,
            "llm_response_hash": "",
            "llm_agrees_with_rule": False,
            "llm_affected_real_entry": False,
        }
        if not candidates:
            payload["llm_parse_status"] = "no_candidates"
            return payload
        if getattr(self, "llm", None) is None:
            payload["llm_parse_status"] = "request_error"
            return payload
        llm_payload, status = await _query_json_payload(
            trace_module="mobile_shadow",
            llm=getattr(self, "llm", None),
            system_prompt=(
                "You are a JSON-only shadow evaluator for a constrained mobile "
                "intention entry layer. Choose exactly one intention from the "
                "provided candidate_intentions. Do not invent intentions, tasks, "
                "strategies, outcomes, help actions, or psychological state updates."
            ),
            user_payload={
                "prompt_version": (
                    runtime_config.proto_mobile_intention_llm_prompt_version
                ),
                "day": int(day),
                "tick_seconds": float(tick_seconds),
                "hour": entry_decision.audit.get("hour"),
                "agent_profile": stable_profile or {},
                "profile_bucket": entry_decision.audit.get("profile_bucket", ""),
                "candidate_intentions": candidates,
                "rule_selected_mobile_intention": (
                    entry_decision.selected_mobile_intention
                ),
                "allowed_intentions": list(candidates),
                "output_schema_example": {
                    "selected_mobile_intention": "check_information",
                    "confidence": 0.80,
                    "reason": "Information use best matches the strongest prior.",
                },
            },
            output_keys=_MOBILE_ENTRY_LLM_SHADOW_KEYS,
            repair_schema_text=(
                "- selected_mobile_intention must be one of allowed_intentions\n"
                "- confidence must be a float in [0,1]\n"
                "- reason must be <= 120 chars\n"
                "- Do not output task, strategy, outcome, or psychological updates"
            ),
            sanitize_fn=lambda raw: _sanitize_mobile_entry_shadow(
                raw,
                allowed_intentions=allowed_intentions,
                min_confidence=(
                    runtime_config.proto_mobile_intention_llm_min_confidence
                ),
            ),
            timeout=int(getattr(runtime_config, "proto_llm_psychology_timeout", 30)),
            retries=int(getattr(runtime_config, "proto_llm_psychology_retries", 0)),
        )
        payload["llm_parse_status"] = status
        if llm_payload is None:
            return payload
        selected = str(llm_payload.get("selected_mobile_intention", "")).strip()
        confidence = _clamp(_safe_float(llm_payload.get("confidence"), 0.0), 0.0, 1.0)
        if confidence < float(runtime_config.proto_mobile_intention_llm_min_confidence):
            payload["llm_parse_status"] = "low_confidence"
        payload.update(
            {
                "llm_selected_intention_raw": selected,
                "llm_confidence": confidence,
                "llm_reason": str(llm_payload.get("reason", ""))[:120],
                "llm_response_hash": hashlib.sha256(
                    json.dumps(
                        llm_payload,
                        ensure_ascii=False,
                        sort_keys=True,
                    ).encode("utf-8")
                ).hexdigest()[:16],
                "llm_agrees_with_rule": (
                    selected == entry_decision.selected_mobile_intention
                ),
            }
        )
        return payload

    async def _build_mobile_entry_llm_rerank(
        self,
        *,
        entry_decision: MobileEntryDecision,
        runtime_config: Any,
        stable_profile: dict[str, Any] | None,
        day: int,
        tick_seconds: float,
    ) -> dict[str, Any]:
        candidates = top_mobile_intention_candidates(
            entry_decision.candidate_intentions,
            top_k=int(runtime_config.proto_mobile_intention_rerank_top_k),
        )
        allowed_intentions = set(candidates)
        prompt_version = str(runtime_config.proto_mobile_intention_llm_prompt_version)
        candidate_hash = mobile_intention_candidate_hash(candidates)
        payload = {
            "rerank_enabled": True,
            "rerank_run_id": str(
                getattr(runtime_config, "proto_mobile_intention_rerank_run_id", "")
            ),
            "rerank_prompt_version": prompt_version,
            "rerank_top_k": int(runtime_config.proto_mobile_intention_rerank_top_k),
            "rerank_json_attempts_configured": int(
                getattr(runtime_config, "proto_mobile_intention_rerank_json_attempts", 5)
            ),
            "rerank_json_attempts_used": 0,
            "rerank_candidate_intentions": dict(candidates),
            "rerank_candidate_hash": candidate_hash,
            "rule_selected_mobile_intention": (
                entry_decision.selected_mobile_intention
            ),
            "rerank_selected_mobile_intention": "",
            "rerank_parse_status": "not_called",
            "rerank_confidence": 0.0,
            "rerank_reason": "",
            "rerank_response_hash": "",
            "llm_drives_real_entry": True,
            "uses_post_outcome_information": False,
            "does_not_decide_strategy": True,
            "does_not_decide_outcome": True,
            "does_not_update_psychology": True,
        }
        if not candidates:
            payload["rerank_parse_status"] = "no_candidates"
            raise ValueError("mobile-intention LLM rerank has no candidates")
        if getattr(self, "llm", None) is None:
            payload["rerank_parse_status"] = "request_error"
            raise ValueError("mobile-intention LLM rerank requires an LLM client")
        user_payload = {
            "prompt_version": prompt_version,
            "day": int(day),
            "tick_seconds": float(tick_seconds),
            "hour": entry_decision.audit.get("hour"),
            "agent_profile": stable_profile or {},
            "profile_bucket": entry_decision.audit.get("profile_bucket", ""),
            "candidate_intentions": candidates,
            "rule_selected_mobile_intention": (
                entry_decision.selected_mobile_intention
            ),
            "allowed_intentions": list(candidates),
            "output_schema_example": {
                "selected_mobile_intention": "check_information",
                "confidence": 0.80,
                "reason": "This candidate best matches the context and priors.",
            },
        }
        def _sanitize_for_this_rerank(value: Any) -> tuple[dict[str, Any] | None, str]:
            return _sanitize_mobile_entry_shadow(
                value,
                allowed_intentions=allowed_intentions,
                min_confidence=runtime_config.proto_mobile_intention_llm_min_confidence,
            )

        llm_payload, status = await _query_json_payload(
            trace_module="mobile_rerank",
            llm=getattr(self, "llm"),
            system_prompt=(
                "You are a JSON-only reranker for a constrained mobile intention "
                "entry layer. Choose exactly one intention from candidate_intentions. "
                "Do not invent intentions, tasks, strategies, outcomes, help actions, "
                "or psychological state updates."
            ),
            user_payload=user_payload,
            output_keys=_MOBILE_ENTRY_LLM_SHADOW_KEYS,
            repair_schema_text=(
                "- Return exactly selected_mobile_intention, confidence, and reason\n"
                "- selected_mobile_intention must be one of allowed_intentions\n"
                "- confidence must be a number in [0,1]\n"
                "- reason must be a short explanation and must not include task outcomes, "
                "strategies, or psychological state updates"
            ),
            sanitize_fn=_sanitize_for_this_rerank,
            timeout=int(getattr(runtime_config, "proto_llm_psychology_timeout", 30)),
            retries=int(getattr(runtime_config, "proto_llm_psychology_retries", 0)),
            max_tokens=260,
            json_attempts=int(
                getattr(runtime_config, "proto_mobile_intention_rerank_json_attempts", 5)
            ),
            attempt_metadata_key="_rerank_json_attempts_used",
        )
        payload["rerank_parse_status"] = status
        if llm_payload is None:
            raise ValueError(f"mobile-intention LLM rerank failed: {status}")
        json_attempts_used = int(llm_payload.pop("_rerank_json_attempts_used", 1) or 1)
        payload["rerank_json_attempts_used"] = json_attempts_used
        selected = str(llm_payload.get("selected_mobile_intention", "")).strip()
        confidence = _clamp(_safe_float(llm_payload.get("confidence"), 0.0), 0.0, 1.0)
        if confidence < float(runtime_config.proto_mobile_intention_llm_min_confidence):
            low_confidence_policy = str(
                getattr(
                    runtime_config,
                    "proto_mobile_intention_rerank_low_confidence_policy",
                    "fail_run",
                )
            ).strip().lower()
            payload["rerank_parse_status"] = (
                "low_confidence_accepted"
                if low_confidence_policy == "accept_with_audit"
                else "low_confidence"
            )
            if low_confidence_policy != "accept_with_audit":
                raise ValueError(
                    "mobile-intention LLM rerank confidence below threshold"
                )
        payload.update(
            {
                "rerank_selected_mobile_intention": selected,
                "rerank_confidence": confidence,
                "rerank_reason": str(llm_payload.get("reason", ""))[:120],
                "rerank_response_hash": hashlib.sha256(
                    json.dumps(
                        llm_payload,
                        ensure_ascii=False,
                        sort_keys=True,
                    ).encode("utf-8")
                ).hexdigest()[:16],
            }
        )
        return payload

    async def _build_app_context_entry_llm_rerank(
        self,
        *,
        entry_decision: MobileEntryDecision,
        runtime_config: Any,
        stable_profile: dict[str, Any] | None,
        day: int,
        tick_seconds: float,
    ) -> dict[str, Any]:
        candidates = top_app_context_candidates(
            entry_decision.candidate_app_contexts,
            top_k=int(runtime_config.proto_mobile_intention_rerank_top_k),
        )
        allowed_contexts = set(candidates)
        prompt_version = str(runtime_config.proto_mobile_intention_llm_prompt_version)
        candidate_hash = app_context_candidate_hash(candidates)
        payload = {
            "rerank_enabled": True,
            "entry_layer": "app_context",
            "rerank_run_id": str(
                getattr(runtime_config, "proto_mobile_intention_rerank_run_id", "")
            ),
            "rerank_prompt_version": prompt_version,
            "rerank_top_k": int(runtime_config.proto_mobile_intention_rerank_top_k),
            "rerank_json_attempts_configured": int(
                getattr(runtime_config, "proto_mobile_intention_rerank_json_attempts", 5)
            ),
            "rerank_json_attempts_used": 0,
            "rerank_candidate_app_contexts": dict(candidates),
            "rerank_candidate_hash": candidate_hash,
            "rule_selected_app_context": entry_decision.selected_app_context,
            "rerank_selected_app_context": "",
            "rerank_parse_status": "not_called",
            "rerank_confidence": 0.0,
            "rerank_reason": "",
            "rerank_response_hash": "",
            "llm_drives_real_entry": True,
            "fallback_to_rule": False,
            "fallback_reason": "",
            "fallback_selected_app_context": "",
            "uses_post_outcome_information": False,
            "does_not_decide_strategy": True,
            "does_not_decide_outcome": True,
            "does_not_update_psychology": True,
        }
        if not candidates:
            payload["rerank_parse_status"] = "no_candidates"
            raise ValueError("app-context LLM rerank has no candidates")
        if getattr(self, "llm", None) is None:
            payload["rerank_parse_status"] = "request_error"
            raise ValueError("app-context LLM rerank requires an LLM client")
        user_payload = {
            "prompt_version": prompt_version,
            "day": int(day),
            "tick_seconds": float(tick_seconds),
            "hour": entry_decision.audit.get("hour"),
            "agent_profile": stable_profile or {},
            "profile_bucket": entry_decision.audit.get("profile_bucket", ""),
            "candidate_app_contexts": candidates,
            "rule_selected_app_context": entry_decision.selected_app_context,
            "allowed_app_contexts": list(candidates),
            "context_only_warning": (
                "media, device-tool, communication, taxonomy-profile, and unknown "
                "contexts are valid common outcomes. Do not convert them into "
                "task-eligible contexts unless the candidate context prior and "
                "profile evidence strongly support it."
            ),
            "output_schema_example": {
                "selected_app_context": "finance_context",
                "confidence": 0.80,
                "reason": "Finance context is a high-prior candidate for this slot.",
            },
        }

        def _sanitize_for_this_rerank(value: Any) -> tuple[dict[str, Any] | None, str]:
            return _sanitize_app_context_rerank(
                value,
                allowed_contexts=allowed_contexts,
                min_confidence=runtime_config.proto_mobile_intention_llm_min_confidence,
            )

        llm_payload, status = await _query_json_payload(
            trace_module="app_rerank",
            llm=getattr(self, "llm"),
            system_prompt=(
                "You are a JSON-only reranker for a constrained app-context entry "
                "layer. Choose exactly one app context from candidate_app_contexts. "
                "TalkingData indicates app-use context, not app-internal task steps. "
                "Do not invent tasks, strategies, outcomes, help actions, or "
                "psychological state updates."
            ),
            user_payload=user_payload,
            output_keys=_APP_CONTEXT_LLM_RERANK_KEYS,
            repair_schema_text=(
                "- Return exactly selected_app_context, confidence, and reason\n"
                "- selected_app_context must be one of allowed_app_contexts\n"
                "- confidence must be a number in [0,1]\n"
                "- reason must be short and must not include task outcomes, "
                "strategies, or psychological state updates"
            ),
            sanitize_fn=_sanitize_for_this_rerank,
            timeout=int(getattr(runtime_config, "proto_llm_psychology_timeout", 30)),
            retries=int(getattr(runtime_config, "proto_llm_psychology_retries", 0)),
            max_tokens=260,
            json_attempts=int(
                getattr(runtime_config, "proto_mobile_intention_rerank_json_attempts", 5)
            ),
            attempt_metadata_key="_rerank_json_attempts_used",
        )
        payload["rerank_parse_status"] = status
        if llm_payload is None:
            low_confidence_policy = str(
                getattr(
                    runtime_config,
                    "proto_mobile_intention_rerank_low_confidence_policy",
                    "fail_run",
                )
            ).strip().lower()
            if low_confidence_policy != "accept_with_audit":
                raise ValueError(f"app-context LLM rerank failed: {status}")
            fallback_selected = str(entry_decision.selected_app_context or "").strip()
            payload.update(
                {
                    "rerank_parse_status": f"{status}_fallback_to_rule",
                    "rerank_selected_app_context": fallback_selected,
                    "rerank_confidence": 0.0,
                    "rerank_reason": (
                        "LLM rerank did not return an allowed app_context; "
                        "falling back to rule prior."
                    ),
                    "rerank_json_attempts_used": int(
                        payload.get("rerank_json_attempts_configured", 1) or 1
                    ),
                    "llm_drives_real_entry": False,
                    "fallback_to_rule": True,
                    "fallback_reason": str(status),
                    "fallback_selected_app_context": fallback_selected,
                }
            )
            return payload
        json_attempts_used = int(llm_payload.pop("_rerank_json_attempts_used", 1) or 1)
        payload["rerank_json_attempts_used"] = json_attempts_used
        selected = str(llm_payload.get("selected_app_context", "")).strip()
        confidence = _clamp(_safe_float(llm_payload.get("confidence"), 0.0), 0.0, 1.0)
        if confidence < float(runtime_config.proto_mobile_intention_llm_min_confidence):
            low_confidence_policy = str(
                getattr(
                    runtime_config,
                    "proto_mobile_intention_rerank_low_confidence_policy",
                    "fail_run",
                )
            ).strip().lower()
            payload["rerank_parse_status"] = (
                "low_confidence_accepted"
                if low_confidence_policy == "accept_with_audit"
                else "low_confidence"
            )
            if low_confidence_policy != "accept_with_audit":
                raise ValueError("app-context LLM rerank confidence below threshold")
        payload.update(
            {
                "rerank_selected_app_context": selected,
                "rerank_confidence": confidence,
                "rerank_reason": str(llm_payload.get("reason", ""))[:120],
                "rerank_response_hash": hashlib.sha256(
                    json.dumps(
                        llm_payload,
                        ensure_ascii=False,
                        sort_keys=True,
                    ).encode("utf-8")
                ).hexdigest()[:16],
            }
        )
        return payload

    async def _resolve_mobile_entry_rerank_override(
        self,
        *,
        entry_decision: MobileEntryDecision,
        runtime_config: Any,
        stable_profile: dict[str, Any] | None,
        day: int,
        tick_seconds: float,
    ) -> tuple[str, dict[str, Any]]:
        run_id = str(getattr(runtime_config, "proto_mobile_intention_rerank_run_id", ""))
        schedule_path = str(
            getattr(runtime_config, "proto_mobile_intention_rerank_schedule_path", "")
        )
        candidates = top_mobile_intention_candidates(
            entry_decision.candidate_intentions,
            top_k=int(runtime_config.proto_mobile_intention_rerank_top_k),
        )
        candidate_hash = mobile_intention_candidate_hash(candidates)
        audit = await DigitalHelplessnessAgent._build_mobile_entry_llm_rerank(
            self,
            entry_decision=entry_decision,
            runtime_config=runtime_config,
            stable_profile=stable_profile,
            day=int(day),
            tick_seconds=float(tick_seconds),
        )
        selected = str(audit.get("rerank_selected_mobile_intention", "")).strip()
        row = {
            "run_id": run_id,
            "agent_id": int(self.id),
            "day": int(day),
            "tick_seconds": float(tick_seconds),
            "profile_bucket": entry_decision.audit.get("profile_bucket", ""),
            "prompt_version": str(runtime_config.proto_mobile_intention_llm_prompt_version),
            "candidate_hash": candidate_hash,
            "candidate_intentions": dict(candidates),
            "rule_selected_mobile_intention": entry_decision.selected_mobile_intention,
            "selected_mobile_intention": selected,
            "confidence": float(audit.get("rerank_confidence", 0.0)),
            "parse_status": str(audit.get("rerank_parse_status", "")),
            "json_attempts_configured": int(
                audit.get("rerank_json_attempts_configured", 1) or 1
            ),
            "json_attempts_used": int(audit.get("rerank_json_attempts_used", 1) or 1),
            "reason": str(audit.get("rerank_reason", ""))[:120],
            "response_hash": str(audit.get("rerank_response_hash", "")),
        }
        _append_mobile_entry_rerank_schedule(schedule_path, row)
        return selected, audit

    async def _resolve_app_context_entry_rerank_override(
        self,
        *,
        entry_decision: MobileEntryDecision,
        runtime_config: Any,
        stable_profile: dict[str, Any] | None,
        day: int,
        tick_seconds: float,
    ) -> tuple[str, dict[str, Any]]:
        run_id = str(getattr(runtime_config, "proto_mobile_intention_rerank_run_id", ""))
        schedule_path = str(
            getattr(runtime_config, "proto_mobile_intention_rerank_schedule_path", "")
        )
        candidates = top_app_context_candidates(
            entry_decision.candidate_app_contexts,
            top_k=int(runtime_config.proto_mobile_intention_rerank_top_k),
        )
        candidate_hash = app_context_candidate_hash(candidates)
        audit = await DigitalHelplessnessAgent._build_app_context_entry_llm_rerank(
            self,
            entry_decision=entry_decision,
            runtime_config=runtime_config,
            stable_profile=stable_profile,
            day=int(day),
            tick_seconds=float(tick_seconds),
        )
        selected = str(audit.get("rerank_selected_app_context", "")).strip()
        row = {
            "run_id": run_id,
            "entry_layer": "app_context",
            "agent_id": int(self.id),
            "day": int(day),
            "tick_seconds": float(tick_seconds),
            "profile_bucket": entry_decision.audit.get("profile_bucket", ""),
            "prompt_version": str(runtime_config.proto_mobile_intention_llm_prompt_version),
            "candidate_hash": candidate_hash,
            "candidate_app_contexts": dict(candidates),
            "rule_selected_app_context": entry_decision.selected_app_context,
            "selected_app_context": selected,
            "confidence": float(audit.get("rerank_confidence", 0.0)),
            "parse_status": str(audit.get("rerank_parse_status", "")),
            "fallback_to_rule": bool(audit.get("fallback_to_rule", False)),
            "fallback_reason": str(audit.get("fallback_reason", "")),
            "fallback_selected_app_context": str(
                audit.get("fallback_selected_app_context", "")
            ),
            "llm_drives_real_entry": bool(audit.get("llm_drives_real_entry", True)),
            "json_attempts_configured": int(
                audit.get("rerank_json_attempts_configured", 1) or 1
            ),
            "json_attempts_used": int(audit.get("rerank_json_attempts_used", 1) or 1),
            "reason": str(audit.get("rerank_reason", ""))[:120],
            "response_hash": str(audit.get("rerank_response_hash", "")),
        }
        _append_mobile_entry_rerank_schedule(schedule_path, row)
        return selected, audit

    async def _build_survey_summary(self) -> dict[str, float]:
        summary: dict[str, float] = {}
        for field_name in _SURVEY_SUMMARY_FIELDS:
            summary[field_name] = _clamp(
                _safe_float(await self.memory.status.get(field_name, 0.0))
            )
        return summary

    async def _persist_proto_decision_state(
        self,
        *,
        task_appraisal: Any,
        strategy_deliberation: Any,
        event_attribution: Any,
    ) -> None:
        await self.memory.status.update("proto_task_appraisal", task_appraisal.to_dict())
        await self.memory.status.update(
            "proto_strategy_deliberation",
            strategy_deliberation.to_dict(),
        )
        await self.memory.status.update(
            "proto_event_attribution",
            event_attribution.to_dict(),
        )

    async def _record_event_attribution_stream(
        self,
        *,
        task: Any,
        outcome: Any,
        event_attribution: Any,
    ) -> None:
        if str(getattr(event_attribution, "status", "")) != "ok":
            return
        description = (
            f"[{task.task_family}] "
            f"{outcome.outcome_type}; "
            f"locus={event_attribution.event_attribution_locus}; "
            f"stability={event_attribution.event_attribution_stability}; "
            f"scope={event_attribution.event_attribution_scope}; "
            f"scope_amplitude={float(event_attribution.event_attribution_scope_amplitude):.2f}; "
            f"{str(event_attribution.event_attribution_explanation).strip()[:180]}"
        ).strip()
        try:
            await self.memory.stream.add(
                topic="digital_failure_attribution",
                description=description[:600],
            )
        except Exception:
            return

    async def _record_task_episode_stream(
        self,
        *,
        task: Any,
        strategy: Any,
        outcome: Any,
        episode: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        task_label = _stream_task_label(getattr(task, "task_family", ""))
        if bool(getattr(outcome, "success", False)):
            result_text = "completed it"
        elif bool(getattr(outcome, "negative_feedback", False)):
            result_text = "could not complete it"
        else:
            result_text = "did not finish it"
        control_text = (
            "The experience made the task feel hard to control."
            if _safe_int(getattr(outcome, "event_level_uncontrollability", 0)) > 0
            else "The experience still felt manageable."
        )
        if outcome.outcome_type == "avoid_without_attempt":
            description_text = f"I did not start {task_label}."
            control_text = ""
        elif episode and episode.get("support_delivery_status") == "delivered":
            task_result = "was completed" if outcome.success else "was not completed"
            description_text = f"I received family help with {task_label}. The task {task_result}."
        else:
            description_text = f"I tried {task_label} and {result_text}."
        description = (
            f"[digital_task_episode]"
            f"[family={_stream_text(getattr(task, 'task_family', 'unknown'))}]"
            f"[friction={_stream_text(getattr(task, 'friction_type', 'unknown'))}]"
            f"[outcome={_stream_text(getattr(outcome, 'outcome_type', 'unknown'))}]"
            f"[strategy={_stream_text(getattr(strategy, 'strategy_type', 'unknown'))}]"
            f"[help={_stream_bool(getattr(outcome, 'help_used', False))}]"
            f"[negative={_stream_bool(getattr(outcome, 'negative_feedback', False))}]"
            f"[uncontrollability={_stream_uncontrollability(getattr(outcome, 'event_level_uncontrollability', 0))}] "
            f"{description_text} {control_text}".rstrip()
        )
        memory_id = await self.memory.stream.add(
            topic="digital_task_episode",
            description=description[:600],
        )
        return {"topic": "digital_task_episode", "memory_id": memory_id, "status": "ok"}

    async def _record_help_episode_stream(
        self,
        *,
        task: Any,
        strategy: Any,
        outcome: Any,
        episode: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        help_attempted = bool(getattr(outcome, "help_used", False)) or (
            str(getattr(strategy, "strategy_type", "")) == "seek_help_then_attempt"
        ) or bool(episode and episode.get("support_request_id"))
        if not help_attempted:
            return None
        task_label = _stream_task_label(getattr(task, "task_family", ""))
        support_mode = _stream_text(getattr(outcome, "support_mode", "not_applicable"))
        if episode and episode.get("support_request_id"):
            requested = episode.get("requested_support_style") or "unrecorded"
            delivery = episode["support_delivery_status"]
            reply = episode.get("support_style") or "unrecorded"
            takeover = episode.get("proxy_completion_level") or "unrecorded"
            help_text = (f"my requested support style was {requested}. Delivery was {delivery}. "
                         f"The family response was {reply} with proxy completion {takeover}")
        elif str(getattr(outcome, "outcome_type", "")) == "success_with_help":
            help_text = "the help was useful enough for me to complete the task"
        elif support_mode == "enabling_support":
            help_text = "the help gave me some guidance, but the task was still difficult"
        else:
            help_text = "the help was limited and did not fully solve the problem"
        description = (
            f"[digital_help_episode]"
            f"[family={_stream_text(getattr(task, 'task_family', 'unknown'))}]"
            f"[outcome={_stream_text(getattr(outcome, 'outcome_type', 'unknown'))}]"
            f"[support_quality={_safe_int(getattr(outcome, 'support_quality', 0))}]"
            f"[support_mode={support_mode}] "
            f"I sought help for {task_label}, and {help_text}."
        )
        memory_id = await self.memory.stream.add(
            topic="digital_help_episode",
            description=description[:600],
        )
        return {"topic": "digital_help_episode", "memory_id": memory_id, "status": "ok"}

    async def _record_recovery_episode_stream(
        self,
        *,
        task: Any,
        strategy: Any,
        outcome: Any,
        memory_features: Any,
        episode: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        recent_failures = _safe_int(
            getattr(memory_features, "recent_same_task_failure_count", 0)
        )
        outcome_type = str(getattr(outcome, "outcome_type", ""))
        support_mode = str(getattr(outcome, "support_mode", "not_applicable"))
        self_recovery = outcome_type == "success_self" and recent_failures >= 2
        help_recovery = (
            outcome_type == "success_with_help"
            and support_mode == "enabling_support"
            and recent_failures >= 1
        )
        if not (self_recovery or help_recovery):
            return None
        task_label = _stream_task_label(getattr(task, "task_family", ""))
        recovery_text = (
            "After earlier failures, the resident completed the task independently."
            if self_recovery
            else "After earlier failures, the task was completed with guidance."
        )
        if help_recovery and episode and episode.get("support_request_id"):
            recovery_text = (
                f"After earlier failures, the task was completed with family help. "
                f"The helper's level of takeover was {episode.get('proxy_completion_level') or 'unrecorded'}."
            )
        description = (
            f"[digital_recovery_episode]"
            f"[family={_stream_text(getattr(task, 'task_family', 'unknown'))}]"
            f"[outcome={_stream_text(getattr(outcome, 'outcome_type', 'unknown'))}]"
            f"[strategy={_stream_text(getattr(strategy, 'strategy_type', 'unknown'))}]"
            f"[support_mode={_stream_text(getattr(outcome, 'support_mode', 'not_applicable'))}] "
            f"[source=simulated_task_outcome] Task: {task_label}. {recovery_text}"
        )
        memory_id = await self.memory.stream.add(
            topic="digital_recovery_episode",
            description=description[:600],
        )
        return {
            "topic": "digital_recovery_episode",
            "memory_id": memory_id,
            "status": "ok",
        }

    async def _record_phase0_stream_episodes(
        self,
        *,
        runtime_config: Any,
        task: Any,
        strategy: Any,
        outcome: Any,
        memory_features: Any,
        episode: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        enabled = bool(
            getattr(runtime_config, "proto_stream_episode_recording_enabled", True)
        )
        if not enabled:
            return {
                "enabled": False,
                "condition": "structured-only",
                "records": [],
                "error_count": 0,
            }
        records = [
            await self._record_task_episode_stream(
                task=task,
                strategy=strategy,
                outcome=outcome,
                episode=episode,
            )
        ]
        help_record = await self._record_help_episode_stream(
            task=task,
            strategy=strategy,
            outcome=outcome,
            episode=episode,
        )
        if help_record is not None:
            records.append(help_record)
        recovery_record = await self._record_recovery_episode_stream(
            task=task,
            strategy=strategy,
            outcome=outcome,
            memory_features=memory_features,
            episode=episode,
        )
        if recovery_record is not None:
            records.append(recovery_record)
        return {
            "enabled": True,
            "condition": "stream-record-only",
            "records": records,
            "error_count": 0,
        }

    async def _retrieve_task_episodic_memory(
        self,
        *,
        runtime_config: Any,
        task: Any,
    ) -> dict[str, Any]:
        topics = [
            "digital_task_episode",
            "digital_help_episode",
            "digital_recovery_episode",
        ]
        condition = _stream_appraisal_condition(runtime_config)
        query = (
            f"{getattr(task, 'task_family', '')} "
            f"{_stream_task_label(getattr(task, 'task_family', ''))} "
            "failure success help"
        ).strip()
        if condition != "stream-appraisal":
            text = "Nothing"
            return {
                "text": text,
                "ids": [],
                "hash": _stream_packet_hash(text),
                "count": 0,
                "query": query,
                "topics": topics,
                "condition": condition,
                "status": "disabled",
            }
        topic_limits = {
            "digital_task_episode": 3,
            "digital_help_episode": 1,
            "digital_recovery_episode": 1,
        }
        chunks: list[str] = []
        for topic in topics:
            try:
                result = await self.memory.stream.search(
                    query=query,
                    topic=topic,
                    top_k=topic_limits[topic],
                )
            except Exception as exc:
                text = "Nothing"
                return {
                    "text": text,
                    "ids": [],
                    "hash": _stream_packet_hash(text),
                    "count": 0,
                    "query": query,
                    "topics": topics,
                    "condition": condition,
                    "status": "error",
                    "error": _compact_status_note(exc, max_chars=120),
                }
            result_text = str(result or "").strip()
            if result_text and result_text != "Nothing":
                chunks.append(result_text)
        text = "\n".join(chunks).strip() or "Nothing"
        count = _stream_search_count(text)
        return {
            "text": text,
            "ids": [],
            "hash": _stream_packet_hash(text),
            "count": count,
            "query": query,
            "topics": topics,
            "condition": condition,
            "status": "ok" if count > 0 else "empty",
        }

    async def _retrieve_attribution_episodic_memory(
        self,
        *,
        runtime_config: Any,
        task: Any,
    ) -> dict[str, Any]:
        topics = [
            "digital_task_episode",
            "digital_help_episode",
            "digital_recovery_episode",
        ]
        condition = _stream_attribution_condition(runtime_config)
        query = (
            f"{getattr(task, 'task_family', '')} "
            f"{_stream_task_label(getattr(task, 'task_family', ''))} "
            "failure recovery help similar setback"
        ).strip()
        if condition not in {"stream-appraisal-attribution", "stream-attribution-only"}:
            text = "Nothing"
            return {
                "text": text,
                "ids": [],
                "hash": _stream_packet_hash(text),
                "count": 0,
                "query": query,
                "topics": topics,
                "condition": condition,
                "status": "disabled",
            }
        topic_limits = {
            "digital_task_episode": 3,
            "digital_help_episode": 1,
            "digital_recovery_episode": 1,
        }
        chunks: list[str] = []
        for topic in topics:
            try:
                result = await self.memory.stream.search(
                    query=query,
                    topic=topic,
                    top_k=topic_limits[topic],
                )
            except Exception as exc:
                text = "Nothing"
                return {
                    "text": text,
                    "ids": [],
                    "hash": _stream_packet_hash(text),
                    "count": 0,
                    "query": query,
                    "topics": topics,
                    "condition": condition,
                    "status": "error",
                    "error": _compact_status_note(exc, max_chars=120),
                }
            result_text = str(result or "").strip()
            if result_text and result_text != "Nothing":
                chunks.append(result_text)
        text = "\n".join(chunks).strip() or "Nothing"
        count = _stream_search_count(text)
        return {
            "text": text,
            "ids": [],
            "hash": _stream_packet_hash(text),
            "count": count,
            "query": query,
            "topics": topics,
            "condition": condition,
            "status": "ok" if count > 0 else "empty",
        }

    async def do_interview(self, question: str) -> str:
        stage_match = _STAGE_INTERVIEW_MARKER.match(str(question or "").strip())
        if stage_match:
            stage_name = str(stage_match.group("stage_name") or "").strip()
            stage_index = _safe_int(stage_match.group("stage_index"), 0)
            try:
                stage_summary_memory = await self.stream.search(
                    f"[{stage_name}] digital_friction_stage_summary",
                    top_k=3,
                )
            except Exception:
                stage_summary_memory = ""
            survey_summary = await self._build_survey_summary()
            latest_task_appraisal = await self.memory.status.get(
                "proto_task_appraisal", {}
            )
            latest_digital_emotion = await self.memory.status.get(
                "digital_emotion_state", {}
            )
            latest_daily_reflection = await self.memory.status.get(
                "proto_daily_reflection", {}
            )
            latest_event_attribution = await self.memory.status.get(
                "proto_event_attribution", {}
            )
            event_log = _decode_json_list(await self.memory.status.get("event_log", []))
            result = await resolve_stage_interview(
                llm=getattr(self, "llm", None),
                stage_name=stage_name,
                stage_index=stage_index,
                stage_summary_memory=str(stage_summary_memory),
                survey_summary=survey_summary,
                latest_task_appraisal=latest_task_appraisal,
                latest_digital_emotion=latest_digital_emotion,
                latest_daily_reflection=reflection_for_decision(latest_daily_reflection),
                latest_event_attribution=latest_event_attribution,
                event_log_summary=_summarize_event_log_for_interview(event_log),
            )
            return json.dumps(result.to_dict(), ensure_ascii=False)

        if str(question or "").strip().startswith(_FINAL_INTERVIEW_MARKER):
            survey_summary = await self._build_survey_summary()
            latest_digital_emotion = await self.memory.status.get(
                "digital_emotion_state", {}
            )
            latest_daily_reflection = await self.memory.status.get(
                "proto_daily_reflection", {}
            )
            latest_event_attribution = await self.memory.status.get(
                "proto_event_attribution", {}
            )
            stage_interview_history = await self.memory.status.get(
                "proto_stage_interview_history", []
            )
            event_log = _decode_json_list(await self.memory.status.get("event_log", []))
            result = await resolve_final_interview(
                llm=getattr(self, "llm", None),
                stage_interview_history=stage_interview_history,
                latest_digital_emotion=latest_digital_emotion,
                latest_daily_reflection=reflection_for_decision(latest_daily_reflection),
                latest_event_attribution=latest_event_attribution,
                survey_summary=survey_summary,
                event_log_summary=_summarize_event_log_for_interview(event_log),
            )
            return json.dumps(result.to_dict(), ensure_ascii=False)

        return await super().do_interview(question)

    @traced_agent_tick
    async def forward(self):
        self.step_count += 1
        day, t = self.environment.get_datetime()
        if os.environ.get("PROTO_LLM_TRACE_DIR"):
            bind_trace_context(
                agent_id=int(self.id), simulation_day=int(day),
                talkingdata_day=simulation_day_to_talkingdata_day(int(day)),
                hour=int(round(float(t))) // 3600 % 24, tick_seconds=float(t),
                world=os.environ.get("WORLD_NAME", ""),
                _device_id=await self.memory.status.get("proto_app_entry_replay_device_id", ""),
            )
        env = dict(self.environment.environment)
        current_day = int(day)
        existing_task_raw = await self.memory.status.get("proto_assigned_task_json", "")
        has_existing_task = existing_task_raw not in (None, "", "null")
        runtime_config = load_runtime_config()
        entry_mode = runtime_config.proto_task_entry_mode
        mode = getattr(runtime_config, "proto_hourly_intention_mode", "legacy")
        talkingdata_day = simulation_day_to_talkingdata_day(current_day)
        opportunity_replay = (mode == "opportunity_v1" and entry_mode == "app_context_replay_then_llm_rollout"
                              and talkingdata_day in runtime_config.proto_app_entry_replay_days)
        if opportunity_replay:
            habit = await self.memory.status.get("proto_app_entry_habit_memory", {})
            if (habit.get("last_updated_day"), habit.get("last_updated_hour")) == (
                    talkingdata_day, monotonic_sim_hour(current_day, float(t)) % 24):
                return 0.0
        is_entry_tick = (
            is_task_window_tick(float(t))
            if entry_mode == "fixed_assignment"
            else self._is_mobile_entry_eval_tick(
                tick_seconds=float(t),
                interval_minutes=(
                    runtime_config.proto_mobile_intention_eval_interval_minutes
                ),
            )
        )
        if not has_existing_task and not is_entry_tick:
            await self._run_minimal_daily_housekeeping(
                current_day=current_day,
                env=env,
            )
            decision = (
                skipped_mobile_entry_decision(
                    agent_id=int(self.id),
                    day=int(day),
                    tick_seconds=float(t),
                    entry_mode=entry_mode,
                )
                if entry_mode != "fixed_assignment"
                else None
            )
            await DigitalHelplessnessAgent._write_mobile_entry_idle_state(
                self,
                decision,
            )
            return 0.0
        helplessness = _clamp(
            _safe_float(await self.memory.status.get("helplessness_score", 0.0))
        )
        trust = _clamp(_safe_float(await self.memory.status.get("trust_in_apps", 0.0)))
        avoidance = _clamp(
            _safe_float(await self.memory.status.get("avoidance_tendency", 0.0))
        )
        survey_summary = await self._build_survey_summary()
        survey_helplessness_index = float(
            survey_summary["survey_helplessness_index"]
        )
        survey_withdrawal_index = float(survey_summary["survey_withdrawal_index"])
        survey_self_efficacy_index = float(
            survey_summary["survey_self_efficacy_index"]
        )
        survey_support_index = float(survey_summary["survey_support_index"])
        survey_usefulness_index = float(survey_summary["survey_usefulness_index"])
        survey_anxiety_index = float(survey_summary["survey_anxiety_index"])
        event_log = _decode_json_list(await self.memory.status.get("event_log", []))
        task_domain_memory = await self.memory.status.get("task_domain_memory", {})
        help_effect_memory = await self.memory.status.get("help_effect_memory", {})
        recent_episode_buffer = await self.memory.status.get("recent_episode_buffer", [])
        rationale_memory = await self.memory.status.get("rationale_memory", [])
        raw_digital_emotion_state = await self.memory.status.get(
            "digital_emotion_state", {}
        )
        digital_emotion_state = prepare_digital_emotion_state_for_day(
            raw_digital_emotion_state,
            target_day=current_day,
        )
        if digital_emotion_state.to_dict() != (
            raw_digital_emotion_state if isinstance(raw_digital_emotion_state, dict) else {}
        ):
            await self.memory.status.update(
                "digital_emotion_state",
                digital_emotion_state.to_dict(),
            )
        current_stage_key = str(
            env.get("digital_stage") or env.get("stage_name") or ""
        ).strip()
        previous_stage_key = str(
            await self.memory.status.get("proto_active_stage_key", "")
        ).strip()
        stage_updates, stage_changed = build_stage_transition_updates(
            current_stage_key=current_stage_key,
            previous_stage_key=previous_stage_key,
            helplessness=helplessness,
        )
        for key, value in stage_updates.items():
            await self.memory.status.update(key, value)
        reflection_updates, generated_reflection = await maybe_generate_daily_reflection(
            llm=getattr(self, "llm", None),
            current_day=current_day,
            last_reflection_day=_safe_int(
                await self.memory.status.get("proto_last_reflection_day", -1),
                -1,
            ),
            event_log=event_log,
            digital_emotion_state=digital_emotion_state.to_dict(),
            task_domain_memory=task_domain_memory,
            help_effect_memory=help_effect_memory,
            reflection_history=await self.memory.status.get(
                "proto_daily_reflection_history", []
            ),
        )
        for key, value in reflection_updates.items():
            await self.memory.status.update(key, value)
        await self.memory.status.update("proto_last_housekeeping_day", current_day)
        current_daily_reflection = reflection_for_decision(
            reflection_updates.get("proto_daily_reflection")
            if reflection_updates.get("proto_daily_reflection") is not None
            else await self.memory.status.get("proto_daily_reflection", {})
        )
        if stage_changed:
            event_log = []
        if generated_reflection is not None:
            current_reflection_count = _safe_int(
                await self.memory.status.get("proto_stage_daily_reflection_count", 0),
                0,
            )
            await self.memory.status.update(
                "proto_stage_daily_reflection_count",
                current_reflection_count + 1,
            )
        task = decode_task(existing_task_raw)
        entry_profile = (
            await self._build_stable_mobile_entry_profile()
            if runtime_config.proto_task_entry_mode != "fixed_assignment"
            else None
        )
        replay_device_id = ""
        replay_selected_rank = 0
        if runtime_config.proto_task_entry_mode in {
            "app_context_replay_bundle",
            "app_context_replay_then_llm_rollout",
        }:
            replay_device_id = str(
                await self.memory.status.get(
                    "proto_app_entry_replay_device_id",
                    "",
                )
                or ""
            ).strip()
            replay_selected_rank = _safe_int(
                await self.memory.status.get(
                    "proto_app_entry_replay_selected_rank",
                    0,
                ),
                0,
            )
        rollout_result: AppEntryRolloutResult | None = None
        ledger = None
        intention_args = {}
        sim_hour = monotonic_sim_hour(current_day, float(t))
        persistent_goals = getattr(runtime_config, "proto_goal_continuity", "single") == "persistent"
        confidence_contract = getattr(runtime_config, "proto_hourly_confidence_contract", "legacy_gate")
        max_defer_hours = getattr(runtime_config, "proto_hourly_intention_max_defer_hours", 24)
        if (
            runtime_config.proto_task_entry_mode
            == "app_context_replay_then_llm_rollout"
            and 4 <= talkingdata_day <= 7
        ):
            hourly_episodes = recent_episode_buffer or extract_event_log_episodes(
                event_log, simulation_day=int(day), tick_seconds=float(t),
            )
            if mode == "opportunity_v1":
                ledger = IntentionLedger(await self.memory.status.get("proto_goal_state_json", {}))
                if sim_hour <= ledger.state["last_decided_hour"]:
                    return 0.0
                bind_trace_context(mode=mode, monotonic_sim_hour=sim_hour, model=os.getenv("LLM_MODEL"))
                await self._prepare_hourly_offers(
                    ledger, task=task, day=current_day, tick=float(t), env=env, config=runtime_config,
                    episodes=hourly_episodes, sim_hour=sim_hour,
                )
                for expired_id in ledger.expire(sim_hour):
                    trace_record("opportunity_expired", module="hourly_intention", opportunity_id=expired_id)
                task = None
                if persistent_goals:
                    history = await self.memory.status.get("proto_app_entry_rollout_rows_json", [])
                    prior = history[-1] if history else {}
                    previous_activity = None
                    if prior and (prior["talkingdata_day"] - 1) * 24 + prior["hour"] == sim_hour - 1:
                        previous_activity = {
                            "sim_hour": sim_hour - 1,
                            "choice": prior["entry_status"].removeprefix("intention_"),
                            "app_context_counts": prior["app_context_counts"],
                        }
                    # Only an explicit current notice can establish a helper's availability.
                    # Background support intensity does not say whether a family member is present.
                    helper_notice = env.get("family_help_available")
                    helper_available = helper_notice if type(helper_notice) is bool else None
                    cues = ledger.observe_cues(sim_hour, helper_available=helper_available, previous_activity=previous_activity)
                goal_before = deepcopy(ledger.goal)
                visible = ledger.visible(sim_hour)
                suppressed = []
                if ledger.event_review:
                    visible_ids = {item["opportunity_id"] for item in visible}
                    suppressed = [oid for oid, offer in ledger.state["opportunities"].items()
                                  if "left_pending_at_sim_hour" in offer and oid not in visible_ids]
                decision_goal = None if goal_before and goal_before["opportunity_id"] in suppressed else goal_before
                intention_args = dict(hourly_intention_mode=mode, available_opportunities=visible,
                                      current_intention=decision_goal, goal_review_due=ledger.review_due(sim_hour),
                                      max_defer_hours=max_defer_hours)
                if persistent_goals:
                    intention_args["persistent_goals"] = True
                if ledger.event_review:
                    intention_args["pending_review_policy"] = "event_v1"
                if getattr(runtime_config, "proto_needs_sees_actionable_tasks", False):
                    intention_args["needs_sees_actionable_tasks"] = True
                intention_audit = {
                    "opportunity_ids": [item["opportunity_id"] for item in visible],
                    "goal_state_before": goal_before, "raw_choice": None, "accepted_choice": None,
                    "executed_choice": None, "task_started": False, "repair_count": 0,
                    "parse_status": "not_received", "rejection_reason": None, "input_episode_ids": [],
                    "visible_observation_hash": hashlib.sha256(
                        json.dumps(intention_args, sort_keys=True).encode()
                    ).hexdigest()[:16],
                }
                if runtime_config.proto_app_entry_plan_prompt_version == RESIDENT_DECISION_PLAN_VERSION:
                    intention_audit["retry_review_version"] = (PERSISTENT_RETRY_REVIEW_VERSION if persistent_goals
                                                              else runtime_config.proto_retry_review_version)
                if confidence_contract == "annotate_v1":
                    intention_audit["confidence_contract"] = confidence_contract
                if persistent_goals:
                    intention_audit.update(goal_continuity="persistent", goal_cues=cues,
                                           previous_activity=previous_activity, helper_available=helper_available,
                                           visible_opportunities=deepcopy(visible), goal_review_due=ledger.review_due(sim_hour))
                if ledger.event_review:
                    intention_audit.update(pending_review_policy="event_v1", suppressed_pending_ids=suppressed,
                                           reconsideration_cues=deepcopy(ledger.state["goal_cues"]["pending_items"]))
            elif runtime_config.proto_scheduled_login_hour is not None:
                login = scheduled_login_for_day(
                    hour=runtime_config.proto_scheduled_login_hour, agent_id=int(self.id),
                    day=current_day, tick_seconds=float(t), env=env, existing_task=task,
                    last_scheduled_day=await self.memory.status.get("proto_last_scheduled_login_day", -1),
                    difficulty_arm=runtime_config.proto_login_difficulty_arm,
                    scenario=getattr(runtime_config, "proto_scheduled_login_scenario", "original"),
                )
                if login is not None:
                    task = login
                    updates = build_task_surface_updates(task=task, day=current_day, tick_seconds=float(t))
                    for key, value in updates.items():
                        await self.memory.status.update(key, value)
                    await self.memory.status.update("proto_last_scheduled_login_day", current_day)
                    trace_record(
                        "scheduled_login", module="task_schedule", task_id=task.task_id,
                        task_family=task.task_family, scheduled_hour=runtime_config.proto_scheduled_login_hour,
                        difficulty_arm=runtime_config.proto_login_difficulty_arm, assigned_difficulty=task.difficulty,
                        nominal_difficulty_delta=scheduled_login_difficulty_delta(
                            runtime_config.proto_login_difficulty_arm, talkingdata_day),
                    )
            try:
                rollout_result = await run_app_entry_rollout_hour(
                    llm=getattr(self, "llm", None),
                    agent_id=int(self.id),
                    simulation_day=int(day),
                    tick_seconds=float(t),
                    environment=env,
                    stable_profile=entry_profile,
                    device_id=replay_device_id,
                    selected_rank=replay_selected_rank,
                    habit_memory=await self.memory.status.get(
                        "proto_app_entry_habit_memory", {}
                    ),
                    day4_snapshot=await self.memory.status.get(
                        "proto_day4_replay_snapshot", {}
                    ),
                    recent_rollout_rows=await self.memory.status.get(
                        "proto_app_entry_rollout_rows_json", []
                    ),
                    recent_task_episodes=hourly_episodes,
                    plan_event_log=event_log if ledger is not None else None,
                    plan_episode_history=(await self.memory.status.get("proto_plan_episode_history", {})
                                          if ledger is not None else None),
                    latest_reflection=current_daily_reflection,
                    helplessness=helplessness,
                    trust=trust,
                    avoidance=avoidance,
                    needs_prompt_version=(
                        runtime_config.proto_app_entry_needs_prompt_version
                    ),
                    phone_use_needs_version=runtime_config.proto_app_entry_phone_use_needs_version,
                    hourly_evidence_mode=runtime_config.proto_hourly_evidence_mode,
                    paired_environment_seed=runtime_config.proto_paired_environment_seed,
                    plan_prompt_version=(
                        runtime_config.proto_app_entry_plan_prompt_version
                    ),
                    json_attempts=(
                        runtime_config.proto_app_entry_rollout_json_attempts
                    ),
                    min_confidence=(
                        runtime_config.proto_app_entry_rollout_min_confidence
                    ),
                    top_k=runtime_config.proto_app_entry_rollout_top_k,
                    absolute_exposure_cap=(
                        runtime_config.proto_app_entry_rollout_max_exposures
                    ),
                    timeout=runtime_config.proto_llm_psychology_timeout,
                    retries=runtime_config.proto_llm_psychology_retries,
                    task_opportunity_mapping_path=(
                        runtime_config.proto_task_opportunity_mapping_path
                    ),
                    task_occurrence_gate_enabled=(
                        runtime_config.proto_task_occurrence_gate_enabled
                    ),
                    task_occurrence_prior_path=(
                        runtime_config.proto_task_occurrence_prior_path
                    ),
                    task_occurrence_gate_multiplier=(
                        runtime_config.proto_task_occurrence_gate_multiplier
                    ),
                    existing_task_pending=task is not None,
                    task_phone_policy=getattr(runtime_config, "proto_task_phone_policy", "combined"),
                    confidence_contract=confidence_contract,
                    noticeboard_target_contract=getattr(runtime_config, "proto_noticeboard_target_contract", NOTICEBOARD_TARGET_CONTRACT),
                    **intention_args,
                )
                if ledger is not None:
                    plan = rollout_result.plan
                    intention_audit.update(
                        raw_choice=plan.audit.get("raw_choice"), repaired_choice=plan.audit.get("repaired_choice"),
                        repair_count=plan.audit.get("repair_requests", 0), parse_status=plan.audit["parse_status"],
                        input_episode_ids=plan.audit["input_episode_ids"],
                        visible_observation_hash=plan.audit["input_packet_hash"],
                    )
                    # A rejected plan must leave the previous goal and its counters intact.
                    routed_ledger = IntentionLedger(ledger.state)
                    task = self._route_hourly_plan(
                        rollout_result, routed_ledger, sim_hour=sim_hour, max_defer_hours=max_defer_hours,
                    )
                    ledger = routed_ledger
                    intention_audit.update(accepted_choice=plan.intent, executed_choice=plan.intent["kind"],
                                           task_started=task is not None)
                    if confidence_contract == "annotate_v1":
                        intention_audit.update(plan_confidence=plan.confidence, low_confidence=plan.audit["low_confidence"])
                    if "task_phone_resolution" in rollout_result.decision.audit:
                        intention_audit["task_phone_resolution"] = rollout_result.decision.audit["task_phone_resolution"]
            except (LLMRunInterrupted, TraceWriteError):
                raise
            except Exception as exc:
                if ledger is not None:
                    rollout_result = None
                    task = None
                    failed_audit = getattr(exc, "audit", {})
                    intention_audit.update(
                        raw_choice=failed_audit.get("raw_choice", intention_audit["raw_choice"]),
                        repaired_choice=failed_audit.get("repaired_choice"), rejection_reason=str(exc),
                        visible_observation_hash=failed_audit.get("input_packet_hash", intention_audit["visible_observation_hash"]),
                        input_episode_ids=failed_audit.get("input_episode_ids", intention_audit["input_episode_ids"]),
                        repair_count=failed_audit.get("repair_requests", intention_audit["repair_count"]),
                        parse_status=failed_audit.get("parse_status", "technical_failure"),
                    )
                    # A failed ordinary activity still leaves an independently accepted task disposition in force.
                    disposition = failed_audit.get("validated_task_intent")
                    if disposition is not None:
                        if disposition["kind"] not in {"leave_pending", "defer_goal", "drop_goal", "recall_goal", "check_noticeboard"}:
                            raise ValueError("Unexpected task disposition on ordinary phone failure") from exc
                        ledger.apply(disposition, sim_hour=sim_hour, max_defer_hours=max_defer_hours)
                        intention_audit.update(accepted_choice=disposition, executed_choice=disposition["kind"],
                                               task_phone_resolution=failed_audit["task_phone_resolution"])
                        if confidence_contract == "annotate_v1":
                            intention_audit.update(plan_confidence=failed_audit["plan_confidence"],
                                                   low_confidence=failed_audit["low_confidence"])
                entry_decision = failed_rollout_entry_decision(
                    agent_id=int(self.id),
                    device_id=replay_device_id,
                    simulation_day=int(day),
                    talkingdata_day=talkingdata_day,
                    tick_seconds=float(t),
                    entry_mode=runtime_config.proto_task_entry_mode,
                    error=exc,
                )
                if ledger is not None and "task_phone_resolution" in intention_audit:
                    entry_decision.audit["task_phone_resolution"] = intention_audit["task_phone_resolution"]
                if ledger is not None and confidence_contract == "annotate_v1":
                    entry_decision.audit.update({k: intention_audit[k] for k in
                                                 ("confidence_contract", "plan_confidence", "low_confidence") if k in intention_audit})
                task_updates = {}
            else:
                entry_decision = rollout_result.decision
                if ledger is not None:
                    task_updates = build_task_surface_updates(task=task, day=current_day, tick_seconds=float(t)) if task else {}
                elif task is None:
                    task = entry_decision.task
                    task_updates = (
                        build_task_surface_updates(
                            task=task,
                            day=int(day),
                            tick_seconds=float(t),
                        )
                        if task is not None
                        else {}
                    )
                else:
                    task_updates = {}
            if ledger is not None:
                if ((confidence_contract == "annotate_v1" or ledger.event_review) and rollout_result is None
                        and intention_audit["executed_choice"] is None):
                    ledger.mark_cues_unanswered()
                if ledger.event_review:
                    intention_audit["left_pending_ids"] = [
                        oid for oid, offer in ledger.state["opportunities"].items()
                        if offer.get("left_pending_at_sim_hour") == sim_hour
                    ]
                ledger.state["last_decided_hour"] = sim_hour
                await self.memory.status.update("proto_goal_state_json", ledger.state)
                target = ledger.state["goal"] if (ledger.goal or intention_audit["executed_choice"] in {"drop_goal", "check_noticeboard"}) else None
                if intention_audit["executed_choice"] == "check_noticeboard":
                    intention_audit["noticeboard_result"] = deepcopy(target["noticeboard_result"])
                intention_audit.update(
                    goal_state_after=deepcopy(target), goal_id=target["goal_id"] if target else None,
                    opportunity_id=target["opportunity_id"] if target else None,
                    task_id=task.task_id if task else None, decision_index=target["decision_index"] if target else 0,
                    operation_attempt_count=target["operation_attempt_count"] if target else 0,
                    next_review_at=target["next_review_at_sim_hour"] if target else None,
                    technical_failure=rollout_result is None,
                )
                entry_decision.audit["hourly_routing"] = intention_audit
                trace_record("hourly_intention", module="hourly_intention",
                             status="technical_failure" if rollout_result is None else "accepted", **intention_audit)
        else:
            if (
                runtime_config.proto_task_entry_mode
                == "app_context_replay_then_llm_rollout"
                and talkingdata_day not in runtime_config.proto_app_entry_replay_days
            ):
                raise ValueError(
                    "combined app-entry mode only supports TalkingData days 1..7"
                )
            effective_entry_mode = (
                "app_context_replay_bundle"
                if runtime_config.proto_task_entry_mode
                == "app_context_replay_then_llm_rollout"
                else "mobile_intention_rule"
                if runtime_config.proto_task_entry_mode
                == "mobile_intention_llm_rerank_online_mc"
                else "app_context_rule"
                if runtime_config.proto_task_entry_mode
                == "app_context_llm_rerank_online_mc"
                else runtime_config.proto_task_entry_mode
            )
            task, task_updates, _, entry_decision = assign_task_with_entry_decision(
                existing_task=task,
                agent_id=int(self.id),
                day=int(day),
                tick_seconds=float(t),
                env=env,
                entry_mode=effective_entry_mode,
                stable_profile=entry_profile,
                calibration_path=(
                    runtime_config.proto_mobile_intention_calibration_path
                ),
                mapping_path=runtime_config.proto_mobile_intention_mapping_path,
                app_context_prior_path=(
                    runtime_config.proto_app_context_prior_path
                ),
                task_opportunity_mapping_path=(
                    runtime_config.proto_task_opportunity_mapping_path
                ),
                confidence_threshold=(
                    runtime_config.proto_mobile_intention_confidence_threshold
                ),
                task_occurrence_gate_enabled=(
                    runtime_config.proto_task_occurrence_gate_enabled
                ),
                task_occurrence_prior_path=(
                    runtime_config.proto_task_occurrence_prior_path
                ),
                task_occurrence_gate_multiplier=(
                    runtime_config.proto_task_occurrence_gate_multiplier
                ),
                replay_bundle_path=runtime_config.proto_app_entry_replay_bundle_path,
                replay_device_path=runtime_config.proto_app_entry_replay_device_path,
                replay_days=runtime_config.proto_app_entry_replay_days,
                replay_device_id=replay_device_id,
                replay_selected_rank=replay_selected_rank,
            )
        if (
            entry_decision is not None
            and runtime_config.proto_task_entry_mode
            == "mobile_intention_llm_rerank_online_mc"
        ):
            selected_override, rerank_audit = (
                await self._resolve_mobile_entry_rerank_override(
                    entry_decision=entry_decision,
                    runtime_config=runtime_config,
                    stable_profile=entry_profile,
                    day=int(day),
                    tick_seconds=float(t),
                )
            )
            task, task_updates, _, entry_decision = assign_task_with_entry_decision(
                existing_task=None,
                agent_id=int(self.id),
                day=int(day),
                tick_seconds=float(t),
                env=env,
                entry_mode=runtime_config.proto_task_entry_mode,
                stable_profile=entry_profile,
                calibration_path=(
                    runtime_config.proto_mobile_intention_calibration_path
                ),
                mapping_path=runtime_config.proto_mobile_intention_mapping_path,
                app_context_prior_path=(
                    runtime_config.proto_app_context_prior_path
                ),
                task_opportunity_mapping_path=(
                    runtime_config.proto_task_opportunity_mapping_path
                ),
                confidence_threshold=(
                    runtime_config.proto_mobile_intention_confidence_threshold
                ),
                selected_intention_override=selected_override,
                rerank_audit_payload=rerank_audit,
                rerank_top_k=int(runtime_config.proto_mobile_intention_rerank_top_k),
                task_occurrence_gate_enabled=(
                    runtime_config.proto_task_occurrence_gate_enabled
                ),
                task_occurrence_prior_path=(
                    runtime_config.proto_task_occurrence_prior_path
                ),
                task_occurrence_gate_multiplier=(
                    runtime_config.proto_task_occurrence_gate_multiplier
                ),
            )
        if (
            entry_decision is not None
            and runtime_config.proto_task_entry_mode
            == "app_context_llm_rerank_online_mc"
        ):
            selected_override, rerank_audit = (
                await self._resolve_app_context_entry_rerank_override(
                    entry_decision=entry_decision,
                    runtime_config=runtime_config,
                    stable_profile=entry_profile,
                    day=int(day),
                    tick_seconds=float(t),
                )
            )
            task, task_updates, _, entry_decision = assign_task_with_entry_decision(
                existing_task=None,
                agent_id=int(self.id),
                day=int(day),
                tick_seconds=float(t),
                env=env,
                entry_mode=runtime_config.proto_task_entry_mode,
                stable_profile=entry_profile,
                calibration_path=(
                    runtime_config.proto_mobile_intention_calibration_path
                ),
                mapping_path=runtime_config.proto_mobile_intention_mapping_path,
                app_context_prior_path=(
                    runtime_config.proto_app_context_prior_path
                ),
                task_opportunity_mapping_path=(
                    runtime_config.proto_task_opportunity_mapping_path
                ),
                confidence_threshold=(
                    runtime_config.proto_mobile_intention_confidence_threshold
                ),
                selected_intention_override=selected_override,
                rerank_audit_payload=rerank_audit,
                rerank_top_k=int(runtime_config.proto_mobile_intention_rerank_top_k),
                task_occurrence_gate_enabled=(
                    runtime_config.proto_task_occurrence_gate_enabled
                ),
                task_occurrence_prior_path=(
                    runtime_config.proto_task_occurrence_prior_path
                ),
                task_occurrence_gate_multiplier=(
                    runtime_config.proto_task_occurrence_gate_multiplier
                ),
            )
        if entry_decision is not None:
            if runtime_config.proto_task_entry_mode == "mobile_intention_llm_shadow":
                entry_decision.audit["llm_shadow"] = (
                    await self._build_mobile_entry_llm_shadow(
                        entry_decision=entry_decision,
                        runtime_config=runtime_config,
                        stable_profile=entry_profile,
                        day=int(day),
                        tick_seconds=float(t),
                    )
                )
            entry_decision.audit["entry_eval_interval_minutes"] = (
                runtime_config.proto_mobile_intention_eval_interval_minutes
            )
            if rollout_result is not None:
                await self._persist_rollout_entry_state(rollout_result)
                trace_record("entry", module="app_entry", status="ok",
                             primary_context=rollout_result.bundle.primary_context,
                             task_generated=rollout_result.decision.task_generated)
            elif entry_decision.entry_status == "llm_rollout_error":
                await self._persist_rollout_error_state(entry_decision)
                trace_record("entry", module="app_entry", status="llm_rollout_error")
            await self.memory.status.update(
                "proto_mobile_entry_decision",
                entry_decision.to_dict(),
            )
        for key, value in task_updates.items():
            await self.memory.status.update(key, value)
        if task is None:
            await self._write_mobile_entry_idle_state(entry_decision)
            await self._persist_completed_replay_hour(entry_decision)
            return 0.0

        bind_trace_context(task_id=task.task_id, task_family=task.task_family)
        consecutive_failures = _safe_int(
            await self.memory.status.get("proto_consecutive_failures", 0)
        )
        support_quality = support_quality_from_env(env)
        baseline_memory_features = extract_memory_features(
            task=task,
            helplessness_score=helplessness,
            task_domain_memory=task_domain_memory,
            help_effect_memory=help_effect_memory,
            recent_episode_buffer=recent_episode_buffer,
            digital_emotion_state=digital_emotion_state.to_dict(),
            psychology_mode=runtime_config.proto_llm_psychology_mode,
        )
        profile_summary = await self._build_task_appraisal_profile_summary()
        recent_episode_summary = {
            "recent_negative_feedback_ratio": baseline_memory_features.recent_negative_feedback_ratio,
            "recent_avoid_ratio": baseline_memory_features.recent_avoid_ratio,
            "recent_help_seek_ratio": baseline_memory_features.recent_help_seek_ratio,
            "recent_same_task_failure_count": baseline_memory_features.recent_same_task_failure_count,
            "recent_failure_pressure": baseline_memory_features.recent_failure_pressure,
        }
        task_relevant_memory_packet = _build_task_relevant_memory_packet(
            task=task,
            task_domain_memory=task_domain_memory,
            help_effect_memory=help_effect_memory,
            recent_episode_summary=recent_episode_summary,
            event_log=event_log,
            recent_episode_buffer=recent_episode_buffer,
            simulation_day=int(day),
            tick_seconds=float(t),
        )
        cross_task_recent_context = {
            "recent_cross_task_events_tail": _extract_cross_task_event_tail(
                task_family=task.task_family,
                event_log=event_log,
                limit=4,
            )
        }
        relevant_mastery_summary = _build_relevant_mastery_summary(
            task_relevant_memory_packet
        )
        stage_interview_history = await self.memory.status.get(
            "proto_stage_interview_history",
            [],
        )
        latest_stage_quote = _latest_stage_quote(stage_interview_history)
        world_context = {
            "digital_stage": current_stage_key,
            "friction_level": _safe_int(env.get("friction_level", 0), 0),
            "malicious_friction_level": _safe_int(
                env.get("malicious_friction_level", 0), 0
            ),
            "complexity_level": _safe_int(env.get("complexity_level", 0), 0),
            "risk_level": _safe_int(env.get("risk_level", 0), 0),
            "assist_level": _safe_int(env.get("assist_level", 0), 0),
            "accessibility_level": _safe_int(env.get("accessibility_level", 0), 0),
            "human_support_level": _safe_int(env.get("human_support_level", 0), 0),
        }
        task_appraisal_retrieval_packet = await self._retrieve_task_episodic_memory(
            runtime_config=runtime_config,
            task=task,
        )
        task_appraisal = await resolve_task_appraisal(
            llm=getattr(self, "llm", None),
            task=task,
            stage_key=current_stage_key,
            world_context=world_context,
            profile_summary=profile_summary,
            task_relevant_memory=task_relevant_memory_packet,
            helplessness_now=helplessness,
            task_self_efficacy=baseline_memory_features.task_self_efficacy,
            help_success_rate_smoothed=baseline_memory_features.help_success_rate_smoothed,
            recent_episode_summary=recent_episode_summary,
            digital_emotion_state=digital_emotion_state.to_dict(),
            retrieved_episodic_memory=task_appraisal_retrieval_packet,
        )
        memory_features = extract_memory_features(
            task=task,
            helplessness_score=helplessness,
            task_domain_memory=task_domain_memory,
            help_effect_memory=help_effect_memory,
            recent_episode_buffer=recent_episode_buffer,
            digital_emotion_state=digital_emotion_state.to_dict(),
            task_appraisal_result=task_appraisal.to_dict(),
            psychology_mode=runtime_config.proto_llm_psychology_mode,
        )
        rule_strategy_weights = compute_rule_strategy_weights(
            effective_helplessness=memory_features.effective_helplessness,
            support_quality=support_quality,
            task_difficulty=task.difficulty,
            consecutive_failures=consecutive_failures,
            task_self_efficacy=memory_features.task_self_efficacy,
            help_success_rate_smoothed=memory_features.help_success_rate_smoothed,
            recent_negative_feedback_ratio=memory_features.recent_negative_feedback_ratio,
            recent_same_task_failure_count=memory_features.recent_same_task_failure_count,
        )
        strategy_deliberation = await resolve_strategy_deliberation(
            prompt_format=runtime_config.proto_llm_strategy_prompt_format,
            llm=getattr(self, "llm", None),
            task=task,
            task_appraisal=task_appraisal.to_dict(),
            effective_helplessness=memory_features.effective_helplessness,
            task_self_efficacy=memory_features.task_self_efficacy,
            help_success_rate_smoothed=memory_features.help_success_rate_smoothed,
            recent_negative_feedback_ratio=memory_features.recent_negative_feedback_ratio,
            recent_same_task_failure_count=memory_features.recent_same_task_failure_count,
            digital_emotion_state=digital_emotion_state.to_dict(),
            daily_reflection=current_daily_reflection,
            rule_weights=rule_strategy_weights,
            profile_summary=profile_summary,
            task_relevant_memory=task_relevant_memory_packet,
            recent_episode_summary=recent_episode_summary,
            retrieved_episodic_memory=task_appraisal_retrieval_packet,
        )
        bayesian_policy_reference_audit = build_semantic_reference_policy(
            reference_mode=runtime_config.proto_bayesian_policy_lite_reference_mode,
            hybrid_reference=strategy_deliberation.final_weights,
            llm_weights=strategy_deliberation.llm_weights,
            llm_confidence=strategy_deliberation.confidence,
            llm_reason=strategy_deliberation.reason,
            llm_status=strategy_deliberation.status,
            llm_source=strategy_deliberation.source,
            rule_weights=rule_strategy_weights,
            lambda_llm=runtime_config.proto_bayesian_policy_lite_lambda_llm,
            min_llm_confidence=(
                runtime_config.proto_bayesian_policy_lite_min_llm_confidence
            ),
        )
        bayesian_policy_memory_pre, bayesian_policy_pre_audit = (
            compute_bayesian_policy_shadow(
                raw_memory=await self.memory.status.get(
                    "proto_bayesian_policy_memory",
                    {},
                ),
                mode=runtime_config.proto_bayesian_policy_lite_mode,
                task_family=task.task_family,
                strategy_reference=bayesian_policy_reference_audit.get("pi_ref"),
                task_difficulty=task.difficulty,
                env=env,
                task_appraisal=task_appraisal.to_dict(),
                tau=runtime_config.proto_bayesian_policy_lite_tau,
                confidence_k=runtime_config.proto_bayesian_policy_lite_confidence_k,
                rho=runtime_config.proto_bayesian_policy_lite_rho,
                weight=runtime_config.proto_bayesian_policy_lite_weight,
                utility_profile=(
                    runtime_config.proto_bayesian_policy_lite_utility_profile
                ),
                gate_threshold=(
                    runtime_config.proto_bayesian_policy_lite_gate_threshold
                ),
                entropy_threshold=(
                    runtime_config.proto_bayesian_policy_lite_entropy_threshold
                ),
                max_delta=runtime_config.proto_bayesian_policy_lite_max_delta,
                prob_floor=runtime_config.proto_bayesian_policy_lite_prob_floor,
                day=int(day),
            )
        )
        bayesian_policy_pre_audit.update(bayesian_policy_reference_audit)
        huys_dayan_memory_pre, huys_dayan_before_audit = (
            compute_huys_dayan_lite_before_event_audit(
                raw_policy_memory=bayesian_policy_memory_pre,
                raw_controllability_memory=await self.memory.status.get(
                    "proto_bayesian_controllability_lite_memory",
                    {},
                ),
                mode=runtime_config.proto_huys_dayan_lite_controllability_mode,
                task_family=task.task_family,
                confidence_k=runtime_config.proto_huys_dayan_lite_confidence_k,
                min_action_updates=(
                    runtime_config.proto_huys_dayan_lite_min_action_updates
                ),
                use_avoid_in_main_score=(
                    runtime_config.proto_huys_dayan_lite_use_avoid_in_main_score
                ),
                weight_entropy=runtime_config.proto_huys_dayan_lite_weight_entropy,
                weight_contrast=runtime_config.proto_huys_dayan_lite_weight_contrast,
                weight_chi=runtime_config.proto_huys_dayan_lite_weight_chi,
                utility_profile=(
                    runtime_config.proto_bayesian_policy_lite_utility_profile
                ),
                day=int(day),
                env=env,
                task_appraisal=task_appraisal.to_dict(),
            )
        )
        exp_seed = _safe_int(os.getenv("EXP_SEED", "101"), 101)
        pair_seed = _safe_int(os.getenv("PARALLEL_PAIR_SEED", str(exp_seed)), exp_seed)
        world_name = str(os.getenv("WORLD_NAME", "baseline_low_friction"))
        base_rng_seed = (
            exp_seed * 10000019
            + pair_seed * 1000033
            + int(self.id) * 1000003
            + int(day) * 10007
            + int(float(t))
            + sum(ord(ch) for ch in task.task_id)
            + 31 * sum(ord(ch) for ch in world_name)
        )
        strategy_rng = random.Random(base_rng_seed + 17)
        outcome_rng = random.Random(base_rng_seed + 29)
        provider = getattr(self, "paired_random_provider", None)
        if ledger is not None:
            bind_trace_context(opportunity_id=ledger.goal["opportunity_id"], goal_id=ledger.goal["goal_id"],
                               decision_index=ledger.goal["decision_index"])
        if provider is not None and 4 <= talkingdata_day <= 7:
            # Harness-only injection. IDs and ordinals are independent of treatment and execution time.
            index = ledger.goal["decision_index"] if ledger is not None else 1 + int(task.defer_count)
            profile_id = getattr(self, "paired_profile_id", self.id)
            pair_key = (profile_id, opportunity_id_for_task(task.task_id), index)
            strategy_rng = provider.rng(*pair_key, "strategy")
            outcome_rng = provider.rng(*pair_key, "outcome")
            bind_trace_context(paired_profile_id=profile_id, opportunity_id=pair_key[1],
                               decision_index=index, environment_pair_seed=provider.pair_seed)
            trace_record("paired_streams", module="task", mechanisms=["strategy", "outcome"],
                         profile_id=profile_id, opportunity_id=pair_key[1], decision_index=index,
                         pair_seed=provider.pair_seed)
        gated_lite_final_weights = None
        if runtime_config.proto_bayesian_policy_lite_mode == "gated_lite":
            candidate_weights = bayesian_policy_pre_audit.get("pi_final")
            if isinstance(candidate_weights, dict):
                gated_lite_final_weights = candidate_weights
        huys_dayan_final_weights, huys_dayan_modulation_audit = (
            apply_controllability_gated_modulation(
                mode=runtime_config.proto_huys_dayan_lite_controllability_mode,
                pi_base=gated_lite_final_weights,
                pi_ref=bayesian_policy_pre_audit.get("pi_ref"),
                q_bayes=bayesian_policy_pre_audit.get("q_bayes"),
                before_event_audit=huys_dayan_before_audit,
                gate_threshold=(
                    runtime_config
                    .proto_huys_dayan_lite_modulation_gate_threshold
                ),
                max_delta=(
                    runtime_config.proto_huys_dayan_lite_modulation_max_delta
                ),
                low_c_threshold=runtime_config.proto_huys_dayan_lite_low_c_threshold,
                high_c_threshold=(
                    runtime_config.proto_huys_dayan_lite_high_c_threshold
                ),
                prob_floor=runtime_config.proto_bayesian_policy_lite_prob_floor,
            )
        )
        if huys_dayan_final_weights is not None:
            gated_lite_final_weights = huys_dayan_final_weights
        requested_strategy = choose_attempt_strategy(
            effective_helplessness=memory_features.effective_helplessness,
            support_quality=support_quality,
            task_difficulty=task.difficulty,
            consecutive_failures=consecutive_failures,
            task_self_efficacy=memory_features.task_self_efficacy,
            help_success_rate_smoothed=memory_features.help_success_rate_smoothed,
            recent_negative_feedback_ratio=memory_features.recent_negative_feedback_ratio,
            recent_same_task_failure_count=memory_features.recent_same_task_failure_count,
            strategy_deliberation_result=strategy_deliberation,
            precomputed_final_weights=gated_lite_final_weights,
            rng=strategy_rng,
        )
        support_request, support_response, support_ecology_status = (
            await self._resolve_family_support_response(
                task=task,
                strategy=requested_strategy,
                task_appraisal=task_appraisal,
                task_relevant_memory_packet=task_relevant_memory_packet,
                env=env,
                profile_summary=profile_summary,
                day=int(day),
                tick=float(t),
            )
        )
        support_delivery_status = (
            classify_support_delivery(support_response)
            if requested_strategy.strategy_type == "seek_help_then_attempt"
            else "not_requested"
        )
        support_request_id = support_request.request_id if support_request is not None else ""
        preference = {}
        if support_request is not None:
            preference = {
                "requested_support_style": support_request.requested_support_style,
                "requested_support_style_source": support_request.requested_support_style_source,
            }
        if support_delivery_status == "technical_failure":
            trace_record("decision", module="task", status="technical_failure",
                         requested_action=requested_strategy.strategy_type, action=None,
                         outcome=None, support_request_id=support_request_id,
                         support_status=support_ecology_status, **preference)
            await self.memory.status.update(
                "friction_step_signal",
                {
                    "step_type": "technical_failure",
                    "day": int(day),
                    "tick_seconds": float(t),
                    "task_id": task.task_id,
                    "requested_strategy_type": requested_strategy.strategy_type,
                    "support_request_id": support_request_id,
                    "support_delivery_status": support_delivery_status,
                    "support_ecology_status": support_ecology_status,
                    **preference,
                },
            )
            if ledger is not None:
                ledger.settle(success=False, operation_started=False, episode_id=None)
                await self.memory.status.update("proto_goal_state_json", ledger.state)
                for key, val in clear_task_surface_updates().items():
                    await self.memory.status.update(key, val)
                trace_record("goal_outcome", module="hourly_intention", status="technical_failure",
                             goal_state_after=deepcopy(ledger.goal), operation_started=False, episode_id=None,
                             outcome_type=None, support_delivery_status=support_delivery_status, **preference)
                return 0.0
            if opportunity_replay:
                # The device exposure was observed even when the simulated helper returned no usable answer.
                for key, val in clear_task_surface_updates().items():
                    await self.memory.status.update(key, val)
                await self._persist_completed_replay_hour(entry_decision)
                return 0.0
            raise SupportTechnicalError(
                f"Family support request {support_request_id} failed: {support_ecology_status}"
            )
        strategy = execution_strategy_for_support(requested_strategy, support_response)
        trajectory_result: dict[str, Any] | None = None
        outcome_model_mode = str(runtime_config.proto_outcome_model_mode)
        if (
            outcome_model_mode
            in {"trajectory_shadow", "trajectory_bounded_online_mc"}
            and strategy.strategy_type != "avoid"
        ):
            trajectory_result = await resolve_trajectory_appraisal(
                llm=getattr(self, "llm", None),
                task=task,
                strategy=strategy,
                task_appraisal=task_appraisal.to_dict(),
                memory_features=memory_features.to_dict(),
                env=env,
                profile_summary=profile_summary,
                run_context={
                    "agent_id": int(self.id),
                    "day": int(day),
                    "tick": float(t),
                    "world_name": world_name,
                    "parallel_pair_index": int(
                        os.getenv("PARALLEL_PAIR_INDEX", "0")
                    ),
                    "parallel_world_order": int(
                        os.getenv("PARALLEL_WORLD_ORDER", "0")
                    ),
                },
            )
            if outcome_model_mode == "trajectory_bounded_online_mc" and str(
                trajectory_result.get("status", "")
            ) not in {"ok", "ok_repaired"}:
                invalid_policy = str(
                    getattr(
                        runtime_config,
                        "proto_outcome_trajectory_invalid_policy",
                        "fail_run",
                    )
                )
                if invalid_policy != "rule_fallback_with_audit":
                    raise ValueError(
                        "trajectory_bounded_online_mc requires valid trajectory appraisal: "
                        + str(
                            trajectory_result.get("invalid_reason")
                            or trajectory_result.get("status")
                        )
                    )
        outcome = resolve_attempt_outcome(
            task=task,
            strategy=strategy,
            helplessness=helplessness,
            env=env,
            consecutive_failures=consecutive_failures,
            rng=outcome_rng,
            outcome_model_mode=outcome_model_mode,
            task_appraisal=task_appraisal.to_dict(),
            memory_features=memory_features.to_dict(),
            trajectory_result=trajectory_result,
            trajectory_config={
                "alpha": runtime_config.proto_outcome_trajectory_alpha,
                "max_outcome_shift": (
                    runtime_config.proto_outcome_trajectory_max_outcome_shift
                ),
                "max_tvd": runtime_config.proto_outcome_trajectory_max_tvd,
                "min_confidence": (
                    runtime_config.proto_outcome_trajectory_min_confidence
                ),
                "invalid_policy": (
                    runtime_config.proto_outcome_trajectory_invalid_policy
                ),
            },
            support_response=support_response,
        )
        outcome.support_ecology_status = str(support_ecology_status)
        if support_response is not None:
            outcome.support_response_json = json.dumps(
                support_response.to_dict(),
                ensure_ascii=False,
                sort_keys=True,
            )
            if support_response.helper_agent_id is not None:
                outcome.helper_agent_id = support_response.helper_agent_id
        calibration = await calibrate_uncontrollability(
            llm=getattr(self, "llm", None),
            task=task,
            strategy=strategy,
            outcome=outcome,
            env=env,
            helplessness_now=helplessness,
            consecutive_failures_before=consecutive_failures,
            pre_event_task_appraisal=task_appraisal.to_dict(),
            task_relevant_memory=task_relevant_memory_packet,
        )
        outcome.event_level_uncontrollability = calibration.final_value
        outcome.rule_event_level_uncontrollability = calibration.rule_value
        outcome.uncontrollability_source = calibration.source
        outcome.uncontrollability_llm_value = calibration.llm_value
        outcome.uncontrollability_llm_confidence = calibration.confidence
        outcome.uncontrollability_llm_reason = calibration.reason
        outcome.uncontrollability_status = calibration.status
        outcome.uncontrollability_cache_hit = calibration.cache_hit
        avoid_reason_result: dict[str, Any] | None = None
        if outcome.outcome_type == "avoid_without_attempt":
            avoid_reason_result = infer_avoid_reason(
                task=task,
                env=env,
                helplessness=helplessness,
                recent_same_task_failure_count=memory_features.recent_same_task_failure_count,
                task_self_efficacy=memory_features.task_self_efficacy,
                felt_control=task_appraisal.felt_control,
                perceived_task_risk=task_appraisal.perceived_task_risk,
                task_value=task_appraisal.task_value,
            )
            outcome.avoid_reason = str(avoid_reason_result["label"])
            outcome.avoid_reason_source = str(avoid_reason_result["source"])
            outcome.avoid_reason_confidence = float(avoid_reason_result["confidence"])
            outcome.avoid_reason_note = str(avoid_reason_result["note"])
        support_mode_result: dict[str, Any] | None = None
        if outcome.help_used:
            support_mode_result = infer_support_mode(
                outcome_type=outcome.outcome_type,
                support_quality=outcome.support_quality,
                felt_control=task_appraisal.felt_control,
                expected_help_effectiveness=task_appraisal.expected_help_effectiveness,
                support_response=support_response,
            )
            outcome.support_mode = str(support_mode_result["label"])
            outcome.support_mode_source = str(support_mode_result["source"])
        attribution_retrieval_packet = await self._retrieve_attribution_episodic_memory(
            runtime_config=runtime_config,
            task=task,
        )
        event_attribution = await infer_event_attribution(
            llm=getattr(self, "llm", None),
            task=task,
            outcome=outcome,
            task_self_efficacy=memory_features.task_self_efficacy,
            felt_control=task_appraisal.felt_control,
            recent_same_task_failure_count=memory_features.recent_same_task_failure_count,
            helplessness_now=helplessness,
            trust_now=trust,
            avoidance_now=avoidance,
            profile_summary=profile_summary,
            same_task_recent_context=task_relevant_memory_packet,
            cross_task_recent_context=cross_task_recent_context,
            relevant_mastery_summary=relevant_mastery_summary,
            latest_daily_reflection=current_daily_reflection,
            latest_stage_quote=latest_stage_quote,
            retrieved_similar_episodes=attribution_retrieval_packet,
        )
        outcome.event_attribution_locus = event_attribution.event_attribution_locus
        outcome.event_attribution_stability = (
            event_attribution.event_attribution_stability
        )
        outcome.event_attribution_scope = event_attribution.event_attribution_scope
        outcome.event_attribution_scope_amplitude = (
            event_attribution.event_attribution_scope_amplitude
        )
        outcome.event_attribution_explanation = (
            event_attribution.event_attribution_explanation
        )
        outcome.event_attribution_confidence = event_attribution.judge_confidence
        outcome.event_attribution_source = event_attribution.source
        outcome.event_attribution_status = event_attribution.status
        outcome.event_attribution_cache_hit = event_attribution.cache_hit
        current_task_snapshot = (
            task_domain_memory.get(task.task_family, {})
            if isinstance(task_domain_memory, dict)
            else {}
        )
        current_help_snapshot = _support_snapshot_for_task(
            help_effect_memory, task.task_family
        )
        pre_update_recent_summary = {
            "recent_negative_feedback_ratio": memory_features.recent_negative_feedback_ratio,
            "recent_avoid_ratio": memory_features.recent_avoid_ratio,
            "recent_help_seek_ratio": memory_features.recent_help_seek_ratio,
            "recent_same_task_failure_count": memory_features.recent_same_task_failure_count,
            "recent_failure_pressure": memory_features.recent_failure_pressure,
            "emotion_pressure": memory_features.emotion_pressure,
        }
        event_appraisal = await resolve_event_appraisal(
            llm=getattr(self, "llm", None),
            task=task,
            strategy=strategy,
            outcome=outcome,
            helplessness_now=helplessness,
            consecutive_failures_before=consecutive_failures,
            digital_emotion_state=digital_emotion_state.to_dict(),
            task_domain_snapshot=current_task_snapshot,
            help_effect_snapshot=current_help_snapshot,
            recent_episode_summary=pre_update_recent_summary,
            pre_event_task_appraisal=task_appraisal.to_dict(),
            task_relevant_memory_lite={
                "same_task_last_outcome": task_relevant_memory_packet.get(
                    "same_task_last_outcome", ""
                ),
                "same_task_failure_count": task_relevant_memory_packet.get(
                    "same_task_failure_count",
                    0,
                ),
                "same_task_failure_streak": task_relevant_memory_packet.get(
                    "same_task_failure_streak",
                    0,
                ),
                "same_task_controllable_success_memory": task_relevant_memory_packet.get(
                    "same_task_controllable_success_memory",
                    0.0,
                ),
                "help_success_rate_same_task": task_relevant_memory_packet.get(
                    "help_success_rate_same_task",
                    0.5,
                ),
                "recent_same_task_outcomes_tail": task_relevant_memory_packet.get(
                    "recent_same_task_outcomes_tail",
                    [],
                ),
            },
            day=current_day,
        )
        updated_digital_emotion_state = {
            **event_appraisal.final_after,
            "last_updated_day": current_day,
        }
        h_update_budget_day = _safe_int(
            await self.memory.status.get("proto_h_update_budget_day", -1),
            -1,
        )
        h_update_daily_harm_used_before = (
            _safe_float(
                await self.memory.status.get("proto_h_update_daily_harm_used", 0.0),
                0.0,
            )
            if h_update_budget_day == int(day)
            else 0.0
        )
        update_result = apply_helplessness_update(
            HelplessnessUpdateInput(
                helplessness_now=helplessness,
                outcome_type=outcome.outcome_type,
                consecutive_failures=consecutive_failures,
                support_quality=outcome.support_quality,
                event_level_uncontrollability=outcome.event_level_uncontrollability,
                task_self_efficacy=memory_features.task_self_efficacy,
                felt_control=task_appraisal.felt_control,
                expected_help_effectiveness=task_appraisal.expected_help_effectiveness,
                avoid_reason=outcome.avoid_reason,
                controllable_success_memory=memory_features.controllable_success_memory,
                support_mode=outcome.support_mode,
                helplessness_update_mode=(
                    runtime_config.proto_helplessness_update_mode
                ),
                event_attribution_locus=outcome.event_attribution_locus,
                event_attribution_stability=outcome.event_attribution_stability,
                event_attribution_scope=outcome.event_attribution_scope,
                event_attribution_confidence=outcome.event_attribution_confidence,
                h_update_calibration_mode=(
                    runtime_config.proto_h_update_calibration_mode
                ),
                h_update_negative_scale=runtime_config.proto_h_update_negative_scale,
                h_update_damping_strength=(
                    runtime_config.proto_h_update_damping_strength
                ),
                h_update_damping_power=runtime_config.proto_h_update_damping_power,
                h_update_damping_floor=runtime_config.proto_h_update_damping_floor,
                h_update_daily_harm_cap=(
                    runtime_config.proto_h_update_daily_harm_cap
                ),
                h_update_daily_harm_used_before=(
                    h_update_daily_harm_used_before
                ),
            )
        )
        compat = apply_compatibility_updates(
            trust_now=trust,
            avoidance_now=avoidance,
            outcome_type=outcome.outcome_type,
            help_used=outcome.help_used,
            help_requested=requested_strategy.strategy_type == "seek_help_then_attempt",
            avoid_reason=outcome.avoid_reason,
        )
        memory_update = update_experience_memory(
            task=task,
            strategy=strategy,
            outcome=outcome,
            day=int(day),
            helplessness_delta=float(update_result.delta),
            task_domain_memory=task_domain_memory,
            help_effect_memory=help_effect_memory,
            recent_episode_buffer=recent_episode_buffer,
            rationale_memory=rationale_memory,
            task_appraisal_result=task_appraisal.to_dict(),
            support_response=support_response,
            tick_seconds=float(t),
            requested_strategy_type=requested_strategy.strategy_type,
            support_request_id=support_request_id,
            support_delivery_status=support_delivery_status,
            **preference,
        )
        bayesian_control_memory, bayesian_control_audit = (
            update_bayesian_control_memory(
                raw_memory=await self.memory.status.get(
                    "proto_bayesian_control_memory",
                    {},
                ),
                enabled=runtime_config.proto_bayesian_control_audit_enabled,
                task_family=task.task_family,
                outcome_type=outcome.outcome_type,
                support_mode=outcome.support_mode,
                avoid_reason=outcome.avoid_reason,
                event_level_uncontrollability=(
                    outcome.event_level_uncontrollability
                ),
                uncontrollability_source=outcome.uncontrollability_source,
                rho=runtime_config.proto_bayesian_control_rho,
                weight=runtime_config.proto_bayesian_control_weight,
                day=int(day),
            )
        )
        bayesian_policy_memory, bayesian_policy_update_audit = (
            update_bayesian_policy_memory(
                raw_memory=bayesian_policy_memory_pre,
                mode=runtime_config.proto_bayesian_policy_lite_mode,
                task_family=task.task_family,
                actual_strategy=strategy.strategy_type,
                outcome_type=outcome.outcome_type,
                event_level_uncontrollability=(
                    outcome.event_level_uncontrollability
                ),
                support_mode=outcome.support_mode,
                avoid_reason=outcome.avoid_reason,
                event_attribution_locus=outcome.event_attribution_locus,
                event_attribution_stability=outcome.event_attribution_stability,
                event_attribution_scope=outcome.event_attribution_scope,
                rho=runtime_config.proto_bayesian_policy_lite_rho,
                weight=runtime_config.proto_bayesian_policy_lite_weight,
                day=int(day),
            )
        )
        bayesian_policy_audit = combine_bayesian_policy_audits(
            pre_audit=bayesian_policy_pre_audit,
            update_audit=bayesian_policy_update_audit,
            actual_strategy=strategy.strategy_type,
        )
        huys_dayan_memory, huys_dayan_after_audit = (
            compute_huys_dayan_lite_after_event_audit(
                raw_policy_memory=bayesian_policy_memory,
                raw_controllability_memory=huys_dayan_memory_pre,
                mode=runtime_config.proto_huys_dayan_lite_controllability_mode,
                task_family=task.task_family,
                confidence_k=runtime_config.proto_huys_dayan_lite_confidence_k,
                min_action_updates=(
                    runtime_config.proto_huys_dayan_lite_min_action_updates
                ),
                use_avoid_in_main_score=(
                    runtime_config.proto_huys_dayan_lite_use_avoid_in_main_score
                ),
                weight_entropy=runtime_config.proto_huys_dayan_lite_weight_entropy,
                weight_contrast=runtime_config.proto_huys_dayan_lite_weight_contrast,
                weight_chi=runtime_config.proto_huys_dayan_lite_weight_chi,
                utility_profile=(
                    runtime_config.proto_bayesian_policy_lite_utility_profile
                ),
                global_update_weight=(
                    runtime_config.proto_huys_dayan_lite_global_update_weight
                ),
                rho=runtime_config.proto_huys_dayan_lite_rho,
                day=int(day),
            )
        )
        huys_dayan_audit = combine_huys_dayan_lite_audits(
            before_audit=huys_dayan_before_audit,
            modulation_audit=huys_dayan_modulation_audit,
            after_audit=huys_dayan_after_audit,
        )
        episode = memory_update["recent_episode_buffer"][-1]
        stream_episode_recording = await self._record_phase0_stream_episodes(
            runtime_config=runtime_config,
            task=task,
            strategy=strategy,
            outcome=outcome,
            memory_features=memory_features,
            episode=episode,
        )
        stage_name = str(env.get("digital_stage") or env.get("stage_name") or "stage")
        positive_event = outcome.outcome_type in {"success_self", "success_with_help"}
        if positive_event:
            reason_tag = "success_experience"
        elif outcome.negative_feedback:
            reason_tag = "negative_feedback"
        elif outcome.avoid_reason == "low_value_avoid":
            reason_tag = "low_value_avoid"
        else:
            reason_tag = "avoidance"
        episode_trace = {
            "episode_id": episode["episode_id"],
            "requested_strategy_type": requested_strategy.strategy_type,
            "support_request_id": support_request_id,
            "support_delivery_status": support_delivery_status,
            **preference,
        }
        if support_request is not None:
            for key in ("support_style", "instruction_quality", "autonomy_preservation", "proxy_completion_level"):
                if key in episode:
                    episode_trace[key] = episode[key]
        decision = {
            **episode_trace,
            "primary_reason": outcome.outcome_type,
            "reason_tags": [reason_tag],
            "task_family": task.task_family,
            "friction_type": task.friction_type,
            "strategy_type": strategy.strategy_type,
            "help_used": bool(outcome.help_used),
            "support_quality": outcome.support_quality,
            "event_level_uncontrollability": outcome.event_level_uncontrollability,
            "rule_event_level_uncontrollability": (
                outcome.rule_event_level_uncontrollability
            ),
            "uncontrollability_source": outcome.uncontrollability_source,
            "uncontrollability_llm_confidence": outcome.uncontrollability_llm_confidence,
            "avoid_reason": outcome.avoid_reason,
            "avoid_reason_source": outcome.avoid_reason_source,
            "avoid_reason_confidence": outcome.avoid_reason_confidence,
            "support_mode": outcome.support_mode,
            "support_mode_source": outcome.support_mode_source,
            "helper_agent_id": int(outcome.helper_agent_id),
            "support_ecology_status": str(support_ecology_status),
            "support_request": (
                support_request.to_dict() if support_request is not None else {}
            ),
            "support_response": (
                support_response.to_dict() if support_response is not None else {}
            ),
            "event_attribution_locus": outcome.event_attribution_locus,
            "event_attribution_stability": outcome.event_attribution_stability,
            "event_attribution_scope": outcome.event_attribution_scope,
            "event_attribution_scope_amplitude": float(
                outcome.event_attribution_scope_amplitude
            ),
            "event_attribution_confidence": outcome.event_attribution_confidence,
            "event_attribution_source": outcome.event_attribution_source,
            "scope_spillover_total": float(outcome.scope_spillover_total),
            "scope_spillover_targets_json": str(outcome.scope_spillover_targets_json),
            "event_appraisal_source": event_appraisal.source,
            "event_appraisal_confidence": event_appraisal.confidence,
            "pre_event_felt_control": float(task_appraisal.felt_control),
            "pre_event_task_risk": float(task_appraisal.perceived_task_risk),
            "pre_event_help_effectiveness": float(
                task_appraisal.expected_help_effectiveness
            ),
            "same_task_failure_count": int(
                task_relevant_memory_packet.get("same_task_failure_count", 0)
            ),
            "same_task_controllable_success_memory": float(
                task_relevant_memory_packet.get(
                    "same_task_controllable_success_memory",
                    0.0,
                )
            ),
            "task_appraisal_profile_age_bucket": age_bucket(
                profile_summary.get("age", -1)
            ),
            "task_appraisal_profile_persona_tag": persona_bucket(
                profile_summary.get("persona", "")
            ),
            "rationale": strategy.rationale,
            "strategy_weights": dict(strategy.weights),
            "effective_helplessness": memory_features.effective_helplessness,
            "memory_features": memory_features.to_dict(),
            "outcome_model_mode": outcome.outcome_model_mode,
            "trajectory_status": outcome.trajectory_status,
            "trajectory_confidence": float(outcome.trajectory_confidence),
            "trajectory_tvd_from_rule": float(outcome.trajectory_tvd_from_rule),
            "retrieved_episodic_memory_hash": task_appraisal_retrieval_packet["hash"],
            "retrieved_episodic_memory_count": task_appraisal_retrieval_packet["count"],
            "retrieved_episodic_memory_status": task_appraisal_retrieval_packet[
                "status"
            ],
            "retrieval_condition": task_appraisal_retrieval_packet["condition"],
            "retrieved_attribution_episodic_memory_hash": attribution_retrieval_packet[
                "hash"
            ],
            "retrieved_attribution_episodic_memory_count": attribution_retrieval_packet[
                "count"
            ],
            "retrieved_attribution_episodic_memory_status": (
                attribution_retrieval_packet["status"]
            ),
            "attribution_retrieval_condition": attribution_retrieval_packet[
                "condition"
            ],
        }
        event_log.append(
            {
                "day": int(day),
                "t": float(t),
                "attempt_uid": task.task_id,
                "scenario": task.task_family,
                "outcome": "positive"
                if positive_event
                else "negative"
                if outcome.negative_feedback
                else "neutral",
                "message": f"{task.task_family}:{outcome.outcome_type}",
                "roll": outcome.success_probability,
                "decision": decision,
            }
        )
        attempt_rows = _decode_json_list(
            await self.memory.status.get("proto_stage_attempt_rows_json", "[]")
        )
        attempt_row = {
            **episode_trace,
            "agent_id": int(self.id),
            "day": int(day),
            "t": float(t),
            "step": int(day * 100000 + float(t)),
            "stage_name": stage_name,
            "task_id": task.task_id,
            "task_family": task.task_family,
            "friction_type": task.friction_type,
            "strategy_type": strategy.strategy_type,
            "outcome_type": outcome.outcome_type,
            "support_quality": int(outcome.support_quality),
            "event_level_uncontrollability": int(
                outcome.event_level_uncontrollability
            ),
            "rule_event_level_uncontrollability": int(
                outcome.rule_event_level_uncontrollability
            ),
            "uncontrollability_source": str(outcome.uncontrollability_source),
            "uncontrollability_llm_confidence": float(
                outcome.uncontrollability_llm_confidence
            ),
            "event_attribution_scope_amplitude": float(
                outcome.event_attribution_scope_amplitude
            ),
            "scope_spillover_total": float(outcome.scope_spillover_total),
            "scope_spillover_targets_json": str(outcome.scope_spillover_targets_json),
            "helplessness_before": float(update_result.helplessness_before),
            "helplessness_after": float(update_result.helplessness_after),
            "helplessness_delta": float(update_result.delta),
            "help_used": bool(outcome.help_used),
            "negative_feedback": bool(outcome.negative_feedback),
            "outcome_model_mode": str(outcome.outcome_model_mode),
            "trajectory_status": str(outcome.trajectory_status),
            "trajectory_confidence": float(outcome.trajectory_confidence),
            "trajectory_tvd_from_rule": float(outcome.trajectory_tvd_from_rule),
            "trajectory_invalid_reason": str(outcome.trajectory_invalid_reason),
            "trajectory_json_attempts_configured": int(
                outcome.trajectory_json_attempts_configured
            ),
            "trajectory_json_attempts_used": int(outcome.trajectory_json_attempts_used),
            "strategy_weights_json": json.dumps(strategy.weights, ensure_ascii=False),
            "payload_json": json.dumps(
                {
                    **episode_trace,
                    "task": task.to_dict(),
                    "requested_strategy": requested_strategy.to_dict(),
                    "strategy": strategy.to_dict(),
                    "outcome": outcome.to_dict(),
                    "support_request": (
                        support_request.to_dict()
                        if support_request is not None
                        else {}
                    ),
                    "support_response": (
                        support_response.to_dict()
                        if support_response is not None
                        else {}
                    ),
                    "profile_summary": profile_summary,
                    "task_relevant_memory": task_relevant_memory_packet,
                    "retrieved_episodic_memory": task_appraisal_retrieval_packet,
                    "retrieved_attribution_episodic_memory": (
                        attribution_retrieval_packet
                    ),
                    "task_appraisal": task_appraisal.to_dict(),
                    "strategy_deliberation": strategy_deliberation.to_dict(),
                    "uncontrollability_calibration": calibration.to_dict(),
                    "psychology_mode": event_appraisal.mode,
                    "event_appraisal": event_appraisal.to_dict(),
                    "update": update_result.to_dict(),
                    "compat": compat.to_dict(),
                    "memory_features": memory_features.to_dict(),
                    "task_domain_snapshot": memory_update["task_domain_snapshot"],
                    "help_effect_snapshot": memory_update["help_effect_snapshot"],
                    "recent_episode_summary": memory_update["recent_episode_summary"],
                    "paper_backed_core": {
                        "helplessness": {
                            "before": float(update_result.helplessness_before),
                            "after": float(update_result.helplessness_after),
                            "delta": float(update_result.delta),
                        },
                        "update_breakdown": {
                            "mode": str(update_result.mode),
                            "status": str(update_result.status),
                            "base_delta": float(update_result.base_delta),
                            "base_failure_signal": float(
                                update_result.base_failure_signal
                            ),
                            "uncontrollability_delta": float(
                                update_result.uncontrollability_delta
                            ),
                            "noncontingency_harm": float(
                                update_result.noncontingency_harm
                            ),
                            "efficacy_loss_term": float(
                                update_result.efficacy_loss_term
                            ),
                            "self_efficacy_harm": float(
                                update_result.self_efficacy_harm
                            ),
                            "affective_distress_harm": float(
                                update_result.affective_distress_harm
                            ),
                            "mastery_recovery_term": float(
                                update_result.mastery_recovery_term
                            ),
                            "attribution_multiplier": float(
                                update_result.attribution_multiplier
                            ),
                            "attribution_recovery_multiplier": float(
                                update_result.attribution_recovery_multiplier
                            ),
                            "raw_delta_before_damping": float(
                                update_result.raw_delta_before_damping
                            ),
                            "damping_factor": float(update_result.damping_factor),
                            "calibration_mode_configured": str(
                                update_result.calibration_mode_configured
                            ),
                            "calibration_mode_effective": str(
                                update_result.calibration_mode_effective
                            ),
                            "negative_scale": float(update_result.negative_scale),
                            "damping_formula": str(update_result.damping_formula),
                            "damping_strength": float(
                                update_result.damping_strength
                            ),
                            "damping_power": float(update_result.damping_power),
                            "damping_floor": float(update_result.damping_floor),
                            "delta_before_daily_cap": float(
                                update_result.delta_before_daily_cap
                            ),
                            "daily_harm_cap": float(update_result.daily_harm_cap),
                            "daily_harm_used_before": float(
                                update_result.daily_harm_used_before
                            ),
                            "daily_harm_remaining_before": float(
                                update_result.daily_harm_remaining_before
                            ),
                            "daily_cap_applied": bool(
                                update_result.daily_cap_applied
                            ),
                            "delta_after_daily_cap": float(
                                update_result.delta_after_daily_cap
                            ),
                            "daily_harm_used_after": float(
                                update_result.daily_harm_used_after
                            ),
                            "avoid_reason_multiplier": float(
                                update_result.avoid_reason_multiplier
                            ),
                            "controllable_success_protection": float(
                                update_result.controllable_success_protection
                            ),
                            "rule_fallback_reason": str(
                                update_result.rule_fallback_reason
                            ),
                            "effective_delta": float(update_result.delta),
                        },
                        "avoid_reason": {
                            "label": str(outcome.avoid_reason),
                            "source": str(outcome.avoid_reason_source),
                            "confidence": float(outcome.avoid_reason_confidence),
                            "note": str(outcome.avoid_reason_note),
                            "scores": (
                                avoid_reason_result["scores"]
                                if isinstance(avoid_reason_result, dict)
                                else {}
                            ),
                        },
                        "event_level_uncontrollability": {
                            "final": int(outcome.event_level_uncontrollability),
                            "rule": int(outcome.rule_event_level_uncontrollability),
                            "source": str(outcome.uncontrollability_source),
                            "llm_confidence": float(
                                outcome.uncontrollability_llm_confidence
                            ),
                        },
                        "event_attribution": event_attribution.to_dict(),
                        "task_specific_self_efficacy": float(
                            memory_features.task_self_efficacy
                        ),
                        "controllable_success_memory": float(
                            memory_features.controllable_success_memory
                        ),
                        "task_appraisal": {
                            "perceived_task_difficulty": float(
                                task_appraisal.perceived_task_difficulty
                            ),
                            "perceived_task_risk": float(
                                task_appraisal.perceived_task_risk
                            ),
                            "felt_control": float(task_appraisal.felt_control),
                            "expected_help_effectiveness": float(
                                task_appraisal.expected_help_effectiveness
                            ),
                            "task_value": float(task_appraisal.task_value),
                            "task_appraisal_shift": float(
                                memory_features.task_appraisal_shift
                            ),
                            "source": str(task_appraisal.source),
                            "confidence": float(task_appraisal.confidence),
                        },
                        "support_effectiveness": {
                            "help_success_rate_smoothed": float(
                                memory_features.help_success_rate_smoothed
                            ),
                            "support_quality": int(outcome.support_quality),
                            "support_mode": str(outcome.support_mode),
                            "support_mode_source": str(outcome.support_mode_source),
                            "support_ecology_status": str(support_ecology_status),
                            "helper_agent_id": int(outcome.helper_agent_id),
                            "support_style": (
                                support_response.support_style
                                if support_response is not None
                                else "not_applicable"
                            ),
                            "instruction_quality": (
                                support_response.instruction_quality
                                if support_response is not None
                                else "not_applicable"
                            ),
                            "autonomy_preservation": (
                                support_response.autonomy_preservation
                                if support_response is not None
                                else "not_applicable"
                            ),
                            "proxy_completion_level": (
                                support_response.proxy_completion_level
                                if support_response is not None
                                else "not_applicable"
                            ),
                            "mode_note": (
                                str(support_mode_result["note"])
                                if isinstance(support_mode_result, dict)
                                else ""
                            ),
                        },
                        "recent_negative_experience": {
                            "recent_negative_feedback_ratio": float(
                                memory_features.recent_negative_feedback_ratio
                            ),
                            "recent_same_task_failure_count": int(
                                memory_features.recent_same_task_failure_count
                            ),
                            "recent_failure_pressure": float(
                                memory_features.recent_failure_pressure
                            ),
                        },
                        "digital_emotion_primary": {
                            "anxiety_before": float(
                                event_appraisal.emotion_before.get("anxiety", 0.0)
                            ),
                            "anxiety_after": float(
                                event_appraisal.final_after.get("anxiety", 0.0)
                            ),
                            "confidence_before": float(
                                event_appraisal.emotion_before.get("confidence", 0.0)
                            ),
                            "confidence_after": float(
                                event_appraisal.final_after.get("confidence", 0.0)
                            ),
                            "emotion_pressure": float(
                                memory_features.emotion_pressure
                            ),
                        },
                        "survey_measurements": {
                            "survey_helplessness_index": float(
                                survey_helplessness_index
                            ),
                            "survey_withdrawal_index": float(
                                survey_withdrawal_index
                            ),
                            "survey_self_efficacy_index": float(
                                survey_self_efficacy_index
                            ),
                            "survey_support_index": float(survey_support_index),
                            "survey_usefulness_index": float(
                                survey_usefulness_index
                            ),
                            "survey_anxiety_index": float(survey_anxiety_index),
                        },
                    },
                    "auxiliary_audit": {
                        "daily_reflection_role": "audit_exploratory",
                        "daily_reflection": current_daily_reflection,
                        "bounded_hybrid_decision_role": "optional_hybrid",
                        "strategy_deliberation_enabled": bool(
                            runtime_config.proto_llm_strategy_deliberation_enabled
                        ),
                        "strategy_deliberation": strategy_deliberation.to_dict(),
                        "rationale_snapshot": memory_update["rationale_snapshot"],
                        "bayesian_control": bayesian_control_audit,
                        "bayesian_policy_lite": bayesian_policy_audit,
                        "huys_dayan_lite_controllability": huys_dayan_audit,
                        "stream_episode_recording": stream_episode_recording,
                        "stream_appraisal_retrieval": {
                            "condition": task_appraisal_retrieval_packet["condition"],
                            "status": task_appraisal_retrieval_packet["status"],
                            "hash": task_appraisal_retrieval_packet["hash"],
                            "count": task_appraisal_retrieval_packet["count"],
                            "query": task_appraisal_retrieval_packet["query"],
                            "topics": task_appraisal_retrieval_packet["topics"],
                        },
                        "stream_attribution_retrieval": {
                            "condition": attribution_retrieval_packet["condition"],
                            "status": attribution_retrieval_packet["status"],
                            "hash": attribution_retrieval_packet["hash"],
                            "count": attribution_retrieval_packet["count"],
                            "query": attribution_retrieval_packet["query"],
                            "topics": attribution_retrieval_packet["topics"],
                        },
                        "digital_emotion_secondary": {
                            "frustration_before": float(
                                event_appraisal.emotion_before.get(
                                    "frustration", 0.0
                                )
                            ),
                            "frustration_after": float(
                                event_appraisal.final_after.get(
                                    "frustration", 0.0
                                )
                            ),
                            "relief_before": float(
                                event_appraisal.emotion_before.get("relief", 0.0)
                            ),
                            "relief_after": float(
                                event_appraisal.final_after.get("relief", 0.0)
                            ),
                        },
                    },
                },
                ensure_ascii=False,
            ),
        }
        attempt_rows.append(attempt_row)

        negative_event_count = _safe_int(
            await self.memory.status.get("negative_event_count", 0)
        ) + compat.negative_event_increment
        help_request_count = _safe_int(
            await self.memory.status.get("help_request_count", 0)
        ) + compat.help_request_increment
        success_count = _safe_int(await self.memory.status.get("success_count", 0)) + compat.success_increment
        failure_count = _safe_int(await self.memory.status.get("failure_count", 0)) + compat.failure_increment
        intercept_count = _safe_int(await self.memory.status.get("intercept_count", 0)) + compat.intercept_increment

        cumulative_negative = _safe_int(
            await self.memory.status.get("cumulative_negative_event_count", 0)
        ) + compat.negative_event_increment
        cumulative_help = _safe_int(
            await self.memory.status.get("cumulative_help_request_count", 0)
        ) + compat.help_request_increment
        cumulative_success = _safe_int(
            await self.memory.status.get("cumulative_success_count", 0)
        ) + compat.success_increment
        cumulative_failure = _safe_int(
            await self.memory.status.get("cumulative_failure_count", 0)
        ) + compat.failure_increment
        cumulative_intercept = _safe_int(
            await self.memory.status.get("cumulative_intercept_count", 0)
        ) + compat.intercept_increment

        await self.memory.status.update("helplessness_score", update_result.helplessness_after)
        await self.memory.status.update("trust_in_apps", compat.trust_in_apps)
        await self.memory.status.update("avoidance_tendency", compat.avoidance_tendency)
        await self.memory.status.update(
            "survey_helplessness_index", update_result.helplessness_after
        )
        await self.memory.status.update(
            "proto_consecutive_failures", update_result.next_consecutive_failures
        )
        await self.memory.status.update("proto_h_update_budget_day", int(day))
        await self.memory.status.update(
            "proto_h_update_daily_harm_used",
            float(update_result.daily_harm_used_after),
        )
        await self.memory.status.update("negative_event_count", negative_event_count)
        await self.memory.status.update("help_request_count", help_request_count)
        await self.memory.status.update("success_count", success_count)
        await self.memory.status.update("failure_count", failure_count)
        await self.memory.status.update("intercept_count", intercept_count)
        await self.memory.status.update(
            "cumulative_negative_event_count", cumulative_negative
        )
        await self.memory.status.update(
            "cumulative_help_request_count", cumulative_help
        )
        await self.memory.status.update("cumulative_success_count", cumulative_success)
        await self.memory.status.update("cumulative_failure_count", cumulative_failure)
        await self.memory.status.update(
            "cumulative_intercept_count", cumulative_intercept
        )
        await self.memory.status.update("event_log", event_log)
        await self.memory.status.update(
            "digital_emotion_state", updated_digital_emotion_state
        )
        await self._persist_proto_decision_state(
            task_appraisal=task_appraisal,
            strategy_deliberation=strategy_deliberation,
            event_attribution=event_attribution,
        )
        await self._record_event_attribution_stream(
            task=task,
            outcome=outcome,
            event_attribution=event_attribution,
        )
        await self.memory.status.update(
            "task_domain_memory", memory_update["task_domain_memory"]
        )
        await self.memory.status.update(
            "help_effect_memory", memory_update["help_effect_memory"]
        )
        await self.memory.status.update(
            "recent_episode_buffer", memory_update["recent_episode_buffer"]
        )
        if mode == "opportunity_v1":
            plan_history = await self.memory.status.get("proto_plan_episode_history", {})
            await self.memory.status.update("proto_plan_episode_history", remember_plan_episode(plan_history, episode))
        await self.memory.status.update(
            "rationale_memory", memory_update["rationale_memory"]
        )
        if bayesian_control_audit.get("status") == "updated":
            await self.memory.status.update(
                "proto_bayesian_control_memory",
                bayesian_control_memory,
            )
        if bayesian_policy_audit.get("status") == "updated":
            await self.memory.status.update(
                "proto_bayesian_policy_memory",
                bayesian_policy_memory,
            )
        if huys_dayan_after_audit.get("status") == "updated":
            await self.memory.status.update(
                "proto_bayesian_controllability_lite_memory",
                huys_dayan_memory,
            )
        await self.memory.status.update(
            "proto_stage_attempt_rows_json", json.dumps(attempt_rows, ensure_ascii=False)
        )
        await self.memory.status.update(
            "current_intention", f"{task.task_family}:{strategy.strategy_type}"
        )
        await self.memory.status.update(
            "friction_step_signal",
            {
                "step_type": "digital_task",
                "step_intention": f"{task.task_family}:{strategy.strategy_type}",
                "step_outcome": outcome.outcome_type,
                "status_text": outcome.note,
            },
        )
        if ledger is not None:
            operation_started = outcome.outcome_type != "avoid_without_attempt"
            ledger.settle(success=outcome.success, operation_started=operation_started, episode_id=episode_trace["episode_id"])
            goal_after = ledger.state["goal"]
            await self.memory.status.update("proto_goal_state_json", ledger.state)
            if runtime_config.proto_app_entry_plan_prompt_version == RESIDENT_DECISION_PLAN_VERSION:
                # The completed outcome and episode are durable before asking for an appointment.
                review_options = {}
                if persistent_goals:
                    prior_goal = next((offer for offer in intention_audit["visible_opportunities"]
                                       if offer.get("goal_id") == goal_after["goal_id"]), None)
                    review_options["prior_goal"] = prior_goal
                review = await choose_retry_review(
                    llm=getattr(self, "llm", None), goal=goal_after, episode=episode, resident=profile_summary,
                    sim_hour=sim_hour, max_defer_hours=max_defer_hours, timeout=runtime_config.proto_llm_psychology_timeout,
                    version=intention_audit["retry_review_version"],
                    **review_options,
                )
                if review["status"] == "scheduled":
                    ledger.schedule_retry(review["next_review_at_sim_hour"], sim_hour=sim_hour, max_defer_hours=max_defer_hours,
                                          **({"next_step": review["next_step"]} if persistent_goals else {}))
                elif review["status"] == "no_reminder":
                    ledger.decline_reminder()
                elif review["status"] == "dropped":
                    ledger.apply({"kind": "drop_goal", "goal_id": goal_after["goal_id"]},
                                 sim_hour=sim_hour, max_defer_hours=max_defer_hours)
                if review["status"] in {"scheduled", "no_reminder", "dropped"}:
                    await self.memory.status.update("proto_goal_state_json", ledger.state)
                episode_trace["retry_review"] = review
                attempt_payload = json.loads(attempt_row["payload_json"])
                attempt_payload["retry_review"] = review
                attempt_row["payload_json"] = json.dumps(attempt_payload, ensure_ascii=False)
                await self.memory.status.update("proto_stage_attempt_rows_json", json.dumps(attempt_rows, ensure_ascii=False))
            trace_record("goal_outcome", module="hourly_intention", status="completed",
                         outcome_type=outcome.outcome_type, operation_started=operation_started,
                         operation_attempt_count=goal_after["operation_attempt_count"], goal_state_after=deepcopy(goal_after),
                         strategy_type=strategy.strategy_type, **episode_trace)
        should_defer = (
            ledger is None and outcome.outcome_type == "avoid_without_attempt" and int(task.defer_count) < 1
        )
        if should_defer:
            task.defer_count += 1
            await self.memory.status.update("proto_assigned_task_json", encode_task(task))
            await self.memory.status.update("digital_todo_pending", 1)
            await self.memory.status.update("digital_todo_active_task_id", task.task_id)
        else:
            for key, value in clear_task_surface_updates().items():
                await self.memory.status.update(key, value)
        await self._persist_completed_replay_hour(entry_decision)
        trace_record("decision", module="task", status="completed", **episode_trace,
                     action=strategy.strategy_type, outcome=outcome.outcome_type,
                     requested_weights=requested_strategy.weights, help_used=outcome.help_used,
                     strategy_source=strategy_deliberation.source,
                     strategy_status=strategy_deliberation.status,
                     rule_weights=strategy_deliberation.rule_weights,
                     llm_weights=strategy_deliberation.llm_weights,
                     blended_weights=strategy_deliberation.final_weights,
                     outcome_model=outcome.outcome_model_mode, outcome_sampling=outcome.note,
                     success_probability=outcome.success_probability,
                     abandon_probability=outcome.abandon_probability,
                     final_outcome_distribution=outcome.final_distribution_json,
                     helplessness_delta=float(update_result.delta))
        return float(update_result.delta)
