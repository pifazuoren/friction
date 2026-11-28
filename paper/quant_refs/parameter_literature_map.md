# Helplessness Parameters -> Literature Constraints (Revised)

这份表记录早期建模时参考的文献和提出的参数假设。表内范围与归一化数值属于历史设计；本批实验的基础增量请见 [state_update.py](../../examples/digital_friction_mvp/proto/state_update.py)。这些研究没有测量本模拟中每次登录、拒绝或求助后的个人心理增量。下列三个问题用于复核早期选择。

1. 哪些变量和关系有理论或观察依据
2. 研究者给这些关系假设了怎样的顺序和量级
3. 哪些地方只能说是 **literature-constrained heuristic calibration**

---

## 0. 使用规则

### 0.1 归一化锚点

建议继续把：

- `failure_after_attempt = 1.0 standard failure unit`

作为归一化锚点。

之后其他参数都先用“相对于一次标准失败”的比例来讨论，再映射回代码值。

### 0.2 证据强度分级

- `强`：所列研究直接涉及相关机制
- `中`：所列研究报告了相关变量的关联或干预前后变化
- `弱-中`：所列研究间接涉及相关变量

### 0.3 最安全的写法

> 文献用于选择变量和提出机制假设。表中的排序、单次增量和区间由研究者设定，在作出行为解释前需用独立观察检验。

---

## 1. 修订后的映射表

| 参数 / 规则 | 主要来源 | 证据强度 | 早期设计采用的建模假设 | 文献**不能**直接支持什么 | 启发式归一化区间（`failure_after_attempt = 1.0`） | 历史归一化值 | 判断 |
|---|---|---|---|---|---|---|---|
| `failure_after_attempt` | `learned_helplessness_and_learned_controllability_review_2025` | 强 | 失败应提高 helplessness，可作为标准失败单位 | 不能直接给出绝对事件增量 | 固定 `1.0` | `1.00` | 待检验 |
| `failure_even_with_help` | `learned_helplessness...`; `digital_feedback_health_information_anxiety_self_efficacy_2025` | 中 | 如果高质量帮助本应缓冲，那么“有帮助仍失败”更接近高不可控失败，应高于普通失败 | 不能把 mediation beta 直接换算成事件级加分 | `1.15 ~ 1.40` | `1.25` | 待检验 |
| `abandon_midway` | `learned_helplessness...`; `older_adults_perceptions_of_technology_tablet_barriers_2017` | 弱-中 | “已经进入任务又放弃”应高于单纯回避，但低于明确失败 | 缺少直接事件级量化证据 | `0.60 ~ 0.85` | `0.75` | 待检验 |
| `avoid_without_attempt` | `older_adults_technology_anxiety_self_efficacy_digital_public_services_2024` | 中 | 回避往往是经由效能感/有用性感知等中介累积形成，不应与显性失败等量 | 不能把中介占比直接翻成单轮 avoid delta | `0.20 ~ 0.40` | `0.25` | 待检验 |
| `success_with_help` | `digital_feedback_health_information_anxiety_self_efficacy_2025`; `interventions_for_addressing_digital_exclusion_older_adults_2025` | 中 | 早期设计假设帮助成功能缓解无助；实际变化可能为零，也可能随帮助方式而异 | 不能由 feedback beta 直接推出单次恢复幅度 | `-0.50 ~ -0.80` | `-0.75` | 待检验 |
| `success_self` | `learned_helplessness...`; `smartphone_psychological_wellbeing_technophobia_older_women_2025`; `digital_anxiety_to_empowerment_older_adults_2026` | 强-中 | 早期设计给自主成功较大的恢复幅度，累积性有待验证 | RCT 效应量不能直接等于“单次成功事件”的 delta | `-0.90 ~ -1.30` | `-1.25` | 待检验 |
| `support_buffer` | `digital_feedback_health_information_anxiety_self_efficacy_2025`; `factors_influencing_technophobia_chinese_older_patients_2025` | 中 | 支持应是中等强度保护因素，不能弱到无效，也不能强到完全抹平失败 | 回归 beta 不能直接映射为 `buffer = x` | `low 0.00 ~ 0.10`; `mid 0.20 ~ 0.35`; `high 0.45 ~ 0.70` | `0 / 0.25 / 0.625` | 待检验 |
| `uncontrollability_delta` | `learned_helplessness...`; `digital_feedback_health_information_anxiety_self_efficacy_2025` | 强-中 | “努力与结果脱钩”的主观不可控感应额外加重 helplessness，且高不可控应大于中不可控 | 缺少能直接锁定 `+1`、`+2` 的外部事件级证据 | `mid 0.20 ~ 0.35`; `high 0.40 ~ 0.70` | `0.25 / 0.50` | 待检验 |
| `repetition_delta` | `learned_helplessness...`; `older_adults_technology_anxiety_self_efficacy_digital_public_services_2024` | 强-中 | 连续失败应单调上升并逐渐饱和，不能指数爆炸 | 文献不能精确区分“第 2 次应加多少、第 3 次应加多少” | 第2次 `0.20 ~ 0.35`; 第3次 `0.35 ~ 0.60`; 第4次及以上 `0.50 ~ 0.80` | `0.25 / 0.50 / 0.75` | 待检验 |

---

## 2. 可供检验的早期参数排序

早期模型采用了下列顺序。成功项比较的是恢复幅度的绝对值。

1. `failure_even_with_help > failure_after_attempt`
2. `abandon_midway > avoid_without_attempt`
3. `success_self > success_with_help`
4. `support_buffer` 应为中等强度，而不是 0 或“万能抵消器”
5. `repetition_delta` 应单调上升但饱和
6. `uncontrollability_delta` 应额外加重失败，但不应大过基础失败本身

可以在同一人物、相同任务与共同起点下比较两种经历，分别观察判断与实际执行。

---

## 3. 哪些地方要避免过度声称

### 3.1 `abandon_midway`

这一项最适合写成：

> 模型分别记录进入任务后退出与未开始。两类经历对无助感的差别仍需观测。

不建议写成：

> 文献支持 `abandon_midway = 0.75`

### 3.2 `avoid_without_attempt`

最稳妥的写法是：

> 该研究区分了焦虑、有用性感知和使用意向。单次拒绝的原因需要分别记录。例如，任务价值低足以解释拒绝时，当前规则保留该次选择，将其全局心理惩罚设为零。

不建议写成：

> 文献证明 avoid 的合理区间就是 `0.20 ~ 0.40`

### 3.3 `success_self`

最稳妥的写法是：

> 技能训练研究观察到干预前后的技术恐惧变化。自主完成、家人指导和他人代办在同一项数字任务上的差别需要单独检验。

---

## 4. 关键证据，重新压成“参数语言”

### A. 数字反哺、效能与焦虑的关联

`digital_feedback_health_information_anxiety_self_efficacy_2025` 的本地 PDF 文本可核到这些结果：

- digital feedback -> anxiety: `β = -0.396`
- digital feedback -> self-efficacy: `β = 0.700`
- self-efficacy -> anxiety: `β = -0.401`
- indirect effect: `β = -0.2806`

这些是调查模型中数字反哺、自我效能与焦虑的关联。模型可以提出不同帮助方式有不同后果的假设。单次帮助的心理增量、排序和最低幅度仍待测量。

### B. 为什么回避不能和失败等量

`older_adults_technology_anxiety_self_efficacy_digital_public_services_2024` 支持：

- technology anxiety 对 behavior intention 没有显著直接作用
- 主要通过 `TA -> PU -> BI` 与 `TA -> SE -> PU -> BI` 等间接路径影响行为
- 其中两条路径分别占总效应 `37.7%` 与 `59.3%`

它支持的是：

- 回避更像累积后果，而不是和“明确失败”同等级的一次性打击

它**不**支持的是：

- 直接从 `37.7%`、`59.3%` 反推出 avoid 的事件级 delta

### C. 自主完成与掌握技能的假设

`learned_helplessness_and_learned_controllability_review_2025` 强调：

- learned helplessness 的核心是“行动与结果脱钩”
- learned controllability 的核心是“行动有效”

`smartphone_psychological_wellbeing_technophobia_older_women_2025` 又给出：

- 技能训练后 technophobia 明显下降
- 干预组 technophobia 的前后变化效应量 `Cohen's d = 1.928`

它们共同支持的是：

- 将个人对操作结果的可控感作为候选机制
- 在同类新任务上实测独立尝试、求助与退出，并允许两种帮助经历产生相同选择

它们**不**支持的是：

- “单次 success_self 就必须等于某个固定 d 值”

### D. 为什么支持不能设成“万能抵消器”

`factors_influencing_technophobia_chinese_older_patients_2025` 的本地 PDF 文本可核到：

- eHealth literacy: `β = -0.290`
- self-efficacy: `β = -0.138`
- social support: `β = -0.178`
- `R² = 0.372`, `adjusted R² = 0.353`

它支持的是：

- support 确实是保护因素
- 但它只是多因素系统的一部分
- 所以 support buffer 应明显有效，但不能大到“失败被完全抹掉”

---

## 5. 历史参数的归一化示例

早期版本按 `failure_after_attempt = 4 -> 1.0` 归一化：

- `failure_even_with_help = 5 -> 1.25`
- `abandon_midway = 3 -> 0.75`
- `avoid_without_attempt = 1 -> 0.25`
- `success_with_help = -3 -> -0.75`
- `success_self = -5 -> -1.25`
- `support_buffer(mid) = 1 -> 0.25`
- `support_buffer(high) = 2.5 -> 0.625`
- `uncontrollability(mid) = 1 -> 0.25`
- `uncontrollability(high) = 2 -> 0.50`
- `repetition_delta = 1 / 2 / 3 -> 0.25 / 0.50 / 0.75`

这些数值记录当时的选择。当前实现的基础增量为独立成功 −1.4、帮助成功 −0.7、尝试后失败 +0.6，最终更新还会受更新模式及其他规则影响。

## 6. 论文或汇报可用的表述

> Prior research motivated our choice of perceived control, self-efficacy and social support as candidate mechanisms. Event-level updates and their relative ordering are modeling assumptions. We evaluate whether factual memories change subsequent actions with computed psychological feedback held constant, and compare the simulated choices with independent observations where available.

## 7. 证据备注

### 7.1 关于 `digital_feedback_health_information_anxiety_self_efficacy_2025`

本地自动抽取 JSON 曾失败，但其核心系数已通过直接 PDF 文本提取重新核对：

- `β = -0.396`
- `β = 0.700`
- `β = -0.401`
- indirect effect `β = -0.2806`

该研究可用来解释为什么同时观察家庭支持、自我效能与焦虑。事件级参数还需要相应的行为与心理测量。
