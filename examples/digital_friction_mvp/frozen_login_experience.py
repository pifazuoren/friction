"""A factual, closed prior login supplied to model-facing memory in a frozen-hour experiment."""
from contextlib import ExitStack
from copy import deepcopy
from hashlib import sha256
import json
from unittest.mock import patch

from proto.memory.packet import compact_recent_episodes

FAMILY = "account_login_verification"
OUTCOMES = {"success": "success_self", "failure": "failure_after_attempt"}
EPISODE_PREFIX = "prior_clinic_hours_login_"
AGGREGATE_SCOPE = "Counts, reflections and other background summaries exclude this separately recorded sign-in."
BASELINE_KEYS = (
    "helplessness_score", "trust_in_apps", "avoidance_tendency", "digital_emotion_state",
    "task_domain_memory", "help_effect_memory", "recent_episode_buffer", "event_log",
    "proto_plan_episode_history", "proto_daily_reflection", "proto_daily_reflection_history",
    "rationale_memory", "proto_stage_interview_history", "proto_consecutive_failures",
    "proto_goal_state_json",
)


def _fingerprint(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def prior_episode(case, outcome):
    if outcome not in OUTCOMES or case["day"] != 4:
        raise ValueError("Expected a D4 case and an independent success or failure")
    # Production memories use zero-based simulation days. This past matter
    # ended before midnight and is distinct from today's community activity.
    day = case["day"] - 2
    task_id = f"{EPISODE_PREFIX}p{case['agent_id']:02d}_day{day + 1}"
    tick = 23 * 3600 + 59 * 60
    return dict(episode_id=f"{task_id}@{day}/{tick}", task_id=task_id, day=day, hour=23,
                tick_seconds=tick, task_family=FAMILY, strategy_type="attempt_self",
                requested_strategy_type="attempt_self", help_used=False,
                outcome_type=OUTCOMES[outcome],
                completion_action=f"Yesterday's separate clinic-hours sign-in ended that day. {AGGREGATE_SCOPE}")


def _with_episode(rows, episode):
    rows = list(rows or [])
    if any(r.get("episode_id") == episode["episode_id"] or r.get("task_id") == episode["task_id"] for r in rows):
        raise ValueError("Assigned prior sign-in already exists in the baseline")
    # Insert chronologically: P03 has a real attempted decision this morning.
    clock = (episode["day"], episode["tick_seconds"])
    for index, row in enumerate(rows):
        if row.get("day") is None:
            continue
        tick = row.get("tick_seconds")
        if tick is None:
            tick = (row.get("hour") or 0) * 3600
        if (row["day"], tick) > clock:
            rows.insert(index, dict(episode))
            return rows
    return [*rows, dict(episode)]


class _ModelMemoryView(ExitStack):
    """The runner holds an exclusive world lock and dispatches one resident at a time."""
    def __init__(self, receipt, case):
        super().__init__()
        self.receipt = receipt
        self.case = case

    def __enter__(self):
        from proto import agent
        real_hour = agent.run_app_entry_rollout_hour
        real_packet = agent._build_task_relevant_memory_packet
        episode = self.receipt["episode"]
        case = self.case

        async def hour(**kwargs):
            if (kwargs["agent_id"], kwargs["simulation_day"], int(kwargs["tick_seconds"] // 3600)) != (
                    case["agent_id"], case["day"] - 1, case["hour"]):
                raise ValueError("Prior sign-in applied outside its assigned resident hour")
            return await real_hour(**{**kwargs, "recent_task_episodes": _with_episode(kwargs["recent_task_episodes"], episode)})

        def task_packet(**kwargs):
            packet = real_packet(**kwargs)
            if kwargs["task"].task_family != FAMILY:
                raise ValueError("Unexpected admitted task in the login experiment")
            # This packet goes to appraisal and strategy. Leave aggregate fields,
            # stream retrieval and the numeric memory used for rules at baseline.
            events = _with_episode(packet["recent_task_episodes"], episode)
            return {**packet, "recent_task_episodes": compact_recent_episodes(events),
                    "background_history_scope": AGGREGATE_SCOPE}

        super().__enter__()
        self.enter_context(patch.object(agent, "run_app_entry_rollout_hour", hour))
        self.enter_context(patch.object(agent, "_build_task_relevant_memory_packet", task_packet))
        return self


async def install_prior_login(actor, case, outcome):
    """Build a per-hour view. It never updates the resident, ledger, reflection, or helper."""
    if case["agent_id"] != actor.id:
        raise ValueError("Case and resident differ")
    episode = prior_episode(case, outcome)
    baseline = {k: await actor.status.get(k, None) for k in BASELINE_KEYS}
    ledger = baseline["proto_goal_state_json"] or {}
    offer = (ledger.get("opportunities") or {}).get(case["opportunity_id"]) or {}
    current_task_id = (offer.get("template") or {}).get("task_id")
    if (episode["task_id"] in json.dumps(baseline, ensure_ascii=False)
            or offer.get("noticeboard_result") or offer.get("status") == "resolved_offline"):
        raise ValueError("Prior matter already recorded or current location already obtained")
    domain = (baseline["task_domain_memory"] or {}).get(FAMILY) or {}
    receipt = dict(episode_id=episode["episode_id"], task_id=episode["task_id"], episode=episode,
                   outcome_type=episode["outcome_type"], aggregate_scope=AGGREGATE_SCOPE,
                   baseline_sha256=_fingerprint(baseline), opportunity_id=case["opportunity_id"],
                   linked_current_task_id=current_task_id,
                   baseline_count_by_family={k: domain.get(k, 0) for k in
                                             ("attempt_count", "success_count", "failure_count", "avoid_count")})
    return _ModelMemoryView(receipt, case)


def _normalize_request(request, outcome, case):
    if outcome not in OUTCOMES:
        raise ValueError("Unknown prior login outcome")
    expected = prior_episode(case, outcome) if case is not None else None
    normalized = deepcopy(request)
    occurrences = 0

    def visit(value):
        nonlocal occurrences
        if isinstance(value, list):
            for item in value:
                visit(item)
        elif isinstance(value, dict):
            if str(value.get("episode_id", "")).startswith(EPISODE_PREFIX):
                if (value.get("outcome_type") != OUTCOMES[outcome] or value.get("task_family") != FAMILY
                        or value.get("help_used") is not False or value.get("completion_action", "").find(AGGREGATE_SCOPE) < 0
                        or (expected and any(value.get(k) != v for k, v in expected.items()))):
                    raise ValueError("Prior login wire fact differs from its assigned condition")
                occurrences += 1
                value["outcome_type"] = "<assigned prior login outcome>"
            else:
                for item in value.values():
                    visit(item)

    for message in normalized["messages"]:
        if message["role"] != "user":
            continue
        text = message["content"]
        start = text.index("{")
        body, consumed = json.JSONDecoder().raw_decode(text[start:])
        visit(body)
        message["content"] = text[:start] + json.dumps(body, ensure_ascii=False, sort_keys=True) + text[start + consumed:]
    if occurrences == 0:
        raise ValueError("No factual prior login in the actual model request")
    return normalized, occurrences


def assert_wire_experience(request, outcome, case=None):
    """Validate addressed episode rows in the actual provider message."""
    return _normalize_request(request, outcome, case)[1]


def normalized_experience_request(request, outcome, case=None):
    """Mask only the assigned episode's outcome, preserving other history and request parameters."""
    return _normalize_request(request, outcome, case)[0]
