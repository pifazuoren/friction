"""Choose what an hourly Needs/Plan decision may observe about earlier task outcomes."""
from __future__ import annotations

from typing import Any

from ..memory.packet import TASK_FACT_FIELDS
from .types import AUDIT_ONLY_APP_CONTEXTS, UNCLASSIFIED_ACTIVITY


HOURLY_EVIDENCE_MODES = ("full", "facts_only", "state_only")


def _observed_categories(counts: dict) -> dict:
    """Keep the recorded activity mass without assigning an unverified App identity."""
    result = {}
    for key, value in counts.items():
        category = UNCLASSIFIED_ACTIVITY if key in AUDIT_ONLY_APP_CONTEXTS else key
        result[category] = result.get(category, 0) + value
    return result


def hourly_evidence_view(packet: dict, mode: str, reflection: Any) -> dict:
    """Preserve historical messages or project prior-task evidence at the model boundary.

    The two diagnostic views hold the current task and the replay history fixed.
    They are defined for a fresh offer or a free hour, outside an ongoing goal.
    """
    if mode == "archived":
        return packet
    if mode not in HOURLY_EVIDENCE_MODES:
        raise ValueError(f"Unknown hourly evidence mode: {mode}")
    view = dict(packet)
    if "day1_3_habit" in view:
        habit = dict(view["day1_3_habit"])
        for key in ("same_hour_context_counts", "same_hour_primary_counts", "overall_context_counts"):
            if key in habit:
                habit[key] = _observed_categories(habit[key])
        view["day1_3_habit"] = habit
    origins = {}
    if mode != "state_only":
        origins["recent_task_episodes"] = "recorded simulation events"
    if mode != "facts_only":
        origins["pre_hour_psychology"] = "computed simulation state (update rules may use LLM evaluations)"

    if mode == "full":
        bundles = []
        for row in view.get("recent_simulated_bundles", []):
            visible = dict(row)
            if isinstance(visible.get("app_context_counts"), dict):
                visible["app_context_counts"] = _observed_categories(visible["app_context_counts"])
            for key in ("primary_context", "opened_channel"):
                if visible.get(key) in AUDIT_ONLY_APP_CONTEXTS:
                    visible[key] = UNCLASSIFIED_ACTIVITY
            bundles.append(visible)
        view["recent_simulated_bundles"] = bundles
        # The source is stored by the reflection producer; archived observations
        # sometimes contain only a text. Never infer who authored it from its words.
        if view["latest_reflection"]:
            source = reflection.get("source") if isinstance(reflection, dict) else None
            source = source if isinstance(source, str) and source else "unknown"
            summary = {**view["latest_reflection"], "source": source}
            if "text" in summary:
                text_key = (
                    "llm_evaluation" if source == "llm"
                    else "rule_interpretation" if source == "rule" or source.startswith("rule_fallback")
                    else "unattributed_text"
                )
                summary[text_key] = summary.pop("text")
            view["latest_reflection"] = summary
        origins["episode_derived_fields"] = [
            "avoid_reason", "negative_feedback", "feedback_valence", "helplessness_delta",
            "event_level_uncontrollability", "support_quality",
        ]
    else:
        if view.get("current_intention"):
            raise ValueError("isolated hourly evidence requires a fresh opportunity or a free hour without a pending goal")
        # Prior simulated App activity and reflective prose can independently
        # reveal yesterday's treatment, even after its episode row is hidden.
        view["recent_simulated_bundles"] = []
        view["latest_reflection"] = {}
        if mode == "facts_only":
            view["pre_hour_psychology"] = {}
            view["recent_task_episodes"] = [
                {key: value for key, value in row.items() if key in TASK_FACT_FIELDS}
                for row in view["recent_task_episodes"]
            ]
        else:
            view["recent_task_episodes"] = []
            if "related_task_episode_ids" in view:
                view["related_task_episode_ids"] = []
    return {**view, "evidence_sources": origins}
