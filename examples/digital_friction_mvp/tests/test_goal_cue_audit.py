from copy import deepcopy

from check_hourly_intention_run import check_recall_cue_sources


def test_recall_must_match_previous_saved_channel_use():
    channel = "public_service_context"
    states = [{"proto_app_entry_rollout_rows_json": [{"talkingdata_day": 4, "hour": 9,
               "app_context_counts": {channel: 1}, "entry_status": "intention_habitual_app"}]}]
    cue = {"kind": "own_recent_channel_use", "sim_hour": 82, "opportunity_id": "earlier",
           "channel": channel, "openings": 1, "activity_sim_hour": 81}
    route = {"kind": "hourly_intention", "module": "hourly_intention", "talkingdata_day": 4, "hour": 10,
             "previous_activity": {"choice": "habitual_app", "sim_hour": 81, "app_context_counts": {channel: 1}},
             "goal_cues": [cue], "visible_opportunities": [
                 {"opportunity_id": "earlier", "status": "no_reminder", "required_channel": channel, "recall_cues": [cue]}]}
    issues = []
    check_recall_cue_sources(states, [route], issues)
    assert issues == []
    wrong = deepcopy(route)
    wrong["goal_cues"][0]["openings"] = 2
    check_recall_cue_sources(states, [wrong], issues)
    assert any("matching source" in issue for issue in issues)
