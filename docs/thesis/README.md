# 《基于大模型智能体的老年人数字抵触形成与演进机制研究》结项写作材料

## 项目组最初要回答什么

早期项目汇报原件第 2、7、15 页分别说明问题背景、研究空白和预期产出。团队提出的研究假设是，连续数字摩擦可能经由主观不可控感、自我效能下降和回避，逐渐形成数字抵触。团队计划构建动态机制模型，开展基于 AgentSociety 的 LLM 智能体平行世界实验，并形成论文初稿。第 15 页把向社区提交新模块列为设想。项目组随后在早期设计中提出正常环境、高摩擦低辅助、低摩擦高辅助三种对照，并关注同一人物的尝试、求助、延期、放弃和恢复意愿。引用目标时可写“项目组早期汇报提出”。[早期汇报原页节选](project-aims.pdf) · [原始实验设计](../../examples/digital_friction_mvp/friction_preliminary_design.md)

汇报原件共 16 页，节选保留原页码和排版。原文件 SHA-256 为 `f9e5202226f1760d9db61af6dc4def411b43914aec349374de921ba3b40309db`。原始汇报和早期设计用于还原研究初衷。正式立项申报书的逐字条款仍需以项目组提交的原件核对。

## 学校对创新训练项目的要求

学校要求提交一篇学术论文，依次具备课题名称、摘要、关键词、正文和参考文献。摘要在 300 字以内，关键词不超过 5 个，正文不少于 8,000 字，文献综述原则上不少于 1,000 字。附件写明查重率超过 20% 为不合格。项目组拟定的 10,000–12,000 字是写作目标。正式查重结果由学校流程确定。[学校附件 3](school-appendix-3.docx)

成稿使用 A4 双面打印、蓝色封皮、左侧装订，页码位于右下角，示例为 1/10。正文宋体小四、两端对齐、首行缩进两个汉字符、行距 20 磅、段前段后均为零。论文标题黑体三号加粗居中，一级标题黑体四号顶左，其他标题黑体小四、缩进两个汉字符。标题层级按“一、”“（一）”“1、”“（1）”编排。发布的附件为本地带“查重率超过20%”条款的 `-2.docx` 副本，文件 SHA-256 为 `d7cde934d74f8521445d0b9ec5127368b33cb334af9133130c9338339032b02e`。[学校附件 3](school-appendix-3.docx)

## 正文写作证据

| 章节 | 可以据实写入的内容 | 可核对的材料 |
|---|---|---|
| 一、绪论 | 连续经历怎样影响下次办事，哪些机制属于待检验假设，项目为何采用平行世界 | [早期汇报](project-aims.pdf)、[原始设计](../../examples/digital_friction_mvp/friction_preliminary_design.md) |
| 二、文献综述与理论基础 | 数字不平等与抵触、可控性、自我效能、感知有用性、家庭支持与代理操作、LLM 社会实验的方法和效度 | [文献目录](../../paper/README.md)。按题名或 DOI 回到原论文，核对样本、方法和结论 |
| 三、仿真模型构建 | 实际执行的小时决策、进入数字任务、任务评价、模型评分与规则融合抽样、帮助和成败、状态与记忆更新 | [居民执行流程](../../examples/digital_friction_mvp/proto/agent.py)、[小时决策](../../examples/digital_friction_mvp/proto/app_entry/)、[策略](../../examples/digital_friction_mvp/proto/attempt_strategy.py)、[帮助协议](../../examples/digital_friction_mvp/proto/support_protocol.py)、[成败结算](../../examples/digital_friction_mvp/proto/outcome_model.py)、[心理更新](../../examples/digital_friction_mvp/proto/state_update.py)、[经历记忆](../../examples/digital_friction_mvp/proto/experience_memory.py) |
| 四、数据来源与实验设计 | 设备选入、登记年龄与合成人物属性、回放与留出、配对单位、结果指标、技术缺失、离线验证 | [27 人画像与验收](../../examples/digital_friction_mvp/cohorts/27person_v1/README.md)、[公开观测表与质量统计](../../examples/digital_friction_mvp/cohorts/27person_v1/observations/)、[清洗与建包](../../scripts/build_talkingdata_elderly_10_artifact.py) |
| 四、前期研究 | 28 份编号问卷的招募口径和情境自报，十人先导实验的观察及技术限制 | [问卷材料](../../问卷材料_编号r001-r028_四份/)、[十人形成与缓解](../../report/2026结项/仓库发布/2026-11-29/clinic-formation-worlds.md)、[十人延迟预约](../../report/2026结项/仓库发布/2026-11-29/clinic-delay-10x7.md) |

### 三种协议的时间安排

| 协议 | 时间安排 | 当前证据 |
|---|---|---|
| 形成与缓解的环境对照 | 从同一第 3 天末分叉。第 4 天在三种环境办理检验预约。第 5 天回到统一环境，面对新的门诊预约 | 十人有正式模型结果。27 人已完成共同存档恢复和任务发布的离线检查。[执行程序](../../examples/digital_friction_mvp/run_clinic_formation_worlds.py) |
| 延迟预约的经历对照 | 给定第 4 天的经历，比较第 5 天与第 7 天，即 24 与 72 小时后对新任务的选择 | 十人有正式模型结果。27 人已完成三种经历的离线安装及还原检查。[执行程序](../../examples/digital_friction_mvp/run_clinic_delay_week.py) |
| 拟议的七天三环境对照 | 第 1–3 天共同起点，第 4–6 天持续施加不同环境，第 7 天统一环境检验持续性 | 论文写作讨论中提出的方案。27 人七天固定回答联调用于验证记录和评分，正式模型结果待补 |

27 台参考设备来自既有的 59 台设备。所有登记年龄达到 50 岁的设备均被纳入，共 27 台，其中 6 台登记年龄至少 60 岁。上游 59 台曾按活动记录覆盖筛选。28 份问卷为另一批受访者的自报材料，两批样本各有自己的编号与研究用途。前三天的设备记录提供个人用机习惯，后四天的设备记录供事后比较。程序设定的状态变化、模型的行动和现实观察各自支持不同层次的推论。[设备质量统计](../../examples/digital_friction_mvp/cohorts/27person_v1/observations/cohort-quality.json) · [问卷方法说明](../../问卷材料_编号r001-r028_四份/调查方法与结果_编号r001-r028.docx)
