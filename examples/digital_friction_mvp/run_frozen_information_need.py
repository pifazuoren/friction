"""Compare knowing versus needing the activity location in 30 independent native resident hours."""
import argparse
import asyncio
from collections import Counter
import fcntl
from itertools import combinations
import json
import os
from pathlib import Path
from random import Random
from zipfile import ZipFile

from check_social_memory_run import request_packet
from frozen_login_value_world import _read, open_value_world, run_value_case
from proto.app_entry.needs import DIGITAL_NEED_LABELS
from proto.llm_trace import LLMRunInterrupted
from proto.paired_random import PairedRandomProvider
from proto.runtime import SCHEDULED_LOGIN_SCENARIOS
from run_frozen_phone_policy import BudgetJournal, archive_source, exports, manifest_and_certificate, measure, verify_source
from run_habit_execution_probe import digest, write_json
from run_login_value_pairs import ARMS, MODEL, fingerprint, read_trace, require

CASES = ("P01-D4-09", "P02-D4-09", "P03-D4-10")
SEED = 20261129
HTTP_LIMIT = 210
FLAGS = dict(PROTO_HOURLY_CONFIDENCE_CONTRACT="annotate_v1", PROTO_TASK_PHONE_POLICY="separate",
             PROTO_GOAL_CONTINUITY="persistent", PROTO_NEEDS_SEES_ACTIONABLE_TASKS="true")


def schedule():
    # Cross the starting arm within each resident over the five independent replicates.
    order = []
    rng = Random(SEED)
    for repeat in range(1, 6):
        for phase in (0, 1):
            cases = list(enumerate(CASES))
            rng.shuffle(cases)
            for index, case in cases:
                arm = ARMS[(index + repeat + phase) % 2]
                order.append(dict(trial=f"{len(order)+1:02}", case=case, repeat=repeat, condition=arm))
    return order


class PlanCaptured(LLMRunInterrupted):
    pass


class FixtureNeeds:
    """Offline only. Hold a synthetic upstream judgment constant to test both real prompt renderers."""
    def __init__(self):
        self.requests = []

    async def atext_request(self, dialog, **parameters):
        self.requests.append(dict(messages=dialog, parameters=parameters))
        if len(self.requests) == 1:
            return json.dumps(dict(need_pressures={name: 0.4 for name in DIGITAL_NEED_LABELS},
                                   active_intent=0.5, intensity_hint=0.5, confidence=0.7,
                                   reasoning="用于离线两组消息比对的相同需求评估。"), ensure_ascii=False)
        raise PlanCaptured("Offline Needs fixture complete")


def location_hash(value, condition, arms=ARMS):
    sentence = SCHEDULED_LOGIN_SCENARIOS[condition]
    wire = json.dumps(value, sort_keys=True, ensure_ascii=False)
    require(sentence in wire and all(SCHEDULED_LOGIN_SCENARIOS[a] not in wire for a in arms if a != condition),
            "Missing or contradictory treatment in actual messages")
    return fingerprint(wire.replace(sentence, "<assigned location fact>"))


def selected(frozen):
    cases = {c["id"]: c for c in manifest_and_certificate(frozen)["cases"] if c["id"] in CASES}
    require(set(cases) == set(CASES), "Missing prespecified checkpoint")
    return cases


async def preflight(frozen, out):
    cases = selected(frozen)
    order = schedule()
    require(Counter((s["case"], s["condition"]) for s in order) == {(c,a):5 for c in CASES for a in ARMS},
            "Unbalanced frozen design")
    checks = {}
    async with open_value_world(frozen, out/"check-world") as sim:
        os.environ.update(FLAGS)
        for name, case in cases.items():
            pair = {}
            for condition in ARMS:
                path = out/"preflight"/name/condition
                capture = FixtureNeeds()
                try:
                    await run_value_case(sim, frozen, case, condition, capture, path)
                except PlanCaptured:
                    pass
                requests = [r for r in read_trace(path) if r["kind"] == "request"]
                require([(r["module"], r["phase"]) for r in requests] == [("app_needs","initial"), ("app_plan","initial")],
                        "Offline fixture did not reach native initial Plan")
                needs, plan = capture.requests
                packet = request_packet(plan)
                require(packet.get("confidence_contract") == "annotate_v1" and "minimum_confidence" not in packet
                        and packet["schema_version"] == "hourly_task_disposition_v1"
                        and packet["inputs"].get("goal_continuity") == "persistent"
                        and "leave_pending" in packet["actions"] and len(packet["targets"]) == 1
                        and bool(packet["inputs"]["current_intention"]) == (case["agent_id"] == 3),
                        "New confidence/phone contract absent from production menu")
                write_json(path/"offline_inputs.json", capture.requests)
                pair[condition] = dict(needs_sha256=fingerprint(needs), fixture_plan_sha256=fingerprint(plan),
                    normalized=[location_hash(req,condition) for req in capture.requests],
                    plan_observations_sha256=location_hash(packet["inputs"],condition),
                    targets=packet["targets"], actions=packet["actions"], frozen_state_sha256=case["state_sha256"])
            require(pair[ARMS[0]]["normalized"] == pair[ARMS[1]]["normalized"],
                    "Besides the assigned location fact, the two actual inputs differ")
            checks[name] = pair
    archive_source(out)
    with ZipFile(out/"experiment_source.zip","a") as bundle:
        bundle.write(Path(__file__), Path(__file__).name)
    verify_source(out/"experiment_source.zip")
    write_json(out/"preflight.json",dict(model=MODEL, budget=HTTP_LIMIT, order=order, cases=checks,
        frozen_manifest_sha256=digest(frozen/"manifest.json"), source_sha256=digest(out/"experiment_source.zip"),
        aa_sha256=digest(frozen/"aa-verified.json"), flags=FLAGS, provider_requests=0,
        offline_needs="Identical synthetic needs solely to exercise the native Plan message renderer."))


def assess(slot, case, proof, rows, activity, calls, *, arms=ARMS):
    condition = slot["condition"]
    reqs = [r for r in rows if r["kind"] == "request"]
    common = measure(case, "separate", rows, activity, calls)
    require(reqs[0]["module"] == "app_needs" and calls[0]["request_sha256"] == proof["needs_sha256"],
            "Live Needs input differs from the sealed preflight")
    stages = {}
    for r in reqs:
        if r["phase"] != "initial" or r["module"] not in {"app_needs","app_plan","task_appraisal","strategy","retry_review"}:
            continue
        location_hash(r["messages"], condition, arms)
        stages[r["module"]] = True
        if r["module"] == "app_plan":
            packet = request_packet(r)
            require(location_hash(packet["inputs"],condition,arms) == proof["plan_observations_sha256"]
                    and packet["targets"] == proof["targets"] and packet.get("confidence_contract") == "annotate_v1",
                    "Frozen background, target or protocol changed before live Plan")
    route, = [r for r in rows if r["kind"] == "hourly_intention"]
    tasks = [r for r in rows if (r["kind"], r["module"]) == ("decision","task")]
    final = [r for r in rows if r["kind"] == "goal_outcome"]
    task = tasks[0] if tasks else {}
    require(len(tasks) <= 1 and len(final) <= 1, "Duplicate task execution")
    sampled = {}
    for sample in (r for r in rows if r["kind"] == "sample" and r["module"] in {"strategy","outcome"}):
        stream = PairedRandomProvider(101).rng(sample["paired_profile_id"], case["opportunity_id"],
                                               sample["decision_index"], sample["module"])
        require(sample["environment_pair_seed"] == 101 and sample["opportunity_id"] == case["opportunity_id"]
                and sample["draw"] == stream.random(), "Wrong environmental draw")
        sampled[sample["module"]] = dict(draw=sample["draw"], decision_index=sample["decision_index"],
                                         final_weights=sample.get("final_weights"))
    parsed = {r["module"]: r["parsed"] for r in rows if r["kind"] == "parse" and r.get("parsed")}
    intent = common["validated_task_intent"]
    support_reference = task.get("support_request_id")
    helper_requests = [r for r in reqs if r["module"] == "helper"]
    sent = bool(helper_requests)
    if sent:
        initial, = [r for r in helper_requests if r["phase"] == "initial"]
        helper_task_id = request_packet(initial)["task"]["task_id"]
        expected_id = f'{case["agent_id"]}-{case["day"]-1}-{3600*case["hour"]+1}-{helper_task_id}'
        require(support_reference == expected_id and helper_task_id == task["task_id"],
                "Helper received a different request from the settled task")
    failed = common["technical_failure"] or task.get("status") == "technical_failure"
    def counts(phase):
        return dict(Counter(r["module"] for r in reqs if phase is None or r["phase"] == phase))
    settlement = final[0] if final else {}
    return dict(**slot, technical_failure=failed, route_status=common["route_status"], task_intent=intent,
                task_valid=intent is not None, choice=common["choice"], entered=common["entered"],
                decision_confidence=parsed.get("app_plan",{}).get("confidence"),
                perceived_control=parsed.get("app_plan",{}).get("perceived_control"),
                operation_started=common["operation_started"], support_request_sent=sent if (sent or (intent and not task.get("status")=="technical_failure")) else None,
                support_request_id=support_reference, support_delivery=task.get("support_delivery_status"),
                accepted_choice=common["accepted_choice"], next_review_at=route.get("next_review_at"),
                task_outcome=task.get("outcome"), retry=settlement.get("retry_review"),
                input_episode_ids=common["memory_event_ids"], matched_facts=stages,
                ordinary_use=(activity.get("task_phone_resolution") or {}).get("status"),
                activity_valid=activity["status"]=="valid", phone_active=activity["active"],
                needs=parsed.get("app_needs",{}).get("need_pressures"),
                raw_strategy_scores={k:v for k,v in parsed.get("strategy",{}).items() if k.endswith("_score")},
                rule_weights=task.get("rule_weights"), samples=sampled, requests=counts(None), repairs=counts("repair"))


def group(rows):
    intents = [r["task_intent"] for r in rows if r["task_valid"]]
    comparisons = [(a["task_intent"],b["task_intent"]) for a,b in combinations(rows,2)
                   if a["case"]==b["case"] and a["condition"]==b["condition"] and a["task_valid"] and b["task_valid"]]
    disagreements = sum(a != b for a,b in comparisons)
    return dict(branches=len(rows), valid_task_choices=len(intents), technical_failed_hours=sum(r["technical_failure"] for r in rows),
                dispositions=dict(Counter(intents)),
                execution={field:dict(yes=sum(r[field] is True for r in rows), unknown=sum(r[field] is None for r in rows))
                           for field in ("entered","operation_started","support_request_sent")},
                within_condition_disagreement=dict(unequal_pairs=disagreements, compared_pairs=len(comparisons)))


async def online(frozen, out):
    import httpx
    from getpass import getpass
    cases = selected(frozen)
    proof = _read(out/"preflight.json")
    verify_source(out/"experiment_source.zip")
    require(proof["source_sha256"]==digest(out/"experiment_source.zip") and proof["order"]==schedule()
            and proof["budget"]==HTTP_LIMIT and proof["frozen_manifest_sha256"]==digest(frozen/"manifest.json")
            and proof["aa_sha256"]==digest(frozen/"aa-verified.json") and proof["flags"]==FLAGS,
            "Experimental source or protocol changed")
    credential = os.environ.get("ZHIPUAI_API_KEY") or getpass("智谱 API Key（隐藏输入）：")
    require(bool(credential), "Missing provider key")
    spent = sum(c["dispatched"] for path in (out/"trials").glob("*/calls.json") for c in _read(path))
    budget = {"remaining":HTTP_LIMIT-spent}
    ids, usage, results = set(), Counter(), []
    world = out/f"live-world-{1+len(list(out.glob('live-world-*')))}"
    async with httpx.AsyncClient(trust_env=False,follow_redirects=False) as http, open_value_world(frozen,world) as sim:
        os.environ.update(FLAGS)
        for slot in proof["order"]:
            case, condition = cases[slot["case"]], slot["condition"]
            point = out/"trials"/slot["trial"]
            point.mkdir(parents=True,exist_ok=True)
            journal = BudgetJournal(http,credential,point/"calls.json",budget)
            trace = point/"trace"
            if not (point/"result.json").exists():
                if trace.exists():
                    trace.rename(point/f"interrupted-trace-{len(list(point.glob('interrupted-trace-*')))+1}")
                await run_value_case(sim, frozen, case, condition, journal, trace)
                require(len(journal.calls)==journal.cursor, "Unused reply during restored trial")
                write_json(point/"export.json",await exports(sim,case))
            row = assess(slot, case, proof["cases"][slot["case"]][condition], read_trace(trace), _read(point/"export.json"), journal.calls)
            row["calls_sha256"] = digest(journal.path)
            if (point/"result.json").exists():
                require(_read(point/"result.json")==row, "Stored trial no longer describes the actual execution")
            else:
                write_json(point/"result.json",row)
            for call in journal.calls:
                require(call["response_id"] not in ids and call["usage"].get("total_tokens") is not None,
                        "Duplicate live answer or missing provider usage")
                ids.add(call["response_id"])
                usage.update({k:call["usage"][k] for k in ("prompt_tokens","completion_tokens","total_tokens")})
            results.append(row)
            print(slot["trial"], slot["case"], condition, row["task_intent"], len(ids),flush=True)
    verify_source(out/"experiment_source.zip")
    by_case = {c:{a:group([r for r in results if (r["case"],r["condition"])==(c,a)]) for a in ARMS} for c in CASES}
    write_json(out/"summary.json",dict(completed_branches=len(results),http_calls=len(ids),usage=dict(usage),
               requests_by_module=dict(sum((Counter(r["requests"]) for r in results),Counter())),
               repairs_by_module=dict(sum((Counter(r["repairs"]) for r in results),Counter())),
               cases=by_case, arms={a:group([r for r in results if r["condition"]==a]) for a in ARMS},
               results=results, source_sha256=proof["source_sha256"], frozen_manifest_sha256=proof["frozen_manifest_sha256"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=("preflight","online"))
    parser.add_argument("frozen",type=Path)
    parser.add_argument("out",type=Path)
    args=parser.parse_args()
    os.umask(0o077)
    out=args.out.resolve()
    out.mkdir(parents=True,exist_ok=True)
    with (out/"run.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        asyncio.run((preflight if args.action=="preflight" else online)(args.frozen.resolve(),out))
