"""Run independently sampled production hours crossing a factual prior experience and today's offline channel."""
import argparse
import asyncio
from collections import Counter
from copy import deepcopy
import fcntl
from getpass import getpass
import json
import os
from pathlib import Path
from random import Random
from zipfile import ZipFile

from check_social_memory_run import request_packet
from frozen_login_value_world import EXAMPLE, _read, open_value_world, run_value_case
from proto.app_entry import NOTICEBOARD_TARGET_CONTRACT
from proto.app_entry.intention_contract import assigned_task_menu_rotation
from proto.runtime import SCHEDULED_LOGIN_SCENARIOS
from run_frozen_information_need import CASES, FLAGS, FixtureNeeds, PlanCaptured, selected
from run_frozen_login_urgency import export_target
from run_frozen_phone_policy import BudgetJournal, archive_source, exports, verify_source
from run_habit_execution_probe import digest, write_json
from run_login_value_pairs import MODEL, fingerprint, read_trace, require

CHANNELS = {"open": "urgency_tomorrow", "closed": "urgency_tomorrow_no_board"}
EXPERIENCES = ("success", "failure")
BUDGET = 288
SEED = 2026112913
PROTOCOL = {**FLAGS, "PROTO_PENDING_REVIEW_POLICY": "event_v1",
            "PROTO_LLM_PSYCHOLOGY_CACHE_ENABLED": "false", "PROTO_LLM_UNCONTROLLABILITY_CACHE_ENABLED": "false"}
BOARD_INSTRUCTION = "如果决定步行去公告栏，请从 actions 复制所选事项完整的 check_noticeboard@编号 代号。"


def schedule():
    """Each three-replicate cell has a fixed menu; all four conditions alternate throughout the schedule."""
    cells = [(experience, channel) for experience in EXPERIENCES for channel in CHANNELS]
    random = Random(SEED)
    random.shuffle(cells)
    slots = []
    for repeat in range(1, 4):
        for phase in range(4):
            residents = list(enumerate(CASES))
            random.shuffle(residents)
            for index, case in residents:
                experience, channel = cells[(phase + repeat + index) % 4]
                slots.append(dict(trial=f"{len(slots) + 1:02}", case=case, repeat=repeat, rotation=index,
                                  experience=experience, channel=channel, condition=CHANNELS[channel]))
    return slots


def check_menu(plan, case, channel, rotation):
    actions = plan["actions"]
    target, = plan["targets"]
    start = "continue_goal" if case["agent_id"] == 3 else "engage_goal"
    base = ["leave_pending", f"{start}@{target}@open:public_service_context", f"drop_goal@{target}"]
    if channel == "open":
        base.append(f"check_noticeboard@{target}")
    require(plan["confidence_contract"] == "annotate_v1" and plan["defer_options"].get(target)
            and plan["task_menu_order"] == {"version": "cyclic_v1", "rotation": rotation}
            and actions == base[rotation:] + base[:rotation], "Unexpected available actions, rotation or appointment window")
    require((plan.get("noticeboard_target_contract") == NOTICEBOARD_TARGET_CONTRACT) == (channel == "open"),
            "Noticeboard target contract and availability differ")
    return actions


def channel_neutral_wire(request, channel):
    """Allow only the displayed task's wording, executable board action, and its contract instruction to differ."""
    scenario = SCHEDULED_LOGIN_SCENARIOS[CHANNELS[channel]]
    req = deepcopy(request)
    body = request_packet(request)
    def clean(value):
        if isinstance(value, dict):
            return {key: clean(item) for key, item in value.items()
                    if key != "noticeboard_target_contract" and
                    not (key == "location_information_source" and item in (None, "community_noticeboard"))}
        if isinstance(value, list):
            return [clean(item) for item in value if not (isinstance(item, str) and item.startswith("check_noticeboard@"))]
        if isinstance(value, str):
            return value.replace(scenario, "<today's channel condition>")
        return value
    body = clean(body)
    for message in req["messages"]:
        if message["role"] == "user":
            content = message["content"]
            message["content"] = content[:content.index("{")] + json.dumps(body, ensure_ascii=False, sort_keys=True)
        else:
            message["content"] = message["content"].replace(BOARD_INSTRUCTION, "")
    return fingerprint(req)


def branch_checks(messages, case, experience, channel, rotation):
    from frozen_login_experience import assert_wire_experience, normalized_experience_request
    text = SCHEDULED_LOGIN_SCENARIOS[CHANNELS[channel]]
    for request in messages:
        require(text in json.dumps(request, ensure_ascii=False), "Current task/channel did not reach the message")
        assert_wire_experience(request, experience)
    needs, plan = messages
    packet = request_packet(plan)
    actions = check_menu(packet, case, channel, rotation)
    return dict(needs_sha256=fingerprint(needs), fixture_plan_sha256=fingerprint(plan),
                plan_observations_sha256=fingerprint(packet["inputs"]),
                experience_neutral=[fingerprint(normalized_experience_request(req, experience)) for req in messages],
                channel_neutral=[channel_neutral_wire(req, channel) for req in messages],
                actions=actions, targets=packet["targets"], defer_options=packet["defer_options"],
                state_sha256=case["state_sha256"])


def installer(experience, path):
    from frozen_login_experience import install_prior_login
    async def prepare(actor, case):
        view = await install_prior_login(actor, case, experience)
        write_json(path / "fixture.json", view.receipt)
        return view
    return prepare


async def check(frozen, out):
    if (out / "preflight.json").exists():
        verify(frozen, out)
        print("Previously verified preflight and unchanged source.", flush=True)
        return
    require(not (out / "trials").exists(), "Refusing to re-seal a started experiment")
    if (out / "experiment_source.zip").exists():
        raise ValueError("Unfinished source seal; use a fresh output directory for the preflight")
    cases = selected(frozen)
    checks = {}
    async with open_value_world(frozen, out / "check-world", noticeboard_target_contract=NOTICEBOARD_TARGET_CONTRACT) as sim:
        os.environ.update(PROTOCOL)
        for rotation, name in enumerate(CASES):
            case = cases[name]
            checks[name] = {}
            for exp in EXPERIENCES:
                pair = {}
                for channel, scenario in CHANNELS.items():
                    transport = FixtureNeeds()
                    path = out / "preflight" / name / exp / channel
                    try:
                        with assigned_task_menu_rotation(rotation):
                            await run_value_case(sim, frozen, case, scenario, transport, path,
                                                 prepare_resident=installer(exp, path))
                    except PlanCaptured:
                        pass
                    rows = [r for r in read_trace(path) if r["kind"] == "request"]
                    require([(r["module"], r["phase"]) for r in rows] == [("app_needs", "initial"), ("app_plan", "initial")],
                            "Offline branch did not reach both native decision messages")
                    write_json(path / "inputs.json", transport.requests)
                    pair[channel] = branch_checks(transport.requests, case, exp, channel, rotation)
                require(pair["open"]["channel_neutral"] == pair["closed"]["channel_neutral"],
                        "Open/closed messages differ outside the channel manipulation")
                checks[name][exp] = pair
            for channel in CHANNELS:
                require(checks[name]["success"][channel]["experience_neutral"] == checks[name]["failure"][channel]["experience_neutral"],
                        "Prior outcome pair differs beyond its factual event")
    archive_source(out)
    with ZipFile(out / "experiment_source.zip", "a") as archive:
        for name in (Path(__file__).name, "run_frozen_login_urgency.py", "run_frozen_information_need.py", "frozen_login_experience.py"):
            archive.write(EXAMPLE / name, name)
    verify_source(out / "experiment_source.zip")
    write_json(out / "preflight.json", dict(order=schedule(), cases=checks, seed=SEED, model=MODEL, flags=PROTOCOL,
               noticeboard_target_contract=NOTICEBOARD_TARGET_CONTRACT, max_http=BUDGET,
               conditions={k: SCHEDULED_LOGIN_SCENARIOS[v] for k, v in CHANNELS.items()},
               source_sha256=digest(out / "experiment_source.zip"), manifest_sha256=digest(frozen / "manifest.json"),
               aa_sha256=digest(frozen / "aa-verified.json"), provider_requests=0))
    print("Verified both factual memory and channel contrasts in 12 native Needs/Plan pairs.", flush=True)


def verify(frozen, out):
    proof = _read(out / "preflight.json")
    require(proof["source_sha256"] == digest(out / "experiment_source.zip") and proof["order"] == schedule()
            and proof["manifest_sha256"] == digest(frozen / "manifest.json")
            and proof["aa_sha256"] == digest(frozen / "aa-verified.json")
            and proof["model"] == MODEL and proof["max_http"] == BUDGET and proof["flags"] == PROTOCOL,
            "Source, design, or frozen manifest changed")
    verify_source(out / "experiment_source.zip")
    return proof


def verify_live_inputs(path, case, slot, proof):
    from frozen_login_experience import assert_wire_experience
    calls = _read(path / "calls.json")
    rows = [r for r in read_trace(path / "trace") if r["kind"] == "request"]
    require(calls[0]["request_sha256"] == proof["needs_sha256"], "Actual Needs input differs from preflight")
    stages = Counter()
    for row, call in zip(rows, calls, strict=True):
        if row["phase"] != "initial" or row["module"] not in {"app_needs", "app_plan", "task_appraisal", "strategy"}:
            continue
        req = call["request"]
        assert_wire_experience(req, slot["experience"])
        require(SCHEDULED_LOGIN_SCENARIOS[slot["condition"]] in json.dumps(req, ensure_ascii=False),
                "Missing assigned current task description in native choice")
        stages[row["module"]] += 1
        if row["module"] == "app_plan":
            packet = request_packet(req)
            require(check_menu(packet, case, slot["channel"], slot["rotation"]) == proof["actions"]
                    and fingerprint(packet["inputs"]) == proof["plan_observations_sha256"],
                    "Plan's frozen background or menu differs from preflight")
    return dict(experience=slot["experience"], channel=slot["channel"], inspected_initial_stages=dict(stages))


async def run(frozen, out):
    import httpx
    proof = verify(frozen, out)
    cases = selected(frozen)
    credential = os.environ.get("ZHIPUAI_API_KEY") or getpass("智谱 API Key（隐藏输入）：")
    require(bool(credential.strip()), "Missing provider credential")
    spent = sum(c["dispatched"] for path in (out / "trials").glob("*/calls.json") for c in _read(path))
    budget = dict(remaining=BUDGET-spent)
    scratch = out / f"live-world-{1+len(list(out.glob('live-world-*')))}"
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as http, open_value_world(
        frozen, scratch, noticeboard_target_contract=NOTICEBOARD_TARGET_CONTRACT
    ) as sim:
        os.environ.update(PROTOCOL)
        for slot in proof["order"]:
            case = cases[slot["case"]]
            path = out / "trials" / slot["trial"]
            path.mkdir(exist_ok=True, parents=True)
            if not (path / "complete.json").exists():
                journal = BudgetJournal(http, credential.strip(), path / "calls.json", budget)
                trace = path / "trace"
                if trace.exists():
                    trace.rename(path / f"interrupted-{len(list(path.glob('interrupted-*')))+1}")
                with assigned_task_menu_rotation(slot["rotation"]):
                    await run_value_case(sim, frozen, case, slot["condition"], journal, trace,
                                         prepare_resident=installer(slot["experience"], path))
                require(journal.cursor == len(journal.calls), "Incomplete replay of a resumed trial")
                write_json(path / "export.json", await exports(sim, case))
                write_json(path / "target.json", await export_target(sim, case))
            p = proof["cases"][slot["case"]][slot["experience"]][slot["channel"]]
            exposure = verify_live_inputs(path, case, slot, p)
            receipt = dict(slot=slot, exposure=exposure,
                           artifacts={n: digest(path / n) for n in ("calls.json", "export.json", "target.json", "fixture.json")})
            if (path / "complete.json").exists():
                require(_read(path / "complete.json") == receipt, "Completed fork artifacts changed")
            else:
                write_json(path / "complete.json", receipt)
            print(slot["trial"], slot["case"], slot["experience"], slot["channel"], "requests", BUDGET-budget["remaining"], flush=True)
    ids = [c["response_id"] for slot in proof["order"] for c in _read(out / "trials" / slot["trial"] / "calls.json")]
    require(len(set(ids)) == len(ids) == BUDGET-budget["remaining"], "Unexpected cross-trial replay or missing response")
    verify(frozen, out)
    write_json(out / "run-complete.json", dict(branches=len(proof["order"]), http_requests=len(ids), preflight_sha256=digest(out / "preflight.json")))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "run"))
    parser.add_argument("frozen", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    with (out / "run.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        asyncio.run((check if args.action == "check" else run)(args.frozen.resolve(), out))
