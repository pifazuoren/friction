"""Generate the Chinese report from the same rows as the downloadable tables."""

from collections import Counter
from statistics import mean

from formal_week_analysis.statistics import ACTIONS_ZH, ARM_ZH, grouped
from score_clinic_formation_worlds import ARMS


def fmt(value, scale=1, tail=""):
    return "—" if value is None else f"{value * scale:.1f}{tail}"


def render(info, tables, plots, command, blocked, files):
    mode = info["evidence_mode"]
    live = mode == "production"
    people = sorted(r["person"] for r in tables["profiles"])
    n = len(people)
    age60 = [r["person"] for r in tables["profiles"] if r["age"] >= 60]
    title = "七天三世界正式实验" if live else "七天三世界离线演练"
    lines = [f"# {title}", ""]
    observed = sum(r["observed_unique_person_hours"] for r in info["seeds"])
    completed = [str(r["seed"]) for r in info["seeds"] if r["complete"]]
    if not live:
        lines += [
            "**本报告只验收确定性离线回答、世界分叉和评分程序。所有图表均为演练输出，不能用于判断中老年人的行为或正式模型的倾向。**",
            "",
        ]
    if not completed:
        lines += [
            "**尚无种子完成七天三个世界。** 已提交记录见下表。统一环境效应的解释需要同时取得同一人物在各世界的可比较观测。",
            "",
        ]
    if blocked:
        lines += [f"运行记录给出的停止原因是{blocked}。", ""]
    if observed == 0:
        lines += [
            "当前用于统计的已认证完整居民小时为 **0**。暂无已认证的行为、跨日记忆及第 7 天配对效应。",
            "",
        ]
    for run in info["seeds"]:
        partial = run.get("uncertified_prefix_snapshots", ())
        if partial:
            lines += [
                f"种子 {run['seed']} 已保存 {len(partial)} 个原生快照时点（{'、'.join(x['name'] for x in partial)}），三天逐时回放认证尚未完成。",
                "",
            ]
    lines += [
        "## 运行覆盖与研究对象",
        "",
        "| 种子 | 完成七天 | 共同回放居民小时 | 基准居民小时 | 高摩擦低辅助居民小时 | 低摩擦高辅助居民小时 | 已提交 / 应有 |",
        "|---:|:---:|---:|---:|---:|---:|---:|",
    ]
    for row in info["seeds"]:
        hs = row["committed_branch_hours"]
        lines.append(
            f"| {row['seed']} | {'是' if row['complete'] else '否'} | {row['certified_prefix_hours']} | "
            + " | ".join(str(hs.get(a, 0)) for a in ARMS)
            + f" | {row['observed_unique_person_hours']} / {row['expected_unique_person_hours']} |"
        )
    lines += [
        "",
        f"本报告覆盖 {n} 位既定画像，其中登记年龄 ≥60 岁的有 {len(age60)} 位（{'、'.join(age60) or '无'}）。实际参与者单位是人物。不同种子重复运行相同人物，前三天每个种子只计一次。",
        "",
        "年龄、性别与前三天 App 日志来自登记设备。教育、职业、性格、数字经验、视力、诈骗经历和家庭背景来自既定合成画像。心理状态使用原生公式初始化，任务经历随模拟产生。这些半合成智能体支持对模型机制的观察，不能据此估计真实人群的干预效果。",
        "",
        "第 4–6 天每天 09 时分别发布检验预约、门诊复诊及另一项已完成检查的报告查询。第 7 天三个世界恢复基准环境后发布同一项社区上门用电安全检查服务券，可于当天 23 时结束前办理。各日需求独立，允许居民照常用手机、暂缓、预约或放弃。",
        "",
        "## 计划、任务记录与技术缺失",
        "",
        "前三天为设备回放，缺少逐小时自主 Plan 这一测量环节。分叉后每人每世界计划 96 小时。有效率按已提交小时中原生接受的计划计算，同时列出尚未提交的小时。任务记录完整要求取得可判断的任务选择，已进入办理时还要取得匹配的最终结算。技术缺失按实际失败小时计，同一小时只计一次。95% 为计划有效率的技术参考线。",
        "",
        "| 种子 | 世界 | 已提交 / 计划 | 有效 Plan | 任务记录完整 | 技术缺失 | 已提交计划达95%的居民 / 有计划记录的居民 |",
        "|---:|---|---:|---:|---:|---:|---:|",
    ]
    rel = tables["reliability"]
    for r in rel:
        if r["person"] != "ALL" or r["arm"] == "common":
            continue
        person = [
            p
            for p in rel
            if p["person"] != "ALL" and p["seed"] == r["seed"] and p["arm"] == r["arm"] and p["plan_hours"]
        ]
        passed = sum(bool(p["meets_95pct_observed"]) for p in person)
        lines.append(
            f"| {r['seed']} | {ARM_ZH[r['arm']]} | {r['committed_hours']} / {r['expected_hours']} | {fmt(r['valid_plan_rate'], 100, '%')} | {fmt(r['task_record_rate'], 100, '%')} | {fmt(r['technical_missing_rate'], 100, '%')} | {passed} / {len(person)} |"
        )
    if "person_day.csv" in files:
        lines += [
            "",
            "逐人逐日表保留机会、进入判断、自主开始、发出求助、获得帮助、获助后操作、暂缓、约定稍后办理、明确放弃、未尝试回避、中途退出、成功及失败。失败包括独立操作失败及获助后失败。中途退出另列。获得帮助以帮助者实际回复和原生送达状态核对，计次保留重复操作。[逐人逐日表](person_day.csv) · [各世界及逐人质量表](reliability.csv)",
        ]
    if observed:
        lines += ["", "## 已观察到的行动", ""]
        lines += [
            "下表汇总已提交居民小时发生的全部任务。每个机会发布一次，同一机会可多次进入办理。成功率以实际开始操作的次数为分母。",
            "",
            "| 种子 | 世界 | 新机会 | 进入 | 自主开始 | 求助 / 获助 | 获助后开始 | 暂缓 / 预约 / 放弃 | 未试回避 / 中退 | 成功 / 实际开始 | 成功率 |",
            "|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for (s, a), rows in grouped(tables["hours"], ("seed", "arm")).items():
            c = Counter()
            for r in rows:
                c.update(
                    {
                        k: r[k]
                        for k in (
                            "opportunities",
                            "entered",
                            "independent_start",
                            "help_sent",
                            "help_delivered",
                            "assisted_start",
                            "left_pending",
                            "scheduled_defer",
                            "explicit_drop",
                            "lower_avoid",
                            "midway_exit",
                            "success",
                            "operation_started",
                        )
                    }
                )
            frac = c["success"] / c["operation_started"] if c["operation_started"] else None
            lines.append(
                f"| {s} | {ARM_ZH[a]} | {c['opportunities']} | {c['entered']} | {c['independent_start']} | {c['help_sent']} / {c['help_delivered']} | {c['assisted_start']} | {c['left_pending']} / {c['scheduled_defer']} / {c['explicit_drop']} | {c['lower_avoid']} / {c['midway_exit']} | {c['success']} / {c['operation_started']} | {fmt(frac, 100, '%')} |"
            )
    period = [
        r
        for r in tables["paired_effects"]
        if r["period"] == "D4_6_offer_days"
        and r["subgroup"] == "all"
        and r["metric"] in ("independent_start", "help_sent", "lower_avoid", "success")
        and r["from_arm"] == ARMS[0]
    ]
    if period:
        lines += [
            "",
            "第 4–6 天每位居民有三个按日发布的焦点机会。下表先求每人三个机会中出现各行为的天数比例，再计算目标世界减基准世界的配对差。",
            "",
            "| 目标世界 | 行为 | 可配对居民 | 平均差（百分点） | 95%人物重采样区间 |",
            "|---|---|---:|---:|---:|",
        ]
        for r in period:
            ci = f"{fmt(r['ci95_low'])} 至 {fmt(r['ci95_high'])}" if r["ci95_low"] is not None else "—"
            lines.append(
                f"| {ARM_ZH[r['to_arm']]} | {ACTIONS_ZH[r['metric']]} | {r['n_people']} | {fmt(r['mean_change'])} | {ci} |"
            )
    first = [r for r in tables["first_contact"] if r["day"] == 7]
    lines += ["", "## 第 7 天统一环境", ""]
    if first:
        lines += [
            "逐人核对正式发布小时和第一次出现在可办理菜单的小时。缺少前一时段暴露证据、任务未进入菜单、模型请求失败分别标记。未尝试回避仅取结算中的显式回避。暂缓与继续日常活动单独记录。",
            "",
            "| 种子 | 世界 | 已到发布时点 | 可判定首次行为 | 自主开始 | 发出求助 | 暂缓 | 未试回避 | 中退 | 成功 |",
            "|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for (s, a), rs in grouped(first, ("seed", "arm")).items():
            cells = []
            for k in (
                "independent_start",
                "help_sent",
                "left_pending",
                "lower_avoid",
                "midway_exit",
                "success",
            ):
                vs = [r[k] for r in rs if r[k] is not None]
                cells.append(f"{sum(vs)}/{len(vs)}" if vs else "—")
            lines.append(
                f"| {s} | {ARM_ZH[a]} | {len(rs)} | {sum(r['contact_status'] == 'observed' for r in rs)} | "
                + " | ".join(cells)
                + " |"
            )
        contrasts = [
            r
            for r in tables["paired_effects"]
            if r["period"] == "D7_first"
            and r["subgroup"] == "all"
            and r["metric"] in ("independent_start", "help_sent", "lower_avoid", "midway_exit")
            and r["from_arm"] == ARMS[0]
        ]
        if contrasts:
            lines += [
                "",
                "| 对比（目标减基准） | 指标 | 人物数 | 增 / 减 / 平 | 平均差（百分点） | 95%人物重采样区间 |",
                "|---|---|---:|---:|---:|---:|",
            ]
            for r in contrasts:
                ci = f"{fmt(r['ci95_low'])} 至 {fmt(r['ci95_high'])}" if r["ci95_low"] is not None else "—"
                lines.append(
                    f"| {ARM_ZH[r['to_arm']]} | {ACTIONS_ZH[r['metric']]} | {r['n_people']} | {r['positive']} / {r['negative']} / {r['unchanged']} | {fmt(r['mean_change'])} | {ci} |"
                )
        lines += [
            "",
            "逐人表同时保留 09 时的任务可见性、当时的选择和行动、第一次看见的时点、第一次可办理的时点。配对结果中的 D7_09、D7_first_visible 和 D7_first 分别对应这三个口径。[首次面对任务](first_contact.csv) · [截至当晚的焦点任务结算](focal_daily.csv)",
        ]
    else:
        lines += ["尚无已提交的第 7 天首次任务观测，跨领域迁移和既往经历的持续影响均待验证。"]
    if tables["subgroups"]:
        lines += [
            "",
            "按初始数字经验和家庭联系背景分别使用审计表预定的高、中、低等级。家庭背景是合成文字与分层标签，既定协议为每人绑定真实执行的家庭帮助者，直接帮助机会随世界配置变化。分层仅作描述，不识别家庭设定的独立因果作用。",
            "",
            f"≥60 岁组有 {len(age60)} 位。下表列第 7 天首次独立开始的已知人数。分母随技术缺失与首次暴露而变。",
            "",
            "| 种子 | 世界 | ≥60 岁 | 数字经验 低 / 中 / 高 | 家庭联系 低 / 中 / 高 |",
            "|---:|---|---:|---|---|",
        ]
        sub = [r for r in tables["subgroups"] if r["metric"] == "independent_start"]
        for (s, a), rs in grouped(sub, ("seed", "arm")).items():
            cells = {(r["subgroup"], r["level"]): f"{r['yes']}/{r['known']}" for r in rs}

            def levels(k):
                return " · ".join(cells.get((k, v), "—") for v in ("低", "中", "高"))

            lines.append(
                f"| {s} | {ARM_ZH[a]} | {cells.get(('age', '≥60'), '—')} | {levels('digital_experience_group')} | {levels('family_group')} |"
            )
        lines += ["", "[全部分层行为](subgroups.csv) · [≥60岁逐人逐日](age60_person_day.csv)"]
    lines += [
        "",
        "## 心理更新与模型参与",
        "",
        "日末快照直接读取无助感、信任、回避、数字情绪和各任务领域的自我效能。总体自我效能对原生各领域等权平均，领域原值另表保留。任务评价中的主观掌控分、最近一次 Plan 的掌控感和控制丧失题项属于不同量表，未发生相应评价时保留空值。",
        "",
        "需求、计划、任务评价、策略评分和家庭回应依实际请求及回复核对。策略规则权重与标准化后的模型分数融合，再由原生随机流抽样执行。成败与心理状态更新使用既定规则，心理差异只能说明这些机制在相应经历下产生了不同数值，不能单独证明心理形成理论。",
    ]
    if tables["decision_chain"]:
        settled = [r for r in tables["decision_chain"] if r["episode_id"]]
        hybrid = sum(r["strategy_source"] == "hybrid_blended" for r in settled)
        lines += [
            "",
            f"可追溯的结算共 {len(settled)} 次，其中 {hybrid} 次标记为规则与策略评分融合。表中分别保存原始评分、原生规则概率、归一化模型概率、最终概率、抽样值、实际执行、助人结果及心理更新。请求和经历编号可交叉查验。[决策链](decision_chain.csv) · [策略分项统计](strategy_summary.csv)",
        ]
        if any(r["day"] >= 4 for r in settled):
            lines += [
                "",
                "以自主操作为例，下表按已进入判断且有相应证据的决定汇总。模型分数、被采样概率与真正自主操作分列，三者可有不同分母。",
                "",
                "| 种子 | 世界 | 模型自主原始分均值 | 规则自主概率均值 | 最终自主概率均值 | 抽中自主 / 有抽样 | 实际自主 / 有结算 |",
                "|---:|---|---:|---:|---:|---:|---:|",
            ]
            for (s, a), rs in grouped([v for v in settled if v["day"] >= 4], ("seed", "arm")).items():
                cells = []
                for field, k, scale in (
                    ("raw_llm_scores", "attempt_self_score", 1),
                    ("rule_probabilities", "attempt_self", 100),
                    ("final_probabilities", "attempt_self", 100),
                ):
                    vs = [r[field][k] for r in rs if r.get(field) and k in r[field]]
                    cells.append(
                        (f"{mean(vs) * scale:.2f}" + ("%" if scale == 100 else "") + f" (n={len(vs)})")
                        if vs
                        else "—"
                    )
                sampled = [r for r in rs if r["sampled_strategy"]]
                solo = sum(r["operation_started"] and r["actual_action"] == "attempt_self" for r in rs)
                lines.append(
                    f"| {s} | {ARM_ZH[a]} | "
                    + " | ".join(cells)
                    + f" | {sum(r['sampled_strategy'] == 'attempt_self' for r in sampled)}/{len(sampled)} | {solo}/{len(rs)} |"
                )
    if tables["memory_reads"]:
        lines += [
            "",
            "只有实际请求的用户消息含原始经历编号、任务及一致的结算事实时，才计为经历进入了模型输入。该核对能证明信息可见，其对一次特定行动的因果作用仍待检验。",
            "",
            "| 模块 | 有前一天结算可回忆的首轮请求 | 含可核对前一天经历 |",
            "|---|---:|---:|",
        ]
        for (mod,), rows in grouped(tables["memory_reads"], ("module",)).items():
            available = [r for r in rows if r["prior_day_settled_episodes"]]
            lines.append(
                f"| {mod} | {len(available)} | {sum(r['previous_day_matches'] > 0 for r in available)} |"
            )
        lines += ["", "[真实请求与前一天经历](memory_reads.csv)"]
    lines += [
        "",
        "## 设备活动与覆盖",
        "",
        "前三天同一设备、同一钟点的暴露数中位数作为个人习惯基准，有正暴露时使用该钟点活跃日的常见主类别。第 4–7 天游离于生成路径的真实日志只在评分阶段读取。覆盖状态区分记录到活动、原始事件缺少 App 明细、无原始事件等。设备零暴露仅表示日志中未观测到活动，不能确认本人未使用手机。",
    ]
    ph = [r for r in tables["phone_coverage"] if r["person"] == "ALL"]
    if ph:
        lines += [
            "",
            "| 种子 | 世界 | 覆盖状态 | 比较小时 | 模拟 / 习惯预测正暴露 | 模拟 / 习惯暴露数绝对误差 |",
            "|---:|---|---|---:|---:|---:|",
        ]
        for (s, a, coverage), rs in grouped(ph, ("seed", "arm", "coverage_status")).items():
            v = {r["method"]: r for r in rs}
            sim, habit = v["simulated"], v["habit"]
            lines.append(
                f"| {s} | {ARM_ZH[a]} | {coverage} | {sim['compared_hours']} | {sim['predicted_positive_hours']} / {habit['predicted_positive_hours']} | {fmt(sim['exposure_mae'])} / {fmt(habit['exposure_mae'])} |"
            )
        lines += [
            "",
            "[每个人每钟点的真实、习惯和模拟记录](phone_hours.csv) · [按覆盖状态评分](phone_coverage.csv)",
        ]
    lines += [
        "",
        "## 不确定性与解释范围",
        "",
        "主要比较采用同一人物在同一种子下的跨世界差。先求人物内配对差，再对该人物的可配对种子等权平均，最后对人物等权平均。二元行为报告百分点差，状态报告原量表分差。95% 描述性区间使用固定种子 20261129、有放回人物重采样 4,000 次的百分位数。只有一人时不估区间。所有人物差恰巧相同会产生零宽区间，小分层及稀有行为的结果仅描述本组模拟人物。",
        "",
        "第 4–6 天的对比同时改变摩擦、恶意摩擦、复杂度及多种辅助条件，各因素的独立贡献无法识别。第 7 天统一当前环境后的配对差可描述历史处理的综合持续影响。按既往求助、是否获得帮助或哪一环节胜出的事后分组不能证明帮助逆转了抵触。",
        "",
        "## 运行证据与复算",
        "",
    ]
    for r in info["seeds"]:
        lines.append(
            f"- 种子 {r['seed']} 的分支目录位于 `{r['run']}`，D3 检查点摘要为 `{r.get('day3_sha256', '尚未取得')}`。"
        )
    budget = info.get("budget")
    if budget:
        lines += [
            "",
            "| 种子 | 实际 HTTP 尝试 | 已返回 | 错误 | 待确认 | 确认 token | 已确认用量按费率估计上限（元） |",
            "|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for s, r in budget["seeds"].items():
            lines.append(
                f"| {s} | {r['http_attempts']} | {r['successes']} | {r['http_errors']} | {r['pending_attempts']} | {r['confirmed_tokens']} | {r['confirmed_cost_upper_cny']} |"
            )
        lines += ["", "金额使用冻结价目及用量收据估算。服务商最终账单另行结算。"]
    if plots:
        lines += ["", "## 图表", ""]
        for label, path in plots:
            lines.extend([f"![{label}]({path})", ""])
    all_tables = [f"[{name}]({name})" for name in sorted(files) if name.endswith((".csv", ".jsonl"))]
    lines += [
        "",
        "数据字典及校验摘要见 [summary.json](summary.json)。",
        "",
        " · ".join(all_tables),
        "",
        "从仓库目录运行以下评分命令。",
        "",
        "```sh",
        command,
        "```",
        "",
    ]
    return "\n".join(lines)
