"""Score the registered seven-day experiment or a separately marked offline rehearsal."""

import argparse
from collections import defaultdict
import csv
import hashlib
import json
import os
from pathlib import Path
import shlex
import sys
from tempfile import TemporaryDirectory

from experiment_cohort import AUDIT_27, DATA_27
from formal_week_analysis.archive import bundle_file, csv_rows, read_run
from formal_week_analysis.evidence import ensure
from formal_week_analysis.plots import figures
from formal_week_analysis.report import render
from formal_week_analysis.statistics import daily_tables, effects, phone_summaries, policy_summaries

ROOT = Path(__file__).resolve().parents[2]
MODES = ("production", "offline_rehearsal")
DICTIONARY = {
    "person_day": "已提交小时的观察次数。全天无已提交小时时计数为空。每日机会按新发布去重，重试另计进入。",
    "world_day": "按世界和种子分别累计。成功率分母为实际开始操作。共同回放每种子只计一次。",
    "reliability": "有效计划、任务记录完整、进入后的结算、技术缺失及未提交。在共同回放期计划有效率不适用。",
    "hours": "原生居民时钟、行为最小计数、模型计划以及技术状态。缺失行动不会记作失败或回避。",
    "first_contact": "逐日焦点任务的发布与首次可办理时点。首次行为须有可见菜单且早先候选时点可核对。",
    "focal_daily": "每个发布机会截至23时的累计已观察动作、终了账本状态及可判定性。重试可以重复发生。",
    "focal_hours": "每个焦点任务的发布至当日结束逐小时证据，含策略原始分数、抽样、支持和实际操作。",
    "decision_chain": "一般及正式任务的原生轨迹、源请求摘要、行动、结算及进入后续记忆的经历编号。",
    "memory_reads": "已实际发出的四类初始请求，逐条核验前一天结算事实。提供请求摘要与经历编号。",
    "psychology": "原生快照。六个任务领域自我效能等权平均。原始数字情绪成员分别保留。",
    "domain_efficacy": "按人物、时点与原生办事领域细分的自我效能原值。",
    "snapshot_index": "原生心理与记忆快照的私有路径及指纹。完整情境、经历和表述保存在原始档案中。",
    "phone_hours": "前三天回放与后四天模拟分别标记。真实观测和同钟点习惯按设备绑定，技术失败保持空值。",
    "phone_coverage": "每个世界与个人，各种记录覆盖状态下真实、模拟及习惯的暴露强度和主类别误差。",
    "paired_person": "每人世界间差，先在相同种子配对，再在人物内对配对种子等权。",
    "paired_effects": "人物等权的方向、效应量和以人物为单位的95%描述性重采样区间。",
    "subgroups": "第7天分别按年龄、既定合成数字经验、既定合成家庭联系等级描述。",
    "age60_person_day": "登记年龄≥60岁者的逐日行为及覆盖，保持同一人物编号。",
    "age60_psychology": "登记年龄≥60岁者的初始、任务前及日末状态。",
    "strategy_summary": "逐日分别列原始LLM评分、模型归一化概率、规则概率、最终概率、实际抽样/行动计数及比例。",
    "environment": "实际请求中的环境参数核验按居民、钟点与模块记录。",
    "profiles": "登记年龄与性别、合成数字经验、家庭背景及分层。原始设备标识保存在私有绑定清单。",
}


def read(path):
    return json.loads(path.read_bytes())


def design_for(path, args):
    if (path / "worlds/design.json").is_file():
        path = path / "worlds"
    if (path / "design.json").is_file():
        design = read(path / "design.json")
        for attr, name in ((args.seed, "seed"), (args.mode, "evidence_mode")):
            ensure(attr is None or attr == design[name], "Command line conflicts with frozen evidence")
        return path, design
    ensure(
        len(args.runs) == 1 and args.mode and args.seed and args.blocked_reason,
        "An incomplete run without a design needs --seed, --mode and --blocked-reason",
    )
    source = args.prefix_source
    certificate = args.certificate_dir
    cfg = (
        read(source / "resolved_config.json")
        if source and (source / "resolved_config.json").is_file()
        else {}
    )
    if cfg:
        ensure(int(cfg["settings"]["EXP_SEED"]) == args.seed, "Prefix source seed differs")
    roster = cfg.get("cohort")
    if not roster and certificate and (certificate / "bindings.json").is_file():
        roster = [
            dict(
                agent_id=r["agent_id"],
                selected_rank=r["selected_rank"],
                profile_id=r["agent_id"],
                device_id=r["device_id"],
            )
            for r in read(certificate / "bindings.json")
        ]
    if not roster:
        ensure(args.mode == "production", "An unfinished rehearsal needs its native roster")
        roster = [
            dict(
                agent_id=int(r["selected_rank"]),
                selected_rank=int(r["selected_rank"]),
                profile_id=int(r["selected_rank"]),
                device_id=r["device_id"],
            )
            for r in csv_rows(bundle_file(args.bundle, "*_selected_devices.csv"))
        ]
    return path, dict(
        seed=args.seed,
        evidence_mode=args.mode,
        cohort=roster,
        source_run=str(source.resolve()) if source else None,
        certificate_dir=str(certificate.resolve()) if certificate else None,
    )


def write_csv(path, rows):
    fields = list(dict.fromkeys(k for r in rows for k in r))

    def cell(value):
        if isinstance(value, (dict, list, tuple)):
            return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        if isinstance(value, bool):
            return int(value)
        return value

    with path.open("w", encoding="utf-8-sig", newline="") as fp:
        writer = csv.DictWriter(fp, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        for r in rows:
            writer.writerow({k: cell(v) for k, v in r.items()})


def json_write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def analyze(args):
    sources = [design_for(p.expanduser().resolve(), args) for p in args.runs]
    modes = {d["evidence_mode"] for _, d in sources}
    ensure(len(modes) == 1 and modes.issubset(MODES), "Formal and offline evidence must be scored separately")
    mode = modes.pop()
    seeds = [d["seed"] for _, d in sources]
    ensure(set(seeds) <= {101, 102, 103} and len(seeds) == len(set(seeds)), "Unexpected or duplicated seed")
    tables = defaultdict(list)
    profiles, rosters, stats = {}, {}, []
    for path, design in sorted(sources, key=lambda x: x[1]["seed"]):
        info, pp = read_run(tables, path, design, args.bundle, args.profile_audit, args.database)
        ensure(not profiles or pp == profiles, "Different people or profiles across paired seeds")
        ensure(
            mode != "production" or len(pp) == 27, "Production experiment requires all 27 assigned profiles"
        )
        profiles = pp
        rosters[design["seed"]] = sorted(pp)
        stats.append(info)
    tables["profiles"] = list(profiles.values())
    daily_tables(tables, rosters)
    effects(tables, profiles)
    phone_summaries(tables)
    policy_summaries(tables)
    aged = {n for n, p in profiles.items() if p["age"] >= 60}
    tables["age60_person_day"] = [r for r in tables["person_day"] if r["person"] in aged]
    tables["age60_psychology"] = [r for r in tables["psychology"] if r["person"] in aged]
    info = dict(
        protocol="formal-seven-day-v1",
        evidence_mode=mode,
        seeds=stats,
        independent_people=len(profiles),
        registered_age_60_or_more=sorted(aged),
        pending_registered_seeds=sorted({101, 102, 103} - set(seeds)),
        blocked_reason=args.blocked_reason,
        expected_plan_validity=0.95,
        bootstrap=dict(unit="person", seed=20261129, resamples=4000),
        table_dictionary=DICTIONARY,
        table_rows={k: len(v) for k, v in tables.items()},
    )
    if args.budget_db:
        ensure(mode == "production", "Offline rehearsals cannot include production cost receipts")
        from agentsociety.llm.formal_budget import budget_status

        info["budget"] = budget_status(args.budget_db)
    return info, tables


def publish(out, info, tables, command, reason):
    out = out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out, prefix=".formal-analysis-") as directory:
        staging = Path(directory)
        for name, rows in sorted(tables.items()):
            if not rows:
                continue
            write_csv(staging / (name + ".csv"), rows)
        files = [p.name for p in staging.iterdir()]
        plots = figures(
            tables, staging / "figures", info["evidence_mode"], all(s["complete"] for s in info["seeds"])
        )
        info["figures"] = [p for _, p in plots]
        info["scoring_command"] = command
        scorer = Path(__file__)
        info["scoring_source_sha256"] = {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in [scorer, scorer.with_name("score_clinic_delay_week.py"),
                      scorer.with_name("score_clinic_formation_worlds.py"),
                      *sorted((scorer.parent / "formal_week_analysis").glob("*.py"))]
        }
        json_write(staging / "summary.json", info)
        (staging / "report.md").write_text(
            render(info, tables, plots, command, reason, files), encoding="utf-8"
        )
        generated = sorted(str(p.relative_to(staging)) for p in staging.rglob("*") if p.is_file())
        manifest = out / "analysis-files.json"
        old = read(manifest) if manifest.is_file() else []
        for name in generated:
            dest = out / name
            dest.parent.mkdir(exist_ok=True)
            (staging / name).replace(dest)
        # Only obsolete files created by an earlier invocation of this scorer may be removed.
        for name in set(old) - set(generated):
            path = (out / name).resolve()
            if out in path.parents and path.is_file():
                path.unlink()
        json_write(staging / "analysis-files.json", generated)
        (staging / "analysis-files.json").replace(manifest)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--runs", type=Path, nargs="+", required=True, help="Seed folder(s) or their worlds/ subdirectories"
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--bundle", type=Path, default=DATA_27, help="Device release with post-run evaluation file"
    )
    parser.add_argument("--profile-audit", type=Path, default=AUDIT_27)
    parser.add_argument(
        "--database",
        type=Path,
        default=ROOT / "agentsociety_data/sqlite.db",
        help="Native SQLite prefix attempt archive",
    )
    parser.add_argument("--budget-db", type=Path, help="Shared formal cost ledger")
    parser.add_argument("--prefix-source", type=Path, help="Native run when blocked before design.json")
    parser.add_argument("--certificate-dir", type=Path, help="Prefix folder when blocked before design.json")
    parser.add_argument("--seed", type=int, choices=(101, 102, 103))
    parser.add_argument("--mode", choices=MODES)
    parser.add_argument("--blocked-reason", help="Observed reason for stopping an incomplete run")
    args = parser.parse_args(argv)
    os.umask(0o077)
    info, tables = analyze(args)
    command = shlex.join(
        [sys.executable, str(Path(__file__).resolve()), *(sys.argv[1:] if argv is None else argv)]
    )
    publish(args.output, info, tables, command, args.blocked_reason)
    print(args.output.resolve() / "report.md")


if __name__ == "__main__":
    main()
