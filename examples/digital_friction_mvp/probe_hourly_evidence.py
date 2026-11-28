"""Offline check of what yesterday's login outcome can reveal in today's Needs and Plan messages."""
import argparse
import asyncio
import json
from pathlib import Path
from unittest.mock import patch

from check_hourly_choice_evidence import request_payload
from hourly_feedback_state import build_feedback_state
from probe_hourly_intention import DAY, ENVIRONMENT, PROFILE, PROFILE_ID, SIM_HOUR, TICK, load_history, login_offer
from proto.app_entry import PHONE_USE_NEEDS_V5, RESIDENT_DECISION_PLAN_VERSION
from proto.app_entry.evidence import HOURLY_EVIDENCE_MODES
from proto.app_entry.needs import COMPACT_NEEDS_PROMPT_VERSION, DIGITAL_NEED_LABELS
from proto.app_entry.rollout import run_app_entry_rollout_hour
from proto.llm_psychology import maybe_generate_daily_reflection


class CaptureHour:
    """Transport double: preserve every emitted message, then return a legal, controlled reply."""
    def __init__(self):
        self.requests = []

    async def atext_request(self, *, dialog, **parameters):
        request = {"messages": dialog, "parameters": parameters}
        self.requests.append(request)
        body = request_payload(request)
        if len(self.requests) == 1:
            reply = dict(need_pressures=dict.fromkeys(DIGITAL_NEED_LABELS, 0.4), active_intent=0.5,
                         intensity_hint=0.5, confidence=0.8, reasoning="Usual priorities for this hour.")
            if body.get("schema_version") == PHONE_USE_NEEDS_V5:
                reply["phone_use_decision"] = "follow_habit"
        elif len(self.requests) == 2:
            action = "no_app" if "no_app" in body["actions"] else body["actions"][0]
            reply = dict(action=action, additional_apps=[], reason="This fits my plans for this hour.",
                         attitude=0.5, subjective_norm=0.5, perceived_control=0.5, confidence=0.8)
        else:
            raise AssertionError("Unexpected repair during the source-isolation check")
        return json.dumps(reply)


async def capture_cell(condition, window, mode, history):
    state = build_feedback_state(condition)
    with patch.dict("os.environ", {"PROTO_LLM_DAILY_REFLECTION_ENABLED": "false"}):
        _, reflection = await maybe_generate_daily_reflection(
            llm=None, current_day=DAY, last_reflection_day=-1, event_log=state.event_log,
            digital_emotion_state=state.emotion, task_domain_memory=state.domain_memory,
            help_effect_memory=state.help_memory, reflection_history=[],
        )
    _, ledger, _ = login_offer(scene="S1")
    transport = CaptureHour()
    await run_app_entry_rollout_hour(
        llm=transport, agent_id=PROFILE_ID, simulation_day=DAY, tick_seconds=TICK,
        environment=ENVIRONMENT, stable_profile=PROFILE, device_id="fixture", selected_rank=1,
        habit_memory=history.habits, day4_snapshot={"history_source": history.source},
        recent_rollout_rows=[], recent_task_episodes=state.episodes,
        latest_reflection=reflection.to_dict(), helplessness=state.helplessness,
        trust=state.trust, avoidance=state.avoidance, hourly_evidence_mode=mode,
        needs_prompt_version=COMPACT_NEEDS_PROMPT_VERSION, plan_prompt_version=RESIDENT_DECISION_PLAN_VERSION,
        phone_use_needs_version=PHONE_USE_NEEDS_V5, hourly_intention_mode="opportunity_v1",
        available_opportunities=ledger.visible(SIM_HOUR) if window == "task" else [],
        paired_environment_seed=101, json_attempts=1, min_confidence=0.5,
        top_k=6, absolute_exposure_cap=12, timeout=45, retries=1,
    )
    if len(transport.requests) != 2:
        raise AssertionError("Expected one Needs and one Plan request per condition")
    return transport.requests


def check_pair(success, failure, mode):
    """Require the actual two messages to match after removing only the allowed treatment fields."""
    for left, right in zip(success, failure, strict=True):
        backgrounds = []
        for request, outcome in ((left, "success_self"), (right, "failure_after_attempt")):
            body = request_payload(request)
            packet = body["inputs"]
            if mode != "full" and (packet["recent_simulated_bundles"] or packet["latest_reflection"]):
                raise ValueError("Earlier activity or reflection reached an isolated treatment")
            episodes = packet["recent_task_episodes"]
            if mode == "state_only":
                if episodes or packet.get("related_task_episode_ids"):
                    raise ValueError("An episode reached the numeric-state treatment")
            elif len(episodes) != 1 or episodes[0].get("outcome_type") != outcome:
                raise ValueError("The prescribed task outcome is missing")
            if mode == "facts_only":
                if packet["pre_hour_psychology"]:
                    raise ValueError("Computed psychology reached the factual treatment")
                # Removing only outcome_type must make the pair identical, including event IDs.
                del episodes[0]["outcome_type"]
            else:
                observed = packet.pop("pre_hour_psychology")
                state = build_feedback_state("success" if outcome == "success_self" else "failure")
                if observed != dict(helplessness=state.helplessness, trust_in_apps=state.trust,
                                    avoidance_tendency=state.avoidance):
                    raise ValueError("Pre-hour numeric state does not match the prescribed outcome")
                if mode == "full":
                    if packet["latest_reflection"].get("source") != "rule":
                        raise ValueError("The production rule reflection lost its origin")
                    del packet["latest_reflection"], packet["recent_task_episodes"]
            # Include the system prompt, user instruction prefix and sampling settings.
            original = request["messages"]
            user_text = original[1]["content"]
            backgrounds.append((original[0], user_text[:user_text.index("{")], body, request["parameters"]))
        if backgrounds[0] != backgrounds[1]:
            raise ValueError(f"Uncontrolled success/failure difference in {mode} request")


async def prepare():
    history = load_history(None)
    records = []
    for window in ("task", "free"):
        for mode in HOURLY_EVIDENCE_MODES:
            pair = {}
            for condition in ("success", "failure"):
                requests = await capture_cell(condition, window, mode, history)
                pair[condition] = requests
                records.append(dict(window=window, evidence=mode, condition=condition, requests=requests))
            check_pair(pair["success"], pair["failure"], mode)
    return records


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    records = asyncio.run(prepare())
    args.output_dir.mkdir(parents=True, exist_ok=False)
    with (args.output_dir / "hourly_evidence_messages.json").open("x", encoding="utf-8") as output:
        json.dump(dict(history="synthetic_72_hours", model_requests=0, transport="offline_controlled_replies",
                       cells=records), output, ensure_ascii=False, indent=2)
    print(f"已验证 {len(records)} 个受控时段的需求及计划提示。使用合成使用历史与固定回复，线上请求 0 次。")
