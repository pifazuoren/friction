"""Prespecify and score Plan-only probes of a retained-task label in six real activity histories."""
import argparse
import asyncio
import fcntl
from getpass import getpass
from hashlib import sha256

import httpx
from collections import Counter
from copy import deepcopy
from itertools import combinations
import json
import os
from pathlib import Path
import random

from audit_hourly_confidence import decoded_status, write_json
from audit_pending_hours import require
from check_hourly_choice_evidence import request_payload
from proto.app_entry.wire import parse_compact_reply
from run_login_value_pairs import Journal, MODEL, fingerprint
from run_pending_cause_probes import jsonl, write_lines
from score_weekly_behavior import digest, route_details, traces

ROOT=Path(__file__).resolve().parents[2]
ARCHIVE=ROOT/"agentsociety_data/runs/scheduled_login/scheduled_login_20261129_002350_6efc9b"
WORK=ROOT/"agentsociety_data/runs/pending_cause_20261129/repeat_labels"
REPORT=ROOT/"report/2026结项/仓库发布/2026-11-29"
RETAIN="intention_leave_pending"
MASK="该小时已记录，任务处置未展示"
DAYS=(5,7)
ARMS=("control","treatment")


def mask_messages(messages):
    original=request_payload(dict(messages=messages))
    alternate=deepcopy(original)
    changed=[]
    for i,row in enumerate(alternate["inputs"]["recent_simulated_bundles"]):
        if row.get("entry_status")==RETAIN:
            row["entry_status"]=MASK
            changed.append(i)
    result=deepcopy(messages)
    message,=[m for m in result if m["role"]=="user"]
    old='"entry_status": "'+RETAIN+'"'
    new='"entry_status": "'+MASK+'"'
    require(message["content"].count(old)==len(changed) and MASK not in message["content"],
            "ambiguous archived activity label")
    message["content"]=message["content"].replace(old,new)
    require(request_payload(dict(messages=result))==alternate and
            message["content"].replace(new,old)==next(m["content"] for m in messages if m["role"]=="user"),
            "input changed outside registered history fields")
    return result,changed


def prepare(week):
    ids={1:"P01",2:"P02",3:"P03"}
    hourly,_=traces(week,ids)
    cases, planned = {}, {}
    for actor,person in ids.items():
        for day in DAYS:
            events=hourly[actor,day,9]
            route,body,requests,_=route_details(events)
            req,=requests
            require(req["model"]==MODEL and body["schema_version"]=="hourly_task_disposition_v1"
                    and len(body["targets"])>0 and "minimum_confidence" in body,"wrong archived Plan contract")
            masked,changes=mask_messages(req["messages"])
            case=f"{person}-D{day}-09"
            recent=body["inputs"]["recent_simulated_bundles"]
            cases[case]=dict(person=person,day=day,hour=9,
                             visible_retention_labels=len(changes), registered_changed_row_indices=changes,
                             recorded_history_clocks=[[recent[i]["talkingdata_day"],recent[i]["hour"]] for i in changes],
                             original_action=(route["raw_choice"] or {}).get("kind"),original_executed=route["executed_choice"],
                             targets=len(body["targets"]),fixed_needs_sha256=digest(body["digital_needs"]),
                             control_messages_sha256=digest(req["messages"]),treatment_messages_sha256=digest(masked))
            for arm, msgs in zip(ARMS,(req["messages"],masked)):
                for repeat in range(1,4):
                    uid=f"labels-{person.lower()}-d{day}-09-{arm}-{repeat}"
                    planned[case,repeat,arm]=dict(id=uid,person=person,case_id=case,day=day,hour=9,arm=arm,repeat=repeat,
                                                  messages=msgs,parameters=req["parameters"],model=MODEL)
    rng=random.Random(2026112909)
    order=[]
    for repeat in range(1,4):
        paired=list(cases)
        rng.shuffle(paired)
        for phase in (0,1):
            block=[planned[c,repeat,ARMS[(i+phase)%2]] for i,c in enumerate(paired)]
            rng.shuffle(block)
            order.extend(block)
    require(len(order)==36 and len(set(r["id"] for r in order))==36,"incomplete design")
    return order,cases


def save_design(folder, rows, cases):
    folder.mkdir(parents=True,exist_ok=True,mode=0o700)
    path=folder/"design.jsonl"
    data="".join(json.dumps(row,ensure_ascii=False,allow_nan=False)+"\n" for row in rows)
    if path.exists():
        require(path.read_text()==data,"sealed design differs")
    else:
        with path.open("x",encoding="utf-8") as f:
            f.write(data)
    registration=dict(cases=cases,fixed_hour=9,fixed_days=list(DAYS),repeats_per_arm=3,arms=list(ARMS),
                      stage="hourly Plan only, no simulation execution", only_changed_value=[RETAIN,MASK],
                      empty_exposure_policy="keep prespecified case; identical arms when no label is present",
                      design_sha256=digest(rows))
    reg=folder/"registered-contrast.json"
    if reg.exists():
        require(json.loads(reg.read_bytes())==registration,"registered contrast differs")
    else:
        write_json(reg,registration)


def validated_request(folder, rows):
    path=folder/"design.jsonl"
    registration=json.loads((folder/"registered-contrast.json").read_bytes())
    require(jsonl(path)==rows and registration["design_sha256"]==digest(rows) and len(rows)==36,
            "refusing a changed input or an unregistered number of requests")
    return sha256(path.read_bytes()).hexdigest()


def wire_answer(row, call):
    request={k:row[k] for k in ("messages","parameters")}
    require(call["dispatched"] and call["request"]==request and call["request_sha256"]==fingerprint(request),
            "request differs from its registered wire record")
    answer=dict(id=row["id"],request_sha256=call["request_sha256"])
    if call["state"]=="answered":
        require(call["model"]==row["model"] and isinstance(call["raw"],str) and call["response_id"],"invalid provider reply")
        answer.update(raw=call["raw"],response_id=call["response_id"],usage=call["usage"])
    elif call["state"]=="error":
        answer.update(error=call["error_type"],http_status=call.get("http_status"))
    else:
        raise ValueError("unresolved previous dispatch; it cannot be sent again")
    return answer


async def dispatch(folder, rows):
    checksum=validated_request(folder,rows)
    wire=folder/"wire"
    wire.mkdir(mode=0o700,exist_ok=True)
    require({p.stem for p in wire.glob("*.json")}<={r["id"] for r in rows},"unexpected slot in 36-call journal")
    dest=folder/"answers.jsonl"
    previous=jsonl(dest) if dest.exists() else []
    require([a["id"] for a in previous]==[r["id"] for r in rows[:len(previous)]],"misordered prior answers")
    for row,answer in zip(rows,previous):
        item,=json.loads((wire/(row["id"]+".json")).read_bytes())
        require(wire_answer(row,item)==answer,"existing answer does not match original dispatch")
    remaining=any(not (wire/(r["id"]+".json")).exists() for r in rows)
    credential=getpass("智谱 API Key（本机隐藏输入）：") if remaining else ""
    require(not remaining or credential,"no credential supplied")
    answers,seen,usage=[],set(),Counter()
    async with httpx.AsyncClient(trust_env=False,follow_redirects=False) as http:
        for row in rows:
            journal=Journal(http,credential,wire/(row["id"]+".json"))
            if not journal.calls:
                try:
                    await journal.atext_request(row["messages"],**row["parameters"])
                except Exception:
                    if len(journal.calls)!=1 or journal.calls[0].get("state")!="error":
                        raise
            call,=journal.calls
            a=wire_answer(row,call)
            if "response_id" in a:
                require(a["response_id"] not in seen,"duplicate billed provider response")
                seen.add(a["response_id"])
                usage.update({k:a["usage"][k] for k in ("prompt_tokens","completion_tokens","total_tokens")})
            answers.append(a)
            if len(answers)>len(previous):
                write_lines(dest,answers)
            require(a.get("http_status") not in (401,403,429),"provider denied dispatch; recorded and stopped")
            if len(answers)%6==0: print(len(answers),"of 36",flush=True)
    require(validated_request(folder,rows)==checksum,"sealed inputs changed during dispatch")
    write_json(folder/"receipt.json",dict(dispatched=len(answers),answered=len(seen),failed=len(answers)-len(seen),
                                        design_file_sha256=checksum,model=MODEL,usage=dict(usage)))


def tallies(rows):
    valid=[r for r in rows if r["semantic_valid"]]
    return dict(slots=len(rows),valid=len(valid),technical_missing=len(rows)-len(valid),
                accepted_by_old_gate=sum(r["historical_contract_valid"] for r in rows),
                low_confidence_valid=sum(r["low_confidence"] is True for r in rows),
                actions=dict(Counter(r["action"] for r in valid)),
                exact_action_tokens=dict(Counter(r["exact_action"] for r in valid)))


def difference_count(pairs):
    comparable=[(a,b) for a,b in pairs if a["semantic_valid"] and b["semantic_valid"]]
    return dict(pairs=len(pairs),both_valid=len(comparable),
                disposition_kind_different=sum(a["action"]!=b["action"] for a,b in comparable),
                exact_action_different=sum(a["exact_action"]!=b["exact_action"] for a,b in comparable))


def scored(folder, rows, cases):
    file_checksum=validated_request(folder,rows)
    require(json.loads((folder/"registered-contrast.json").read_bytes())["cases"]==cases,"registered cases changed")
    answers=jsonl(folder/"answers.jsonl")
    require(len(answers)==36 and [x["id"] for x in answers]==[r["id"] for r in rows],
            "incomplete or reordered provider decisions")
    receipt=json.loads((folder/"receipt.json").read_bytes())
    usage=Counter()
    ids=set()
    decisions=[]
    for slot,answer in zip(rows,answers,strict=True):
        w,=json.loads((folder/"wire"/(slot["id"]+".json")).read_bytes())
        require(wire_answer(slot,w)==answer,"model answer differs from privately recorded exchange")
        if "response_id" in answer:
            require(answer["response_id"] not in ids,"provider reused an answer identifier")
            ids.add(answer["response_id"])
            cost=answer["usage"]
            require(cost["prompt_tokens"]+cost["completion_tokens"]==cost["total_tokens"],"token meter disagrees")
            usage.update({k:cost[k] for k in ("prompt_tokens","completion_tokens","total_tokens")})
        body=request_payload(slot)
        annotated=dict(body,confidence_contract="annotate_v1")
        annotated["low_confidence_threshold"]=annotated.pop("minimum_confidence")
        raw=answer.get("raw","")
        old=decoded_status(raw,None,body)
        new=decoded_status(raw,None,annotated)
        require(not old["valid"] or new["valid"],"archived legal choice invalid under annotation contract")
        wire=parse_compact_reply(raw) or {}
        row={k:slot[k] for k in ("id","case_id","person","day","hour","arm","repeat")}
        row.update(semantic_valid=new["valid"],historical_contract_valid=old["valid"],action=new.get("action"),
                   exact_action=wire.get("action") if new["valid"] else None,confidence=new.get("confidence"),
                   perceived_control=new.get("perceived_control"),low_confidence=new.get("low_confidence"),
                   wire_score_if_invalid=wire.get("confidence") if not new["valid"] and
                   type(wire.get("confidence")) in (int,float) else None,old_rejection=old.get("error"),
                   semantic_error=new.get("error"),network_error=answer.get("error"),
                   request_sha256=answer["request_sha256"],reply_sha256=digest(raw) if "raw" in answer else None)
        decisions.append(row)
    require(receipt==dict(dispatched=36,answered=len(ids),failed=36-len(ids),model=MODEL,
                          design_file_sha256=file_checksum,usage=dict(usage)),"receipt does not reconcile")
    between, within=[],[]
    case_counts={}
    for case_id in cases:
        by_arm={a:sorted([r for r in decisions if (r["case_id"],r["arm"])==(case_id,a)],key=lambda r:r["repeat"])
                for a in ARMS}
        require(all(len(rs)==3 for rs in by_arm.values()),"missing registered repeats")
        matched=list(zip(by_arm["control"],by_arm["treatment"],strict=True))
        same=[pair for arm in ARMS for pair in combinations(by_arm[arm],2)]
        within.extend(same)
        between.extend(matched)
        case_counts[case_id]=dict(**{a:tallies(by_arm[a]) for a in ARMS},paired=difference_count(matched),
                                  within=difference_count(same))
    return dict(model=MODEL,archive=ARCHIVE.name,stage="hourly Plan reply only; no later strategy, operation or state update",
                cases=cases,archived_label=RETAIN,masked_label=MASK,dispatches=36,paid_responses=len(ids),
                format_repairs=0,usage=dict(usage),design_file_sha256=file_checksum,
                answers_file_sha256=sha256((folder/"answers.jsonl").read_bytes()).hexdigest(),by_case=case_counts,
                by_arm={a:tallies([r for r in decisions if r["arm"]==a]) for a in ARMS},
                paired_by_repeat=difference_count(between),within_same_input=difference_count(within),decisions=decisions)


def score_and_report(folder,reports,rows,cases):
    result=scored(folder,rows,cases)
    reports.mkdir(exist_ok=True,parents=True)
    write_json(reports/"label-persistence-probe.json",result)
    by_arm=result["by_arm"]
    paired=result["paired_by_repeat"]
    noise=result["within_same_input"]
    def observed(arm):
        v=by_arm[arm]
        return f'{v["valid"]}/18 个首答语义有效，其中 {v["actions"].get("leave_pending",0)} 次先留着'
    same_all=all(v["actions"]=={"leave_pending":v["valid"]} and v["valid"]==18 for v in by_arm.values())
    finding=("遮住既往保留标签后，六个时点的三人仍然全部选了先留着。"
             if same_all else "两种输入下的计划动作及不可测答复已逐个核对，见下表。")
    lines=["# 隐去最近活动中的“先留着”，当小时的选择会变化吗？","",finding,
           f"保留原标签时，{observed('control')}。隐去标签时，{observed('treatment')}。"
           f"同一人物、时点、重复序号的 {paired['pairs']} 对中，{paired['both_valid']} 对均可比较，"
           f"{paired['disposition_kind_different']} 对改变了处置类型，{paired['exact_action_different']} 对改变了具体动作"
           f"（含目标及预约时间）。同一输入的 {noise['both_valid']} 对可比较重复中，"
           f"{noise['disposition_kind_different']} 对改变处置类型。","","| 人物·时点 | 近期保留条数／6 | 原标签：保留／有效／首答 | 隐去：保留／有效／首答 |",
           "| --- | ---: | ---: | ---: |"]
    for case, counts in result["by_case"].items():
        proportions=[f'{counts[a]["actions"].get("leave_pending",0)}／{counts[a]["valid"]}／3' for a in ARMS]
        lines.append(f'| {case} | {cases[case]["visible_retention_labels"]} | {proportions[0]} | {proportions[1]} |')
    scope=("在这六个时点，即使小时 Plan 看不到以往保留的明确标签，只凭其余输入仍会选保留。"
           if same_all else "这些配对观察仅适用于本次六个既定时点及所用遮盖措辞。")
    lines+=["","两组共用原来的 Needs 评分、时间、活动与 App 类别、打开次数、当前任务与菜单、人物状态和历史。"
           f"对照组复用当时完整的 Plan 提示。处理组只把已有的 {RETAIN} 值替换为“{MASK}”，其他字段和提示文字逐字一致。"
           "P03 第 5 天 09 时有四条这样的标签，该时点另外两条活动保持原样。两组的 36 个模型首答均重新请求。"
           "上游 Needs 保留原答；它当时见过原标签，历史仍可能通过其评分传到 Plan。模型也可从待办发布时间等线索推知事情尚未办完。标记被遮住本身对模型可见。","",
           scope+"实验只测一次小时计划。是否真正动手、求助、完成、第二天如何行动，均未运行。"
           "同一时点的三次重复用于检查答复波动，人物总数为三。","",
           f"按旧合同的 0.5 接收门槛重算，对照组 {by_arm['control']['accepted_by_old_gate']}/18 份、"
           f"遮住组 {by_arm['treatment']['accepted_by_old_gate']}/18 份可接收。新版语义口径保留合法低信心答复。"
           f"两组这类答复分别有 {by_arm['control']['low_confidence_valid']} 份和 {by_arm['treatment']['low_confidence_valid']} 份。"
           f"首答请求 {result['dispatches']} 次，收到供应商答复 {result['paid_responses']} 次，格式重答 0 次。"
           f"输入 {result['usage'].get('prompt_tokens',0):,} token，输出 {result['usage'].get('completion_tokens',0):,} token。","",
           "[逐次结果、输入校验与分人统计](label-persistence-probe.json) · "
           "[四天连续记录](pending-persistence-four-days.md) · [离线复核代码](../../../../examples/digital_friction_mvp/diagnose_repeat_labels.py)","",
           "项目根目录下可用本机归档复核，不会新增模型请求。","","```sh",
           "python examples/digital_friction_mvp/diagnose_repeat_labels.py score","```",""]
    (reports/"label-persistence-probe.md").write_text("\n".join(lines),encoding="utf-8")
    print(json.dumps(result["by_arm"],ensure_ascii=False))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=("design","online","score"))
    parser.add_argument("--archive",type=Path,default=ARCHIVE)
    parser.add_argument("--working",type=Path,default=WORK)
    parser.add_argument("--reports",type=Path,default=REPORT)
    args=parser.parse_args()
    os.umask(0o077)
    rows,cases=prepare(args.archive)
    if args.action=="design":
        save_design(args.working,rows,cases)
        print(args.working/"design.jsonl",len(rows))
    elif args.action=="online":
        with (args.working/"run.lock").open("a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            asyncio.run(dispatch(args.working,rows))
    else:
        score_and_report(args.working,args.reports,rows,cases)
