"""Explain each actionable archived hour using the actual decisions, activity export and SQLite."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3

from audit_hourly_confidence import decoded_status, write_json
from check_hourly_choice_evidence import exchanges, request_payload
from check_social_memory_run import load_rows
from proto.app_entry.wire import parse_compact_reply
from proto.branch_replies import BranchReplies
from proto.metrics import attempt_rows_table_name
from score_weekly_behavior import digest, read, route_details, traces


def require(condition, message):
    if not condition:
        raise ValueError(message)


def exchange_sources(folder, hourly, tape_file):
    """Identify exact tape reuse per instrumented call, and count native sends by matching message bodies."""
    tape = BranchReplies(tape_file, replay=False, match=True, clock=None, original=None)
    meter = read(folder/"day4_model_replies.json")
    http = Counter()
    replies = {}
    sends = {}
    for file in sorted((folder/"provider-http").glob("worker-*.jsonl")):
        for line in file.open():
            item = json.loads(line)
            dst = sends if item["event"] == "send" else replies
            require(item["id"] not in dst, "duplicate HTTP event")
            dst[item["id"]] = item
    for index, item in sends.items():
        if 200 <= replies.get(index, {}).get("status", 0) < 300:
            http[digest(item["messages"])] += 1
    counts, occurrence, result, used = Counter(), Counter(), {}, set()
    for _, events in sorted(hourly.items()):
        by_call = {r["call_id"]:r for r in events if r["kind"]=="response"}
        for call in (r for r in events if r["kind"]=="request"):
            complete = {k:call[k] for k in ("messages","parameters")}
            ident = [call["agent_id"], call["simulation_day"], float(call["tick_seconds"]), digest(complete)]
            key = digest(ident)
            occurrence[key] += 1
            pos = key, occurrence[key]
            recorded = tape.saved.get(pos)
            if recorded is not None:
                require(pos not in used and recorded["request"] == complete
                        and int(recorded["agent_id"]) == ident[0] and int(recorded["day"]) == ident[1]
                        and float(recorded["tick"]) == ident[2] and recorded["reply"] == by_call[call["call_id"]]["raw"],
                        "reused request, clock, occurrence or text differs from original")
                used.add(pos)
                source = "exact_archived_exchange"
            else:
                sig = digest(call["messages"])
                require(http[sig]>0, "no matching successful provider send for a fresh module call")
                http[sig] -= 1
                source = "fresh_matching_http_messages"
            counts[(call["module"],source)] += 1
            result[call["call_id"]] = dict(source=source, messages_sha256=digest(call["messages"]),
                                           request_with_parameters_sha256=digest(complete), reply_sha256=digest(by_call[call["call_id"]]["raw"]))
    fresh = sum(n for (_,kind),n in counts.items() if kind=="fresh_matching_http_messages")
    totals = dict(detailed_traced_calls=len(result), exact_reuses=len(used), fresh_matching_sends=fresh,
                  untraced_reuses_in_native_meter=meter["reused"]-len(used),
                  untraced_live_in_native_meter=meter["live"]-fresh,
                  successful_http_sends_without_named_trace=sum(http.values()),
                  by_module={f"{a}/{b}":n for (a,b),n in sorted(counts.items())})
    require(meter["mode"]=="match" and meter["records_sha256"]==digest(sorted(digest(r) for r in tape.saved.values()))
            and meter["baseline_records"]==len(tape.saved) and meter["errors"]==0
            and totals["untraced_live_in_native_meter"]==sum(http.values()),"inconsistent native model receipt")
    return result, totals


def db_actions(folder, db):
    manifest, = read(folder/f"exp_group_manifest_{folder.name}.json")
    table = attempt_rows_table_name(manifest["exp_id"])
    result = {}
    with closing(sqlite3.connect(db.resolve().as_uri()+"?mode=ro",uri=True)) as conn:
        for actor,day,t,tid,strategy,outcome,payload in conn.execute(
                f"SELECT agent_id,day,t,task_id,strategy_type,outcome_type,payload_json FROM {table} WHERE day BETWEEN 3 AND 6"):
            body = json.loads(payload)
            key = actor, day+1, int(t//3600)
            require(key not in result,"multiple distinct SQLite task rows in one comparison hour")
            result[key] = dict(task_id=tid, episode_id=body["episode_id"], strategy_type=strategy, outcome_type=outcome,
                               support_request_id=body["support_request_id"],support_delivery_status=body["support_delivery_status"],
                               support_request=body.get("support_request"), support_response=body.get("support_response"))
    return result


def lower_decision(route, events, saved):
    outcome = [r for r in events if r["kind"] == "goal_outcome"]
    require(len(outcome) == int(saved is not None), "SQLite and task outcome trace differ")
    helper = exchanges(events,"helper",route)
    if not outcome:
        require(not helper,"helper call without a matched SQLite settlement in this archive")
        return dict(entered=bool(route["task_started"]), operation_started=False, help_requested=False, help_delivered=False)
    event, = outcome
    require(all(event.get(k)==v for k,v in saved.items() if k not in {"support_request","support_response"}),
            "SQLite and task outcome fields differ")
    sent = bool(saved["support_request_id"])
    delivered = saved["support_delivery_status"]=="delivered"
    require(bool(helper)==sent, "helper receiver call and resident support request disagree")
    if sent:
        request = saved["support_request"]
        require(request["request_id"]==saved["support_request_id"] and request["task_id"]==saved["task_id"]
                and request["requester_agent_id"]==route["agent_id"], "SQLite request identity differs")
        call, _, _ = helper[0]
        payload = request_payload(call)
        require(call["phase"]=="initial" and call["task_id"]==saved["task_id"]
                and all(request.get(k)==v for k,v in payload["task"].items())
                and all(request.get(k)==v for k,v in payload.items() if k!="task"),
                "helper's actual first message differs from the stored request")
        if delivered:
            response = saved["support_response"]
            _, transport, parsed = helper[-1]
            actual_reply = parse_compact_reply(transport["raw"])
            require(parsed and parsed["status"]=="ok" and actual_reply == parsed["parsed"]
                    and response["responded"] and parsed["parsed"]["responded"]
                    and response["request_id"]==request["request_id"]
                    and response["helper_agent_id"]==request["helper_agent_id"]
                    and response["requester_agent_id"]==request["requester_agent_id"]
                    and all(response.get(k)==v for k,v in parsed["parsed"].items()),
                    "actual helper reply differs from delivered response")
    else:
        require(not delivered, "help marked delivered without a request")
    require(event["operation_started"] == (saved["outcome_type"] != "avoid_without_attempt"),
            "operation marker differs from recorded SQLite settlement")
    return dict(entered=bool(route["task_started"]), strategy=event["strategy_type"], outcome=event["outcome_type"],
                operation_started=event["operation_started"], help_requested=sent, help_delivered=delivered,
                retry_review=event.get("retry_review"))


def activity_export(folder):
    rows = {}
    for prefix in ("app_entry_rollout_hourly","app_entry_rollout_errors"):
        for r in load_rows(folder, prefix, folder.name):
            key = int(r["agent_id"]),int(r["talkingdata_day"]),int(r["hour"])
            require(key not in rows, "duplicate exported activity hour")
            rows[key] = (None if prefix.endswith("errors") else json.loads(r["app_context_counts_json"]))
    return rows


def compact_clock(route, body, task_by_opportunity):
    def task_id(visible):
        return task_by_opportunity[visible]["task_id"]
    return dict(visible_task_ids=[task_id(target) for target in body["targets"].values()] if body else None,
                current_goal=(route.get("goal_state_before") or {}).get("status"),
                known_next_review=(route.get("goal_state_before") or {}).get("next_review_at_sim_hour"),
                after_goal=(route.get("goal_state_after") or {}).get("status"),
                after_next_review=(route.get("goal_state_after") or {}).get("next_review_at_sim_hour"),
                recall_cue_kinds=[c["kind"] for c in route.get("goal_cues",[])])


def appointments_and_cues(hourly):
    counts = Counter()
    for events in hourly.values():
        route, body, _, _ = route_details(events)
        if not route:
            continue
        counts["explicit_plan_appointments"] += route.get("executed_choice") == "defer_goal"
        counts["scheduled_after_settlement"] += sum(
            (e.get("retry_review") or {}).get("status") == "scheduled" for e in events if e["kind"]=="goal_outcome")
        cues = route.get("goal_cues") or []
        counts["hours_with_recall_cue"] += bool(cues)
        counts["technical_failure_with_recall_cue"] += bool(cues) and route["technical_failure"]
        goal = route.get("goal_state_before") or {}
        due = goal.get("next_review_at_sim_hour")
        if due is None or due <= route["monotonic_sim_hour"] or goal.get("status") != "deferred":
            continue
        counts["pre_due_hours"] += 1
        targets = set(body["targets"].values()) if body else set()
        counts["pre_due_hours_without_plan"] += body is None
        counts["pre_due_hours_same_goal_in_action_menu"] += bool({goal["goal_id"],goal["opportunity_id"]} & targets)
        counts["pre_due_hours_same_goal_entered"] += route["task_started"] and route.get("goal_id")==goal["goal_id"]
    return dict(counts)


def public_plan_context(needs, plan, parsed_needs):
    current = plan["inputs"]
    pressure = parsed_needs["need_pressures"]
    require(pressure==plan["digital_needs"]["need_pressures"], "Needs scores did not reach Plan")
    return dict(needs_current_tasks=needs["inputs"].get("available_opportunities",[]),
                needs_environment=needs["inputs"].get("environment_cues"), plan_environment=current.get("environment_cues"),
                visible_descriptions=list(dict.fromkeys(t["visible_description"] for t in current["available_opportunities"])),
                visible_deadlines=list(dict.fromkeys(t["known_deadline_sim_hour"] for t in current["available_opportunities"])),
                need_scores=pressure, dominant_need=plan["digital_needs"]["dominant_need"],
                pre_hour_psychology=current["pre_hour_psychology"], recent_outcomes=dict(Counter(
                    ep["outcome_type"] for ep in current["recent_task_episodes"])),
                last_reflection_source=current["latest_reflection"].get("source"),
                action_menu=plan["actions"], defer_range_by_target={target:[int(options[0].rsplit("@",1)[1]),
                    int(options[-1].rsplit("@",1)[1])] for target,options in plan["defer_options"].items() if options})


def audit(candidate, control, db, tape, private):
    ids = {p["agent_id"]:f"P{p['selected_rank']:02}" for p in read(candidate/"resolved_config.json")["cohort"]}
    hourly, _ = traces(candidate,ids)
    old_hours, _ = traces(control,ids)
    require(hourly.keys()==old_hours.keys(), "different participant clocks")
    sources, provenance = exchange_sources(candidate,hourly,tape)
    db_new, db_old = db_actions(candidate,db), db_actions(control,db)
    export = activity_export(candidate)
    task_by_id = {e["opportunity_id"]:e for rows in hourly.values() for e in rows if e["kind"]=="opportunity_published"}
    rows = []
    person_days = defaultdict(Counter)
    task_days = defaultdict(Counter)
    menus = {}
    private.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(private,"w",encoding="utf-8",opener=lambda name,flags:os.open(name, flags, 0o600)) as raw_file:
        for key, events in sorted(hourly.items()):
            actor, day, hour = key
            route, plan, _, _ = route_details(events)
            if not plan or not plan["targets"]:
                continue
            person = ids[actor]
            calls = exchanges(events,"app_plan",route)
            need_calls = exchanges(events,"app_needs",route)
            need_request, _, need_parse = need_calls[-1]
            needs = request_payload(need_calls[0][0])
            old_route, _, _, _ = route_details(old_hours[key])
            original = parse_compact_reply(calls[0][1]["raw"]) or {}
            annotated = dict(plan, confidence_contract="annotate_v1")
            annotated["low_confidence_threshold"] = annotated.pop("minimum_confidence")
            contexts = public_plan_context(needs, plan, need_parse["parsed"])
            clock = compact_clock(route,plan,task_by_id)
            next_key = actor, day+(hour==23), (hour+1)%24
            next_clock = None
            if next_key in hourly:
                next_route,next_plan,_,_ = route_details(hourly[next_key])
                next_clock = compact_clock(next_route,next_plan,task_by_id)
            lower = lower_decision(route,events,db_new.get(key))
            old_lower = lower_decision(old_route,old_hours[key],db_old.get(key))
            counts = export[key]
            phone = route.get("task_phone_resolution") or {}
            if counts is None:
                require(route["technical_failure"],"absent activity without failure")
                phone_status = "technical_missing"
            else:
                phone_status = "ordinary_active" if sum(counts.values()) else "ordinary_idle"
                require(counts==phone["app_context_counts"] and phone_status==phone["status"],"secondary activity differs from export")
            first_status = decoded_status(calls[0][1]["raw"],None,annotated)
            clock_tasks = clock["visible_task_ids"]
            for task in clock_tasks:
                task_days[person,task][str(day)] += 1
            summary = person_days[person,day]
            summary["hours"] += 1
            summary["task_presentations"] += len(clock_tasks)
            summary[phone_status] += 1
            accepted = (route.get("accepted_choice") or {}).get("kind")
            summary[accepted or "task_choice_missing"] += 1
            summary["lower_decisions"] += lower["entered"]
            summary["actual_starts"] += lower["operation_started"]
            summary["help_requests"] += lower["help_requested"]
            prob = original.get("confidence")
            record = dict(person=person,day=day,hour=hour, **clock,
                          raw_action=original.get("action"),raw_confidence=prob,raw_perceived_control=original.get("perceived_control"),
                          first_parse=calls[0][2]["status"], last_parse=calls[-1][2]["status"],
                          first_valid_under_annotation=first_status["valid"],
                          repair_action=(parse_compact_reply(calls[-1][1]["raw"]) or {}).get("action") if len(calls)>1 else None,
                          model_reason=original.get("reason"), accepted_task_disposition=accepted, executed=route["executed_choice"],
                          phone=phone_status, app_counts=counts, lower=lower, next_hour=next_clock,
                          old_same_clock=dict(executed=old_route["executed_choice"],**old_lower),
                          target_catalog={token:task_by_id[oid]["task_id"] for token,oid in plan["targets"].items()},
                          needs=sources[need_request["call_id"]],plan=[sources[c["call_id"]] for c,_,_ in calls])
            # Deduplicate repeated factual inputs and action menus; keep a stable link for each person-hour.
            label=digest(contexts)
            menus[label]=contexts
            record["context_sha256"]=label
            rows.append(record)
            raw_file.write(json.dumps(dict(person=person,day=day,hour=hour, events=[
                r for r in events if r["module"] in ("app_needs","app_plan","task_phone_activity") and r["kind"] in
                ("request","response","parse","error")]),ensure_ascii=False)+"\n")
    private.chmod(0o600)
    return dict(group=candidate.name, old_same_clock_group=control.name,
                clocks_are_not_counterfactual_replicates=True, offline_requests=0, offline_tokens=0,
                provenance=provenance, post_boundary_sqlite_task_rows=dict(candidate=len(db_new),historical=len(db_old)),
                appointment_and_cue_checks=dict(candidate=appointments_and_cues(hourly),historical=appointments_and_cues(old_hours)),
                person_days={f"{who}/D{d}":dict(v) for (who,d),v in sorted(person_days.items())},
                task_presentations_by_day=[dict(person=p,task_id=t,days=dict(v),hours=sum(v.values()))
                                            for (p,t),v in sorted(task_days.items())],
                contexts=menus, hours=rows)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    for field in ("candidate","control","db","tape","private_messages","output"):
        parser.add_argument(field,type=Path)
    a=parser.parse_args()
    data=audit(a.candidate,a.control,a.db,a.tape,a.private_messages)
    write_json(a.output,data)
    print(json.dumps(dict(hours=len(data["hours"]),tasks=len(data["task_presentations_by_day"]),provenance=data["provenance"]),indent=2))
