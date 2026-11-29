"""Read only committed hours in the registered protocol; keep the common prefix once."""

from collections import defaultdict
from contextlib import closing
import csv
from itertools import product
import json
from pathlib import Path
import sqlite3
from uuid import UUID

from analysis_entry_calibration_comparison import build_history, parse_bundle
from certify_clinic_prefix import verify_origin
from formal_week_analysis.evidence import append_snapshots, ensure, first_contact, read_hour
from formal_week_analysis.wire import link_lane, link_prefix, offline_answers
from formal_week_intervention import DAYS, DESCRIPTIONS, OFFER_HOURS, STEPS, TASKS, common_offer_conditions
from proto.agent_checkpoint import _decode
from proto.hourly_intention import opportunity_id_for_task
from proto.metrics import attempt_rows_table_name
from proto.world_checkpoint import _digest, _file_digest
from score_clinic_delay_week import (
    ProviderAccounting,
    checked_files,
    index_residents,
    lines,
    people_rows,
    read,
)
from score_clinic_formation_worlds import ARMS, ENV, cumulative, inspect_hour, verified_environment


def csv_rows(path):
    with path.open(newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def bundle_file(directory, pattern):
    files = list(Path(directory).glob(pattern))
    ensure(len(files) == 1, f"Expected one {pattern} in {directory}")
    return files[0]


def load_profiles(audit, cohort, source):
    raw = {r["编号"]: r for r in csv_rows(audit)}
    people = {}
    if source and (source / "inputs/profiles.json").is_file():
        people = {r["id"]: r for r in read(source / "inputs/profiles.json")}
    result = {}
    for b in cohort:
        p = f"P{b['selected_rank']:02d}"
        a = raw[p]
        if people:
            person = people[b["profile_id"]]
            ensure(
                person["name"] == p
                and int(a["登记年龄"]) == person["age"]
                and a["登记性别"] == person["gender"]
                and float(a["数字经验"]) == person["digital_experience"]
                and a["家庭背景"] in person["background_story"],
                f"Audited attributes differ from assigned source profile {p}",
            )
        result[p] = dict(
            person=p,
            age=int(a["登记年龄"]),
            gender=a["登记性别"],
            digital_experience=float(a["数字经验"]),
            digital_experience_group=a["数字经验等级"],
            family_group=a["家庭联系设定等级"],
            family_background=a["家庭背景"],
        )
    return result


def exposure_inputs(ref_path, heldout, devices):
    ref, observed = {}, {}
    for path, days, target in ((ref_path, (1, 2, 3), ref), (heldout, DAYS, observed)):
        for r in csv_rows(path):
            d = r["device_id"]
            if d not in devices:
                continue
            day, h = int(r["day_index"]), int(r["hour"])
            key = d, day, h
            ensure(
                day in days and 0 <= h < 24 and key not in target and r.get("coverage_status"),
                "Ambiguous hour, split or recording coverage in the device input",
            )
            target[key] = r
        ensure(len(target) == len(devices) * 24 * len(days), "Incomplete device-hour grid")
    ref_obs = {k: parse_bundle(v, k[1]) for k, v in ref.items()}
    return {**ref, **observed}, build_history(ref_obs, observed)


def add_phone(tables, seed, devices, start, raw, history):
    for r in tables["hours"][start:]:
        day, h, p = r["day"], r["hour"], r["person"]
        k = devices[p], day, h
        real = raw[k]
        baseline = history.get(k)
        tables["phone_hours"].append(
            dict(
                seed=seed,
                arm=r["arm"],
                person=p,
                day=day,
                hour=h,
                source="reference_replay" if day <= 3 else "heldout_evaluation",
                coverage_status=real["coverage_status"],
                raw_events=int(real["original_event_count"]),
                events_with_app_details=int(real["events_with_app_details"]),
                events_missing_app_details=int(real["events_missing_app_details"]),
                recorded_exposures=int(real["active_event_app_exposures"]),
                recorded_context=real["primary_context"],
                recorded_context_counts=json.loads(real["app_context_counts_json"]),
                habit_exposures=baseline.count if baseline else None,
                habit_context=baseline.context if baseline else None,
                simulated_exposures=r.get("simulated_exposures"),
                simulated_context=r.get("simulated_context"),
                simulated_context_counts=r.get("simulated_context_counts"),
            )
        )


def prefix_attempts(database, checkpoint):
    rows = defaultdict(list)
    data = checkpoint["data"]
    # Prefix-only runs stop before the stage export flushes these rows into the SQLite attempt table.
    for actor in data["actors"]:
        if actor["role"] != "DigitalHelplessnessAgent":
            continue
        items = _decode(actor["status"]["proto_stage_attempt_rows_json"])
        for record in json.loads(items) if isinstance(items, str) else items:
            ensure(
                record["agent_id"] == actor["id"] and record["day"] in (0, 1, 2), "Misplaced prefix attempt"
            )
            rows[actor["id"], record["day"] + 1, int(record["t"] // 3600)].append(record)
    if not database or not database.is_file():
        return rows
    uid = str(UUID(data["parent_exp"]))
    name = attempt_rows_table_name(uid)
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone():
            return rows
        for item in db.execute(f'SELECT * FROM "{name}" WHERE day BETWEEN 0 AND 2'):
            key = item["agent_id"], item["day"] + 1, int(item["t"] // 3600)
            if key in rows:
                ensure(
                    len(rows[key]) == 1
                    and json.loads(rows[key][0]["payload_json"]) == json.loads(item["payload_json"]),
                    "SQLite prefix attempt disagrees with the checkpoint",
                )
            else:
                rows[key].append(dict(item))
    return rows


def read_prefix(tables, seed, ids, source, cert, info, database):
    episodes = {i: {} for i in ids}
    prov_path = cert / "prefix-provenance.json"
    if not prov_path.is_file():
        # Only the separate D3 certificate proves replay coverage. Partial snapshots describe actual native states.
        info["uncertified_prefix_snapshots"] = []
        for day, phase in ((1, "initial"), (1, "end"), (2, "end"), (3, "end")):
            file = cert / "psychology" / f"D{day}-{phase}.json"
            if file.is_file():
                append_snapshots(tables, file, seed, "common", day, phase, ids)
                info["uncertified_prefix_snapshots"].append(dict(name=file.name, sha256=_file_digest(file)))
        return episodes, None
    cp, _, config = verify_origin(source, cert, len(ids))
    prov = read(prov_path)
    ensure(
        prov["mode"] == ("production" if info["evidence_mode"] == "production" else "offline")
        and prov["seed"] == seed
        and prov["checkpoint_sha256"] == cp["sha256"]
        and prov["prefix_hours"] == len(ids) * 72,
        "Prefix identity or provider provenance mismatch",
    )
    info.update(certified_prefix_hours=prov["prefix_hours"], prefix_provenance=prov, day3_sha256=cp["sha256"])
    for day, phase in ((1, "initial"), (1, "end"), (2, "end"), (3, "end")):
        path = cert / "psychology" / f"D{day}-{phase}.json"
        ensure(
            _file_digest(path) == prov["initialization_and_daily_sha256"][path.name],
            "Source psychology changed",
        )
        append_snapshots(tables, path, seed, "common", day, phase, ids)
    ensure(_file_digest(cert / "bindings.json") == prov["bindings_sha256"], "Source bindings changed")
    events = defaultdict(list)
    for file in sorted((source / "trace").glob("*.jsonl")):
        for e in lines(file):
            i, day, h = e.get("agent_id"), e.get("talkingdata_day"), e.get("hour")
            if i in ids and day in (1, 2, 3):
                ensure(e["code_hash"] == config["source_sha256"], "Prefix trace source changed")
                events[i, day, h].append(e)
    if prov["mode"] == "production":
        info["prefix_wire"] = link_prefix(source, events, [r["device_id"] for r in config["cohort"]])
    native = prefix_attempts(database, cp)
    published = defaultdict(set)
    for day, h, i in product((1, 2, 3), range(24), ids):
        key = dict(seed=seed, arm="common", person=ids[i], day=day, hour=h)
        read_hour(
            events[i, day, h],
            key,
            dict(attempts=native[i, day, h]),
            episodes[i],
            tables,
            replay=True,
            seen_replay_tasks=published[i],
        )
    return episodes, cp


def fixture_features(f, i, day, expected):
    offer, task = f["offer"], f["task_template"]
    family, channel, source = TASKS[day]
    ensure(
        (f["agent_id"], f["day"], f["hour"], f["environment"]) == (i, day, 9, expected)
        and f["task_id"] == task["task_id"]
        and f["opportunity_id"] == opportunity_id_for_task(task["task_id"])
        and f["opportunity_id"] in f["visible_opportunity_ids"]
        and f["mapped_helper_id"] is not None
        and offer["offered_at_sim_hour"] == (day - 1) * 24 + 9
        and offer["known_deadline_sim_hour"] == (day - 1) * 24 + 23
        and (task["task_family"], offer["required_channel"], offer["source"]) == (family, channel, source)
        and task["visible_description"] == offer["visible_description"] == DESCRIPTIONS[day],
        "Wrong attached task, schedule, channel, helper, or treatment",
    )
    # Current task identity, timing and content must be matched even during the intervention.
    return {
        k: offer[k]
        for k in (
            "opportunity_id",
            "source",
            "task_family",
            "visible_description",
            "required_channel",
            "offered_at_sim_hour",
            "known_deadline_sim_hour",
        )
    }


def read_branch(tables, run, design, cp, ids, arm, prefix_episodes, matched, meter, offline):
    seed = design["seed"]
    prior = {i: dict(v) for i, v in prefix_episodes.items()}
    initial = design["day3_world_sha256"]
    before = initial
    last_step = 71
    helpers = {r["id"] for r in cp["data"]["actors"] if r["role"] == "FamilyHelperAgent"}
    for day in DAYS:
        stream = defaultdict(list)
        expected = ENV[ARMS[0] if day == 7 else arm]
        fixtures = {}
        for h in range(24):
            path = run / arm / "main" / f"D{day}-{h:02}"
            if not (path / "complete.json").exists():
                continue
            step = (day - 1) * 24 + h
            ensure(step == last_step + 1, "Gap in committed hours for " + arm)
            done, targets = checked_files(path, arm, day, h, "main", before, ids)
            ensure(
                done.get("evidence_mode", design["evidence_mode"]) == design["evidence_mode"],
                "An hour came from the other evidence mode",
            )
            ensure(
                {"target.json", "exchanges.jsonl"} <= set(done["artifacts"])
                and all(_file_digest(path / name) == sha for name, sha in done["artifacts"].items()),
                "Committed artifact changed",
            )
            before, last_step = done["after_sha256"], step
            for hour, label, phase in (
                (0, "before", "before"),
                (9, "preoffer", "preoffer"),
                (23, "after", "end"),
            ):
                if h == hour:
                    name = f"psychology-{label}.json"
                    ensure(name in done["artifacts"], f"Missing {name} receipt")
                    append_snapshots(tables, path / name, seed, arm, day, phase, ids)
                    if day == 4 and h == 0:
                        current = read(path / name)
                        ensure(
                            current == matched.setdefault("D4_before", current),
                            "Postfork preassignment states differ",
                        )
            if h == 0:
                env = read(path / "environment.json")
                ensure(
                    "environment.json" in done["artifacts"]
                    and env["environment"] == expected
                    and (env["arm"], env["day"]) == (arm, day),
                    "World intervention or restoration differs",
                )
            if h == 9:
                ensure("fixture.json" in done["artifacts"], "Missing published-task receipt")
                fixtures = index_residents(read(path / "fixture.json"), ids, "Missing assigned focal task")
                for i, f in fixtures.items():
                    conditions = fixture_features(f, i, day, expected)
                    ensure(
                        conditions == matched.setdefault((day, i), conditions),
                        "Scheduled opportunities differ across worlds",
                    )
                    if day == 7:
                        current = common_offer_conditions(f)
                        ensure(
                            current == matched.setdefault(("D7_external", i), current),
                            "Unmatched final-day task or help conditions",
                        )
            residents = people_rows(path, day, h, ids, helpers, source_hash=design["source_sha256"])
            if meter is not None:
                meter.verify_lane(path, arm, day, h, "main", residents)
            link_lane(path, residents, day, h, arm, offline)
            for i, events in residents.items():
                key = dict(seed=seed, arm=arm, person=ids[i], day=day, hour=h)
                wire = verified_environment(events, expected)
                for module, n in wire.items():
                    tables["environment"].append(dict(**key, module=module, requests=n, **expected))
                # Focal scorer re-validates the intact Plan chain and actual matching task, helper and draws.
                if h >= 9:
                    r = inspect_hour(events, targets[i]["goal_state"], fixtures[i], h, {}, seed)
                    stream[i].append(r)
                    tables["focal_hours"].append({**key, **r})
                read_hour(events, key, targets[i], prior[i], tables)
        for i, rs in stream.items():
            complete_window = len(rs) == 15
            base = dict(seed=seed, arm=arm, person=ids[i], day=day)
            tables["first_contact"].append({**base, **first_contact(rs, day, complete_window)})
            tables["focal_daily"].append(dict(**base, complete_window=complete_window, **cumulative(rs)))
    if last_step == 167:
        from run_clinic_delay_week import load_resume

        resume = load_resume(run / arm / "resume.json.gz")
        ensure(
            resume["sha256"] == before and resume["receipt"] == read(run / arm / "main/D7-23/complete.json"),
            "Final world checkpoint differs from the committed final hour",
        )
    return last_step, before


def read_run(tables, run, design, bundle, audit_file, database):
    seed = design["seed"]
    ids = {r["agent_id"]: f"P{r['selected_rank']:02}" for r in design["cohort"]}
    ensure(
        ids and len(ids) == len(design["cohort"]) == len(set(ids.values())),
        "Swapped or duplicate study resident",
    )
    source = Path(design["source_run"]) if design.get("source_run") else None
    cert = Path(design["certificate_dir"]) if design.get("certificate_dir") else None
    profiles = load_profiles(audit_file, design["cohort"], source)
    devices = {ids[r["agent_id"]]: r["device_id"] for r in design["cohort"]}
    ref = (
        (source / "inputs/replay.csv")
        if source and (source / "inputs/replay.csv").is_file()
        else bundle_file(bundle, "*_reference_hourly_bundle_day1_3.csv")
    )
    heldout = bundle_file(bundle, "*_validation_hourly_bundle_day4_7.csv")
    sums = Path(bundle) / "SHA256SUMS"
    if sums.is_file():
        known = {
            line.split(None, 1)[1].strip(): line.split(None, 1)[0] for line in sums.read_text().splitlines()
        }
        ensure(
            known.get(heldout.name) == _file_digest(heldout), "Held-out hours differ from their release hash"
        )
    raw, history = exposure_inputs(ref, heldout, set(devices.values()))
    if design.get("replay_inputs_sha256"):
        ensure(
            _file_digest(ref) == design["replay_inputs_sha256"],
            "Reference file differs from the frozen study design",
        )
    info = dict(
        seed=seed,
        evidence_mode=design["evidence_mode"],
        assigned_people=len(ids),
        run=str(run),
        prefix_source=str(source) if source else None,
        certified_prefix_hours=0,
        complete=False,
        committed_branch_hours={},
        expected_unique_person_hours=len(ids) * (72 + 3 * 96),
        reference_sha256=_file_digest(ref),
        heldout_sha256=_file_digest(heldout),
        profile_audit_sha256=_file_digest(audit_file),
    )
    if (run / "design.json").is_file():
        ensure(
            design["protocol"] == "formal-seven-day-v1"
            and design["arms"] == list(ARMS)
            and list(design["steps"]) == list(STEPS)
            and list(design["offer_steps"]) == list(OFFER_HOURS),
            "Directory is not the registered seven-day study",
        )
        info.update(design_sha256=_file_digest(run / "design.json"), source_sha256=design["source_sha256"])
        ensure(
            _file_digest(run / "experiment_source.zip") == design["source_sha256"],
            "Branch source archive changed",
        )
        ensure(
            source
            and cert
            and _file_digest(cert / "prefix-provenance.json") == design["prefix_provenance_sha256"],
            "Certified prefix provenance differs from the registered branch origin",
        )
    start = len(tables["hours"])
    prior, cp = (
        read_prefix(tables, seed, ids, source, cert, info, database)
        if source and cert
        else ({i: {} for i in ids}, None)
    )
    if any((run / arm).is_dir() for arm in ARMS):
        ensure(
            cp and (run / "design.json").is_file() and cp["sha256"] == design["day3_sha256"],
            "Branch has no matching certified native prefix",
        )
        subset = {k: cp["data"][k] for k in ("actors", "engine", "worker", "experiment_rng")}
        ensure(
            _digest(subset) == design["day3_world_sha256"],
            "Branch initial checksum is not the certified common world",
        )
        actor_ids = {r["id"] for r in cp["data"]["actors"]}
        meter = (
            ProviderAccounting(run, cert / "answers.jsonl", actor_ids)
            if design["evidence_mode"] == "production"
            else None
        )
        matched, ends = {}, {}
        offline = offline_answers(run) if meter is None else None
        for arm in ARMS:
            last, ends[arm] = read_branch(tables, run, design, cp, ids, arm, prior, matched, meter, offline)
            info["committed_branch_hours"][arm] = (last - 71) * len(ids)
        if meter is not None:
            info["branch_provider"] = dict(
                physical_states=dict(meter.totals),
                confirmed_tokens=dict(meter.usage),
                matched_logical_origins=dict(meter.origins),
                pending_attempts=meter.unconfirmed,
            )
        if (run / "run-complete.json").is_file():
            complete = read(run / "run-complete.json")
            ensure(
                all(n == 96 * len(ids) for n in info["committed_branch_hours"].values())
                and complete["design_sha256"] == info["design_sha256"]
                and complete["evidence_mode"] == design["evidence_mode"]
                and complete["final_state_sha256"] == ends
                and complete["unique_person_hours"] == len(ids) * 360
                and complete["day7_equal_offer_conditions_sha256"]
                == _digest([matched["D7_external", i] for i in ids]),
                "Completion receipt disagrees with the final worlds, hours or Day 7 exposure",
            )
            info["complete"] = True
            if meter is not None:
                info["branch_provider"] = meter.result()
                ensure(
                    meter.totals["sent"] == complete["transport"]["http_attempts"]
                    and meter.usage["total_tokens"] == complete["transport"]["total_tokens"],
                    "Independent physical accounting differs from completion receipt",
                )
    info["observed_unique_person_hours"] = len(tables["hours"]) - start
    add_phone(tables, seed, devices, start, raw, history)
    return info, profiles
