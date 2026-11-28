import json

import pytest

from check_day3_unchanged_branch import compare


def test_same_model_replies_cannot_hide_a_changed_executed_action(tmp_path):
    for name, role, world, replies in [
        ("a", "record", "PROTO_CAPTURE_DAY3", "PROTO_BRANCH_RECORD_REPLIES"),
        ("b", "replay", "PROTO_RESUME_DAY3", "PROTO_BRANCH_REPLAY_REPLIES"),
    ]:
        folder = tmp_path / name
        (folder / "trace").mkdir(parents=True)
        cfg = {"settings": {"STAGE_DAYS": "7", world: "/test/day3.json", replies: "/test/responses.jsonl"},
               "cohort": [{"agent_id": 1}]}
        (folder / "resolved_config.json").write_text(json.dumps(cfg))
        receipt = {"mode": role, "records_sha256": "same", "verified_model_exchanges": 192}
        (folder / "day4_model_replies.json").write_text(json.dumps(receipt))
        rows = [{"simulation_day": d, "agent_id": 1, "hour": h, "group_id": name, "tick_id": name + str(h),
                 "module": "hourly_intention", "kind": "hourly_intention", "executed_choice": "no_app"}
                for d in range(3, 7) for h in range(24)]
        file = folder / "trace" / "hourly.jsonl"
        file.write_text("\n".join(map(json.dumps, rows)))
    a, b = tmp_path / "a", tmp_path / "b"
    assert compare(a, b)["matched_hours"] == 96
    rows[70]["executed_choice"] = "engage_goal"
    file.write_text("\n".join(map(json.dumps, rows)))
    with pytest.raises(ValueError, match="differing trace groups"):
        compare(a, b)
    file.write_text("\n".join(map(json.dumps, rows[1:])))
    with pytest.raises(ValueError, match="Missing or duplicated"):
        compare(a, b)
