"""Run two menu protocols using identical frozen stages and shared, verified upstream responses."""
import argparse
import asyncio
from collections import Counter
import fcntl
from getpass import getpass
import os
from pathlib import Path
from random import Random

from check_social_memory_run import request_packet
from frozen_login_value_world import _read, open_value_world, run_value_case
from proto.app_entry.intention_contract import COMPACT_PLAN_V9, TASK_DISPOSITION_VERSION
from proto.paired_random import PairedRandomProvider
from run_frozen_information_need import CASES, FLAGS, PlanCaptured, group, location_hash, selected
from run_frozen_phone_policy import BudgetJournal, exports, measure, verify_source
from run_habit_execution_probe import digest, write_json
from run_login_value_pairs import MODEL, fingerprint, read_trace, require

MENUS = ("combined", "separate")
SCENARIO = "location_unknown"
BUDGET = 210
SEED = 11292026


def design():
    plan = []
    rng = Random(SEED)
    for rep in range(1, 6):
        for phase in (0, 1):
            indexes = list(range(3))
            rng.shuffle(indexes)
            for i in indexes:
                plan.append(dict(trial=f"{len(plan)+1:02}", case=CASES[i], repeat=rep,
                                 condition=MENUS[(i + rep + phase) % 2]))
    return plan


def configure(arm):
    os.environ.update({**FLAGS, "PROTO_TASK_PHONE_POLICY": arm})


def compare_inputs(pair):
    for arm in MENUS:
        needs, plan = pair[arm]
        location_hash(needs, SCENARIO)
        location_hash(plan, SCENARIO)
        packet = request_packet(plan)
        require(packet.get("confidence_contract") == "annotate_v1" and "minimum_confidence" not in packet
                and packet["inputs"].get("goal_continuity") == "persistent" and len(packet["targets"]) == 1,
                "Expected persistent goals and annotated confidence")
        expected = COMPACT_PLAN_V9 if arm == "combined" else TASK_DISPOSITION_VERSION
        require(packet["schema_version"] == expected, "Incorrect native protocol")
        acts = packet["actions"]
        require((("leave_pending" in acts) == (arm == "separate")) and
                (("no_app" in acts) == (arm == "combined")), "Unexpected menu actions")
    (needs_a, plan_a), (needs_b, plan_b) = [pair[a] for a in MENUS]
    require(needs_a == needs_b and plan_a["parameters"] == plan_b["parameters"], "Unmatched upstream request or settings")
    a, b = request_packet(plan_a), request_packet(plan_b)
    for key in ("inputs", "digital_needs", "targets", "defer_options", "exposure_cap", "confidence_contract", "low_confidence_threshold"):
        require(a[key] == b[key], f"Background differs in {key}")


async def preview(frozen, source, out):
    cases = selected(frozen)
    verify_source(source/"experiment_source.zip")
    batch_sha = digest(source/"summary.json")
    proof = {}
    async with open_value_world(frozen, out/"preview-world") as sim:
        for slot in (s for s in design() if s["condition"] == "combined"):
            name, case = slot["case"], cases[slot["case"]]
            key = f"{name}-R{slot['repeat']}"
            needs = shared_needs(source, slot)
            pair = {}
            for arm in MENUS:
                configure(arm)
                capture = ReplayNeeds(needs, None)
                folder = out/"preview"/key/arm
                try:
                    await run_value_case(sim, frozen, case, SCENARIO, capture, folder)
                except PlanCaptured:
                    pass
                require([r["module"] for r in read_trace(folder) if r["kind"] == "request"] ==
                        ["app_needs"]*len(needs) + ["app_plan"] and capture.cursor == len(needs),
                        "Failed to reach Plan")
                pair[arm] = [needs[0]["request"], capture.first_plan]
            compare_inputs(pair)
            proof[key] = dict(histories_identical=True, needs=[c["request_sha256"] for c in needs],
                              shared_reply_hashes=[fingerprint(c["raw"]) for c in needs],
                              fixed_state=case["state_sha256"], plans={a:fingerprint(pair[a][1]) for a in MENUS})
    write_json(out/"preview.json", dict(cases=proof, order=design(), http_budget=BUDGET, demands=SCENARIO,
                                       upstream_batch=batch_sha, upstream_code=digest(source/"experiment_source.zip"),
                                       source_script=digest(Path(__file__)), frozen=digest(frozen/"manifest.json"),
                                       aa=digest(frozen/"aa-verified.json"), provider_requests=0))


def shared_needs(source, slot):
    batch = _read(source/"summary.json")
    require(batch["completed_branches"] == 30 and len(batch["results"]) == 30 and all(
        r["task_valid"] and r["task_intent"] == "leave_pending" for r in batch["results"]), "Eligibility not established")
    matched, = [r for r in batch["results"] if (r["case"], r["repeat"], r["condition"]) ==
                (slot["case"], slot["repeat"], SCENARIO)]
    prior = source/"trials"/matched["trial"]
    require(matched["calls_sha256"] == digest(prior/"calls.json"), "Changed upstream provider journal")
    rows = read_trace(prior/"trace")
    reqs = [r for r in rows if r["kind"] == "request"]
    boundary = next(i for i,r in enumerate(reqs) if r["module"] == "app_plan")
    require(boundary in (1, 2) and all(r["module"] == "app_needs" for r in reqs[:boundary]),
            "Invalid upstream stage sequence")
    upstream = _read(prior/"calls.json")[:boundary]
    require(len(upstream) == boundary and all(c["state"] == "answered" and c["dispatched"] and c["model"] == MODEL
            and c["request_sha256"] == fingerprint(c["request"]) for c in upstream), "Upstream reply unavailable")
    return upstream


class ReplayNeeds:
    def __init__(self, upstream, journal, expected_plan=None):
        self.upstream, self.journal = upstream, journal
        self.expected_plan = expected_plan
        self.cursor = 0
        self.first_plan = None

    async def atext_request(self, dialog, **parameters):
        request = dict(messages=dialog, parameters=parameters)
        if self.cursor < len(self.upstream):
            row = self.upstream[self.cursor]
            require(request == row["request"], "Actual upstream request differs from the matched original")
            self.cursor += 1
            return row["raw"]
        if self.first_plan is None:
            packet = request_packet(request)
            require(packet.get("schema_version") in {COMPACT_PLAN_V9, TASK_DISPOSITION_VERSION}, "Unexpected post-Needs stage")
            self.first_plan = request
            if self.journal is None:
                raise PlanCaptured("Sealed upstream responses replayed; capture Plan without a live call")
            require(fingerprint(request) == self.expected_plan, "Actual initial Plan changed since offline verification")
        return await self.journal.atext_request(dialog, **parameters)


def score(case, slot, rows, export, upstream, calls):
    stat = measure(case, slot["condition"], rows, export, [*upstream, *calls])
    reqs = [r for r in rows if r["kind"] == "request"]
    require([r["module"] for r in reqs[:len(upstream)]] == ["app_needs"]*len(upstream)
            and reqs[len(upstream)]["module"] == "app_plan", "Unexpected upstream boundary")
    tasks = [r for r in rows if (r["module"], r["kind"]) == ("task", "decision")]
    require(len(tasks) <= 1, "Duplicate task decision")
    task = tasks[0] if tasks else {}
    for r in rows:
        if r["kind"] == "sample" and r["module"] in {"strategy","outcome"}:
            stream = PairedRandomProvider(101).rng(r["paired_profile_id"], case["opportunity_id"],
                                                   r["decision_index"], r["module"])
            require(r["environment_pair_seed"] == 101 and r["opportunity_id"] == case["opportunity_id"]
                    and r["draw"] == stream.random(), "Unmatched environment draw")
    helper = [r for r in reqs if (r["module"], r["phase"]) == ("helper", "initial")]
    require(len(helper) <= 1, "More than one measured helper request")
    if helper:
        help_task = request_packet(helper[0])["task"]["task_id"]
        expected = f'{case["agent_id"]}-{case["day"]-1}-{case["hour"]*3600+1}-{help_task}'
        require(task.get("support_request_id") == expected and task.get("task_id") == help_task,
                "Helper receipt and settled task do not match")
    plan, = [r for r in reqs if r["module"] == "app_plan" and r["phase"] == "initial"]
    packet = request_packet(plan)
    technical = stat["technical_failure"] or task.get("status") == "technical_failure"
    intent = (stat["accepted_choice"] or {}).get("kind")
    # A joint habitual_app or no_app is an observed choice without an explicit disposition.
    return dict(**slot, entered=stat["entered"], operation_started=stat["operation_started"],
                support_request_sent=True if helper else None if technical and stat["entered"] is not False else False,
                delivery=task.get("support_delivery_status"), technical_failure=technical,
                task_intent=intent, task_valid=intent is not None, settlement=task.get("outcome"),
                activity_valid=export["status"] == "valid", active=export["active"], route_status=stat["route_status"],
                shared_needs=[dict(request=c["request_sha256"], response=fingerprint(c["raw"]),
                                   response_id=c["response_id"]) for c in upstream],
                plan_input_sha256=fingerprint(packet["inputs"]), needs_values_sha256=fingerprint(packet["digital_needs"]),
                live_count=len(calls), live_by_module=dict(Counter(r["module"] for r in reqs[len(upstream):])),
                live_repairs=dict(Counter(r["module"] for r in reqs[len(upstream):] if r["phase"] == "repair")))


async def online(frozen, source, out):
    import httpx
    receipt = _read(out/"preview.json")
    require(receipt["source_script"] == digest(Path(__file__)) and receipt["order"] == design() and
            receipt["frozen"] == digest(frozen/"manifest.json") and receipt["aa"] == digest(frozen/"aa-verified.json")
            and receipt["http_budget"] == BUDGET, "Preview or runner changed")
    verify_source(source/"experiment_source.zip")
    cases = selected(frozen)
    batch_sha = digest(source/"summary.json")
    require(receipt["upstream_batch"] == batch_sha and receipt["upstream_code"] == digest(source/"experiment_source.zip"),
            "First batch differs from the one used in the preview")
    settings = dict(batch=batch_sha, archive=digest(source/"experiment_source.zip"), design=receipt)
    if (out/"sealed.json").exists():
        require(_read(out/"sealed.json") == settings, "Batch 1 data or protocol changed")
    else:
        write_json(out/"sealed.json", settings)
    slots = design()
    tapes = {(p["case"], p["repeat"]): shared_needs(source, p) for p in slots if p["condition"] == "combined"}
    for (name, repeat), calls in tapes.items():
        proof = receipt["cases"][f"{name}-R{repeat}"]
        require([c["request_sha256"] for c in calls] == proof["needs"] and
                [fingerprint(c["raw"]) for c in calls] == proof["shared_reply_hashes"], "Shared Needs changed")
    used = sum(c["dispatched"] for path in (out/"trials").glob("*/calls.json") for c in _read(path))
    budget = {"remaining": BUDGET-used}
    token = os.getenv("ZHIPUAI_API_KEY") or getpass("智谱 API Key（本机隐藏输入）：")
    require(token, "Missing provider key")
    results, ids, paired, usage = [], set(), {}, Counter()
    scratch = out/f"live-world-{1+len(list(out.glob('live-world-*')))}"
    async with httpx.AsyncClient(trust_env=False,follow_redirects=False) as http, open_value_world(frozen, scratch) as sim:
        for slot in slots:
            case, arm = cases[slot["case"]], slot["condition"]
            key = slot["case"], slot["repeat"]
            configure(arm)
            path = out/"trials"/slot["trial"]
            path.mkdir(parents=True, exist_ok=True)
            trace = path/"trace"
            journal = BudgetJournal(http, token, path/"calls.json", budget)
            if not (path/"result.json").exists():
                if trace.exists():
                    trace.rename(path/f"interrupted-trace-{len(list(path.glob('interrupted-trace-*')))+1}")
                replay = ReplayNeeds(tapes[key], journal, receipt["cases"][f"{key[0]}-R{key[1]}"]["plans"][arm])
                await run_value_case(sim, frozen, case, SCENARIO, replay, trace)
                require(replay.cursor == len(tapes[key]) and journal.cursor == len(journal.calls), "Unconsumed exchanges")
                write_json(path/"export.json", await exports(sim, case))
            rows = read_trace(trace)
            row = score(case, slot, rows, _read(path/"export.json"), tapes[key], journal.calls)
            signature = (row["plan_input_sha256"],row["needs_values_sha256"],row["shared_needs"])
            if key in paired:
                require(signature == paired[key], "Two compared hours observed different backgrounds")
            paired[key] = signature
            row["calls_sha256"] = digest(journal.path)
            if (path/"result.json").exists():
                require(_read(path/"result.json") == row, "Changed saved decision")
            else:
                write_json(path/"result.json", row)
            for c in journal.calls:
                require(c["response_id"] not in ids and "total_tokens" in c["usage"], "Missing or reused independent response")
                ids.add(c["response_id"])
                usage.update({k: c["usage"][k] for k in ("prompt_tokens","completion_tokens","total_tokens")})
            results.append(row)
            print(slot["trial"], slot["case"], arm, row["task_intent"], row["operation_started"], len(ids), flush=True)
    verify_source(source/"experiment_source.zip")
    write_json(out/"summary.json", dict(branches=len(results), http_calls=len(ids), token_usage=dict(usage),
               reused_needs=sum(len(r["shared_needs"]) for r in results), batch_sha256=batch_sha,
               live_by_module=dict(sum((Counter(r["live_by_module"]) for r in results), Counter())),
               repairs_by_module=dict(sum((Counter(r["live_repairs"]) for r in results), Counter())),
               cases={c:{a:group([r for r in results if r["case"] == c and r["condition"] == a]) for a in MENUS} for c in CASES},
               arms={a:group([r for r in results if r["condition"] == a]) for a in MENUS}, results=results))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("preview", "online"))
    parser.add_argument("frozen", type=Path)
    parser.add_argument("batch", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    args.out.mkdir(parents=True, exist_ok=True)
    with (args.out/"lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        asyncio.run(preview(args.frozen.resolve(), args.batch.resolve(), args.out.resolve()) if args.mode == "preview" else
                    online(args.frozen.resolve(), args.batch.resolve(), args.out.resolve()))
