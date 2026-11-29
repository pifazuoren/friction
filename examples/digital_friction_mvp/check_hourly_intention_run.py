"""Verify opportunity-mode routing against actual Plan requests, traces and SQLite outcomes."""

from collections import Counter, defaultdict
from hashlib import sha256
import json

from check_hourly_choice_evidence import check_phone_choice, check_retry_review, check_task_phone_stage, projected_goal, request_payload
from proto.app_entry import PHONE_USE_NEEDS_V5, RESIDENT_DECISION_PLAN_VERSION
from proto.app_entry.needs import PHONE_USE_NEEDS_VERSION
from proto.retry_review import RETRY_REVIEW_VERSIONS
from proto.hourly_intention import INACTIVE_GOAL_STATUSES
from proto.activity_noticeboard import has_noticeboard, read_noticeboard
from proto.metrics import attempt_rows_table_name
from proto.app_entry.types import _stable_hash
from proto.app_entry.intention_contract import (
    COMPACT_PLAN_V2,
    COMPACT_PLAN_VERSIONS,
    OPENING_TOKEN_VERSIONS,
    compact_repair_changed,
    compact_repair_locks,
    parse_compact_reply,
    read_compact_statement,
    changed_by_repair,
    intention_observation,
    read_stated_intent,
    stated_activity,
    stated_channels,
    validate_intent,
)
from proto.app_entry.planner import (
    complete_noticeboard_target,
    decode_compact_plan,
    noticeboard_target_question,
    sanitize_app_entry_plan_payload,
)
from proto.llm_psychology import _extract_json_object


_REQUEST_FACTS = ("requested_support_style", "requested_support_style_source")
_RESPONSE_FACTS = ("support_style", "instruction_quality", "autonomy_preservation", "proxy_completion_level")


def support_exchange_facts(payload):
    """Read measured preferences and helper actions from the original exchange in SQLite."""
    request = payload.get("support_request") or {}
    response = payload.get("support_response") or {}
    if not any(request.get(key) is not None for key in _REQUEST_FACTS):
        if any(payload.get(key) is not None for key in _REQUEST_FACTS):
            raise ValueError("support preference lacks its recorded request")
        return {}  # Older runs did not ask the resident for a support preference.
    return {
        **{key: request.get(key) for key in _REQUEST_FACTS},
        **{key: response.get(key) for key in _RESPONSE_FACTS},
    }


def support_exchange_matches(prior, recalled):
    # Unmeasured legacy events have no exchange fields. A measured missing value
    # must stay absent or null, so a failed model judgment cannot become a preference.
    return all(recalled.get(k) == prior[k] for k in (*_REQUEST_FACTS, *_RESPONSE_FACTS) if k in prior)


def decode_archived_plan(output, payload):
    """Archived opportunity_v1 replies used the full nested intent and activity counts or weights."""
    count_field = (
        "app_context_weights"
        if "app_context_weights" in payload["output_schema"]["properties"]
        else "app_context_counts"
    )
    calibrated = count_field == "app_context_weights"
    constraints = payload["runtime_output_constraints"]
    plan, _ = sanitize_app_entry_plan_payload(
        {k: v for k, v in output.items() if k != "intent"},
        candidate_contexts=payload["candidate_app_contexts"],
        active_exposure_cap=(
            payload["intensity_profile"]["exposures_if_active"]
            if calibrated
            else constraints["active_exposure_maximum"]
        ),
        min_confidence=constraints["minimum_confidence"],
        calibrated=calibrated,
    )
    if plan is None or not plan["active"] and output[count_field] != {}:
        raise ValueError("raw activity failed the archived Plan contract")
    return {
        **plan,
        "intent": validate_intent(output.get("intent"), plan, payload["inputs"]),
    }


def decode_received_plan(raw, original, payload, compact):
    output = parse_compact_reply(raw) if compact else _extract_json_object(raw)
    if output is None:
        raise ValueError("no parseable Plan reply")
    if compact:
        if original is not None:
            question = noticeboard_target_question(original, payload)
            if question is not None:
                output = complete_noticeboard_target(parse_compact_reply(original), output, question)
            elif compact_repair_changed(
                compact_repair_locks(read_compact_statement(original, payload), payload)[0],
                read_compact_statement(raw, payload),
            ):
                raise ValueError("repair changed a stated action, target or activity")
        return decode_compact_plan(output, payload)

    if original is not None:
        if changed_by_repair(read_stated_intent(original), read_stated_intent(raw)):
            raise ValueError("repair changed a previously stated choice")
        count_field = (
            "app_context_weights"
            if "app_context_weights" in payload["output_schema"]["properties"]
            else "app_context_counts"
        )
        for before, after in (
            (stated_activity(original), stated_activity(raw)),
            (stated_channels(original, count_field), stated_channels(raw, count_field)),
        ):
            if before is not None and after is not None and before != after:
                raise ValueError("repair changed stated phone activity")
    return decode_archived_plan(output, payload)


def check_compact_repair_request(call, original, initial_payload):
    """Check the separately transmitted correction against the decision it purports to repair."""
    repair = request_payload(call)
    question = noticeboard_target_question(original, initial_payload)
    if question is not None:
        if repair != question:
            raise ValueError("noticeboard clarification changed the available targets or resident's context")
        return
    before, repair_field = compact_repair_locks(
        read_compact_statement(original, initial_payload), initial_payload
    )
    if repair.get("repair_field") != repair_field:
        raise ValueError("repair prompt does not identify the permitted correction")
    if repair_field == "noticeboard_target_and_format" and repair.get("noticeboard_actions") != before["noticeboard_actions"]:
        raise ValueError("repair prompt changed the eligible noticeboard targets")
    locked = {
        k: before[k]
        for k in ("action", "choice", "active", "activity")
        if before[k] is not None
    }
    volume = (
        "exposures_if_active"
        if "exposures_if_active" in initial_payload
        else "exposure_cap"
    )
    constraint_keys = ["actions", "channels", volume, "minimum_confidence", "confidence_contract", "low_confidence_threshold",
                       "noticeboard_target_contract"]
    version = initial_payload["schema_version"]
    if version in COMPACT_PLAN_VERSIONS and version != COMPACT_PLAN_V2:
        constraint_keys.extend(("schema_version", "targets", "defer_options", "task_menu_order"))
        locked.update({key: before[key] for key in ("scores", "partial_apps", "partial_weights") if before[key]})
    if version in OPENING_TOKEN_VERSIONS:
        locked.update({key: before[key] for key in ("opened_channel", "additional_activity") if before[key] is not None})
        if before["partial_additional_apps"]:
            locked["partial_additional_apps"] = before["partial_additional_apps"]
    if repair.get("preserve") != locked or any(
        repair.get(k) != initial_payload.get(k) for k in constraint_keys
    ):
        raise ValueError(
            "repair prompt changed the available actions, activity constraints or original commitment"
        )
    if before["choice"] is None:
        if any(
            repair.get(k) != initial_payload[k] for k in ("inputs", "digital_needs")
        ):
            raise ValueError("repair prompt supplied different evidence")
    else:
        target = {
            k: initial_payload["inputs"][k]
            for k in (
                "available_opportunities",
                "current_intention",
                "monotonic_sim_hour",
                "max_defer_hours",
            )
        }
        if (
            repair.get("previous_reply") != original[:1200]
            or repair.get("target_constraints") != target
        ):
            raise ValueError(
                "repair prompt is not linked to the initial reply and its goal constraints"
            )


def check_plan_calls(rows, route):
    """Match each sender call to its own transport reply and re-validate the recorded acceptance."""
    events = [row for row in rows if row["module"] == "app_plan"]
    calls = [r for r in events if r["kind"] == "request"]
    failed = route["status"] == "technical_failure"
    if not calls:
        if (failed and len(events) == 1 and events[0]["kind"] == "channel_unavailable"
                and route.get("retry_review_version") in RETRY_REVIEW_VERSIONS):
            return None  # The upstream phone decision and the failure marker are checked together.
        if events or not failed:
            raise ValueError("missing actual Plan request")
        return None
    phases = [r["phase"] for r in calls]
    if (
        phases not in (["initial"], ["initial", "repair"])
        or route["repair_count"] != len(calls) - 1
    ):
        raise ValueError("invalid initial or repair request count")
    query_id = calls[0].get("query_id")
    ids = [r.get("call_id") for r in calls]
    if not query_id or not all(ids) or len(ids) != len(set(ids)):
        raise ValueError("missing or duplicate Plan call identities")
    transport = [r for r in events if r["kind"] in {"response", "error", "parse"}]
    if any(
        r.get("query_id") != query_id or r.get("call_id") not in ids
        for r in [*calls, *transport]
    ):
        raise ValueError("unlinked Plan response or parse")
    payload = request_payload(calls[0])
    contract = payload.get("confidence_contract", "legacy_gate")
    if route.get("confidence_contract", "legacy_gate") != contract:
        raise ValueError("hourly confidence contract in the actual request differs from routing")
    compact = payload.get("schema_version") in COMPACT_PLAN_VERSIONS
    if not compact and not str(payload.get("schema_version", "")).endswith(
        "_with_intent_v1"
    ):
        raise ValueError("unknown opportunity Plan reply contract")
    observation = payload["inputs"]
    if route.get("visible_observation_hash") != _stable_hash(observation)[:16]:
        raise ValueError("actual Plan observation differs from routing")
    originals = []
    accepted = None
    expected_board_resolution = None
    for index, call in enumerate(calls):
        if index and compact:
            check_compact_repair_request(call, originals[0], payload)
        records = [r for r in transport if r["call_id"] == call["call_id"]]
        replies = [r for r in records if r["kind"] in {"response", "error"}]
        parses = [r for r in records if r["kind"] == "parse"]
        if len(replies) != 1 or any(r.get("phase") != call["phase"] for r in records):
            raise ValueError("missing or mismatched raw Plan response")
        if replies[0]["kind"] == "error":
            if parses or index != len(calls) - 1 or not failed:
                raise ValueError("invalid Plan transport error")
            originals.append(None)
            continue
        raw = replies[0].get("raw")
        if not isinstance(raw, str) or len(parses) != 1:
            raise ValueError("missing raw Plan response or parse")
        originals.append(raw)
        is_accepted = parses[0]["status"] in {"ok", "ok_repaired"}
        try:
            decoded = decode_received_plan(
                raw, originals[0] if index else None, payload, compact
            )
        except (ValueError, TypeError, KeyError) as exc:
            if is_accepted:
                raise ValueError(
                    f"accepted parse failed validation against the raw reply: {exc}"
                ) from exc
            if parses[0].get("parsed") is not None:
                raise ValueError("rejected parse contains a validated decision")
            continue
        if not is_accepted:
            raise ValueError("valid raw Plan was recorded as a rejected parse")
        if index != len(calls) - 1 or parses[0]["status"] != (
            "ok_repaired" if index else "ok"
        ):
            raise ValueError("invalid accepted Plan phase")
        if parses[0].get("parsed") != decoded:
            raise ValueError("accepted parse does not match the raw reply")
        if contract == "annotate_v1" and (
            route.get("low_confidence") is not decoded["low_confidence"]
            or type(route.get("plan_confidence")) not in (int, float)
            or route["plan_confidence"] != decoded["confidence"]
        ):
            raise ValueError("recorded confidence or uncertainty flag differs from the accepted reply")
        accepted = decoded["intent"]
        if "noticeboard_target_contract" in payload and accepted["kind"] == "check_noticeboard":
            if parse_compact_reply(raw).get("action") == "check_noticeboard":
                expected_board_resolution = "unique_option"
            elif index and read_compact_statement(originals[0], payload)["action"] == "check_noticeboard":
                expected_board_resolution = "clarified"
    if "noticeboard_target_contract" in payload:
        validation = [event for event in events if event["kind"] == "intent_validation"]
        if len(validation) != 1 or validation[0].get("noticeboard_target_resolution") != expected_board_resolution:
            raise ValueError("recorded noticeboard target resolution differs from the actual model replies")
    if contract == "annotate_v1" and accepted is None and any(k in route for k in ("low_confidence", "plan_confidence")):
        raise ValueError("a rejected decision was assigned an accepted confidence score")
    choices = []
    for raw in originals:
        if raw is None:
            choices.append(None)
        elif compact:
            choices.append(read_compact_statement(raw, payload)["choice"])
        else:
            choices.append(read_stated_intent(raw))
    if route.get("raw_choice") != choices[0] or route.get("repaired_choice") != (
        choices[1] if len(choices) == 2 else None
    ):
        raise ValueError("raw or repaired choice differs from the recorded route")
    separate_failure = (route.get("task_phone_resolution") or {}).get("status") == "technical_failure"
    if separate_failure and (not failed or accepted is None or accepted != route.get("accepted_choice")):
        raise ValueError("secondary activity failure is missing its validated task disposition")
    if failed and accepted is not None and not separate_failure:
        raise ValueError("a validated Plan was recorded as a technical failure")
    if not failed and (accepted is None or accepted != route["accepted_choice"]):
        raise ValueError("accepted model response differs from routing")
    return observation


def check_goal_step(route, final_goal, observation, before_expected, check_previous, prior_goals=None):
    before, after = route.get("goal_state_before"), route.get("goal_state_after")
    now = (route["talkingdata_day"] - 1) * 24 + route["hour"]
    if (
        before_expected
        and before_expected.get("known_deadline_sim_hour") is not None
        and now > before_expected["known_deadline_sim_hour"]
    ):
        before_expected = None
    if check_previous and before != before_expected:
        raise ValueError("unfinished goal did not carry over from the previous hour")
    persistent = route.get("goal_continuity") == "persistent"
    if observation is not None:
        due = (
            not before
            or before["status"] != "deferred"
            or now >= before["next_review_at_sim_hour"]
        )
        public = intention_observation(route.get("visible_opportunities", []), projected_goal(route), due, now,
                                       observation["max_defer_hours"], **({"persistent": True} if persistent else {}))
        if persistent and (observation.get("goal_continuity") != "persistent"
                           or observation["available_opportunities"] != public["available_opportunities"]):
            raise ValueError("persistent menu disagrees with saved visible opportunities")
        if (
            observation["monotonic_sim_hour"] != now
            or observation["current_intention"] != public["current_intention"]
            or observation["goal_review_due"] != due
        ):
            raise ValueError(
                "goal observation or review hour differs from persisted state"
            )
    kind = route.get("executed_choice")
    if "noticeboard_result" in route and kind != "check_noticeboard":
        raise ValueError("offline lookup receipt without a chosen offline lookup")
    if kind in (None, "habitual_app", "no_app", "leave_pending"):
        if before != after:
            raise ValueError("goal changed without a goal choice")
    else:
        intent = route["accepted_choice"]
        if not after or (not persistent and before and after["goal_id"] != before["goal_id"]):
            raise ValueError("missing or overwritten goal")
        oid = intent["opportunity_id"] or (before or {}).get("opportunity_id")
        if persistent:
            if intent.get("goal_id"):
                if after["goal_id"] != intent["goal_id"]:
                    raise ValueError("resident resumed a different goal")
                oid = after["opportunity_id"]
            prior = before if before and before["opportunity_id"] == oid else (prior_goals or {}).get(oid)
            if prior and prior["status"] in {"completed", "expired", "dropped", "resolved_offline"}:
                raise ValueError("closed task reappeared as a selectable goal")
            if prior:
                if (prior["goal_id"] != after["goal_id"] or prior["linked_task_id"] != after["linked_task_id"]
                        or prior["last_episode_ids"] != after["last_episode_ids"]
                        or prior["operation_attempt_count"] != after["operation_attempt_count"]
                        or prior["decision_index"] + int(kind in {"continue_goal", "engage_goal"}) != after["decision_index"]):
                    raise ValueError("resumed goal lost its task identity, operations or episodes")
            if kind == "recall_goal" and not any(o.get("opportunity_id") == oid and o.get("recall_cues")
                                                for o in route["visible_opportunities"]):
                raise ValueError("a parked goal was recalled without an observed cue")

        if route.get("opportunity_id") != oid or after["opportunity_id"] != oid:
            raise ValueError("executed opportunity differs from chosen target")
        status = {
            "engage_goal": "engaged",
            "continue_goal": "engaged",
            "defer_goal": "deferred",
            "drop_goal": "dropped",
            "recall_goal": "needs_review",
            "check_noticeboard": "resolved_offline",
        }[kind]
        if kind == "check_noticeboard":
            offer = next((o for o in route["visible_opportunities"] if o["opportunity_id"] == oid), {})
            if (not persistent or not has_noticeboard(offer) or route.get("task_started") is not False
                    or route.get("task_id") is not None):
                raise ValueError("offline lookup has no posted location or entered the digital task")
            expected = read_noticeboard({**offer, "template": {"task_id": after["linked_task_id"]}}, now)
            if route.get("noticeboard_result") != expected or after.get("noticeboard_result") != expected:
                raise ValueError("missing or inconsistent noticeboard lookup receipt")
        if (
            after["status"] != status
            or after["next_review_at_sim_hour"] != intent["next_review_at_sim_hour"]
        ):
            raise ValueError(
                "goal state differs from the selected action or review time"
            )
        if (
            before
            and before["opportunity_id"] == oid
            and before["status"] == "deferred"
            and now < before["next_review_at_sim_hour"]
        ):
            raise ValueError("deferred goal was handled before its review hour")
    return (
        final_goal
        if final_goal
        and final_goal.get("status") not in INACTIVE_GOAL_STATUSES
        else None
    )


def memory_window(source_day, target_day, persisted, valid_plans):
    """Compare a completed SQLite episode with the actual input to an accepted Plan."""
    source = {r["episode_id"]: r for (day, _), entries in persisted.items() if day == source_day
              for r in entries}
    matches = []
    issues = []
    for hour, call_id, action, episodes in valid_plans:
        for recalled in episodes:
            eid = recalled.get("episode_id")
            prior = source.get(eid)
            if prior is None:
                continue
            if not support_exchange_matches(prior, recalled):
                issues.append(f"day {target_day} hour {hour}: recalled support exchange differs from SQLite for {eid}")
                continue
            facts = ("task_id", "outcome_type", "strategy_type", "support_delivery_status",
                     "requested_strategy_type", "help_used")
            if (any(recalled.get(k) != prior.get(k) for k in facts)
                    or (recalled.get("support_request_id") or None) != (prior.get("support_request_id") or None)):
                issues.append(f"day {target_day} hour {hour}: recalled task facts differ from SQLite for {eid}")
                continue
            matches.append({"episode_id": eid, "call_id": call_id, "target_hour": hour, "executed_choice": action})
    if issues:
        status = "mismatch"
    elif not source:
        status = "no_source_task"
    elif not valid_plans:
        status = "no_valid_plan"
    elif matches:
        status = "verified"
    else:
        status = "not_observed"
    return {"status": status, "source_completed_tasks": len(source), "valid_target_plans": len(valid_plans),
            "matched_episode_ids": sorted({r["episode_id"] for r in matches}),
            "first_evidence": next(iter(matches), None)}, matches, issues


def audit_hours(records, persisted, expected, error_hours, scheduled, code_hash, *,
                login_hour=9, login_days=(4, 5), require_strategy=False, require_resident_choices=False,
                phone_use_needs_version=None, replay_habit=None, paired_environment_seed=None, evidence_mode=None,
                task_phone_policy="combined", task_phone_top_k=None, goal_continuity="single",
                confidence_contract="legacy_gate", confidence_threshold=None, pending_review_policy="every_hour"):
    hours = defaultdict(list)
    published = {}
    visible_hours = defaultdict(set)
    by_opportunity = defaultdict(list)
    issues = [f"{key}: persisted task outside the expected window" for key in persisted if key not in expected]
    valid_plans = defaultdict(list)
    choices = Counter()
    strategies = Counter()
    outcome_counts = Counter()
    support_status = Counter()
    phone_choices, retry_reviews = Counter(), Counter()
    task_dispositions, separate_activities = Counter(), Counter()
    phone_recommendations, resolved_phone_choices, executed_phone_choices = Counter(), Counter(), Counter()
    last_goal_state = {}
    low_level_failures = []
    task_ids = set()
    operations = 0
    help_requests = 0
    previous_goal = previous_key = None
    for row in records:
        key = row["talkingdata_day"], row["hour"]
        if key not in expected:
            continue
        hours[key].append(row)
        if (
            row["module"] == "hourly_intention"
            and row["kind"] == "opportunity_published"
        ):
            oid = row["opportunity_id"]
            if oid in published:
                issues.append(f"opportunity published twice: {oid}")
            published[oid] = row
    for key in sorted(expected):
        rows = hours[key]
        routes = [
            r
            for r in rows
            if (r["module"], r["kind"]) == ("hourly_intention", "hourly_intention")
        ]
        if len(routes) != 1:
            issues.append(f"{key}: expected one routing decision, found {len(routes)}")
            continue
        (route,) = routes
        if (
            route.get("code_hash") != code_hash
            or route.get("hourly_intention_mode") != "opportunity_v1"
        ):
            issues.append(f"{key}: routing record disagrees with archived version")
        if route.get("goal_continuity", "single") != goal_continuity:
            issues.append(f"{key}: goal continuity differs from the run configuration")
        if route.get("confidence_contract", "legacy_gate") != confidence_contract:
            issues.append(f"{key}: confidence contract differs from the run configuration")
        if route.get("pending_review_policy", "every_hour") != pending_review_policy:
            issues.append(f"{key}: pending review policy differs from the run configuration")
        intent = route.get("accepted_choice") or {}
        action = route.get("executed_choice")
        starts = action in {"engage_goal", "continue_goal"}
        technical = route["status"] == "technical_failure"
        separate_failed = (route.get("task_phone_resolution") or {}).get("status") == "technical_failure"
        measured_task = separate_failed and action in ("leave_pending", "drop_goal", "defer_goal", "recall_goal", "check_noticeboard") and action == intent.get("kind")
        if (
            not technical
            and route["status"] != "accepted"
            or technical != (key in error_hours)
            or starts != route["task_started"]
            or (technical and (action or intent) and not measured_task)
            or (not technical and (not action or action != intent.get("kind")))
        ):
            issues.append(f"{key}: invalid accepted/failed/executed decision")
        goals = [
            r
            for r in rows
            if (r["module"], r["kind"]) == ("hourly_intention", "goal_outcome")
        ]
        low_level_failed = (
            len(goals) == 1 and goals[0].get("status") == "technical_failure"
        )
        if low_level_failed:
            low_level_failures.append(key)
        if (
            len(goals) != int(starts)
            or len(persisted.get(key, [])) != int(starts and not low_level_failed)
            or (
                not starts
                and any(
                    r["module"] in {"strategy", "helper", "task_appraisal", "outcome"}
                    for r in rows
                )
            )
        ):
            issues.append(f"{key}: actual task outcomes disagree with routing")
        requests = [
            r
            for r in rows
            if (r["module"], r["kind"], r.get("phase"))
            == ("app_plan", "request", "initial")
        ]
        oid = route.get("opportunity_id")
        try:
            if confidence_contract == "annotate_v1" and requests:
                if request_payload(requests[0]).get("low_confidence_threshold") != confidence_threshold:
                    raise ValueError("uncertainty annotation threshold differs from the run configuration")
            packet = check_plan_calls(rows, route)
            if packet is not None and packet.get("pending_review_policy", "every_hour") != pending_review_policy:
                raise ValueError("actual Plan input disagrees with the run's pending review policy")
            if require_resident_choices or route.get("retry_review_version") is not None:
                if route.get("retry_review_version") not in RETRY_REVIEW_VERSIONS:
                    raise ValueError("missing or unknown resident retry review version")
                phone, resolution = check_phone_choice(
                    rows, route, requests[0] if requests else None, expected_version=phone_use_needs_version,
                    replay_habit=replay_habit, paired_environment_seed=paired_environment_seed, evidence_mode=evidence_mode,
                )
                separate = check_task_phone_stage(rows, route, requests[0] if requests else None,
                                                 replay_habit=replay_habit, policy=task_phone_policy,top_k=task_phone_top_k)
                if separate is not None:
                    task_dispositions[action] += 1
                    separate_activities[separate["status"]] += 1
                if phone is not None:
                    phone_choices[phone] += 1
                    if resolution is not None:
                        phone_recommendations[resolution["llm_recommendation"]] += 1
                        resolved_phone_choices[resolution["final_choice"]] += 1
                        execution = action if not technical else (
                            phone if phone == "use_phone_channel_unavailable" else "plan_technical_failure"
                        )
                        executed_phone_choices[execution] += 1
                    elif phone_use_needs_version == PHONE_USE_NEEDS_V5:
                        executed_phone_choices["needs_unmeasured"] += 1
                retry = check_retry_review(rows, route, goals, persisted.get(key, []), packet)
                if retry is not None:
                    retry_reviews[retry] += 1
            final_goal = (goals[0] if len(goals) == 1 else route).get(
                "goal_state_after"
            )
            previous_goal = check_goal_step(
                route, final_goal, packet, previous_goal, previous_key is not None, last_goal_state
            )
        except (KeyError, TypeError, ValueError, StopIteration) as exc:
            issues.append(f"{key}: {exc}")
            previous_key = None
            continue
        previous_key = key
        if packet is not None:
            request = requests[0]
            visible = {
                offer["opportunity_id"]: offer
                for offer in packet["available_opportunities"]
            }
            goal = packet.get("current_intention") or {}
            if set(route["opportunity_ids"]) != set(visible):
                issues.append(
                    f"{key}: visible opportunities disagree with actual Plan input"
                )
            for offered_id in visible:
                visible_hours[offered_id].add(key)
                offer = published.get(offered_id)
                if (
                    not offer
                    or any(
                        visible[offered_id].get(k) != offer.get(k)
                        for k in (
                            "visible_from_sim_hour",
                            "required_channel",
                            "source",
                            "task_family",
                            "known_deadline_sim_hour",
                        )
                    )
                    or offer["visible_from_sim_hour"] > packet["monotonic_sim_hour"]
                    or (offer["talkingdata_day"], offer["hour"]) > key
                ):
                    issues.append(f"{key}: unavailable opportunity in observation")
            if action in {
                "engage_goal",
                "continue_goal",
                "defer_goal",
                "drop_goal",
                "recall_goal",
                "check_noticeboard",
            } and (not oid or oid not in visible and oid != goal.get("opportunity_id")):
                issues.append(
                    f"{key}: task started without an observed opportunity or goal"
                )
            if not technical:
                valid_plans[key[0]].append((key[1], request["call_id"], action, packet["recent_task_episodes"]))
        if technical and not measured_task:
            continue
        choices[action] += 1
        if oid:
            by_opportunity[oid].append(
                {
                    "day": key[0],
                    "hour": key[1],
                    "action": action,
                    "next_review_at_sim_hour": intent.get("next_review_at_sim_hour"),
                }
            )
            last_goal_state[oid] = (goals[0] if goals else route).get(
                "goal_state_after"
            )
        if starts and len(goals) == 1 and len(persisted.get(key, [])) == 1:
            (outcome,) = goals
            (db,) = persisted[key]
            if require_strategy and not any((r["module"], r["kind"], r.get("phase")) == ("strategy", "request", "initial")
                                            for r in rows):
                issues.append(f"{key}: completed task missing actual strategy request")
            if (
                not oid
                or outcome["opportunity_id"] != oid
                or route.get("task_id") != db["task_id"]
                or any(
                    outcome.get(k) != db.get(k)
                    for k in ("task_id", "episode_id", "outcome_type", "strategy_type")
                )
                or outcome.get("support_delivery_status")
                != db.get("support_delivery_status")
            ):
                issues.append(
                    f"{key}: routed opportunity, outcome and database disagree"
                )
            task_ids.add(db["task_id"])
            strategies[db["strategy_type"]] += 1
            outcome_counts[db["outcome_type"]] += 1
            support_status[db["support_delivery_status"]] += 1
            operations += int(db["outcome_type"] != "avoid_without_attempt")
            help_requests += int(bool(db.get("support_request_id")))
    if scheduled:
        offered = Counter(
            (row["talkingdata_day"], row["hour"])
            for row in published.values()
            if row.get("source") == "scheduled_login"
        )
        scheduled_slots = {(day, login_hour): 1 for day in login_days if (day, login_hour) in expected}
        if offered != scheduled_slots:
            issues.append(f"scheduled opportunities must be published exactly once at {sorted(scheduled_slots)}")
    if pending_review_policy == "event_v1":
        from check_pending_reconsideration import check_pending_reconsideration
        check_pending_reconsideration(records, issues)
    if low_level_failures:
        issues.append(
            "technical failure in low-level execution; no behavioral outcome attributed"
        )
    target_days = {day for day, _ in expected}
    transitions = {}
    earlier_day7 = {}
    day5_memory = []
    for target in sorted(target_days):
        if target < 5:
            continue
        sources = [target - 1] if target != 7 else [target - 1, 4, 5]
        for source in sources:
            window, matches, mismatches = memory_window(source, target, persisted, valid_plans[target])
            window["source_low_level_technical_failure_hours"] = sorted(h for d, h in low_level_failures if d == source)
            window["target_technical_failure_hours"] = sorted(h for d, h in error_hours if d == target)
            if window["status"] == "no_source_task" and window["source_low_level_technical_failure_hours"]:
                window["status"] = "source_technical_failure"
            issues.extend(mismatches)
            collection = transitions if source == target - 1 else earlier_day7
            collection[f"D{source}->D{target}"] = window
            if target == 5:
                day5_memory = [{"episode_id": r["episode_id"], "call_id": r["call_id"],
                                "day5_hour": r["target_hour"], "executed_choice": r["executed_choice"]} for r in matches]
    valid = sum(choices.values())
    if not valid and error_hours >= expected:
        cross_day = "technical_failure"
    elif issues:
        cross_day = "missing_evidence"
    elif day5_memory:
        cross_day = "verified"
    elif transitions.get("D4->D5", {}).get("source_completed_tasks"):
        cross_day = "missing_evidence"
        issues.append(
            "no day-four result linked to an actual day-five Plan input and action"
        )
    elif not published and not scheduled:
        cross_day = "no_natural_opportunity"
    else:
        cross_day = "no_day4_completed_task"
    return {
        "issues": issues,
        "cross_day_status": cross_day,
        "day5_memory_examples": day5_memory,
        "memory_transitions": transitions,
        "day7_earlier_memory": earlier_day7,
        "published_opportunities": len(published),
        "scheduled_login_opportunities": sum(row.get("source") == "scheduled_login" for row in published.values()),
        "visible_opportunities": len(visible_hours),
        "valid_intention_decisions": sum(choices.values()),
        "choices": dict(choices),
        **({"task_disposition_counts": dict(task_dispositions),
            "after_task_activity_status_counts": dict(separate_activities)} if task_phone_policy == "separate" else {}),
        "distinct_tasks_entered": len(task_ids),
        "low_level_decisions": sum(strategies.values()),
        "operations_started": operations,
        "help_requests": help_requests,
        "strategies": dict(strategies),
        "outcomes": dict(outcome_counts),
        "support_delivery": dict(support_status),
        "technical_failure_hours": sorted(error_hours),
        "low_level_technical_failure_hours": low_level_failures,
        **({"phone_use_decision_counts": dict(phone_choices), "retry_review_counts": dict(retry_reviews)}
           if require_resident_choices or phone_choices or retry_reviews else {}),
        **({"phone_use_llm_recommendation_counts": dict(phone_recommendations),
            "phone_use_resolved_counts": dict(resolved_phone_choices),
            "free_hour_execution_counts": dict(executed_phone_choices)}
           if phone_use_needs_version == PHONE_USE_NEEDS_V5 or phone_recommendations else {}),
        "opportunities": [
            {
                "opportunity_id": oid,
                "source": row.get("source"),
                "published": [row["talkingdata_day"], row["hour"]],
                "goal_at_end": last_goal_state.get(oid),
                "visible_hours": sorted(visible_hours[oid]),
                "choices": by_opportunity[oid],
            }
            for oid, row in published.items()
        ],
    }


def audit_intention_run(
    folder, trace, conn, exp_id, agent, group, world, expected, errors, *, records=None
):
    snapshot = json.loads((folder / "resolved_config.json").read_text())
    code_hash = sha256((folder / "experiment_source.zip").read_bytes()).hexdigest()
    if (
        snapshot["source_sha256"] != code_hash
        or snapshot["runtime"]["proto_hourly_intention_mode"] != "opportunity_v1"
        or snapshot["settings"]["PROTO_HOURLY_INTENTION_MODE"] != "opportunity_v1"
    ):
        raise ValueError("source archive or mode does not match the run snapshot")
    if records is None:
        records = []
        for path in sorted(trace.glob("llm-requests-*.jsonl")):
            with path.open() as handle:
                for line in handle:
                    row = json.loads(line)
                    if (row.get("group_id"), row.get("world"), str(row.get("agent_id"))) == (group, world, agent):
                        records.append(row)
    audited_modules = {"hourly_intention", "app_plan", "strategy", "helper", "task_appraisal", "outcome",
                       "app_needs", "retry_review", "hourly_evidence", "task_phone", "task_phone_activity"}
    records = [row for row in records if row["module"] in audited_modules]
    table = attempt_rows_table_name(exp_id)
    attempts = defaultdict(list)
    for day, tick, task, strategy, outcome, raw in conn.execute(
        f"SELECT day,t,task_id,strategy_type,outcome_type,payload_json FROM {table} WHERE agent_id=? AND day>=3",
        (agent,),
    ):
        payload = json.loads(raw)
        attempts[(day + 1, int(tick) // 3600)].append(
            dict(
                task_id=task,
                strategy_type=strategy,
                outcome_type=outcome,
                episode_id=payload["episode_id"],
                support_delivery_status=payload.get("support_delivery_status"),
                support_request_id=payload.get("support_request_id"),
                requested_strategy_type=payload.get("requested_strategy_type"),
                help_used=payload.get("outcome", {}).get("help_used"),
                **({"retry_review": payload["retry_review"]} if "retry_review" in payload else {}),
                **support_exchange_facts(payload),
            )
        )
    runtime = snapshot["runtime"]
    phone_version = runtime.get("proto_app_entry_phone_use_needs_version")
    replay_habit = None
    status_table = f"as_{exp_id.replace('-', '_')}_mvp_status"
    if ((phone_version in (PHONE_USE_NEEDS_VERSION, PHONE_USE_NEEDS_V5) or runtime.get("proto_task_phone_policy") == "separate")
            and runtime.get("proto_app_entry_plan_prompt_version") == RESIDENT_DECISION_PLAN_VERSION):
        handoff = conn.execute(f"SELECT status_json FROM {status_table} WHERE agent_id=? AND day=3 ORDER BY t DESC LIMIT 1",
                               (agent,)).fetchone()
        if not handoff:
            raise ValueError("missing day-3 handoff for the device history comparison")
        replay_habit = json.loads(handoff[0])["proto_day4_replay_snapshot"]["app_entry_habit_memory"]
    login_hour = runtime["proto_scheduled_login_hour"]
    login_days = (4, 5, 6, 7) if runtime.get("proto_login_difficulty_arm") else (4, 5)
    result = audit_hours(records, attempts, expected, errors, login_hour is not None, code_hash,
                       login_hour=login_hour, login_days=login_days,
                       phone_use_needs_version=phone_version, replay_habit=replay_habit,
                       evidence_mode=runtime.get("proto_hourly_evidence_mode"),
                       task_phone_policy=runtime.get("proto_task_phone_policy","combined"),
                       task_phone_top_k=runtime.get("proto_app_entry_rollout_top_k"),
                       goal_continuity=runtime.get("proto_goal_continuity", "single"),
                       pending_review_policy=runtime.get("proto_pending_review_policy", "every_hour"),
                       confidence_contract=runtime.get("proto_hourly_confidence_contract", "legacy_gate"),
                       confidence_threshold=runtime.get("proto_app_entry_rollout_min_confidence"),
                       paired_environment_seed=runtime.get("proto_paired_environment_seed"),
                       require_resident_choices=runtime.get("proto_app_entry_plan_prompt_version") == RESIDENT_DECISION_PLAN_VERSION,
                       require_strategy=bool(runtime.get("proto_llm_strategy_deliberation_enabled")))

    persistent = runtime.get("proto_goal_continuity") == "persistent"
    annotated = runtime.get("proto_hourly_confidence_contract") == "annotate_v1"
    if runtime.get("proto_task_phone_policy") == "separate" or persistent or annotated:
        rows = conn.execute(f"SELECT status_json FROM {status_table} WHERE agent_id=? ORDER BY day,t", (agent,))
        states = [json.loads(r[0]) for r in rows]
        if runtime.get("proto_task_phone_policy") == "separate":
            check_stored_task_phone(states, records, expected, result["issues"])
        if annotated:
            check_stored_confidence(states, records, expected, result["issues"])
        if persistent:
            check_recall_cue_sources(states, records, result["issues"])
            if runtime.get("proto_pending_review_policy") == "event_v1":
                from check_pending_reconsideration import check_stored_pending_marks
                check_stored_pending_marks(states, records, result["issues"])
    return result


def check_stored_confidence(status_rows, records, expected, issues):
    """Verify that SQLite preserved the original score even if ordinary phone use later failed."""
    fields = ("confidence_contract", "plan_confidence", "low_confidence")
    receipts = {
        (r["talkingdata_day"], r["hour"]): {k: r[k] for k in fields if k in r}
        for r in records if (r["module"], r["kind"]) == ("hourly_intention", "hourly_intention")
    }
    seen = set()
    for state in status_rows:
        for table in ("proto_app_entry_rollout_rows_json", "proto_app_entry_rollout_error_rows_json"):
            for row in state.get(table, []):
                key = row["talkingdata_day"], row["hour"]
                if key in expected:
                    if receipts.get(key) != {k: row[k] for k in fields if k in row}:
                        issues.append(f"{key}: stored confidence fields disagree with routing")
                    seen.add(key)
    if seen != expected:
        issues.append("stored resident hours are missing confidence evidence")


def check_stored_task_phone(status_rows, records, expected, issues):
    receipts = {}
    for row in records:
        key = row.get("talkingdata_day"), row.get("hour")
        if (
            key in expected
            and (row["module"], row["kind"]) == ("hourly_intention", "hourly_intention")
            and row.get("task_phone_resolution")
        ):
            receipts[key] = (row["status"] == "technical_failure", row["task_phone_resolution"])
    recovered = set()
    for state in status_rows:
        for name, failed in (
            ("proto_app_entry_rollout_rows_json", False),
            ("proto_app_entry_rollout_error_rows_json", True),
        ):
            for row in state.get(name, []):
                key = (row["talkingdata_day"], row["hour"])
                if key not in expected or (key not in receipts and not row.get("task_phone_resolution")):
                    continue
                expected_receipt = receipts.get(key)
                if expected_receipt != (failed, row.get("task_phone_resolution")):
                    issues.append(f"{key}: stored task disposition or activity disagrees with routing")
                recovered.add(key)
    if recovered != set(receipts):
        issues.append("separate activity receipt is missing from the stored resident hour")

def check_recall_cue_sources(states, records, issues):
    """Verify each claimed reminder-free memory cue against its original hour or service notice."""
    activity = {}
    for state in states:
        for row in state.get("proto_app_entry_rollout_rows_json", []):
            hour = (row["talkingdata_day"] - 1) * 24 + row["hour"]
            activity[hour] = {"choice": row["entry_status"].removeprefix("intention_"), "sim_hour": hour,
                              "app_context_counts": row["app_context_counts"]}
    routes = {(r["talkingdata_day"] - 1) * 24 + r["hour"]: r for r in records
              if (r["module"], r["kind"]) == ("hourly_intention", "hourly_intention")}
    published = {r["opportunity_id"]: r for r in records
                 if (r["module"], r["kind"]) == ("hourly_intention", "opportunity_published")}
    for hour, route in routes.items():
        previous = activity.get(hour - 1)
        if route.get("previous_activity") != previous:
            issues.append(f"{hour}: previous activity differs from the resident's saved phone record")
        offers = {o["opportunity_id"]: o for o in route["visible_opportunities"]}
        visible_cues = [cue for offer in offers.values() for cue in offer.get("recall_cues", [])]
        if visible_cues != route["goal_cues"]:
            issues.append(f"{hour}: displayed recall cues differ from observed cues")
        for cue in route["goal_cues"]:
            target = offers.get(cue["opportunity_id"], {})
            valid = target.get("status") == "no_reminder" and cue.get("sim_hour") == hour
            if cue.get("retry_after_unanswered") is True:
                # Each link must match the preceding observed cue exactly. Its first
                # appearance is independently checked against the source below.
                earlier = routes.get(hour - 1, {})
                source = {k: v for k, v in cue.items() if k != "retry_after_unanswered"}
                valid = (target.get("status") == "no_reminder"
                         and type(cue.get("sim_hour")) is int and cue["sim_hour"] < hour
                         and ((route.get("confidence_contract") == earlier.get("confidence_contract") == "annotate_v1")
                              or (route.get("pending_review_policy") == earlier.get("pending_review_policy") == "event_v1"))
                         and earlier.get("technical_failure") is True and earlier.get("executed_choice") is None
                         and any(item in (source, cue) for item in earlier.get("goal_cues", []))
                         and (cue["kind"] != "helper_became_available" or route.get("helper_available") is True))
            elif cue["kind"] == "new_related_offer":
                incoming = published.get(cue.get("source_opportunity_id"), {})
                valid = (valid and incoming.get("opportunity_id") != target.get("opportunity_id")
                         and incoming.get("task_family") == target.get("task_family")
                         and incoming.get("visible_from_sim_hour") == hour)
            elif cue["kind"] == "own_recent_channel_use":
                channel = target.get("required_channel")
                valid = (valid and previous and previous["choice"] in {"habitual_app", "leave_pending", "defer_goal",
                         "drop_goal", "recall_goal", "check_noticeboard"} and cue.get("activity_sim_hour") == hour - 1
                         and cue.get("channel") == channel and cue.get("openings", 0) > 0
                         and previous["app_context_counts"].get(channel) == cue["openings"])
            elif cue["kind"] == "helper_became_available":
                valid = (valid and routes.get(hour - 1, {}).get("helper_available") is False
                         and route.get("helper_available") is True)
            else:
                valid = False
            if not valid:
                issues.append(f"{hour}: recall cue lacks a matching source for this task")
