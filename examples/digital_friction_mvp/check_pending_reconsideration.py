"""Audit an event_v1 run against accepted task decisions, appointments and recorded changes."""
from collections import Counter
import json


def _key(row):
    return (row["talkingdata_day"] - 1) * 24 + row["hour"]


def _events(records, kind):
    return {_key(r): r for r in records if (r["module"], r["kind"]) == ("hourly_intention", kind)}


def _count(cues):
    return Counter(json.dumps(c, sort_keys=True) for c in cues)


def _left_ids(route, hour):
    if route.get("executed_choice") != "leave_pending":
        return []
    return [o["opportunity_id"] for o in route["visible_opportunities"]
            if o["status"] != "no_reminder" and not (o["status"] == "deferred" and o["next_review_at_sim_hour"] > hour)]


def _track_marks(route, hour, marks):
    # Named actions remove only their own prior decision to hold. The top-level opportunity ID can refer
    # to the still-current goal even on ordinary phone hours, so it alone cannot establish a new action.
    if (route.get("accepted_choice") or {}).get("kind") in {
            "engage_goal", "continue_goal", "defer_goal", "drop_goal", "recall_goal", "check_noticeboard"}:
        marks.pop(route["opportunity_id"], None)
    for oid in _left_ids(route, hour):
        marks[oid] = hour


def _expire(marks, known, hour):
    for oid in list(marks):
        deadline = known[oid].get("known_deadline_sim_hour")
        if deadline is not None and deadline < hour:
            del marks[oid]


def _expected_cues(hour, route, previous, known, marks):
    expected = []
    recent = route.get("previous_activity") or {}
    ordinary = (recent.get("sim_hour") == hour - 1 and recent.get("choice") in
                {"habitual_app", "defer_goal", "drop_goal", "leave_pending", "recall_goal", "check_noticeboard"})
    for oid, offer in known.items():
        deadline, review = offer.get("known_deadline_sim_hour"), offer.get("next_review_at_sim_hour")
        if deadline is not None and deadline < hour:
            continue
        base = {"opportunity_id": oid, "sim_hour": hour}
        if offer["status"] == "deferred" and review == hour:
            expected.append({**base, "kind": "appointment_due", "next_review_at_sim_hour": hour})
        if oid in marks:
            if deadline == hour:
                expected.append({**base, "kind": "known_deadline_reached", "known_deadline_sim_hour": hour})
            if previous.get("helper_available") is False and route.get("helper_available") is True:
                expected.append({**base, "kind": "helper_became_available"})
            channel = offer["required_channel"]
            openings = recent.get("app_context_counts", {}).get(channel, 0)
            if ordinary and type(openings) is int and openings > 0:
                expected.append({**base, "kind": "own_recent_channel_use", "activity_sim_hour": hour - 1,
                                 "channel": channel, "openings": openings})
        if previous.get("technical_failure") is True and previous.get("executed_choice") is None:
            for cue in previous.get("reconsideration_cues", []):
                if cue["opportunity_id"] == oid and (cue["kind"] != "helper_became_available"
                                                      or route.get("helper_available") is True):
                    expected.append({**cue, "retry_after_unanswered": True})
    return expected


def check_pending_reconsideration(records, issues):
    """Rebuild due reminders and valid changes without using the scheduler's own cue-generation code."""
    routes, settlements = _events(records, "hourly_intention"), _events(records, "goal_outcome")
    known, marked = {}, {}
    for hour, route in sorted(routes.items()):
        try:
            if route.get("pending_review_policy") != "event_v1":
                raise ValueError("missing event_v1 policy")
            visible = {o["opportunity_id"]:o for o in route["visible_opportunities"]}
            previous = routes.get(hour-1, {})
            before = route.get("goal_state_before")
            if before:
                known[before["opportunity_id"]] = before
            for oid, offer in visible.items():
                known.setdefault(oid, offer)
            _expire(marked, known, hour)
            expected = _expected_cues(hour, route, previous, known, marked)
            reported = route["reconsideration_cues"]
            if any(c.get("opportunity_id") != oid for oid, o in visible.items() for c in o.get("reconsideration_cues", [])):
                raise ValueError("a reconsideration cue was shown on the wrong task")
            displayed = [c for o in visible.values() for c in o.get("reconsideration_cues", [])]
            if _count(displayed) != _count(reported) or _count(expected) != _count(reported):
                raise ValueError("reconsideration cue lacks its source, target or original unanswered decision")
            awakened = {c["opportunity_id"] for c in expected}
            suppressed = set(marked) - awakened
            if (set(route["suppressed_pending_ids"]) != suppressed or suppressed.intersection(visible)
                    or not awakened.issubset(visible)):
                raise ValueError("pending work reappeared or remained hidden without a matching event")
            if route["left_pending_ids"] != _left_ids(route, hour):
                raise ValueError("retained tasks differ from the accepted choice and its actionable targets")
            _track_marks(route, hour, marked)
            after = settlements.get(hour, route).get("goal_state_after")
            if after:
                known[after["opportunity_id"]] = after
        except (KeyError, TypeError, ValueError) as exc:
            issues.append(f"{hour}: pending review audit: {exc}")


def check_stored_pending_marks(states, records, issues):
    """Compare SQLite ledger markers to a timeline rebuilt solely from accepted hourly decisions."""
    snapshots = {}
    for row in states:
        ledger = row.get("proto_goal_state_json") or {}
        if isinstance(ledger, dict):
            snapshots[ledger.get("last_decided_hour")] = ledger.get("opportunities", {})
    marked, known = {}, {}
    hours = _events(records, "hourly_intention")
    required = {h for h in hours if h % 24 == 23}
    if hours:
        required.add(max(hours))
    if not required.issubset(snapshots):
        issues.append("missing SQLite pending-state checkpoint at the end of a simulation day or run")
    for hour, route in sorted(hours.items()):
        try:
            known.update({o["opportunity_id"]:o for o in route["visible_opportunities"]})
            _expire(marked, known, hour)
            _track_marks(route, hour, marked)
            if hour in snapshots:
                stored = {oid: o["left_pending_at_sim_hour"] for oid, o in snapshots[hour].items()
                          if "left_pending_at_sim_hour" in o}
                if stored != marked:
                    raise ValueError("SQLite retention markers differ from the resident's received decisions")
        except (KeyError, TypeError, ValueError) as exc:
            issues.append(f"{hour}: pending persistence audit: {exc}")
