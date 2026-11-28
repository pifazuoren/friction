import asyncio
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from probe_frozen_hourly_branches import SEED, VERSION, branch_kwargs, comparable_messages, design, rehearse, select_windows
from probe_hourly_intention import DAY, ENVIRONMENT, PROFILE, SIM_HOUR, TICK, load_history, login_offer
from select_phone_habit_cases import canonical, sha


def frozen_panel():
    bases = {}
    for agent in range(1, 9):
        habits = load_history(None, selected_rank=agent).habits
        _, ledger, _ = login_offer(scene="S1", profile_id=agent)
        state = dict(agent_id=agent, selected_rank=agent, stable_profile={**PROFILE, "age": 64 + agent},
                     task_window=ledger.visible(SIM_HOUR), environment=ENVIRONMENT, simulation_day=DAY,
                     tick_seconds=TICK, clock_hour=9, active_replay_days=habits["active_by_hour"]["9"]["active"],
                     paired_environment_seed=SEED,
                     boundary=dict(helplessness_score=47, trust_in_apps=55, avoidance_tendency=51,
                                   proto_day4_replay_snapshot=dict(device_id=str(agent), app_entry_habit_memory=habits)),
                     settled_facts=[dict(episode_id=f"archived-{agent}", task_id="prior-task", day=1, tick_seconds=3600,
                                         task_family="account_login_verification", outcome_type="success_with_help",
                                         strategy_type="seek_help_then_attempt", help_used=True)])
        bases[str(agent)] = dict(state=state, sha256=sha(canonical(state)))
    return dict(version=VERSION, source_run="fixture", bases=bases, cases=design(bases))


def test_window_selection_requires_distinct_residents_and_uses_only_the_first_three_days():
    class Replay:
        def bundle_for_device(self, *, device_id, talkingdata_day, hour):
            assert talkingdata_day in (1, 2, 3) and 6 <= hour <= 22
            return SimpleNamespace(active=talkingdata_day <= int(device_id) // 2)

    cohort = [dict(agent_id=n, device_id=str(n), selected_rank=n) for n in reversed(range(8))]
    assert [(p["agent_id"], h) for p, h in select_windows(cohort, Replay())] == [(n, 12) for n in range(8)]
    with pytest.raises(ValueError, match="per activity stratum"):
        select_windows(cohort[:-1], Replay())


def test_each_cell_restores_independent_objects_and_refuses_changed_baseline_or_schedule():
    panel = frozen_panel()
    case = panel["cases"][0]
    base = panel["bases"][str(case["agent_id"])]
    branch = branch_kwargs(base, case)
    branch["recent_task_episodes"][0]["outcome_type"] = "changed"
    branch["habit_memory"].clear()
    fresh = branch_kwargs(base, case)
    assert fresh["recent_task_episodes"][0]["outcome_type"] == "success_with_help"
    assert fresh["habit_memory"]["total_hours_seen"] == 72
    base["state"]["stable_profile"]["age"] += 1
    with pytest.raises(ValueError, match="baseline hash"):
        branch_kwargs(base, case)
    panel["cases"].pop()
    with pytest.raises(ValueError, match="schedule"):
        asyncio.run(rehearse(panel))


def test_persisted_panel_replays_pairs_and_detects_off_treatment_changes_in_actual_messages():
    panel = json.loads(json.dumps(frozen_panel()))
    report = asyncio.run(rehearse(panel))
    assert [report[k] for k in ("rehearsed_hours", "captured_messages", "paired_comparisons", "online_requests")] == [96, 192, 48, 0]
    row = report["cases"][0]
    assert any(e["episode_id"] == f'archived-{row["agent_id"]}' for e in row["input_packet"]["recent_task_episodes"])
    changed = deepcopy(row["requests"])
    changed[1]["messages"][0]["content"] += "You should avoid."
    assert comparable_messages(changed, row) != row["masked_messages_sha256"]
    changed[1]["messages"][0]["content"] += "Controlled offline reply."
    with pytest.raises(ValueError, match="Diagnostic label"):
        comparable_messages(changed, row)
    wrong = {**row, "condition": "failure" if row["condition"] == "success" else "success"}
    with pytest.raises(ValueError, match="Wrong prescribed experience"):
        comparable_messages(row["requests"], wrong)
