"""Independent P03 native forks for goal continuity. The identical, historical upstream Needs reply is held fixed."""
import argparse
import asyncio
from collections import Counter
import fcntl
import os
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

from check_frozen_goal_continuity import CASES, run_cases
from check_social_memory_run import request_packet
from frozen_login_value_world import EXAMPLE, _events, _read, open_value_world, run_value_case
from proto.branch_replies import BranchReplies
from proto.llm_trace import LLMRunInterrupted
from run_frozen_phone_policy import BudgetJournal, archive_source, exports, manifest_and_certificate, measure, verify_source
from run_habit_execution_probe import digest, write_json
from run_login_value_pairs import MODEL, fingerprint, read_trace, require


ARMS = ("single","persistent")
SCHEDULE = (
    (1,0,0),(1,1,1),(1,0,1),(1,1,0),
    (2,1,0),(2,0,1),(2,1,1),(2,0,0),
)
BUDGET = 40


def slots():
    return [dict(trial=f"{i:02d}",repeat=r,case=CASES[c],arm=ARMS[a])
            for i,(r,c,a) in enumerate(SCHEDULE,1)]


def load_inputs(frozen):
    manifest = manifest_and_certificate(frozen)
    cases = {c["id"]:c for c in manifest["cases"] if c["id"] in CASES}
    tape = Path(manifest["study"]) / "answers.jsonl"
    require(digest(tape) == manifest["tape_sha256"] and len(cases) == 2, "Invalid frozen source")
    return manifest,cases,tape


async def disabled(*args,**kwargs):
    raise AssertionError("Provider disabled in preflight")


class PlanReached(LLMRunInterrupted):
    pass


class FixedNeeds:
    configs = [SimpleNamespace(model=MODEL)]

    def __init__(self, first, journal=None):
        self.first = first
        self.journal = journal
        self.reused = 0
        self.plan_input = None

    async def atext_request(self, dialog, **parameters):
        request = {"messages":dialog, "parameters":parameters}
        if not self.reused:
            require(request == self.first["request"], "Needs changed; this upstream response cannot be reused")
            self.reused += 1
            return self.first["reply"]
        if self.plan_input is None:
            self.plan_input = request
        if self.journal is None:
            raise PlanReached("Preflight captured the first Plan without requesting a new answer")
        return await self.journal.atext_request(dialog,**parameters)


def choices(case,tape_path,clock):
    tape = BranchReplies(tape_path,replay=True,clock=clock,original=disabled)
    matching = {key:r for key,r in tape.saved.items() if (r["agent_id"],r["day"],r["tick"]) ==
                (case["agent_id"],case["day"]-1,case["hour"]*3600+1)}
    first = next(iter(matching.values()))
    require("app" in str(first["request"]["messages"]).lower(), "Unexpected historical upstream packet")
    return tape, matching, first


def menu_receipt(request):
    packet = request_packet(request)
    inputs = packet["inputs"]
    return dict(request_sha256=fingerprint(request),targets=packet["targets"],actions=packet["actions"],
                available=[o["opportunity_id"] for o in inputs["available_opportunities"]],
                goal=(inputs["current_intention"] or {}).get("goal_id"),
                recorded_visits=(inputs["current_intention"] or {}).get("last_episode_ids",[]))


async def preflight(frozen,out):
    manifest,cases,tape_path = load_inputs(frozen)
    scenarios = run_cases(frozen)
    archive_source(out)
    with ZipFile(out/"experiment_source.zip","a") as archive:
        for name in ("check_frozen_goal_continuity.py","run_frozen_goal_continuity.py"):
            archive.write(EXAMPLE/name,name)
    result = {}
    async with open_value_world(frozen,out/"check-world") as sim:
        for name,case in cases.items():
            result[name] = {}
            for arm in ARMS:
                os.environ.update(PROTO_GOAL_CONTINUITY=arm,PROTO_TASK_PHONE_POLICY="combined")
                path = out/"preflight"/name/arm
                tape,matching,first = choices(case,tape_path,sim.environment.get_datetime)
                if arm == "single":
                    await run_value_case(sim,frozen,case,"original",SimpleNamespace(atext_request=tape.request),path)
                    require(tape.used == set(matching), "Original branch no longer matches all historical requests")
                    actual, archived = _events(path,case), _events(Path(manifest["control"])/"trace",case)
                    require(len(actual)==len(archived) and all({k:v.get(k) for k in old}==old
                            for v,old in zip(actual,archived,strict=True)), "Original execution changed")
                    trace = read_trace(path)
                    initial = [r for r in trace if r["kind"]=="request"]
                    require([r["module"] for r in initial[:2]] == ["app_needs","app_plan"],"Unexpected request order")
                    second = list(matching.values())[1]["request"]
                    record = menu_receipt(second)
                    record["strict_replay_calls"] = len(matching)
                else:
                    only_needs = FixedNeeds(first)
                    try:
                        await run_value_case(sim,frozen,case,"original",only_needs,path)
                    except PlanReached:
                        pass
                    require(only_needs.reused == 1 and only_needs.plan_input is not None, "Missing treatment Plan")
                    rows = [r for r in read_trace(path) if r["kind"]=="request"]
                    require([r["module"] for r in rows] == ["app_needs","app_plan"], "Preflight passed wrong boundary")
                    record = menu_receipt(only_needs.plan_input)
                result[name][arm] = record
            old,new = [result[name][arm] for arm in ARMS]
            expected = 2 if name==CASES[1] else 1
            require(old["goal"]==new["goal"] and len(old["targets"])==1 and len(new["targets"])==expected,
                    "P1 did not expose exactly the expected goals")
    verify_source(out/"experiment_source.zip")
    write_json(out/"preflight.json",dict(provider_requests=0,scenarios=scenarios,menus=result,order=slots(),
               max_http=BUDGET,model=MODEL,source_sha256=digest(out/"experiment_source.zip"),
               frozen_sha256=digest(frozen/"manifest.json")))


def assess(case,arm,rows,activity,calls,first,plan_digest):
    historic = dict(dispatched=True,state="answered",model=MODEL,request_sha256=fingerprint(first["request"]),
                    request=first["request"],raw=first["reply"])
    common = measure(case,arm,rows,activity,[historic,*calls])
    require(calls and calls[0]["request_sha256"] == plan_digest, "Initial Plan differed from sealed case")
    final = [r for r in rows if r["kind"]=="goal_outcome"]
    samples = {r["module"]:dict(draw=r["draw"],action=r.get("action"),weights=r.get("final_weights"))
               for r in rows if r["kind"]=="sample" and "draw" in r}
    require(not common["entered"] or len(final)==1, "Entered goal had no recorded settlement")
    keep = ("outcome_type","episode_id","goal_id","operation_attempt_count","support_delivery_status","retry_review")
    return dict(choice=common["choice"],entered=common["entered"],operation_started=common["operation_started"],
                technical_failure=common["technical_failure"],accepted_choice=common["accepted_choice"],
                activity=common["activity"],memory_event_ids=common["memory_event_ids"],samples=samples,
                settlement={k:final[0].get(k) for k in keep} if final else None,
                upstream_historical_needs_sha256=historic["request_sha256"],live_plan_sha256=plan_digest)


async def online(frozen,out):
    import httpx
    credential=os.environ.get("ZHIPUAI_API_KEY")
    require(credential,"Missing ZHIPUAI_API_KEY")
    manifest,cases,tape_path = load_inputs(frozen)
    verify_source(out/"experiment_source.zip")
    sealed = _read(out/"preflight.json")
    require(sealed["order"]==slots() and sealed["max_http"]==BUDGET and sealed["provider_requests"]==0
            and len(sealed["scenarios"]["checks"])>=6 and sealed["source_sha256"]==digest(out/"experiment_source.zip")
            and sealed["frozen_sha256"]==digest(frozen/"manifest.json"),"Preflight or source changed")
    spent = sum(c["dispatched"] for p in (out/"trials").glob("*/calls.json") for c in _read(p))
    budget = {"remaining":BUDGET-spent}
    results,ids,usage = [], set(), Counter()
    native_world = out / f"live-world-{len(list(out.glob('live-world-*')))+1}"
    async with httpx.AsyncClient(trust_env=False,follow_redirects=False) as http, open_value_world(frozen,native_world) as sim:
        for slot in slots():
            arm,case = slot["arm"],cases[slot["case"]]
            path = out/"trials"/slot["trial"]
            path.mkdir(parents=True,exist_ok=True)
            os.environ.update(PROTO_GOAL_CONTINUITY=arm,PROTO_TASK_PHONE_POLICY="combined")
            _,_,first = choices(case,tape_path,sim.environment.get_datetime)
            journal = BudgetJournal(http,credential,path/"calls.json",budget)
            transport = FixedNeeds(first,journal)
            trace = path/"trace"
            if not (path/"result.json").exists():
                if trace.exists():
                    trace.rename(path/f"interrupted-trace-{len(list(path.glob('interrupted-trace-*')))+1}")
                await run_value_case(sim,frozen,case,"original",transport,trace)
                require(journal.cursor==len(journal.calls) and transport.reused==1, "Unmeasured resident exchange")
                write_json(path/"export.json",await exports(sim,case))
            plan_digest = sealed["menus"][case["id"]][arm]["request_sha256"]
            row = {**slot,**assess(case,arm,read_trace(trace),_read(path/"export.json"),journal.calls,first,plan_digest),
                   "calls_sha256":digest(path/"calls.json")}
            if (path/"result.json").exists():
                require(_read(path/"result.json")==row,"Changed stored trial")
            else:
                write_json(path/"result.json",row)
            results.append(row)
            for call in journal.calls:
                require(call["response_id"] not in ids and "total_tokens" in call["usage"],"Reused independent answer or missing usage")
                ids.add(call["response_id"])
                usage.update({k:call["usage"][k] for k in ("prompt_tokens","completion_tokens","total_tokens")})
            print(slot["trial"],case["id"],arm,row["choice"],len(ids),flush=True)
    verify_source(out/"experiment_source.zip")
    write_json(out/"summary.json",dict(model=MODEL,complete=len(results)==len(slots()),http_requests=len(ids),
               token_usage=dict(usage),historical_needs_count=len(results),results=results,menus=sealed["menus"],
               scenarios=sealed["scenarios"],source_sha256=sealed["source_sha256"],frozen_sha256=sealed["frozen_sha256"]))


if __name__ == "__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action",choices=("preflight","online"))
    cli.add_argument("frozen",type=Path)
    cli.add_argument("out",type=Path)
    args=cli.parse_args()
    os.umask(0o077)
    out=args.out.resolve()
    out.mkdir(parents=True,exist_ok=True)
    with (out/"run.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        asyncio.run((preflight if args.action=="preflight" else online)(args.frozen.resolve(),out))
