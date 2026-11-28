"""Reconcile a real two-stage hourly routing decision with its measured activity and exports."""

from copy import deepcopy
import json

import pytest
from check_hourly_choice_evidence import check_task_phone_stage, request_payload
from check_hourly_intention_run import audit_hours, check_stored_confidence, check_stored_task_phone
from check_social_memory_run import app_activity_flow
from proto.app_entry import PHONE_USE_NEEDS_V5, RESIDENT_DECISION_PLAN_VERSION
from proto.app_entry.intention_contract import TASK_DISPOSITION_VERSION
import test_hourly_intention_execution as execution

resident = execution.resident
run_task = execution.run_task


def exported(row):
    return dict(
        talkingdata_day=row["talkingdata_day"],
        hour=row["hour"],
        active=str(int(row["active"])),
        active_event_app_exposures=str(row["active_event_app_exposures"]),
        app_context_counts_json=json.dumps(row["app_context_counts"]),
        opened_channel=row.get("opened_channel") or "",
        primary_context=row["primary_context"],
        entry_status=row["entry_status"],
    )


@pytest.mark.parametrize(
    ("active", "action", "second", "expected", "failed"),
    [
        (0, "leave_pending", None, "ordinary_idle", False),
        (3, "leave_pending", "open", "ordinary_active", False),
        (3, "defer_goal", "invalid", "technical_failure", True),
        (1, "drop_goal", "leave_phone", "ordinary_idle", False),
    ],
)
@pytest.mark.parametrize("contract", ["legacy_gate", "annotate_v1"])
def test_weekly_audit_follows_disposition_then_observed_activity(
    resident, monkeypatch, tmp_path, active, action, second, expected, failed, contract
):
    step, data, llm, _ = resident
    old = llm.atext_request
    monkeypatch.setenv("PROTO_APP_ENTRY_PLAN_PROMPT_VERSION", RESIDENT_DECISION_PLAN_VERSION)
    monkeypatch.setenv("PROTO_APP_ENTRY_PHONE_USE_NEEDS_VERSION", PHONE_USE_NEEDS_V5)
    monkeypatch.setenv("PROTO_TASK_PHONE_POLICY", "separate")
    monkeypatch.setenv("PROTO_HOURLY_CONFIDENCE_CONTRACT", contract)
    code_hash = "controlled-code"
    monkeypatch.setenv("PROTO_RUN_SOURCE_SHA256", code_hash)
    habit = data["proto_app_entry_habit_memory"]
    habit["active_by_hour"]["9"] = {"seen": 2 if second == "leave_phone" else 3, "active": active}

    async def measured(*, dialog, **kwargs):
        body = request_payload({"messages": dialog})
        if body.get("schema_version") == TASK_DISPOSITION_VERSION:
            if action == "defer_goal":
                token = next(iter(body["defer_options"].values()))[-1]
            else:
                token = next(a for a in body["actions"] if a == action or a.startswith(action + "@"))
            return json.dumps(
                dict(
                    action=token,
                    additional_apps=[],
                    reason="稍后再说",
                    attitude=0.7,
                    subjective_norm=0.7,
                    perceived_control=0.7,
                    confidence=0.4 if contract == "annotate_v1" else 0.8,
                )
            )
        if body.get("schema_version") == "ordinary_activity_after_task_v1":
            return json.dumps(
                dict(
                    action=next((c for c in body["actions"] if c.startswith("open:")), "")
                    if second == "open"
                    else second,
                    additional_apps=[],
                    reason="看一下新消息",
                )
            )
        return await old(dialog=dialog, **kwargs)

    monkeypatch.setattr(llm, "atext_request", measured)
    step(3, 9, action)
    rows = [json.loads(l) for f in tmp_path.glob("*.jsonl") for l in f.open()]
    route = next(r for r in rows if r["kind"] == "hourly_intention")
    assert route.get("executed_choice") == action, route

    def audit(records):
        return audit_hours(
            records,
            {},
            {(4, 9)},
            {(4, 9)} if failed else set(),
            True,
            code_hash,
            require_resident_choices=True,
            phone_use_needs_version=PHONE_USE_NEEDS_V5,
            replay_habit=habit,
            task_phone_policy="separate",
            confidence_contract=contract, confidence_threshold=0.5,
        )

    report = audit(rows)
    assert report["issues"] == []
    if contract == "annotate_v1":
        assert route["low_confidence"] is True and route["plan_confidence"] == .4
        issues = []
        check_stored_confidence([data], rows, {(4, 9)}, issues)
        assert not issues
        forged = deepcopy(rows)
        next(r for r in forged if r["kind"] == "hourly_intention")["plan_confidence"] = .8
        assert audit(forged)["issues"]
        check_stored_confidence([data], forged, {(4, 9)}, issues)
        assert issues
    assert report["task_disposition_counts"] == {action: 1}
    assert report["after_task_activity_status_counts"] == {expected: 1}
    marker = next(x for x in rows if x["module"] == "task_phone")
    assert audit([r for r in rows if r is not marker])["issues"]
    for key, val in (("source", "from_task"), ("app_context_counts", {"finance_context": 20})):
        damaged = deepcopy(rows)
        for r in damaged:
            if r["kind"] == "resolution" and r["module"] == "task_phone":
                r["resolution"][key] = val
            if r["kind"] == "hourly_intention":
                r["task_phone_resolution"][key] = val
        assert audit(damaged)["issues"]
    stored_issues = []
    check_stored_task_phone([data], rows, {(4, 9)}, stored_issues)
    assert not stored_issues
    check_stored_task_phone([{}], rows, {(4, 9)}, stored_issues)
    assert stored_issues
    out = [exported(x) for x in data.get("proto_app_entry_rollout_rows_json", [])]
    assert app_activity_flow(rows, out, {(4, 9)})["issues"] == []
    if failed:
        assert not out and data["proto_goal_state_json"]["goal"]["status"] == "deferred"
    else:
        assert len(out) == 1
        assert app_activity_flow(rows, [{**out[0], "active_event_app_exposures": "99"}], {(4, 9)})["issues"]


def test_engagement_keeps_the_required_channel_and_next_memory(resident, monkeypatch, tmp_path):
    step, data, _, _ = resident
    monkeypatch.setenv("PROTO_APP_ENTRY_PLAN_PROMPT_VERSION", RESIDENT_DECISION_PLAN_VERSION)
    monkeypatch.setenv("PROTO_APP_ENTRY_PHONE_USE_NEEDS_VERSION", PHONE_USE_NEEDS_V5)
    monkeypatch.setenv("PROTO_TASK_PHONE_POLICY", "separate")
    step(3, 9, "engage_goal")
    rows = [json.loads(l) for f in tmp_path.glob("*.jsonl") for l in f.open()]
    route = next(r for r in rows if r["kind"] == "hourly_intention")
    first = next(r for r in rows if (r["module"], r["kind"]) == ("app_plan", "request"))
    receipt = check_task_phone_stage(
        rows, route, first, replay_habit=data["proto_app_entry_habit_memory"], policy="separate"
    )
    assert receipt["status"] == "task_handled" and receipt["actual_requests"] == 0
    assert route["executed_choice"] == "engage_goal"
    out = [exported(r) for r in data["proto_app_entry_rollout_rows_json"]]
    assert not app_activity_flow(rows, out, {(4, 9)})["issues"]
    assert app_activity_flow(rows, [{**out[0], "opened_channel": ""}], {(4, 9)})["issues"]
    step(3, 10, "no_app")
    rows = [json.loads(l) for f in tmp_path.glob("*.jsonl") for l in f.open()]
    out = [exported(r) for r in data["proto_app_entry_rollout_rows_json"]]
    assert not app_activity_flow(rows, out, {(4, 9), (4, 10)})["issues"]
    nxt = next(r for r in rows if (r["hour"], r["kind"], r["module"]) == (10, "request", "app_needs"))
    body = request_payload(nxt)
    body["inputs"]["recent_simulated_bundles"][0]["app_context_counts"] = {}
    nxt["messages"][1]["content"] = json.dumps(body)
    assert app_activity_flow(rows, out, {(4, 9), (4, 10)})["issues"]


def test_invalid_target_cannot_generate_frustration_when_confidence_is_annotated(resident, monkeypatch, tmp_path):
    step, data, llm, helper = resident
    monkeypatch.setenv("PROTO_APP_ENTRY_PLAN_PROMPT_VERSION", RESIDENT_DECISION_PLAN_VERSION)
    monkeypatch.setenv("PROTO_HOURLY_CONFIDENCE_CONTRACT", "annotate_v1")
    before = data["helplessness_score"]
    step(3, 9, "bad_id")
    rows = [json.loads(line) for file in tmp_path.glob("*.jsonl") for line in file.read_text().splitlines()]
    route, = [r for r in rows if r["kind"] == "hourly_intention"]
    assert route["status"] == "technical_failure" and route["accepted_choice"] is None
    assert "plan_confidence" not in route and "low_confidence" not in route
    assert not data["recent_episode_buffer"] and not helper.requests and data["helplessness_score"] == before
    assert not any(r["module"] in {"strategy", "helper", "outcome"} for r in rows)
    issues = []
    check_stored_confidence([data], rows, {(4, 9)}, issues)
    assert not issues
