import json
from hashlib import sha256

import pytest

from export_crossday_plan_links import plan_evidence, recalled_ids
from test_hourly_intention_acceptance import recorded
from test_hourly_intention_execution import resident, run_task


def test_d4_incident_alias_requires_matching_facts_and_no_duplicates():
    prior = {"internal-id": {"day": 3, "episode_id": "internal-id", "requested_support_style": "guidance"}}
    aliases = {"internal-id": "R2-P01-D4-E01"}
    row = prior["internal-id"]
    assert recalled_ids({"recent_task_episodes": [row]}, prior, aliases) == list(aliases.values())
    for wrong in ([dict(row, requested_support_style="proxy")], [dict(row, episode_id="unknown")], [row, row]):
        with pytest.raises(ValueError):
            recalled_ids({"recent_task_episodes": wrong}, prior, aliases)


def test_public_plan_link_preserves_actual_reply_receipt_and_drops_free_text(resident, tmp_path):
    step, _, _, _ = resident
    step(4, 8, "no_app")
    rows = recorded(tmp_path)
    route = next(r for r in rows if r["kind"] == "hourly_intention")
    reply = next(r for r in rows if (r["module"], r["kind"]) == ("app_plan", "response"))
    matched, calls = plan_evidence(rows, route, "R2-P01-D5-H08", {}, {})
    assert matched == []
    assert calls[0]["call"] == "R2-P01-D5-H08-I"
    assert calls[0]["raw_choice"] == "no_app"
    assert calls[0]["raw_reply_sha256"] == sha256(reply["raw"].encode()).hexdigest()
    assert route["raw_choice"]["reason"] not in json.dumps(calls)
    route["executed_choice"] = "habitual_app"
    with pytest.raises(ValueError, match="executed"):
        plan_evidence(rows, route, "R2-P01-D5-H08", {}, {})


def test_missing_plan_due_to_technical_failure_does_not_become_no_app():
    route = {"status": "technical_failure", "accepted_choice": None, "executed_choice": None}
    assert plan_evidence([], route, "R2-P01-D5-H08", {}, {}) == ([], [])
    with pytest.raises(ValueError):
        plan_evidence([], dict(route, executed_choice="no_app"), "R2-P01-D5-H08", {}, {})
