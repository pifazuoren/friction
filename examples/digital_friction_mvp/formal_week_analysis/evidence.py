"""Read actual requests, native decisions, ledger records and branch snapshots."""

import json

from check_hourly_intention_run import check_plan_calls
from check_social_memory_run import request_packet
from proto.paired_random import PairedRandomProvider
from proto.world_checkpoint import _file_digest
from run_login_value_pairs import fingerprint
from score_clinic_delay_week import ADMISSIONS, STAGES, single
from score_clinic_formation_worlds import model_judgment, references

SUCCESS = {"success_self", "success_with_help"}
FAILURE = {"failure_after_attempt", "failure_even_with_help"}
COUNTS = (
    "opportunities",
    "entered",
    "operation_started",
    "independent_start",
    "help_sent",
    "help_delivered",
    "assisted_start",
    "left_pending",
    "scheduled_defer",
    "explicit_drop",
    "retry_scheduled",
    "retry_dropped",
    "lower_avoid",
    "midway_exit",
    "success",
    "failure",
)
PSYCH = ("helplessness_score", "trust_in_apps", "avoidance_tendency")


def ensure(condition, message):
    if not condition:
        raise ValueError(message)


def append_snapshots(tables, path, seed, arm, day, phase, ids):
    rows = json.loads(path.read_bytes())
    source_hash = _file_digest(path)
    ensure(len(rows) == len(ids) and {r["agent_id"] for r in rows} == set(ids), f"Wrong population in {path}")
    for row in rows:
        key = dict(seed=seed, arm=arm, person=ids[row["agent_id"]], day=day, phase=phase)
        ensure(all(type(row.get(k)) in (int, float) for k in PSYCH), "Missing psychological observation")
        domain = row["task_domain_memory"]
        ensure(
            domain and all("task_self_efficacy" in d for d in domain.values()), "Incomplete domain snapshot"
        )
        appraisal = row.get("proto_task_appraisal") or {}
        plan_control = row.get("last_plan_control") or {}
        values = {k: row[k] for k in PSYCH}
        values.update(
            digital_emotion_state=row.get("digital_emotion_state"),
            latest_appraisal_felt_control=appraisal.get("felt_control"),
            latest_appraisal_task_id=appraisal.get("task_id"),
            latest_plan_perceived_control=plan_control.get("perceived_control"),
            latest_plan_day=plan_control.get("talkingdata_day"),
            latest_plan_hour=plan_control.get("hour"),
            helpless_control_loss=row.get("helpless_control_loss"),
            mean_domain_efficacy=sum(d["task_self_efficacy"] for d in domain.values()) / len(domain),
        )
        tables["psychology"].append({**key, **values})
        for family, state in domain.items():
            tables["domain_efficacy"].append(
                dict(**key, task_family=family, task_self_efficacy=state["task_self_efficacy"])
            )
        tables["snapshot_index"].append(dict(**key, native_snapshot=str(path), file_sha256=source_hash))


def request_reads(events, prior, key, tables):
    """Join episode facts in transmitted initial user messages to earlier settlements for this person."""
    for e in events:
        if e["kind"] != "request" or e.get("phase") != "initial" or e["module"] not in STAGES:
            continue
        known = references(request_packet(e), prior)
        prev = [i for i in known if prior[i]["day"] == key["day"] - 1]
        eligible = sum(r["day"] == key["day"] - 1 for r in prior.values())
        tables["memory_reads"].append(
            dict(
                **key,
                module=e["module"],
                call_id=e["call_id"],
                request_messages_sha256=fingerprint(e["messages"]),
                prior_day_settled_episodes=eligible,
                previous_day_matches=len(prev),
                previous_day_episode_ids=prev,
                earlier_known_episode_ids=known,
                task_id=e.get("task_id"),
                wire_source=e.get("verified_wire_source"),
            )
        )


def read_hour(events, key, target, prior, tables, *, replay=False, seen_replay_tasks=None):
    route = single(events, "hourly_intention", "hourly_intention")
    decisions = [e for e in events if (e["module"], e["kind"]) == ("task", "decision")]
    ensure(len(decisions) <= 1, "Two task decisions in one person-hour")
    decision = decisions[0] if decisions else {}
    choice = (route.get("accepted_choice") or {}).get("kind")
    if replay:
        ensure(not route, "Prefix unexpectedly contains a generated hourly plan")
    else:
        ensure(route and route["status"] in ("accepted", "technical_failure"), "Missing hourly route")
        check_plan_calls(events, route)
    # Check the pre-decision view before inserting this hour's settlement in the history.
    request_reads(events, prior, key, tables)
    task_id = (
        decision.get("task_id")
        or route.get("task_id")
        or next((e["task_id"] for e in events if e["module"] == "task_appraisal" and e.get("task_id")), None)
    )
    completed = decision.get("status") == "completed"
    entered = bool(task_id) if replay else choice in ADMISSIONS
    settled = single(events, "hourly_intention", "goal_outcome")
    if not replay:
        ensure(
            not decision or (entered and route.get("task_id") == task_id),
            "Task lacks a matching accepted route",
        )
        if completed:
            ensure(
                settled.get("episode_id") == decision["episode_id"]
                and settled.get("outcome_type") == decision["outcome"]
                and settled.get("strategy_type") == decision["action"],
                "Settlement mismatch",
            )
    outcome = decision.get("outcome")
    if completed:
        ensure(
            outcome in SUCCESS | FAILURE | {"avoid_without_attempt", "abandon_midway"}, "Unknown task outcome"
        )
    started = completed and outcome != "avoid_without_attempt"
    if completed and not replay:
        ensure(settled.get("operation_started") is started, "Operation and settlement mismatch")
    helper_calls = [
        e for e in events if (e["module"], e["kind"], e.get("phase")) == ("helper", "request", "initial")
    ]
    delivered = decision.get("support_delivery_status") == "delivered"
    if delivered:
        ensure(
            helper_calls
            and decision.get("support_request_id")
            and any(
                e["module"] == "helper" and e["kind"] == "parse" and (e.get("parsed") or {}).get("responded")
                for e in events
            ),
            "Delivered help lacks an actual helper response",
        )
    review = decision.get("retry_review") or {}
    offers = (target.get("goal_state") or {}).get("opportunities", {})
    step = (key["day"] - 1) * 24 + key["hour"]
    new_offers = [v for v in offers.values() if v.get("offered_at_sim_hour") == step]
    opportunities = len(new_offers)
    if replay:
        prior_tasks = (
            seen_replay_tasks if seen_replay_tasks is not None else {e["task_id"] for e in prior.values()}
        )
        opportunities = int(bool(task_id) and task_id not in prior_tasks)
        if task_id:
            prior_tasks.add(task_id)
    counts = dict(
        opportunities=opportunities,
        entered=entered,
        operation_started=started,
        independent_start=started and decision["action"] == "attempt_self",
        help_sent=bool(helper_calls),
        help_delivered=delivered,
        assisted_start=started and delivered and decision.get("help_used") is True,
        left_pending=choice == "leave_pending",
        scheduled_defer=choice == "defer_goal",
        explicit_drop=choice == "drop_goal",
        retry_scheduled=review.get("status") == "scheduled",
        retry_dropped=review.get("status") == "dropped",
        lower_avoid=outcome == "avoid_without_attempt",
        midway_exit=outcome == "abandon_midway",
        success=outcome in SUCCESS,
        failure=outcome in FAILURE,
    )
    plan_status = "not_applicable_replay" if replay else route["status"]
    tech_task = decision.get("status") == "technical_failure"
    complete = (not entered or completed) and (replay or bool(choice))
    technical = plan_status == "technical_failure" or tech_task or (entered and not completed)
    base = dict(
        **key,
        plan_status=plan_status,
        task_record_complete=complete,
        technical_hour=technical,
        task_choice_known=None if replay else bool(choice),
        settlement_known=completed if entered else None,
        choice=choice,
        task_id=task_id,
        **{k: int(v) for k, v in counts.items()},
    )
    # A valid upper-level disposition survives an ordinary phone-stage failure.
    if not replay:
        good, bad = target["rollout_history"], target["rollout_errors"]
        ensure(
            len(good) + len(bad) <= 1 and bool(good) == (plan_status == "accepted"),
            "Native phone export disagrees with the hourly route",
        )
        activity = next(iter(good or bad), {})
        if activity:
            ensure(
                (activity["talkingdata_day"], activity["hour"]) == (key["day"], key["hour"])
                and not activity.get("uses_validation_data"),
                "Wrong rollout clock or held-out contamination",
            )
        if good:
            ensure(
                activity["active_event_app_exposures"] == sum(activity["app_context_counts"].values()),
                "App exposure/category counts do not add up",
            )
        base.update(
            simulated_exposures=activity.get("active_event_app_exposures") if good else None,
            simulated_context=activity.get("primary_context") if good else None,
            simulated_context_counts=activity.get("app_context_counts") if good else None,
        )
    tables["hours"].append(base)
    if not (
        entered
        or decision
        or new_offers
        or choice in ("leave_pending", "defer_goal", "drop_goal", "recall_goal")
    ):
        return
    samples = {}
    for e in events:
        if e["kind"] == "sample" and e["module"] in ("strategy", "outcome"):
            module = e["module"]
            ensure(module not in samples, "Duplicate draw")
            if not replay:
                ensure(
                    e["environment_pair_seed"] == key["seed"]
                    and e["draw"]
                    == PairedRandomProvider(key["seed"])
                    .rng(e["paired_profile_id"], e["opportunity_id"], e["decision_index"], module)
                    .random(),
                    "Actual draw differs from the paired environment stream",
                )
            samples[module] = e
    score = model_judgment(events, task_id, "strategy") if task_id else {}
    appraisal = model_judgment(events, task_id, "task_appraisal") if task_id else {}
    native = target.get("attempts", [])
    settlement = {}
    if native:
        ensure(completed and len(native) == 1, "Native attempt without exactly one completed task")
        actual = native[0]
        payload = json.loads(actual["payload_json"])
        ensure(
            (actual["task_id"], actual["outcome_type"], actual["strategy_type"], payload["episode_id"])
            == (task_id, outcome, decision["action"], decision["episode_id"]),
            "Detailed native settlement differs from trace",
        )
        settlement = {
            k: actual.get(k)
            for k in (
                "helplessness_before",
                "helplessness_after",
                "event_level_uncontrollability",
                "support_quality",
                "rule_event_level_uncontrollability",
            )
        }
        settlement["native_payload_sha256"] = fingerprint(payload)
    calls = [
        (e["module"], e.get("phase"), e["call_id"], fingerprint(e["messages"]))
        for e in events
        if e["kind"] == "request"
    ]
    eid = decision.get("episode_id")
    if completed:
        ensure(eid and eid not in prior, "Missing or duplicated settled episode")
        prior[eid] = dict(
            day=key["day"],
            hour=key["hour"],
            outcome=outcome,
            task_id=task_id,
            strategy_type=decision["action"],
            requested_strategy_type=decision.get("requested_strategy_type"),
            support_style=decision.get("support_style"),
            support_delivery_status=decision.get("support_delivery_status"),
        )
    strategy, draw = samples.get("strategy", {}), samples.get("outcome", {})
    need = next(
        (
            e["parsed"]
            for e in reversed(events)
            if e["module"] == "app_needs" and e["kind"] == "parse" and e.get("parsed")
        ),
        {},
    )
    plan = route.get("accepted_choice") or {}
    tables["decision_chain"].append(
        dict(
            **key,
            task_id=task_id,
            opportunity_id=decision.get("opportunity_id", route.get("opportunity_id")),
            newly_offered=[v["opportunity_id"] for v in new_offers],
            needs={k: need.get(k) for k in ("need_pressures", "dominant_need", "confidence") if k in need},
            plan_choice={
                k: plan.get(k)
                for k in ("kind", "goal_id", "opportunity_id", "next_review_at_sim_hour")
                if k in plan
            },
            plan_status=plan_status,
            entered=entered,
            appraisal=appraisal,
            raw_llm_scores=score,
            rule_probabilities=decision.get("rule_weights"),
            llm_probabilities=decision.get("llm_weights"),
            strategy_source=decision.get("strategy_source"),
            final_probabilities=strategy.get("final_weights"),
            strategy_draw=strategy.get("draw"),
            sampled_strategy=strategy.get("action"),
            actual_action=decision.get("action"),
            help_sent=bool(helper_calls),
            help_delivered=delivered,
            help_used=decision.get("help_used"),
            support_request_id=decision.get("support_request_id"),
            requested_support_style=decision.get("requested_support_style"),
            actual_support_style=decision.get("support_style"),
            support_delivery_status=decision.get("support_delivery_status"),
            operation_started=started if completed else None,
            outcome=outcome,
            outcome_probabilities=draw.get("distribution")
            or (
                json.loads(decision["final_outcome_distribution"])
                if isinstance(decision.get("final_outcome_distribution"), str)
                else decision.get("final_outcome_distribution")
            ),
            success_probability=decision.get("success_probability"),
            outcome_draw=draw.get("draw"),
            episode_id=eid,
            helplessness_delta=decision.get("helplessness_delta"),
            retry_review={k: review.get(k) for k in ("status", "next_review_at_sim_hour") if k in review},
            linked_requests=calls,
            task_status=decision.get("status"),
            **settlement,
        )
    )


def first_contact(rows, day, complete_window):
    """First visible actionable disposition. Bound uncertainties from earlier missing candidate hours."""
    release = rows[0]
    first_visible = next((r for r in rows if r["visible"] is True), None)
    earlier_visible_unknown = bool(
        first_visible and any(r["visible"] is None for r in rows[: rows.index(first_visible)])
    )
    contact = next((r for r in rows if r["visible"] and r["actionable"]), None)
    earlier = rows if contact is None else rows[: rows.index(contact)]
    unknown_earlier = any(r["visible"] is None or r["actionable"] is None for r in earlier)
    if contact is None:
        status = "unobserved" if unknown_earlier or not complete_window else "no_actionable_exposure"
    elif unknown_earlier:
        status = "earlier_exposure_unverified"
    else:
        status = "observed" if contact["accepted_task_choice"] else "technical_missing"
    result = dict(
        day=day,
        release_action=release["action"],
        release_visible=release["visible"],
        release_actionable=release["actionable"],
        release_choice=release["task_choice"],
        first_visible_hour=first_visible["hour"] if first_visible else None,
        first_visible_action=first_visible["action"] if first_visible else None,
        first_visible_choice=first_visible["task_choice"] if first_visible else None,
        first_visible_actionable=first_visible["actionable"] if first_visible else None,
        earlier_visibility_unknown=earlier_visible_unknown,
        first_contact_hour=contact["hour"] if contact else None,
        contact_status=status,
        action=contact["action"] if contact else None,
        chosen_kind=contact["task_choice"] if contact else None,
        observed_window_hours=len(rows),
    )
    for k in (
        "entered",
        "operation_started",
        "independent_start",
        "help_sent",
        "help_delivered",
        "assisted_start",
        "scheduled_defer",
        "left_pending",
        "explicit_drop",
        "lower_avoid",
        "midway_exit",
        "success",
    ):
        result[k] = contact[k] if status == "observed" else None
        result["release_" + k] = (
            release[k]
            if (release["accepted_task_choice"] and release["visible"] and release["actionable"])
            else None
        )
        result["first_visible_" + k] = (
            first_visible[k]
            if (
                first_visible
                and not earlier_visible_unknown
                and first_visible["accepted_task_choice"]
                and first_visible["actionable"]
            )
            else None
        )
    return result
