"""Compare actual service choices in 30 matched hours, varying departure time or walking duration."""
import argparse
import asyncio
from collections import Counter, defaultdict
from getpass import getpass
import fcntl
from itertools import combinations
import json
import os
from pathlib import Path
from random import Random
import sys
from zipfile import ZipFile

from check_social_memory_run import request_packet
from frozen_login_value_world import _read, open_value_world, run_value_case
from proto.app_entry.intention_contract import assigned_task_menu_rotation
from proto.app_entry.wire import parse_compact_reply
from proto.runtime import SCHEDULED_LOGIN_SCENARIOS
from run_frozen_information_need import CASES, FLAGS, FixtureNeeds, PlanCaptured, assess, location_hash, selected
from run_frozen_phone_policy import BudgetJournal, archive_source, exports, verify_source
from run_habit_execution_probe import digest, write_json
from run_login_value_pairs import MODEL, fingerprint, read_trace, require
from score_login_information_value import _wire_observation, pair_disagreement

ARMS = ("urgency_tomorrow", "urgency_40min")
STUDIES = {"urgency": ARMS, "walking_cost": ("urgency_tomorrow", "walk_45min_tomorrow")}
WALK_MINUTES = {"urgency_tomorrow": 15, "urgency_40min": 15, "walk_45min_tomorrow": 45}
BUDGET = 210
SEED = 2026112907
ENDPOINTS = ("entered", "operation_started", "support_request_sent", "new_plan_appointment", "used_noticeboard")

def descriptions(study):
    short, other = STUDIES[study]
    texts = {arm: SCHEDULED_LOGIN_SCENARIOS[arm] for arm in (short, other)}
    if study == "walking_cost":
        old, new = (f"往返约{WALK_MINUTES[arm]}分钟" for arm in (short, other))
        require(texts[short].count(old) == 1 and texts[short].replace(old, new) == texts[other],
                "Walking scenarios must differ only in the posted round-trip duration")
    return texts


def study_flags(study):
    if study == "walking_cost":
        return {**FLAGS, "PROTO_PENDING_REVIEW_POLICY": "every_hour"}
    return FLAGS


def schedule(arms=ARMS):
    rng = Random(SEED)
    rotations = {}
    for index, case in enumerate(CASES):
        positions = [0, 1, 2, 3, index]
        rng.shuffle(positions)
        for repeat, rotation in enumerate(positions, 1):
            rotations[case, repeat] = rotation
    rows = []
    for repeat in range(1, 6):
        for phase in (0, 1):
            order = list(enumerate(CASES))
            rng.shuffle(order)
            for index, case in order:
                rows.append(dict(trial=f"{len(rows)+1:02}", case=case, repeat=repeat,
                                 condition=arms[(repeat+index+phase) % 2], rotation=rotations[case, repeat]))
    return rows


def check_menu(packet, rotation, case):
    actions = packet["actions"]
    require(len(actions)==4 and len(packet["targets"])==1 and len(set(actions))==4
            and len(packet["defer_options"])==1 and all(packet["defer_options"].values()),
            "Expected four substantive actions plus a separate, nonempty appointment window")
    require(packet["task_menu_order"]=={"version":"cyclic_v1", "rotation":rotation}
            and packet["confidence_contract"]=="annotate_v1" and "minimum_confidence" not in packet,
            "Rotation or confidence protocol differs")
    expected = {"leave_pending","engage_goal" if case["agent_id"] != 3 else "continue_goal","drop_goal","check_noticeboard"}
    require({action.split("@")[0] for action in actions}==expected, "Missing or extra handling option")
    return actions


async def preflight(frozen, out, study="urgency"):
    arms, texts = STUDIES[study], descriptions(study)
    cases, checks = selected(frozen), {}
    async with open_value_world(frozen, out/"preflight-world") as sim:
        os.environ.update(study_flags(study))
        for name, case in cases.items():
            canonical = None
            checks[name] = {}
            for rotation in range(4):
                pair = {}
                for arm in arms:
                    cap = FixtureNeeds()
                    path = out/"preflight"/name/str(rotation)/arm
                    try:
                        with assigned_task_menu_rotation(rotation):
                            await run_value_case(sim,frozen,case,arm,cap,path)
                    except PlanCaptured:
                        pass
                    needs, plan = cap.requests
                    actual = [r for r in read_trace(path) if r["kind"]=="request"]
                    require([r["module"] for r in actual]==["app_needs","app_plan"], "Did not reach native Plan")
                    pkt = request_packet(plan)
                    actions = check_menu(pkt, rotation, case)
                    if canonical is None:
                        canonical = actions
                    require(actions == canonical[rotation:]+canonical[:rotation],"Unexpected canonical rotation")
                    for request in cap.requests:
                        content = json.dumps(request,ensure_ascii=False)
                        require(texts[arm] in content and texts[arms[1-arms.index(arm)]] not in content,
                                "Absent or contradictory scenario")
                    write_json(path/"captured.json",cap.requests)
                    pair[arm] = dict(needs_sha256=fingerprint(needs), fixture_plan_sha256=fingerprint(plan),
                        normalized=[location_hash(r,arm,arms) for r in cap.requests], actions=actions,
                        targets=pkt["targets"], defer_options=pkt["defer_options"],
                        plan_observations_sha256=location_hash(pkt["inputs"],arm,arms), frozen_state_sha256=case["state_sha256"])
                require(pair[arms[0]]["normalized"]==pair[arms[1]]["normalized"],
                        "Wire pairs differ beyond the assigned scenario fact")
                checks[name][str(rotation)] = pair
    archive_source(out)
    with ZipFile(out/"experiment_source.zip", "a") as archive:
        base = Path(__file__).resolve().parent
        sources = {base / name for name in (Path(__file__).name, "run_frozen_information_need.py",
                                            "score_frozen_login_urgency.py", "check_pending_reconsideration.py")}
        for module in list(sys.modules.values()):
            filename = getattr(module, "__file__", None)
            if filename and Path(filename).suffix == ".py" and Path(filename).resolve().parent == base:
                sources.add(Path(filename).resolve())
        for path in sorted(sources):
            if path.name not in archive.namelist():
                archive.write(path,path.name)
    verify_source(out/"experiment_source.zip")
    write_json(out/"preflight.json",dict(study=study, model=MODEL, max_http=BUDGET, seed=SEED, order=schedule(arms), cases=checks,
        conditions=texts, flags=study_flags(study), source_sha256=digest(out/"experiment_source.zip"),
        manifest_sha256=digest(frozen/"manifest.json"), aa_sha256=digest(frozen/"aa-verified.json"),
        provider_requests=0, stage="Native Need and Plan actual requests; identical fixture Needs for controlled wire comparison."))
    print("Verified 24 native branches (12 paired Needs/Plan inputs), three people and four rotations; 0 provider requests.",flush=True)


async def export_target(sim, case):
    actor = sim._id2agent[case["agent_id"]]
    state = await actor.status.get("proto_goal_state_json", {})
    offer = state["opportunities"][case["opportunity_id"]]
    goal = state.get("goal") or {}
    if goal.get("opportunity_id") != case["opportunity_id"]:
        goal = offer.get("parked_goal") or {}
    return dict(opportunity_id=offer["opportunity_id"], task_id=offer["template"]["task_id"],
                status=offer["status"], goal_status=goal.get("status"),
                review_hour=goal.get("next_review_at_sim_hour"), noticeboard_result=offer.get("noticeboard_result"))


def score_trial(slot,case,proof,path,study="urgency"):
    arms = STUDIES[study]
    rows, activity, calls = read_trace(path/"trace"), _read(path/"export.json"), _read(path/"calls.json")
    result = assess(slot,case,proof,rows,activity,calls,arms=arms)
    route, = [r for r in rows if r["kind"]=="hourly_intention"]
    receipt = route.get("noticeboard_result")
    saved_target = _read(path/"target.json")
    require(saved_target["opportunity_id"]==case["opportunity_id"] and receipt==saved_target["noticeboard_result"],
            "Execution and saved opportunity disagree")
    observed_choice = result["task_intent"]
    accepted = route.get("accepted_choice") or {}
    require(observed_choice == accepted.get("kind"), "Task disposition differs from applied routing")
    init_goal = route.get("goal_state_before") or {}
    after = route.get("goal_state_after") or {}
    valid = result["task_valid"]
    if receipt is not None:
        require(observed_choice=="check_noticeboard" and receipt["source"]=="community_noticeboard"
                and receipt["opportunity_id"]==case["opportunity_id"]
                and receipt["sim_hour"]==(case["day"]-1)*24+case["hour"]
                and receipt["round_trip_minutes"]==WALK_MINUTES[slot["condition"]]
                and receipt["place"] and after["status"]=="resolved_offline" and after["linked_task_id"]==receipt["task_id"]
                and saved_target["status"]=="resolved_offline" and saved_target["task_id"]==receipt["task_id"]
                and not route["task_started"] and not result["support_request_sent"], "Unverified noticeboard receipt")
        result.update(entered=False, operation_started=False)
    require((receipt is not None) == (observed_choice=="check_noticeboard"), "Missing location acquisition receipt")
    appointment = accepted.get("next_review_at_sim_hour") if observed_choice=="defer_goal" else None
    require(appointment is None or appointment==after["next_review_at_sim_hour"] and after["status"]=="deferred",
            "Resident's explicit appointment did not reach the ledger")
    if appointment is not None:
        require(appointment==saved_target["review_hour"] and saved_target["status"]=="deferred",
                "Saved offer differs from explicit appointment")
    probes = {"app_needs","app_plan","task_appraisal","strategy","retry_review"}
    reqs = [r for r in rows if r["kind"]=="request"]
    usage = defaultdict(Counter)
    normalized = {}
    initial_raw = initial_plan_hash = None
    for r,c in zip(reqs,calls,strict=True):
        module = r["module"]
        usage[module].update(requests=1,repairs=int(r["phase"]=="repair"))
        usage[module].update({k:c["usage"][k] for k in ("prompt_tokens","completion_tokens","total_tokens")})
        if module not in probes or r["phase"] != "initial":
            continue
        measured = _wire_observation(c,module,dict(arm=slot["condition"],target_opportunity_id=case["opportunity_id"]),descriptions(study))
        require(measured, "Treatment reached another task")
        if module in {"app_needs","app_plan"}:
            normalized[module] = measured
        if module=="app_plan":
            packet = request_packet(c["request"])
            require(check_menu(packet,slot["rotation"],case)==proof["actions"] and packet["defer_options"]==proof["defer_options"],
                    "Live options differ from preflight")
            initial_raw = (parse_compact_reply(c["raw"]) or {}).get("action")
            initial_plan_hash = c["request_sha256"]
    retry = result["retry"] or {}
    if retry.get("status")=="scheduled":
        require(retry["next_review_at_sim_hour"]==saved_target["review_hour"] and saved_target["status"]=="deferred",
                "Post-outcome appointment differs from saved ledger")
    first_plan = next((r for r in rows if r["kind"]=="parse" and r["module"]=="app_plan" and r["phase"]=="initial"), {})
    decided = {"kind":observed_choice,"next_review_at_sim_hour":accepted.get("next_review_at_sim_hour")}
    return {**result,"preliminary_plan_action":initial_raw, "first_plan_status":first_plan.get("status"),
            "first_plan_low_confidence":(first_plan.get("parsed") or {}).get("low_confidence"),
            "displayed_actions":proof["actions"],
            "preexisting_appointment":init_goal.get("next_review_at_sim_hour"),
            "new_plan_appointment":(observed_choice=="defer_goal") if valid else None,
            "scheduled_initial_review":appointment, "post_outcome_review":retry.get("status"),
            "scheduled_post_outcome_review":retry.get("next_review_at_sim_hour"),
            "used_noticeboard":(receipt is not None) if valid else None, "noticeboard_receipt":receipt,
            "hourly_disposition":decided, "plan_input_sha256":initial_plan_hash,
            "normalized_messages":normalized, "usage_by_module":dict(usage), "calls_sha256":digest(path/"calls.json")}


def verify_config(frozen,out,study,*,check_current):
    pre = _read(out/"preflight.json")
    require(pre.get("study","urgency")==study and pre["model"]==MODEL and pre["seed"]==SEED
            and pre["source_sha256"]==digest(out/"experiment_source.zip") and pre["order"]==schedule(STUDIES[study])
            and pre["conditions"]==descriptions(study) and pre["flags"]==study_flags(study) and pre["max_http"]==BUDGET
            and pre["manifest_sha256"]==digest(frozen/"manifest.json") and pre["aa_sha256"]==digest(frozen/"aa-verified.json"),
            "Sealed design or source changed")
    if check_current:
        verify_source(out/"experiment_source.zip")
    return pre


def trial_proof(pre,slot):
    return pre["cases"][slot["case"]][str(slot["rotation"])][slot["condition"]]


async def online(frozen,out,study="urgency"):
    import httpx
    pre, cases = verify_config(frozen,out,study,check_current=True), selected(frozen)
    token = getpass("智谱 API Key（本机隐藏输入）：")
    require(bool(token),"Missing provider key")
    spent = sum(c["dispatched"] for f in (out/"trials").glob("*/calls.json") for c in _read(f))
    budget={"remaining":BUDGET-spent}
    scratch = out/f"live-world-{1+len(list(out.glob('live-world-*')))}"
    async with httpx.AsyncClient(trust_env=False,follow_redirects=False) as http, open_value_world(frozen,scratch) as sim:
        os.environ.update(study_flags(study))
        for slot in pre["order"]:
            case, arm=cases[slot["case"]],slot["condition"]
            path=out/"trials"/slot["trial"]
            path.mkdir(parents=True,exist_ok=True)
            journal=BudgetJournal(http,token,path/"calls.json",budget)
            if not (path/"result.json").exists():
                trace=path/"trace"
                if trace.exists():
                    trace.rename(path/f"interrupted-{len(list(path.glob('interrupted-*')))+1}")
                with assigned_task_menu_rotation(slot["rotation"]):
                    await run_value_case(sim,frozen,case,arm,journal,trace)
                require(journal.cursor==len(journal.calls),"Unconsumed prior answer in a resumed trial")
                write_json(path/"export.json",await exports(sim,case))
                write_json(path/"target.json",await export_target(sim,case))
            row=score_trial(slot,case,trial_proof(pre,slot),path,study)
            if (path/"result.json").exists():
                require(_read(path/"result.json")==row,"Saved result differs from native completion")
            else:
                write_json(path/"result.json",row)
            print(slot["trial"],slot["case"],arm,row["task_intent"],"operation",row["operation_started"],"new requests",BUDGET-budget["remaining"],flush=True)
    verify_source(out/"experiment_source.zip")
    write_json(out/"summary.json",reconcile(frozen,out,study))


def counts(rows):
    return dict(branches=len(rows), task_choices=sum(r["task_valid"] for r in rows),
                technical_failures=sum(r["technical_failure"] for r in rows),
                valid_phone_hours=sum(r["activity_valid"] for r in rows),
                choices=dict(Counter(r["task_intent"] for r in rows if r["task_valid"])),
                outcomes={field:dict(yes=sum(r[field] is True for r in rows), unknown=sum(r[field] is None for r in rows))
                          for field in ENDPOINTS},
                post_outcome_reviews=dict(Counter(r["post_outcome_review"] for r in rows if r["post_outcome_review"])))


def reconcile(frozen,out,study="urgency"):
    arms = STUDIES[study]
    pre,cases=verify_config(frozen,out,study,check_current=False), selected(frozen)
    rows,ids,usage=[],set(),defaultdict(Counter)
    for slot in pre["order"]:
        path=out/"trials"/slot["trial"]
        row=score_trial(slot,cases[slot["case"]],trial_proof(pre,slot),path,study)
        require(row==_read(path/"result.json"), "Archived hourly outcome differs from trace/export")
        for c in _read(path/"calls.json"):
            require(c["response_id"] not in ids,"Unexpected provider answer reuse")
            ids.add(c["response_id"])
        for stage,u in row["usage_by_module"].items():
            usage[stage].update(u)
        rows.append(row)
    require(len(rows)==30 and len(ids)<=BUDGET and sum(s["requests"] for s in usage.values())==len(ids),"Budget or cohort mismatch")
    by_case={}
    for name in CASES:
        panel = [r for r in rows if r["case"]==name]
        groups = {a:sorted([r for r in panel if r["condition"]==a],key=lambda r:r["repeat"]) for a in arms}
        matches=list(zip(groups[arms[0]],groups[arms[1]],strict=True))
        for a,b in matches:
            require((a["rotation"],a["repeat"],a["displayed_actions"])==(b["rotation"],b["repeat"],b["displayed_actions"]),
                    "Unbalanced executed paired orders")
            for module in a["normalized_messages"].keys() & b["normalized_messages"].keys():
                require(a["normalized_messages"][module]==b["normalized_messages"][module],
                        "Non-treatment wire context differs")
        same_position = [(a,b) for arm in groups.values() for a,b in combinations(arm,2) if a["rotation"]==b["rotation"]]
        exact = [(a,b) for a,b in same_position if a["plan_input_sha256"] and a["plan_input_sha256"]==b["plan_input_sha256"]]
        contrasts = {}
        for field in ("task_intent",*ENDPOINTS):
            contrasts[field] = {label:pair_disagreement([(a[field],b[field]) for a,b in pairs]) for label,pairs in
                (("across_conditions_same_position",matches),("within_condition_same_position",same_position),
                 ("within_condition_identical_plan",exact))}
        by_case[name]=dict(arms={a:counts(v) for a,v in groups.items()},comparisons=contrasts)
    return dict(people=len(CASES), branches=len(rows), http_requests=len(ids), usage_by_module=dict(usage),
                total_usage=dict(sum(usage.values(),Counter())), conditions=descriptions(study), budget=BUDGET,
                source_sha256=pre["source_sha256"], frozen_manifest_sha256=pre["manifest_sha256"],
                preflight_sha256=digest(out/"preflight.json"), arms={a:counts([r for r in rows if r["condition"]==a]) for a in arms},
                cases=by_case, decisions=rows)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=("preflight","online","score"))
    parser.add_argument("frozen",type=Path)
    parser.add_argument("out",type=Path)
    parser.add_argument("--output",type=Path)
    parser.add_argument("--study", choices=STUDIES, default="urgency")
    args=parser.parse_args()
    frozen,out=args.frozen.resolve(),args.out.resolve()
    os.umask(0o077)
    out.mkdir(parents=True,exist_ok=True)
    with (out/"run.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if args.action=="score":
            require(args.output is not None,"score needs --output")
            result=reconcile(frozen,out,args.study)
            require(result==_read(out/"summary.json"),"Final summary differs")
            write_json(args.output,result)
        else:
            asyncio.run((preflight if args.action=="preflight" else online)(frozen,out,args.study))
