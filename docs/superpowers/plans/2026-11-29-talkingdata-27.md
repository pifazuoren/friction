# 27 台参考设备数据包实施计划

**目标** 从现有 59 台设备中按登记年龄 ≥50 岁全选，生成可复算的七天数据包。模拟只使用前三天的输入。

**实现** 复用十人 v3 的严格类别映射、逐小时格式、按排名绑定设备的回放加载器和习惯记忆。Python、pandas 与 pytest 在本地离线运行。工作分为构建、数据复核、前三天特征和独立验收。

## Chunk 1 数据构建与验收

- [x] 将 `scripts/build_talkingdata_elderly_10_artifact.py` 的人数、设备选择与输出前缀参数化。旧十人入口及三个位置参数继续有效。年龄模式从 `agentsociety_data/elderly_v3` 选取全部达标设备，按有符号整数设备 ID 升序编号，并校验人数。运行 `python scripts/build_talkingdata_elderly_10_artifact.py --min-age 50 --device-count 27`。
- [x] 在 `scripts/talkingdata_cohort_quality.py` 复核 v3 清洗来源、事件主键、元数据、日期、类别、小时强度、两份事件切片及设备汇总。逐小时对照事件和汇总，缺行或矛盾在补网格前报错。注明无活动暴露时能从上游确认的观测状态。
- [x] 在 `scripts/talkingdata_cohort_profiles.py` 从只含第 1–3 天的表构建各设备的 24 钟点频率、强度、分类、昼夜节律和任务相关分布，生成 JSON 及带逐设备表格的中文 README。名单只含绑定所需的身份及登记元数据。
- [x] 在 `examples/digital_friction_mvp/tests/test_talkingdata_cohort_artifact.py` 通过正式加载器检查排名绑定、72 小时记忆及留出隔离，用改写留出记录后的重建比较绑定、回放、画像与提示所用的习惯输入。用原十人包复核同设备与同钟点数据。
- [x] 核验新包的 1,944、2,592、4,536 行和输出文件 SHA-256，换目录重建逐文件比对，校验原十人目录文件哈希。交付数据说明、审计和加载结果。

年龄模式的上述命令只写入 `agentsociety_data/elderly/27person_v1/`。禁止把扩大样本包的输出指向原 `10person/` 和 `10person_v3/`。对照 `outputs/talkingdata_59_phone_prices/talkingdata_59_event_time_summary.csv` 中的设备事件覆盖，把无活动暴露细分为仍有 App 明细、事件缺少 App 明细、未记录设备事件。

```sh
python -m pytest -q examples/digital_friction_mvp/tests/test_talkingdata_cohort_artifact.py
python scripts/build_talkingdata_elderly_10_artifact.py --min-age 50 --device-count 27 --output-dir /tmp/td27-repro
diff -qr agentsociety_data/elderly/27person_v1 /tmp/td27-repro
```

验收时比较 50 岁边界、27 个有符号整数 ID 的稳定顺序、与旧十人交集的逐小时类别（包括并列时的上游选择）。替换留出行为后，前三天回放文件、全量人物习惯输入及行为特征逐项一致。重建目录的文件名和每个文件的 SHA-256 相同。

## 实际验收

27 台设备的 4,536 个设备小时和 73,610 个独立活动事件–应用组合均已复核。生产加载器完成 1,944 个参考小时，648 个逐人逐钟点统计与前三天记录一致。5 台重合设备的 840 个七天小时在原有字段上完全一致。两个原十人目录内 26 个文件的哈希与开始工作前相同。以相同 v3 源表重建旧名单时，旧版脚本、新版脚本和原十人 v3 包的 11 个 CSV/JSONL 数据文件逐字节相同。

新包两次在不同目录构建，全部 15 个文件逐字节相同。`SHA256SUMS` 的 SHA-256 为 `fdd48f747ad809621ecf9eea51464cf58c3989e8660513d07a67e92502584f15`。[中文报告与逐设备结果](../../../agentsociety_data/elderly/27person_v1/README.md)
