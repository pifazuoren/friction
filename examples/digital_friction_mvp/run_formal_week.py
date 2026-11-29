"""Rehearse and run the prespecified 27-resident campaign in seed order."""
import argparse
from collections import Counter
import fcntl
from getpass import getpass
import json
import os
from pathlib import Path
import subprocess
import sys

from experiment_cohort import AUDIT_27, DATA_27, PROFILES_27
from formal_week_prefix import file_sha, persist, seal


EXAMPLE = Path(__file__).resolve().parent
ROOT = EXAMPLE.parents[1]
SEEDS = (101, 102, 103)
COMMON = ("--scheduled-login", "--scheduled-login-scenario", "urgency_tomorrow", "--hourly-intention-mode",
          "opportunity_v1", "--needs-sees-actionable-tasks", "--task-phone-policy", "separate",
          "--goal-continuity", "persistent", "--pending-review-policy", "event_v1", "--hourly-confidence-contract",
          "annotate_v1", "--hourly-evidence", "full", "--free-hour-history", "hybrid", "--llm-concurrency", "3")


def run(script, args, log, env):
    log.parent.mkdir(parents=True, exist_ok=True)
    command = [sys.executable, str(EXAMPLE / script), *map(str, args)]
    print(f"{script}  →  {log}", flush=True)
    with log.open("a", encoding="utf-8") as stream:
        print(json.dumps(command, ensure_ascii=False), file=stream, flush=True)
        subprocess.run(command, cwd=ROOT, env=env, stdout=stream, stderr=subprocess.STDOUT, check=True)


def read(path):
    return json.loads(path.read_bytes())


def quality(worlds):
    """The advance-to-next-seed gate uses technical coverage, independent of the action."""
    final = read(worlds / "run-complete.json")
    design = read(worlds / "design.json")
    ids = {p["agent_id"] for p in design["cohort"]}
    result = {}
    for arm in design["arms"]:
        slots = sorted((worlds / arm / "main").glob("D*-*/complete.json"))
        if len(slots) != 96:
            raise ValueError(f"Expected 96 committed hours for {arm}")
        ok, low, errors = Counter(), Counter(), Counter()
        fixtures = set()
        for path in slots:
            receipt = read(path)
            day, hour = receipt["day"], receipt["hour"]
            directory = path.parent
            if receipt["arm"] != arm or directory.name != f"D{day}-{hour:02}":
                raise ValueError("Committed hour does not match the requested branch")
            target = directory / "target.json"
            if file_sha(target) != receipt["artifacts"]["target.json"]:
                raise ValueError("Unverified hourly target")
            rows = read(target)
            if len(rows) != len(ids) or {r["id"] for r in rows} != ids:
                raise ValueError("Missing or duplicate resident clock")
            if hour == 9:
                file = directory / "fixture.json"
                published = read(file)
                if (file_sha(file) != receipt["artifacts"]["fixture.json"] or len(published) != len(ids) or
                        {r["agent_id"] for r in published} != ids):
                    raise ValueError("Missing or duplicate formal task opportunity")
                fixtures.update((day, r["agent_id"]) for r in published)
            for r in rows:
                person = r["id"]
                history, failures = r["rollout_history"], r["rollout_errors"]
                if (len(history) > 1 or len(failures) > 1 or (history and failures) or
                        any(x.get("uses_validation_data") for x in history)):
                    raise ValueError("Ambiguous hourly output or data leakage")
                if history:
                    if (history[0]["talkingdata_day"], history[0]["hour"]) != (day, hour):
                        raise ValueError("Hourly decision assigned to another clock")
                    ok[person] += 1
                    low[person] += int(bool(history[0].get("low_confidence")))
                else:
                    errors[person] += 1
        if len(fixtures) != len(ids) * 4:
            raise ValueError("Expected four separate daily task opportunities per person")
        result[arm] = dict(denominator=len(ids)*96, valid=sum(ok.values()), technical_missing=sum(errors.values()),
                           valid_rate=sum(ok.values())/(len(ids)*96), low_confidence_accepted=sum(low.values()),
                           opportunities_published=len(fixtures), people={f"P{i:02}": dict(valid=ok[i],
                           denominator=96, technical_missing=errors[i], valid_rate=ok[i]/96) for i in sorted(ids)})
    if final["postprefix_person_hours"] != 3 * 96 * len(ids):
        raise ValueError("Incorrect total of committed branch hours")
    return dict(worlds=result, required_world_validity=0.95, passed=all(x["valid_rate"] >= 0.95 for x in result.values()))


def locate_source(parent, cert):
    group = read(cert / "day3.json")["data"]["parent_group"]
    source = parent / group
    if source.parent != parent or not (source / "resolved_config.json").is_file():
        raise ValueError("Cannot locate the native source run for the checkpoint")
    return source


RUNTIME_PATHS = (
    "packages/agentsociety/agentsociety/llm", "examples/digital_friction_mvp/proto",
    *("examples/digital_friction_mvp/" + name + ".py" for name in (
        "main", "world_runner", "config_runtime", "experiment_cohort", "run_social_memory_week",
        "certify_clinic_prefix", "clinic_delay_transport", "clinic_formation_intervention",
        "clinic_formation_prompt", "run_clinic_delay_week", "run_clinic_formation_worlds",
        "formal_week_intervention", "formal_week_prefix", "formal_week_fixture", "formal_week_budget",
        "run_formal_week_worlds", "run_formal_week")),
)


def git(*args):
    env = dict(os.environ)
    env.pop("GIT_CONFIG_COUNT", None)
    return subprocess.check_output(["git", *args], cwd=ROOT, env=env, text=True).strip()


def verify_runtime(revision):
    if git("diff", "--name-only", revision, "--", *RUNTIME_PATHS) or git(
            "ls-files", "--others", "--exclude-standard", "--", *RUNTIME_PATHS):
        raise ValueError("Commit the formal runtime or restore the frozen source before continuing")


def run_seed(root, seed, mode, env):
    live = mode == "production"
    count = 27 if live else 2
    folder = root / (f"seed-{seed}" if live else "rehearsal")
    cert, native, worlds = folder / "prefix", folder / "native", folder / "worlds"
    budget = root / "budget.sqlite"
    env = dict(env, FRICTION_FORMAL_PREFIX_MODE=mode)
    opts = ["--agents", count, "--data-dir", DATA_27, "--profiles", PROFILES_27, "--experiment-seed", seed,
            "--paired-environment-seed", seed, "--output-dir", native, *COMMON]
    if not (cert / "day3-prefix-check.json").is_file():
        check_env = dict(env)
        check_env.pop("FRICTION_FORMAL_PREFIX_MODE")
        run("run_social_memory_week.py", ["--check", "--days", 7, *opts], folder/"native-preflight.log", check_env)
        guard = ["--formal-budget-db", budget] if live else []
        run("run_social_memory_week.py", ["--clinic-prefix", cert, *opts, *guard], folder/"prefix.log", env)
    source = locate_source(native, cert)
    provenance = seal(source, cert, mode)
    args = [worlds, "--source-run", source, "--certificate-dir", cert, "--agents", count, "--seed", seed]
    if live:
        args += ["--budget-db", budget]
    run("run_formal_week_worlds.py", ["check", *args], folder/"world-check.log", env)
    if not (worlds / "run-complete.json").is_file():
        run("run_formal_week_worlds.py", ["run" if live else "rehearse", *args], folder/"worlds.log", env)
    scores = quality(worlds)
    persist(folder/"technical-acceptance.json", dict(seed=seed, mode=mode, prefix=provenance, **scores))
    print(f"{mode} seed {seed}: technical acceptance {scores['passed']}", flush=True)
    return scores["passed"]


def campaign(root, action, seeds):
    os.umask(0o077)
    root = root.expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, HF_HUB_OFFLINE="1", NO_PROXY="127.0.0.1,localhost", PYTHONUNBUFFERED="1")
    for key in list(env):
        if key.lower() in {"http_proxy", "https_proxy", "all_proxy"}:
            env.pop(key)
    with (root/"campaign.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if action == "rehearse":
            env.pop("ZHIPUAI_API_KEY", None)
            env["LLM_API_KEY"] = "offline-rehearsal"
            if not run_seed(root, 101, "offline", env):
                raise ValueError("The no-provider rehearsal did not reach the technical threshold")
            return
        offline = read(root/"rehearsal"/"technical-acceptance.json")
        if not offline["passed"] or offline["mode"] != "offline":
            raise ValueError("Incomplete offline rehearsal")
        run("formal_week_budget.py", ["prepare", "--database", root/"budget.sqlite"], root/"budget.log", env)
        manifest_path = root/"frozen-protocol.json"
        revision = read(manifest_path)["revision"] if manifest_path.exists() else git("rev-parse", "HEAD")
        verify_runtime(revision)
        fixed = dict(revision=revision, seeds=list(SEEDS), profiles_sha256=file_sha(PROFILES_27),
                     audit_sha256=file_sha(AUDIT_27), data_manifest_sha256=file_sha(DATA_27/"talkingdata_elderly_27_manifest.json"),
                     native_options=list(COMMON), study="27 residents, common D1–3; assigned worlds D4–6; common D7",
                     analysis_unit="same resident across worlds", technical_gate=">=95% valid resident-hours in each world")
        persist(manifest_path, fixed)
        key = env.get("ZHIPUAI_API_KEY") or env.get("LLM_API_KEY") or getpass("智谱 API Key（隐藏输入）：")
        if not key.strip():
            raise ValueError("A model credential is required")
        env["ZHIPUAI_API_KEY"] = env["LLM_API_KEY"] = key.strip()
        for seed in seeds:
            verify_runtime(revision)
            if seed != 101:
                prev = read(root/f"seed-{seed-1}"/"technical-acceptance.json")
                if not prev["passed"] or prev["mode"] != "production":
                    raise ValueError("Previous formal seed did not reach the technical threshold")
            if not run_seed(root, seed, "production", env):
                print(f"Seed {seed} missed the technical threshold; subsequent seeds remain pending.", flush=True)
                return


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=("rehearse", "run"))
    cli.add_argument("root", type=Path)
    cli.add_argument("--seeds", type=int, nargs="+", choices=SEEDS, default=list(SEEDS))
    args = cli.parse_args()
    if args.seeds != sorted(set(args.seeds)):
        cli.error("Use each prespecified seed once, in ascending order")
    campaign(args.root, args.action, args.seeds)
