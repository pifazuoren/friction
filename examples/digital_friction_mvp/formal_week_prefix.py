"""Native initial/day-end measurements and provenance for the formal seven-day study."""
import argparse
import csv
import hashlib
import json
import math
import os
from pathlib import Path

from certify_clinic_prefix import verify_origin
from experiment_cohort import AUDIT_27, PROFILES_27, resident_ids
from proto.state_schema import build_initial_proto_status
from proto.task_assignment import TASK_LIBRARY
from proto.world_checkpoint import _write_new


MODES = ("offline", "production")
SNAPSHOTS = {0: "D1-initial", 24: "D1-end", 48: "D2-end", 72: "D3-end"}


def persist(path, value):
    if path.is_file():
        if json.loads(path.read_bytes()) != value:
            raise ValueError(f"Stored evidence differs at {path}")
    else:
        _write_new(path, value)


def file_sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def check_campaign_budget():
    if os.environ.get("AGENTSOCIETY_FORMAL_BUDGET_DB"):
        from agentsociety.llm.formal_budget import FormalBudget
        FormalBudget.from_environment().check_open()


async def observe_bindings(sim, actors, snapshots):
    """Check what each actual resident and reciprocal helper received before the first survey."""
    with AUDIT_27.open(encoding="utf-8-sig", newline="") as stream:
        audit = {r["编号"]: r for r in csv.DictReader(stream)}
    people = {p["id"]: p for p in json.loads(PROFILES_27.read_bytes())}
    with Path(os.environ["PROTO_APP_ENTRY_REPLAY_DEVICE_PATH"]).open(encoding="utf-8-sig", newline="") as stream:
        devices = {int(r["selected_rank"]): r for r in csv.DictReader(stream)}
    rows = []
    for actor, state in zip(actors, snapshots, strict=True):
        p = people[actor.id]
        name = p["name"]
        a = audit[name]
        rank = await actor.status.get("proto_app_entry_replay_selected_rank")
        device = devices[rank]
        helper = await actor.status.get("family_helper_agent_id")
        reciprocal = await sim._id2agent[helper].status.get("relationship_profiles")
        matches = (actor.id == state["agent_id"] == int(a["绑定排名"]) == rank and
                   await actor.status.get("name") == device["participant_id"] == name and
                   int(await actor.status.get("age")) == int(device["age"]) == int(a["登记年龄"]) and
                   await actor.status.get("gender") == a["登记性别"] == {"M": "男", "F": "女"}[device["gender"]] and
                   await actor.status.get("proto_app_entry_replay_device_id") == device["device_id"] and
                   reciprocal[str(actor.id)]["requester_agent_id"] == actor.id and
                   reciprocal[str(actor.id)]["helper_agent_id"] == helper)
        if not matches:
            raise ValueError(f"Resident, device or reciprocal helper mismatch at {name}")
        for key in ("education", "occupation", "digital_experience", "vision_limit", "past_fraud_experience",
                    "background_story", "personality"):
            if await actor.status.get(key) != p["persona" if key == "personality" else key]:
                raise ValueError(f"{name} actual synthetic field differs: {key}")
        expected = build_initial_proto_status(**{k: p[k] for k in ("digital_experience", "vision_limit",
                                                                    "past_fraud_experience")})
        for key, col in (("helplessness_score", "初始无助感"), ("trust_in_apps", "初始信任"),
                         ("avoidance_tendency", "初始回避")):
            if state[key] != expected[key] or not math.isclose(state[key], float(a[col]), abs_tol=1e-7):
                raise ValueError(f"{name} initial {key} differs from audit")
        if state["task_domain_memory"] != expected["task_domain_memory"]:
            raise ValueError(f"{name} task-domain initialization differs from the production formula")
        base = float(a["自我效能基础值"])
        for template in TASK_LIBRARY:
            domain = state["task_domain_memory"][template["task_family"]]
            from_audit = max(15, min(85, base - 12 * (template["difficulty"] - 0.5)))
            if not math.isclose(domain["task_self_efficacy"], from_audit, abs_tol=1e-7):
                raise ValueError(f"{name} domain efficacy differs from its audited base and task difficulty")
        rows.append(dict(agent_id=actor.id, participant=name, device_id=device["device_id"], selected_rank=rank,
                         helper_id=helper, registered_age=int(device["age"]), registered_gender=device["gender"],
                         synthetic_digital_experience=p["digital_experience"], digital_experience_group=a["数字经验等级"],
                         family_group=a["家庭联系设定等级"]))
    if len({row["helper_id"] for row in rows}) != len(rows):
        raise ValueError("Repeated family helper")
    return rows


async def capture_prefix_psychology(sim):
    from formal_week_intervention import psychology
    from proto.agent import DigitalHelplessnessAgent

    check_campaign_budget()
    step = sim._total_steps
    if step not in SNAPSHOTS or os.environ["FRICTION_FORMAL_PREFIX_MODE"] not in MODES:
        raise ValueError("Unexpected native prefix measurement boundary")
    directory = Path(os.environ["PROTO_CAPTURE_DAY3"]).parent
    ids = sorted(await sim.filter(types=(DigitalHelplessnessAgent,)))
    actors = [sim._id2agent[i] for i in ids]
    rows = await psychology(actors)
    if step == 0:
        persist(directory / "bindings.json", await observe_bindings(sim, actors, rows))
    persist(directory / "psychology" / (SNAPSHOTS[step] + ".json"), rows)


def seal(source, directory, mode):
    state, cert, cfg = verify_origin(source, directory)
    ids = list(resident_ids(cfg["cohort"]))
    seed = int(cfg["settings"]["EXP_SEED"])
    if seed != state["data"]["design"]["runtime"]["proto_paired_environment_seed"]:
        raise ValueError("Native and keyed environment seeds differ")
    snapshots = {}
    for label in SNAPSHOTS.values():
        path = directory / "psychology" / (label + ".json")
        if [row["agent_id"] for row in json.loads(path.read_bytes())] != ids:
            raise ValueError(f"Incomplete native snapshot {label}")
        snapshots[path.name] = file_sha(path)
    mapping = json.loads((directory / "bindings.json").read_bytes())
    if [(r["agent_id"], r["selected_rank"], r["device_id"]) for r in mapping] != [
            (r["agent_id"], r["selected_rank"], r["device_id"]) for r in cfg["cohort"]]:
        raise ValueError("Initial bindings do not match the certified Day 3 roster")
    usage_path = source / "prefix_provider_usage.json"
    if mode == "production":
        usage = json.loads(usage_path.read_bytes())
        if not 0 < usage["http_success"] <= usage["http_sends"] or usage["total_tokens"] <= 0:
            raise ValueError("A formal prefix needs physical model receipts with usage")
        if not any((source / "provider-http").glob("worker-*.jsonl")):
            raise ValueError("Missing provider request/response journal")
    elif mode == "offline":
        if usage_path.exists() or any((source / "provider-http").glob("worker-*.jsonl")):
            raise ValueError("Offline origin contains provider receipts")
        usage = dict(http_sends=0, http_success=0, total_tokens=0)
    else:
        raise ValueError("Unknown prefix provenance")
    provenance = dict(mode=mode, seed=seed, group=source.name, checkpoint_sha256=state["sha256"],
                      source_sha256=cfg["source_sha256"], prefix_hours=cert["hours"],
                      bindings_sha256=file_sha(directory / "bindings.json"),
                      initialization_and_daily_sha256=snapshots, physical_http_attempts=usage["http_sends"],
                      provider_answered=usage["http_success"], total_tokens=usage["total_tokens"])
    persist(directory / "prefix-provenance.json", provenance)
    return provenance


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source-run", type=Path, required=True)
    cli.add_argument("--certificate-dir", type=Path, required=True)
    cli.add_argument("--mode", choices=MODES, required=True)
    args = cli.parse_args()
    print(json.dumps(seal(args.source_run.resolve(), args.certificate_dir.resolve(), args.mode), indent=2))
