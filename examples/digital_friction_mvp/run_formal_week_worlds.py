"""Run the registered four-day continuations from a certified formal three-day prefix."""
import argparse
import asyncio
from collections import Counter
from contextlib import ExitStack, asynccontextmanager
import fcntl
import os
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import formal_week_intervention as protocol
from clinic_delay_transport import WeekTransport, append_line, read_lines
from clinic_formation_prompt import neutral_stage_labels
from experiment_cohort import resident_ids
from frozen_login_value_world import _read, _world
from proto.world_checkpoint import _digest
from run_clinic_delay_week import clock, configure_world, origin_design, slot_dir, verify_file
from run_clinic_formation_worlds import FLAGS, FOCAL_FLAGS, check_wiring, run_branch, verify_slot
from run_habit_execution_probe import digest, write_json
from run_login_value_pairs import MODEL, fingerprint, require


SEEDS = (101, 102, 103)
MODES = {"offline": "offline_rehearsal", "production": "production"}


def verified_provenance(source, cert, baseline, origin):
    marker = _read(cert / "prefix-provenance.json")
    mode, seed = marker["mode"], origin["seed"]
    require(mode in MODES and seed in SEEDS and marker["seed"] == seed
            and marker["group"] == source.name and marker["checkpoint_sha256"] == baseline["sha256"]
            and marker["source_sha256"] == baseline["data"]["design"]["source_sha256"]
            and marker["bindings_sha256"] == digest(cert / "bindings.json"),
            "Formal prefix provenance differs from the certified origin")
    require((mode == "offline" and marker["physical_http_attempts"] == marker["provider_answered"] == 0)
            or (mode == "production" and 0 < marker["provider_answered"] <= marker["physical_http_attempts"]),
            "Prefix evidence mode is inconsistent with its physical provider receipts")
    snapshots = marker["initialization_and_daily_sha256"]
    require(set(snapshots) == {"D1-initial.json", "D1-end.json", "D2-end.json", "D3-end.json"}
            and all(digest(cert / "psychology" / name) == sha for name, sha in snapshots.items()),
            "Formal prefix psychology is missing or differs from its receipt")
    design = baseline["data"]["design"]
    require(int(design["settings"]["EXP_SEED"]) == seed and design["settings"]["LLM_MODEL"] == MODEL
            and design["runtime"].get("proto_hourly_confidence_contract") == "annotate_v1"
            and design["runtime"]["proto_support_ecology_mode"] == "family_helper_llm",
            "The certified prefix uses a different experiment seed, model, confidence or support protocol")
    if mode == "production":
        require(len(origin["cohort"]) == 27, "The registered production panel contains exactly 27 residents")
        usage = _read(source / "prefix_provider_usage.json")
        require((marker["physical_http_attempts"], marker["provider_answered"], marker["total_tokens"])
                == (usage["http_sends"], usage["http_success"], usage["total_tokens"])
                and usage["total_tokens"] > 0 and any((source / "provider-http").glob("worker-*.jsonl")),
                "Production provenance disagrees with the physical prefix journal")
    else:
        require(not (source / "prefix_provider_usage.json").exists()
                and not any((source / "provider-http").glob("worker-*.jsonl")), "Offline prefix has provider receipts")
    return MODES[mode]


def design(out, source, cert, expected_agents=None, seed=None):
    baseline, origin = origin_design(out, source, cert, expected_agents, Path(__file__))
    evidence = verified_provenance(source, cert, baseline, origin)
    require(seed is None or origin["seed"] == seed, "Requested seed differs from the formal certificate")
    state = {k: baseline["data"][k] for k in ("actors", "engine", "worker", "experiment_rng")}
    tasks = {str(d): dict(family=family, channel=channel, source=kind, description=protocol.DESCRIPTIONS[d],
                          hour=9, valid_through_hour=23) for d, (family, channel, kind) in protocol.TASKS.items()}
    manifest = dict(**origin, protocol="formal-seven-day-v1", evidence_mode=evidence, model=MODEL,
                    source_run=str(source.resolve()), certificate_dir=str(cert.resolve()),
                    prefix_provenance_sha256=digest(cert / "prefix-provenance.json"),
                    day3_world_sha256=_digest(state), arms=list(protocol.ARMS), steps=list(protocol.STEPS),
                    offer_steps=list(protocol.OFFER_HOURS), tasks=tasks, environments=protocol.ENVIRONMENTS,
                    flags=FLAGS, focal_flags=FOCAL_FLAGS,
                    separate_family_contact_schedule=False)
    verify_file(out / "design.json", manifest)
    return baseline, manifest


class OfflineWeekTransport(WeekTransport):
    """Exercise exactly the native request/restart path without a provider or a paid receipt."""
    fresh_origin = "offline_fixture"
    shared_origin = "offline_shared"

    def __init__(self, out, tape):
        super().__init__(out, tape, None, None, 0)
        require(self.requests == 0 and not self.historical, "Offline prefix or branch contains provider replies")
        self.fixture_path = out / "transport" / "offline-fixture-replies.jsonl"
        for row in read_lines(self.fixture_path):
            require(row["source_id"] not in self.answers and row["mode"] == "offline_rehearsal",
                    "Invalid offline fixture journal")
            self.answers[row["source_id"]] = row

    async def obtain(self, source_id, request, context):
        from formal_week_fixture import reply_text

        row = dict(mode="offline_rehearsal", source_id=source_id, arm=context["arm"],
                   request_sha256=fingerprint(request), raw=reply_text(request["messages"]))
        append_line(self.fixture_path, row)
        self.answers[source_id] = row

    def summary(self):
        counts = Counter()
        for path in self.out.glob("*/main/D*-*/exchanges.jsonl"):
            counts.update(row["origin"] for row in read_lines(path))
        require(set(counts) <= {self.fresh_origin, self.shared_origin} and self.requests == 0,
                "Offline and provider records are mixed")
        return dict(http_attempts=0, http_answered=0, offline_unique_replies=len(self.answers),
                    observed_exchanges=dict(counts), total_tokens=0)


def verify_branches(out, manifest):
    """Verify every committed link and the external Day 7 comparison in the evolved worlds."""
    people = resident_ids(manifest["cohort"])
    equal_conditions = None
    ends = {}
    experiment_ids = {}
    for arm in protocol.ARMS:
        previous = manifest["day3_world_sha256"]
        experiments = set()
        for step in protocol.STEPS:
            day, hour = clock(step)
            path = slot_dir(out, arm, "main", step)
            receipt = _read(path / "complete.json")
            require((receipt["arm"], receipt["step"], receipt["day"], receipt["hour"]) == (arm, step, day, hour)
                    and receipt["before_sha256"] == previous and receipt["evidence_mode"] == manifest["evidence_mode"],
                    "Broken branch state, evidence mode or clock chain")
            experiments.add(receipt["native_experiment_id"])
            required = {"target.json", "exchanges.jsonl"}
            if hour == 0:
                required.update(("psychology-before.json", "environment.json"))
            elif hour == 9:
                required.update(("psychology-preoffer.json", "fixture.json"))
            elif hour == 23:
                required.add("psychology-after.json")
            require(set(receipt["artifacts"]) == required, "Missing or unexpected hourly evidence")
            verify_slot(path, receipt)
            require([row["id"] for row in _read(path / "target.json")] == list(people),
                    "Resident missing or misidentified in a committed hour")
            if hour == 0:
                applied = _read(path / "environment.json")
                require(applied["applied_preset"] == (protocol.ARMS[0] if day == 7 else arm),
                        "Daily environment differs from the protocol")
            if step in protocol.OFFER_HOURS:
                fixtures = _read(path / "fixture.json")
                require([row["agent_id"] for row in fixtures] == list(people),
                        "Missing or misidentified focal task opportunity")
                if day == 7:
                    conditions = [protocol.common_offer_conditions(f) for f in fixtures]
                    if equal_conditions is not None:
                        require(conditions == equal_conditions, "Unequal external conditions at Day 7 publication")
                    equal_conditions = conditions
            previous = receipt["after_sha256"]
        ends[arm] = previous
        require(not any(experiments.intersection(previous_ids) for previous_ids in experiment_ids.values()),
                "Two service worlds share a native SQLite experiment")
        experiment_ids[arm] = sorted(experiments)
    return dict(final_state_sha256=ends, native_experiment_ids=experiment_ids,
                day7_equal_offer_conditions_sha256=_digest(equal_conditions))


def deny_http(*args, **kwargs):
    raise RuntimeError("An offline formal interface check attempted an HTTP request")


@asynccontextmanager
async def new_native_world():
    import main

    # The native factory reads the UUID from its configuration, even on a fresh instance.
    experiment = main.config.exp.model_copy(update={"id": uuid4()})
    with patch.object(main, "config", main.config.model_copy(update={"exp": experiment})):
        async with _world() as sim:
            await main.init_status(sim)
            await main.init_family_helper_mapping(sim)
            yield sim


async def execute(action, out, source, cert, *, expected_agents=None, seed=None, budget_db=None):
    import httpx
    baseline, manifest = design(out, source, cert, expected_agents, seed)
    people = resident_ids(manifest["cohort"])
    evidence = manifest["evidence_mode"]
    require(action == "check" or (action == "rehearse" and evidence == "offline_rehearsal")
            or (action == "run" and evidence == "production"), "Action disagrees with the certified prefix evidence mode")
    preflight = out / "preflight.json"
    design_hash = digest(out / "design.json")
    if preflight.is_file():
        pre = _read(preflight)
        require(pre["design_sha256"] == design_hash and pre["provider_requests"] == 0 and pre["evidence_mode"] == evidence,
                "Previous preflight has a different design or evidence mode")
        if action == "check":
            return
    if action == "run":
        from agentsociety.llm.formal_budget import FormalBudget
        require(preflight.is_file() and budget_db is not None, "Run requires a matching offline preflight and formal budget")
        budget = FormalBudget(budget_db, manifest["seed"], "branches")
        credential = (os.environ.get("ZHIPUAI_API_KEY") or os.environ.get("LLM_API_KEY") or "").strip()
        require(credential and credential not in {"<YOUR-API-KEY>", "offline-native-client", "local-reply-tape"},
                "The live GLM provider credential is unavailable")
    else:
        budget, credential = None, None
    setup = out / f"world-{1 + len(list(out.glob('world-*')))}"
    configure_world(source, setup, manifest["source_sha256"], baseline["data"]["design"])
    os.environ.update(FLAGS)
    import main
    require(main.EVENT_DECISION_INTERVAL_TICKS == 3600 and main.RUNTIME_CONFIG.proto_scheduled_login_hour is None
            and main.RUNTIME_CONFIG.proto_paired_environment_seed == manifest["seed"]
            and main.RUNTIME_CONFIG.proto_task_phone_policy == "separate"
            and main.RUNTIME_CONFIG.proto_hourly_confidence_contract == "annotate_v1",
            "Live simulator configuration disagrees with the formal decision protocol")
    with ExitStack() as checks:
        if action != "run":
            checks.enter_context(patch.object(httpx.Client, "send", deny_http))
            checks.enter_context(patch.object(httpx.AsyncClient, "send", deny_http))
        with neutral_stage_labels():
            if not preflight.is_file():
                async with new_native_world() as sim:
                    with patch.dict(os.environ, FOCAL_FLAGS):
                        cases = await check_wiring(sim, baseline, out, people, protocol=protocol)
                    require(all(case["before_sha256"] == manifest["day3_world_sha256"]
                                for arm in cases.values() for case in arm.values()),
                            "Offline interface checks did not restore the common world")
                    write_json(preflight, dict(design_sha256=design_hash, evidence_mode=evidence, provider_requests=0,
                               scope="offline menus on restored D3 history at four offer clocks, before continuous rollout",
                               cases=cases))
            if action == "check":
                return
            async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as http:
                tape = (OfflineWeekTransport(out, cert / "answers.jsonl") if action == "rehearse" else
                        WeekTransport(out, cert / "answers.jsonl", http, credential,
                                      budget.plan["per_seed"]["http_attempts"], budget=budget))
                tape.evidence_mode = evidence
                for arm in protocol.ARMS:
                    # Native SQLite tables are keyed by experiment UUID. Each arm gets its own tables.
                    async with new_native_world() as sim:
                        tape.attach(sim)
                        await run_branch(sim, out, arm, baseline, tape, people, protocol=protocol)
                checksums = verify_branches(out, manifest)
                done = dict(design_sha256=design_hash, source_sha256=manifest["source_sha256"],
                            day3_sha256=manifest["day3_sha256"], day3_world_sha256=manifest["day3_world_sha256"],
                            evidence_mode=evidence, arms=list(protocol.ARMS), branch_steps=len(protocol.STEPS),
                            prefix_person_hours=72 * len(people), postprefix_person_hours=288 * len(people),
                            unique_person_hours=360 * len(people), transport=tape.summary(), **checksums)
                verify_file(out / "run-complete.json", done)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "rehearse", "run"))
    parser.add_argument("out", type=Path, help="Dedicated formal branch directory for one seed and evidence mode")
    parser.add_argument("--source-run", type=Path, required=True)
    parser.add_argument("--certificate-dir", type=Path, required=True)
    parser.add_argument("--agents", type=int, help="Require this exact certified population")
    parser.add_argument("--seed", type=int, choices=SEEDS, help="Require this certified common-history seed")
    parser.add_argument("--budget-db", type=Path, help="Pre-registered shared SQLite budget for paid runs")
    args = parser.parse_args()
    os.umask(0o077)
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    with (out / "run.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        asyncio.run(execute(args.action, out, args.source_run.resolve(), args.certificate_dir.resolve(),
                            expected_agents=args.agents, seed=args.seed, budget_db=args.budget_db))


if __name__ == "__main__":
    main()
