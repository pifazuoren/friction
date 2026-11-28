"""Measure the next appraisal and sampled strategy given an already admitted, historical login."""
import argparse
import asyncio
from collections import Counter, defaultdict
import fcntl
from itertools import combinations
import json
import os
import re
from pathlib import Path
from random import Random
from statistics import mean
from unittest.mock import patch
from zipfile import ZipFile

import httpx

from check_social_memory_run import request_packet
from probe_strategy_memory_pair import _PairedDraw
from proto.attempt_strategy import choose_attempt_strategy, compute_rule_strategy_weights
from proto.llm_psychology import resolve_strategy_deliberation, resolve_task_appraisal
from proto.models import DigitalTask
from proto.outcome_model import support_quality_from_env
from run_habit_execution_probe import digest, write_json
from run_hourly_strategy_factorial import archive_source
from run_login_value_pairs import Journal, MODEL, fingerprint

ARMS = ("original", "no_penalty")
STAGES = ("task_appraisal", "strategy")
CASES = ("P02-D4-15", "P03-D4-10", "P03-D5-19", "P05-D4-09")
SEED = 2026112811
REPEATS = 5
SCORES = ("attempt_self_score", "seek_help_score", "avoid_score")


def check(ok, detail):
    if not ok:
        raise ValueError(detail)


def read(p):
    return json.loads(Path(p).read_bytes())


def slots():
    rng = Random(SEED)
    rows = []
    for repeat in range(1, REPEATS + 1):
        keys = list(CASES)
        rng.shuffle(keys)
        for phase in (0, 1):
            for case in keys:
                arm = ARMS[(CASES.index(case) + repeat + phase) % 2]
                rows.append(dict(case=case, repeat=repeat, arm=arm, trial_id=f"{len(rows)+1:03}"))
            keys.reverse()
    return rows


def original_decision(case):
    source = Path(case["trace_dir"])
    events = []
    for file in sorted(source.glob("*.jsonl")):
        with file.open() as stream:
            for line in stream:
                row = json.loads(line)
                if (row.get("agent_id"), row.get("simulation_day"), row.get("hour"), row.get("task_id")) == (
                        case["agent_id"], case["day"]-1, case["hour"], case["task_id"]):
                    events.append(row)
    def only(stage, kind):
        selected = [e for e in events if (e["module"],e["kind"]) == (stage,kind)]
        check(len(selected)==1, f"{case['id']} expected one {stage}/{kind}, found {len(selected)}")
        return selected[0]
    requests = [only(stage, "request") for stage in STAGES]
    responses = [only(stage, "response") for stage in STAGES]
    check(all(q["phase"] == a["phase"] == "initial" and q["call_id"]==a["call_id"]
              and q["model"] == MODEL for q,a in zip(requests,responses,strict=True)), "Invalid parent exchange")
    cfg = read(Path(case["control_dir"]) / "resolved_config.json")
    runtime = cfg["runtime"]
    check(runtime["proto_llm_strategy_prompt_format"]=="field_rules_no_priors" and
          not runtime["proto_llm_psychology_cache_enabled"] and runtime["proto_bayesian_policy_lite_mode"]=="off"
          and runtime["proto_huys_dayan_lite_controllability_mode"]=="off", "Unsupported parent policy")
    return dict(requests=[dict(messages=q["messages"],parameters=q["parameters"]) for q in requests],
                payload=[request_packet(q) for q in requests], responses=[a["raw"] for a in responses],
                decision=only("task","decision"), sample=only("strategy","sample"),
                config=cfg["settings"], source_sha256=cfg["source_sha256"])


class OfflineFormatCheck:
    """Use the old response only for exact A/A verification or B prompt construction diagnostics."""
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    async def atext_request(self, dialog, **parameters):
        self.calls.append(dict(request=dict(messages=dialog,parameters=parameters)))
        return self.responses[len(self.calls)-1]


class StageClient:
    def __init__(self, transport):
        self.transport = transport
        self.calls = []

    async def atext_request(self, dialog, **parameters):
        check(len(self.calls)<2,"Exceeded one initial and one repair request for a single stage")
        self.calls.append(dict(messages=dialog, parameters=parameters))
        return await self.transport.atext_request(dialog, **parameters)


async def decision(case, arm, src, transport):
    state = case["conditions"][arm]
    old_ap, old_st = src["payload"]
    task = DigitalTask(**old_ap["Current Task"])
    world = dict(old_ap["World / Stage Context"])
    stage_key = world.pop("stage_key")
    recent = state["recent_episode_summary"]
    # The full retrieved text feeds appraisal. Strategy's compact format also includes
    # source, count and hash. These are checked against the original wire in preflight.
    retrieved = {**old_st["retrieved_episodic_memory"], "text":old_ap["Retrieved Episodic Memory"]}
    shared = dict(task=task, profile_summary=old_ap["Agent Profile"],
                  task_relevant_memory=state["task_relevant_memory"], recent_episode_summary=recent,
                  digital_emotion_state=old_ap["Digital Emotion State"], retrieved_episodic_memory=retrieved)
    ap_client, st_client = StageClient(transport), StageClient(transport)
    ap = await resolve_task_appraisal(llm=ap_client, stage_key=stage_key, world_context=world,
                  helplessness_now=state["helplessness_now"], task_self_efficacy=state["task_self_efficacy"],
                  help_success_rate_smoothed=state["help_success_rate_smoothed"], **shared)
    rule_inputs = dict(effective_helplessness=state["effective_helplessness"],
                       support_quality=support_quality_from_env(world), task_difficulty=task.difficulty,
                       consecutive_failures=state["consecutive_failures"], task_self_efficacy=state["task_self_efficacy"],
                       help_success_rate_smoothed=state["help_success_rate_smoothed"],
                       recent_negative_feedback_ratio=recent["recent_negative_feedback_ratio"],
                       recent_same_task_failure_count=recent["recent_same_task_failure_count"])
    rule = compute_rule_strategy_weights(**rule_inputs)
    st = await resolve_strategy_deliberation(llm=st_client, task_appraisal=ap.to_dict(),
                **{k:v for k,v in rule_inputs.items() if k not in ("support_quality","task_difficulty","consecutive_failures")},
                daily_reflection=case["shared_reflection"], rule_weights=rule, prompt_format="field_rules_no_priors", **shared)
    draw = src["sample"]["draw"]
    sampled = choose_attempt_strategy(**rule_inputs, strategy_deliberation_result=st, rng=_PairedDraw(draw))
    stage_requests = dict(task_appraisal=ap_client.calls, strategy=st_client.calls)
    for stage, qs in stage_requests.items():
        check(1 <= len(qs) <= 2, f"Missing or excessive {stage} requests")
    return dict(task_self_efficacy=state["task_self_efficacy"], global_helplessness=state["helplessness_now"],
                effective_helplessness=state["effective_helplessness"], appraisal=ap.to_dict(),
                strategy_judgment=st.to_dict(), rule_weights=rule, final_weights=sampled.weights,
                draw=draw, action=sampled.strategy_type, stage_requests=stage_requests)


def changed_fields(before, after, prefix=""):
    if isinstance(before,dict) and isinstance(after,dict):
        result = []
        for k in sorted(before.keys() | after.keys()):
            child = f"{prefix}.{k}" if prefix else k
            if k not in before or k not in after:
                result.append(child)
            else:
                result += changed_fields(before[k], after[k], child)
        return result
    if isinstance(before,list) and isinstance(after,list) and len(before)==len(after):
        return [x for i,(a,b) in enumerate(zip(before,after)) for x in changed_fields(a,b,f"{prefix}[{i}]")]
    return [prefix] if before!=after else []


def payload(req):
    return request_packet({"messages":req["messages"]})


async def preflight(cases, sources):
    receipts = {}
    for case_id,case in cases.items():
        src = sources[case_id]
        inputs = {}
        with patch.dict(os.environ, {**src["config"], "PROTO_LLM_TRACE_DIR":""}):
            for arm in ARMS:
                offline = OfflineFormatCheck(src["responses"])
                r = await decision(case, arm, src, offline)
                requests = [x["request"] for x in offline.calls]
                check(len(requests)==2, "Historical evidence did not have two valid first responses")
                if arm == "original":
                    for stage, q, old in zip(STAGES, requests, src["requests"], strict=True):
                        # The paired counterfactual must originate from the original production messages.
                        check(q == old, f"{case_id}: {stage} wire mismatch: {changed_fields(payload(old),payload(q))}")
                    check(r["draw"]==src["sample"]["draw"] and r["action"]==src["sample"]["action"]
                          and r["final_weights"]==src["sample"]["final_weights"]
                          and r["rule_weights"]==src["decision"]["rule_weights"], "Original strategy did not reproduce")
                inputs[arm] = requests
        diffs = {}
        for i, stage in enumerate(STAGES):
            a,b = (inputs[k][i] for k in ARMS)
            check(a["messages"][0]==b["messages"][0] and a["parameters"]==b["parameters"], "Template or settings changed")
            diffs[stage] = changed_fields(payload(a),payload(b))
            allowed = {"Current Status.helplessness_now_0_100", "Current Status.task_self_efficacy_0_100",
                       "Task-Specific Memory.same_task_task_self_efficacy", "effective_helplessness",
                       "task_relevant_memory.same_task_task_self_efficacy", "task_self_efficacy"}
            for field in diffs[stage]:
                check(field in allowed or re.fullmatch(
                    r"(Task-Specific Memory|task_relevant_memory)\.recent_task_episodes\[\d+\]\.helplessness_delta",
                    field), f"Unexpected intervention field: {case_id}/{stage}/{field}")
            check(bool(diffs[stage]) == (case_id != "P02-D4-15"), "Wrong zero-exposure control")
        receipts[case_id]=dict(differing_fields_using_same_preflight_appraisal=diffs,
            request_sha256={k:[fingerprint(q) for q in v] for k,v in inputs.items()},
            original_outcome=src["sample"]["action"],original_draw=src["sample"]["draw"])
    return receipts


def pair_noise(observations):
    d=[abs(a-b) for a,b in combinations(observations,2)]
    return mean(d) if d else None


def comparison(rows):
    out={}
    for name in CASES:
        sub=[r for r in rows if r["case"]==name]
        arms={}
        for arm in ARMS:
            a=[r for r in sub if r["arm"]==arm]
            vals=[r["raw_scores"]["avoid_score"] for r in a if r["raw_scores"] and r["strategy_judgment"]["source"]=="hybrid_blended"]
            arms[arm]=dict(n=len(a),valid_hybrid_scores=len(vals),avoid_scores=vals,
                  mean_avoid_score=mean(vals) if vals else None,mean_pairwise_score_gap=pair_noise(vals),
                  mean_final_avoid=mean(r["final_weights"]["avoid"] for r in a),
                  actions=dict(Counter(r["action"] for r in a)),efficacy=a[0]["task_self_efficacy"])
        a,b=arms.values()
        identical=defaultdict(list)
        for r in sub:
            if r["raw_scores"] and r["strategy_judgment"]["source"]=="hybrid_blended":
                identical[r["strategy_request_sha256"]].append(r["raw_scores"]["avoid_score"])
        gaps=[abs(x-y) for v in identical.values() for x,y in combinations(v,2)]
        out[name]=dict(arms=arms, change_mean_avoid_score=(b["mean_avoid_score"]-a["mean_avoid_score"]
                     if all(s["mean_avoid_score"] is not None for s in arms.values()) else None),
                     change_mean_final_avoid=b["mean_final_avoid"]-a["mean_final_avoid"],
                     same_strategy_message_pairs=len(gaps), mean_identical_message_score_gap=mean(gaps) if gaps else None)
    return out


def selected_sources(history):
    cases = {c["id"]:c for c in read(history)["cases"]}
    check(set(cases)==set(CASES),"Design requires all four predefined time points")
    return cases, {k:original_decision(c) for k,c in cases.items()}


async def study(args):
    os.umask(0o077)
    cases,sources=selected_sources(args.history)
    dest=args.out
    dest.mkdir(mode=0o700, parents=True,exist_ok=True)
    with (dest/"run.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        pre=await preflight(cases,sources)
        if args.offline:
            write_json(dest/"preflight.json", dict(provider_requests=0, cases=pre))
            return
        key=os.environ.get("ZHIPUAI_API_KEY")
        check(bool(key), "Missing ZHIPUAI_API_KEY")
        design=dict(history_sha256=digest(args.history), order=slots(), model=MODEL, condition="post_admission",
                    primary_endpoint="sampled strategy", requests_per_stage=2, preflight=pre)
        if (dest/"design.json").exists():
            old=read(dest/"design.json")
            sha=old.pop("source_sha256")
            check(old==design and digest(dest/"experiment_source.zip")==sha,"Run definition changed")
            with ZipFile(dest/"experiment_source.zip") as z:
                for name in z.namelist():
                    check(z.read(name)==(Path(__file__).resolve().parent/name).read_bytes(), "Source changed during live run")
        else:
            write_json(dest/"design.json",{**design,"source_sha256":archive_source(dest)})
        response_ids=set()
        rows=[]
        async with httpx.AsyncClient(trust_env=False,follow_redirects=False) as client:
            for slot in slots():
                case=cases[slot["case"]]
                src=sources[slot["case"]]
                point=dest/"trials"/slot["trial_id"]
                point.mkdir(parents=True,exist_ok=True)
                file=point/"calls.json"
                journal=Journal(client,key,file)
                result=point/"result.json"
                if result.exists():
                    row=read(result)
                    check(row["calls_sha256"]==digest(file) and all(row[k]==v for k,v in slot.items()),"Result no longer matches dispatch")
                else:
                    with patch.dict(os.environ, {**src["config"], "PROTO_LLM_TRACE_DIR":""}):
                        r=await decision(case,slot["arm"],src,journal)
                    check(journal.cursor==len(journal.calls),"Unused responses")
                    stages=r.pop("stage_requests")
                    ordered=[q for stage in STAGES for q in stages[stage]]
                    check(ordered==[x["request"] for x in journal.calls], "Stage and provider wire differ")
                    from proto.llm_psychology import _extract_json_object
                    raw=_extract_json_object(journal.calls[-1]["raw"]) or {}
                    scores={k:raw[k] for k in SCORES} if all(type(raw.get(k)) in (float,int) and 0<=raw[k]<=1 for k in SCORES) else None
                    row=dict(**slot,**r,raw_scores=scores,
                            appraisal_request_sha256=fingerprint(stages["task_appraisal"][0]),
                            strategy_request_sha256=fingerprint(stages["strategy"][0]),
                            stage_requests={k:len(v) for k,v in stages.items()},
                            calls_sha256=digest(file), source_episode_ids=case["episode_ids"])
                    check(row["appraisal_request_sha256"]==pre[case["id"]]["request_sha256"][slot["arm"]][0],
                          "Live appraisal input diverged from the frozen design")
                    write_json(result,row)
                for c in journal.calls:
                    check(c["dispatched"] and c["state"]=="answered" and c["response_id"] not in response_ids,
                          "Missing or reused live response")
                    response_ids.add(c["response_id"])
                rows.append(row)
                print(slot['trial_id'], case["id"], slot['arm'], row["raw_scores"],row["action"],flush=True)
                if args.limit and len(rows)>=args.limit:
                    break
        if len(rows)!=len(slots()):
            print(f"Saved {len(rows)} formal trial(s); resume with the same output directory.",flush=True)
            return
        counts=Counter()
        usages=Counter()
        usage_missing=0
        for r in rows:
            counts.update(r["stage_requests"])
            for c in read(dest/"trials"/r["trial_id"]/"calls.json"):
                usage=c.get("usage")
                if all(isinstance((usage or {}).get(k),int) for k in ("prompt_tokens","completion_tokens","total_tokens")):
                    usages.update({k:usage[k] for k in ("prompt_tokens","completion_tokens","total_tokens")})
                else:
                    usage_missing+=1
        summary=dict(n=len(rows), stage_requests=dict(counts),requests=len(response_ids),
              upstream_provider_calls_reused=0, provider_usage=dict(usages),calls_without_usage=usage_missing,
              model=MODEL,history_sha256=design["history_sha256"],source_sha256=read(dest/"design.json")["source_sha256"],
              cases=comparison(rows), preflight=pre, endpoint="sampled strategy given previous admission",
              trial_results=[dict(**{k:r[k] for k in ("case","arm","repeat","trial_id","task_self_efficacy",
                  "global_helplessness","effective_helplessness","raw_scores","rule_weights","final_weights","draw",
                  "action","appraisal_request_sha256","strategy_request_sha256","stage_requests","calls_sha256")},
                  appraisal={k:v for k,v in r["appraisal"].items() if k!="reason"},
                  strategy_source=r["strategy_judgment"]["source"],
                  history_episode_ids=r["source_episode_ids"]) for r in rows])
        write_json(dest/"summary.json",summary)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--history",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--offline",action="store_true")
    parser.add_argument("--limit",type=int,help="Stop after N scheduled formal trials for a pilot; resume in the same directory")
    asyncio.run(study(parser.parse_args()))
