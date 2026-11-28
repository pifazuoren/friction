"""The offline presentation test must not accept a changed target, menu or decision as a real execution."""
import json

import pytest

from diagnose_p01_pending import interpret
from test_task_phone import OFFER, replies, run_task, sent, wire


def test_offline_decoding_preserves_the_native_order_failure_and_rejects_other_changes():
    llm = replies("engage_goal@o1@open:"+OFFER["required_channel"])
    run_task(llm)
    reference = sent(llm,1)
    displayed = {**reference, "actions":list(reversed(reference["actions"]))}
    raw = json.dumps(wire("engage_goal@o1@open:"+OFFER["required_channel"], []))
    as_displayed, as_archived, semantic = interpret(raw, displayed, reference)
    assert not as_displayed["valid"] and "menu" in as_displayed["error"]
    assert as_archived["valid"] and semantic["action"] == "engage_goal"
    for changed in ({**displayed,"targets":{"o1":"other"}}, {**displayed,"actions":2*displayed["actions"]}):
        with pytest.raises(ValueError, match="original menu"):
            interpret(raw, changed, reference)
    _, _, invalid = interpret(json.dumps(wire("engage_goal@nonexistent", [])), displayed, reference)
    assert not invalid["valid"]
