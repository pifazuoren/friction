"""Run 36 independent known/unknown-location decisions through the native resident's hour."""
import argparse
import asyncio
from collections import Counter
import fcntl
from getpass import getpass
from hashlib import sha256
import json
import os
from pathlib import Path
from random import Random
from types import SimpleNamespace
from zipfile import ZipFile

from check_social_memory_run import request_packet
from proto.llm_trace import LLMRunInterrupted, _redact
from proto.paired_random import PairedRandomProvider
from proto.runtime import SCHEDULED_LOGIN_SCENARIOS
from run_habit_execution_probe import digest, write_json
from run_hourly_strategy_factorial import archive_source
from run_strategy_memory_pairs import ENDPOINT, MODEL


ARMS = ("location_known", "location_unknown")
ORDER_SEED = 20261128


def require(ok, message):
    if not ok:
        raise LLMRunInterrupted(message)


def fingerprint(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(raw.encode()).hexdigest()


def schedule(cases):
    by_id = {case["id"]: case for case in cases}
    require(len(by_id) == 6 and Counter(c["agent_id"] for c in cases) == {1: 2, 2: 2, 3: 2},
            "Expected six distinct frozen opportunities from three residents")
    rng = Random(ORDER_SEED)
    slots = []
    # Both prompts start first equally often. A second pass sends the other
    # arm after all six residents/times have had one independent decision.
    for repeat in range(1, 4):
        keys = sorted(by_id)
        rng.shuffle(keys)
        first = {key: i % 2 for i, key in enumerate(keys)}
        for phase in (0, 1):
            rng.shuffle(keys)
            for key in keys:
                case = by_id[key]
                slots.append(dict(case=key, actor=case["agent_id"], day=case["day"], hour=case["hour"],
                                  target_opportunity_id=case["opportunity_id"], repeat=repeat,
                                  arm=ARMS[(first[key] + phase) % 2], trial_id=f"{len(slots)+1:03d}"))
    return slots


class Journal:
    """Each independent case keeps its own responses and wire attempts for restart."""
    configs = [SimpleNamespace(model=MODEL)]

    def __init__(self, http, credential, path):
        self.http = http
        self.credential = credential
        self.path = path
        self.cursor = 0
        self.calls = json.loads(path.read_bytes()) if path.exists() else []

    async def atext_request(self, dialog, **parameters):
        self.cursor += 1
        request = {"messages": dialog, "parameters": parameters}
        require(set(parameters) <= {"temperature", "max_tokens", "timeout", "retries", "response_format",
                                    "top_p", "frequency_penalty", "presence_penalty"},
                "An unexpected provider parameter was requested")
        require(self.cursor <= 24, "A single resident hour exceeded its provider call budget")
        if self.cursor <= len(self.calls):
            existing = self.calls[self.cursor-1]
            require(existing["request"] == request, "An interrupted case's input changed")
            require(existing["state"] == "answered", "Interrupted dispatch must be reconciled before rerunning this case")
            return existing["raw"]
        body = {k: v for k, v in parameters.items() if k not in ("timeout", "retries")}
        body.update(model=MODEL, messages=dialog, stream=False)
        row = dict(request=request, request_sha256=fingerprint(request), state="dispatching", dispatched=False)
        self.calls.append(row)
        write_json(self.path, self.calls)
        # httpx performs no automatic retries; each POST is recorded before network IO.
        row["dispatched"] = True
        write_json(self.path, self.calls)
        try:
            response = await self.http.post(ENDPOINT + "chat/completions", json=body,
                                            headers={"Authorization": "Bearer " + self.credential},
                                            timeout=parameters.get("timeout", 60))
            response.raise_for_status()
            data = response.json()
            raw = data["choices"][0]["message"]["content"]
            require(data["model"] == MODEL and isinstance(raw, str) and data.get("id"), "Invalid GLM provider reply")
        except Exception as exc:
            row.update(state="error", error_type=type(exc).__name__,
                       http_status=getattr(getattr(exc, "response", None), "status_code", None))
            write_json(self.path, self.calls)
            raise LLMRunInterrupted(f"Provider dispatch did not return a verified answer ({row['error_type']})") from None
        row.update(state="answered", raw=raw, model=data["model"], response_id=data["id"], usage=data.get("usage"),
                   finish_reason=data["choices"][0].get("finish_reason"))
        write_json(self.path, self.calls)
        return raw


def read_trace(directory):
    files = sorted(directory.glob("*.jsonl"))
    require(len(files) == 1, "Expected one local native resident trace per fork")
    return [json.loads(line) for line in files[0].read_text().splitlines()]


def measured(slot, rows, calls, *, description=None):
    sent = [r for r in rows if r["kind"] == "request"]
    replies = {r["call_id"]:r for r in rows if r["kind"] == "response"}
    require(len(sent) == len(calls) == len(replies), "Native trace and independent provider exchanges disagree")
    for logged, wire in zip(sent, calls):
        require(wire["state"] == "answered" and wire["model"] == logged["model"] == MODEL
                and logged["messages"] == _redact(wire["request"]["messages"], ())
                and replies[logged["call_id"]]["raw"] == _redact(wire["raw"], ()),
                "Native trace did not send or receive the audited exchange")
    def one(module, kind):
        filtered = [r for r in rows if r["module"] == module and r["kind"] == kind and r.get("agent_id") == slot["actor"]]
        require(len(filtered) <= 1, f"Ambiguous {module}/{kind}")
        return filtered[0] if filtered else {}
    route = one("hourly_intention", "hourly_intention")
    require(route and (route["talkingdata_day"], route["hour"]) == (slot["day"], slot["hour"]),
            "Missing or misattributed native hourly route")
    decision = one("task", "decision")
    outcome = one("hourly_intention", "goal_outcome")
    strategy = one("strategy", "sample")
    result_sample = one("outcome", "sample")

    def parsed(module):
        values = [r for r in rows if r["module"] == module and r["kind"] == "parse" and r.get("parsed")]
        return values[-1]["parsed"] if values else {}

    def first(module):
        values = [r for r in rows if r["kind"] == "request" and r["module"] == module and r["phase"] == "initial"]
        require(len(values) <= 1, f"Duplicate {module} initial request")
        return values[0] if values else None

    sentence = description if description is not None else SCHEDULED_LOGIN_SCENARIOS[slot["arm"]]
    exposures = {}
    common = {}
    for module in ("app_needs", "app_plan", "task_appraisal", "strategy", "retry_review"):
        req = first(module)
        if not req:
            continue
        text = "\n".join(m["content"] for m in req["messages"])
        exposures[module] = sentence in text
        if module in ("app_needs", "app_plan"):
            require(exposures[module], f"{module} did not receive the focal information value")
            observed = request_packet(req)["inputs"]
            common[module] = fingerprint(json.dumps(observed, sort_keys=True, ensure_ascii=False).replace(sentence, "<current value>"))
    entered = route.get("executed_choice") in {"engage_goal", "continue_goal"}
    route_failed = bool(route["technical_failure"])
    failed = route_failed or decision.get("status") == "technical_failure"
    focal = None if route_failed else entered and route.get("opportunity_id") == slot["target_opportunity_id"]
    require(entered == bool(route["task_started"]), "Task route and entry disagree")
    if entered and not failed:
        require(decision and outcome and outcome["episode_id"] == decision["episode_id"], "No native settlement after entry")
    if entered and route["opportunity_id"] == slot["target_opportunity_id"]:
        require(all(exposures.get(m) for m in ("task_appraisal", "strategy")) or failed,
                "The focal value was lost before appraisal or strategy")
        require(exposures.get("retry_review", True), "The focal value was lost at retry")
    for mod in ("app_needs","app_plan"):
        require(mod in common or failed, "Valid hour missing Needs or Plan")
    parsed_appraisal = parsed("task_appraisal")
    scores = parsed("strategy")
    if strategy:
        require(strategy.get("opportunity_id") == route.get("opportunity_id")
                and strategy.get("decision_index") == route.get("decision_index"), "Inconsistent sample identity")
        for module, sample in (("strategy",strategy), ("outcome",result_sample)):
            if sample:
                provider = PairedRandomProvider(101)
                expected = provider.rng(strategy["paired_profile_id"], route["opportunity_id"],
                                        route["decision_index"], module).random()
                require(sample.get("environment_pair_seed") == 101 and sample["draw"] == expected,
                        f"Incorrect {module} draw for designated case and decision index")
    return dict(**slot, hourly_action=route.get("executed_choice"), chosen_opportunity_id=route.get("opportunity_id"),
                target_entered=focal,
                operation_started=False if focal is False else (None if failed else outcome["operation_started"]),
                strategy=decision.get("action"), outcome=decision.get("outcome"), help_used=decision.get("help_used"),
                requested_strategy=decision.get("requested_strategy_type",decision.get("requested_action")),
                support_request_id=decision.get("support_request_id") or None,
                support_delivery_status=decision.get("support_delivery_status",outcome.get("support_delivery_status")),
                retry_review=decision.get("retry_review"),
                technical_failure=failed, route_status=route["status"], needs=parsed("app_needs").get("need_pressures"),
                appraisal={k:v for k,v in parsed_appraisal.items() if isinstance(v, (int, float))},
                raw_strategy_scores={k:scores[k] for k in ("attempt_self_score","seek_help_score","avoid_score") if k in scores} or None,
                strategy_source=decision.get("strategy_source"), strategy_status=decision.get("strategy_status"),
                rule_weights=decision.get("rule_weights"), llm_weights=decision.get("llm_weights"),
                final_weights=strategy.get("final_weights"), strategy_draw=strategy.get("draw"), outcome_draw=result_sample.get("draw"),
                paired_seed=strategy.get("environment_pair_seed"), decision_index=strategy.get("decision_index"),
                needs_plan_normalized_observation=common, focal_facts_in_request=exposures,
                requests_by_module=dict(Counter(r["module"] for r in rows if r["kind"] == "request")),
                request_count=len(calls), response_ids_sha256=fingerprint([r["response_id"] for r in calls]))


def aggregate(results):
    require(len(results) == 36, "Expected 36 frozen decisions")
    identities = {(r["case"],r["arm"],r["repeat"]) for r in results}
    cases = {r["case"] for r in results}
    require(len(cases) == 6 and identities == {(c,a,i) for c in cases for a in ARMS for i in range(1,4)},
            "Missing or duplicate case/arm/repeat")
    for case in {r["case"] for r in results}:
        selected = [r for r in results if r["case"] == case]
        for module in ("app_needs","app_plan"):
            hashes = {r["needs_plan_normalized_observation"][module] for r in selected if module in r["needs_plan_normalized_observation"]}
            require(len(hashes) <= 1, f"The baseline {module} observation varied in {case}")
        for mechanism in ("strategy_draw","outcome_draw"):
            draws = {}
            for r in selected:
                if r[mechanism] is None:
                    continue
                key = (r["chosen_opportunity_id"],r["decision_index"])
                require(r["paired_seed"] == 101 and r[mechanism] == draws.setdefault(key,r[mechanism]),
                        "Paired environmental draw changed across identical opportunities and decision counts")

    def statistics(rows):
        return {"n":len(rows),"valid":sum(not r["technical_failure"] for r in rows),
                "plan":dict(Counter(r["hourly_action"] or "technical_failure" for r in rows)),
                "focal_task_entries":sum(r["target_entered"] is True for r in rows),
                "unmeasured_entries":sum(r["target_entered"] is None for r in rows),
                "actual_operations":sum(r["operation_started"] is True for r in rows),
                "unmeasured_operations":sum(r["operation_started"] is None for r in rows),
                "outcomes":dict(Counter(r["outcome"] for r in rows if r["outcome"])),
                "requests":sum(r["request_count"] for r in rows)}
    return {"arms":{a:statistics([r for r in results if r["arm"]==a]) for a in ARMS},
            "cases":{c:{a:statistics([r for r in results if (r["case"],r["arm"])==(c,a)]) for a in ARMS}
                     for c in sorted({r["case"] for r in results})}}


async def run(args):
    from frozen_login_value_world import run_value_case

    await run_frozen_study(
        args, schedule=schedule, run_case=run_value_case, measure=measured, summarize=aggregate,
        scenarios={arm: SCHEDULED_LOGIN_SCENARIOS[arm] for arm in ARMS}, order_seed=ORDER_SEED,
    )


async def run_frozen_study(args, *, schedule, run_case, measure, summarize, scenarios, order_seed):
    """Journal independent decision hours against a previously certified set of native snapshots."""
    os.umask(0o077)
    from frozen_login_value_world import open_value_world
    import httpx
    frozen = args.frozen_dir.resolve()
    out = args.run_dir.resolve()
    out.mkdir(exist_ok=True, parents=True)
    with (out/"run.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        manifest = json.loads((frozen/"manifest.json").read_bytes())
        check = json.loads((frozen/"aa-verified.json").read_bytes())
        require(not check["provider_requests"] and {r["id"]:r["state_sha256"] for r in check["cases"]} ==
                {c["id"]:c["state_sha256"] for c in manifest["cases"]}, "A/A verification differs from case manifest")
        cases = {c["id"]:c for c in manifest["cases"]}
        planned = schedule(manifest["cases"])
        design = dict(model=MODEL, order_seed=order_seed, frozen_manifest_sha256=digest(frozen/"manifest.json"), order=planned,
                      needs_sees_actionable_tasks=True, scenarios=scenarios)
        design_path = out/"design.json"
        archive = out/"experiment_source.zip"
        if design_path.exists():
            design["source_sha256"] = digest(archive)
            require(design==json.loads(design_path.read_bytes()), "Study definition, checkpoint, or model changed")
            with ZipFile(archive) as z:
                for name in z.namelist():
                    require(z.read(name)==(Path(__file__).resolve().parent/name).read_bytes(), f"Source changed since dispatch: {name}")
        else:
            design["source_sha256"] = archive_source(out)
            write_json(design_path, design)
        results, response_ids = [], set()
        print("Private run:",out,flush=True)
        credential = os.environ.get("ZHIPUAI_API_KEY") or os.environ.get("LLM_API_KEY") or getpass("智谱 API Key（隐藏输入）：")
        require(bool(credential.strip()), "Missing credential")
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as http, open_value_world(frozen,out/"workspace") as sim:
            for slot in planned:
                point = out/"trials"/slot["trial_id"]
                point.mkdir(parents=True,exist_ok=True)
                path = point/"result.json"
                journal = Journal(http, credential.strip(), point/"calls.json")
                if path.exists():
                    row = json.loads(path.read_bytes())
                    require(all(row[k]==v for k,v in slot.items()) and row["calls_sha256"]==digest(journal.path),
                            "Archived result and actual calls disagree")
                else:
                    trace = point/"trace"
                    if trace.exists():
                        backup = point/"previous-traces"; backup.mkdir(exist_ok=True)
                        trace.rename(backup/str(len(list(backup.iterdir()))+1))
                    trace.mkdir(mode=0o700)
                    await run_case(sim, frozen, cases[slot["case"]], slot["arm"], journal, trace)
                    require(journal.cursor == len(journal.calls), "Unused responses after restoring a trial")
                    row = measure(slot,read_trace(trace),journal.calls)
                    row["calls_sha256"] = digest(journal.path)
                    write_json(path,row)
                ids = [r["response_id"] for r in journal.calls]
                require(len(ids)==len(set(ids)) and not response_ids.intersection(ids), "Provider reply reused across independent decisions")
                response_ids.update(ids)
                results.append(row)
                print(f"{slot['trial_id']}/{len(planned):03} {slot['case']} {slot['arm']} #{slot['repeat']} {row['hourly_action']} {row['request_count']}",flush=True)
        summary = summarize(results)
        summary["http_requests"] = len(response_ids)
        write_json(out/"trials.json", results)
        write_json(out/"summary.json", summary)
        print(f"{len(planned)} points completed, HTTP requests:",len(response_ids), flush=True)


if __name__ == "__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--frozen-dir",required=True,type=Path)
    cli.add_argument("--run-dir",required=True,type=Path)
    asyncio.run(run(cli.parse_args()))
