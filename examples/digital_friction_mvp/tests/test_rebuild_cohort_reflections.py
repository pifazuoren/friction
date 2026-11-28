import asyncio
import json
import sqlite3

from rebuild_cohort_reflections import rebuild


def test_state_is_available_the_following_day_and_persists_across_a_quiet_day(monkeypatch):
    monkeypatch.setenv("PROTO_LLM_DAILY_REFLECTION_ENABLED", "false")
    uid = "12345678-1234-1234-1234-123456789abc"
    prefix = "as_" + uid.replace("-", "_")
    with sqlite3.connect(":memory:") as db:
        db.execute(f"CREATE TABLE {prefix}_mvp_status (agent_id,day)")
        db.executemany(f"INSERT INTO {prefix}_mvp_status VALUES(1,?)", [(1,), (2,), (3,)])
        db.execute(f"CREATE TABLE {prefix}_proto_attempt_rows "
                   "(id,agent_id,day,t,task_id,task_family,strategy_type,outcome_type,payload_json)")
        for i, day in enumerate((0, 2)):
            payload = dict(strategy={"strategy_type": "attempt_self"}, requested_strategy_type="attempt_self",
                           support_delivery_status="not_requested", outcome={"outcome_type": "abandon_midway", "help_used": False})
            db.execute(f"INSERT INTO {prefix}_proto_attempt_rows VALUES(?,1,?,100,'t','login','attempt_self','abandon_midway',?)",
                       (i, day, json.dumps(payload)))
        manifest = dict(group_id="synthetic", exp_id=uid, agent_count=1, stage_count=1, total_days=3)
        result = asyncio.run(rebuild(db, manifest, {"runtime": {"proto_llm_daily_reflection_enabled": False}}))
    states = result["days"]
    assert set(states) == {1, 2}
    assert result["counts"]["settled_events_used"] == result["counts"]["reflections"] == 1
    assert states[1][1]["proto_daily_reflection"]["event_counts"]["self_chosen_failure_count"] == 1
    assert states[2][1]["proto_daily_reflection"] == states[1][1]["proto_daily_reflection"]
    assert states[2][1]["proto_last_reflection_day"] == 1
    assert result["changed_help_failure_counts"] == [
        {"actor": 1, "event_day": 1, "legacy_help_failure_count": 1, "corrected_help_failure_count": 0}
    ]
