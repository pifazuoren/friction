"""Describe recorded TalkingData exposure using only the three reference days."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from numbers import Integral
from pathlib import Path
from statistics import median
from typing import Any

import pandas as pd

if __package__:
    from .clean_talkingdata_elderly_59 import APP_CONTEXTS, REFERENCE_START, TASK_ELIGIBLE_CONTEXTS
else:
    from clean_talkingdata_elderly_59 import APP_CONTEXTS, REFERENCE_START, TASK_ELIGIBLE_CONTEXTS


REFERENCE_DATES = tuple(
    (date.fromisoformat(REFERENCE_START) + timedelta(days=offset)).isoformat()
    for offset in range(3)
)
PERIOD_HOURS = {
    "daytime": tuple(range(6, 22)),
    "nighttime": (0, 1, 2, 3, 4, 5, 22, 23),
}
TASK_CONTEXTS = tuple(context for context in APP_CONTEXTS if context in TASK_ELIGIBLE_CONTEXTS)
UNRESOLVED_CONTEXTS = {"finance_candidate_review", "taxonomy_profile_only", "unknown_or_unmapped"}
CONTEXT_NAMES = {
    "finance_context": "金融",
    "public_service_context": "公共服务",
    "health_service_context": "健康服务",
    "shopping_lifestyle_context": "购物生活",
    "navigation_transport_context": "导航交通",
    "education_work_context": "教育工作",
    "communication_social_context": "通讯社交",
    "media_entertainment_context": "影音娱乐",
    "device_tool_context": "设备工具",
    "finance_candidate_review": "金融候审",
    "taxonomy_profile_only": "仅分类或画像标签",
    "unknown_or_unmapped": "未知或未映射",
}
COVERAGE_NAMES = {
    "recorded_active_app_exposure": "有活动应用暴露",
    "recorded_inactive_apps_only": "有事件，应用明细均标为非活动",
    "recorded_events_no_app_details": "有事件，均缺应用明细",
    "recorded_inactive_and_missing_app_details": "有非活动明细，另有事件缺明细",
    "no_raw_event_recorded": "无原始事件记录",
}

ROSTER_FIELDS = ("selected_rank", "participant_id", "device_id", "age", "gender")
HOURLY_FIELDS = (
    "device_id", "day_index", "hour", "hour_index", "date", "hour_key", "phase", "split_role",
    "active", "active_event_app_exposures", "task_eligible_exposures", "app_context_counts_json",
)
OPTIONAL_HOURLY_FIELDS = (
    "unique_active_events", "unique_active_apps", "coverage_status", "events_missing_app_details",
)


def _require_columns(
    frame: pd.DataFrame, fields: tuple[str, ...], name: str, nullable: tuple[str, ...] = (),
) -> None:
    missing = set(fields).difference(frame.columns)
    if missing:
        raise ValueError(f"{name} is missing required fields: {sorted(missing)}")
    required = [field for field in fields if field not in nullable]
    if frame.loc[:, required].isna().any().any():
        raise ValueError(f"{name} has an empty value in its required fields")


def _integer(value: Any, field: str) -> int:
    if isinstance(value, Integral) and not isinstance(value, bool):
        return int(value)
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        return int(value)
    raise ValueError(f"{field} must be an integer, got {value!r}")


def _device_id(value: Any) -> str:
    # Floating point cannot preserve TalkingData's signed 64-bit identifiers.
    if isinstance(value, str) and value.strip() == value and value:
        return value
    if isinstance(value, Integral) and not isinstance(value, bool):
        return str(value)
    raise ValueError(f"Invalid device_id (use a string or integer): {value!r}")


def _roster(selected_devices_df: pd.DataFrame) -> list[dict[str, Any]]:
    _require_columns(selected_devices_df, ROSTER_FIELDS, "selected_devices", nullable=("gender",))
    devices = []
    for row in selected_devices_df.loc[:, list(ROSTER_FIELDS)].itertuples(index=False):
        rank = _integer(row.selected_rank, "selected_rank")
        if row.participant_id != f"P{rank:02d}":
            raise ValueError(f"participant_id does not match selected_rank {rank}")
        age = _integer(row.age, "registered age")
        if age < 0 or not (pd.isna(row.gender) or isinstance(row.gender, str)):
            raise ValueError(f"Missing or invalid registered demographic value for {row.participant_id}")
        gender = row.gender.strip() if isinstance(row.gender, str) else None
        devices.append({
            "selected_rank": rank, "participant_id": row.participant_id,
            "device_id": _device_id(row.device_id), "registered_age": age, "gender": gender or None,
        })
    devices.sort(key=lambda device: device["selected_rank"])
    if not devices or [d["selected_rank"] for d in devices] != list(range(1, len(devices) + 1)):
        raise ValueError("selected_rank must contain each rank from 1 to the cohort size once")
    if len({d["device_id"] for d in devices}) != len(devices):
        raise ValueError("Duplicate device_id in selected_devices")
    return devices


@dataclass(frozen=True)
class _ReferenceHour:
    day: int
    hour: int
    exposures: int
    counts: dict[str, int]
    coverage_status: str | None
    events_missing_app_details: int | None


def _read_reference_hour(row: Any) -> _ReferenceHour:
    day = _integer(row.day_index, "day_index")
    hour = _integer(row.hour, "hour")
    if day not in (1, 2, 3) or not 0 <= hour < 24:
        raise ValueError(f"Expected a Day 1–3 reference hour, got day {day}, hour {hour}")
    expected_date = REFERENCE_DATES[day - 1]
    if (
        row.date != expected_date or row.hour_key != f"{expected_date} {hour:02d}:00:00"
        or _integer(row.hour_index, "hour_index") != (day - 1) * 24 + hour
        or row.phase != "replay_day_1_3" or row.split_role != "calibration_replay"
    ):
        raise ValueError(f"Inconsistent Day 1–3 reference coordinates at {row.device_id} {row.hour_key}")

    counts = json.loads(row.app_context_counts_json)
    if not isinstance(counts, dict) or set(counts).difference(APP_CONTEXTS):
        raise ValueError(f"Invalid v3 app context counts at {row.device_id} {row.hour_key}")
    if any(type(value) is not int or value < 0 for value in counts.values()):
        raise ValueError("Each app context exposure count must be a nonnegative integer")
    exposures = _integer(row.active_event_app_exposures, "active_event_app_exposures")
    task_exposures = _integer(row.task_eligible_exposures, "task_eligible_exposures")
    if sum(counts.values()) != exposures:
        raise ValueError("Context exposure counts do not sum to active_event_app_exposures")
    if sum(counts.get(context, 0) for context in TASK_CONTEXTS) != task_exposures:
        raise ValueError("The six eligible context counts do not sum to task_eligible_exposures")
    if str(row.active).lower() != str(exposures > 0).lower():
        raise ValueError("active must indicate at least one recorded active event-app exposure")
    for field in ("unique_active_events", "unique_active_apps"):
        if hasattr(row, field):
            unique = _integer(getattr(row, field), field)
            if not int(exposures > 0) <= unique <= exposures:
                raise ValueError(f"{field} is inconsistent with the recorded event-app exposures")
    coverage = getattr(row, "coverage_status", None)
    if hasattr(row, "coverage_status") and (
        coverage not in COVERAGE_NAMES
        or (coverage == "recorded_active_app_exposure") != (exposures > 0)
    ):
        raise ValueError(f"Inconsistent coverage_status at {row.device_id} {row.hour_key}")
    missing_details = None
    if hasattr(row, "events_missing_app_details"):
        missing_details = _integer(row.events_missing_app_details, "events_missing_app_details")
        if missing_details < 0:
            raise ValueError("events_missing_app_details must be nonnegative")
    return _ReferenceHour(day, hour, exposures, counts, coverage, missing_details)


def _context_counts(rows: list[_ReferenceHour]) -> Counter[str]:
    counts: Counter[str] = Counter()
    for row in rows:
        counts.update(row.counts)
    return counts


def _measures(rows: list[_ReferenceHour]) -> dict[str, Any]:
    counts = _context_counts(rows)
    grid_hours = len(rows)
    active_hours = sum(row.exposures > 0 for row in rows)
    exposures = sum(counts.values())
    task_counts = {context: counts[context] for context in TASK_CONTEXTS}
    task_exposures = sum(task_counts.values())
    task_hours = sum(any(row.counts.get(ctx, 0) for ctx in TASK_CONTEXTS) for row in rows)
    result = {
        "grid_hours": grid_hours,
        "active_hours": active_hours,
        "active_hour_frequency": active_hours / grid_hours,
        "active_event_app_exposures": exposures,
        "mean_exposures_per_grid_hour": exposures / grid_hours,
        "task_eligible_exposures": task_exposures,
        "task_eligible_hours": task_hours,
        "task_eligible_share_of_all_exposures": task_exposures / exposures if exposures else None,
        "task_eligible_by_context": task_counts,
    }
    if rows[0].coverage_status is not None:
        coverage = Counter(row.coverage_status for row in rows)
        result["coverage_status_counts"] = {status: coverage[status] for status in COVERAGE_NAMES}
    if rows[0].events_missing_app_details is not None:
        result["hours_with_any_missing_app_details"] = sum(
            row.events_missing_app_details > 0 for row in rows
        )
    return result


def _most_common(counts: Counter[str], contexts: list[str] | tuple[str, ...]) -> list[str]:
    peak = max((counts[context] for context in contexts), default=0)
    return [context for context in contexts if peak > 0 and counts[context] == peak]


def _behavior(rows: list[_ReferenceHour]) -> dict[str, Any]:
    counts = _context_counts(rows)
    exposures = sum(counts.values())
    day_groups = defaultdict(list)
    hour_groups = defaultdict(list)
    for row in rows:
        day_groups[row.day].append(row)
        hour_groups[row.hour].append(row)
    return {
        "total": _measures(rows),
        "daily": [
            {"day_index": day, **_measures(day_groups[day])} for day in range(1, 4)
        ],
        "by_clock_hour": [
            {"hour": hour, **_measures(hour_groups[hour])} for hour in range(24)
        ],
        "periods": {
            name: _measures([row for row in rows if row.hour in hours])
            for name, hours in PERIOD_HOURS.items()
        },
        "contexts": {
            context: {
                "exposures": counts[context],
                "share_of_all_exposures": counts[context] / exposures if exposures else None,
            }
            for context in APP_CONTEXTS
        },
        "most_common_contexts": _most_common(counts, APP_CONTEXTS),
        "most_common_mapped_app_contexts": _most_common(
            counts, [context for context in APP_CONTEXTS if context not in UNRESOLVED_CONTEXTS]
        ),
    }


def build_behavior_profiles(
    selected_devices_df: pd.DataFrame, reference_hourly_df: pd.DataFrame,
) -> dict[str, Any]:
    """Accept a complete reference grid. Expose only registered demographics and reference metrics."""
    devices = _roster(selected_devices_df)
    _require_columns(reference_hourly_df, HOURLY_FIELDS, "reference_hourly")
    fields = [*HOURLY_FIELDS, *(field for field in OPTIONAL_HOURLY_FIELDS if field in reference_hourly_df)]
    rows_by_device = {device["device_id"]: {} for device in devices}
    for row in reference_hourly_df.loc[:, fields].itertuples(index=False):
        device_id = _device_id(row.device_id)
        if device_id not in rows_by_device:
            raise ValueError(f"Reference grid contains an unselected device: {device_id}")
        observation = _read_reference_hour(row)
        key = (observation.day, observation.hour)
        if key in rows_by_device[device_id]:
            raise ValueError(f"Duplicate reference hour for device {device_id}: {key}")
        rows_by_device[device_id][key] = observation

    pooled = []
    for device in devices:
        indexed = rows_by_device[device["device_id"]]
        if len(indexed) != 72:
            raise ValueError(f"{device['participant_id']} requires 72 distinct Day 1–3 hours, has {len(indexed)}")
        rows = list(indexed.values())
        device.update(_behavior(rows))
        pooled.extend(rows)
    age_counts = Counter(d["registered_age"] for d in devices)
    gender_counts = Counter(d["gender"] or "unreported" for d in devices)
    return {
        "schema_version": "talkingdata_reference_behavior_profiles_v1",
        "reference_dates": list(REFERENCE_DATES),
        "task_eligible_contexts": list(TASK_CONTEXTS),
        "period_clock_hours": {name: list(hours) for name, hours in PERIOD_HOURS.items()},
        "devices": devices,
        "cohort": {
            "device_count": len(devices),
            "age_counts": {str(age): age_counts[age] for age in sorted(age_counts)},
            "gender_counts": dict(sorted(gender_counts.items())),
            **_behavior(pooled),
        },
    }


def _percent(value: float | None) -> str:
    return f"{value:.1%}" if value is not None else "—"


def _count(value: int | None) -> str:
    return f"{value:,}" if value is not None else "—"


def _gender_name(label: str | None) -> str:
    return {"F": "女", "M": "男", "unreported": "未登记"}.get(label or "unreported", label)


def _peak_clock(bins: list[dict], field: str) -> str:
    peak = max(row[field] for row in bins)
    if not peak:
        return "—"
    spans: list[list[int]] = []
    for row in bins:
        hour = row["hour"]
        if row[field] == peak:
            if spans and spans[-1][1] == hour - 1:
                spans[-1][1] = hour
            else:
                spans.append([hour, hour])
    return "、".join(f"{a:02d}–{b:02d}" if a != b else f"{a:02d}" for a, b in spans)


def _leading_contexts(profile: dict, field: str) -> str:
    contexts = profile[field]
    if not contexts:
        return "无可识别类型" if field == "most_common_mapped_app_contexts" else "无暴露"
    share = profile["contexts"][contexts[0]]["share_of_all_exposures"]
    return "、".join(CONTEXT_NAMES[context] for context in contexts) + f"（{_percent(share)}）"


def _dataset_overview(profiles: dict, manifest: dict) -> list[str]:
    cohort = profiles["cohort"]
    devices = profiles["devices"]
    n = len(devices)
    source_count = manifest.get("source_selected_device_count")
    source_pool = f"上游 {source_count} 台设备" if source_count is not None else "上游设备名单"
    ages = [device["registered_age"] for device in devices]
    age_text = "、".join(f"{age} 岁 {count} 台" for age, count in cohort["age_counts"].items())
    gender_text = "、".join(
        f"{_gender_name(label)} {count} 台" for label, count in cohort["gender_counts"].items()
    )
    lines = [
        f"# TalkingData {n} 台设备的七天记录与前三天行为特征",
        "",
        f"2016 年 5 月 1–3 日用于逐小时回放和行为特征提取，5 月 4–7 日用于留出验证。"
        f"本包从 v3 清洗后的{source_pool}中选取登记年龄 ≥{manifest['min_age']} 岁的全部 {n} 台，"
        f"按有符号整数设备 ID 升序绑定 P01 至 P{n:02d}。同一台设备在不同样本包中的编号可能不同。",
        "",
        f"登记年龄为 {min(ages)}–{max(ages)} 岁，中位数 {median(ages):g} 岁，"
        f"其中 {sum(age >= 60 for age in ages)} 台登记为 60 岁及以上。登记性别为{gender_text}。"
        f"逐岁分布为 {age_text}。JSON 的 `registered_age` 取自源表 `age`，"
        "描述与设备关联的登记用户。",
        "",
    ]
    if "overlap_with_10" in manifest:
        overlap = manifest["overlap_with_10"]
        pairs = "、".join(
            f"{row['participant_id']} 对应原 P{row['original_selected_rank']:02d}" for row in overlap
        )
        lines += [f"按设备 ID 与原十人 v3 样本核对，共重合 {len(overlap)} 台。" + (f"{pairs}。" if pairs else ""), ""]
    rows = manifest["row_counts"]
    thresholds = manifest.get("upstream_coverage_thresholds_hours")
    if thresholds:
        selection_note = (
            f"原名单曾按旧版数据筛选活动记录覆盖（前三天至少 {thresholds['reference']} 小时、"
            f"后四天至少 {thresholds['heldout']} 小时），因此偏向有较多记录的设备。"
        )
    else:
        selection_note = "本次年龄筛选只覆盖上游名单中的设备。"
    lines += [
        f"上游清洗版本为 `{manifest['source_schema_version']}`。{selection_note}"
        "此处的三天节律只代表这个观测窗口。",
        "",
        "| 窗口 | 设备小时数（含零） | 活动事件–应用暴露数 |",
        "| --- | ---: | ---: |",
        f"| 5 月 1–3 日 · 回放与特征 | {_count(rows['reference_hourly_bundle_rows'])} | "
        f"{_count(rows['reference_day1_3_event_rows'])} |",
        f"| 5 月 4–7 日 · 留出验证 | {_count(rows['validation_hourly_bundle_rows'])} | "
        f"{_count(rows['validation_day4_7_event_rows'])} |",
        f"| 七天合计 · 审计 | {_count(rows['hourly_app_entry_bundle_rows'])} | "
        f"{_count(rows['event_app_context'])} |",
        "",
    ]
    return lines


def _behavior_overview(profiles: dict) -> list[str]:
    cohort = profiles["cohort"]
    devices = profiles["devices"]
    total = cohort["total"]
    daily = cohort["daily"]
    bins = cohort["by_clock_hour"]
    active = [device["total"]["active_hours"] for device in devices]
    means = [device["total"]["mean_exposures_per_grid_hour"] for device in devices]
    peak_active = max(row["active_hours"] for row in bins)
    peak_mean = max(row["mean_exposures_per_grid_hour"] for row in bins)
    lines = [
        "## 前三天的活动、强度与昼夜分布",
        "",
        "一次暴露指一个原始事件中的一个应用被标为活动（唯一的 `event_id + app_id`，"
        "`is_active = 1`）。同一事件可以贡献多个应用。活动小时至少有一次这样的暴露。"
        "暴露数描述日志密度，日志没有提供屏幕使用时长、用户点击次数或应用内操作结果。",
        "",
        f"前三天共 {_count(total['active_hours'])} / {_count(total['grid_hours'])} 个设备小时"
        f"出现活动暴露（{_percent(total['active_hour_frequency'])}）。单台三天有记录的活动小时为 "
        f"{min(active)}–{max(active)} 个，中位数 {median(active):g} 个。"
        f"按每台完整 72 小时计算，平均每小时暴露数介于 {min(means):.2f} 与 {max(means):.2f}，"
        f"中位数 {median(means):.2f}。",
        "",
        "| 参考时段 | 有活动的设备小时 / 全部设备小时 | 活动比例 | 暴露数 | 每设备小时暴露数 |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    summaries = [(f"5 月 {day['day_index']} 日", day) for day in daily]
    summaries += [
        ("白天 06–21 时", cohort["periods"]["daytime"]),
        ("夜间 22–05 时", cohort["periods"]["nighttime"]),
    ]
    for label, item in summaries:
        lines.append(f"| {label} | {_count(item['active_hours'])} / {_count(item['grid_hours'])} | "
                     f"{_percent(item['active_hour_frequency'])} | {_count(item['active_event_app_exposures'])} | "
                     f"{item['mean_exposures_per_grid_hour']:.2f} |")
    lines += [
        "",
        "钟点沿用源日志时间，无时区换算。每台设备连续七天的 `hour_index` 为 0–167，"
        "前三天为 0–71，后四天为 72–167。对单台设备，每个钟点有三个设备小时可比较。"
        "活动频率等于该钟点出现活动暴露的天数除以 3，平均强度等于三天该钟点的暴露总数除以 3。"
        "两者都保留零暴露小时，包含没有原始事件的网格小时。",
        "",
    ]
    if peak_active:
        lines += [
            f"合并所有设备后，最经常观察到活动的钟点为 {_peak_clock(bins, 'active_hours')} 时"
            f"（{peak_active} / {bins[0]['grid_hours']} 个设备小时），每小时平均暴露最高的钟点为 "
            f"{_peak_clock(bins, 'mean_exposures_per_grid_hour')} 时（{peak_mean:.2f} 次）。",
            "",
        ]
    return lines


def _device_table(devices: list[dict]) -> list[str]:
    lines = [
        "## 各设备的前三天",
        "",
        "三日活跃小时依次对应 5 月 1、2、3 日，每天分母为 24。白天、夜间分别有 48、24 个网格小时。"
        "缺口栏左侧为无原始事件的小时数，右侧为有事件缺应用明细的小时数（可含同小时另有活动记录的情况）。"
        "高峰为三天平均暴露数最大的钟点，列出所有并列。两个类别列的百分比均以本设备全部暴露为分母，"
        "并列时显示每一类的份额。六类占比为六个任务相关类别合计占全部暴露的份额。",
        "",
        "| 编号 | 登记年龄 / 性别 | 三日活跃小时 | 白天 / 夜间活跃小时 | 缺口小时 | "
        "每小时暴露（总数） | 强度高峰时 | 最高标签 | 最高可识别应用类型 | 六类占比 |",
        "| --- | --- | --- | --- | --- | ---: | --- | --- | --- | ---: |",
    ]
    for device in devices:
        total = device["total"]
        active_by_day = " / ".join(str(day["active_hours"]) for day in device["daily"])
        periods = device["periods"]
        missing_events = total.get("coverage_status_counts", {}).get("no_raw_event_recorded")
        missing_details = total.get("hours_with_any_missing_app_details")
        lines.append(
            f"| {device['participant_id']} | {device['registered_age']} / {_gender_name(device['gender'])} | "
            f"{active_by_day} | {periods['daytime']['active_hours']} / {periods['nighttime']['active_hours']} | "
            f"{_count(missing_events)} / {_count(missing_details)} | {total['mean_exposures_per_grid_hour']:.2f}"
            f"（{_count(total['active_event_app_exposures'])}） | {_peak_clock(device['by_clock_hour'], 'active_event_app_exposures')} | "
            f"{_leading_contexts(device, 'most_common_contexts')} | "
            f"{_leading_contexts(device, 'most_common_mapped_app_contexts')} | "
            f"{_percent(total['task_eligible_share_of_all_exposures'])} |"
        )
    return [*lines, ""]


def _context_table(profiles: dict) -> list[str]:
    cohort = profiles["cohort"]
    total = cohort["total"]
    contexts = cohort["contexts"]
    lines = [
        "## 应用类别和任务相关暴露",
        "",
        f"六个任务相关类别合计 {_count(total['task_eligible_exposures'])} 次暴露，"
        f"占全部 {_count(total['active_event_app_exposures'])} 次的 "
        f"{_percent(total['task_eligible_share_of_all_exposures'])}，分布于 "
        f"{_count(total['task_eligible_hours'])} 个设备小时。六类来自 v3 的标签映射，"
        "可为模拟提供任务场景线索。实际发生了哪些任务以及任务是否成功，需要独立证据。",
        "",
        "“仅分类或画像标签”“未知或未映射”“金融候审”保留在最高标签与总体份额中。"
        "最高可识别应用类型只在有明确类型映射的九类中统计。具体应用名称及使用目的无法从这些类别确定。",
        "",
        "| 映射类别 | 暴露数 | 占全部暴露 | 有该类暴露的设备数 | 六个任务相关类别按日暴露数（D1 / D2 / D3） |",
        "| --- | ---: | ---: | ---: | --- |",
    ]
    for context in sorted(APP_CONTEXTS, key=lambda key: (-contexts[key]["exposures"], key)):
        entry = contexts[context]
        devices = sum(device["contexts"][context]["exposures"] > 0 for device in profiles["devices"])
        by_day = "—"
        if context in TASK_ELIGIBLE_CONTEXTS:
            by_day = " / ".join(_count(day["task_eligible_by_context"][context]) for day in cohort["daily"])
        lines.append(f"| {CONTEXT_NAMES[context]} | {_count(entry['exposures'])} | "
                     f"{_percent(entry['share_of_all_exposures'])} | {devices} | {by_day} |")
    return [*lines, ""]


def _quality_overview(manifest: dict) -> list[str]:
    lines = [
        "## 零暴露、覆盖缺口与清洗质量",
        "",
        "完整网格每台每天保留 24 小时。暴露为零只表示这一小时没有记录到活动事件–应用组合。"
        "原始事件覆盖和应用明细覆盖影响可观测性，无法据此判断用户是否使用手机、是否睡觉或持续使用了多久。",
        "",
    ]
    coverage = manifest.get("coverage_by_phase")
    if coverage:
        reference = coverage["replay_day_1_3"]
        heldout = coverage["heldout_day_4_7"]
        inventory = manifest.get("sources", {}).get("device_event_coverage", {}).get("file")
        if inventory:
            lines += [
                f"覆盖依据上游逐事件导出 `{inventory}`。活动事件按事件 ID 核对所属设备、时间、应用 ID 集合及暴露数。"
                "结果能说明该导出里记录了哪些事件及明细，导出范围以外的使用情况仍未知。",
                "",
            ]
        lines += [
            "| 原始记录覆盖状态（设备小时） | 5 月 1–3 日 | 5 月 4–7 日 |",
            "| --- | ---: | ---: |",
        ]
        for status, name in COVERAGE_NAMES.items():
            lines.append(f"| {name} | {_count(reference.get(status, 0))} | {_count(heldout.get(status, 0))} |")
        lines += [
            "",
            "小时表的 `coverage_status` 对应上表五种状态。即使有活动暴露，同小时也可能存在缺明细的其他事件。"
            "`original_event_count`、`events_with_app_details`、`events_missing_app_details` 可分别查到原始事件、"
            "有明细事件和缺明细事件的数量，原始活动和非活动暴露另列于 `original_active_app_exposures`、"
            "`original_inactive_app_exposures`。",
            "",
        ]
        phase_events = manifest.get("source_events_by_phase", {})
        if phase_events:
            partial_ref = phase_events["replay_day_1_3"]["active_hours_also_missing_app_details"]
            partial_heldout = phase_events["heldout_day_4_7"]["active_hours_also_missing_app_details"]
            lines += [
                f"在有活动暴露的小时中，前三天另有 {_count(partial_ref)} 个、留出期另有 "
                f"{_count(partial_heldout)} 个设备小时包含缺少应用明细的事件。",
                "",
            ]
        lines += [
            "回放加载器沿用零暴露小时的 `active=false` 与 `no_app_context` 编码。"
            "在留出验证中，全网格一致率同时包含成功预测活动记录和预测为零且日志未记录活动两种情况。"
            "比较结果时可按上表的覆盖状态分别报告分母，特别注明没有原始事件的小时。",
            "",
        ]
    quality = manifest.get("quality", {})
    if quality:
        lines += [
            "构建时按设备、事件、应用、日期和小时对照事件表、两个日期切片及上游小时和设备汇总，"
            "检查主键、类别计数和小时总量。以下指标覆盖七天，供审计使用。",
            "",
        ]
        if quality.get("status") == "passed":
            n_pairs = quality["unique_event_app_pairs"]
            n_rows = quality["event_app_exposures"]
            lines += [
                f"通过核对的 {_count(n_rows)} 行活动暴露对应 {_count(n_pairs)} 个唯一事件–应用组合，"
                f"重复组合行数为 {_count(n_rows - n_pairs)}。在已检查的设备 ID、事件和应用 ID、"
                "时间、活动标志及应用场景等必填字段中，发现无效记录 0 条。",
                "",
            ]
        checks = [
            ("未知或未映射的暴露", "unknown_context_exposures"),
            ("仅分类或画像标签的暴露", "taxonomy_only_exposures"),
            ("缺源类别标签的暴露", "empty_category_exposures"),
            ("缺源标签 ID 的暴露", "empty_label_id_exposures"),
            ("同小时有多个类别并列最高的设备小时", "primary_context_tie_hours"),
        ]
        entries = [f"{name} {_count(quality[key])}" for name, key in checks if key in quality]
        if entries:
            lines += ["、".join(entries) + "。小时回放保留上游主类别，完整计数保留所有并列。", ""]
        missing = quality.get("optional_metadata_missing_devices", {})
        if "launch_price_or_reference_cny" in missing:
            lines += [f"有 {_count(missing['launch_price_or_reference_cny'])} 台设备缺少参考机价。"
                      "参考机价属于可选的上游元数据。", ""]
        if "zero_coordinate_exposures" in quality:
            lines += [f"{_count(quality['zero_coordinate_events'])} 个设备事件的经纬度同时为零，涉及 "
                      f"{_count(quality['zero_coordinate_exposures'])} 条活动暴露。位置字段原样保留在事件审计表，"
                      "逐小时用机特征只取活动的时间、类别与计数。", ""]
    return lines


def _persona_matching(devices: list[dict]) -> list[str]:
    lines = [
        "## 如何给合成人物匹配一条设备轨迹",
        "",
        "先用 `daily` 和 24 个 `by_clock_hour` 核对人物设定中常出现活动的钟点，"
        "再比较白天 48 小时、夜间 24 小时中各有多少小时观察到暴露。"
        "同时看每个钟点以三天为分母的平均强度和覆盖缺口，避免把有记录的时段长短当作暴露密度。",
        "",
    ]
    active = max(devices, key=lambda d: d["total"]["active_hours"])
    dense = max(devices, key=lambda d: d["total"]["mean_exposures_per_grid_hour"])
    if active["participant_id"] != dense["participant_id"]:
        examples = []
        for item in (active, dense):
            totals = item["total"]
            examples.append(
                f"{item['participant_id']} 有 {totals['active_hours']} / 72 个活动小时，"
                f"每小时平均 {totals['mean_exposures_per_grid_hour']:.2f} 次暴露"
            )
        lines += ["例如，" + "。".join(examples) + "。", ""]
    lines += [
        "匹配应用场景时，在 `contexts` 比较金融、导航等有明确映射的份额，再核对"
        "“未知或未映射”“仅分类或画像标签”和“金融候审”各占多少。可识别份额较低时，类别匹配的证据也较少。"
        "合成人物的年龄、家庭和社会关系、数字能力、求助机会及心理状态独立设定。"
        "从这份设备记录无法测得这些能力、关系或感受，也无法核实具体协助行为。",
        "",
    ]
    return lines


FILE_USES = {
    "selected_devices": "运行时按 selected_rank 绑定设备。登记元数据用于核对身份。",
    "reference_hourly_bundle_day1_3": "运行时的前三天逐小时回放。每台 72 行，含零暴露和观察覆盖。",
    "behavior_profiles": "匹配与复核前三天特征。devices 按编号排列，cohort 汇总同一窗口的全部设备。",
    "reference_day1_3": "前三天活动事件–应用明细，用于复算暴露计数和标签来源。",
    "validation_hourly_bundle_day4_7": "独立留出标签。按设备和小时评价第 4–7 天的预测。",
    "validation_day4_7": "独立留出事件明细，用于验证期标签核对。",
    "hourly_app_entry_bundle": "七天完整小时网格，供离线核对两个切片。",
    "hourly_app_entry_bundle_jsonl": "七天完整小时网格的逐行 JSON 版本，供离线核对。",
    "hourly_observed": "七天内有活动暴露的小时，用于核对上游原始小时汇总。",
    "event_app_context": "七天活动事件–应用明细，供离线核对两阶段的切片及暴露单位。",
    "device_summary": "含两阶段行为统计、手机和价格信息的审计表。",
    "app_context_distribution": "按阶段统计七天的类别暴露数量与份额，供离线分布核对。",
    "manifest": "构建规则、行数、设备交集、质量及覆盖统计、输入和产物哈希。",
    "readme": "样本说明、前三天特征与复算步骤。含验证期汇总，用于阅读和审计。",
    "checksums": "用 SHA-256 校验交付文件，含构建清单本身。",
}


def _usage_and_reproduction(manifest: dict, n: int) -> list[str]:
    outputs = manifest["outputs"]
    lines = [
        "## 文件用途与复算",
        "",
        "绑定与回放只读取名单和前三天小时文件。构建清单的 `runtime_inputs.device_mapping` 和 "
        "`runtime_inputs.replay_bundle` 指定这两份输入，`replay_days` 为 `[1, 2, 3]`。"
        "历史匹配可另读前三天行为特征 JSON。第 4–7 天的记录在预测固定后进入验证，"
        "完整七天的数据表、设备汇总、清单和本说明都含验证期信息，仅用于线下核对。",
        "",
        "JSON 中 `total` 为完整参考窗，`daily` 为三天，`by_clock_hour` 为 0–23 时，"
        "`periods` 为昼夜。每个时段给出 `grid_hours` 分母、活动小时数、频率、"
        "平均暴露、六类暴露数及 `task_eligible_by_context` 的六项明细。"
        "`contexts` 的十二项份额都以该设备或整个样本的全部活动暴露为分母。"
        "没有暴露时，类别份额为 JSON 的 `null`，最高类别列表为空。",
        "",
        "| 文件 | 用途 |",
        "| --- | --- |",
    ]
    for key, detail in FILE_USES.items():
        if key in outputs:
            name = Path(outputs[key]).name
            lines.append(f"| [{name}]({name}) | {detail} |")
    lines += [
        "",
        "在仓库根目录用 Python 3.11 或更高版本、pandas 和 pytest 重建并验收。默认构建读取 "
        "`agentsociety_data/elderly_v3/` 的清洗文件和逐事件覆盖汇总。",
        "",
        "```sh",
        f"python scripts/build_talkingdata_elderly_10_artifact.py --min-age {manifest['min_age']} --device-count {n}",
        "python -m pytest -q examples/digital_friction_mvp/tests/test_talkingdata_cohort_artifact.py "
        "examples/digital_friction_mvp/tests/test_talkingdata_cohort_profiles.py "
        "examples/digital_friction_mvp/tests/test_talkingdata_cohort_quality.py",
        "```",
        "",
        "在生成的数据包目录内运行 `shasum -a 256 -c SHA256SUMS` 核对文件内容。"
        "建包命令可加 `--output-dir` 指向另一目录，再比较两次的 `SHA256SUMS`。"
        "验收覆盖按排名绑定设备、每台 72 小时回放以及替换留出行为后前三天输入保持一致。",
        "",
    ]
    verified = manifest.get("runtime_verification")
    if verified:
        lines += [
            f"本次使用生产回放加载器核实 {_count(verified['matched_device_assignments'])} 个绑定、"
            f"{_count(verified['replayed_person_hours'])} 个回放人小时，以及 "
            f"{_count(verified['validated_clock_profiles'])} 个逐设备逐钟点的活动频率和强度。"
            "加载器按行检查留出标记，改名的留出行也无法作为回放读入。"
            "本轮验收限于数据读取和习惯生成，七天启动器当前可选 1–10 个角色，"
            "正式扩大规模还需单独准备角色画像和运行配置。",
            "",
        ]
    return lines


def render_readme(profiles: dict[str, Any], manifest: dict[str, Any]) -> str:
    """Render an offline, human-readable description, including held-out audit totals."""
    devices = profiles["devices"]
    return "\n".join([
        *_dataset_overview(profiles, manifest),
        *_behavior_overview(profiles),
        *_device_table(devices),
        *_context_table(profiles),
        *_persona_matching(devices),
        *_quality_overview(manifest),
        *_usage_and_reproduction(manifest, len(devices)),
    ])
