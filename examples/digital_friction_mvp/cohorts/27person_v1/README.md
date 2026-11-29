# 用 27 份合成画像运行七天与平行世界实验

实验人数参数 `--agents` 接受 1–30，人数指模拟居民，每位另配一位家庭帮助者。当前成套提供 27 份合成画像和 27 台参考设备。默认 1–10 人使用原十人样本，11–27 人使用此包的前 N 位。要在这批新画像中单跑 P01 或前十位，显式传入 `--data-dir agentsociety_data/elderly/27person_v1`。运行 28–30 人时，须通过 `--profiles` 和 `--data-dir` 提供足量且一一对应的画像与设备。

从仓库根目录运行 `python examples/digital_friction_mvp/run_social_memory_week.py --agents 27 --days 7 --check` 即可预检自然时段实验。多人运行会自动启用居民按小时选择行动的 `opportunity_v1` 模式。

## 画像与设备

[profiles_27.json](profiles_27.json) 保存合成年龄、职业、性格、经历、家庭叙述和三项初始化参数。模拟器把画像中的 `persona` 写入居民记忆的 `personality` 字段，供任务评价及策略判断读取。作者这次设定的年龄为 50–72 岁，其中 6 位满 60 岁。源设备的登记年龄和性别单独保存在设备表里。

[profiles_27_audit.csv](profiles_27_audit.csv) 保留作者的原始核对表。P01–P27 按绑定排名连接画像和参考设备。审计表里的前三天活动摘要与设备数据逐人相符。审计表中的初始无助感、信任和回避均与程序根据三项合成参数计算的结果相符。各任务的初始自我效能还会按任务难度调整。家庭联系设定保存在画像的背景故事中。审计表用于离线复核，实际输入给模型的习惯取自前三天回放。[数据质量与覆盖统计](observations/cohort-quality.json)

### 可在仓库核对的设备观测

公开表沿用 P01–P27，保留每小时的暴露数、应用类别、来源事件数和明细覆盖状态。与本地逐小时包相比，表中的设备号换成了人物编号，并省去了重复存储同一批指标的 JSON 列。下列数据来自设备。人物职业、家庭和起始心理分数来自上面的合成画像。

| 文件 | 用途 |
|---|---|
| [前三天设备记录](observations/day1-3.csv) | 1,944 行，用于核对回放和习惯特征，1,257 个设备小时有活动 App 暴露。 |
| [后四天留出记录](observations/day4-7.csv) | 2,592 行，供模拟结束后评分。有 886 个设备小时没有活动 App 暴露，其中 831 个没有设备事件，55 个有事件但缺应用明细。两者均无法证明用户当时放下了手机。 |
| [前三天个人习惯](observations/behavior-day1-3.json) | 逐人的日活动、同钟点频率、类别分布、暴露强度和任务相关类别。 |
| [类别分布](observations/category-distribution.csv) · [质量清单](observations/cohort-quality.json) | 分时段的类别份额、纳入标准、登记人口统计、覆盖缺口及源文件和公开表的哈希。 |

原运行以本机数据包中的设备号绑定并校验存档。取得上游清洗数据后，可运行 `python scripts/build_talkingdata_elderly_10_artifact.py --min-age 50 --device-count 27` 重建原包。公开表用于研究复核，后四天留出记录只在事后比较时读取。

## 七天运行

在仓库根目录、已安装 AgentSociety 的 Python 环境运行。下列命令只做离线预检。会用实际加载器核验 27 个绑定及 1,944 个回放小时，并核对第 4–7 天待评分的 2,592 个设备小时。留出活动标签只供事后评分。正式运行使用同一条命令去掉 `--check`。

```sh
python examples/digital_friction_mvp/run_social_memory_week.py \
  --agents 27 --days 7 --scheduled-login --hourly-intention-mode opportunity_v1 \
  --goal-continuity persistent --task-phone-policy separate --needs-sees-actionable-tasks \
  --hourly-confidence-contract annotate_v1 --paired-environment-seed 101 --check
```

## 从第 3 天的同一个状态分叉

下列命令为正式实验建立共同起点，只推进前三天。期间的模拟任务可能调用模型。成功后，程序打印源运行目录和存档目录，并用 SQLite 的三份逐日记录、家庭绑定和回放数据核对这批居民。

```sh
cert_dir=agentsociety_data/runs/clinic27-prefix
python examples/digital_friction_mvp/run_social_memory_week.py \
  --agents 27 --clinic-prefix "$cert_dir" --scheduled-login --hourly-intention-mode opportunity_v1 \
  --goal-continuity persistent --task-phone-policy separate --needs-sees-actionable-tasks \
  --hourly-confidence-contract annotate_v1 --paired-environment-seed 101
```

在同一终端按存档中记录的组名找到源运行，再检查各分支。形成与缓解对照在第 4 天施加不同服务环境，第 5 天给三组相同的新任务。延迟挂号对照继续到第 7 天，检验 24 小时和 72 小时后的选择。

```sh
group=$(python -c 'import json, sys; print(json.load(open(sys.argv[1]))["group"])' "$cert_dir/day3-prefix-check.json")
source_run="agentsociety_data/runs/scheduled_login/$group"
python examples/digital_friction_mvp/run_clinic_formation_worlds.py check \
  agentsociety_data/runs/clinic27-formation --source-run "$source_run" --certificate-dir "$cert_dir" --agents 27
python examples/digital_friction_mvp/run_clinic_delay_week.py check \
  agentsociety_data/runs/clinic27-delay --source-run "$source_run" --certificate-dir "$cert_dir" --agents 27
```

分支预检通过后，将对应命令的 `check` 改为 `run` 会执行正式模型实验。三个世界均从同一批居民及其家庭帮助者的完整存档恢复。27 人形成与缓解对照的外部请求上限为 16,200 次，延迟挂号对照为 22,950 次，均含重试。可用 `--max-http` 主动调低上限，预检与运行使用同一值。

## 本次离线核验

七天联调用本地固定回答驱动原生模拟器，外部模型请求为 0。以下数字衡量流程覆盖。

| 检查 | 结果 |
|---|---|
| 画像进入决策 | 27 人的第 3 天存档、任务评价请求与策略请求均出现本人的合成性格。两份画像资料与用户提供的文件逐字节一致。 |
| 七天记录与评分 | 核对 1,944 个回放人时。第 4–7 天每天记录并评分 648 个决策人时，四天共 2,592 个。27 人均通过跨天记录检查。 |
| 家庭绑定与存档 | 独立核验了第 3 天存档中的 27 对居民与帮助者，以及 SQLite 中的 81 条居民日末记录。 |
| 三种服务环境 | 在相同的第 3 天存档上预检正常环境、高摩擦低辅助、低摩擦高辅助。每种环境均向 27 人发放第 4 天和第 5 天的预约任务，共 162 份。 |
| 延迟挂号 | 在同一存档上，27 人均完成三种过往经历的安装与还原检查。 |
| 人数边界 | 单独用测试资料初始化 30 位居民和 30 位帮助者，逐人核对设备、家庭关系和性格。0 人和 31 人均在启动前被拒绝。 |
| 历史兼容 | 用旧十人归档重放分支前的 9 个小时，共 90 个居民人时。两套平行世界实验的历史归档也通过重新评分。 |

实验目录的 1,321 项回归测试通过。正式模型下的办理、求助和回避比例，需要用正式运行的回答另行估计。
