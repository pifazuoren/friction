"""Direct effect of rule-written psychological prose on strategy for one pending login."""
import argparse
import asyncio
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
from random import Random
from unittest.mock import patch

from frozen_login_value_world import open_value_world, run_value_case
from proto.llm_trace import LLMQueryTrace
from run_habit_execution_probe import digest, write_json
from run_login_value_pairs import MODEL, fingerprint, read_trace, require, run_frozen_study
from run_p03_guidance_pairs import CASE_IDS, SCENARIOS, measure as guidance_measure, statistics

ARMS = ("retained", "removed")
ORDER_SEED = 2026112804
SOURCE_TRIALS = dict(zip(CASE_IDS, ("001", "003")))
REPLAY_MODULES = ("app_needs", "app_plan", "task_appraisal")
ORIGINAL_ORDER = (*REPLAY_MODULES, "strategy", "retry_review")
REPLACEMENTS = (
    ("昨天有人帮也没做成，我还是没底", "昨天有人帮也没做成"),
    (" The experience still felt manageable.", ""),
    (" The experience made the task feel hard to control.", ""),
)
DESCRIPTION = SCENARIOS["available"]


def ablate_dialog(messages):
    # Operate only on already-rendered content. Shortening retrieved memory before
    # truncation would inadvertently supply additional facts to the treatment arm.
    out = deepcopy(messages)
    for msg in out:
        if msg["role"] == "user":
            for old, new in REPLACEMENTS:
                msg["content"] = msg["content"].replace(old, new)
        require(not any(term in msg["content"] for term in
                        ("我还是没底", "The experience made the task feel hard to control",
                         "The experience still felt manageable")), "Unremoved psychological prose")
    return out


def load_sources(source, frozen):
    design = json.loads((source / "design.json").read_bytes())
    require(design["model"] == MODEL and design["frozen_manifest_sha256"] == digest(frozen / "manifest.json"),
            "Different model or frozen baseline")
    require(design["source_sha256"] == digest(source / "experiment_source.zip"), "Changed parent source archive")
    cases = {}
    for case, trial_id in SOURCE_TRIALS.items():
        trial = source / "trials" / trial_id
        row = json.loads((trial / "result.json").read_bytes())
        calls = json.loads((trial / "calls.json").read_bytes())
        rows = read_trace(trial / "trace")
        slot = next(s for s in design["order"] if s["trial_id"] == trial_id)
        require((slot["case"], slot["arm"], slot["repeat"]) == (case, "available", 1),
                "Parent trial did not use the preregistered available-guidance time and repeat")
        require(digest(trial / "calls.json") == row["calls_sha256"], "Parent journal has changed")
        require(all(row[k] == v for k, v in guidance_measure(slot, rows, calls).items()),
                "Parent raw wire replies and execution disagree")
        order = [(e["module"], e["phase"]) for e in rows if e["kind"] == "request"]
        require(order == [(m, "initial") for m in ORIGINAL_ORDER], "Expected historical direct strategy path")
        cases[case] = dict(calls=calls, result=row, calls_sha256=row["calls_sha256"])
    return cases


def schedule(cases, sources):
    selected = {c["id"]: c for c in cases if c["id"] in CASE_IDS}
    require(set(selected) == set(CASE_IDS), "Missing expected review hours")
    rng = Random(ORDER_SEED)
    planned = []
    for rep in range(1, 6):
        keys = list(CASE_IDS)
        rng.shuffle(keys)
        for half in (0, 1):
            for key in keys:
                c = selected[key]
                arm = ARMS[(rep + half + CASE_IDS.index(key)) % 2]
                planned.append(dict(case=key, actor=c["agent_id"], day=c["day"], hour=c["hour"],
                                    target_opportunity_id=c["opportunity_id"], arm=arm, repeat=rep,
                                    trial_id=f"{len(planned)+1:03}", source_trial_id=SOURCE_TRIALS[key],
                                    source_calls_sha256=sources[key]["calls_sha256"]))
            keys.reverse()
    return planned


class BranchTransport:
    """Reuse fixed upstream responses; dispatch the strategy and its consequences independently."""

    def __init__(self, case_id, arm, source, journal):
        self.case_id = case_id
        self.arm = arm
        self.source = source
        self.journal = journal
        self.index = 0
        self.upstream = []

    async def run(self, sim, frozen, case, trace):
        native_request = LLMQueryTrace.request

        async def prepare(query, phase, attempt, **kwargs):
            # Match complete production input to the historical request before
            # applying the treatment. The native trace then sees what is measured.
            index = self.index
            if index < 4 or self.journal is None:
                require(index < len(self.source["calls"]) and query.module == ORIGINAL_ORDER[index]
                        and phase == "initial", "A fixed stage changed route before measurement")
                raw_request = {"messages": kwargs["dialog"], "parameters": {k: v for k, v in kwargs.items() if k != "dialog"}}
                require(raw_request == self.source["calls"][index]["request"],
                        f"Native {query.module} request differs from the selected parent hour")
            if self.arm == "removed":
                kwargs["dialog"] = ablate_dialog(kwargs["dialog"])
            return await native_request(query, phase, attempt, **kwargs)

        with patch.object(LLMQueryTrace, "request", prepare):
            await run_value_case(sim, frozen, case, "location_unknown", self, trace, guidance_condition="available")
        require(self.index >= 4 and len(self.upstream) == 3, "Missing strategy or a fixed upstream response")

    async def atext_request(self, dialog, **parameters):
        index = self.index
        self.index += 1
        if index < 3 or self.journal is None:
            old = self.source["calls"][index]
            if index < 3:
                request = dict(messages=dialog, parameters=parameters)
                self.upstream.append(dict(
                    state="answered", model=old["model"], response_id=old["response_id"], raw=old["raw"],
                    source_trial_id=SOURCE_TRIALS[self.case_id], source_module=REPLAY_MODULES[index],
                    source_request_sha256=old["request_sha256"], request=request, request_sha256=fingerprint(request),
                    dispatched=False, provenance="fixed_parent_response",
                ))
            return old["raw"]
        return await self.journal.atext_request(dialog, **parameters)


def result(slot, trace, live, upstream):
    require(len(upstream) == 3 and all(not r["dispatched"] for r in upstream), "Unexpected upstream network dispatch")
    require(all(r["dispatched"] for r in live), "Missing independent HTTP dispatch")
    row = guidance_measure({**slot, "arm": "available"}, trace, upstream + live)
    row.update(arm=slot["arm"], request_count=len(live), response_ids_sha256=fingerprint([c["response_id"] for c in live]),
               reused_upstream_count=len(upstream))
    native = [r for r in trace if r["kind"] == "request"]
    require([e["module"] for e in native[:4]] == list(ORIGINAL_ORDER[:4]), "Unexpected upstream lineage")
    row["actual_http_by_stage"] = dict(Counter(e["module"] for e in native[3:]))
    return row


def summarize(rows):
    expected = {(c, a, i) for c in CASE_IDS for a in ARMS for i in range(1, 6)}
    require(len(rows) == 20 and {(r["case"], r["arm"], r["repeat"]) for r in rows} == expected,
            "Incomplete narration comparison")
    return dict(arms={a: statistics([r for r in rows if r["arm"] == a]) for a in ARMS},
                cases={c: {a: statistics([r for r in rows if (r["case"], r["arm"]) == (c, a)])
                           for a in ARMS} for c in CASE_IDS})


async def run(args):
    frozen, source, dest = args.frozen_dir.resolve(), args.guidance_dir.resolve(), args.run_dir.resolve()
    sources = load_sources(source, frozen)
    if args.check:
        dest.mkdir(parents=True, exist_ok=False, mode=0o700)
        planned = schedule(json.loads((frozen / "manifest.json").read_bytes())["cases"], sources)
        sample = [s for s in planned if s["repeat"] == 1]
        manifest = json.loads((frozen / "manifest.json").read_bytes())
        receipt = []
        async with open_value_world(frozen, dest / "workspace") as sim:
            for slot in sample:
                case = next(c for c in manifest["cases"] if c["id"] == slot["case"])
                base = sources[slot["case"]]
                replay = BranchTransport(slot["case"], slot["arm"], base, None)
                trace = dest / slot["trial_id"]
                await replay.run(sim, frozen, case, trace)
                events = read_trace(trace)
                require(len(base["calls"]) == replay.index == 5, "Incomplete full offline replay")
                native = [x for x in events if x["kind"] == "request"]
                for req, old in zip(native, base["calls"], strict=True):
                    from proto.llm_trace import _redact
                    msg = old["request"]["messages"]
                    expected = ablate_dialog(msg) if slot["arm"] == "removed" else msg
                    require(req["messages"] == _redact(expected, ()), "Unexpected message in offline replay")
                step = next(x for x in events if x["kind"] == "sample" and x["module"] == "strategy")
                settled = next(x for x in events if x["kind"] == "goal_outcome")
                require(step["draw"] == base["result"]["strategy_draw"] and step["final_weights"] == base["result"]["final_weights"]
                        and step["action"] == base["result"]["strategy"] and settled["operation_started"] is False
                        and settled["outcome_type"] == base["result"]["outcome"], "Historical execution failed to reproduce")
                receipt.append(dict(case=slot["case"], arm=slot["arm"], exchanges=replay.index,
                                    request_hashes=[fingerprint(x["messages"]) for x in native]))
        write_json(dest / "receipt.json", {"http_requests": 0, "replays": receipt})
        return

    async def hour(sim, frozen_dir, case, arm, journal, trace):
        branch = BranchTransport(case["id"], arm, sources[case["id"]], journal)
        await branch.run(sim, frozen_dir, case, trace)
        write_json(trace.parent / "recorded_upstream.json", branch.upstream)

    def measure(slot, trace, calls):
        upstream = json.loads((dest / "trials" / slot["trial_id"] / "recorded_upstream.json").read_bytes())
        return result(slot, trace, calls, upstream)

    await run_frozen_study(args, schedule=lambda cases: schedule(cases, sources), run_case=hour, measure=measure,
                           summarize=summarize, scenarios=dict(retained="original rule-written prose",
                           removed=[dict(original=old, replacement=new) for old, new in REPLACEMENTS]), order_seed=ORDER_SEED)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--frozen-dir", type=Path, required=True)
    cli.add_argument("--guidance-dir", type=Path, required=True)
    cli.add_argument("--run-dir", type=Path, required=True)
    cli.add_argument("--check", action="store_true", help="Replay both arms offline with historical answers")
    asyncio.run(run(cli.parse_args()))
