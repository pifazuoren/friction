"""Observation and action contracts for the single-goal hourly App plan."""

from __future__ import annotations

import json
import re
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from ..activity_noticeboard import has_noticeboard
from ..hourly_intention import GOAL_HISTORY_FIELDS, INACTIVE_GOAL_STATUSES
from . import NOTICEBOARD_TARGET_CONTRACT
from .needs import strongest_need
from .wire import parse_compact_reply, response_fields as _response_fields
from .types import ACTIONABLE_APP_CONTEXTS, APP_CONTEXT_SET


KINDS = (
    "engage_goal",
    "continue_goal",
    "defer_goal",
    "drop_goal",
    "habitual_app",
    "no_app",
)
INTENT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "kind",
        "opportunity_id",
        "goal_id",
        "next_review_at_sim_hour",
        "reason",
    ],
    "properties": {
        "kind": {"enum": list(KINDS)},
        "opportunity_id": {"type": ["string", "null"]},
        "goal_id": {"type": ["string", "null"]},
        "next_review_at_sim_hour": {"type": ["integer", "null"]},
        "reason": {"type": "string", "minLength": 1, "maxLength": 240},
    },
}

INTENT_GUIDANCE = (
    "Choose one action for this hour. Consider visible opportunities, any unfinished goal, "
    "normal phone use and your prior experiences. To engage a new opportunity use its "
    "opportunity_id and null goal_id. To continue the current goal use its goal_id. "
    "To defer or drop, identify either the visible opportunity or the current goal. "
    "With an unfinished goal, do not start a different one. A deferred goal may be reconsidered "
    "only when goal_review_due is true. For defer_goal give a future integer review hour "
    "within max_defer_hours and any known deadline; otherwise use null. Engage/continue require "
    "phone activity in the target's required_channel. Defer/drop allow unrelated phone activity. "
    "habitual_app requires phone activity; no_app requires inactive with empty counts. "
    "For habitual_app and no_app use null IDs. Give a short reason."
)

_OFFER_FIELDS = (
    "opportunity_id",
    "source",
    "status",
    "task_family",
    "visible_description",
    "required_channel",
    "offered_at_sim_hour",
    "visible_from_sim_hour",
    "known_deadline_sim_hour",
    "location_information_source",
)
_GOAL_FIELDS = (
    *_OFFER_FIELDS,
    "goal_id",
    "created_at_sim_hour",
    "accepted_at_sim_hour",
    "next_review_at_sim_hour",
    "decision_index",
    "operation_attempt_count",
    "last_episode_ids",
)


def intention_observation(
    offers: list[dict] | None,
    goal: dict | None,
    review_due: bool,
    now: int,
    max_defer: int,
    *, persistent: bool = False,
) -> dict:
    """Expose only observable fields; environment-side templates, arm and random draws stay private."""
    if type(max_defer) is not int or max_defer < 1:
        raise ValueError("max_defer_hours must be a positive integer")
    visible = []
    for offer in offers or []:
        recalled = persistent and offer.get("status") == "no_reminder" and offer.get("recall_cues")
        if offer.get("status") in INACTIVE_GOAL_STATUSES and not recalled:
            continue
        if offer.get("visible_from_sim_hour", now) > now:
            continue
        deadline = offer.get("known_deadline_sim_hour")
        if deadline is not None and deadline < now:
            continue
        fields = (*_OFFER_FIELDS, *GOAL_HISTORY_FIELDS, "recall_cues", "reconsideration_cues") if persistent else _OFFER_FIELDS
        visible.append({key: offer[key] for key in fields if key in offer})
    current = None
    if goal and goal.get("status") not in INACTIVE_GOAL_STATUSES:
        fields = (*_GOAL_FIELDS, "review_next_step") if persistent else _GOAL_FIELDS
        current = {key: goal[key] for key in fields if key in goal}
    return {
        "available_opportunities": visible,
        "current_intention": current,
        "goal_review_due": review_due,
        "monotonic_sim_hour": now,
        "max_defer_hours": max_defer,
        **({"goal_continuity": "persistent"} if persistent else {}),
    }


def include_required_channels(
    candidates: dict[str, float], packet: dict
) -> dict[str, float]:
    """Keep historical weights intact. Zero denotes an allowed channel added by an explicit offer."""
    allowed = dict(candidates)
    if packet.get("goal_continuity") == "persistent":
        for _, _, target in _actionable_targets(packet):
            if not target.get("recall_cues"):
                channel = target.get("required_channel")
                if channel not in APP_CONTEXT_SET:
                    raise ValueError("actionable opportunity or goal has no valid required_channel")
                allowed.setdefault(channel, 0.0)
        return allowed
    targets = list(packet["available_opportunities"])
    goal = packet.get("current_intention")
    if goal and (
        goal.get("required_channel")
        or all(offer["opportunity_id"] != goal["opportunity_id"] for offer in targets)
    ):
        targets.append(goal)
    for target in targets:
        channel = target.get("required_channel")
        if channel not in APP_CONTEXT_SET:
            raise ValueError(
                "visible opportunity or goal has no valid required_channel"
            )
        allowed.setdefault(channel, 0.0)
    return allowed


def read_stated_intent(text: str) -> dict | None:
    """Read complete JSON fields even if the intent or outer response ends prematurely."""
    matches = list(re.finditer(r'"intent"\s*:\s*', text))
    if len(matches) != 1:
        return None
    remaining = text[matches[0].end() :].lstrip()
    if not remaining.startswith("{"):
        return None
    decoder = json.JSONDecoder()
    fields = {}
    remaining = remaining[1:].lstrip()
    while remaining:
        try:
            key, end = decoder.raw_decode(remaining)
            rest = remaining[end:].lstrip()
            if not isinstance(key, str) or not rest.startswith(":"):
                break
            rest = rest[1:].lstrip()
            value, end = decoder.raw_decode(rest)
        except ValueError:
            break
        if key in INTENT_SCHEMA["required"]:
            if key in fields:
                return None
            fields[key] = value
        remainder = rest[end:].lstrip()
        if not remainder.startswith(","):
            break
        remaining = remainder[1:].lstrip()
    return fields or None


def stated_activity(text: str) -> bool | None:
    matches = re.findall(r'"active"\s*:\s*(true|false)\b', text)
    return matches[0] == "true" if len(matches) == 1 else None


def stated_channels(text: str, field: str) -> list[str] | None:
    matches = list(re.finditer(rf'"{field}"\s*:\s*', text))
    if len(matches) != 1:
        return None
    try:
        value, _ = json.JSONDecoder().raw_decode(text, matches[0].end())
    except ValueError:
        return None
    if not isinstance(value, dict) or not all(
        type(n) is int and n >= 0 for n in value.values()
    ):
        return None
    return sorted(k for k, n in value.items() if n > 0)


def changed_by_repair(original: dict | None, repaired: dict | None) -> bool:
    if not original or not repaired or original.get("kind") not in (*KINDS, "recall_goal"):
        return False
    if original["kind"] != repaired.get("kind"):
        return True
    # A known reference or review time must never point somewhere else after reformatting.
    return any(
        original.get(key) is not None and original[key] != repaired.get(key)
        for key in ("opportunity_id", "goal_id", "next_review_at_sim_hour")
    )


def validate_intent(value: Any, plan: dict, observation: dict, *, allow_leave_pending: bool = False) -> dict:
    if not isinstance(value, dict) or set(value) != set(INTENT_SCHEMA["required"]):
        raise ValueError("intent fields do not match the schema")
    kind = value["kind"]
    persistent = observation.get("goal_continuity") == "persistent"
    separate_action = allow_leave_pending and (kind == "leave_pending" or persistent and kind == "check_noticeboard")
    if kind not in KINDS and not separate_action and not (persistent and kind == "recall_goal"):
        raise ValueError("unknown intent kind")
    if (
        not isinstance(value["reason"], str)
        or not 1 <= len(value["reason"].strip()) <= 240
    ):
        raise ValueError("intent.reason must be 1..240 characters")
    opp_id, goal_id, review = (
        value["opportunity_id"],
        value["goal_id"],
        value["next_review_at_sim_hour"],
    )
    for ref in (opp_id, goal_id):
        if ref is not None and (not isinstance(ref, str) or not ref.strip()):
            raise ValueError("intent IDs must be nonempty strings or null")
    if kind != "defer_goal" and review is not None:
        raise ValueError("only defer_goal may set next_review_at_sim_hour")
    if kind == "leave_pending":
        if opp_id is not None or goal_id is not None or plan["active"] or not has_actionable_target(observation):
            raise ValueError("leaving tasks pending requires a visible task and no opening at the task step")
        return dict(value)
    if kind in {"no_app", "habitual_app"}:
        if (
            opp_id is not None
            or goal_id is not None
            or plan["active"] != (kind == "habitual_app")
        ):
            raise ValueError("activity choice conflicts with target IDs or active flag")
        return dict(value)

    offers = {o["opportunity_id"]: o for o in observation["available_opportunities"]}
    current = observation.get("current_intention")
    if persistent:
        target = next((row for alias, target_id, row in _actionable_targets(observation)
                       if target_id == (goal_id if alias.startswith("g") else opp_id)), None)
        if (not target or goal_id != target.get("goal_id") or opp_id not in (None, target["opportunity_id"])
                or (kind == "recall_goal") != (target["status"] == "no_reminder")
                or kind == "engage_goal" and goal_id or kind == "continue_goal" and not goal_id):
            raise ValueError("intent does not reference an available goal action")
    elif current:
        if (
            kind == "engage_goal"
            or goal_id != current["goal_id"]
            or opp_id not in (None, current["opportunity_id"])
        ):
            raise ValueError(
                "only the current unfinished goal can be reconsidered with its goal_id"
            )
        if not observation["goal_review_due"]:
            raise ValueError("the goal is not due for review")
        target = {**offers.get(current["opportunity_id"], {}), **current}
    else:
        if kind == "continue_goal" or goal_id is not None or opp_id not in offers:
            raise ValueError("intent must reference a visible opportunity")
        target = offers[opp_id]
    now = observation["monotonic_sim_hour"]
    deadline = target.get("known_deadline_sim_hour")
    if kind == "check_noticeboard" and (not has_noticeboard(target) or plan["active"]):
        raise ValueError("the offline lookup requires a posted activity location and no task App opening")
    if deadline is not None and now > deadline:
        raise ValueError("opportunity has expired")
    if kind == "defer_goal":
        last = now + observation["max_defer_hours"]
        if deadline is not None:
            last = min(last, deadline)
        if type(review) is not int or not now < review <= last:
            raise ValueError(
                "defer_goal requires a future review hour within the allowed window"
            )
    if kind in {"engage_goal", "continue_goal"}:
        if (
            not plan["active"]
            or plan["app_context_counts"].get(target.get("required_channel"), 0) <= 0
        ):
            raise ValueError(
                "selected goal must use its required_channel during an active hour"
            )
    return dict(value)


COMPACT_PLAN_V2 = "hourly_plan_compact_v2"
COMPACT_PLAN_V3 = "hourly_plan_compact_v3"
COMPACT_PLAN_V4 = "hourly_plan_compact_v4"
COMPACT_PLAN_V5 = "hourly_plan_compact_v5"
COMPACT_PLAN_V6 = "hourly_plan_compact_v6"
COMPACT_PLAN_V7 = "hourly_plan_compact_v7"
COMPACT_PLAN_V8 = "hourly_plan_compact_v8"
COMPACT_PLAN_V9 = "hourly_plan_compact_v9"
TASK_DISPOSITION_VERSION = "hourly_task_disposition_v1"
COMPACT_PLAN_VERSION = COMPACT_PLAN_V8
UNIQUE_NEED_VERSIONS = frozenset({COMPACT_PLAN_V7, COMPACT_PLAN_V8, COMPACT_PLAN_V9, TASK_DISPOSITION_VERSION})
ACTIONABLE_CHANNEL_VERSIONS = UNIQUE_NEED_VERSIONS | {COMPACT_PLAN_V6}
DAILY_OPENING_VERSIONS = ACTIONABLE_CHANNEL_VERSIONS | {COMPACT_PLAN_V5}
OPENING_TOKEN_VERSIONS = DAILY_OPENING_VERSIONS | {COMPACT_PLAN_V4}
COMPACT_PLAN_VERSIONS = OPENING_TOKEN_VERSIONS | {COMPACT_PLAN_V2, COMPACT_PLAN_V3}
COMPACT_SCORES = ("attitude", "subjective_norm", "perceived_control", "confidence")


def compact_needs(needs: dict, schema_version: str = COMPACT_PLAN_VERSION) -> dict:
    return {
        "need_pressures": needs["need_pressures"],
        "dominant_need": strongest_need(needs["need_pressures"], legacy_tiebreak=schema_version not in UNIQUE_NEED_VERSIONS),
        "active_intent": needs["active_intent"],
        "intensity_hint": needs["intensity_hint"],
        **({"phone_use_decision": needs["phone_use_decision"]}
           if schema_version == COMPACT_PLAN_V9 and "phone_use_decision" in needs else {}),
    }


def compact_observation(packet: dict) -> dict:
    """Give context frequencies as historical shares, distinct from this hour's decision."""
    habit = packet.get("day1_3_habit", {})
    history = {"same_hour_active": habit.get("same_hour_active", {})}
    profile = habit.get("intensity_profile", {})
    if "same_hour_mean_exposures" in profile:
        history["mean_exposures_at_this_hour"] = profile["same_hour_mean_exposures"]
    for key in ("same_hour", "overall"):
        counts = habit.get(key + "_context_counts", {})
        total = sum(counts.values())
        history[key + "_historical_share"] = (
            {channel: round(n / total, 4) for channel, n in counts.items() if n > 0}
            if total
            else {}
        )
    return {**packet, "day1_3_habit": history}


def _v2_actions(observation: dict) -> list[str]:
    now = observation["monotonic_sim_hour"]
    goal = observation.get("current_intention")
    offers = observation["available_opportunities"]
    actions = ["habitual_app", "no_app"]
    if goal:
        if not observation["goal_review_due"]:
            return actions
        original = next(
            (o for o in offers if o["opportunity_id"] == goal["opportunity_id"]), {}
        )
        targets = [{**original, **goal}]
    else:
        targets = offers
    for target in targets:
        deadline = target.get("known_deadline_sim_hour")
        if deadline is not None and deadline < now:
            continue
        ref = (
            "goal:" + goal["goal_id"]
            if goal
            else "opportunity:" + target["opportunity_id"]
        )
        kinds = ["continue_goal" if goal else "engage_goal", "drop_goal"]
        if deadline is None or now < deadline:
            kinds.append("defer_goal")
        actions.extend(f"{kind}:{ref}" for kind in kinds)
    return sorted(actions)


def _actionable_targets(observation: dict):
    offers = {o["opportunity_id"]: o for o in observation["available_opportunities"]}
    goal = observation.get("current_intention")
    if observation.get("goal_continuity") == "persistent":
        if goal:
            oid = goal["opportunity_id"]
            offers[oid] = {**offers.get(oid, {}), **goal}
        targets = []
        numbers = {"o": 0, "g": 0}
        now = observation["monotonic_sim_hour"]
        for oid in sorted(offers, key=lambda key: (key != (goal or {}).get("opportunity_id"), key)):
            target = offers[oid]
            if target.get("status") == "deferred" and now < target["next_review_at_sim_hour"]:
                continue
            if target.get("status") in INACTIVE_GOAL_STATUSES and not (
                    target.get("status") == "no_reminder" and target.get("recall_cues")):
                continue
            prefix = "g" if target.get("goal_id") else "o"
            numbers[prefix] += 1
            targets.append((prefix + str(numbers[prefix]), target.get("goal_id", oid), target))
    elif goal:
        if not observation["goal_review_due"]:
            return []
        target = {**offers.get(goal["opportunity_id"], {}), **goal}
        targets = [("g1", goal["goal_id"], target)]
    else:
        targets = [(f"o{i}", oid, offers[oid]) for i, oid in enumerate(sorted(offers), 1)]
    now = observation["monotonic_sim_hour"]
    return [(alias, target_id, t) for alias, target_id, t in targets
            if t.get("known_deadline_sim_hour") is None or t["known_deadline_sim_hour"] >= now]


def has_actionable_target(observation: dict) -> bool:
    return bool(_actionable_targets(observation))


def actionable_task_families(observation: dict) -> set[str]:
    return {target["task_family"] for _, _, target in _actionable_targets(observation)}


def with_actionable_task_facts(needs_packet: dict, plan_observation: dict) -> dict:
    """Give Needs only the resident-visible facts of targets the current Plan menu can act on."""
    facts = []
    for _, _, target in _actionable_targets(plan_observation):
        fact = {key: target[key] for key in ("visible_description", "required_channel") if key in target}
        deadline = target.get("known_deadline_sim_hour")
        if deadline is not None:
            fact["hours_until_known_deadline"] = deadline - plan_observation["monotonic_sim_hour"]
        if target.get("reconsideration_cues"):
            fact["reconsideration_cues"] = target["reconsideration_cues"]
        facts.append(fact)
    if not facts:
        return needs_packet
    return {**needs_packet, "actionable_task_facts": facts}


_TASK_MENU_ROTATION = ContextVar("assigned_task_menu_rotation", default=None)


@contextmanager
def assigned_task_menu_rotation(rotation: int):
    """Scope a prespecified cyclic presentation to one experimental resident hour."""
    if type(rotation) is not int or rotation < 0:
        raise ValueError("task menu rotation must be a nonnegative integer")
    token = _TASK_MENU_ROTATION.set(rotation)
    try:
        yield
    finally:
        _TASK_MENU_ROTATION.reset(token)


def assigned_task_menu_order():
    rotation = _TASK_MENU_ROTATION.get()
    if rotation is not None:
        return {"version": "cyclic_v1", "rotation": rotation}
    return None


def compact_menu(
    observation: dict,
    schema_version: str = COMPACT_PLAN_VERSION,
    channels: list[str] | None = None,
    *,
    phone_use_decision: str | None = None,
    task_menu_order: dict | None = None,
) -> dict:
    """Build the menu for this wire version from the visible targets and allowed channels."""
    if schema_version not in COMPACT_PLAN_VERSIONS:
        raise ValueError("unsupported compact Plan schema version")
    if task_menu_order is not None and schema_version != TASK_DISPOSITION_VERSION:
        raise ValueError("ordered presentation requires a separate task disposition menu")
    if schema_version == COMPACT_PLAN_V2:
        return {"actions": _v2_actions(observation)}
    now = observation["monotonic_sim_hour"]
    targets = {}
    actions = ["habitual_app", "no_app"]
    if schema_version in DAILY_OPENING_VERSIONS:
        if (
            not isinstance(channels, list)
            or any(channel not in APP_CONTEXT_SET for channel in channels)
            or (schema_version in ACTIONABLE_CHANNEL_VERSIONS and any(channel not in ACTIONABLE_APP_CONTEXTS for channel in channels))
            or len(channels) != len(set(channels))
        ):
            raise ValueError("daily activity requires a list of distinct allowed app channels")
        actions = [f"habitual_app@open:{channel}" for channel in sorted(channels)]
        actions.append("no_app")
    windows = {}
    eligible = _actionable_targets(observation)
    if schema_version == TASK_DISPOSITION_VERSION:
        if not eligible or phone_use_decision is not None:
            raise ValueError("the task decision requires an actionable task and no prior phone choice")
        actions = ["leave_pending"]
    if schema_version == COMPACT_PLAN_V9:
        if eligible and phone_use_decision is not None:
            raise ValueError("a task opportunity cannot be restricted by a prior phone-use decision")
        if not eligible:
            if phone_use_decision == "use_phone" and channels:
                actions.remove("no_app")
            elif phone_use_decision == "leave_phone" and not channels:
                actions = ["no_app"]
            else:
                raise ValueError("expected channels consistent with the resident's prior phone-use decision")
    for alias, target_id, target in eligible:
        deadline = target.get("known_deadline_sim_hour")
        targets[alias] = target_id
        if target.get("status") == "no_reminder" and target.get("recall_cues"):
            actions.append("recall_goal@" + alias)
            continue
        handle = ("continue_goal@" if alias.startswith("g") else "engage_goal@") + alias
        if schema_version in OPENING_TOKEN_VERSIONS:
            channel = target.get("required_channel")
            if channel not in APP_CONTEXT_SET or (
                schema_version in DAILY_OPENING_VERSIONS and channel not in channels
            ):
                raise ValueError(
                    "an actionable target must have a valid required_channel"
                )
            handle += f"@open:{channel}"
        actions.extend([handle, f"drop_goal@{alias}"])
        if (schema_version == TASK_DISPOSITION_VERSION and observation.get("goal_continuity") == "persistent"
                and has_noticeboard(target)):
            actions.append(f"check_noticeboard@{alias}")
        last = now + observation["max_defer_hours"]
        if deadline is not None:
            last = min(deadline, last)
        if last > now:
            windows[alias] = (now + 1, last)
    # Use a lossless interval representation when a large configuration would dominate the prompt.
    enumerate_hours = sum(last - first + 1 for first, last in windows.values()) <= 96
    options = {}
    for alias, (first, last) in windows.items():
        prefix = f"defer_goal@{alias}@"
        options[alias] = (
            [f"{prefix}{hour}" for hour in range(first, last + 1)]
            if enumerate_hours
            else {"prefix": prefix, "first_hour": first, "last_hour": last}
        )
    menu = {"actions": actions, "targets": targets, "defer_options": options}
    if task_menu_order is not None:
        if (not isinstance(task_menu_order, dict) or set(task_menu_order) != {"version", "rotation"}
                or task_menu_order["version"] != "cyclic_v1"):
            raise ValueError("invalid task menu order contract")
        rotation = task_menu_order["rotation"]
        if type(rotation) is not int or not 0 <= rotation < len(actions):
            raise ValueError("rotation is outside the available action list")
        menu["actions"] = actions[rotation:] + actions[:rotation]
        menu["task_menu_order"] = dict(task_menu_order)
    return menu


def stated_open_channel(token: Any, body: dict) -> str | None:
    """Count one opening only when the selected, listed action explicitly contains it."""
    version = body["schema_version"]
    if (
        version not in OPENING_TOKEN_VERSIONS
        or not isinstance(token, str)
        or token not in body["actions"]
    ):
        return None
    prefix, marker, channel = token.rpartition("@open:")
    if not marker or channel not in body["channels"]:
        return None
    if version in DAILY_OPENING_VERSIONS and prefix == "habitual_app":
        return channel
    return channel if prefix.startswith(("engage_goal@", "continue_goal@")) else None


def _v3_action_fields(token: Any, body: dict) -> dict | None:
    if not isinstance(token, str):
        return None
    kind, *parts = token.split("@")
    recall = kind == "recall_goal" and body.get("inputs", {}).get("goal_continuity") == "persistent"
    separate_action = body["schema_version"] == TASK_DISPOSITION_VERSION and kind in {"leave_pending", "check_noticeboard"}
    if kind not in KINDS and not separate_action and not recall:
        return None
    fields = {
        "kind": kind,
        "opportunity_id": None,
        "goal_id": None,
        "next_review_at_sim_hour": None,
    }
    if parts:
        alias = parts[0]
        if alias in body["targets"]:
            fields["goal_id" if alias.startswith("g") else "opportunity_id"] = body[
                "targets"
            ][alias]
        if (
            kind == "defer_goal"
            and len(parts) == 2
            and re.fullmatch(r"0|[1-9][0-9]*", parts[1])
        ):
            try:
                fields["next_review_at_sim_hour"] = int(parts[1])
            except ValueError:
                pass
    return fields


def _defer_hour_available(token, options, review):
    if isinstance(options, list):
        return token in options
    return (
        isinstance(options, dict)
        and token == f"{options['prefix']}{review}"
        and options["first_hour"] <= review <= options["last_hour"]
    )


def _v3_intent(raw: dict, body: dict) -> dict:
    token = raw["action"]
    fields = _v3_action_fields(token, body)
    if fields is None:
        raise ValueError("action must match an available token")
    if fields["kind"] != "defer_goal":
        if token not in body["actions"]:
            raise ValueError(
                "action must match an available token with its exact target"
            )
    else:
        review = fields["next_review_at_sim_hour"]
        if review is None:
            raise ValueError(
                "defer_goal requires a complete action token containing the chosen hour"
            )
        _, alias, _ = token.split("@")
        options = body["defer_options"].get(alias)
        if not _defer_hour_available(token, options, review):
            raise ValueError(
                "defer_goal hour or target is outside the available options"
            )
    return {**fields, "reason": raw["reason"]}


def _action_fields(token: Any) -> dict | None:
    if not isinstance(token, str):
        return None
    kind, *target = token.split(":", 2)
    if kind not in KINDS:
        return None
    fields = {"kind": kind, "opportunity_id": None, "goal_id": None}
    if len(target) == 2 and target[0] in {"opportunity", "goal"}:
        fields[target[0] + "_id"] = target[1]
    return fields


def noticeboard_target_options(body: dict) -> list[str]:
    """Only versioned task menus permit binding an omitted noticeboard target."""
    if "noticeboard_target_contract" not in body:
        return []
    if (body["schema_version"] != TASK_DISPOSITION_VERSION
            or body["noticeboard_target_contract"] != NOTICEBOARD_TARGET_CONTRACT):
        raise ValueError("invalid noticeboard target contract")
    if not isinstance(body.get("actions"), list) or any(not isinstance(token, str) for token in body["actions"]):
        raise ValueError("invalid noticeboard action menu")
    return [token for token in body["actions"] if token.startswith("check_noticeboard@")]


def noticeboard_target_facts(body: dict, options: list[str]) -> dict:
    return {alias: fact for alias, _, fact in _actionable_targets(body["inputs"])
            if f"check_noticeboard@{alias}" in options}


def compact_intent(raw: dict, body: dict) -> dict:
    version = body["schema_version"]
    if version not in COMPACT_PLAN_VERSIONS:
        raise ValueError("unsupported compact Plan schema version")
    if "task_menu_order" in body and (body["task_menu_order"] is None or version != TASK_DISPOSITION_VERSION):
        raise ValueError("invalid task menu order contract")
    board_targets = noticeboard_target_options(body)
    if version != COMPACT_PLAN_V2:
        menu = compact_menu(body["inputs"], version, body["channels"],
                            phone_use_decision=body.get("digital_needs", {}).get("phone_use_decision"),
                            task_menu_order=body.get("task_menu_order"))
        if any(body.get(key) != value for key, value in menu.items()):
            raise ValueError(
                "action menu is inconsistent with the observed targets or windows"
            )
        if raw["action"] == "check_noticeboard" and board_targets:
            if len(board_targets) > 1:
                raise ValueError("check_noticeboard requires the resident to identify one of several targets")
            raw = {**raw, "action": board_targets[0]}
        return _v3_intent(raw, body)
    token = raw["action"]
    if token not in body["actions"] or token not in _v2_actions(body["inputs"]):
        raise ValueError("action must match one available token with its exact target")
    return {
        **_action_fields(token),
        "next_review_at_sim_hour": raw["review"],
        "reason": raw["reason"],
    }


def _complete_list_items(fragment: str) -> list:
    """Recover only complete elements of a partially transmitted list."""
    if not fragment.startswith("["):
        return []
    rest = fragment[1:].lstrip()
    items = []
    decoder = json.JSONDecoder()
    while rest:
        try:
            value, end = decoder.raw_decode(rest)
        except ValueError:
            break
        items.append(value)
        rest = rest[end:].lstrip()
        if not rest.startswith(","):
            break
        rest = rest[1:].lstrip()
    return items


def _known_volumes(value: Any) -> dict | None:
    if isinstance(value, dict) and all(
        type(n) is int and n >= 0 for n in value.values()
    ):
        return {key: count for key, count in value.items() if count > 0}
    return None


def task_disposition_fields(raw: dict) -> dict:
    """Normalize equivalent wire labels while preserving every explicit model choice and score."""
    fields = dict(raw)
    if "schema_version" in fields and fields.pop("schema_version") != TASK_DISPOSITION_VERSION:
        raise ValueError("unexpected task disposition schema_version")
    if "social_norm" in fields:
        score = fields.pop("social_norm")
        if "subjective_norm" in fields and (
            type(score) not in (float, int) or type(fields["subjective_norm"]) not in (float, int)
            or fields["subjective_norm"] != score
        ):
            raise ValueError("conflicting subjective_norm and social_norm")
        fields["subjective_norm"] = score
    return fields


def read_compact_statement(raw_text: str, request_body: dict) -> dict:
    """Recover exact stated choices and volumes without mistaking an input echo for an action."""
    fields, partial, ambiguous = _response_fields(raw_text)
    action = fields.get("action")
    version = request_body["schema_version"]
    if version not in COMPACT_PLAN_VERSIONS:
        raise ValueError("unsupported compact Plan schema version")
    if version == TASK_DISPOSITION_VERSION:
        try:
            fields = task_disposition_fields(fields)
        except ValueError:
            ambiguous = True
    has_opening_tokens = version in OPENING_TOKEN_VERSIONS
    v3 = version != COMPACT_PLAN_V2
    choice = _v3_action_fields(action, request_body) if v3 else _action_fields(action)
    old_token = v3 and choice is None and isinstance(action, str) and ":" in action
    if old_token:
        choice = _action_fields(action)
    if choice:
        if (not v3 or old_token) and "review" in fields:
            value = fields["review"]
            choice["next_review_at_sim_hour"] = (
                value if not v3 or type(value) is int else None
            )
        if "reason" in fields:
            choice["reason"] = fields["reason"]
    elif isinstance(fields.get("intent"), dict):
        choice = fields["intent"]
    elif "intent" in partial:
        choice = read_stated_intent('{"intent":' + partial["intent"])

    # An incomplete but identifiable deferral can gain a time in a repair, never a new target.
    complete_defer_token = False
    if v3 and choice and choice.get("kind") == "defer_goal":
        for alias, full_id in request_body["targets"].items():
            field = "goal_id" if alias.startswith("g") else "opportunity_id"
            if choice.get(field) != full_id:
                continue
            legacy_target = "goal" if field == "goal_id" else "opportunity"
            complete_defer_token = action in (
                f"defer_goal@{alias}",
                f"defer_goal:{legacy_target}:{full_id}",
                None,
            )
            # Extra legacy fields never pass v3, but an explicitly stated integer still binds a repair.
            if type(fields.get("review")) is int:
                encoded_hour = choice.get("next_review_at_sim_hour")
                if encoded_hour is not None and encoded_hour != fields["review"]:
                    ambiguous = True
                else:
                    choice["next_review_at_sim_hour"] = fields["review"]

    embedded = fields.get("intent")
    if (isinstance(action, str) and choice and choice.get("kind") == "check_noticeboard"
            and noticeboard_target_options(request_body)):
        # An extra structured field can contain an explicit, conflicting commitment.
        # Removing it in a format repair must not turn the conflict into a valid choice.
        asserted = dict(choice, target=action.partition("@")[2] or None, review=None)
        nested = embedded
        if nested is None and "intent" in partial:
            nested, _, repeated = _response_fields(partial["intent"])
            ambiguous = ambiguous or repeated
        for item in (fields, nested if isinstance(nested, dict) else {}):
            if any(item.get(key) is not None and item[key] != asserted.get(key)
                   for key in ("kind", "goal_id", "opportunity_id", "next_review_at_sim_hour", "target", "review")):
                ambiguous = True
    if v3 and action and choice and isinstance(embedded, dict):
        ambiguous = (
            ambiguous
            or changed_by_repair(choice, embedded)
            or changed_by_repair(embedded, choice)
        )

    calibrated = "exposures_if_active" in request_body
    count_field = "app_context_weights" if calibrated else "app_context_counts"
    activity = _known_volumes(fields.get("weights" if calibrated else count_field))
    legacy_volume = _known_volumes(fields.get(count_field))
    if calibrated and activity is None:
        activity = legacy_volume
    apps = fields.get("apps")
    if (
        not calibrated
        and isinstance(apps, list)
        and all(isinstance(a, str) for a in apps)
    ):
        activity = dict(Counter(apps))
    opened = stated_open_channel(action, request_body)
    additional = fields.get("additional_apps")
    additional_activity = None
    if (
        has_opening_tokens
        and isinstance(additional, list)
        and all(isinstance(channel, str) for channel in additional)
    ):
        additional_activity = dict(Counter(additional))
        # Without a complete listed action, the extra openings do not specify a total.
        if isinstance(action, str) and (
            action in request_body["actions"]
            or choice
            and choice.get("kind") == "defer_goal"
        ):
            total = Counter(additional)
            if opened is not None:
                total[opened] += 1
            if activity is not None and activity != total:
                ambiguous = True
            activity = dict(total)
    if opened is not None and activity is not None and not activity.get(opened):
        ambiguous = True
    if activity is not None and legacy_volume is not None and activity != legacy_volume:
        ambiguous = True

    active = fields.get("active")
    if not isinstance(active, bool):
        active = (
            bool(activity)
            if activity is not None
            else (True if opened is not None else None)
        )
    elif opened is not None and not active:
        ambiguous = True
    elif activity is not None and active != bool(activity):
        ambiguous = True

    # A fragment ending midway through a channel name states no such channel.
    partial_apps = Counter(
        a
        for a in _complete_list_items(partial.get("apps", ""))
        if isinstance(a, str) and a in request_body["channels"]
    )
    partial_additional_apps = Counter()
    if has_opening_tokens:
        items = _complete_list_items(partial.get("additional_apps", ""))
        if (
            version in DAILY_OPENING_VERSIONS
            and isinstance(additional, list)
            and additional_activity is None
        ):
            # A malformed element does not erase other complete channel names in the list.
            items = additional
        partial_additional_apps.update(
            channel for channel in items
            if isinstance(channel, str)
            and (version in DAILY_OPENING_VERSIONS or channel in request_body["channels"])
        )
    partial_weights = {}
    for label in ("weights", count_field) if calibrated else (count_field,):
        if partial.get(label, "").startswith("{"):
            volumes, _, repeated = _response_fields(partial[label])
            ambiguous = ambiguous or repeated
            partial_weights.update(
                {
                    k: n
                    for k, n in volumes.items()
                    if type(n) is int and n >= 0 and k in request_body["channels"]
                }
            )
    scores = {
        key: fields[key]
        for key in COMPACT_SCORES
        if type(fields.get(key)) in (int, float) and 0 <= fields[key] <= 1
    }
    return {
        "choice": choice,
        "action": action,
        "active": active,
        "activity": activity,
        "channels": sorted(activity) if activity is not None else None,
        "ambiguous": ambiguous,
        "partial_apps": dict(partial_apps),
        "partial_weights": partial_weights,
        "scores": scores,
        "compact_v3": v3,
        "complete_defer_token": complete_defer_token,
        "opened_channel": opened,
        "additional_activity": additional_activity,
        "partial_additional_apps": dict(partial_additional_apps),
    }


def compact_repair_locks(statement: dict, body: dict) -> tuple[dict, str | None]:
    """Preserve stated commitments; the menu controls which omitted details may be filled."""
    board_targets = noticeboard_target_options(body)
    if not statement["ambiguous"] and board_targets and statement["action"] == "check_noticeboard":
        return {**statement, "action": None, "noticeboard_actions": board_targets}, "noticeboard_target_and_format"
    if board_targets and statement["action"] in board_targets:
        return {**statement, "noticeboard_actions": [statement["action"]]}, None
    if body["schema_version"] != COMPACT_PLAN_V8 or statement["ambiguous"]:
        return statement, None
    action = statement["action"]
    if not isinstance(action, str):
        return statement, None
    parts = action.split("@")
    if len(parts) == 2 and parts[0] in {"engage_goal", "continue_goal"}:
        matches = [
            option for option in body["actions"] if option.startswith(action + "@open:")
        ]
        if len(matches) == 1:
            return {**statement, "action": matches[0]}, "required_opening"
    if len(parts) == 3 and parts[0] == "defer_goal":
        choice = statement["choice"]
        options = body["defer_options"].get(parts[1])
        hour = choice.get("next_review_at_sim_hour") if choice else None
        if (
            options
            and type(hour) is int
            and str(hour) == parts[2]
            and not _defer_hour_available(action, options, hour)
        ):
            return {
                **statement,
                "action": None,
                "choice": {**choice, "next_review_at_sim_hour": None},
            }, "review_hour"
    return statement, None


def compact_repair_changed(first: dict, repaired: dict) -> bool:
    if "noticeboard_actions" in first:
        options = first["noticeboard_actions"]
        token = repaired["action"]
        if token not in options and not (len(options) == 1 and token == "check_noticeboard"):
            return True
        reason = first["choice"].get("reason")
        if isinstance(reason, str) and 1 <= len(reason.strip()) <= 240 and reason != (repaired["choice"] or {}).get("reason"):
            return True
    check_fields = ["active", "activity", "additional_activity"]
    if not first["complete_defer_token"]:
        check_fields.append("action")
    if (
        first["ambiguous"]
        or repaired["ambiguous"]
        or changed_by_repair(first["choice"], repaired["choice"])
        or any(
            first[k] is not None and repaired[k] is not None and first[k] != repaired[k]
            for k in check_fields
        )
    ):
        return True
    if not first["compact_v3"]:
        return False
    extras = repaired["additional_activity"]
    if extras is not None and any(
        extras.get(k, 0) < n for k, n in first["partial_additional_apps"].items()
    ):
        return True
    activity = repaired["activity"]
    if activity is not None and (
        any(activity.get(k, 0) < n for k, n in first["partial_apps"].items())
        or any(activity.get(k, 0) != n for k, n in first["partial_weights"].items())
    ):
        return True
    return any(
        key in repaired["scores"] and repaired["scores"][key] != value
        for key, value in first["scores"].items()
    )
