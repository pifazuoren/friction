"""Rebuild P02's two archived weeks and measure the direct role of recent category cues in Plan. Offline."""
import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
import os
from pathlib import Path
import random

from audit_pending_hours import activity_export
from check_hourly_choice_evidence import exchanges, request_payload
from check_hourly_intention_run import decode_received_plan
from proto.app_entry.wire import parse_compact_reply
from proto.branch_replies import BranchReplies
from score_login_information_value import verify_run
from score_weekly_behavior import digest, read, route_details, traces


ROOT = Path(__file__).resolve().parents[2]
RUNS = ROOT / "agentsociety_data/runs"
JOINT = RUNS / "scheduled_login/scheduled_login_20261128_210152_5a8a01"
SEPARATE = RUNS / "scheduled_login/scheduled_login_20261129_002350_6efc9b"
WORK = RUNS / "pending_cause_20261129/p02"
PUBLIC = ROOT / "report/2026结项/仓库发布/2026-11-29/p02-pending-cause.json"
SOCIAL = "communication_social_context"
CATEGORY_FIELDS = ("app_context_counts", "primary_context", "opened_channel")
VISIBILITY = "使用过的 App 类别未提供；原有用机记录、打开次数均保留。"
DAYS = (4, 5, 6, 7)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_lines(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def masked_messages(messages):
    require([m["role"] for m in messages] == ["system", "user"], "unexpected conversation shape")
    body = request_payload({"messages": messages})
    original = json.dumps(body, ensure_ascii=False)
    require(messages[1]["content"].endswith(original), "archive JSON serialization changed")
    prefix = messages[1]["content"][:-len(original)]
    previous = body["inputs"]["recent_simulated_bundles"]
    require(len(previous) == 6 and any(row["active"] for row in previous), "no recent category exposure")
    for row in previous:
        require(sum(row["app_context_counts"].values()) == row["active_event_app_exposures"]
                and bool(row["active_event_app_exposures"]) == row["active"], "bad recent activity")
        if row["active"]:
            for field in CATEGORY_FIELDS:
                del row[field]
        require(SOCIAL not in json.dumps(row), "recent category still exposed in another row field")
    body["inputs"]["recent_simulated_category_visibility"] = VISIBILITY
    return [messages[0], {**messages[1], "content": prefix + json.dumps(body, ensure_ascii=False)}]


def verify_pair(control, treatment):
    a, b = (request_payload({"messages": messages}) for messages in (control, treatment))
    require(control[0] == treatment[0] and control != treatment, "incorrect pair")
    require(b["inputs"].pop("recent_simulated_category_visibility") == VISIBILITY, "missing masking explanation")
    for before, after in zip(a["inputs"]["recent_simulated_bundles"], b["inputs"]["recent_simulated_bundles"], strict=True):
        if before["active"]:
            require(not (set(after) & set(CATEGORY_FIELDS)), "category still visible")
            after.update({k: before[k] for k in CATEGORY_FIELDS})
    require(a == b, "pair changed another input")


def social_rank(values, categories):
    highest = max((values.get(name, 0) for name in categories), default=0)
    if not highest:
        return "no_activity", []
    leaders = sorted(name for name in categories if values.get(name, 0) == highest)
    if SOCIAL not in leaders:
        return "below", leaders
    return ("unique_high" if len(leaders) == 1 else "tied_high"), leaders


def menu_habit_exposure(day, hour, body, needs_input, messages):
    daily = [item.removeprefix("habitual_app@open:") for item in body["actions"] if item.startswith("habitual_app@open:")]
    require(len(daily) == len(set(daily)) and SOCIAL in daily, "ordinary menu missing or duplicated a channel")
    shown, counts = body["inputs"]["day1_3_habit"], needs_input["day1_3_habit"]
    result = dict(day=day, hour=hour, daily_menu=daily, social_menu_position=daily.index(SOCIAL)+1,
                  same_hour_activity=shown["same_hour_active"], plan_messages_sha256=digest(messages))
    for name, share_key, count_key, scope in (
        ("same_hour_offered", "same_hour_historical_share", "same_hour_context_counts", daily),
        ("same_hour_all", "same_hour_historical_share", "same_hour_context_counts", None),
        ("overall_all", "overall_historical_share", "overall_context_counts", None),
    ):
        share, count = shown[share_key], counts[count_key]
        options = scope if scope is not None else sorted(set(share) | set(count))
        rank, leaders = social_rank(share, options)
        require((rank, leaders) == social_rank(count, options), "rounding changed the ranking shown in Plan")
        if rank == "no_activity":
            require(shown["same_hour_active"] == {"seen":3, "active":0}, "unknown device history cannot imply inactivity")
        result[name] = dict(rank=rank, leaders=leaders, social_share=share.get(SOCIAL, 0))
    return result


def archive(folder):
    actor, = [row["agent_id"] for row in read(folder / "resolved_config.json")["cohort"] if row["selected_rank"] == 2]
    hourly, _ = traces(folder, [actor])
    exported = activity_export(folder)
    source, days, morning, menus = {}, defaultdict(Counter), [], []
    separate = folder.name == SEPARATE.name
    tape = None
    if not separate:
        tape = BranchReplies(RUNS/"reflection_rebuild/control_04/answers.jsonl", replay=False, clock=None, original=None, match=True)
        require(read(folder/"day4_model_replies.json")["records_sha256"] == digest(sorted(digest(r) for r in tape.saved.values())),
                "transport recording differs from the archived week")
    for key, events in sorted(hourly.items()):
        _, day, hour = key
        route, body, _, _ = route_details(events)
        if not body or not body["targets"]:
            continue
        needs = exchanges(events, "app_needs", route)
        plans = exchanges(events, "app_plan", route)
        call, response, parsed = plans[0]
        observation, scores = request_payload(needs[0][0])["inputs"], needs[-1][2]["parsed"]
        require(call["phase"] == "initial" and call["model"] == "glm-4-flashx", "missing initial model call")
        require(all(body["digital_needs"][k] == scores[k] for k in ("need_pressures", "active_intent", "intensity_hint")),
                "the observed Needs did not reach Plan")
        require(not observation.get("available_opportunities") and not body["inputs"]["recent_task_episodes"]
                and not body["inputs"]["latest_reflection"], "unexpected task exposure or recent experience")
        counts = exported[key]
        require((counts is None) == bool(route["technical_failure"]), "export and execution differ")
        ctr = days[day]
        ctr["hours_with_task"] += 1
        if counts is None:
            ctr["missing"] += 1
        elif counts == {SOCIAL: 1}:
            ctr["one_social_open"] += 1
        elif counts == {}:
            ctr["no_activity"] += 1
        else:
            ctr["other_activity"] += 1
        choice = route.get("executed_choice")
        ctr["entered_task"] += route["task_started"]
        receipt = route.get("task_phone_resolution") or {}
        if separate and counts is not None:
            require(choice == "leave_pending" and receipt["source"] == "same_hour_majority"
                    and counts == receipt["app_context_counts"], "separate policy source/receipt mismatch")
            secondary = exchanges(events, "task_phone_activity", route)
            require(bool(secondary) == bool(counts), "ordinary activity call count contradicts rule")
            if secondary:
                secondary_call, secondary_response, secondary_parse = secondary[0]
                phone_body = request_payload(secondary_call)
                first = parse_compact_reply(secondary_response["raw"])
                require(secondary_parse["parsed"] == first and first["action"] == "open:" + SOCIAL
                        and len(phone_body["channels"]) > 1 and "leave_phone" not in phone_body["actions"],
                        "phone activity did not result from a valid category selection")
                ctr["model_chose_social_after_rule_set_use"] += 1
        if not separate:
            require(choice == "habitual_app" and parsed["parsed"]["app_context_counts"] == counts
                    and parse_compact_reply(response["raw"])["action"] == "habitual_app@open:" + SOCIAL,
                    "joint menu first reply does not match execution")
            menus.append(menu_habit_exposure(day, hour, body, observation, call["messages"]))
        if hour != 9:
            continue
        if tape is not None:
            for req, resp, _ in (needs[-1], plans[0]):
                transport = {k:req[k] for k in ("messages", "parameters")}
                clock_key = digest([actor, req["simulation_day"], float(req["tick_seconds"]), digest(transport)])
                matches = [r for (k, _), r in tape.saved.items() if k == clock_key and r["request"] == transport
                           and r["reply"] == resp["raw"]]
                require(len(matches) == 1, "09:00 Needs/Plan not reproduced by the native recording")
        previous = body["inputs"]["recent_simulated_bundles"]
        morning.append(dict(day=day, hour=hour, history=body["inputs"]["day1_3_habit"],
                            needs_same_hour_counts=observation["day1_3_habit"]["same_hour_context_counts"],
                            needs_same_hour_primary=observation["day1_3_habit"]["same_hour_primary_counts"],
                            profile=observation["stable_profile"], state=body["inputs"]["pre_hour_psychology"],
                            needs_keys=list(observation), plan_input_keys=list(body["inputs"]),
                            plan_channels=body["channels"], visible_tasks=len(body["targets"]),
                            visible_descriptions=sorted({o["visible_description"] for o in body["inputs"]["available_opportunities"]}),
                            dominant_need=body["digital_needs"]["dominant_need"], social_need=scores["need_pressures"]["social_need"],
                            habitual_need=scores["need_pressures"]["habitual_check_need"],
                            recent_activity=[dict(hour=r["hour"], day=r["talkingdata_day"], active=r["active"],
                                                  counts=r["app_context_counts"]) for r in previous],
                            first_wire_action=(parse_compact_reply(response["raw"]) or {}).get("action"),
                            source_call_id=call["call_id"], control_sha256=digest(call["messages"]),
                            needs_reply_sha256=digest(needs[-1][1]["raw"]), executed=choice))
        source[day] = call
    require(sum(d["hours_with_task"] for d in days.values()) == 87 and sorted(source) == list(DAYS), "incomplete P02 week")
    summary = dict(group=folder.name, daily_counts={str(k):dict(v) for k,v in days.items()}, mornings=morning)
    if menus:
        summary["menu_habit_exposure"] = dict(
            hours=len(menus), first_daily_option_social=sum(m["social_menu_position"] == 1 for m in menus),
            ranking_counts={key:dict(Counter(m[key]["rank"] for m in menus))
                            for key in ("same_hour_offered", "same_hour_all", "overall_all")}, rows=menus,
        )
    return summary, source


def builds():
    joint, calls = archive(JOINT)
    split, _ = archive(SEPARATE)
    rows = []
    for day, call in calls.items():
        arms = {"control": call["messages"], "treatment": masked_messages(call["messages"])}
        verify_pair(arms["control"], arms["treatment"])
        for arm, messages in arms.items():
            for repeat in range(1,4):
                rows.append(dict(id=f"p02-d{day}-09-{arm}-{repeat}", case_id=f"P02-D{day}-09", day=day, hour=9,
                                 arm=arm, repeat=repeat, messages=messages, parameters=call["parameters"], model=call["model"]))
    random.Random(20261129).shuffle(rows)
    other = verify_run(RUNS/"login_value/paired_20261128_01")
    locations = [{k:r[k] for k in ("case", "arm", "repeat", "hourly_action", "target_entered", "operation_started",
                                     "outcome", "strategy", "opened_channel")} for r in other["decisions"]
                 if r["case"] in ("P02-D4-09","P02-D4-15")]
    require(len(locations) == 12, "incomplete location comparison")
    return rows, {"joint_archive":joint, "separate_archive":split,
                  "separate_location_experiment":{"scenarios":other["scenarios"], "decisions":locations}}


def save_design(path, design):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.exists():
        require(read_lines(path) == design, f"existing design disagrees: {path}")
        return
    with open(path, "x", encoding="utf-8", opener=lambda name, flags: os.open(name, flags, 0o600)) as out:
        for row in design:
            out.write(json.dumps(row, ensure_ascii=False)+"\n")


def score(design, folder):
    answers = read_lines(folder/"answers.jsonl")
    by_id = {a["id"]:a for a in answers}
    require(len(answers) == len(by_id) == len(design) and set(by_id) == {d["id"] for d in design},
            "missing, unexpected or repeated answer")
    seal = read(folder.parent/"dispatch-design.json")
    require(seal["design_sha256"]["p02"] == sha256((folder/"design.jsonl").read_bytes()).hexdigest()
            and [a["id"] for a in answers] == [k for k in seal["order"] if k in by_id], "seal/order mismatch")
    rows = []
    usage, response_ids = Counter(), set()
    for d in design:
        a = by_id[d["id"]]
        sent, = read(folder/"wire"/(d["id"]+".json"))
        request = {k:d[k] for k in ("messages", "parameters")}
        require(sent["request"] == request and sent["dispatched"]
                and digest(request) == sent["request_sha256"] == a["request_sha256"], "dispatch mismatch")
        row = {k:d[k] for k in ("id","day","hour","arm","repeat")}
        row.update(messages_sha256=digest(d["messages"]), request_with_parameters_sha256=digest(
            {k:d[k] for k in ("messages", "parameters")}))
        if "raw" not in a or not isinstance(a["raw"], str):
            require("error" in a and sent["state"] == "error", "unverified transport error")
            row.update(status="transport_error", choice=None)
        else:
            raw = a["raw"]
            require(sent["state"] == "answered" and raw == sent["raw"] and sent["model"] == d["model"]
                    and a["response_id"] == sent["response_id"] and sent["response_id"] not in response_ids
                    and sent["usage"] == a["usage"], "unverified or duplicate response")
            response_ids.add(sent["response_id"])
            usage.update({k:v for k,v in a["usage"].items() if type(v) is int})
            row["reply_sha256"] = digest(raw)
            wire = parse_compact_reply(raw) or {}
            row["wire_action"] = wire.get("action")
            try:
                plan = decode_received_plan(raw, None, request_payload(d), compact=True)
            except (KeyError, ValueError, TypeError) as error:
                row.update(status="rejected_by_archived_contract", choice=None, error=str(error))
            else:
                kind = plan["intent"]["kind"]
                choice = ("open_social" if wire["action"] == "habitual_app@open:" + SOCIAL else kind)
                row.update(status="valid", choice=choice, first_action=wire["action"], confidence=plan["confidence"],
                           app_counts=plan["app_context_counts"])
        rows.append(row)
    by_arm, by_day = defaultdict(Counter), defaultdict(Counter)
    for row in rows:
        outcome = row["choice"] or row["status"]
        by_arm[row["arm"]][outcome] += 1
        by_day[f"D{row['day']}/{row['arm']}"][outcome] += 1
    different, comparable, within = 0, 0, {}
    for day in DAYS:
        pairs = {}
        for arm in ("control", "treatment"):
            valid = {r["repeat"]:r["choice"] for r in rows if r["day"] == day and r["arm"] == arm and r["status"] == "valid"}
            pairs[arm] = valid
            within[f"D{day}/{arm}"] = {
                "different":sum(a < b and va != vb for a,va in valid.items() for b,vb in valid.items()),
                "comparable":len(valid) * (len(valid)-1) // 2,
            }
        for repeat in pairs["control"].keys() & pairs["treatment"].keys():
            comparable += 1
            different += pairs["control"][repeat] != pairs["treatment"][repeat]
    return dict(rows=rows, by_arm=dict(by_arm), by_day_and_arm=dict(by_day), within_cell_choice_disagreements=within,
                dispatched=len(rows), provider_answers=len(response_ids), usage=dict(usage),
                design_file_sha256=seal["design_sha256"]["p02"], answers_file_sha256=sha256((folder/"answers.jsonl").read_bytes()).hexdigest(),
                cross_arm_choice_disagreements={"different":different, "comparable":comparable})


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--work", type=Path, default=WORK)
    p.add_argument("--output", type=Path, default=PUBLIC)
    p.add_argument("--score", action="store_true")
    args = p.parse_args()
    design, public = builds()
    save_design(args.work/"design.jsonl", design)
    public.update(person="P02", days=list(DAYS), hour=9, replicates=3, model="glm-4-flashx",
                  unit="one synthetic resident, four fixed morning states",
                  estimand="effect of displaying recent simulated app categories directly to Plan, conditional on frozen Needs",
                  primary="first habitual_app@open:communication_social_context accepted by archived Plan contract per assigned call",
                  treatment="Hide category details from active recent bundles only; preserve activity and counts and mark category unavailable.",
                  control="Exact archived first joint Plan request and parameters. Fresh initial replies in both arms.",
                  request_count=len(design), design_sha256=digest(design),
                  status="prepared", evidence=[{k:r[k] for k in ("id","day","hour","arm","repeat")}
                                               | {"messages_sha256":digest(r["messages"])} for r in design])
    if args.score:
        public.update(status="measured", probe=score(design, args.work))
    if args.output.exists() and not args.score:
        require(read(args.output).get("status") != "measured", "will not replace measured results with design")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(public, ensure_ascii=False, indent=2, allow_nan=False)+"\n")
    print(public["status"], len(design), public.get("probe", {}).get("by_arm", {}))


if __name__ == "__main__":
    main()
