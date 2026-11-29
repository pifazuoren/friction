"""Regressions for missingness, matched exposure, repeated seeds and evidence boundaries."""

from collections import defaultdict
import csv
from pathlib import Path

import pytest

from formal_week_analysis.evidence import first_contact, request_reads
from formal_week_analysis.archive import prefix_attempts
from formal_week_analysis.statistics import (
    ARMS,
    FIRST_FIELDS,
    coverage,
    daily_tables,
    effects,
    phone_summaries,
)
from formal_week_analysis.wire import link_lane
from run_login_value_pairs import fingerprint
from score_formal_week_worlds import main


def first_hour(h, *, actionable=True, visible=True, accepted=True):
    return dict(
        hour=h,
        visible=visible,
        actionable=actionable,
        accepted_task_choice=accepted,
        action="leave_pending" if accepted else "missing_task_choice",
        task_choice="leave_pending" if accepted else None,
        operation_started=None if not accepted else False,
        **{k: (k == "left_pending") for k in FIRST_FIELDS},
    )


def test_first_action_requires_observable_actionable_exposure_and_keeps_timing():
    not_yet = first_hour(9, actionable=False)
    actual = first_hour(10)
    r = first_contact([not_yet, actual], 7, True)
    assert (r["first_contact_hour"], r["contact_status"], r["left_pending"], r["lower_avoid"]) == (
        10,
        "observed",
        True,
        False,
    )
    uncertain = first_contact(
        [first_hour(9, visible=None, actionable=False, accepted=False), actual], 7, True
    )
    assert uncertain["contact_status"] == "earlier_exposure_unverified" and uncertain["left_pending"] is None
    unexposed = first_contact([not_yet], 7, True)
    assert unexposed["contact_status"] == "no_actionable_exposure" and unexposed["lower_avoid"] is None
    incomplete = first_contact([not_yet], 7, False)
    assert incomplete["contact_status"] == "unobserved"
    missing = first_contact([first_hour(9, accepted=False)], 7, True)
    assert missing["contact_status"] == "technical_missing" and missing["independent_start"] is None


def test_zero_committed_schedule_rows_stay_missing_not_behavioral_zero():
    t = defaultdict(list)
    daily_tables(t, {101: ["P01"]})
    assert len(t["person_day"]) == 15
    assert all(r["success"] is None and r["valid_plan_rate"] is None for r in t["person_day"])
    assert all(
        r["task_record_rate"] is None and r["technical_missing_rate"] is None for r in t["reliability"]
    )
    assert sum(r["expected_hours"] for r in t["reliability"] if r["person"] == "P01") == 360


def test_unflushed_prefix_settlements_survive_without_sqlite_attempt_table():
    import json

    attempt = {"agent_id": 2, "day": 1, "t": 3601.0, "payload_json": "{}"}
    checkpoint = {
        "data": {
            "actors": [
                {
                    "id": 2,
                    "role": "DigitalHelplessnessAgent",
                    "status": {"proto_stage_attempt_rows_json": json.dumps([attempt])},
                }
            ]
        }
    }
    assert prefix_attempts(None, checkpoint)[2, 2, 1] == [attempt]


def test_replay_is_not_an_llm_plan_and_technical_hour_is_not_planned_cohort_absence():
    row = dict(
        plan_status="technical_failure",
        task_record_complete=True,
        entered=False,
        success=0,
        failure=0,
        midway_exit=0,
        lower_avoid=0,
        technical_hour=True,
    )
    q = coverage([row], 96, False)
    assert q["valid_plan_rate"] == 0 and q["technical_missing_rate"] == 1 and q["task_record_rate"] == 1
    assert q["uncommitted_hours"] == 95 and q["entered_task_settlement_rate"] is None
    prefix = coverage([{**row, "plan_status": "not_applicable_replay", "technical_hour": False}], 72, True)
    assert prefix["valid_plan_rate"] is None and prefix["replay_hours"] == 1


def test_seeds_are_paired_before_equal_weighting_people():
    t = defaultdict(list)
    attrs = {
        p: dict(age=age, digital_experience_group="低", family_group="中")
        for p, age in (("P01", 60), ("P02", 50))
    }
    # P01 has two complete pairs with zero change; P02 has one pair with +1 and an unpaired observation.
    records = [(101, "P01", 0, 0), (102, "P01", 1, 1), (101, "P02", 0, 1), (102, "P02", 1, None)]
    for s, p, base, treat in records:
        for arm, action in zip(ARMS[:2], (base, treat)):
            t["first_contact"].append(
                dict(seed=s, arm=arm, person=p, day=7, **{k: action for k in FIRST_FIELDS})
            )
    effects(t, attrs)
    e = next(
        r
        for r in t["paired_effects"]
        if (r["period"], r["metric"], r["subgroup"]) == ("D7_first", "entered", "all")
    )
    assert (e["n_people"], e["n_seed_pairs"], e["mean_change"], e["positive"], e["unchanged"]) == (
        2,
        3,
        50,
        1,
        1,
    )
    assert e["ci95_low"] == 0 and e["ci95_high"] == 100
    minority = next(r for r in t["paired_effects"] if r["level"] == "≥60")
    assert minority["n_people"] == 1 and minority["ci95_low"] is None


def test_coverage_distinguishes_silent_device_and_model_error():
    t = defaultdict(list)
    base = dict(
        seed=101,
        arm=ARMS[0],
        person="P01",
        day=7,
        habit_exposures=1,
        habit_context="a",
        recorded_context="no_app_context",
        recorded_exposures=0,
    )
    t["phone_hours"] = [
        dict(
            **base,
            coverage_status="no_raw_event_recorded",
            simulated_exposures=0,
            simulated_context="no_app_context",
        ),
        dict(
            **base,
            coverage_status="recorded_events_no_app_details",
            simulated_exposures=None,
            simulated_context=None,
        ),
    ]
    phone_summaries(t)
    rows = {
        r["coverage_status"]: r
        for r in t["phone_coverage"]
        if r["person"] == "ALL" and r["method"] == "simulated"
    }
    assert rows["no_raw_event_recorded"]["compared_hours"] == 1
    assert rows["recorded_events_no_app_details"]["compared_hours"] == 0
    assert rows["recorded_events_no_app_details"]["exposure_mae"] is None


def test_verified_wire_requires_matching_reply_and_previous_day_episode(tmp_path):
    import json

    base = dict(episode_id="e", task_id="service", outcome_type="avoid_without_attempt")
    packet = {"prior": [base]}
    messages = [{"role": "user", "content": json.dumps(packet)}]
    req = {"messages": messages, "parameters": {}}
    e = dict(kind="request", module="app_plan", phase="initial", call_id="x", messages=messages)
    response = dict(kind="response", module="app_plan", call_id="x", raw="sample reply")
    ex = dict(
        arm=ARMS[0],
        day=7,
        hour=9,
        lane="main",
        origin="offline_fixture",
        request_sha256=fingerprint(req),
        request=req,
        raw="sample reply",
        source_id="original",
    )
    (tmp_path / "exchanges.jsonl").write_text(json.dumps(ex) + "\n")
    registry = {"original": dict(arm=ARMS[0], raw=ex["raw"], request_sha256=ex["request_sha256"])}
    assert link_lane(tmp_path, {1: [e, response]}, 7, 9, ARMS[0], registry) == 1
    settled = {"e": dict(day=6, task_id="service", outcome="avoid_without_attempt")}
    t = defaultdict(list)
    request_reads([e], settled, dict(day=7), t)
    assert t["memory_reads"][0]["previous_day_episode_ids"] == ["e"]
    assert t["memory_reads"][0]["wire_source"]["source_id"] == "original"
    bad = {**response, "raw": "another reply"}
    with pytest.raises(ValueError, match="dispatch receipts"):
        link_lane(tmp_path, {1: [e, bad]}, 7, 9, ARMS[0], registry)
    with pytest.raises(RuntimeError, match="original settlement"):
        request_reads([e], {"e": {**settled["e"], "outcome": "success_self"}}, dict(day=7), t)


def test_nonexistent_formal_prefix_creates_no_phantom_outcomes_or_figures(tmp_path):
    source = Path(__file__).resolve().parents[3] / "agentsociety_data/elderly/27person_v1"
    if not source.is_dir():
        pytest.skip("full local device data unavailable")
    out = tmp_path / "report"
    main(
        [
            "--runs",
            str(tmp_path / "intended"),
            "--output",
            str(out),
            "--seed",
            "101",
            "--mode",
            "production",
            "--blocked-reason",
            "停在获取模型凭证的离线测试",
        ]
    )
    import json

    summary = json.loads((out / "summary.json").read_text())
    assert summary["independent_people"] == 27 and len(summary["registered_age_60_or_more"]) == 6
    assert summary["seeds"][0]["observed_unique_person_hours"] == 0 and summary["figures"] == []
    assert not (out / "paired_effects.csv").exists()
    with (out / "person_day.csv").open(encoding="utf-8-sig") as f:
        assert all(r["success"] == "" for r in csv.DictReader(f))
