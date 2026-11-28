"""Measure the completed joint seven-day branch against the checked historical control."""
import argparse
from collections import Counter, defaultdict
from copy import deepcopy
from contextlib import closing
import json
import sqlite3
from pathlib import Path

from audit_week_provider import audit
from proto.app_entry.wire import parse_compact_reply
from proto.metrics import attempt_rows_table_name
from score_weekly_behavior import build, compare, digest, read, route_details, scores, traces
from run_habit_execution_probe import write_json


def checked(condition, message):
    if not condition:
        raise ValueError(message)


def common_hours(old, new):
    compare(old,new)  # checks cohort, input files, observed device labels, habits and held-out split
    pairs = list(zip(old["hours"],new["hours"],strict=True))
    result = {}
    for who in ("all", *sorted({r["person"] for r in new["hours"]})):
        result[who] = {}
        for when in ("D4-7", "D4-6", "D7"):
            chosen = [(a,b) for a,b in pairs if (who=="all" or b["person"]==who)
                      and (when=="D4-7" or (b["day"]==7)==(when=="D7"))]
            valid = [(a,b) for a,b in chosen if a["status"]==b["status"]=="valid"]
            result[who][when] = dict(expected=len(chosen),common=len(valid),
                old_valid=sum(a["status"]=="valid" for a,b in chosen),
                new_valid=sum(b["status"]=="valid" for a,b in chosen),
                old=scores([a for a,b in valid]),new=scores([b for a,b in valid]),
                activity_changed=sum(bool(a["simulated"])!=bool(b["simulated"]) for a,b in valid))
    return result


def per_person(folder):
    config=read(folder/"resolved_config.json")
    ids={p["agent_id"]:f"P{p['selected_rank']:02}" for p in config["cohort"]}
    hourly, _=traces(folder,ids)
    people={}
    for actor,who in ids.items():
        total=Counter()
        goals=defaultdict(list)
        waits=Counter()
        failures=Counter()
        rejected_first_actions=Counter()
        rejected_wire_scores=Counter()
        downstream_failures=Counter()
        visibility=Counter()
        hour_choices=Counter()
        first_stage=Counter()
        requested_and_delivered_styles=Counter()
        cues=Counter()
        examples=[]
        for (person,day,hour),events in sorted(hourly.items()):
            if actor!=person: continue
            route,packet,plans,meta=route_details(events)
            checked(bool(route),"Missing planned resident hour")
            now=(day-1)*24+hour
            accepted=route.get("accepted_choice") or {}
            kind=accepted.get("kind")
            if kind:
                hour_choices[kind]+=1
            if "task_disposition" in meta and meta["task_disposition"]:
                first_stage[meta["task_disposition"]]+=1
            if kind=="defer_goal":
                total["plan_defer"]+=1
            if kind=="drop_goal":
                total["plan_drop"]+=1
            if kind=="recall_goal":
                total["recalled"]+=1
            if route.get("goal_cues"):
                total["hours_with_recall_cue"]+=1
            for cue in route.get("goal_cues",[]):
                cues[cue["kind"]]+=1
            if packet:
                visibility[("free" if not packet["targets"] else "actionable")]+=1
            else:
                visibility["not_observed"]+=1
            if route["technical_failure"]:
                phase=("needs_or_before_plan" if not packet else
                       "ordinary_activity_after_task_choice" if (route.get("task_phone_resolution") or {}).get("status")=="technical_failure"
                       else "plan")
                failures[f'{phase}/{route["parse_status"]}']+=1
                raw_choice=route.get("raw_choice") or {}
                rejected_first_actions[(raw_choice.get("kind") if isinstance(raw_choice,dict) else None) or "unreadable"]+=1
                if packet:
                    reply,=[r for r in events if r["kind"]=="response" and r["call_id"]==plans[0]["call_id"]]
                    raw=parse_compact_reply(reply["raw"]) or {}
                    rejected_wire_scores[f"{raw.get('action','unreadable')}/{raw.get('confidence','unknown')}/{packet['minimum_confidence']}"]+=1
                if len(examples)<3:
                    examples.append(dict(day=day,hour=hour,phase=phase,parse_status=route["parse_status"],
                                         reason=route.get("rejection_reason")))
            if route["task_started"]:
                total["entered"]+=1
            choices=[e for e in events if (e["module"],e["kind"])==("task","decision")]
            outcomes=[e for e in events if e["kind"]=="goal_outcome"]
            checked(len(choices)<=1 and len(outcomes)<=1,"Multiple settlements in one hour")
            if choices and choices[0]["status"]!="completed":
                downstream_failures[choices[0]["status"]]+=1
            if not outcomes: continue
            e,=outcomes
            checked(len(choices)==1 and choices[0]["episode_id"]==e["episode_id"] and route["task_started"],
                    "Settled goal has no corresponding native task route and episode")
            total["settled"]+=1
            total["operations"]+=e["operation_started"]
            total["avoided_without_operation"]+=int(e["outcome_type"]=="avoid_without_attempt")
            total["help_requested"]+=bool(e.get("support_request_id"))
            total["help_delivered"]+=int(e["support_delivery_status"]=="delivered")
            if e.get("support_request_id"):
                completed=choices[0]
                requested=completed.get("requested_support_style") or "unspecified"
                received=completed.get("support_style") if e["support_delivery_status"]=="delivered" else e["support_delivery_status"]
                requested_and_delivered_styles[f"{requested}/{received or 'unspecified'}"]+=1
            review=e.get("retry_review") or {}
            status=review.get("status")
            if status:
                total["retry_"+status]+=1
            if status=="scheduled":
                wait=review["next_review_at_sim_hour"]-now
                checked(wait>0,"Reminder in past")
                waits[str(wait)]+=1
            goals[e["goal_id"]].append(dict(clock=now,day=day,hour=hour,started=e["operation_started"],
                                            status=e["outcome_type"],episode=e["episode_id"]))
        longest=0
        most=0
        repeated_starts=0
        for history in goals.values():
            previous=-9
            streak=0
            most=max(most,len(history))
            repeated_starts+=max(0,sum(r["started"] for r in history)-1)
            for r in history:
                streak=0 if r["started"] else streak+1 if r["clock"]==previous+1 else 1
                longest=max(longest,streak)
                previous=r["clock"]
        people[who]=dict(counts=dict(total),distinct_entered_settled_goals=len(goals),same_goal_repeat_actual_operations=repeated_starts,
                         max_settled_decisions_same_goal=most,max_consecutive_hours_same_goal_without_operation=longest,
                         waits_in_hours=dict(waits),hour_choices=dict(hour_choices),first_stage=dict(first_stage),menu=dict(visibility),recall_cues=dict(cues),
                         invalid_hour_by_stage=dict(failures),downstream_task_failure=dict(downstream_failures),
                         requested_and_delivered_styles=dict(requested_and_delivered_styles),
                         rejected_wire_action_confidence_floor=dict(rejected_wire_scores),
                         rejected_initial_action=dict(rejected_first_actions),invalid_examples=examples,goals=dict(goals))
    accept=read(folder/"acceptance.json")
    core=accept["hourly_intention"]
    for ours,theirs in (("operations","operations_started"),("help_requested","help_requests"),("settled","low_level_decisions")):
        checked(sum(r["counts"].get(ours,0) for r in people.values())==core[theirs],f"Native acceptance differs for {theirs}")
    checked(sum(sum(p["invalid_hour_by_stage"].values()) for p in people.values())==accept["rollout"]["error_hours_count"],
            "Native failed hours differ from stage counts")
    return people


def database_prefix(folder, database):
    manifest,=read(folder / f"exp_group_manifest_{folder.name}.json")
    table=attempt_rows_table_name(manifest["exp_id"])
    events={}
    with closing(sqlite3.connect(database.resolve().as_uri()+"?mode=ro",uri=True)) as conn:
        for actor,day,tick,task,family,action,outcome,payload in conn.execute(
            f"SELECT agent_id,day,t,task_id,task_family,strategy_type,outcome_type,payload_json FROM {table} WHERE day<3"
        ):
            body=json.loads(payload)
            eid=body["episode_id"]
            key=int(actor),eid
            checked(key not in events,"Duplicate prefix episode")
            events[key]=dict(episode_id=eid,day=day,hour=int(tick//3600),task_id=task,task_family=family,
                             strategy_type=action,outcome_type=outcome,help_used=body["outcome"]["help_used"],
                             support_delivery_status=body["support_delivery_status"])
    return events


def inherited_links(control,candidate,database):
    # The branch writes D4–7 trace lines only. D1–3 factual events come from the
    # verified control trace, and must also be persisted in this branch's own SQLite table.
    base=database_prefix(control,database)
    actual=database_prefix(candidate,database)
    checked(bool(base) and base==actual,"Restored prefix event facts differ between experiment databases")
    config=read(candidate/"resolved_config.json")
    names={p["agent_id"]:f"P{p['selected_rank']:02}" for p in config["cohort"]}
    _,original_events=traces(control,names)
    for key,item in actual.items():
        original=original_events[key]
        checked((original["day"],original["hour"],original["strategy"],original["outcome"],original["delivery"])==
                (item["day"]+1,item["hour"],item["strategy_type"],item["outcome_type"],item["support_delivery_status"]),
                "Prefix event differs from its control trace")
    hourly,_=traces(candidate,names)
    linked=defaultdict(dict)
    reads=Counter()
    for (actor,day,hour),events in sorted(hourly.items()):
        route,packet,plans,_=route_details(events)
        if not packet or route.get("status")!="accepted":
            continue
        visible={e["episode_id"]:e for e in packet["inputs"].get("recent_task_episodes",[])}
        for eid in route.get("input_episode_ids",[]):
            source=actual.get((actor,eid))
            if not source or eid not in visible: continue
            checked(all(visible[eid].get(k)==v for k,v in source.items()),"Input memory and actual prefix episode disagree")
            reads[names[actor],day]+=1
            by_day=linked[actor,eid]
            by_day.setdefault(day,dict(talkingdata_day=day,simulation_day=day-1,hour=hour,choice=route["executed_choice"],
                                      task_started=route["task_started"],messages_sha256=digest(plans[0]["messages"])))
    people={}
    for actor,name in names.items():
        keys=[key for key in linked if key[0]==actor]
        if not keys: continue
        chosen=max(keys,key=lambda key:(len(linked[key]),actual[key]["support_delivery_status"]=="delivered",
                                        actual[key]["day"],actual[key]["hour"],key[1]))
        event=dict(actual[chosen])
        event["simulation_day"]=event.pop("day")
        event["talkingdata_day"]=event["simulation_day"]+1
        people[name]=dict(source=event,first_valid_read_each_day=list(linked[chosen].values()))
    return dict(day_convention="simulation_day starts at 0; talkingdata_day starts at 1",
                source_episode_count=len(actual),matched_read_count={f"{p}/D{d}":n for (p,d),n in sorted(reads.items())},
                example_by_person=people)


def baseline_certificate(oldfolder,newfolder):
    config=read(newfolder/"resolved_config.json")
    after_file=Path(config["settings"]["PROTO_RESUME_DAY3"])
    proof=read(after_file.with_suffix(".certificate.json"))
    replay=newfolder.parent/proof["replay_group"]
    replay_cfg=read(replay/"resolved_config.json")
    prior=read(Path(replay_cfg["settings"]["PROTO_RESUME_DAY3"]))
    after=read(after_file)
    origin=read(newfolder/"branch_origin.json")
    unchanged=deepcopy(prior["data"])
    unchanged["design"]["source_sha256"]=after["data"]["design"]["source_sha256"]
    expected_flags={"PROTO_TASK_PHONE_POLICY":"separate","PROTO_GOAL_CONTINUITY":"persistent"}
    checked(unchanged==after["data"] and proof["checkpoint_after"]==after["sha256"]==origin["checkpoint_sha256"]
            and config["source_sha256"]==proof["source_sha256"]==after["data"]["design"]["source_sha256"]
            and proof["checkpoint_before"]==prior["sha256"] and origin["parent_group"]==oldfolder.name
            and all(config["settings"][k]==v for k,v in expected_flags.items())
            and all(proof[k]==v for k,v in {"fresh_requests":0,"model_exchanges":761,"matched_hours":288,"matched_daily_statuses":15}.items()),
            "Common repaired history, configuration or strict replay failed")
    return proof


def create(oldfolder,newfolder,db):
    old,new=build(oldfolder,db),build(newfolder,db)
    old_people,new_people=per_person(oldfolder),per_person(newfolder)
    proof=baseline_certificate(oldfolder,newfolder)
    accounting=audit(newfolder,db)
    checked(accounting["native_transport"]["mode"]=="match"
            and accounting["native_transport"]["records_sha256"]==old["model_meter"]["post_boundary_branch_transport"]["records_sha256"],
            "Unexpected matched-answer source")
    receipt=read(newfolder/"acceptance.json")
    return dict(control=oldfolder.name,candidate=newfolder.name,split=new["split"],
                strict_history_replay=proof,cohort_inputs=new["input_sha256"],acceptance=receipt["stability_gate"],
                native_completed=receipt["run_complete"],acceptance_ok=receipt["acceptance_ok"],issues=receipt["issues"],
                common_valid=common_hours(old,new),baseline_tasks=old_people,candidate_tasks=new_people,
                baseline_availability=old["all_people"],candidate_availability=new["all_people"],
                candidate_crossday_examples=new["verified_cross_day_reads"],inherited_memory=inherited_links(oldfolder,newfolder,db),
                model_accounting=accounting,
                candidate_daily=read(newfolder/"seven_day_cohort_report.json")["generated_by_day"])


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    for key in ("control","candidate","database","output"):
        cli.add_argument(key,type=Path)
    args=cli.parse_args()
    if args.output.exists(): cli.error("Choose a new output path")
    write_json(args.output,create(args.control,args.candidate,args.database))
