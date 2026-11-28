# 关于 App Entry Change Todo 的补充意见

本文整理对 `app entry change todo.md` 和 `appentryphase1-2todo.md` 的补充意见。核心方向是：保留现有 Phase 1-2 的主线，但把几个容易造成实验解释混乱的边界写得更硬。

## 1. 区分普通 app 使用和 task episode

需要明确：TalkingData 只提供 app exposure，不提供真实任务结果、求助行为或心理状态。

因此，不能把所有 app 使用都当成一次任务经历。普通 app 使用只能说明“这个小时出现了某类 app context”，不等于 agent 遇到了困难任务。

建议补充规则：

```text
所有 app_context_counts 进入 app-entry habit / exposure memory。
只有 primary_context 通过 task occurrence gate 后，才生成 DigitalTask。
只有 DigitalTask 产生 outcome 后，才允许写 task episode / attempt rows / helplessness update。
gate fail 或非任务 context 只写 context-only app use。
```

这里的 `task episode` 指一次完整的数字任务经历：

```text
DigitalTask 生成
-> agent 选择策略
-> outcome 发生
-> 写入经历
-> 可能更新 helplessness / trust / avoidance / confidence
```

## 2. 明确 no_app_context 的语义

`no_app_context` 不属于正式的 12 类 app context。它只是 inactive hour 的占位符，用来表示这个小时没有观察到 active app exposure。

建议补充规则：

```text
no_app_context 不是一种真实 app context。
no_app_context 不进入 APP_CONTEXT_SET。
no_app_context 永远不能进入 task occurrence gate。
no_app_context 只用于 inactive hour 的 audit / bundle 表达。
```

## 3. Replay 模式下 start_tick 应改为 0:00

当前仿真默认从 `day=0, time=06:00` 开始。如果直接 replay TalkingData Day 1-3，会出现自然日错位。

Replay 模式下更合理的时间对齐是：

```text
sim day 0, 00:00-23:00 -> TalkingData Day 1
sim day 1, 00:00-23:00 -> TalkingData Day 2
sim day 2, 00:00-23:00 -> TalkingData Day 3
sim day 3, 00:00       -> Day 4 开始
```

建议补充规则：

```text
PROTO_TASK_ENTRY_MODE=app_context_replay_bundle 时，environment start_tick 使用 0。
旧实验模式继续保持原来的 start_tick，不被 replay 改动影响。
```

## 4. Day 编号转换集中处理

TalkingData day 是 `1, 2, 3...7`，仿真 day 是从 `0` 开始。逻辑上可以 `+1 / -1`，但不能在代码里到处手写。

建议新增集中函数：

```python
def simulation_day_to_talkingdata_day(sim_day: int) -> int:
    return int(sim_day) + 1

def talkingdata_day_to_simulation_day(talkingdata_day: int) -> int:
    return int(talkingdata_day) - 1
```

建议 audit 同时记录：

```json
{
  "simulation_day": 0,
  "talkingdata_day": 1,
  "hour": 9
}
```

这样后续排查时不会混淆。

## 5. agent_id 到 device_id 的映射必须稳定、可审计

10 个 simulated agent 需要固定绑定 10 个 TalkingData device。这个映射不能依赖临时文件顺序或运行时偶然结果。

建议补充规则：

```text
agent_id 按升序排列。
device_id 按 selected_rank 排列。
二者一一对应。
如果 agent 数量超过 selected device 数量，直接 fail fast。
不要自动循环复用 device。
```

以下公开示例中的设备编号为虚构值。同一编号在各示例中始终指向同一台示例设备。

建议 audit 记录：

```json
{
  "agent_id": 1,
  "device_id": "-900001",
  "selected_rank": 1,
  "mapping_source": "selected_devices_rank_order"
}
```

## 6. validation leakage guard 要覆盖所有 replay 输入

Day 4-7 validation bundle 只能用于实验结束后的 held-out validation，不能在 runtime replay 或 Day 4-7 rollout 时被读取。

同时，`selected_devices.csv` 中可能包含 Day4-7 validation 相关字段。Runtime 可以用它绑定 device，但不能使用其中的 validation 信息参与决策。

建议补充规则：

```text
runtime 只能读取 Day1-3 reference bundle。
任何 replay bundle path 包含 validation，直接 fail fast。
device mapping 只允许使用 selected_rank 和 device_id。
不得使用 selected_devices.csv 中的 Day4-7 validation 字段参与 runtime 决策。
```

更稳的做法是生成一个 runtime-safe mapping artifact：

```csv
selected_rank,device_id
1,-900001
2,-900002
```

## 7. Bundle loader 可以缓存，但要绑定 path 和 hash

Day 1-3 replay 每小时都会查 bundle。如果每次 tick 都重新读 CSV，会拖慢运行；但如果缓存不检查文件变化，又可能读到旧数据。

建议补充规则：

```text
HourlyBundleReplaySource 可以缓存。
缓存 key 必须包含 bundle_path、device_mapping_path、replay_days。
缓存必须检查 bundle file hash 和 device mapping file hash。
路径或内容变化时，必须重新加载。
```

建议 audit 记录：

```json
{
  "bundle_hash": "...",
  "device_mapping_hash": "..."
}
```

## 8. habit memory 存聚合，daily reflection 存叙事

`habit memory` 和 `daily reflection` 不矛盾，但二者职责不同。

```text
habit memory = 结构化习惯账本
daily reflection = 每日叙事 / 心理解释
```

建议补充规则：

```text
proto_app_entry_habit_memory 存结构化统计。
proto_daily_reflection / proto_daily_reflection_history 存每日总结。
daily reflection 可以读取 habit memory 的摘要。
daily reflection 不应覆盖 habit memory 的计数。
如果两者冲突，结构化 habit memory 是事实源。
```

habit memory 不应长期保存所有原始 hourly rows。Agent status 中建议保存聚合统计：

```text
active_by_hour
intensity_by_hour
context_total_counts
context_by_hour
primary_context_by_hour
```

原始 replay row 如需保留，应进入 audit/log artifact，而不是长期塞进 agent status。

## 9. Day 4 snapshot 应改为 world-specific snapshot

原先如果写成“四个 friction worlds 从同一个 Day 4 snapshot 出发”，隐含前提是 Day 1-3 都在同一个正常世界中发生，Day 4 才分叉。但这和当前实验设定不完全一致。

更合理的理解是：四个 world 从 Day 1 就存在。它们使用相同的 TalkingData Day1-3 app exposure 进行 forced replay，但 task outcome / support / helplessness update 会受到各自 world 的 friction / support 设置影响。

因此，Day 3 结束后不应生成一个 common snapshot，而应生成各 world 自己的 Day 4 snapshot：

```text
baseline_low_friction_day4_snapshot
high_friction_low_assist_day4_snapshot
high_friction_high_assist_day4_snapshot
low_friction_high_assist_day4_snapshot
```

建议补充规则：

```text
Day 1-3 replay 在每个 world 中分别运行。
各 world 使用相同 agent-device mapping、相同 TalkingData hourly bundle、相同 seed。
各 world 的 task outcome / support / helplessness update 受自身 world 设置影响。
Day 3 结束后，各 world 生成自己的 Day 4 snapshot。
```

这样 snapshot 的意义是：

```text
记录同一个人、同一段 app exposure 历史，在不同 digital friction / support 环境中经过三天后形成的状态。
```

它不是为了让四个 world 从完全相同状态开始，而是为了固定每个 world 在 Day 4 开始时已经形成的心理和行为状态，方便后续 Day 4-7 rollout、复现和机制分析。

## 10. Phase 1-2 的边界建议

Phase 1-2 应继续保持保守，不提前做 Day 4-7 自主生成，也不提前实现完整 helplessness feedback to app entry。

建议 Phase 1-2 的完成口径调整为：

```text
我们已经能在 replay mode 下读取 Day1-3 hourly app entry bundle，
把所有 app_context_counts 写入 habit memory，
用 primary_context 接入 task occurrence gate，
并在每个 world 中生成对应的 Day4 world-specific snapshot。

Day4-7 memory-driven app entry rollout、
held-out validation、
helplessness feedback to app entry，
仍属于后续 Phase 3-4。
```

## 11. app_entry 相关新模块应集中放在 proto/app_entry/

Phase 1-2 新增的 replay 逻辑不要散落在 `agent.py` 或 `runtime.py` 里。它们应集中放在：

```text
examples/digital_friction_mvp/proto/app_entry/
```

建议模块边界：

```text
bundle.py
  只定义 HourlyAppEntryBundle 和基础校验

bundle_loader.py
  只负责读文件、建索引、agent-device mapping

replay.py
  只负责把 forced bundle 转成 MobileEntryDecision，并接入 task gate

habit_memory.py
  只负责把 app_context_counts 更新成 habit memory

snapshot.py
  只负责 Day4 snapshot 组装
```

`runtime.py` 和 `agent.py` 不移动，只做接线：

```text
runtime.py
  根据 mode 调用 replay / evaluator，不承担 bundle 业务细节

agent.py
  在合适时机调用 runtime，并把 decision / habit memory / snapshot 写回 status
```

这样可以保留 AgentSociety 原生 block-like 的职责边界，但不需要硬继承原生 `Block`。

## 12. 有 pending task 时不能丢掉 replay exposure

如果 agent 当前已经有未完成的 DigitalTask，旧逻辑通常会跳过新任务分配。这对 task assignment 是合理的，但不能因此跳过本小时 TalkingData bundle。

建议补充规则：

```text
replay mode 下，每小时都应读取 bundle 并写入 habit memory。
如果 existing_task is not None，不再生成新 DigitalTask。
但本小时 app exposure 仍然要记录到 habit memory / audit。
```

audit 建议记录：

```json
{
  "bundle_recorded": true,
  "task_gate_evaluated": false,
  "task_generated": false,
  "context_only_reason": "pending_task_skip_task_gate"
}
```

也就是说：有旧任务没做完时，可以不生成新任务，但不能假装这个小时没有 app 使用。

## 13. Phase 1-2 第一版只支持 hourly replay

当前阶段可以不实现复杂的重复 replay / idempotency 机制，但需要把粒度限制写清楚。

建议补充规则：

```text
Phase 1-2 replay mode 只支持 EVENT_DECISION_INTERVAL_MINUTES=60。
如果不是 60，直接 fail fast。
```

后续如果要支持 30 分钟或 15 分钟粒度，不只是重新清洗数据，还需要同步调整：

```text
bundle 粒度
loader lookup key
habit memory time bucket
task gate 触发频率
active_event_app_exposures 的统计单位
```

因此其他粒度属于后续扩展，不放进 Phase 1-2。

## 14. Full smoke 可以作为核心验收，但要检查 replay 字段

如果 API 余额和 LLM 配置已经稳定，Phase 1-2 可以使用 full smoke 作为核心验收。

但 full smoke 不能只看“程序是否成功退出”，还要检查 replay 关键字段。

建议验收项：

```text
1. 每个 world 是否完整跑完 Day1-3 replay。
2. 每个 world 是否生成自己的 Day4 snapshot。
3. 每个 agent 是否绑定正确 device_id。
4. replay bundle 是否覆盖 Day1-3。
5. habit memory 是否包含 active_by_hour / context_total_counts 等字段。
6. context-only rows 和 task episode rows 是否分开。
7. task_generated_rate 是否仍受 occurrence gate 控制。
8. audit 里 uses_validation_data 是否始终 false。
9. replay mode 下 start_tick 是否为 0:00。
10. 没有读取 Day4-7 validation bundle。
```

也就是说：

```text
full smoke 成功退出
+ replay 关键字段检查通过
= Phase 1-2 通过
```

## 15. Forced replay 不能调用 LLM rerank 决定 app entry

Day 1-3 forced replay 中，app entry 已经由 TalkingData bundle 给定。

因此：

```text
active / inactive 来自 bundle。
app_context_counts 来自 bundle。
primary_context 来自 bundle。
```

建议补充规则：

```text
PROTO_TASK_ENTRY_MODE=app_context_replay_bundle 时，
app entry 来源只能是 bundle.primary_context。
禁止调用 app_context prior selection。
禁止调用 LLM rerank app entry。
禁止使用 digital needs / TPB prompt 生成 app entry。
```

但 gate pass 后的任务链仍可按实验配置使用原有 LLM 机制：

```text
task appraisal
strategy deliberation
outcome trajectory
daily reflection
```

边界是：LLM 不能决定 Day1-3 app entry，但可以参与后续任务链。

## 16. audit 要区分 app entry 本身和 task outcome 的心理更新

Replay audit 里如果只写：

```json
{
  "does_not_update_psychology": true
}
```

容易被误解为整个小时都不能发生 helplessness update。

更准确的含义应该是：

```text
app entry decision 本身不更新心理。
如果 gate pass 后生成 DigitalTask，并产生 outcome，后续 task outcome 仍可更新 helplessness。
```

建议字段改得更清楚：

```json
{
  "app_entry_does_not_update_psychology": true,
  "task_outcome_may_update_psychology": true,
  "task_generated": true
}
```

如果 gate fail：

```json
{
  "app_entry_does_not_update_psychology": true,
  "task_outcome_may_update_psychology": false,
  "task_generated": false
}
```

## 17. 新主路径默认应为 app_context_replay_bundle

后续主实验应默认走 TalkingData replay 主线，而不是旧 single-context path。

建议配置口径：

```text
新的默认主路径：
PROTO_TASK_ENTRY_MODE=app_context_replay_bundle

旧路径继续保留，用于回归测试、对照实验或消融：
fixed_assignment
mobile_intention_rule
mobile_intention_llm_shadow
mobile_intention_llm_rerank_online_mc
app_context_rule
app_context_llm_rerank_online_mc
```

旧路径需要明确标记为 legacy / compatibility path：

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
  不是 Day1-3 TalkingData forced replay。
```

## 18. 默认 replay mode 需要默认数据路径和 fail fast

如果 `app_context_replay_bundle` 是新默认主路径，就必须配好默认输入路径。

建议默认值：

```text
PROTO_APP_ENTRY_REPLAY_BUNDLE_PATH=
agentsociety_data/elderly/10person_v3/talkingdata_elderly_10_reference_hourly_bundle_day1_3.csv

PROTO_APP_ENTRY_REPLAY_DEVICE_PATH=
agentsociety_data/elderly/10person_v3/talkingdata_elderly_10_selected_devices_runtime_mapping.csv

PROTO_APP_ENTRY_REPLAY_DAYS=1,2,3
```

如果默认文件不存在，直接 fail fast：

```text
replay bundle path missing -> fail fast
device mapping path missing -> fail fast
replay days empty -> fail fast
```

不能在 replay 配置缺失时自动切回旧路径，否则会出现“以为跑的是 replay，实际跑的是旧模式”的问题。

## 19. 结果 manifest / summary 必须标明 entry path family

因为后续会同时保留新 replay 主路径和旧 legacy 路径，结果文件必须明确标注本次到底跑的是哪条路径。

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

这样后续看实验结果时，不会混淆主实验和旧对照。

## 20. 四个 world 的 replay exposure 必须一致

四个 world 可以从 Day 1 开始就有不同 friction / support 设置，但它们的 Day1-3 TalkingData app exposure 输入应保持一致。

建议补充规则：

```text
四个 world 使用相同 agent-device mapping。
四个 world 使用相同 Day1-3 replay bundle。
四个 world 的 replay bundle hash 必须一致。
world-specific 差异只允许来自 env friction/support 和后续任务链。
```

summary 中建议记录：

```json
{
  "world": "high_friction_low_assist",
  "agent_id": 1,
  "device_id": "...",
  "replay_bundle_hash": "...",
  "device_mapping_hash": "...",
  "world_condition": "high_friction_low_assist"
}
```

验收时检查：

```text
同一个 agent_id 在四个 world 中 device_id 一致。
同一个 agent_id 在四个 world 中 replay_bundle_hash 一致。
```

这样可以确保不同 world 的差异主要来自 friction / support，而不是输入的 app exposure 不一致。

## 21. replay summary 是给研究者看的实验总表

建议新增 replay summary artifact，例如：

```text
analysis/app_entry_replay_summary_<group_id>.csv
```

它不是 agent memory，也不是 snapshot，而是实验结束后用于检查结果的总表。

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

```text
每个 agent replay_hours_seen = 72。
每个 world 总 replay hours = agent_count * 72。
uses_validation_data_any = false。
day4_snapshot_created = true。
```

## 22. 修正：不强制新建 runtime-safe device mapping 文件

重新检查当前十人数据后，`agentsociety_data/elderly/10person/` 和 `agentsociety_data/elderly/10person_v3/` 下实际存在的是：

```text
talkingdata_elderly_10_selected_devices.csv
```

当前没有单独的：

```text
selected_devices_runtime_mapping.csv
```

因此，不应把“生成单独 runtime-safe mapping 文件”作为硬要求。

更适合当前数据结构的规则是：

```text
runtime 可以继续读取现有 talkingdata_elderly_10_selected_devices.csv。
但 bundle_loader.py 必须只白名单读取 selected_rank 和 device_id。
其他字段一律不参与 runtime 决策。
```

原因是 `selected_devices.csv` 里确实包含 Day4-7 / validation 相关字段，例如：

```text
day4_7_active_hours_cleaned
day4_7_active_event_app_exposures
validation_primary_context
```

这些字段可以用于人工解释样本构建，但不能进入 runtime。

建议 audit 记录：

```json
{
  "device_mapping_source": "talkingdata_elderly_10_selected_devices.csv",
  "device_mapping_allowed_columns": ["selected_rank", "device_id"],
  "ignored_validation_columns": true
}
```

也就是说：文件可以继续用当前清洗出的十人文件，但程序只能看“排名和设备 ID”。

## 23. 十人样本选择和 runtime 使用要分开说明

`selected_devices.csv` 中的 `selection_role` / `selection_reason` 用于解释为什么选择这 10 个 TalkingData 用户。有些选择理由可能参考了 Day1-3 和 Day4-7 的整体代表性。

这不一定是问题，但需要把它和 runtime 使用分开：

```text
选 10 人 = 数据集构建步骤。
runtime replay / rollout = 实验运行步骤。
held-out validation = Day4-7 只在实验结束后用于评估。
```

建议补充说明：

```text
10-person subset selection is a dataset construction step.
Runtime does not use Day4-7 validation fields.
During simulation, selected_devices.csv is used only for selected_rank -> device_id mapping.
Day4-7 records are used only after rollout for held-out validation.
```

中文口径：

```text
十人样本选择属于数据集构建步骤。
仿真运行时只使用 selected_rank 和 device_id 做映射。
Day4-7 字段不进入 runtime，只用于实验结束后的 held-out validation。
```

## 24. Day1-3 forced replay 会暂时切断 helplessness -> app entry feedback

Day1-3 是 TalkingData forced replay。也就是说，不管 agent 前一小时的任务结果如何，下一小时 app entry 仍然按真实 bundle 强制给定。

因此，在 replay window 内：

```text
task outcome 可以更新 helplessness。
helplessness 不会反过来改变 Day1-3 的 app entry。
```

这不是 bug，而是 replay calibration 的设计代价。

建议补充规则：

```text
Day1-3 forced replay 固定 observable app exposure。
在 replay window 内，helplessness 不影响后续 app entry。
helplessness feedback to app entry 从 Day4-7 rollout 阶段开始实现。
```

也就是说：前三天是照真实数据回放，第四天以后 agent 自主生成 app entry 时，心理状态才会真正反过来影响行为。

## 25. Day1-3 的 task / outcome / helplessness 是 latent simulation，不是 TalkingData 标签

TalkingData 只告诉我们：

```text
某个 device 在某个小时用了哪些 app context。
```

它没有告诉我们：

```text
这个老人是否真的完成了支付。
这个老人是否真的求助了家人。
这个老人是否真的失败。
这个老人是否真的产生无助感。
```

因此，当 replay 的 `primary_context` 通过 task gate 后，系统生成 DigitalTask，并运行 strategy / outcome / helplessness update，这些都是模型机制模拟出来的 latent variables。

建议补充论文和文档口径：

```text
TalkingData provides observed app-entry exposure only.
Task occurrence, strategy, outcome, support response, and helplessness update are simulated latent processes.
They are not observed labels in TalkingData.
```

中文口径：

```text
TalkingData 只提供可观测 app 使用窗口。
任务发生、策略选择、结果、求助和无助感更新，都是模型内部生成的潜在机制变量。
```

这样可以避免把 TalkingData 解释成真实心理或真实任务结果标签。
