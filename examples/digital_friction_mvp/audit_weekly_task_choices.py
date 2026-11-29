"""Reconstruct offers, actual choice menus, executed actions and final task states in a seven-day run."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from uuid import UUID

from audit_pending_hours import db_actions, lower_decision, require
from check_hourly_choice_evidence import exchanges
from check_pending_reconsideration import check_pending_reconsideration
from proto.app_entry.wire import parse_compact_reply
from score_weekly_behavior import DAYS, read, route_details, traces

NAMED = {"engage_goal", "continue_goal", "defer_goal", "drop_goal", "recall_goal", "check_noticeboard"}
CLOSED = {"completed", "resolved_offline", "dropped", "expired"}


def final_offers(database, experiment, people):
    table = f"as_{str(UUID(experiment)).replace('-', '_')}_mvp_status"
    snapshots = {}
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        for actor, payload in conn.execute(f"SELECT agent_id,status_json FROM {table} WHERE day=7 AND t=1"):
            if actor not in people:
                continue
            ledger = json.loads(payload)["proto_goal_state_json"]
            require(actor not in snapshots and ledger["last_decided_hour"] == 167, "ambiguous final ledger")
            snapshots[actor] = ledger["opportunities"]
    require(set(snapshots) == set(people), "missing final resident snapshot")
    return snapshots


def menu_offers(packet):
    if packet is None:
        return {}, []
    observation = packet["inputs"]
    facts = {o["opportunity_id"]: o for o in observation["available_opportunities"]}
    current = observation.get("current_intention")
    if current:
        oid = current["opportunity_id"]
        facts[oid] = {**facts.get(oid, {}), **current}
    ids = {oid: oid for oid in facts}
    ids.update({o["goal_id"]: oid for oid, o in facts.items() if o.get("goal_id")})
    candidates = [ids[target] for target in packet.get("targets", {}).values()]
    require(len(candidates) == len(set(candidates)), "multiple menu tokens for one opportunity")
    return facts, candidates


def execution(route, events, stored):
    failed = [r for r in events if r["kind"] == "goal_outcome" and r["status"] == "technical_failure"]
    if failed:
        decision, = [r for r in events if (r["module"], r["kind"], r["status"]) == ("task", "decision", "technical_failure")]
        require(len(failed) == 1 and stored is None and failed[0]["operation_started"] is False
                and route["task_started"], "technical failure contradicts recorded operation")
        return {"entered": True, "technical_failure": True, "operation_started": False,
                "help_requested": bool(decision.get("support_request_id")), "help_delivered": False}
    lower = lower_decision(route, events, stored)
    if route["task_started"]:
        require(stored is not None, "missing lower-stage settlement")
        retry = lower.pop("retry_review", None) or {}
        if retry:
            lower["retry_review"] = {k: retry[k] for k in ("status", "next_review_at_sim_hour") if k in retry}
        lower["technical_failure"] = False
    return lower


def task_response(oid, selected, choice, marked):
    if not choice:
        return "no_valid_task_choice"
    if choice in NAMED:
        return choice if oid == selected else "another_item_selected"
    if choice == "leave_pending":
        if marked is None:
            return "menu_left_pending_unassigned"
        return "leave_pending" if oid in marked else "no_targeted_action"
    return "no_targeted_action"


def omitted_noticeboard_target(events, route, packet, candidates):
    """Audit missing target suffixes without substituting an execution or changing the archived trajectory."""
    calls = exchanges(events, "app_plan", route)
    if not calls:
        return None
    outputs = [parse_compact_reply(response["raw"]) if response["kind"] == "response" else None
               for _, response, _ in calls]
    if (outputs[-1] or {}).get("action") != "check_noticeboard":
        return None
    tokens = [token for token in packet["actions"] if token.startswith("check_noticeboard@")]
    audit = dict(eligible_targets=len(tokens), first_reply_also_bare=(outputs[0] or {}).get("action") == "check_noticeboard")
    if len(tokens) == 1:
        token, = tokens
        aliases = dict(zip(packet["targets"], candidates, strict=True))
        audit["only_item"] = aliases[token.split("@")[1]]
    return audit


def outcome(status, marked):
    if status == "resolved_offline":
        return "offline_completed"
    if status == "completed":
        return "digital_completed"
    if status in CLOSED:
        return status
    return "open_left_pending" if marked else "open_other"


def audit(folder, database):
    folder = folder.resolve()
    config = read(folder / "resolved_config.json")
    people = {p["agent_id"]: f"P{p['selected_rank']:02}" for p in config["cohort"]}
    manifest, = read(folder / f"exp_group_manifest_{folder.name}.json")
    require(manifest["status"] == "ok" and manifest["total_days"] == 7, "expected a completed seven-day run")
    ledger = final_offers(database, manifest["exp_id"], people)
    hours, _ = traces(folder, people)
    require(set(hours) == {(a, d, h) for a in people for d in DAYS for h in range(24)}, "incomplete clocks")
    controls = {}
    for actor in people:
        records = [r for (a, _, _), es in hours.items() if a == actor for r in es if r["module"] == "hourly_intention"]
        policies = {r.get("pending_review_policy") for r in records if r["kind"] == "hourly_intention"}
        require(len(policies) == 1, "mixed policy within resident")
        controls[actor] = policies.pop()
        if controls[actor] == "event_v1":
            issues = []
            check_pending_reconsideration(records, issues)
            require(not issues, f"{people[actor]} event source check: {issues[:2]}")
    saved = db_actions(folder, database)
    items = {}
    for (a, day, hour), es in sorted(hours.items()):
        for e in (r for r in es if r["kind"] == "opportunity_published"):
            oid = e["opportunity_id"]
            offer = ledger[a][oid]
            require((a, oid) not in items and offer["template"]["task_id"] == e["task_id"]
                    and offer["source"] == e["source"], "published item differs from final ledger")
            items[a, oid] = dict(person=people[a], item=oid, source=e["source"], family=e["task_family"],
                                 published=[day, hour], deadline=e.get("known_deadline_sim_hour"),
                                 first_plan_fact=None, presentations=[],
                                 final_status=offer["status"], result=outcome(offer["status"], "left_pending_at_sim_hour" in offer))
    require(set(items) == {(a, oid) for a, offers in ledger.items() for oid in offers}, "missing item publication")
    counters = defaultdict(Counter)
    receipts = set()
    digital_completions = set()
    settled = set()
    omitted = []
    for key, events in sorted(hours.items()):
        actor, day, hour = key
        route, packet, _, _ = route_details(events)
        require(bool(route), "missing hourly execution")
        facts, candidates = menu_offers(packet)
        for oid in facts:
            item = items[actor, oid]
            if item["first_plan_fact"] is None:
                item["first_plan_fact"] = [day, hour]
        accepted = route.get("accepted_choice") or {}
        choice = route["executed_choice"]
        selected = route["opportunity_id"] if choice in NAMED else None
        if selected:
            require(selected in candidates and accepted.get("kind") == choice and
                    accepted.get("opportunity_id") in {None, selected}, "executed target absent from actual menu")
        lower = execution(route, events, saved.get(key))
        if key in saved:
            settled.add(key)
            require(selected and ledger[actor][selected]["template"]["task_id"] == saved[key]["task_id"],
                    "different task executed below Plan")
            if saved[key]["outcome_type"] in {"success_self", "success_with_help"}:
                require((actor, selected) not in digital_completions, "task completed online twice")
                digital_completions.add((actor, selected))
        counter = counters[people[actor]]
        counter["hours"] += 1
        counter["hours_with_menu"] += bool(candidates)
        counter["hours_with_multiple_items"] += len(candidates) > 1
        counter["menu_without_valid_task_choice"] += bool(candidates) and not choice
        counter["valid_menu_hours"] += bool(candidates) and bool(choice)
        counter["whole_menu_left_pending"] += choice == "leave_pending"
        counter["no_plan_request"] += packet is None
        counter["hours_with_explicit_helper_availability"] += type(route.get("helper_available")) is bool
        suppressed = route.get("suppressed_pending_ids", [])
        counter["hours_with_suppressed_held_item"] += bool(suppressed)
        counter["suppressed_held_item_hours"] += len(suppressed)
        counter["activity_failure_after_task_choice"] += bool(accepted and route["technical_failure"])
        counter["presentations"] += len(candidates)
        if choice == "check_noticeboard":
            receipt = route["noticeboard_result"]
            offer = ledger[actor][selected]
            require(receipt == offer["noticeboard_result"] and receipt["source"] == "community_noticeboard"
                    and receipt["task_id"] == offer["template"]["task_id"] and receipt["opportunity_id"] == selected
                    and receipt["sim_hour"] == 24 * (day - 1) + hour and offer["status"] == "resolved_offline"
                    and not lower["entered"] and (actor,selected) not in receipts, "offline completion receipt mismatch")
            receipts.add((actor, selected))
        if candidates and not choice:
            bare = omitted_noticeboard_target(events, route, packet, candidates)
            if bare:
                omitted.append(dict(person=people[actor], when=[day, hour], **bare))
        for oid in candidates:
            item = items[actor, oid]
            response = task_response(oid, selected, choice, route.get("left_pending_ids"))
            fact = facts[oid]
            cues = [dict(source=source, kind=c["kind"], origin_sim_hour=c["sim_hour"],
                         repeated_after_unanswered=bool(c.get("retry_after_unanswered")))
                    for source in ("reconsideration_cues", "recall_cues") for c in fact.get(source, [])]
            finding = dict(when=[day, hour], response=response, simultaneous_items=len(candidates), cues=cues)
            if day > item["published"][0] and item["source"] == "scheduled_login":
                description = fact.get("visible_description", "")
                finding["unchanged_tomorrow_wording_after_publication_day"] = (
                    "明天出门" in description and description == ledger[actor][oid]["visible_description"])
            if response == "defer_goal":
                finding["review_at_sim_hour"] = accepted["next_review_at_sim_hour"]
            if response == "check_noticeboard":
                finding["round_trip_minutes"] = route["noticeboard_result"]["round_trip_minutes"]
            if oid == selected and lower["entered"]:
                finding["execution"] = lower
            item["presentations"].append(finding)
    require(set(saved) == settled, "unmatched recorded settlement")
    for evidence, result in ((receipts, "offline_completed"), (digital_completions, "digital_completed")):
        require(evidence == {key for key, t in items.items() if t["result"] == result},
                f"completed {result} items differ from verified executions")
    people_summary = {}
    for person in sorted(people.values()):
        selected_items = [t for t in items.values() if t["person"] == person]
        people_summary[person] = summarize(selected_items, counters[person])
    all_items = sorted(items.values(), key=lambda t: (t["person"], t["published"], t["item"]))
    by_source = {s: breakdown([t for t in all_items if t["source"] == s]) for s in sorted({t["source"] for t in all_items})}
    total = summarize(all_items, sum(counters.values(), Counter()))
    return dict(run=folder.name, days=[4, 5, 6, 7], people=len(people), pending_review_policy=sorted({p or "unrecorded" for p in controls.values()}),
                totals=total, by_source=by_source, by_person=people_summary, items=all_items,
                unexecuted_bare_noticeboard_replies=omitted)


def breakdown(items):
    rows = [r for t in items for r in t["presentations"]]
    actual = [r["execution"] for r in rows if "execution" in r]
    first_dispositions = []
    after_hold = Counter()
    later_results = Counter()
    consecutive_after_missing = 0
    for item in items:
        presentations = item["presentations"]
        for prior, current in zip(presentations, presentations[1:]):
            day, hour = prior["when"]
            next_hour = [day + int(hour == 23), (hour + 1) % 24]
            if prior["response"] == "no_valid_task_choice" and current["when"] == next_hour and not current["cues"]:
                consecutive_after_missing += 1
        disposition = next((r["response"] for r in presentations if r["response"] in NAMED | {"leave_pending"}), None)
        first_dispositions.append(disposition or "no_attributable_choice")
        holds = [i for i, r in enumerate(item["presentations"]) if r["response"] == "leave_pending"]
        if holds:
            later = item["presentations"][holds[0] + 1:]
            after_hold["items"] += 1
            after_hold["later_actionable_again"] += bool(later)
            after_hold["later_with_observed_cue"] += any(r["cues"] for r in later)
            after_hold["later_operation_started"] += any(r.get("execution", {}).get("operation_started") for r in later)
            later_results[item["result"]] += 1
    return dict(items=len(items), presentations=len(rows), repeated_presentations=len(rows)-sum(bool(t["presentations"]) for t in items),
                final_results=dict(Counter(t["result"] for t in items)), first_response=dict(Counter(
                    t["presentations"][0]["response"] if t["presentations"] else "not_offered_in_plan" for t in items)),
                first_attributed_disposition=dict(Counter(first_dispositions)),
                after_first_recorded_hold={**after_hold, "final_results":dict(later_results)},
                responses=dict(Counter(r["response"] for r in rows)),
                recued_presentations=sum(bool(r["cues"]) for r in rows),
                next_hour_repeated_without_cue_after_no_valid_task_choice=consecutive_after_missing,
                cue_kind=dict(Counter(c["kind"] for r in rows for c in r["cues"])),
                cue_responses=dict(Counter(r["response"] for r in rows if r["cues"])),
                unchanged_tomorrow_after_publication_day=sum(bool(r.get("unchanged_tomorrow_wording_after_publication_day")) for r in rows),
                items_with_unchanged_tomorrow_after_publication_day=sum(
                    any(r.get("unchanged_tomorrow_wording_after_publication_day") for r in t["presentations"]) for t in items),
                explicit_plan_appointments=sum(r["response"] == "defer_goal" for r in rows),
                lower_review=dict(Counter(a["retry_review"]["status"] for a in actual if a.get("retry_review"))),
                entered=len(actual), started=sum(a["operation_started"] for a in actual),
                help_requested=sum(a["help_requested"] for a in actual), help_delivered=sum(a["help_delivered"] for a in actual),
                lower_technical_failures=sum(a["technical_failure"] for a in actual),
                settled_outcome=dict(Counter(a["outcome"] for a in actual if a.get("outcome"))))


def summarize(items, counters):
    counts = breakdown(items)
    require(counts["presentations"] == counters["presentations"], "per-hour and per-item counts differ")
    return {**counts, "hours":dict(counters)}


def markdown(report):
    t = report["totals"]
    final = t["final_results"]
    first = t["first_response"]
    hours = t["hours"]
    names = {"scheduled_login":"每日安排的登录任务", "natural_context":"日常活动中产生的任务", "existing_pending":"先前已存在的任务"}
    sources = "，".join(f"{names.get(source, source)} {part['items']} 项" for source, part in report["by_source"].items())
    rows = ["# 第 4–7 天逐人逐事项核对", "", f"运行 `{report['run']}`。前 3 天用于回放，下面统计后 4 天的小时决策。",
            "", f"{report['people']} 位模拟人物共收到 {t['items']} 项任务，其中{sources}。实际发给计划模型的菜单共出现任务 {t['presentations']} 项次，"
            f"覆盖 {hours.get('hours_with_menu', 0)} 个人小时。其中 {hours.get('valid_menu_hours', 0)} 个小时有可执行的任务决定，"
            f"{hours.get('menu_without_valid_task_choice', 0)} 个小时缺少有效任务决定。首次展示时，{first.get('check_noticeboard', 0)} 项直接查公告栏，"
            f"{first.get('leave_pending', 0)} 项随菜单一起保留，{first.get('no_valid_task_choice', 0)} 项未取得有效任务回答。",
            "", f"到第 7 天结束，{final.get('offline_completed', 0)} 项在模拟公告栏查到地点，{final.get('digital_completed', 0)} 项在模拟线上办成，"
            f"{final.get('dropped', 0)} 项明确放弃，{final.get('expired', 0)} 项到期，"
            f"{final.get('open_left_pending', 0) + final.get('open_other', 0)} 项仍未结案。",
            "", "| 人物 | 收到任务 | 首见即查公告栏 | 首见先留着 | 首见未获有效回答 | 最终线下办成 | 最终线上办成 | 尚未结案 | 开始操作次数 | 求助请求次数 |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for p, person in report["by_person"].items():
        f = person["final_results"]
        ff = person["first_response"]
        rows.append(f"| {p} | {person['items']} | {ff.get('check_noticeboard', 0)} | {ff.get('leave_pending', 0)} | "
                    f"{ff.get('no_valid_task_choice', 0)} | {f.get('offline_completed', 0)} | {f.get('digital_completed', 0)} | "
                    f"{f.get('open_left_pending', 0) + f.get('open_other', 0)} | {person['started']} | {person['help_requested']} |")
    logins = report["by_source"].get("scheduled_login")
    if logins:
        end = logins["final_results"]
        rows.extend(["", f"单独看 {logins['items']} 项登录任务，{end.get('offline_completed', 0)} 项通过公告栏办成，"
                     f"{end.get('open_left_pending', 0)} 项至期末仍被明确保留，"
                     f"{logins['first_attributed_disposition'].get('no_attributable_choice', 0)} 项全程没有取得可归到该事项的有效处置。"])
    rows.extend(["", f"有记录的再次考虑线索共出现在 {t['recued_presentations']} 个任务项次。"
                 f"小时计划中明确预约 {t['explicit_plan_appointments']} 次。进入线上策略选择 {t['entered']} 次，"
                 f"实际开始模拟操作 {t['started']} 次，发出求助 {t['help_requested']} 次，帮助实际送达 {t['help_delivered']} 次。",
                 "", "逐项 JSON 记录每次菜单展示、同屏事项数、当次动作、再次展示的线索及最终状态。"
                 "同一小时保留多个事项只算一次小时选择。人物选择另一项时，其他同屏事项单独标记。",
                 "", "任务来源取自发布事件，菜单取自实际发送给模型的首轮消息。线下结案核对了公告栏回执与末日 SQLite 记录，"
                 "线上操作核对了执行记录与 SQLite 任务结算。所有任务行为均发生在模拟环境中。", ""])
    held = t["after_first_recorded_hold"]
    if held.get("items"):
        end = held["final_results"]
        rows.extend([f"{held['items']} 项任务曾被明确保留。其中 {held['later_actionable_again']} 项后来再次进入可选菜单，"
                     f"{held['later_with_observed_cue']} 项有可核对的触发线索。到期末，"
                     f"{end.get('offline_completed', 0)} 项在线下办成，{end.get('digital_completed', 0)} 项在线上办成。", ""])
        if report["pending_review_policy"] == ["event_v1"]:
            rows.extend([f"已保留事项按规则暂时移出菜单，累计 {t['hours'].get('suppressed_held_item_hours', 0)} 个事项小时。"
                         f"环境在 {t['hours'].get('hours_with_explicit_helper_availability', 0)}/{t['hours']['hours']} 个人小时"
                         "给出了家人此刻有空或无空的明确通知。缺少通知时，无法触发“家人刚有空”这类提醒。", ""])
    older = t["items_with_unchanged_tomorrow_after_publication_day"]
    if older:
        rows.extend([f"另有 {older} 项登录任务在发布日之后仍出现在可选菜单，并沿用原句“您明天出门去参加活动”，"
                     f"共 {t['unchanged_tomorrow_after_publication_day']} 项次。跨日数据无法用来估计活动临近造成的变化。", ""])
    bare = report["unexecuted_bare_noticeboard_replies"]
    if bare:
        unique = sum(r["eligible_targets"] == 1 for r in bare)
        rows.extend([f"{len(bare)} 个未获得有效任务选择的小时里，最后模型答复写了 `check_noticeboard` 并漏填事项编号。"
                     f"当时 {unique} 个小时只有一个合法公告栏选项，"
                     f"{sum(r['eligible_targets'] > 1 for r in bare)} 个小时有多个公告栏选项。"
                     "这些小时仍按技术缺失统计，实际线下办理次数以环境回执为准。", ""])
    repeated = t["next_hour_repeated_without_cue_after_no_valid_task_choice"]
    if repeated:
        rows.extend([f"另有 {repeated} 次事项展示紧跟在上一小时的无效任务回答之后，同一事项又进入菜单，本小时没有相应的新线索。"
                     "这类重复不能记作人物作出了两次暂缓决定。", ""])
    return "\n".join(rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("database", type=Path)
    parser.add_argument("output", type=Path, help="Output JSON path. Markdown uses the same filename stem.")
    args = parser.parse_args()
    result = audit(args.folder, args.database)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    args.output.with_suffix(".md").write_text(markdown(result), encoding="utf-8")
    print(json.dumps(result["totals"], ensure_ascii=False))
