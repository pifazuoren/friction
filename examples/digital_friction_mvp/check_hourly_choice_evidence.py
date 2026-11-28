"""Verify the two resident choices introduced in the fourth App entry policy."""

import json

from proto.app_entry.wire import parse_compact_reply
from proto.app_entry import PHONE_USE_NEEDS_V5
from proto.app_entry.intention_contract import COMPACT_PLAN_V9, TASK_DISPOSITION_VERSION, has_actionable_target
from proto.app_entry.phone_policy import replay_activity_counts, resolve_phone_use
from proto.app_entry.needs import (
    DIGITAL_NEED_LABELS, HABIT_KEY, OBSERVED_HABIT_KEY, PHONE_RECOMMENDATIONS, PHONE_USE_OPTIONS,
    PHONE_USE_NEEDS_V1, PHONE_USE_NEEDS_VERSION, PHONE_USE_NEEDS_VERSIONS,
    sanitize_phone_needs, stated_phone_use_decision,
)
from proto.app_entry.rollout import phone_use_habit_fact
from proto.retry_review import (
    OPTIONAL_RETRY_REVIEW_VERSIONS, PERSISTENT_RETRY_REVIEW_VERSION, RETRY_REVIEW_VERSIONS,
    parse_review_time, persistent_review_context, retry_review_dialog,
)


def request_payload(request):
    content = next(m["content"] for m in request["messages"] if m["role"] == "user")
    return json.loads(content[content.index("{"):])


def exchanges(rows, module, route):
    """Require one ordered transport reply per call, sharing the resident tick and query."""
    events = [r for r in rows if r["module"] == module and r["kind"] in {"request", "response", "error", "parse"}]
    calls = [r for r in events if r["kind"] == "request"]
    if not calls:
        if events:
            raise ValueError(f"{module} response without request")
        return []
    ids = [r.get("call_id") for r in calls]
    if (not all(ids) or len(set(ids)) != len(ids) or not calls[0].get("query_id")
            or any(r.get("query_id") != calls[0]["query_id"] or r.get("call_id") not in ids
                   or r.get("tick_id") != route.get("tick_id") for r in events)):
        raise ValueError(f"unlinked {module} request or response")
    replies = []
    ordered = []
    for call in calls:
        linked = [r for r in events if r["call_id"] == call["call_id"]]
        kinds = [r["kind"] for r in linked]
        if (kinds not in (["request", "response", "parse"], ["request", "error"])
                or any(r.get("phase") != call["phase"] for r in linked)):
            raise ValueError(f"incomplete {module} call evidence")
        ordered.extend(linked)
        replies.append((call, linked[1], linked[2] if len(linked) == 3 else None))
    if ordered != events:
        raise ValueError(f"overlapping {module} responses")
    return replies


def projected_goal(route):
    before = route.get("goal_state_before")
    if before and route.get("pending_review_policy") == "event_v1" and before["opportunity_id"] in route["suppressed_pending_ids"]:
        return None
    return before


def route_is_free(route):
    before = projected_goal(route)
    now = (route["talkingdata_day"] - 1) * 24 + route["hour"]
    if route.get("goal_continuity") == "persistent":
        observation = {"goal_continuity": "persistent", "monotonic_sim_hour": now,
                       "available_opportunities": route["visible_opportunities"],
                       "current_intention": before, "goal_review_due": route["goal_review_due"]}
        return not has_actionable_target(observation)
    return (before["status"] == "deferred" and now < before["next_review_at_sim_hour"]
            if before else not route["opportunity_ids"])


def check_phone_choice(rows, route, plan, *, expected_version=None, replay_habit=None,
                       paired_environment_seed=None, evidence_mode=None):
    # A queued opportunity is not actionable while the current goal awaits its appointment.
    before = projected_goal(route)
    now = (route["talkingdata_day"] - 1) * 24 + route["hour"]
    free = route_is_free(route)
    calls = exchanges(rows, "app_needs", route)
    if not calls:
        raise ValueError("missing actual Needs request")
    first = request_payload(calls[0][0])
    needs_version = first.get("schema_version")
    resolutions = [r for r in rows if (r["module"], r["kind"]) == ("app_needs", "phone_use_resolution")]
    if resolutions and needs_version != PHONE_USE_NEEDS_V5:
        raise ValueError("unexpected phone-use resolution outside a V5 free hour")
    if free != (needs_version in PHONE_USE_NEEDS_VERSIONS):
        raise ValueError("phone choice scope disagrees with the resident's available goal")
    body = request_payload(plan) if plan is not None else None
    marks = [r for r in rows if (r["module"], r["kind"]) == ("hourly_evidence", "sources")]
    if marks or evidence_mode == "full":
        if (len(marks) != 1 or marks[0].get("mode") != "full" or marks[0].get("tick_id") != route.get("tick_id")
                or evidence_mode not in (None, "full") or rows.index(marks[0]) >= rows.index(calls[0][0])):
            raise ValueError("missing or inconsistent hourly evidence format")
        observations = [request_payload(request)["inputs"] for request, _, _ in calls]
        if body is not None:
            observations.append(body["inputs"])
        if any(obs.get("evidence_sources") != marks[0]["sources"]
               or obs.get("latest_reflection") != marks[0]["reflection"] for obs in observations):
            raise ValueError("actual hourly message differs from the recorded evidence sources")
    if body and body.get("schema_version") not in (COMPACT_PLAN_V9, TASK_DISPOSITION_VERSION):
        raise ValueError("unexpected wire version in fourth-policy Plan")
    if not free:
        if body and any(body["digital_needs"].get(k) is not None for k in ("phone_use_decision", "phone_use_resolution")):
            raise ValueError("task Plan was constrained by an unscheduled phone choice")
        return None, None

    inputs = first["inputs"]
    if expected_version is not None and needs_version != expected_version:
        raise ValueError("free-hour Needs version differs from the run configuration")
    if needs_version in (PHONE_USE_NEEDS_VERSION, PHONE_USE_NEEDS_V5):
        habit = inputs["day1_3_habit"]
        if not isinstance(habit.get("device_history_fact"), str) or not habit["device_history_fact"]:
            raise ValueError("missing same-hour device history fact")
        if replay_habit is not None:
            hour = route["hour"]
            activity = replay_habit["active_by_hour"].get(str(hour), {})
            counts = replay_habit["context_by_hour"].get(str(hour), {})
            if (habit["same_hour_active"] != activity or habit["replay_days"] != replay_habit["replay_days"]
                    or habit["device_history_fact"] != phone_use_habit_fact(hour, activity, counts)):
                raise ValueError("same-hour device history differs from the replay handoff")
    context = {"task_opportunity": "none_actionable"}
    if before:
        review = before["next_review_at_sim_hour"]
        context.update(next_review_at_sim_hour=review, hours_until_review=review - now)
    accepts_observed_alias = needs_version != PHONE_USE_NEEDS_V1
    keys = {"schema_version", "inputs"}
    allow_follow_habit = (needs_version == PHONE_USE_NEEDS_V5
                          and replay_activity_counts(inputs["day1_3_habit"].get("same_hour_active")) is not None)
    if needs_version == PHONE_USE_NEEDS_V5:
        keys.add("recommendation_options")
        if first.get("recommendation_options") != list(PHONE_RECOMMENDATIONS if allow_follow_habit else PHONE_USE_OPTIONS):
            raise ValueError("phone-use recommendations differ from the available same-hour history")
    if accepts_observed_alias:
        keys.add("pressure_keys")
        if first.get("pressure_keys") != list(DIGITAL_NEED_LABELS):
            raise ValueError("phone choice lacks the canonical pressure field names")
    if (set(first) != keys or set(inputs) & {"actions", "channels", "targets"}
            or inputs.get("phone_use_context") != context
            or inputs.get("talkingdata_day") != route["talkingdata_day"] or inputs.get("hour") != route["hour"]
            or [c["phase"] for c, _, _ in calls] not in (["initial"], ["initial", "repair"])):
        raise ValueError("invalid free-hour Needs request")
    accepted_needs = None
    choice = locked = None
    normalization = None
    for index, (call, reply, parsed) in enumerate(calls):
        if index and request_payload(call) != first:
            raise ValueError("phone-choice repair changed the resident observation")
        if parsed is None:
            if index + 1 != len(calls):
                raise ValueError("unexpected repair after a phone-choice transport error")
            continue
        raw = reply.get("raw", "")
        stated = stated_phone_use_decision(raw, allow_follow_habit=allow_follow_habit)
        if index == 0:
            locked = stated
        payload = parse_compact_reply(raw)
        decoded, _ = sanitize_phone_needs(payload, needs_version, allow_follow_habit=allow_follow_habit)
        if decoded and locked not in (None, decoded["phone_use_decision"]):
            decoded = None
        if decoded is None:
            if parsed["status"] in ("ok", "ok_repaired") or parsed.get("parsed") is not None:
                raise ValueError("invalid phone preference accepted as a decision")
            continue
        if (parsed.get("parsed") != decoded or parsed["status"] != ("ok_repaired" if index else "ok")
                or index + 1 != len(calls)):
            raise ValueError("accepted phone choice differs from the raw Needs reply")
        if accepts_observed_alias and OBSERVED_HABIT_KEY in payload["need_pressures"]:
            normalization = (call["phase"], rows.index(reply), rows.index(parsed))
        accepted_needs = decoded
        choice = decoded["phone_use_decision"]

    markers = [r for r in rows if (r["module"], r["kind"]) == ("app_needs", "pressure_key_normalized")]
    if len(markers) != int(normalization is not None):
        raise ValueError("phone choice lacks matching evidence of pressure key normalization")
    if normalization:
        phase, start, end = normalization
        marker, = markers
        if (marker.get("tick_id") != route.get("tick_id") or marker.get("phase") != phase
                or not start < rows.index(marker) < end or marker.get("from_key") != OBSERVED_HABIT_KEY
                or marker.get("to_key") != HABIT_KEY):
            raise ValueError("pressure key normalization differs from the actual reply")

    unavailable = [r for r in rows if (r["module"], r["kind"]) == ("app_plan", "channel_unavailable")]
    resolution = None
    if needs_version == PHONE_USE_NEEDS_V5:
        if len(resolutions) != int(choice is not None):
            raise ValueError("phone-use resolution count differs from the number of accepted Needs decisions")
        if resolutions:
            marker, = resolutions
            resolution = resolve_phone_use(
                same_hour_active=inputs["day1_3_habit"]["same_hour_active"], recommendation=choice,
                agent_id=route["agent_id"], talkingdata_day=route["talkingdata_day"], hour=route["hour"],
                paired_environment_seed=paired_environment_seed,
            )
            following = plan or next(iter(unavailable), route)
            if (marker.get("resolution") != resolution
                    or any(marker.get(key) != route[key] for key in ("tick_id", "agent_id", "talkingdata_day", "hour"))
                    or not rows.index(calls[-1][2]) < rows.index(marker) < rows.index(following)):
                raise ValueError("phone-use resolution differs from replay history, model reply, clock or seed")
            choice = resolution["final_choice"]
            accepted_needs = {**accepted_needs, "phone_use_decision": choice}
    if body is None:
        if choice == "use_phone" and len(unavailable) == 1:
            marker = unavailable[0]
            if (marker.get("phone_use_decision") == choice and marker.get("candidate_app_contexts") == {}
                    and marker["status"] == route["status"] == "technical_failure"):
                return "use_phone_channel_unavailable", resolution
        if choice is None and not unavailable and route["status"] == "technical_failure":
            return "unmeasured", None
        raise ValueError("phone choice lacks its downstream Plan or channel-failure receipt")

    if (not accepted_needs or unavailable
            or any(k not in body["digital_needs"] or body["digital_needs"][k] != accepted_needs[k]
                   for k in ("phone_use_decision", "intensity_hint", "active_intent", "need_pressures"))
            or rows.index(calls[-1][2]) >= rows.index(plan)):
        raise ValueError("Plan did not receive the preceding accepted phone choice")
    if resolution is not None:
        private_fields = ("phone_use_resolution", "seed", "sample_u", "odds_multiplier",
                          "prior_use_probability", "use_probability", "llm_recommendation")
        plan_wire = json.dumps(body, separators=(",", ":"))
        if any(f'"{field}":' in plan_wire for field in private_fields):
            raise ValueError("Plan prompt exposed internal phone-use resolution fields")
    plan_inputs = body["inputs"]
    if (inputs["day1_3_habit"].get("same_hour_active") != plan_inputs["day1_3_habit"].get("same_hour_active")
            or inputs["recent_simulated_bundles"] != plan_inputs["recent_simulated_bundles"]):
        raise ValueError("phone choice and Plan received different observed or simulated activity histories")
    channels = body["channels"]
    permitted = [f"habitual_app@open:{ch}" for ch in sorted(channels)] if choice == "use_phone" else ["no_app"]
    if ((choice == "leave_phone" and channels) or not permitted or body["actions"] != permitted
            or body["targets"] or body["defer_options"]):
        raise ValueError("free-hour Plan menu can override the resident phone choice")
    action = {"leave_phone": "no_app", "use_phone": "habitual_app"}[choice]
    if route["status"] == "accepted" and route.get("executed_choice") != action:
        raise ValueError("execution differs from the resident phone choice")
    return choice, resolution


def _slot(stamp):
    if not isinstance(stamp, dict) or type(stamp.get("day")) is not int or type(stamp.get("hour")) is not int:
        raise ValueError("invalid retry date or time")
    if stamp["day"] < 1 or not 0 <= stamp["hour"] < 24:
        raise ValueError("retry date or time outside the simulation clock")
    return (stamp["day"] - 1) * 24 + stamp["hour"]


def check_retry_review(rows, route, goal_outcomes, attempts, observation):
    calls = exchanges(rows, "retry_review", route)
    if not attempts:
        if calls or any(r.get("retry_review") for r in goal_outcomes):
            raise ValueError("retry review without a settled task")
        return None
    if len(goal_outcomes) != 1 or len(attempts) != 1 or observation is None:
        raise ValueError("missing settled goal or Plan for retry review")
    outcome, attempt = goal_outcomes[0], attempts[0]
    record = outcome.get("retry_review")
    version = route.get("retry_review_version")
    if (version not in RETRY_REVIEW_VERSIONS or not isinstance(record, dict) or record.get("version") != version
            or record != attempt.get("retry_review")):
        raise ValueError("retry review differs between goal outcome and SQLite")
    before = route["goal_state_after"]
    after = outcome["goal_state_after"]
    operated = attempt["outcome_type"] != "avoid_without_attempt"
    if (after["operation_attempt_count"] != before["operation_attempt_count"] + int(operated)
            or outcome.get("operation_started") is not operated
            or after["decision_index"] != before["decision_index"]
            or after["last_episode_ids"] != before["last_episode_ids"] + [attempt["episode_id"]]):
        raise ValueError("retry goal counters or episodes disagree with the settled operation")
    now = observation["monotonic_sim_hour"]
    latest = now + observation["max_defer_hours"]
    deadline = before["known_deadline_sim_hour"]
    if deadline is not None:
        latest = min(latest, deadline)
    success = attempt["outcome_type"] in {"success_self", "success_with_help"}
    choice = None
    if success or latest <= now:
        if calls:
            raise ValueError("retry request after success or outside the available window")
        status = "not_needed" if success else "no_future_hour"
    elif not calls:
        status = "missing_llm"
    else:
        if len(calls) != 1 or calls[0][0]["phase"] != "initial":
            raise ValueError("unexpected retry review request count")
        call, reply, parsed = calls[0]
        body = request_payload(call)
        if version in OPTIONAL_RETRY_REVIEW_VERSIONS and call["messages"] != retry_review_dialog(body, version=version):
            raise ValueError("optional retry prompt differs from the registered choice menu")
        if version == PERSISTENT_RETRY_REVIEW_VERSION:
            prior = next((o for o in observation["available_opportunities"] if o.get("goal_id") == before["goal_id"]),
                         observation.get("current_intention"))
            observed = persistent_review_context(before, attempt, prior, now)
            if any(key not in body or body[key] != value for key, value in observed.items()):
                raise ValueError("persistent retry context disagrees with the actual appointment or observed outcome")
        task = body["task"]
        facts = body["outcome"]
        if (rows.index(reply if parsed is None else parsed) >= rows.index(outcome)
                or body.get("schema_version") != version
                or (_slot(body["now"]), _slot(body["earliest"]), _slot(body["latest"])) != (now, now + 1, latest)
                or task.get("goal_id") != before["goal_id"] or task.get("task_id") != attempt["task_id"]
                or task.get("known_deadline_sim_hour") != deadline
                or task.get("description") != before["visible_description"]
                or task.get("decision_count") != before["decision_index"]
                or task.get("operation_count") != after["operation_attempt_count"]
                or any(facts.get(k) != attempt[k] for k in ("episode_id", "outcome_type", "strategy_type", "help_used"))
                or facts.get("operation_started") != outcome.get("operation_started")):
            raise ValueError("retry prompt does not describe the settled task and review window")
        if parsed is None:
            status = "request_error"
        else:
            decision = parse_review_time(reply.get("raw"), now + 1, latest, version=version)
            if decision is None:
                if parsed.get("parsed") is not None or parsed["status"] != "invalid_response":
                    raise ValueError("invalid retry time accepted as a decision")
                status = "invalid_response"
            else:
                raw, choice = decision
                if parsed.get("parsed") != raw or parsed["status"] != "ok":
                    raise ValueError("accepted retry time differs from model reply")
                status = "scheduled" if choice is not None else (
                    "dropped" if raw.get("reminder") == "drop" else "no_reminder"
                )
                if version == PERSISTENT_RETRY_REVIEW_VERSION and status == "scheduled":
                    if record.get("next_step") != raw["next_step"].strip() or after.get("review_next_step") != record.get("next_step"):
                        raise ValueError("the appointment lost the resident's intended next step")
    final_status = {"not_needed": "completed", "scheduled": "deferred", "no_reminder": "no_reminder", "dropped": "dropped"}.get(
        status, "needs_review"
    )
    if (record.get("status") != status or "next_review_at_sim_hour" not in record
            or record["next_review_at_sim_hour"] != choice or after["status"] != final_status
            or after["next_review_at_sim_hour"] != choice or after["goal_id"] != before["goal_id"]):
        raise ValueError("saved goal or retry review differs from the resident decision")
    return status


def check_task_phone_stage(rows, route, plan, *, replay_habit, policy, top_k=None):
    """Verify a task disposition independently from its subsequent ordinary phone activity."""
    first = request_payload(plan) if plan is not None else {}
    separate = first.get("schema_version") == TASK_DISPOSITION_VERSION
    markers = [r for r in rows if (r["module"], r["kind"]) == ("task_phone", "resolution")]
    activity_calls = exchanges(rows, "task_phone_activity", route)
    resolution = route.get("task_phone_resolution")
    if not separate:
        if markers or activity_calls or resolution is not None:
            raise ValueError("ordinary activity evaluated without its first-stage task menu")
        if policy == "separate" and plan is not None:
            if not route_is_free(route):
                raise ValueError("actionable task bypassed the separate task decision")
        return None
    if policy != "separate":
        raise ValueError("run configuration does not authorize the separate task decision")
    permitted = first["actions"]
    if not permitted or any(a == "no_app" or a.startswith("habitual_app") for a in permitted):
        raise ValueError("task decision offered ordinary App actions")
    intent = route.get("accepted_choice")
    if intent is None:
        if resolution is not None or activity_calls or markers or route["status"] != "technical_failure":
            raise ValueError("secondary phone activity without a valid task disposition")
        return None
    if len(markers) != 1 or not isinstance(resolution, dict) or markers[0].get("resolution") != resolution:
        raise ValueError("missing or inconsistent separate ordinary activity receipt")
    marker = markers[0]
    parsed_plan = [
        r
        for r in rows
        if (r["module"], r["kind"]) == ("app_plan", "parse") and r.get("status") in ("ok", "ok_repaired")
    ]
    if (
        len(parsed_plan) != 1
        or rows.index(parsed_plan[0]) >= rows.index(marker)
        or rows.index(marker) >= rows.index(route)
        or any(marker.get(k) != route.get(k) for k in ("agent_id", "tick_id", "hour", "talkingdata_day"))
    ):
        raise ValueError("secondary activity receipt is not linked to the resident task decision")
    action = intent["kind"]
    if resolution.get("task_intent") != intent or resolution.get("policy") != "separate":
        raise ValueError("secondary phone activity changed the task disposition")
    if (
        len(activity_calls) != resolution["actual_requests"]
        or sum(c["phase"] == "repair" for c, _, _ in activity_calls) != resolution["repair_requests"]
    ):
        raise ValueError("secondary activity request count disagrees with wire events")
    if action in ("engage_goal", "continue_goal"):
        if (
            activity_calls
            or resolution["status"] != "task_handled"
            or resolution["source"] != "task_action"
            or resolution.get("app_context_counts") != parsed_plan[0]["parsed"].get("app_context_counts")
            or resolution.get("phone_choice") != "use_phone"
            or route["status"] != "accepted"
        ):
            raise ValueError("ordinary phone policy ran during task handling")
        return resolution
    if action not in ("leave_pending", "drop_goal", "defer_goal", "recall_goal", "check_noticeboard"):
        raise ValueError("Unexpected independent task disposition")
    history = first["inputs"]["day1_3_habit"].get("same_hour_active")
    if replay_habit is not None and history != replay_habit["active_by_hour"].get(str(route["hour"]), {}):
        raise ValueError("secondary activity used a different device habit")
    counts = replay_activity_counts(history)
    expected_counts = counts or (None, None)
    if (resolution.get("seen"), resolution.get("active_days")) != expected_counts:
        raise ValueError("secondary activity count differs from observed first-three-day activity")
    has_majority = counts is not None and 2 * counts[1] != counts[0]
    if resolution["source"] != ("same_hour_majority" if has_majority else "llm_without_majority"):
        raise ValueError("ordinary phone policy used an unexplained activity source")
    majority_idle = has_majority and 2 * counts[1] < counts[0]
    if majority_idle:
        if (
            activity_calls
            or resolution["phone_choice"] != "leave_phone"
            or resolution["status"] != "ordinary_idle"
            or resolution["app_context_counts"] != {}
        ):
            raise ValueError("ordinary activity differs from the known idle majority")
        return resolution
    from proto.app_entry.candidate import build_rollout_app_context_candidates

    channels = resolution.get("candidate_channels")
    if not isinstance(channels, list):
        raise ValueError("secondary decision omitted the available App categories")
    if top_k is not None and replay_habit is not None:
        expected = sorted(
            build_rollout_app_context_candidates(
                habit_memory=replay_habit,
                hour=route["hour"],
                top_k=top_k,
                allow_empty=True,
                actionable_only=True,
            )
        )
        if channels != expected:
            raise ValueError("secondary candidate channels differ from device history")
    return check_secondary_reply(
        rows, route, resolution, activity_calls, parsed_plan[0], marker, has_majority
    )


def check_secondary_reply(rows, route, receipt, calls, parsed_plan, marker, has_majority):
    from proto.app_entry.task_phone import _phone_observation, decode_ordinary_activity

    allowed_channels = receipt["candidate_channels"]
    expected_actions = ["open:" + c for c in allowed_channels]
    if not has_majority:
        expected_actions.append("leave_phone")
        if not allowed_channels:
            expected_actions.append("use_phone")
    if len(calls) != int(bool(expected_actions)):
        raise ValueError("wrong number of phone decisions after the same disposition")
    channels = None
    if calls:
        call, response, parsed = calls[0]
        if call["phase"] != "initial" or not (
            rows.index(parsed_plan) < rows.index(call) < rows.index(parsed or response) < rows.index(marker)
        ):
            raise ValueError("secondary phone decision happened outside its stage")
        body = request_payload(call)
        (source_needs,) = [
            r for r in rows if (r["module"], r["kind"], r.get("phase")) == ("app_needs", "request", "initial")
        ]
        needs_obs = request_payload(source_needs)["inputs"]
        expected_observation = _phone_observation(needs_obs, allowed_channels)
        if (
            body.get("schema_version") != "ordinary_activity_after_task_v1"
            or body["channels"] != allowed_channels
            or body["actions"] != expected_actions
            or body["observation"] != expected_observation
            or body["exposure_cap"] != needs_obs["day1_3_habit"]["intensity_profile"]["active_exposure_cap"]
        ):
            raise ValueError(
                "ordinary activity menu or observation disagrees with the device habit and current hour"
            )
        if parsed is not None:
            try:
                channels = decode_ordinary_activity(parse_compact_reply(response["raw"]), body)
            except (ValueError, TypeError, KeyError):
                channels = None
            accepted = parsed["status"] in ("ok", "ok_repaired")
            if (
                accepted != (channels is not None)
                or accepted
                and parsed.get("parsed") != parse_compact_reply(response["raw"])
            ):
                raise ValueError("secondary activity parser contradicts raw wire response")
    if receipt["status"] == "technical_failure":
        if (
            channels is not None
            or receipt.get("app_context_counts") != {}
            or route["status"] != "technical_failure"
            or receipt.get("phone_choice") != ("use_phone" if has_majority else None)
        ):
            raise ValueError("valid secondary activity recorded as failed")
        return receipt
    if channels is None or receipt["app_context_counts"] != channels:
        raise ValueError("ordinary App counts do not match the secondary model reply")
    leave = not channels
    if (
        receipt["status"] != ("ordinary_idle" if leave else "ordinary_active")
        or receipt["phone_choice"] != ("leave_phone" if leave else "use_phone")
        or route["status"] != "accepted"
    ):
        raise ValueError("ordinary App outcome or route status disagrees with independent phone decision")
    return receipt
