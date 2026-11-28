# App Entry Phase 1-2 Todo

## 总目标

本文件把 `app entry change todo.md` 中的 Phase 1 和 Phase 2 合并成一个可执行 milestone：

```text
Phase 1-2: Day 1-3 Hourly Bundle Replay Calibration
```

目标不是立刻做 Day 4-7 自主生成，也不是立刻接入 helplessness feedback，而是先完成下面这条链路：

```text
清洗好的 Day 1-3 hourly app entry bundle
-> bundle loader / validator
-> agent-device 稳定映射
-> Day 1-3 forced exposure replay
-> 所有 app_context_counts 写入 habit memory
-> primary_context 进入现有 task occurrence gate
-> gate fail 记录 context-only app use
-> gate pass 走现有 strategy / support / outcome / helplessness update
-> Day 3 结束保存各 world 自己的 Day 4 初始 memory / state snapshot
```

一句话：**Day 1-3 的 app entry 由 TalkingData 强制 replay，后续任务链仍用我们现有机制正常运行。**

## 当前代码基础

现在已经有的东西：

- `agentsociety_data/elderly/10person_v3/` 已经包含 10 人、7 天、小时级 app entry bundle 数据。
- 当前主流程已经支持 `app_context_rule` / `app_context_llm_rerank_online_mc`。
- 当前 app entry 已经能从 app-context prior 选择一个 `selected_app_context`。
- 当前 task occurrence gate 已经实现，且 gate prior 有 validation leakage guard。
- 当前 outcome / support / helplessness update / experience memory 链路已经较完整。
- 当前 `proto/app_entry/` 已经完成第一轮轻量拆分：

```text
examples/digital_friction_mvp/proto/app_entry/
  types.py
  artifacts.py
  candidate.py
  gate.py
  audit.py
  task_templates.py
  evaluator.py
```

现在还没有的东西：

- 没有 runtime 级 `HourlyAppEntryBundle` 类型。
- 没有 bundle loader / validator。
- 没有 Day 1-3 forced replay mode。
- 没有 agent_id -> device_id 稳定映射。
- 没有把 `app_context_counts` 写入 habit memory。
- 没有 Day 4 world-specific 初始 memory / state snapshot。
- 当前 app entry audit 仍然是 single-context decision，不是 bundle decision。

## 数据来源

默认使用 v3 数据：

```text
agentsociety_data/elderly/10person_v3/talkingdata_elderly_10_reference_hourly_bundle_day1_3.csv
```

相关文件：

```text
agentsociety_data/elderly/10person_v3/talkingdata_elderly_10_hourly_app_entry_bundle.csv
agentsociety_data/elderly/10person_v3/talkingdata_elderly_10_hourly_app_entry_bundle.jsonl
agentsociety_data/elderly/10person_v3/talkingdata_elderly_10_reference_hourly_bundle_day1_3.csv
agentsociety_data/elderly/10person_v3/talkingdata_elderly_10_validation_hourly_bundle_day4_7.csv
agentsociety_data/elderly/10person_v3/talkingdata_elderly_10_selected_devices.csv
agentsociety_data/elderly/10person_v3/talkingdata_elderly_10_manifest.json
```

注意：

- runtime replay 只能读取 Day 1-3 reference bundle。
- Day 4-7 validation bundle 只能在实验结束后做 held-out validation。
- 任何 runtime path 如果包含 `validation`，应该 fail fast。
- `selected_devices.csv` 可以用于 agent-device 映射，但 runtime 只允许读取 `selected_rank` 和 `device_id`，不能使用其中任何 Day 4-7 / validation 相关字段参与决策。

## 非目标

本轮不要做：

- Day 4-7 memory-driven app entry generation。
- digital needs layer。
- TPB app entry decision prompt。
- LLM 生成 hourly bundle。
- helplessness -> app entry feedback。
- Day 4-7 消费 replay snapshot 的 rollout 逻辑。
- bundle-level held-out validation 指标。
- 大规模重写 `agent.py`、`outcome_model.py`、`state_update.py`。

本轮只做 Day 1-3 replay calibration。

## 设计原则

- Day 1-3 app entry 是 forced exposure，不由 agent 自主选择。
- Day 1-3 app entry 不受当前 helplessness 影响。
- 当前小时 outcome 不能回流影响当前小时 forced app entry。
- 所有 `app_context_counts` 都进入 exposure / habit memory。
- 只有 `primary_context` 进入 task occurrence gate。
- 一个小时最多生成一个 DigitalTask。
- 普通 app 使用不等于 task episode。
- `no_app_context` 只是 inactive hour 占位符，不属于正式 `APP_CONTEXT_SET`，也永远不能进入 task occurrence gate。
- gate fail 时只记录 context-only app use，不触发 helplessness update。
- gate pass 后复用现有 strategy / support / outcome / helplessness update。
- 只有 DigitalTask 产生 outcome 后，才允许写 task episode / attempt rows / helplessness update。
- 有 pending task 时，本小时仍要读取 bundle 并写入 habit memory；只是跳过新 task generation。
- Day 1-3 forced replay 会暂时切断 helplessness -> app entry feedback。task outcome 可以更新 helplessness，但 helplessness 不改变 replay window 内下一小时的 app entry。
- 不读 Day 4-7 validation 数据。
- 新主路径默认应为 `app_context_replay_bundle`，旧实验路径继续保留为 legacy / compatibility path。

## 补充硬边界

### 普通 App 使用 vs Task Episode

TalkingData 只提供 app exposure，不提供真实任务结果、求助行为或心理状态。因此本轮必须明确区分：

```text
context-only app use:
  这个小时观察到某类 app context，但没有生成 DigitalTask。

task episode:
  DigitalTask 生成
  -> agent 选择 strategy
  -> support / outcome 发生
  -> 写入 task attempt rows / episodic memory
  -> 可能更新 helplessness / trust / avoidance / confidence
```

规则：

- 所有 `app_context_counts` 进入 app-entry habit / exposure memory。
- 只有 `primary_context` 通过 task occurrence gate 后，才生成 DigitalTask。
- gate fail 或非任务 context 只写 context-only app use。
- context-only app use 不能混入正式 task attempt rows。

同时需要明确论文和实验口径：

```text
TalkingData provides observed app-entry exposure only.
Task occurrence, strategy, outcome, support response, and helplessness update are simulated latent processes.
They are not observed labels in TalkingData.
```

中文口径是：TalkingData 只提供可观测 app 使用窗口；任务发生、策略选择、结果、求助和无助感更新，都是模型内部生成的潜在机制变量，不是 TalkingData 观测标签。

### Replay Window 内的因果边界

Day 1-3 是 forced replay，所以 app entry 的 observable exposure 固定来自 TalkingData：

```text
active / inactive 来自 bundle。
app_context_counts 来自 bundle。
primary_context 来自 bundle。
```

因此：

- replay mode 禁止调用 app-context prior selection 来决定 Day 1-3 app entry。
- replay mode 禁止调用 LLM rerank 来决定 Day 1-3 app entry。
- replay mode 禁止使用 digital needs / TPB prompt 生成 Day 1-3 app entry。
- gate pass 之后的 task appraisal / strategy deliberation / outcome trajectory / daily reflection 仍可按实验配置使用原有 LLM 机制。

### World-Specific Snapshot

四个 world 可以从 Day 1 开始就有不同 friction / support 设置。它们使用相同 TalkingData Day 1-3 app exposure，但 task outcome / support / helplessness update 会受到各自 world 的 friction / support 设置影响。

因此 Day 3 结束后应生成各 world 自己的 Day 4 snapshot，而不是一个 common snapshot：

```text
baseline_low_friction_day4_snapshot
high_friction_low_assist_day4_snapshot
high_friction_high_assist_day4_snapshot
low_friction_high_assist_day4_snapshot
```

snapshot 的意义是：记录同一个人、同一段 app exposure 历史，在不同 digital friction / support 环境中经过三天后形成的状态。

## 建议新增配置

建议用一个显式 mode 控制，不要隐式根据路径自动切换。

方案 A：

```text
PROTO_TASK_ENTRY_MODE=app_context_replay_bundle
PROTO_APP_ENTRY_REPLAY_BUNDLE_PATH=agentsociety_data/elderly/10person_v3/talkingdata_elderly_10_reference_hourly_bundle_day1_3.csv
PROTO_APP_ENTRY_REPLAY_DEVICE_PATH=agentsociety_data/elderly/10person_v3/talkingdata_elderly_10_selected_devices.csv
PROTO_APP_ENTRY_REPLAY_DAYS=1,2,3
```

方案 B：

```text
PROTO_APP_ENTRY_REPLAY_ENABLED=true
PROTO_APP_ENTRY_REPLAY_BUNDLE_PATH=...
PROTO_APP_ENTRY_REPLAY_DEVICE_PATH=...
PROTO_APP_ENTRY_REPLAY_DAYS=1,2,3
```

建议优先方案 A，因为它和当前 `PROTO_TASK_ENTRY_MODE` 的语义一致。

需要注意：

- 新主实验默认值应切到 `app_context_replay_bundle`。
- 如果显式设置 `PROTO_TASK_ENTRY_MODE != app_context_replay_bundle`，旧路径完全不受影响。
- 如果 replay path 包含 `validation`，直接报错。
- 如果当前仿真不是小时级 step，需要先 fail fast，或实现“每小时只 replay 一次”的保护。
- Phase 1-2 第一版只支持 `EVENT_DECISION_INTERVAL_MINUTES=60`。
- `PROTO_TASK_ENTRY_MODE=app_context_replay_bundle` 时，environment start tick 应对齐到 0:00。
- 旧实验模式继续保持原来的 start tick，不被 replay mode 改动影响。
- 新的默认主路径应为 `PROTO_TASK_ENTRY_MODE=app_context_replay_bundle`。
- 旧路径继续保留，用于回归测试、对照实验或消融。
- 如果 replay 配置缺失，不能自动切回旧路径，必须 fail fast，避免“以为跑的是 replay，实际跑的是旧模式”。
- 旧路径需要明确标记为 legacy / compatibility path。

旧路径包括：

```text
fixed_assignment
mobile_intention_rule
mobile_intention_llm_shadow
mobile_intention_llm_rerank_online_mc
app_context_rule
app_context_llm_rerank_online_mc
```

语义说明：

```text
fixed_assignment:
  旧的固定任务分配，不使用 TalkingData app entry。

mobile_intention_*:
  旧的 mobile intention 层，不使用 hourly app-context bundle。

app_context_rule:
  使用 app-context prior 选择单个 selected_app_context，
  不是 forced replay，也不保留完整 app_context_counts。

app_context_llm_rerank_online_mc:
  在 single-context candidates 上做 LLM rerank，
  不是 Day 1-3 TalkingData forced replay。
```

## 建议新增文件

### 1. `proto/app_entry/bundle.py`

职责：定义 hourly bundle 类型和基础校验。

建议对象：

```python
@dataclass(slots=True)
class HourlyAppEntryBundle:
    device_id: str
    day: int
    hour: int
    active: bool
    active_event_app_exposures: int
    app_context_counts: dict[str, int]
    primary_context: str
    source: str
```

建议方法：

```text
from_row(row)
from_dict(payload)
to_dict()
validate()
is_active()
is_task_eligible_primary()
```

校验规则：

- `day` 是 1-7 的 TalkingData day，或者明确转换后的 logical day。
- `hour` 在 0-23。
- `active_event_app_exposures >= 0`。
- `sum(app_context_counts.values()) == active_event_app_exposures`。
- `no_app_context` 不进入 `APP_CONTEXT_SET`，只作为 inactive hour 的占位符。
- inactive hour：
  - `active=false`
  - `active_event_app_exposures=0`
  - `app_context_counts={}` 或全 0
  - `primary_context=no_app_context`
- active hour：
  - `active=true`
  - `active_event_app_exposures > 0`
  - `app_context_counts` 非空
  - `primary_context` 应来自 `app_context_counts`，或者有明确 fallback audit。

### 2. `proto/app_entry/bundle_loader.py`

职责：加载 Day 1-3 reference hourly bundle，提供按 agent/day/hour 查询的 replay source。

建议对象：

```python
class HourlyBundleReplaySource:
    def __init__(self, bundle_path, device_mapping_path, replay_days):
        ...

    def device_for_agent(self, agent_id: int) -> str:
        ...

    def bundle_for(self, agent_id: int, day: int, hour: int) -> HourlyAppEntryBundle:
        ...
```

需要做：

- 读取 CSV 或 JSONL。
- 读取 selected devices。
- 建立 `agent_id -> device_id` 稳定映射。
- 建立 `(device_id, day, hour) -> HourlyAppEntryBundle` 索引。
- 检查 10 人 x 3 天 x 24 小时是否完整。
- 检查 replay path 不包含 validation。
- 检查 bundle 内 `source` 或文件语义是 Day 1-3 reference。
- 缓存 loader，避免每个 tick 重复读文件。
- 缓存 key 必须包含 `bundle_path`、`device_mapping_path`、`replay_days`。
- 缓存必须检查 bundle file hash 和 device mapping file hash。
- 路径或内容变化时，必须重新加载。

agent-device 映射建议：

```text
agent_id 排序后，按 selected_rank 顺序映射 device_id。
```

需要写入 audit：

```text
agent_id
device_id
selected_rank
mapping_source
bundle_hash
device_mapping_hash
```

如果 agent 数量超过 selected device 数：

- 第一版建议 fail fast。
- 不要自动循环复用 device，避免实验解释混乱。

`selected_devices.csv` 使用规则：

- 可以继续读取现有 `talkingdata_elderly_10_selected_devices.csv`。
- runtime 只白名单读取 `selected_rank` 和 `device_id`。
- `selection_role` / `selection_reason` 只能用于人工解释样本构建，不进入 runtime decision。
- 任何 Day 4-7 / validation 相关字段一律不参与 runtime。
- audit 记录 `device_mapping_allowed_columns=["selected_rank", "device_id"]` 和 `ignored_validation_columns=true`。

### 3. `proto/app_entry/replay.py`

职责：把 forced bundle 转成 `MobileEntryDecision`，并复用现有 task occurrence gate / task factory。

建议函数：

```python
def evaluate_replay_bundle_for_agent(
    *,
    agent_id: int,
    day: int,
    tick_seconds: float,
    env: dict[str, Any],
    bundle: HourlyAppEntryBundle,
    task_opportunity_mapping_path: str,
    task_occurrence_gate_enabled: bool,
    task_occurrence_prior_path: str,
    task_occurrence_gate_multiplier: float,
) -> MobileEntryDecision:
    ...
```

关键点：

- 不从 prior 中选择 app_context。
- 直接使用 `bundle.primary_context`。
- 如果 `bundle.active=false`，返回 context-only/no-op decision。
- 如果 `primary_context=no_app_context`，返回 no-app decision。
- 如果 primary_context 非 task-eligible，返回 context-only decision。
- 如果 primary_context task-eligible，进入现有 task occurrence gate。
- gate pass 后用现有 `_stable_select_task_family_for_context` 和 `_build_task_from_template` 生成 task。
- audit 中必须记录完整 bundle 摘要。
- 如果 `existing_task is not None`，仍要记录 bundle / habit memory / audit，但不再生成新 DigitalTask。

为了减少重复代码，建议把 `evaluator.py` 中 selected app_context 后面的 gate/task 构造逻辑抽成一个内部 helper：

```text
_evaluate_selected_app_context_entry(...)
```

然后：

```text
app_context_rule -> 先 rule select，再调用 helper
replay_bundle -> 直接 bundle.primary_context，再调用 helper
```

这样不会复制 gate 和 task factory 逻辑。

### 4. `proto/app_entry/habit_memory.py`

职责：把 Day 1-3 replay bundle 沉淀成 app-entry habit memory。

建议最小状态：

```json
{
  "schema_version": "app_entry_habit_memory_v1",
  "device_id": "...",
  "replay_days": [1, 2, 3],
  "total_hours_seen": 72,
  "active_hours": 57,
  "active_by_hour": {
    "0": {"seen": 3, "active": 2},
    "1": {"seen": 3, "active": 1}
  },
  "intensity_by_hour": {
    "9": {"count": 3, "sum": 42, "mean": 14.0}
  },
  "context_total_counts": {
    "finance_context": 18,
    "communication_social_context": 44
  },
  "context_by_hour": {
    "9": {
      "finance_context": 6,
      "communication_social_context": 3
    }
  },
  "primary_context_by_hour": {
    "9": {
      "finance_context": 2,
      "communication_social_context": 1
    }
  },
  "task_eligible_primary_hours": 12,
  "last_updated_day": 3,
  "last_updated_hour": 23
}
```

建议函数：

```python
def update_habit_memory_from_bundle(raw_memory, bundle) -> dict:
    ...
```

第一版不需要做复杂统计，只要保证 Phase 3 能用：

- 每小时 active 概率。
- 每小时 intensity 均值/分布。
- 每个 context 总频次。
- 每小时 context 偏好。
- 每小时 primary_context 偏好。

### 5. `proto/app_entry/snapshot.py`

可选。

如果不想新增文件，可以先在 agent 或 runtime 里写一个小 helper。长期建议独立出来。

职责：Day 3 结束时保存 Day 4 初始 snapshot。

建议 snapshot 字段：

```json
{
  "schema_version": "day4_world_specific_replay_snapshot_v1",
  "agent_id": 1,
  "device_id": "...",
  "world": "baseline_low_friction",
  "source": "talkingdata_day1_3_replay",
  "completed_replay_days": [1, 2, 3],
  "replay_bundle_hash": "...",
  "device_mapping_hash": "...",
  "helplessness_score": 23.4,
  "trust_in_apps": 65.0,
  "avoidance_tendency": 18.0,
  "task_domain_memory": {},
  "help_effect_memory": {},
  "recent_episode_buffer": [],
  "proto_bayesian_control_memory": {},
  "proto_bayesian_policy_memory": {},
  "proto_bayesian_controllability_lite_memory": {},
  "app_entry_habit_memory": {},
  "created_at_day": 3,
  "created_at_hour": 23
}
```

status key 建议：

```text
proto_day4_replay_snapshot
```

snapshot 是 world-specific 的。同一个 agent 在不同 world 中使用相同 Day 1-3 exposure，但由于 friction / support 条件不同，Day 4 snapshot 可以不同。

## 修改现有文件

### 1. `config_runtime.py`

需要新增 runtime config 字段：

```text
proto_app_entry_replay_bundle_path
proto_app_entry_replay_device_path
proto_app_entry_replay_days
```

如果采用 mode 方案，还要把 `VALID_TASK_ENTRY_MODES` 增加：

```text
app_context_replay_bundle
```

需要新增 guard：

- replay path 不能为空。
- replay path 不得包含 `validation`。
- replay device path 可以是现有 selected devices 文件，但 runtime 只能读取 `selected_rank` 和 `device_id`。
- replay days 默认 `[1, 2, 3]`。
- replay mode 第一版要求 `EVENT_DECISION_INTERVAL_MINUTES=60`。
- replay mode 下 start tick 对齐到 0:00；旧 mode 不受影响。

### 2. `proto/runtime.py`

当前 `assign_task_with_entry_decision()` 负责把 app entry decision 转成 task surface update。

建议新增分支：

```text
if normalized_mode == "app_context_replay_bundle":
    bundle = replay_source.bundle_for(agent_id, day, hour)
    decision = evaluate_replay_bundle_for_agent(...)
```

注意：

- replay source 不应每次重新创建，可以在更上层缓存。
- 如果 `existing_task is not None`，不能跳过 bundle replay；应记录本小时 exposure / habit memory / audit，但不重复生成 task。
- 如果 replay decision 没有 task，返回 `None, {}, False, decision`。
- 如果有 task，继续用现有 `build_task_surface_updates()`。

### 3. `proto/agent.py`

需要接入三件事：

1. 在 Day 1-3 replay mode 下，让 entry assignment 使用 replay bundle。
2. 每小时把 bundle 写入 habit memory。
3. Day 3 结束写 world-specific Day 4 snapshot。

最小改动位置在当前调用 `assign_task_with_entry_decision()` 附近。

需要新增/更新 status：

```text
proto_mobile_entry_decision
proto_app_entry_habit_memory
proto_app_entry_replay_audit
proto_app_entry_context_only_rows_json
proto_day4_replay_snapshot
```

注意：

- 不要让 context-only app use 触发 `apply_helplessness_update()`。
- 不要把 replay bundle 的所有 context 都变成 task。
- 不要在 Day 1-3 forced replay 时使用 LLM rerank app entry。
- 有 pending task 时，仍要记录本小时 replay exposure 和 habit memory。

### 4. `proto/app_entry/evaluator.py`

建议抽取 selected-context helper，避免 replay path 复制 gate/task 逻辑。

重构前：

```text
_evaluate_app_context_entry_for_agent()
  -> select app_context from prior
  -> gate
  -> task
```

重构后：

```text
_evaluate_app_context_entry_for_agent()
  -> select app_context from prior
  -> _evaluate_selected_app_context_entry(...)

evaluate_replay_bundle_for_agent()
  -> selected_app_context = bundle.primary_context
  -> _evaluate_selected_app_context_entry(...)
```

约束：

- 保持旧 `app_context_rule` 输出字段不变。
- 保持 stable hash payload 不变。
- 保持 task_id 格式不变，除非明确新增 replay mode 的 task_id prefix。

## Day / Hour 对齐

这是本轮最容易出 bug 的地方。

当前建议固定为：

```text
sim day 0, 00:00-23:00 -> TalkingData Day 1
sim day 1, 00:00-23:00 -> TalkingData Day 2
sim day 2, 00:00-23:00 -> TalkingData Day 3
sim day 3, 00:00       -> Day 4 开始
```

TalkingData bundle 中是 Day 1-7。

建议新增一个集中函数：

```python
def simulation_day_to_talkingdata_day(sim_day: int) -> int:
    return int(sim_day) + 1


def talkingdata_day_to_simulation_day(talkingdata_day: int) -> int:
    return int(talkingdata_day) - 1
```

不要在代码里到处写 `day + 1` 或 `day - 1`。

hour 也要统一：

```python
hour = int(round(tick_seconds)) // 3600 % 24
```

如果 `EVENT_DECISION_INTERVAL_MINUTES != 60`：

- 第一版建议直接 fail fast。
- 或者确保每个 `(agent_id, day, hour)` 只 replay 一次。

建议本轮先要求：

```text
EVENT_DECISION_INTERVAL_MINUTES=60
```

replay audit 同时记录：

```json
{
  "simulation_day": 0,
  "talkingdata_day": 1,
  "hour": 9
}
```

## Replay Decision Audit

replay decision 的 audit 至少包含：

```json
{
  "replay_audit_schema_version": "app_entry_replay_audit_v1",
  "entry_mode": "app_context_replay_bundle",
  "entry_layer": "hourly_app_entry_bundle",
  "source": "talkingdata_replay",
  "forced_replay": true,
  "uses_validation_data": false,
  "uses_post_outcome_information": false,
  "does_not_decide_strategy": true,
  "does_not_decide_outcome": true,
  "app_entry_does_not_update_psychology": true,
  "task_outcome_may_update_psychology": false,
  "uses_helplessness_state": false,
  "agent_id": 1,
  "device_id": "...",
  "simulation_day": 0,
  "talkingdata_day": 1,
  "hour": 9,
  "active": true,
  "active_event_app_exposures": 12,
  "app_context_counts": {},
  "primary_context": "finance_context",
  "selected_app_context": "finance_context",
  "task_occurrence_gate_enabled": true,
  "task_occurrence_probability": 0.14,
  "task_occurrence_gate_roll": 0.63,
  "task_occurrence_gate_passed": false,
  "entry_status": "task_eligible_context_no_task",
  "context_only_reason": "task_occurrence_gate_not_passed",
  "bundle_hash": "...",
  "device_mapping_hash": "..."
}
```

注意：

- `app_entry_does_not_update_psychology=true` 指的是 app entry decision 本身不更新心理。
- 如果 gate pass 后进入 task/outcome，`task_outcome_may_update_psychology=true`，后续 helplessness update 仍然正常发生。
- 可以暂时保留旧字段 `does_not_update_psychology` 作为兼容字段，但新 audit 应优先使用更清楚的两个字段。

## Context-Only App Use 记录

gate fail 或非任务 context 时，应记录轻量 app use，而不是 task episode。

建议记录到：

```text
proto_app_entry_context_only_rows_json
```

字段建议：

```json
{
  "simulation_day": 0,
  "talkingdata_day": 1,
  "hour": 9,
  "device_id": "...",
  "active": true,
  "active_event_app_exposures": 12,
  "primary_context": "communication_social_context",
  "context_only_reason": "app_context_only",
  "task_generated": false
}
```

不要把这些记录混入正式 task attempt rows，否则会污染 task completion / failure / helplessness 统计。

## Day 4 Snapshot

建议在 Day 3 最后一个小时处理完成后保存 snapshot。

触发条件：

```text
talkingdata_day == 3
hour == 23
replay days complete
```

snapshot 用于 Phase 3 和 Phase 5：

- Phase 3：Day 4-7 baseline rollout 从 baseline world 的 Day 4 memory/state 开始。
- Phase 5：各 friction world 从自己的 Day 4 world-specific snapshot 继续；paired comparison 检查同一 agent 使用相同 replay exposure，而不是要求四个 world 的心理状态完全相同。

本轮只需要保存 snapshot，不需要立刻消费 snapshot。

## 实施步骤

### Step 0: 保护当前 baseline

- [ ] 确认当前旧实验 tests 通过。
- [ ] 确认 `PROTO_TASK_ENTRY_MODE=app_context_rule` 旧路径不受影响。
- [ ] 记录当前 baseline 可跑命令。

### Step 1: Bundle type / validator

- [ ] 新增 `proto/app_entry/bundle.py`。
- [ ] 实现 `HourlyAppEntryBundle`。
- [ ] 实现 row/dict parser。
- [ ] 实现 schema validation。
- [ ] 单测 inactive hour。
- [ ] 单测 active hour。
- [ ] 单测 counts sum mismatch 会报错。
- [ ] 单测 invalid primary_context 会报错或产生明确 fallback audit。

### Step 2: Bundle loader / device mapping

- [ ] 新增 `proto/app_entry/bundle_loader.py`。
- [ ] 加载 Day 1-3 reference bundle。
- [ ] 加载 selected devices，但只读取 `selected_rank` 和 `device_id`。
- [ ] 建立 agent_id -> device_id 映射。
- [ ] 建立 `(device_id, day, hour)` 索引。
- [ ] 检查 10 x 3 x 24 完整性。
- [ ] 禁止读取 validation path。
- [ ] 记录 bundle hash 和 device mapping hash。
- [ ] 单测 agent-device 映射稳定。
- [ ] 单测 missing hour fail fast。
- [ ] 单测 selected devices 中 validation 相关字段不会进入 runtime decision。

### Step 3: Replay evaluator

- [ ] 新增 `proto/app_entry/replay.py`。
- [ ] 抽取 selected-context gate/task helper。
- [ ] replay active=false 时返回 no-app/context-only decision。
- [ ] replay non-task primary_context 时返回 context-only decision。
- [ ] replay task-eligible primary_context 时进入 occurrence gate。
- [ ] gate pass 后生成 DigitalTask。
- [ ] gate fail 后不生成 DigitalTask。
- [ ] audit 记录完整 bundle summary。
- [ ] audit 区分 `app_entry_does_not_update_psychology` 和 `task_outcome_may_update_psychology`。
- [ ] pending task 时记录 exposure，但跳过新 task generation。
- [ ] 单测 inactive/no-app 不生成 task。
- [ ] 单测 task-eligible + gate disabled 生成 task。
- [ ] 单测 task-eligible + gate enabled 按 deterministic roll 判断。
- [ ] 单测 pending task 不丢 replay exposure。

### Step 4: Habit memory

- [ ] 新增 `proto/app_entry/habit_memory.py`。
- [ ] 实现 `update_habit_memory_from_bundle()`。
- [ ] 写入 active_by_hour。
- [ ] 写入 intensity_by_hour。
- [ ] 写入 context_total_counts。
- [ ] 写入 context_by_hour。
- [ ] 写入 primary_context_by_hour。
- [ ] 写入 task_eligible_primary_hours。
- [ ] habit memory 只存聚合统计，不长期保存所有 raw hourly rows。
- [ ] 单测连续多个 bundle 更新后统计正确。

### Step 5: Runtime / agent wiring

- [ ] `config_runtime.py` 新增 replay 配置。
- [ ] `runtime.py` 支持 `app_context_replay_bundle`。
- [ ] `agent.py` 在每小时 entry decision 前更新 habit memory。
- [ ] `agent.py` 将 replay audit 写入 `proto_mobile_entry_decision`。
- [ ] `agent.py` gate fail 时写 context-only rows。
- [ ] `agent.py` gate pass 时继续旧 task 链。
- [ ] `agent.py` 有 pending task 时仍记录 replay bundle 和 habit memory。
- [ ] 确保旧 `app_context_rule` / `app_context_llm_rerank_online_mc` 行为不变。

### Step 6: Day 4 snapshot

- [ ] 实现 snapshot builder。
- [ ] Day 3 hour 23 后写入 `proto_day4_replay_snapshot`。
- [ ] snapshot schema 使用 world-specific 命名。
- [ ] snapshot 包含 world name。
- [ ] snapshot 包含 app_entry_habit_memory。
- [ ] snapshot 包含 helplessness/trust/avoidance。
- [ ] snapshot 包含 task_domain_memory / help_effect_memory / recent_episode_buffer。
- [ ] snapshot 包含 bayesian control/policy memories。
- [ ] snapshot 包含 replay_bundle_hash / device_mapping_hash。
- [ ] 单测 snapshot 字段存在。

### Step 7: Integration check

- [ ] 1 agent x 1 day replay smoke。
- [ ] 1 agent x 3 day replay smoke。
- [ ] 10 agents x 3 day replay smoke。
- [ ] 检查 Day 1-3 replay 后 helplessness 不异常飙升。
- [ ] 检查 task density 仍受 occurrence gate 控制。
- [ ] 检查 context-only rows 与 task episode rows 分开。
- [ ] 检查没有读取 validation bundle。
- [ ] 检查 replay mode 下 start tick 为 0:00。
- [ ] 检查同一个 agent_id 在四个 world 中 device_id 一致。
- [ ] 检查同一个 agent_id 在四个 world 中 replay_bundle_hash 一致。
- [ ] 检查每个 world 都生成自己的 Day 4 snapshot。

## 测试计划

新增测试：

```text
examples/digital_friction_mvp/tests/test_app_entry_bundle.py
examples/digital_friction_mvp/tests/test_app_entry_bundle_loader.py
examples/digital_friction_mvp/tests/test_app_entry_replay.py
examples/digital_friction_mvp/tests/test_app_entry_habit_memory.py
```

回归测试：

```bash
pytest examples/digital_friction_mvp/tests/test_app_entry_import_compat.py -q
pytest examples/digital_friction_mvp/tests/test_task_assignment.py -q
pytest examples/digital_friction_mvp/tests/test_runtime.py -q
pytest examples/digital_friction_mvp/tests/test_proto_agent_status_summary.py -q
pytest examples/digital_friction_mvp/tests/test_outcome_model.py -q
pytest examples/digital_friction_mvp/tests/test_state_update.py -q
```

数据测试：

```bash
pytest examples/digital_friction_mvp/tests/test_talkingdata_app_context_v3_strict.py -q
```

Full smoke 可以作为 Phase 1-2 的核心验收，但不能只看“程序是否成功退出”，还要检查 replay 关键字段。

也就是说：

```text
full smoke 成功退出
+ replay 关键字段检查通过
= Phase 1-2 通过
```

建议检查：

- 每个 world 是否完整跑完 Day 1-3 replay。
- 每个 world 是否生成自己的 Day 4 snapshot。
- 每个 agent 是否绑定正确 device_id。
- replay bundle 是否覆盖 Day 1-3。
- habit memory 是否包含 active_by_hour / context_total_counts 等字段。
- context-only rows 和 task episode rows 是否分开。
- task_generated_rate 是否仍受 occurrence gate 控制。
- audit 里 `uses_validation_data` 是否始终 false。
- replay mode 下 start tick 是否为 0:00。
- 没有读取 Day 4-7 validation bundle。

## Result Manifest / Summary

因为后续会同时保留新 replay 主路径和旧 legacy 路径，结果文件必须明确标注本次到底跑的是哪条 entry path。

建议在 config snapshot / manifest / summary 中加入：

```json
{
  "proto_task_entry_mode": "app_context_replay_bundle",
  "entry_path_family": "talkingdata_hourly_bundle_replay",
  "legacy_entry_path": false,
  "uses_hourly_bundle": true,
  "uses_forced_replay": true
}
```

旧路径则写：

```json
{
  "proto_task_entry_mode": "app_context_rule",
  "entry_path_family": "legacy_single_context_prior",
  "legacy_entry_path": true,
  "uses_hourly_bundle": false,
  "uses_forced_replay": false
}
```

建议新增 replay summary artifact：

```text
analysis/app_entry_replay_summary_<group_id>.csv
```

建议字段：

```text
world
agent_id
device_id
replay_hours_seen
active_hours
inactive_hours
active_event_app_exposures
context_only_hours
task_eligible_primary_hours
task_gate_pass_hours
task_generated_count
final_helplessness_score
final_trust_in_apps
final_avoidance_tendency
day4_snapshot_created
uses_validation_data_any
replay_bundle_hash
device_mapping_hash
```

最小验收：

- 每个 agent `replay_hours_seen = 72`。
- 每个 world 总 replay hours = `agent_count * 72`。
- `uses_validation_data_any = false`。
- `day4_snapshot_created = true`。

## 最小验收标准

Phase 1 验收：

- [ ] 能读取 Day 1-3 reference bundle。
- [ ] 能稳定映射 10 个 agent 到 10 个 device。
- [ ] 720 条 hourly bundle 全部通过 schema validation。
- [ ] runtime 禁止读取 validation path。
- [ ] device mapping 只使用 `selected_rank` 和 `device_id`。
- [ ] replay loader 缓存绑定 path 和 hash。

Phase 2 验收：

- [ ] Day 1-3 replay mode 能跑通。
- [ ] forced app entry 不调用 app-context prior selection。
- [ ] 所有 context counts 写入 habit memory。
- [ ] 只有 primary_context 进入 task occurrence gate。
- [ ] 一个小时最多一个 DigitalTask。
- [ ] context-only app use 不触发 helplessness update。
- [ ] gate pass 后复用现有 strategy / support / outcome / helplessness update。
- [ ] Day 3 结束生成 world-specific Day 4 snapshot。
- [ ] 有 pending task 时不丢 replay exposure。
- [ ] replay summary 关键字段可检查。
- [ ] 旧 app entry modes 不受影响。

## 风险与处理

### 风险 1: day index 错位

现象：

- Day 1 数据被当成 Day 0。
- Day 3 snapshot 没有在正确时刻生成。

处理：

- 增加 `simulation_day_to_talkingdata_day()`。
- 所有 replay lookup 只通过这个函数做转换。
- 测试 day/hour lookup。

### 风险 2: tick interval 不是 60 分钟

现象：

- 同一个小时 replay 多次。
- habit memory 重复计数。
- task density 偏高。

处理：

- 第一版要求 `EVENT_DECISION_INTERVAL_MINUTES=60`。
- 如果不是 60，直接 fail fast。
- 后续如有需要，再支持 per-hour idempotent replay。

### 风险 3: validation leakage

现象：

- runtime 误读 Day 4-7 validation bundle。

处理：

- loader 层路径 guard。
- config 层路径 guard。
- audit 写 `uses_validation_data=false`。
- 测试 validation path 报错。

### 风险 4: habit memory 太大

现象：

- status 里存太多 raw rows，影响运行。

处理：

- status 存 aggregate。
- raw replay row 只在 audit/log artifact 中保留必要摘要。

### 风险 5: context-only 记录污染 task metrics

现象：

- 普通 app 使用被当成 task failure 或 avoid。

处理：

- context-only rows 单独存。
- task attempt rows 只记录 gate pass 后的 DigitalTask。
- helplessness update 只在真实 task outcome 后调用。

### 风险 6: 新主路径切换影响旧实验回归

现象：

- `app_context_rule` 或 `app_context_llm_rerank_online_mc` 结果变化。

处理：

- 新主实验默认使用 `app_context_replay_bundle`。
- 旧 import 和旧 mode 保留，不删除、不反向改写。
- 旧路径作为 legacy / compatibility path，可通过显式 `PROTO_TASK_ENTRY_MODE` 继续运行。
- 回归测试必须覆盖旧路径。

## 完成后的状态

完成 Phase 1-2 后，我们应该能说：

```text
我们已经把 TalkingData Day 1-3 的小时级 app entry bundle 接入仿真，
让 agent 先经历真实可观测的 app 使用窗口，并沉淀出 habit memory、
episodic memory 和 Day 4 初始 structured state。

但 Day 4-7 的 app entry 还没有自主生成，held-out validation 和
helplessness feedback to app entry 仍属于后续 Phase 3-4。
```

这一步完成后，下一步才是：

```text
Phase 3: 用 Day 1-3 habit memory / needs / TPB 生成 Day 4-7 baseline hourly bundle
```
