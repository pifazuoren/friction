# 七天与平行世界实验的人数适配 Implementation Plan

> **For agentic workers:** Use subagent-driven development for the independent runner, scoring and review work. Steps use checkbox syntax for tracking.

**Goal** 让同一套实验按 1 至 30 位居民配置运行，用提供的 27 份画像和前三天设备数据核验实际绑定。

**Architecture** 七天入口解析一套画像、设备表和回放输入。后续世界从同一份已核验的第 3 天存档读取居民名单，评分按实际人数计算分母。审计表只在离线核对时读取。

**Tech Stack** Python 3.11、AgentSociety、pytest、CSV 与 JSON。

## Chunk 1 输入、运行与验收

- [x] 在 `examples/digital_friction_mvp/experiment_cohort.py` 解析默认十人、27 人或自定义输入，校验按排名选用的画像与参考设备。把用户的两份文件原样保存在项目内，核对登记资料、前三天分布及审计表中的合成设定。
- [x] 在 `examples/digital_friction_mvp/run_social_memory_week.py` 接入同一份输入，核对预检、实际启动、归档和事后评分使用的路径与哈希，保留原十人名单。按人数复核家庭帮助者与数据覆盖。
- [x] 在 `examples/digital_friction_mvp/run_clinic_delay_week.py`、`run_clinic_formation_worlds.py` 与对应 `score_clinic_*.py` 按经过验证的存档确定名单，核对源数据、72 小时前缀、时点、结果和资源预算，兼容旧十人归档。
- [x] 用回归测试覆盖原十人、27 份实际画像、30 份测试输入、名单错配和人数越界。用真实画像及本地固定回答跑完七天，从第 3 天还原三种服务环境，并在实际模型请求内容中核对合成性格。[离线验收与运行方法](../../../examples/digital_friction_mvp/cohorts/27person_v1/README.md)
