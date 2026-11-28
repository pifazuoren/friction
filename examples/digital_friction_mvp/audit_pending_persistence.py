"""Link successive actual pending hours, midnight SQLite snapshots and P01's archived menu draws."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from audit_hourly_confidence import write_json
from audit_pending_hours import activity_export, db_actions, require
from check_hourly_choice_evidence import request_payload
from proto.app_entry.wire import parse_compact_reply
from run_login_value_pairs import read_trace
from score_weekly_behavior import digest, read, route_details, traces


EVIDENCE = ("pre_hour_psychology", "recent_task_episodes", "latest_reflection")
COUNTERS = ("helplessness_score", "trust_in_apps", "avoidance_tendency", "negative_event_count",
            "intercept_count", "help_request_count", "success_count", "failure_count")
EXAMPLES = {("P01",4,9), ("P01",4,18), ("P01",7,9), ("P02",4,9), ("P02",6,19), ("P03",4,9), ("P03",5,21)}


def midnight_snapshots(folder, database):
    manifest, = read(folder/f"exp_group_manifest_{folder.name}.json")
    table = "as_" + manifest["exp_id"].replace("-", "_") + "_mvp_status"
    snapshots = {}
    with closing(sqlite3.connect(database.resolve().as_uri()+"?mode=ro", uri=True)) as conn:
        for actor,day,t,blob in conn.execute(f"SELECT agent_id,day,t,status_json FROM {table} WHERE day BETWEEN 3 AND 7"):
            require(t==1 and (actor,day) not in snapshots,"ambiguous midnight snapshot")
            status = json.loads(blob)
            ledger = status["proto_goal_state_json"]
            snapshots[actor,day] = dict(state={k:status[k] for k in COUNTERS},
                                         daily_reflections=status["daily_reflection_count"],
                                         goal=ledger.get("goal"),
                                         offers={oid:offer["status"] for oid,offer in ledger.get("opportunities",{}).items()})
    return snapshots


def bundle_at(inputs, day, hour):
    return [b for b in inputs["recent_simulated_bundles"] if (b["talkingdata_day"], b["hour"])==(day,hour)]


def four_days(folder, database):
    ids = {p["agent_id"]:f"P{p['selected_rank']:02d}" for p in read(folder/"resolved_config.json")["cohort"]}
    hourly,_ = traces(folder,ids)
    snapshots = midnight_snapshots(folder,database)
    activity = activity_export(folder)
    attempts = db_actions(folder,database)
    require(not attempts,"post-boundary SQLite settlements found in this specific archive")
    people, days, examples, next_steps = {}, [], [], Counter()
    activity_fields, opportunity_fields, descriptions = set(), set(), set()
    label_groups = defaultdict(Counter)
    first_task_hours = {}
    known_deadlines = 0
    executed_at = {k:next(e["executed_choice"] for e in v if e["kind"]=="hourly_intention")
                    for k,v in hourly.items()}
    for actor,who in ids.items():
        current_offers, prefix, needs_prefix = set(), None, None
        for day in range(4,8):
            count = Counter()
            at_start, at_end = snapshots[actor,day-1], snapshots[actor,day]
            require(at_start["state"]==at_end["state"],"overnight psychological values or event counters changed")
            for hour in range(24):
                events=hourly[actor,day,hour]
                route,plan,calls,_=route_details(events)
                require(plan is not None,"no actual Plan packet")
                inputs=plan["inputs"]
                presented=set(plan["targets"].values())
                published={e["opportunity_id"] for e in events if e["kind"]=="opportunity_published"}
                require(not (published & current_offers) and presented==current_offers | published,
                        "target ID lost or inserted without publication")
                if not presented:
                    continue
                count["pending_hours"]+=1
                count["new_tasks"]+=len(published)
                count["repeat_task_presentations"]+=len(current_offers)
                count["task_presentations"]+=len(presented)
                current_offers=presented
                require(route["goal_state_before"] is None and route["goal_state_after"] is None and not route["task_started"]
                        and not route["goal_cues"],"unexpected active goal, operation route or recall cue")
                require(not any(e["module"] in {"task_appraisal","strategy","helper","outcome","task"} for e in events),
                        "unexpected lower-level activity")
                needs_request,=[e for e in events if (e["module"],e["kind"],e.get("phase"))==("app_needs","request","initial")]
                needs_inputs=request_payload(needs_request)["inputs"]
                recent = inputs["recent_simulated_bundles"]
                require(recent==needs_inputs["recent_simulated_bundles"] and len(recent)==6,
                        "the recent-activity window differed between Needs and Plan in this archive")
                for previous in recent:
                    previous_clock=(actor,previous["talkingdata_day"],previous["hour"])
                    require(previous_clock<(actor,day,hour) and previous_clock in executed_at,"unmatched recent activity")
                    require((executed_at[previous_clock]=="leave_pending") ==
                            (previous.get("entry_status")=="intention_leave_pending"), "history label differs from execution")
                    activity_fields.update(previous)
                visible_labels=sum(row.get("entry_status")=="intention_leave_pending" for row in recent)
                group="0" if visible_labels==0 else "6" if visible_labels==6 else "1-5"
                first=who not in first_task_hours
                if first:
                    first_task_hours[who]=dict(day=day,hour=hour,recent_activity_rows=len(recent),prior_retain_labels=visible_labels,
                                              raw_action=(route.get("raw_choice") or {}).get("kind"),executed=route["executed_choice"])
                for scope in (["all"] if first else ["all","after_first"]):
                    group_counts=label_groups[who,scope,group]
                    group_counts["hours"]+=1
                    group_counts["raw_retain"]+=(route.get("raw_choice") or {}).get("kind")=="leave_pending"
                    group_counts["raw_unreadable"]+=route.get("raw_choice") is None
                    group_counts["executed_retain"]+=route["executed_choice"]=="leave_pending"
                    group_counts["execution_missing"]+=route["technical_failure"]
                for offer in inputs["available_opportunities"]:
                    opportunity_fields.update(offer)
                    descriptions.add(offer["visible_description"])
                    known_deadlines+=int(offer["known_deadline_sim_hour"] is not None)
                facts={k:inputs[k] for k in EVIDENCE}
                need_facts={k:needs_inputs[k] for k in EVIDENCE}
                if prefix is None:
                    prefix,needs_prefix=facts,need_facts
                require(facts==prefix and need_facts==needs_prefix,"new task memory, reflection or displayed psychology in candidate")
                require(need_facts["pre_hour_psychology"]==facts["pre_hour_psychology"],"displayed psychology differs by decision layer")
                for source,dest in (("helplessness_score","helplessness"), ("trust_in_apps","trust_in_apps"),
                                    ("avoidance_tendency","avoidance_tendency")):
                    require(at_start["state"][source]==facts["pre_hour_psychology"][dest],"Plan state differs from stored state")
                counts=activity[actor,day,hour]
                valid=route["executed_choice"]=="leave_pending"
                require(valid==(counts is not None) and (valid or route["technical_failure"]), "wrong task or phone scope")
                count["retained" if valid else "missing"]+=1
                if valid:
                    count["phone_active" if sum(counts.values()) else "phone_idle"]+=1
                next_key=actor,day+(hour==23),(hour+1)%24
                if next_key in hourly:
                    _,later,_,_=route_details(hourly[next_key])
                    old_tasks=set(plan["targets"].values())
                    new_tasks=set(later["targets"].values())
                    require(old_tasks<=new_tasks,"old task disappeared")
                    next_steps["compared_hour_pairs"]+=1
                    next_steps["only_same_tasks" if old_tasks==new_tasks else "same_plus_new"]+=1
                    next_steps["after_retained" if valid else "after_missing"]+=1
                    bundle=bundle_at(later["inputs"],day,hour)
                    require(len(bundle)==int(valid),"next Plan treated missing as observed or lost an actual phone hour")
                    if valid:
                        require(bundle[0]["app_context_counts"]==counts and bundle[0]["active"]==bool(counts),
                                "next Plan's specific ordinary activity differs from exported activity")
                        next_steps["verified_activity_read_next_hour"]+=1
                    else:
                        next_steps["verified_missing_not_inserted_next_hour"]+=1
                if (who,day,hour) in EXAMPLES:
                    raw,=[e for e in events if e["kind"]=="response" and e.get("call_id")==calls[0]["call_id"]]
                    body=parse_compact_reply(raw["raw"])
                    examples.append(dict(person=who,day=day,hour=hour,wire_reason=body["reason"],action=body["action"],
                                         confidence=body["confidence"],control=body["perceived_control"],executed=route["executed_choice"],
                                         needs=plan["digital_needs"]["dominant_need"],activities=counts,shown_tasks=len(presented)))
            require(at_end["goal"] is None and at_end["offers"]==dict.fromkeys(current_offers,"offered"),
                    "midnight ledger differs from the final menu")
            days.append(dict(person=who,day=day,**count,nightly_offers=len(current_offers),
                             reflection_count_after=at_end["daily_reflections"]))
        require(all(e["day"]<3 for facts in (prefix,needs_prefix) for e in facts["recent_task_episodes"]),
                "later event presented as older retained evidence")
        people[who]=dict(each_layer_task_evidence_stable_over_its_87_pending_hours=True, task_episode_count=len(prefix["recent_task_episodes"]),
                         episode_outcomes=dict(Counter(e["outcome_type"] for e in prefix["recent_task_episodes"])),
                         needs_episode_count=len(needs_prefix["recent_task_episodes"]), needs_evidence_sha256=digest(needs_prefix),
                         evidence_sha256=digest(prefix), previous_reflection_simulation_day=prefix["latest_reflection"].get("day"),
                         pre_hour_psychology=prefix["pre_hour_psychology"], midnight_state=snapshots[actor,3]["state"],
                         reflection_count_at_start=snapshots[actor,3]["daily_reflections"])
    return dict(run=folder.name, people=people, days=days, transitions=dict(next_steps), examples=examples,
                post_boundary_sqlite_episodes=len(attempts),
                recent_retention_labels=dict(first_actionable=first_task_hours,
                    by_person={who:{scope:{group:{field: label_groups[who,scope,group][field] for field in
                                 ("hours","raw_retain","raw_unreadable","executed_retain","execution_missing")}
                                 for group in ("0","1-5","6")}
                                         for scope in ("all","after_first")} for who in ids.values()},
                    recent_activity_keys=sorted(activity_fields), opportunity_keys=sorted(opportunity_fields),
                    actual_task_descriptions=sorted(descriptions),task_presentations_with_known_deadline=known_deadlines))


def p01_menu(directory):
    summary=read(directory/"summary.json")
    rows=[]
    for slot in summary["results"]:
        if slot["case"]!="P01-D4-09": continue
        events=read_trace(directory/"trials"/slot["trial"]/"trace")
        route,body,calls,_=route_details(events)
        reply,=[e for e in events if e["kind"]=="response" and e.get("call_id")==calls[0]["call_id"]]
        plan=parse_compact_reply(reply["raw"])
        require(route["executed_choice"]==slot["task_intent"],"public P01 action differs from execution")
        row=dict(trial=slot["trial"],repeat=slot["repeat"],arm=slot["condition"], wire_menu=body["actions"],
                 defer_choices=len(body["defer_options"]["o1"]), action=plan["action"], reason=plan["reason"],
                 app_plan_confidence=plan["confidence"], plan_request_hash=digest(calls[0]["messages"]),
                 entered=route["task_started"], operation_started=slot["operation_started"], actual_help=slot["support_request_sent"])
        samples=[e for e in events if e["kind"]=="sample" and e["module"] in {"strategy","outcome"}]
        if row["entered"]:
            decision,=[e for e in events if (e["module"],e["kind"])==("task","decision")]
            strat, outcome=samples
            require(strat["module"]=="strategy" and outcome["module"]=="outcome" and decision["outcome_model"]=="appraisal_rule_v2",
                    "wrong native strategy or result path")
            weights=strat["final_weights"]
            require(weights==decision["requested_weights"] and strat["draw"]<=weights["attempt_self"]
                    and strat["action"]==decision["action"]=="attempt_self", "strategy draw did not select independent operation")
            dist=outcome["distribution"]
            require(dist["success_self"]+dist["failure_after_attempt"]<=outcome["draw"]<1
                    and outcome["action"]==decision["outcome"]=="abandon_midway", "invalid abandonment interval")
            row.update(raw_llm_weights=decision["llm_weights"],rule_weights=decision["rule_weights"],
                       sampled_strategy_weights=weights,strategy_draw=strat["draw"],strategy=strat["action"],
                       outcome_distribution=dist,outcome_draw=outcome["draw"],outcome=outcome["action"])
        else:
            require(not samples, "unexpected downstream decision on a retained task")
        rows.append(row)
    require(len(rows)==10,"incomplete frozen P01 menu comparison")
    return rows


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ("candidate","database","frozen_menu","output"):
        parser.add_argument(key,type=Path)
    args=parser.parse_args()
    report=four_days(args.candidate,args.database)
    report.update(frozen_p01=p01_menu(args.frozen_menu),new_model_requests=0,new_tokens=0)
    write_json(args.output,report)
    print(json.dumps(report["transitions"]))
