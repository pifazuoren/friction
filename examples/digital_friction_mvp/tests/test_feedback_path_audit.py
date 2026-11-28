import json

import pytest

from audit_feedback_paths import SCORES, accepted_judgment


def history(source, scores):
    values = dict(zip(SCORES, scores))
    raw = {**values, "judge_confidence": 0.5}
    records = [
        dict(
            kind="request",
            module="strategy",
            phase="initial",
            call_id="one",
            messages=[{"role": "user", "content": "{}"}],
        ),
        dict(
            kind="response",
            module="strategy",
            phase="initial",
            call_id="one",
            raw=json.dumps(raw),
        ),
        dict(
            kind="parse",
            module="strategy",
            phase="initial",
            call_id="one",
            status="ok",
            parsed=raw,
        ),
    ]
    weights = {"attempt_self": 0.3, "seek_help_then_attempt": 0.3, "avoid": 0.4}
    stored = {
        **values,
        "source": source,
        "status": "low_confidence" if source.startswith("rule_") else "ok",
        "final_weights": weights,
        "rule_weights": dict(weights),
        "llm_weights": dict(zip(weights, scores)),
    }
    return records, stored


def test_low_confidence_keeps_original_scores_separate_from_applied_rule_weights():
    records, stored = history("rule_fallback_low_confidence", (0.0, 0.5, 0.5))
    _, result = accepted_judgment(records, "strategy", stored, SCORES)
    assert result["valid_scores"] is None
    assert result["unadopted_replies"][0]["reported"]["seek_help_score"] == 0.5
    stored["final_weights"]["avoid"] = 0.5
    with pytest.raises(ValueError, match="altered strategy weights"):
        accepted_judgment(records, "strategy", stored, SCORES)


def test_edited_score_is_detected_even_if_parsed_trace_and_sqlite_agree():
    records, stored = history("hybrid_blended", (0.0, 0.5, 0.5))
    records[-1]["parsed"]["avoid_score"] = stored["avoid_score"] = 1
    with pytest.raises(ValueError, match="Changed strategy score"):
        accepted_judgment(records, "strategy", stored, SCORES)
