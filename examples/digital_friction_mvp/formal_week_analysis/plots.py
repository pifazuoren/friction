"""Static figures from committed native observations; empty panels never become zero rates."""

from collections import defaultdict
from math import ceil
from pathlib import Path
from statistics import mean

from formal_week_analysis.statistics import ACTIONS_ZH, ARM_ZH, STATE_ZH, grouped
from score_clinic_formation_worlds import ARMS

COLORS = {"common": "#31383c", ARMS[0]: "#236787", ARMS[1]: "#ae4c30", ARMS[2]: "#43836a"}
MARKERS = {"common": ("o", 4), ARMS[0]: ("o", 6), ARMS[1]: ("s", 4), ARMS[2]: ("D", 3)}


def figures(tables, folder, mode, complete):
    if not tables["hours"]:
        return []
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib import font_manager
    from matplotlib.lines import Line2D
    import numpy as np

    for file in (
        "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
        "/System/Library/Fonts/STHeiti Medium.ttc",
    ):
        if Path(file).is_file():
            font_manager.fontManager.addfont(file)
            matplotlib.rcParams["font.family"] = font_manager.FontProperties(fname=file).get_name()
            break
    matplotlib.rcParams.update(
        {
            "axes.spines.right": False,
            "axes.spines.top": False,
            "axes.unicode_minus": False,
            "font.size": 9,
            "figure.facecolor": "white",
            "savefig.facecolor": "white",
        }
    )
    folder.mkdir(parents=True, exist_ok=True)
    names = []
    stamp = ("离线演练 · 确定性回答" if mode != "production" else "正式模型 · 已提交观测") + (
        "" if complete else " · 部分运行"
    )

    def save(fig, name, title, legend=False):
        fig.suptitle(title, fontsize=14, x=0.02, y=0.993, ha="left", fontweight="bold")
        if legend:
            stages = list(COLORS) if legend is True else legend
            handles = [
                Line2D(
                    [0],
                    [0],
                    color=COLORS[a],
                    marker=MARKERS[a][0],
                    ms=MARKERS[a][1],
                    mfc="white" if a == ARMS[0] else COLORS[a],
                    lw=1.6,
                    label=ARM_ZH[a],
                )
                for a in stages
            ]
            fig.legend(
                handles=handles, loc="lower center", ncol=4, frameon=False, bbox_to_anchor=(0.5, 0.017)
            )
        fig.text(0.99, 0.002, stamp, ha="right", va="bottom", fontsize=8, color="#595959")
        fig.tight_layout(rect=(0, 0.075 if legend else 0.035, 1, 0.954))
        target = folder / (name + ".png")
        fig.savefig(target, dpi=150, bbox_inches="tight", pad_inches=0.15)
        plt.close(fig)
        names.append((title, "figures/" + target.name))

    def lines(ax, by_arm, *, join=True):
        for a, series in by_arm.items():
            if not series:
                continue
            vals = {x: mean(y) for x, y in series.items()}
            if join and a != "common" and "common" in by_arm and 3 in by_arm["common"]:
                vals[3] = mean(by_arm["common"][3])
            xs = sorted(vals)
            marker, size = MARKERS[a]
            ax.plot(
                xs,
                [vals[x] for x in xs],
                color=COLORS[a],
                marker=marker,
                ms=size,
                lw=1.4,
                markerfacecolor="white" if a == ARMS[0] else COLORS[a],
            )
        ax.set_xticks(range(1, 8), [f"D{x}" for x in range(1, 8)])
        ax.grid(axis="y", color="#e7e9e8", lw=0.7)

    def by_day(rows, field, allow=lambda r: True):
        values = defaultdict(lambda: defaultdict(list))
        # First average repeated seeds for each person on the same day.
        usable = [r for r in rows if r.get(field) is not None and allow(r)]
        for (a, p, d), per_seed in grouped(usable, ("arm", "person", "day")).items():
            values[a][d].append(mean(r[field] for r in per_seed))
        return values

    end = [r for r in tables["psychology"] if r["phase"] == "end"]
    has_trend = len({r["day"] for r in end}) >= 2
    if has_trend:
        fig, axes = plt.subplots(2, 2, figsize=(10.5, 6.5))
        for ax, (field, label) in zip(axes.flat, STATE_ZH.items()):
            lines(ax, by_day(end, field))
            ax.set_title(label, loc="left")
            ax.set_ylabel("原生状态分")
        save(fig, "psychology", "日末心理状态 · 每人等权", True)
        domain = [r for r in tables["domain_efficacy"] if r["phase"] == "end"]
        labels = {
            "service_application_submission": "服务申请",
            "information_search_judgment": "信息查找判断",
            "profile_form_upload": "资料填写上传",
            "account_login_verification": "登录验证",
            "payment_risk_confirmation": "支付风险确认",
            "navigation_service_location": "导航服务定位",
        }
        families = sorted({r["task_family"] for r in domain})
        fig, axes = plt.subplots(
            ceil(len(families) / 2), 2, figsize=(11, 2.45 * ceil(len(families) / 2) + 0.7), squeeze=False
        )
        for ax, f in zip(axes.flat, families):
            lines(ax, by_day(domain, "task_self_efficacy", lambda r: r["task_family"] == f))
            ax.set_title(labels.get(f, f), loc="left")
        for ax in axes.flat[len(families) :]:
            ax.set_visible(False)
        save(fig, "domain_efficacy", "各办事领域的自我效能", True)
        people = sorted({r["person"] for r in end})
        for field, label in STATE_ZH.items():
            cols = min(5, len(people))
            rows = ceil(len(people) / cols)
            fig, axes = plt.subplots(
                rows,
                cols,
                figsize=(cols * 2.4, max(3.5, 1.65 * rows + 1)),
                sharex=True,
                sharey=True,
                squeeze=False,
            )
            for ax, p in zip(axes.flat, people):
                lines(ax, by_day(end, field, lambda r: r["person"] == p))
                ax.set_title(p, loc="left", fontsize=9)
                ax.tick_params(labelsize=7)
            for ax in axes.flat[len(people) :]:
                ax.set_visible(False)
            save(fig, "individual_" + field, label + " · 逐人日末轨迹", True)
    daily = [r for r in tables["person_day"] if r["committed_hours"] == 24]
    if daily:
        fig, axes = plt.subplots(2, 3, figsize=(11, 6))
        for ax, field in zip(
            axes.flat,
            (
                "independent_start",
                "help_sent",
                "help_delivered",
                "lower_avoid",
                "midway_exit",
                "explicit_drop",
            ),
        ):
            lines(ax, by_day(daily, field))
            ax.set_title(ACTIONS_ZH[field], loc="left")
            ax.set_ylabel("次 / 人日")
        save(fig, "daily_behavior", "每日实际行为 · 完整居民日", True)
    if any(r["operation_started"] for r in tables["world_day"]):
        # Seed-specific ratio of all successes/observed starts; never divide by idle hours or technical failures.
        data = defaultdict(lambda: defaultdict(list))
        for r in tables["world_day"]:
            if r["success_per_start"] is not None and r["committed_hours"] == r["expected_hours"]:
                data[r["arm"]][r["day"]].append(100 * r["success_per_start"])
        if data:
            fig, ax = plt.subplots(figsize=(9, 4))
            lines(ax, data)
            ax.set_ylim(-2, 102)
            ax.set_ylabel("成功 / 已开始操作（%）")
            save(fig, "success_rate", "每日办理成功率 · 分母为实际开始操作", True)
    first = [r for r in tables["first_contact"] if r["day"] == 7]

    def barpanel(ax, records, fields):
        positions = np.arange(len(fields), dtype=float)
        for idx, a in enumerate(ARMS):
            heights = []
            for field in fields:
                people = grouped([r for r in records if r["arm"] == a and r[field] is not None], ("person",))
                heights.append(
                    mean(mean(float(r[field]) for r in q) for q in people.values()) * 100
                    if people
                    else np.nan
                )
            ax.bar(positions + (idx - 1) * 0.24, heights, width=0.23, color=COLORS[a], label=ARM_ZH[a])
        ax.set_xticks(positions, [ACTIONS_ZH[k] for k in fields], rotation=18, ha="right")
        ax.set_ylim(0, 102)
        ax.set_ylabel("可判定人物比例（%）")
        ax.grid(axis="y", lw=0.6, color="#e7e9e8", zorder=-1)

    if any(r["entered"] is not None for r in first):
        fig, ax = plt.subplots(figsize=(12, 4.4))
        barpanel(
            ax,
            first,
            (
                "entered",
                "independent_start",
                "help_sent",
                "help_delivered",
                "assisted_start",
                "left_pending",
                "scheduled_defer",
                "lower_avoid",
                "midway_exit",
            ),
        )
        ax.legend(loc="upper right", ncol=3, frameon=False)
        save(fig, "day7_first", "第 7 天统一环境 · 首次可办理时的行为")
        profiles = {p["person"]: p for p in tables["profiles"]}
        strata = [("digital_experience_group", lvl, "数字经验" + lvl) for lvl in ("低", "中", "高")]
        strata += [("family_group", lvl, "家庭联系" + lvl) for lvl in ("低", "中", "高")]
        strata += [("age", 60, "登记年龄 ≥60 岁")]
        panels = []
        for key, v, label in strata:
            sample = [
                r
                for r in first
                if (profiles[r["person"]][key] >= 60 if key == "age" else profiles[r["person"]][key] == v)
            ]
            if any(r["entered"] is not None for r in sample):
                panels.append((label, sample))
        if panels:
            ncols = min(3, len(panels))
            nrows = ceil(len(panels) / ncols)
            fig, axes = plt.subplots(
                nrows, ncols, figsize=(ncols * 3.4, nrows * 2.6 + 1), squeeze=False, sharey=True
            )
            for ax, (label, rs) in zip(axes.flat, panels):
                ax.set_title(label, loc="left")
                barpanel(ax, rs, ("independent_start", "help_sent", "lower_avoid"))
            for ax in axes.flat[len(panels) :]:
                ax.set_visible(False)
            save(fig, "day7_subgroups", "第 7 天首次行为 · 按既定画像分层", ARMS)
    ph = [r for r in tables["phone_coverage"] if r["person"] == "ALL" and r["compared_hours"]]
    statuses = sorted({r["coverage_status"] for r in ph})
    if statuses:
        fig, axes = plt.subplots(
            1, len(statuses), figsize=(4 * len(statuses), 4.5), squeeze=False, sharey=True
        )
        labels = {
            "recorded_active_app_exposure": "记录到活动暴露",
            "no_raw_event_recorded": "无原始事件",
            "recorded_events_no_app_details": "有事件、缺 App 明细",
        }
        for ax, status in zip(axes.flat, statuses):
            ax.set_title(labels.get(status, status), fontsize=9)
            ax.set_ylabel("有 App 暴露的小时（%）")
            for i, method in enumerate(("recorded", "habit", "simulated")):
                rates = []
                for a in ARMS:
                    rs = [
                        r
                        for r in ph
                        if r["coverage_status"] == status
                        and r["arm"] == a
                        and r["method"] == ("habit" if method == "recorded" else method)
                    ]
                    field = "recorded_positive_hours" if method == "recorded" else "predicted_positive_hours"
                    rates.append(
                        100 * sum(r[field] for r in rs) / sum(r["compared_hours"] for r in rs)
                        if rs
                        else np.nan
                    )
                ax.bar(
                    np.arange(3) + (i - 1) * 0.22,
                    rates,
                    width=0.22,
                    color=("#263a3e", "#bf9b57", "#518b81")[i],
                    label=("留出记录", "同钟点习惯", "模拟活动")[i],
                )
            ax.set_xticks(range(3), [ARM_ZH[a] for a in ARMS], rotation=18, ha="right")
            ax.set_ylim(0, 102)
        axes.flat[0].legend(loc="upper right", frameon=False)
        save(fig, "phone_habit", "留出设备记录与个人前三天习惯 · 按原始覆盖分层")
    return names
