"""Compare two task/phone policies at nine restored development hours. Device outcomes enter only post-run scoring."""
import argparse
import asyncio
from collections import Counter, defaultdict
import fcntl
from getpass import getpass
import os
from pathlib import Path
from random import Random
from types import SimpleNamespace
from zipfile import ZIP_DEFLATED, ZipFile

from frozen_login_value_world import EXAMPLE, _events, _read, open_value_world, run_value_case
from run_habit_execution_probe import digest, write_json
from run_login_value_pairs import Journal, MODEL, fingerprint, read_trace, require
from score_login_information_value import pair_disagreement
from score_weekly_behavior import route_details


SEED = 112829
ARMS = ("combined", "separate")
ENV = "PROTO_TASK_PHONE_POLICY"
MAX_REQUESTS = 240
FREE = {(i, 4, 6) for i in range(1, 4)}
PANEL = FREE | {(i, 4, h) for i in (1, 2) for h in (9, 15)} | {(3, 4, 10), (3, 5, 19)}


def schedule(cases):
    points = {(c["agent_id"], c["day"], c["hour"]) for c in cases}
    require(points == PANEL and len(cases) == len(PANEL) == len({c["id"] for c in cases}), "Different development panel")
    require(all(bool(c["opportunity_id"]) == ((c["agent_id"], c["day"], c["hour"]) not in FREE) for c in cases),
            "Wrong scheduled/deferred login or free-hour designation")
    rng = Random(SEED)
    names = sorted(c["id"] for c in cases)
    rng.shuffle(names)
    starts = {name: i % 2 for i, name in enumerate(names)}
    order = []
    for repeat in range(2):
        iteration = names.copy()
        for phase in range(2):
            rng.shuffle(iteration)
            for name in iteration:
                arm = ARMS[(starts[name] + repeat + phase) % 2]
                order.append(dict(trial=f"{len(order)+1:03d}", case=name, arm=arm, repeat=repeat+1))
    pilot = sorted(c["id"] for c in cases if c["agent_id"]==1 and c["hour"]==9)[0]
    first_pair = [s for s in order if s["case"] == pilot and s["repeat"] == 1]
    order = sorted(first_pair, key=lambda s: ARMS.index(s["arm"])) + [s for s in order if s not in first_pair]
    # Keep the reversed order for this case's second replicate.
    later = [i for i,s in enumerate(order) if s["case"]==pilot and s["repeat"]==2]
    order[later[0]]["arm"], order[later[1]]["arm"] = "separate", "combined"
    for i, slot in enumerate(order, 1):
        slot["trial"] = f"{i:03d}"
    return order


def manifest_and_certificate(frozen):
    manifest = _read(frozen / "manifest.json")
    receipt = _read(frozen / "aa-verified.json")
    require(receipt["provider_requests"] == 0 and receipt["full_control_replay"] == 761
            and {r["id"]: r["state_sha256"] for r in receipt["cases"]} ==
                {r["id"]: r["state_sha256"] for r in manifest["cases"]}, "Invalid predecision reference")
    schedule(manifest["cases"])
    return manifest


def verify_source(bundle):
    with ZipFile(bundle) as archive:
        changed = [name for name in archive.namelist() if (EXAMPLE / name).read_bytes() != archive.read(name)]
        require(not changed, f"Sealed run differs from current code: {changed}")


def archive_source(out):
    bundle = out / "experiment_source.zip"
    # Seal production actors, transport, estimator and direct probe dependencies.
    # Other stages can write reports and independent acceptance programs.
    dependencies = ("main.py","config_runtime.py","frozen_login_value_world.py",
                    "run_frozen_phone_policy.py","run_login_value_pairs.py","run_strategy_memory_pairs.py",
                    "run_habit_execution_probe.py","check_day3_unchanged_branch.py","check_social_memory_run.py",
                    "analysis_entry_calibration_comparison.py","score_login_information_value.py","score_weekly_behavior.py")
    members = sorted([EXAMPLE / name for name in dependencies] + list((EXAMPLE/"proto").rglob("*.py")))
    with ZipFile(bundle, "x", compression=ZIP_DEFLATED) as archive:
        for member in members:
            archive.write(member,member.relative_to(EXAMPLE))
    return digest(bundle)


def prepare(out, frozen, http_budget):
    manifest = manifest_and_certificate(frozen)
    design = dict(model=MODEL, order=schedule(manifest["cases"]), seed=SEED, arms=list(ARMS),
                  max_http_requests=http_budget, max_per_hour=24, treatment=ENV,
                  frozen_manifest_sha256=digest(frozen / "manifest.json"), aa_sha256=digest(frozen / "aa-verified.json"))
    bundle = out / "experiment_source.zip"
    path = out / "design.json"
    if path.exists():
        design["source_sha256"] = digest(bundle)
        require(_read(path) == design, "Run definition changed")
        verify_source(bundle)
    else:
        design["source_sha256"] = archive_source(out)
        write_json(path, design)
    return manifest, design


async def exports(sim, case):
    actor = sim._id2agent[case["agent_id"]]
    def this_hour(row):
        return (row["talkingdata_day"], row["hour"]) == (case["day"], case["hour"])
    good = [r for r in await actor.status.get("proto_app_entry_rollout_rows_json", []) if this_hour(r)]
    bad = [r for r in await actor.status.get("proto_app_entry_rollout_error_rows_json", []) if this_hour(r)]
    require(len(good) + len(bad) == 1, "Missing or duplicated actual exported activity")
    if bad:
        return dict(status="technical_failure", counts=None, active=None, opens=None, primary=None, first=None,
                    task_phone_resolution=bad[0].get("task_phone_resolution"))
    r, = good
    count = r["active_event_app_exposures"]
    require(not r["uses_validation_data"] and sum(r["app_context_counts"].values()) == count
            and r["active"] == bool(count), "Invalid activity export")
    return dict(status="valid", counts=r["app_context_counts"], opens=count, active=r["active"],
                first=r.get("opened_channel"), primary=r["primary_context"], task_phone_resolution=r.get("task_phone_resolution"))


def measure(case, arm, rows, activity, calls=None):
    from proto.llm_trace import _redact
    reqs = [r for r in rows if r["kind"] == "request"]
    if calls is not None:
        replies = {r["call_id"]: r for r in rows if r["kind"] == "response"}
        require(len(reqs) == len(calls) == len(replies), "HTTP and native trace coverage differ")
        for req, wire in zip(reqs, calls, strict=True):
            require(wire["model"] == req["model"] == MODEL and wire["state"] == "answered" and wire["dispatched"]
                    and wire["request_sha256"] == fingerprint(wire["request"])
                    and req["messages"] == _redact(wire["request"]["messages"], ())
                    and req["parameters"] == {k: v for k,v in wire["request"]["parameters"].items()
                                              if k in {"temperature","timeout","retries","max_tokens"}}
                    and replies[req["call_id"]]["raw"] == _redact(wire["raw"], ()), "Native/wire exchange differs")
    route, _, _, metadata = route_details(rows)
    require(route and (route["agent_id"], route["talkingdata_day"], route["hour"]) ==
            (case["agent_id"], case["day"], case["hour"]), "Execution belongs to another person-hour")
    require((route["status"] == "accepted") == (activity["status"] == "valid"), "Route and effective export differ")
    if metadata["opportunity"] != "unobserved":
        require((metadata["opportunity"] == "actionable") == bool(case["opportunity_id"]), "Wrong task opportunity")
    staged = [r for r in rows if r["kind"] == "phone_use_resolution" or (r["module"],r["kind"]) == ("task_phone","resolution")]
    second = [r["resolution"] for r in staged if r["module"] == "task_phone"]
    if second:
        require(len(second)==1 and case["opportunity_id"] and arm=="separate"
                and second[0] == activity["task_phone_resolution"], "Secondary activity audit differs from export")
    if case["opportunity_id"] and arm=="separate" and not route["technical_failure"]:
        require(len(second)==1, "Valid treatment hour lacks task/phone disposition audit")
    settlement = [r for r in rows if r["kind"] == "goal_outcome"]
    require(len(settlement) <= 1, "More than one settlement in resident hour")
    task_intent = second[0]["task_intent"]["kind"] if second else None
    entry = route["task_started"] if not route["technical_failure"] else None
    if task_intent in {"leave_pending","defer_goal","drop_goal"}:
        require(not route["task_started"], "Unhandled task unexpectedly entered")
        entry = False
    return dict(actor=case["agent_id"], day=case["day"], hour=case["hour"], arm=arm,
                starting_state_sha256=case["state_sha256"], actionable_design=bool(case["opportunity_id"]),
                target=case["opportunity_id"], route_status=route["status"], technical_failure=route["technical_failure"],
                choice=route["executed_choice"], validated_task_intent=task_intent, entered=entry,
                task_decision_status=metadata["task_decision_status"], route_changed=metadata["route_changed"],
                accepted_choice=route.get("accepted_choice"), task_opportunity=route.get("opportunity_id"),
                operation_started=(settlement[0]["operation_started"] if settlement else False if entry is False else None),
                memory_event_ids=route.get("input_episode_ids", []), activity=activity,
                request_signatures=[dict(module=r["module"], phase=r["phase"],
                                         request_sha256=fingerprint(dict(messages=r["messages"], parameters=r["parameters"])))
                                    for r in reqs], stage_events=[{k:v for k,v in r.items() if k in {
                                        "module","kind","status","stage","resolution","decision","reason","policy"}}
                                        for r in staged])


async def offline_check(frozen, out, *, must_have_treatment):
    from proto.branch_replies import BranchReplies
    from config_runtime import load_runtime_config

    manifest = manifest_and_certificate(frozen)
    tape_path = Path(manifest["study"]) / "answers.jsonl"
    require(digest(tape_path) == manifest["tape_sha256"], "Control tape mismatch")
    receipt = []
    async with open_value_world(frozen, out / "workspace") as sim:
        for case in manifest["cases"]:
            order = ARMS if not case["opportunity_id"] else ARMS[:1]
            initial = None
            for arm in order:
                os.environ[ENV] = arm
                implemented = getattr(load_runtime_config(), "proto_task_phone_policy", None)
                require(not must_have_treatment or implemented == arm, "Requested policy selector is absent")
                async def forbidden(*args, **kwargs):
                    raise AssertionError("Live provider disabled for A/A")
                tape = BranchReplies(tape_path, replay=True, clock=sim.environment.get_datetime, original=forbidden)
                trace = out / "checks" / case["id"] / arm
                await run_value_case(sim, frozen, case, "original", SimpleNamespace(atext_request=tape.request), trace)
                expected = {k for k,v in tape.saved.items() if (v["agent_id"],v["day"],v["tick"]) ==
                            (case["agent_id"],case["day"]-1,case["hour"]*3600+1)}
                require(expected and tape.used == expected and not tape.live and not tape.fault, "Historical prompt mismatch")
                events = _events(trace, case)
                baseline = _events(Path(manifest["control"]) / "trace", case)
                # The policy may add audit fields. Compare the frozen behavioral fields below; the legacy arm
                # itself still has a complete, independent A/A certificate in the frozen directory.
                require(len(events) == len(baseline) and all({k:v.get(k) for k in old} == old
                        for v,old in zip(events,baseline,strict=True)), "Control behavior differs from the archive")
                row = measure(case, arm, read_trace(trace), await exports(sim, case))
                sig = row["request_signatures"], row["choice"], row["activity"], row["entered"]
                if initial is not None:
                    require(sig == initial, "Policy changed a free-hour input or executed behavior")
                initial = sig
                receipt.append(dict(case=case["id"], arm=arm, implemented=implemented == arm,
                                    requests=len(expected), behavior_sha256=fingerprint(sig)))
    proof = dict(offline_only=True, provider_requests=0, checked=receipt)
    write_json(out / "check.json", proof)
    return proof


class BudgetJournal(Journal):
    def __init__(self, http, credential, path, budget):
        super().__init__(http, credential, path)
        self.budget = budget

    async def atext_request(self, dialog, **parameters):
        if self.cursor >= len(self.calls):
            require(self.budget["remaining"] > 0, "Study HTTP budget reached")
            self.budget["remaining"] -= 1
        return await super().atext_request(dialog, **parameters)


def device_scores(results, frozen):
    from analysis_entry_calibration_comparison import build_history, load_observations
    manifest = manifest_and_certificate(frozen)
    control = Path(manifest["control"])
    cfg = _read(control / "resolved_config.json")
    heldout = control / "inputs/heldout.csv"
    require(digest(heldout) == cfg["evaluation_heldout_sha256"], "Device labels changed")
    devs = {c["agent_id"]: c["device_id"] for c in cfg["cohort"]}
    # Read only development days. Held-out data are used after the last native resident hour.
    obs = load_observations(heldout, (4,5))
    ref = load_observations(control / "inputs/replay.csv", (1,2,3))
    keys = {(devs[v["actor"]],v["day"],v["hour"]) for v in results}
    history = build_history(ref, keys)
    score_rows = []
    for v in results:
        key = devs[v["actor"]], v["day"], v["hour"]
        score_rows.append(dict(case=v["case"], arm=v["arm"], repeat=v["repeat"], actor=v["actor"], day=v["day"], hour=v["hour"],
                               opportunity=v["actionable_design"], observed=obs[key].count > 0, habit=history[key].count > 0,
                               observed_exposures=obs[key].count, observed_category=obs[key].context, **v["activity"],
                               choice=v["choice"], entered=v["entered"], operation_started=v["operation_started"],
                               task_decision_status=v["task_decision_status"], validated_task_intent=v["validated_task_intent"],
                               request_signatures=v["request_signatures"]))
    groups = defaultdict(list)
    for r in score_rows:
        for scope in ("all", f"P{r['actor']:02}", "actionable" if r["opportunity"] else "free"):
            groups[r["arm"], scope].append(r)
    totals = {}
    for (arm,scope), points in groups.items():
        eligible = [r for r in points if r["status"] == "valid"]
        metrics = {}
        for pred in ("active","habit"):
            pos, neg = [r for r in eligible if r["observed"]], [r for r in eligible if not r["observed"]]
            tp, tn = sum(r[pred] for r in pos), sum(not r[pred] for r in neg)
            metrics[pred] = dict(tp=tp, positive=len(pos), tn=tn, negative=len(neg),
                                 balanced_accuracy=(tp/len(pos)+tn/len(neg))/2 if pos and neg else None)
        totals.setdefault(arm,{})[scope] = dict(hours=len(points), unique_device_hours=len({r["case"] for r in points}),
            valid=len(eligible), entered=sum(r["entered"] is True for r in points),
            operations=sum(r["operation_started"] is True for r in points), active=sum(r["active"] for r in eligible),
            missing_intent=sum(r["entered"] is None for r in points), missing_starts=sum(r["operation_started"] is None for r in points),
            categories=dict(sum((Counter(r["counts"]) for r in eligible),Counter())), predictions=metrics)
    reps = {(r["case"],r["arm"],r["repeat"]): r for r in score_rows}
    require(len(reps)==36 and all((s["case"],s["arm"],s["repeat"]) in reps for s in schedule(manifest["cases"])),
            "Incomplete independent replicates")
    disagreements = {}
    for metric in ("active","entered","choice"):
        pairs = []
        for c in manifest["cases"]:
            for a in ARMS:
                left, right = [reps[c["id"],a,i] for i in (1,2)]
                require(left["request_signatures"][0] == right["request_signatures"][0], "Replicate initial input changed")
                pairs.append((left[metric],right[metric]) if left["status"]==right["status"]=="valid" else (None,None))
        disagreements[metric] = pair_disagreement(pairs)
    for c in manifest["cases"]:
        signatures = {r["request_signatures"][0]["request_sha256"] for r in results if r["case"] == c["id"]}
        require(len(signatures) == 1, "First Needs input changed across frozen replicates")
        for r in results:
            if r["case"] != c["id"] or r["technical_failure"]:
                continue
            plans = [s for s in r["request_signatures"] if s["module"] == "app_plan" and s["phase"] == "initial"]
            require(len(plans)==1, "Missing frozen native Plan")
    return dict(arms=totals, individual_cases=score_rows, same_input_repetition=disagreements,
                scope="Nine development hours with two independent samples per arm; repeated labels describe the same nine device observations.")


async def run_online(args, out, frozen):
    from config_runtime import load_runtime_config
    import httpx
    manifest, design = prepare(out, frozen, args.http_budget)
    cases = {c["id"]: c for c in manifest["cases"]}
    proof = _read(args.check / "check.json")
    require(proof["provider_requests"] == 0 and len(proof["checked"]) == 12 and all(r["implemented"] for r in proof["checked"]),
            "Production selector and the offline free-hour/control check must pass before live calls")
    require(_read(args.check / "design.json") == design, "Offline check source or design changed")
    spent = sum(sum(c["dispatched"] for c in _read(path)) for path in (out/"trials").glob("*/calls.json"))
    budget = {"remaining": args.http_budget-spent}
    credential = os.environ.get("ZHIPUAI_API_KEY") or os.environ.get("LLM_API_KEY") or getpass("智谱 API Key（隐藏输入）：")
    require(bool(credential), "Missing credential")
    used_ids, totals, results = set(), Counter(), []
    async with httpx.AsyncClient(trust_env=False,follow_redirects=False) as http, open_value_world(frozen,out/"workspace") as sim:
        for slot in design["order"][:args.limit]:
            point = out/"trials"/slot["trial"]
            if (out/"STOP").exists() and not (point/"result.json").exists():
                break
            point.mkdir(parents=True,exist_ok=True)
            os.environ[ENV] = slot["arm"]
            require(load_runtime_config().proto_task_phone_policy == slot["arm"], "Policy was not active")
            case = cases[slot["case"]]
            journal = BudgetJournal(http,credential,point/"calls.json", budget)
            result_file = point/"result.json"
            if result_file.exists():
                row = _read(result_file)
                require(all(row[k] == v for k,v in slot.items()) and row["calls_sha256"] == digest(journal.path),
                        "Existing result differs from scheduled trial or exchange record")
                observed = measure(case,slot["arm"],read_trace(point/"trace"),_read(point/"export.json"),journal.calls)
                require(all(row[k]==v for k,v in observed.items()), "Archived native outcome differs from trial summary")
            else:
                trace = point/"trace"
                if trace.exists():
                    trace.rename(point/f"interrupted-trace-{len(list(point.glob('interrupted-trace-*')))+1}")
                await run_value_case(sim,frozen,case,"original",journal,trace)
                require(journal.cursor == len(journal.calls), "Unconsumed historical reply within an interrupted trial")
                activity = await exports(sim,case)
                write_json(point/"export.json",activity)
                row = {**measure(case,slot["arm"],read_trace(trace),activity,journal.calls), **slot,
                       "calls_sha256":digest(journal.path)}
                write_json(result_file,row)
            for call in journal.calls:
                require(call["response_id"] not in used_ids, "Repeated provider answer across independent trials")
                used_ids.add(call["response_id"])
                usage = call.get("usage") or {}
                totals.update({k:usage[k] for k in ("prompt_tokens","completion_tokens","total_tokens") if k in usage})
                totals["usage_reports"] += int("total_tokens" in usage)
            results.append(row)
            print(slot["trial"], slot["case"], slot["arm"], row["choice"], len(used_ids), flush=True)
    verify_source(out/"experiment_source.zip")
    receipt = dict(http_requests=len(used_ids), technical_failed_hours=sum(r["technical_failure"] for r in results),
                   usage=dict(totals), completed_hours=len(results), complete=len(results)==len(design["order"]))
    if receipt["complete"]:
        receipt.update(device_scores(results,frozen))
    write_json(out/"summary.json",receipt)


if __name__ == "__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=("check","online"))
    cli.add_argument("frozen",type=Path)
    cli.add_argument("out",type=Path)
    cli.add_argument("--check",type=Path, help="Sealed offline check directory required for online mode")
    cli.add_argument("--require-policy",action="store_true",help="Require separate/combined to be implemented for offline checks")
    cli.add_argument("--limit",type=int, default=36)
    cli.add_argument("--http-budget",type=int, default=MAX_REQUESTS,
                     help="Hard HTTP dispatch ceiling for this cohort, including previous or interrupted trials")
    args=cli.parse_args()
    if not 1 <= args.limit <= 36 or not 1 <= args.http_budget <= MAX_REQUESTS or args.action=="online" and args.check is None:
        cli.error("Choose 1–36 trials and a positive budget up to 240. Online mode needs --check.")
    os.umask(0o077)
    out, frozen = args.out.resolve(), args.frozen.resolve()
    out.mkdir(parents=True,exist_ok=True)
    with (out/"run.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.action=="check":
            prepare(out,frozen,args.http_budget)
            asyncio.run(offline_check(frozen,out,must_have_treatment=args.require_policy))
        else:
            asyncio.run(run_online(args,out,frozen))
