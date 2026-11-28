"""Independently replay the 40 archived appraisal + strategy exchanges without network access."""

import argparse
import asyncio
from collections import Counter
from pathlib import Path
import os
from unittest.mock import patch

from proto.llm_psychology import _extract_json_object
from run_efficacy_penalty_probe import (
    SCORES,
    STAGES,
    check,
    comparison,
    decision,
    digest,
    fingerprint,
    preflight,
    read,
    selected_sources,
    slots,
)
from run_habit_execution_probe import write_json


class RecordedReplies:
    def __init__(self, calls):
        self.calls = calls
        self.cursor = 0

    async def atext_request(self, dialog, **parameters):
        call = self.calls[self.cursor]
        self.cursor += 1
        request = {"messages": dialog, "parameters": parameters}
        check(
            call["request"] == request and call["request_sha256"] == fingerprint(request),
            "Full provider request differs",
        )
        check(call["dispatched"] and call["state"] == "answered", "Historical dispatch not answered")
        return call["raw"]


async def audit(history, run):
    design = read(run / "design.json")
    check(
        digest(history) == design["history_sha256"]
        and digest(run / "experiment_source.zip") == design["source_sha256"],
        "Source archive or history digest differs",
    )
    cases, sources = selected_sources(history)
    check(
        design["order"] == slots() and design["preflight"] == await preflight(cases, sources),
        "Preflight changed",
    )
    summary = read(run / "summary.json")
    ids = set()
    usage = Counter()
    stages = Counter()
    verified = []
    for slot in slots():
        journal = run / "trials" / slot["trial_id"] / "calls.json"
        result = read(journal.with_name("result.json"))
        check(digest(journal) == result["calls_sha256"], "Journal digest changed")
        calls = read(journal)
        transport = RecordedReplies(calls)
        src = sources[slot["case"]]
        with patch.dict(os.environ, {**src["config"], "PROTO_LLM_TRACE_DIR": ""}):
            outcome = await decision(cases[slot["case"]], slot["arm"], src, transport)
        requests = outcome.pop("stage_requests")
        check(
            all(result[k] == v for k, v in {**slot, **outcome}.items()) and len(calls) == transport.cursor,
            "Rescoring changed the recorded action or route",
        )
        check(result["source_episode_ids"] == cases[slot["case"]]["episode_ids"], "Wrong event ledger")
        raw = _extract_json_object(calls[-1]["raw"]) or {}
        native_scores = (
            {k: raw[k] for k in SCORES}
            if all(type(raw.get(k)) in (int, float) and 0 <= raw[k] <= 1 for k in SCORES)
            else None
        )
        check(native_scores == result["raw_scores"], "Raw strategy scores differ from provider answer")
        for stage, digest_key in (
            ("task_appraisal", "appraisal_request_sha256"),
            ("strategy", "strategy_request_sha256"),
        ):
            check(
                result[digest_key] == fingerprint(requests[stage][0]),
                "Incorrect grouping by message identity",
            )
        for k, qs in requests.items():
            check(len(qs) == result["stage_requests"][k], "Stage count differs")
            stages[k] += len(qs)
        check(len(requests) == len(STAGES), "A decision stage was skipped")
        for call in calls:
            check(call["response_id"] not in ids, "Independent trials shared a provider reply")
            ids.add(call["response_id"])
            usage.update(
                {k: call["usage"][k] for k in ("total_tokens", "completion_tokens", "prompt_tokens")}
            )
        verified.append(result)
    check(
        len(ids) == summary["requests"]
        and dict(usage) == summary["provider_usage"]
        and dict(stages) == summary["stage_requests"]
        and comparison(verified) == summary["cases"],
        "Independently replayed results disagree with the summary",
    )
    return dict(
        verified_post_admission_points=len(verified),
        distinct_provider_replies=len(ids),
        provider_usage=dict(usage),
        new_provider_requests=0,
        all_wire_messages_and_actions_verified=True,
        published_summary_sha256=digest(run / "summary.json"),
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("history", type=Path)
    p.add_argument("run", type=Path)
    p.add_argument("receipt", type=Path)
    args = p.parse_args()
    write_json(args.receipt, asyncio.run(audit(args.history, args.run)))
