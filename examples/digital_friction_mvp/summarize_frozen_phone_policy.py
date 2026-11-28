"""Reconcile a completed P0 probe against its raw messages, task traces and native App exports."""
import argparse
from collections import Counter
import json
from pathlib import Path

from check_social_memory_run import request_packet
from proto.app_entry.wire import parse_compact_reply
from run_frozen_phone_policy import ARMS, device_scores, _read, digest, fingerprint, manifest_and_certificate, measure
from run_login_value_pairs import read_trace, require


def completed_evidence(frozen, study):
    manifest = manifest_and_certificate(frozen)
    cases = {c["id"]:c for c in manifest["cases"]}
    design = _read(study/"design.json")
    require(digest(study/"experiment_source.zip")==design["source_sha256"] and
            digest(frozen/"manifest.json")==design["frozen_manifest_sha256"], "Different source or frozen history")
    results, phases, stated, ids, usage = [], Counter(), [], set(), Counter()
    for slot in design["order"]:
        p = study/"trials"/slot["trial"]
        row, calls = _read(p/"result.json"), _read(p/"calls.json")
        trace = read_trace(p/"trace")
        check = measure(cases[slot["case"]],slot["arm"],trace,_read(p/"export.json"),calls)
        require(row=={**check,**slot,"calls_sha256":digest(p/"calls.json")}, "Frozen result differs from primary data")
        results.append(row)
        plan = []
        for wire,req in zip(calls,[r for r in trace if r["kind"]=="request"],strict=True):
            require(wire["response_id"] not in ids and wire["model"]==design["model"], "Reused or foreign response")
            ids.add(wire["response_id"])
            u=wire.get("usage") or {}
            usage.update({k:u[k] for k in ("prompt_tokens","completion_tokens","total_tokens") if k in u})
            usage["usage_reports"]+=int("total_tokens" in u)
            phases[req["module"],req["phase"]]+=1
            if req["module"]=="app_plan":
                packet = request_packet(wire["request"])
                if req["phase"]=="initial":
                    expect_separate = slot["arm"]=="separate" and row["actionable_design"]
                    require((packet["schema_version"]=="hourly_task_disposition_v1")==expect_separate,
                            "Unexpected task/phone decision schema on the wire")
                parsed=parse_compact_reply(wire["raw"]) or {}
                plan.append({"phase":req["phase"],"action":parsed.get("action"),"confidence":parsed.get("confidence"),
                             "finish_reason":wire["finish_reason"],"input_sha256":wire["request_sha256"]})
        rejection=next((r.get("rejection_reason") for r in trace if r["kind"]=="intent_validation"),None)
        low_confidence = bool(rejection and "confidence is below the minimum" in rejection)
        stated.append({**slot,"dispatched_plan":plan,"hourly_failure_reason":rejection,"low_confidence":low_confidence,
                       "executed_hourly_action":row["choice"],"executed_task_entry":row["entered"],
                       "valid_activity":row["activity"]["status"]=="valid",
                       "phone_source":(row["activity"]["task_phone_resolution"] or {}).get("source"),
                       "input_episode_ids":row["memory_event_ids"],"calls_sha256":row["calls_sha256"]})
    score=device_scores(results,frozen)
    saved=_read(study/"summary.json")
    require(saved["http_requests"]==len(ids) and saved["usage"]==dict(usage)
            and all(saved[k]==v for k,v in score.items()), "Summary diverges from measured choices")
    grouped={(r["case"],r["repeat"],r["arm"]):r for r in score["individual_cases"]}
    common={}
    for scope in ("all","actionable","free","P01","P02","P03"):
        pairs=[]
        for c in manifest["cases"]:
            if scope not in {"all", "actionable" if c["opportunity_id"] else "free",f"P{c['agent_id']:02d}"}:
                continue
            for i in (1,2):
                pair = [grouped[c["id"],i,arm] for arm in ARMS]
                if all(r["status"]=="valid" for r in pair):pairs.append(pair)
        out={"paired_replicates":len(pairs),"unique_device_hours":len({a["case"] for a,b in pairs}),
             "changed_activity":sum(a["active"]!=b["active"] for a,b in pairs),"correct":{}}
        for arm,i in zip(ARMS,(0,1),strict=True):
            out["correct"][arm]=sum(pair[i]["active"]==pair[i]["observed"] for pair in pairs)
        out["correct"]["habit"]=sum(a["habit"]==a["observed"] for a,b in pairs)
        common[scope]=out
    return {"schema":"frozen_task_phone_results_v1","model":design["model"],
            "source_sha256":design["source_sha256"],"starting_manifest_sha256":design["frozen_manifest_sha256"],
            "independent_residents":len({r["actor"] for r in results}),"design_points":len(cases),
            "probe_hours":len(results),"http_requests":len(ids),"usage":dict(usage),
            "requests_by_module_phase":{f"{m}/{p}":n for (m,p),n in sorted(phases.items())},
            "branches":score["arms"],"common_valid":common,"same_start_disagreement":score["same_input_repetition"],
            "device_and_execution":score["individual_cases"],"stated_and_executed":stated,
            "provider_reply_ids_sha256":fingerprint(sorted(ids))}


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("frozen",type=Path)
    p.add_argument("study",type=Path)
    p.add_argument("output",type=Path)
    args=p.parse_args()
    result=completed_evidence(args.frozen,args.study)
    with args.output.open("x",encoding="utf-8") as f:
        json.dump(result,f,ensure_ascii=False,indent=2,allow_nan=False)
        f.write("\n")
