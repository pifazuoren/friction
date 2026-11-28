# Bundle 修改意见：从单一 need 改成多需求压力生成 hourly bundle

## 核心问题

现在如果把 Day 4-7 的 app entry 设计成：

```text
一个 current_digital_need
-> 一个 primary_context
-> 一个 task gate
```

会把真实手机使用行为压得太扁。

真实 TalkingData 数据本身没有 `need` 标签。它只告诉我们：

```text
这一小时用了哪些 APP
这些 APP 被映射成哪些 app context
每个 context 出现了多少次
哪个 context 最多
```

所以真实数据逻辑是：

```text
observed app events
-> app_context_counts
-> primary_context
```

不是：

```text
need
-> bundle
```

因此后续 Day 4-7 生成模型里，`Digital Needs` 应该被理解为 latent motivation layer，而不是从 TalkingData 直接观测到的真实标签。

## 推荐修改方向

不要设计成：

```text
一个 digital need
-> 一个 bundle
```

更合理的是：

```text
多个 digital need pressures
+ habit / rhythm / recent memory
+ TPB context scoring
-> 一个 hourly app entry bundle
```

也就是说，一个小时里可以同时存在多个数字需求压力：

```json
{
  "finance_need": 0.70,
  "social_need": 0.50,
  "tool_need": 0.20,
  "entertainment_need": 0.10,
  "avoidance_need": 0.05,
  "no_app_need": 0.02
}
```

这表示：

```text
这一小时金融需求最强，
但社交、工具、娱乐等需求也可能同时存在。
```

最终生成的 bundle 可以是：

```json
{
  "active": true,
  "active_event_app_exposures": 9,
  "app_context_counts": {
    "finance_context": 5,
    "communication_social_context": 3,
    "device_tool_context": 1
  },
  "primary_context": "finance_context"
}
```

这里 `primary_context = finance_context` 只表示 finance 是这一小时最主要的 app context，不表示这一小时只有金融需求，也不表示只使用了金融 APP。

## 建议的新流程

### 1. Activity Rhythm Layer

先判断这一小时是否可能 active，以及使用强度大概多少。

输入可以包括：

```text
hour-of-day
day-of-week
Day 1-3 habit memory
recent app use
daily rhythm
```

输出：

```text
active_probability
expected_intensity_level
expected_active_event_app_exposures
```

### 2. Digital Need Pressure Layer

不要只输出一个 `current_digital_need`。建议输出多个需求压力：

```text
digital_need_pressures
dominant_digital_need
need_confidence
need_reasoning
```

示例：

```json
{
  "dominant_digital_need": "finance_need",
  "digital_need_pressures": {
    "finance_need": 0.70,
    "social_need": 0.50,
    "habitual_check_need": 0.35,
    "entertainment_need": 0.12,
    "avoidance_need": 0.08,
    "no_app_need": 0.02
  },
  "need_confidence": 0.76,
  "need_reasoning": "Day 1-3 shows recurring finance use in this hour, with concurrent social checking habit."
}
```

这里 `dominant_digital_need` 可以保留，用来解释主导动机；但不能把它当成唯一需求。

### 3. Candidate App Context Layer

根据多个 need pressures 生成候选 app contexts，而不是只根据一个 need 单选 context。

候选来源：

```text
个体 Day 1-3 使用过的 app contexts
老年群体 common app contexts
当前多个 digital need pressures 对应的 contexts
habitual contexts
no_app_context
```

例如 `finance_need` 很强时，候选里不应该只有：

```text
finance_context
```

也可以保留：

```text
communication_social_context
device_tool_context
media_entertainment_context
```

因为现实中老人处理金融事务时，可能同时问家人、查短信验证码、顺手看消息。

### 4. TPB / Context Scoring Layer

对每个候选 app context 打分，而不是只对一个 need 打分。

三个 TPB 维度可以这样理解：

```text
attitude:
这个老人是否愿意 / 习惯使用这个 context？

subjective_norm:
当前时间、生活情境、家人提醒、社会服务要求是否推动使用？

perceived_control:
当前摩擦、数字信心、helplessness、recent failures、support availability 下，是否觉得自己能顺利用？
```

输出应该是每个 candidate context 的 score / weight：

```json
{
  "context_scores": {
    "finance_context": {
      "attitude": 0.72,
      "subjective_norm": 0.64,
      "perceived_control": 0.48,
      "final_weight": 0.55
    },
    "communication_social_context": {
      "attitude": 0.80,
      "subjective_norm": 0.50,
      "perceived_control": 0.78,
      "final_weight": 0.35
    }
  }
}
```

### 5. Bundle Generator

根据：

```text
active_probability
expected_intensity
digital_need_pressures
context_scores
Day 1-3 habit intensity range
```

生成完整 hourly app entry bundle：

```json
{
  "active": true,
  "active_event_app_exposures": 9,
  "app_context_counts": {
    "finance_context": 5,
    "communication_social_context": 3,
    "device_tool_context": 1
  },
  "primary_context": "finance_context",
  "dominant_digital_need": "finance_need",
  "digital_need_pressures": {
    "finance_need": 0.70,
    "social_need": 0.50,
    "tool_need": 0.20
  }
}
```

### 6. Primary Context Derivation

`primary_context` 应该从 `app_context_counts` 中派生出来。

它的作用是：

```text
给 task occurrence gate 使用
```

不是：

```text
代表这一小时唯一需求
代表这一小时唯一 app context
代表真实数据里观测到了 need
```

完整 `app_context_counts` 仍然必须保留给：

```text
habit memory
exposure memory
Day 4-7 validation
hourly intensity analysis
context preference analysis
```

## Day 1-3 与 Day 4-7 的边界

### Day 1-3 Replay

Day 1-3 是真实 TalkingData forced replay：

```text
observed app events
-> app_context_counts
-> primary_context
```

这一阶段不应该给每个小时强行标注真实 need。

也不要把：

```text
primary_context = finance_context
```

反推成：

```text
current_digital_need = finance_need
```

Day 1-3 只沉淀：

```text
habit memory
exposure memory
hourly rhythm
intensity pattern
context preference
task experience
```

### Day 4-7 Rollout

Day 4-7 baseline 是 agent 自主生成：

```text
habit memory / recent memory / helplessness / support / friction
-> digital_need_pressures
-> candidate contexts
-> TPB context scoring
-> hourly app entry bundle
-> primary_context
-> task gate
```

这时 Digital Needs 是仿真模型里的隐变量，用来解释和生成行为，而不是 TalkingData 标签。

## 对原计划的具体修改建议

1. 把 `current_digital_need` 改为可选的 `dominant_digital_need`。

2. 新增：

```text
digital_need_pressures
```

3. 明确 `Digital Needs Layer` 不直接决定 `primary_context`。

4. 明确 `TPB Decision Layer` 输出完整 bundle，而不是只输出一个 selected context。

5. 明确 `primary_context` 是从 bundle 中派生出来给 task gate 用的。

6. 明确即使 `dominant_digital_need = finance_need`，bundle 也可以包含 social / tool / media 等 context。

7. 明确 Day 1-3 replay 不标注真实 need，Day 4-7 rollout 才使用 latent digital needs。

## 一句话总结

更好的设计是：

```text
真实数据没有 need；
Day 1-3 replay 只保留观测到的 app_context_counts；
Day 4-7 生成时，用多个数字需求压力和 TPB/context scoring 生成完整 bundle；
primary_context 只是从 bundle 中派生出来给 task gate 用。
```
