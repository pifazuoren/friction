"""Persistent opportunities and the single unfinished digital goal of one resident."""

from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import os

from .activity_noticeboard import has_noticeboard, read_noticeboard
from .models import DigitalTask

# These states do not occupy the active slot or appear in the hourly action menu.
INACTIVE_GOAL_STATUSES = frozenset({"completed", "dropped", "expired", "no_reminder", "resolved_offline"})
# Descriptions specify a visible need, without revealing the experiment's difficulty.
_FAMILIES = {
    "account_login_verification": (
        "Sign into your account to access a service.",
        "public_service_context",
    ),
    "navigation_service_location": (
        "Look up where to find a service.",
        "navigation_transport_context",
    ),
    "information_search_judgment": (
        "Find information and decide whether it is reliable.",
        "education_work_context",
    ),
    "profile_form_upload": (
        "Fill in a profile form and upload supporting information.",
        "public_service_context",
    ),
    "service_application_submission": (
        "Submit an application for a service.",
        "public_service_context",
    ),
    "payment_risk_confirmation": (
        "Review a payment before confirming it.",
        "finance_context",
    ),
}
_PUBLIC_FIELDS = (
    "opportunity_id",
    "source",
    "task_family",
    "visible_description",
    "required_channel",
    "offered_at_sim_hour",
    "visible_from_sim_hour",
    "known_deadline_sim_hour",
    "status",
    "location_information_source",
)

GOAL_HISTORY_FIELDS = ("goal_id", "created_at_sim_hour", "accepted_at_sim_hour", "decision_index",
                       "operation_attempt_count", "last_episode_ids", "next_review_at_sim_hour", "review_next_step")


def visible_task_description(task: DigitalTask) -> str:
    """Public wording shared by the opportunity menu and the admitted-task probe."""
    return task.visible_description or _FAMILIES[task.task_family][0]


def opportunity_id_for_task(task_id: str) -> str:
    # Scheduled logins are one opportunity per resident and day. The legacy policy
    # may assign it later if another task occupies 09:00. Its arrival tick is not its identity.
    if task_id.startswith("scheduled_login_account_login_verification_"):
        prefix, slot, tick = task_id.rsplit("_", 2)
        if slot.isdigit() and tick.isdigit():
            task_id = prefix
    return "opp-" + sha256(task_id.encode()).hexdigest()[:20]


class IntentionLedger:
    """A seven-day run discovers at most one natural and one scheduled offer per hour.

    Retain identities through the observation window, including closed offers. The
    environment owns each template; only the public projection goes into a prompt.
    """

    def __init__(self, raw_state: dict | None = None):
        self.persistent = os.getenv("PROTO_GOAL_CONTINUITY", "single").strip() == "persistent"
        policy = os.getenv("PROTO_PENDING_REVIEW_POLICY", "every_hour").strip()
        if policy not in {"every_hour", "event_v1"}:
            raise ValueError("Unknown pending review policy")
        self.event_review = policy == "event_v1"
        if self.event_review and not self.persistent:
            raise ValueError("Event-triggered review requires persistent goals")
        self.state = (
            deepcopy(raw_state)
            if raw_state
            else {
                "opportunities": {},
                "goal": None,
                "last_decided_hour": -1,
            }
        )

    @property
    def goal(self) -> dict | None:
        goal = self.state["goal"]
        return goal if goal and goal["status"] not in INACTIVE_GOAL_STATUSES else None

    def publish(
        self,
        task: DigitalTask,
        *,
        source: str,
        sim_hour: int,
        required_channel: str | None = None,
        known_deadline_sim_hour: int | None = None,
    ) -> dict:
        if (
            known_deadline_sim_hour is not None
            and type(known_deadline_sim_hour) is not int
        ):
            raise ValueError("A known deadline must be an integer simulation hour")
        oid = opportunity_id_for_task(task.task_id)
        if oid not in self.state["opportunities"]:
            _, default_channel = _FAMILIES[task.task_family]
            self.state["opportunities"][oid] = {
                "opportunity_id": oid,
                "source": source,
                "task_family": task.task_family,
                "visible_description": visible_task_description(task),
                "required_channel": required_channel or default_channel,
                "offered_at_sim_hour": sim_hour,
                "visible_from_sim_hour": sim_hour + int(source == "natural_context"),
                "known_deadline_sim_hour": known_deadline_sim_hour,
                "status": "offered",
                "template": task.to_dict(),
            }
            if task.location_information_source is not None:
                self.state["opportunities"][oid]["location_information_source"] = task.location_information_source
        stored = self.state["opportunities"][oid]
        return {k: stored[k] for k in _PUBLIC_FIELDS if k in stored}

    def visible(self, sim_hour: int) -> list[dict]:
        if self.persistent:
            visible = []
            for oid, offer in self.state["opportunities"].items():
                status, deadline = offer["status"], offer["known_deadline_sim_hour"]
                if (status in {"completed", "dropped", "expired", "resolved_offline"} or offer["visible_from_sim_hour"] > sim_hour
                        or deadline is not None and deadline < sim_hour):
                    continue
                public = {k: offer[k] for k in _PUBLIC_FIELDS if k in offer}
                saved = self._saved_goal(offer)
                if saved:
                    public.update({k: saved[k] for k in GOAL_HISTORY_FIELDS if k in saved})
                if self.event_review:
                    observed = self.state.get("goal_cues", {})
                    reasons = [c for c in observed.get("pending_items", []) if c["opportunity_id"] == oid
                               and observed.get("sim_hour") == sim_hour]
                    if "left_pending_at_sim_hour" in offer and not reasons:
                        continue
                    if reasons:
                        public["reconsideration_cues"] = deepcopy(reasons)
                if status == "no_reminder":
                    cues = self.state.get("goal_cues", {})
                    reasons = [cue for cue in cues.get("items", []) if cue["opportunity_id"] == oid]
                    if cues.get("sim_hour") != sim_hour or not reasons or not saved:
                        continue
                    public["recall_cues"] = deepcopy(reasons)
                visible.append(public)
            return visible
        return [
            {k: offer[k] for k in _PUBLIC_FIELDS if k in offer}
            for offer in self.state["opportunities"].values()
            if offer["status"] not in INACTIVE_GOAL_STATUSES
            and offer["visible_from_sim_hour"] <= sim_hour
            and (
                offer["known_deadline_sim_hour"] is None
                or sim_hour <= offer["known_deadline_sim_hour"]
            )
        ]

    def _saved_goal(self, offer: dict) -> dict | None:
        current = self.state["goal"]
        if current and current["opportunity_id"] == offer["opportunity_id"]:
            return current
        return offer.get("parked_goal")

    def observe_cues(self, sim_hour: int, *, helper_available: bool | None = None,
                     previous_activity: dict | None = None) -> list[dict]:
        """Expose observed facts for a decision. Recalling a goal requires an explicit Plan action."""
        if not self.persistent:
            return []
        previous = self.state.get("goal_cues", {})
        if previous.get("sim_hour") == sim_hour:
            return deepcopy(previous["items"])
        help_changed = (previous.get("sim_hour") == sim_hour - 1 and previous.get("helper_available") is False
                        and helper_available is True)
        offers = self.state["opportunities"]
        arrivals = [o for o in offers.values() if o["visible_from_sim_hour"] == sim_hour and o["status"] == "offered"]
        activity = previous_activity or {}
        ordinary_choices = {"habitual_app", "defer_goal", "drop_goal", "leave_pending", "recall_goal"}
        if self.event_review:
            ordinary_choices.add("check_noticeboard")
        ordinary = activity.get("sim_hour") == sim_hour - 1 and activity.get("choice") in ordinary_choices
        cues = []
        pending = []
        unanswered = previous.get("unanswered") and previous["sim_hour"] == sim_hour - 1
        for oid, offer in offers.items():
            status = offer["status"]
            saved = self._saved_goal(offer)
            parked = status == "no_reminder" and saved is not None
            waiting = self.event_review and "left_pending_at_sim_hour" in offer and status not in INACTIVE_GOAL_STATUSES
            due = self.event_review and status == "deferred" and saved and saved.get("next_review_at_sim_hour") == sim_hour
            retry_appointment = (self.event_review and status == "deferred" and unanswered and any(
                cue["opportunity_id"] == oid and cue["kind"] == "appointment_due"
                for cue in previous.get("pending_items", [])
            ))
            if not (parked or waiting or due or retry_appointment):
                continue
            if offer["known_deadline_sim_hour"] is not None and sim_hour > offer["known_deadline_sim_hour"]:
                continue
            target_cues = cues if parked else pending
            if due and (not waiting or offer["left_pending_at_sim_hour"] < sim_hour):
                target_cues.append(dict(opportunity_id=oid, kind="appointment_due", sim_hour=sim_hour,
                                 next_review_at_sim_hour=sim_hour))
            if waiting and offer.get("known_deadline_sim_hour") == sim_hour and offer["left_pending_at_sim_hour"] < sim_hour:
                target_cues.append(dict(opportunity_id=oid, kind="known_deadline_reached", sim_hour=sim_hour,
                                 known_deadline_sim_hour=sim_hour))
            if unanswered:
                for cue in previous.get("items" if parked else "pending_items", []):
                    if cue["opportunity_id"] != oid:
                        continue
                    if cue["kind"] == "helper_became_available" and helper_available is not True:
                        continue
                    target_cues.append({**cue, "retry_after_unanswered": True})
            if not (parked or waiting):
                continue
            if help_changed:
                target_cues.append(dict(opportunity_id=oid, kind="helper_became_available", sim_hour=sim_hour))
            if parked:
                for incoming in arrivals:
                    if incoming["task_family"] == offer["task_family"] and incoming["opportunity_id"] != oid:
                        target_cues.append(dict(opportunity_id=oid, kind="new_related_offer", sim_hour=sim_hour,
                                         source_opportunity_id=incoming["opportunity_id"]))
            channel = offer["required_channel"]
            count = (activity.get("app_context_counts") or {}).get(channel, 0)
            if ordinary and type(count) is int and count > 0:
                target_cues.append(dict(opportunity_id=oid, kind="own_recent_channel_use", sim_hour=sim_hour,
                                 activity_sim_hour=sim_hour - 1, channel=channel, openings=count))
        self.state["goal_cues"] = dict(sim_hour=sim_hour, helper_available=helper_available, items=cues)
        if self.event_review:
            self.state["goal_cues"]["pending_items"] = pending
        return deepcopy(cues)

    def mark_cues_unanswered(self) -> None:
        observed = self.state.get("goal_cues")
        if observed and (observed["items"] or observed.get("pending_items")):
            observed["unanswered"] = True

    def expire(self, sim_hour: int) -> list[str]:
        expired = []
        for oid, offer in self.state["opportunities"].items():
            deadline = offer["known_deadline_sim_hour"]
            still_parked = self.persistent and offer["status"] == "no_reminder"
            if (offer["status"] in INACTIVE_GOAL_STATUSES and not still_parked) or deadline is None or sim_hour <= deadline:
                continue
            saved = self._saved_goal(offer)
            if saved and (self.persistent or self.goal):
                saved["status"] = "expired"
            if self.persistent and offer.get("parked_goal"):
                offer["parked_goal"]["status"] = "expired"
            offer["status"] = "expired"
            offer.pop("left_pending_at_sim_hour", None)
            expired.append(oid)
        return expired

    def review_due(self, sim_hour: int) -> bool:
        return (
            self.goal is None
            or self.goal["status"] != "deferred"
            or sim_hour >= self.goal["next_review_at_sim_hour"]
        )

    def _create_goal(self, offer: dict, sim_hour: int) -> dict:
        goal = {
            "goal_id": "goal-" + offer["opportunity_id"],
            "opportunity_id": offer["opportunity_id"],
            "task_family": offer["task_family"],
            "required_channel": offer["required_channel"],
            "visible_description": offer["visible_description"],
            "status": "offered",
            "known_deadline_sim_hour": offer["known_deadline_sim_hour"],
            "created_at_sim_hour": sim_hour,
            "accepted_at_sim_hour": None,
            "next_review_at_sim_hour": None,
            "decision_index": 0,
            "operation_attempt_count": 0,
            "linked_task_id": offer["template"]["task_id"],
            "last_episode_ids": [],
        }
        if "location_information_source" in offer:
            goal["location_information_source"] = offer["location_information_source"]
        self.state["goal"] = goal
        return goal

    def restore_pending(
        self,
        task: DigitalTask,
        sim_hour: int,
        episodes: list[dict],
        required_channel: str | None = None,
    ) -> None:
        oid = opportunity_id_for_task(task.task_id)
        if oid in self.state["opportunities"]:
            return
        if self.goal is not None and not self.persistent:
            raise ValueError(
                "An untracked pending task conflicts with an existing goal"
            )
        self.publish(
            task,
            source="existing_pending",
            sim_hour=sim_hour,
            required_channel=required_channel,
        )
        offer = self.state["opportunities"][oid]
        if self.persistent and self.goal is not None:
            self.state["opportunities"][self.goal["opportunity_id"]]["parked_goal"] = deepcopy(self.goal)
        goal = self._create_goal(offer, sim_hour)
        recorded = [e for e in episodes if e.get("task_id") == task.task_id]
        goal.update(
            status="needs_review",
            decision_index=max(task.defer_count, len(recorded)),
            operation_attempt_count=sum(
                e.get("outcome_type", e.get("outcome"))
                not in {None, "avoid_without_attempt"}
                for e in recorded
            ),
            last_episode_ids=[e["episode_id"] for e in recorded if e.get("episode_id")],
        )
        offer["status"] = "needs_review"

    def apply(
        self, intent: dict, *, sim_hour: int, max_defer_hours: int = 24
    ) -> DigitalTask | None:
        kind = intent["kind"]
        oid, gid = intent.get("opportunity_id"), intent.get("goal_id")
        if kind in {"habitual_app", "no_app", "leave_pending"}:
            if oid or gid or intent.get("next_review_at_sim_hour") is not None:
                raise ValueError("An untargeted activity cannot name a goal or set a reminder")
            if self.event_review and kind == "leave_pending":
                for item in self.visible(sim_hour):
                    if item["status"] == "no_reminder" or (
                        item["status"] == "deferred" and item["next_review_at_sim_hour"] > sim_hour
                    ):
                        continue
                    self.state["opportunities"][item["opportunity_id"]]["left_pending_at_sim_hour"] = sim_hour
            return None
        goal = self.goal
        if self.persistent:
            candidates = self.visible(sim_hour)
            if gid:
                found = next((o for o in candidates if o.get("goal_id") == gid), None)
                if not found or oid not in (None, found["opportunity_id"]):
                    raise ValueError("Unknown or invisible goal")
                oid = found["opportunity_id"]
            else:
                found = next((o for o in candidates if o["opportunity_id"] == oid), None)
            if not found:
                raise ValueError("Unknown or invisible opportunity")
            goal = self._saved_goal(self.state["opportunities"][oid])
            if (found["status"] == "deferred" and sim_hour < found["next_review_at_sim_hour"]
                    or bool(goal) != bool(gid)
                    or (kind == "recall_goal") != (found["status"] == "no_reminder")
                    or kind == "continue_goal" and not goal or kind == "engage_goal" and goal):
                raise ValueError("Action does not match this goal's current availability")
        elif goal:
            if (
                kind == "engage_goal"
                or gid != goal["goal_id"]
                or oid not in (None, goal["opportunity_id"])
            ):
                raise ValueError("Cannot replace or bypass an unfinished goal")
            if not self.review_due(sim_hour):
                raise ValueError("This goal is deferred until its review hour")
            oid = goal["opportunity_id"]
        elif gid or kind not in {"engage_goal", "defer_goal", "drop_goal"}:
            raise ValueError("This intent needs an unfinished goal")
        if oid not in {o["opportunity_id"] for o in self.visible(sim_hour)}:
            raise ValueError("Unknown or invisible opportunity")
        offer = self.state["opportunities"][oid]
        kind_to_status = {
            "engage_goal": "engaged",
            "continue_goal": "engaged",
            "defer_goal": "deferred",
            "drop_goal": "dropped",
        }
        if self.persistent:
            kind_to_status["recall_goal"] = "needs_review"
            if has_noticeboard(offer):
                kind_to_status["check_noticeboard"] = "resolved_offline"
        if kind not in kind_to_status:
            raise ValueError("Unknown goal action")
        next_review = intent.get("next_review_at_sim_hour")
        if kind == "defer_goal":
            deadline = offer.get("known_deadline_sim_hour")
            if (
                type(next_review) is not int
                or not sim_hour < next_review <= sim_hour + max_defer_hours
                or (deadline is not None and next_review > deadline)
            ):
                raise ValueError("Invalid future review hour")
        elif next_review is not None:
            raise ValueError("Only a deferral can schedule a review")
        if self.persistent:
            old = self.goal
            offer.pop("left_pending_at_sim_hour", None)
            if old and old["opportunity_id"] != oid:
                self.state["opportunities"][old["opportunity_id"]]["parked_goal"] = deepcopy(old)
            if goal:
                self.state["goal"] = goal
                offer.pop("parked_goal", None)
                goal.pop("review_next_step", None)
        goal = goal or self._create_goal(offer, sim_hour)
        goal["status"] = offer["status"] = kind_to_status[kind]
        goal["next_review_at_sim_hour"] = next_review
        if kind == "check_noticeboard":
            receipt = read_noticeboard(offer, sim_hour)
            goal["noticeboard_result"] = receipt
            offer["noticeboard_result"] = dict(receipt)
        if goal["status"] != "engaged":
            return None
        if goal["accepted_at_sim_hour"] is None:
            goal["accepted_at_sim_hour"] = sim_hour
        goal["decision_index"] += 1
        return DigitalTask.from_dict(offer["template"])

    def settle(
        self, *, success: bool, operation_started: bool, episode_id: str | None
    ) -> None:
        goal = self.goal
        if not goal or goal["status"] != "engaged":
            raise ValueError(
                "A goal must have entered execution before recording a result"
            )
        goal["operation_attempt_count"] += int(operation_started)
        if episode_id:
            goal["last_episode_ids"] = [*goal["last_episode_ids"], episode_id]
        status = "completed" if success else "needs_review"
        goal["status"] = status
        self.state["opportunities"][goal["opportunity_id"]]["status"] = status

    def schedule_retry(self, review_hour: int, *, sim_hour: int, max_defer_hours: int,
                       next_step: str | None = None) -> None:
        """Set a reminder for a settled goal without re-entering it or counting an attempt."""
        goal = self.goal
        if not goal or goal["status"] != "needs_review":
            raise ValueError("Only a settled unfinished goal can schedule a retry")
        self.apply(
            {"kind": "defer_goal", "goal_id": goal["goal_id"], "next_review_at_sim_hour": review_hour},
            sim_hour=sim_hour, max_defer_hours=max_defer_hours,
        )
        if self.persistent and next_step:
            goal["review_next_step"] = next_step

    def decline_reminder(self) -> None:
        """Keep the settled facts and release the active slot without reopening the offer."""
        goal = self.goal
        if not goal or goal["status"] != "needs_review":
            raise ValueError("Only a settled unfinished goal can decline a reminder")
        goal["status"] = "no_reminder"
        goal["next_review_at_sim_hour"] = None
        offer = self.state["opportunities"][goal["opportunity_id"]]
        offer["status"] = "no_reminder"
        offer["parked_goal"] = deepcopy(goal)
