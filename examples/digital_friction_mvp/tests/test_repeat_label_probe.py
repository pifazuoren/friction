"""Diagnostic fixtures; fake activity here exercises the mask only."""
import json

from check_hourly_choice_evidence import request_payload
from diagnose_repeat_labels import MASK, RETAIN, mask_messages


def messages(statuses):
    history=[dict(hour=i,entry_status=s,active=(i%2==0),task_generated=False,
                  app_context_counts={"communication_social_context":1} if i%2==0 else {})
             for i,s in enumerate(statuses)]
    body=dict(inputs=dict(recent_simulated_bundles=history),actions=["leave_pending","drop_goal@o1"])
    return [dict(role="system",content="leave_pending 表示先留着"),dict(role="user",content=json.dumps(body,ensure_ascii=False))]


def test_masks_only_registered_values_with_no_new_app_or_idle_decisions():
    original=messages([RETAIN,"intention_no_app",RETAIN])
    masked,indices=mask_messages(original)
    assert indices==[0,2] and masked[0]==original[0]
    expected=request_payload(dict(messages=original))
    for i in indices:
        expected["inputs"]["recent_simulated_bundles"][i]["entry_status"]=MASK
    assert request_payload(dict(messages=masked))==expected


def test_empty_exposure_is_an_unchanged_control():
    original=messages(["intention_no_app","intention_habitual_app"])
    masked,indices=mask_messages(original)
    assert indices==[] and masked==original
