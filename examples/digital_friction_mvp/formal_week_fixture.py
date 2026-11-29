"""Deterministic responses for the explicitly offline native rehearsal."""
import asyncio
import json
import os
from unittest.mock import patch

from proto.app_entry.needs import DIGITAL_NEED_LABELS


def reply_text(messages):
    system = messages[0]["content"]
    text = " ".join(str(m["content"]) for m in messages)
    body = {}
    for m in messages:
        if m["role"] == "user":
            s = str(m["content"])
            try:
                body = json.JSONDecoder().raw_decode(s[s.index("{"):])[0]
            except (ValueError, TypeError):
                pass
            break
    version = body.get("schema_version", "")
    if "expert at analyzing survey questions" in system:
        value = dict(profile_query="background", memory_query="experience", construct_type="general")
    elif "pretend to be a human" in system:
        value = dict(answer=50)
    elif system.startswith("Family helper decision"):
        value = dict(support_style="enabling", instruction_quality="high", autonomy_preservation="high",
                     proxy_completion_level="none", emotional_tone="patient", response_delay="immediate",
                     confidence=0.9, responded=True, response_text="I can explain the first step.",
                     rationale="offline fixture")
    elif version.startswith("retry_review"):
        value = dict(reminder="none")
    elif version.startswith("digital_needs") or ("inputs" in body and "need_pressures" in system):
        value = dict(need_pressures=dict.fromkeys(DIGITAL_NEED_LABELS, 0.35), active_intent=0.5,
                     intensity_hint=0.3, confidence=0.9, reasoning="offline fixture")
        if version.startswith("digital_needs_phone_use"):
            value["phone_use_decision"] = "leave_phone"
    elif version == "ordinary_activity_after_task_v1":
        actions = body["actions"]
        value = dict(action="leave_phone" if "leave_phone" in actions else actions[0],
                     additional_apps=[], reason="offline fixture")
    elif "actions" in body and "defer_options" in body:
        actions = body["actions"]
        choice = next((a for a in actions if a.startswith(("engage_goal@", "continue_goal@"))), actions[0])
        # Exercise the legal low-confidence Plan contract during rehearsal.
        value = dict(action=choice, additional_apps=[], reason="offline fixture", attitude=0.6,
                     subjective_norm=0.55, perceived_control=0.5, confidence=0.1)
    elif "attempt_self_score" in text:
        value = dict(attempt_self_score=0.55, avoid_score=0.1, seek_help_score=0.35,
                     dominant_strategy="attempt_self", judge_confidence=0.85, reason="offline fixture")
    elif all(k in text for k in ("perceived_task_difficulty", "perceived_task_risk", "expected_help_effectiveness")):
        value = dict.fromkeys(("perceived_task_difficulty", "perceived_task_risk", "felt_control",
                               "expected_help_effectiveness", "task_value"), 50)
        value.update(judge_confidence=0.9, reason="offline fixture")
    elif "requested_support_style" in text:
        value = dict(requested_support_style="guidance")
    elif "event_attribution_locus" in text:
        value = dict(event_attribution_locus="mixed", event_attribution_stability="mixed",
                     event_attribution_scope_amplitude=0.4, event_attribution_explanation="offline fixture",
                     judge_confidence=0.9)
    else:
        value = {}
    return json.dumps(value)


async def run_fixture_prefix():
    if os.environ.get("FRICTION_FORMAL_PREFIX_MODE") != "offline":
        raise ValueError("The deterministic responder requires an explicit offline prefix")
    from agentsociety.llm import LLM
    import httpx
    import main

    async def respond(self, dialog, **parameters):
        return reply_text(dialog)

    def deny_http(*args, **kwargs):
        raise AssertionError("An offline model fixture attempted to use HTTP")

    with patch.object(LLM, "atext_request", respond), patch.object(httpx.Client, "send", deny_http), \
            patch.object(httpx.AsyncClient, "send", deny_http):
        await main.main()


if __name__ == "__main__":
    asyncio.run(run_fixture_prefix())
