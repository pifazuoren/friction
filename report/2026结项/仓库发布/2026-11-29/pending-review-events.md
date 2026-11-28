# 选了“先留着”后，什么时候还会看到同一件事

新版会记住人物已经回答过“先留着”。只要情况没有变化，该事项就待在账本里，第二个小时人物可以照常安排自己的生活。明确预约仍按约定时间出现。已暂缓的事项也可以在已知截止的最后一个可办理小时、家人从不可用变为可用、或本人上一小时实际打开过相关频道时再次出现。系统会把重新出现的原因带进选项，下一步仍由人物决定。[账本](../../../../examples/digital_friction_mvp/proto/hourly_intention.py) · [小时执行](../../../../examples/digital_friction_mvp/proto/agent.py)

每天新发的一项登录有自己的编号。今天又来了一个同类任务，昨天已经暂缓的任务会继续留在账本。暂缓时没有被展示的未来预约会保留。若任务选择已经生效，即使随后记录普通用机失败，也会执行暂缓。若任务本身没有收到合法答复，会保留尚未回答的事项，仍然有效的重新出现线索会带着原时点再呈现。[独立验收](../../../../examples/digital_friction_mvp/check_pending_reconsideration.py) · [连续小时回归](../../../../examples/digital_friction_mvp/tests/test_event_pending_forward.py)

## 用原四天的记录，单独重放调度

从第 3 天结束的实际账本出发，按原顺序重放 12 项任务。每个小时家人是否有空、上一个小时的手机活动、模型当时有没有作出有效的“先留着”决定，都取自旧实验。旧版的 132 个失败小时保留原来的缺失。逐项对照旧菜单后，新旧调度均看到了全部 12 项任务。这个比较固定了人物过去的选择，只测程序会在什么时候再次提问，没有重新调用模型。[逐时任务编号与计数](pending-review-replay.json)

| 人物 | 任务数 | 旧版展示次数 | 新版展示次数 | 新版首次展示后重复 | 已收到有效暂缓后仍重复 |
|---|---:|---:|---:|---:|---:|
| P01 | 4 | 204 | 10 | 6 | 0 |
| P02 | 4 | 204 | 13 | 9 | 0 |
| P03 | 4 | 204 | 34 | 30 | 0 |
| 合计 | 12 | 612 | 57 | 45 | 0 |

**原来的 600 次重复可拆成两部分。** 其中 555 次发生在人物已经明确暂缓之后，另 45 次发生在该事项尚无有效答复时。新版在这份历史里保留了这 45 次重问。举例来说，原答因低信心被旧程序拒绝时，回放会继续等人物作出有效选择。这四天的记录没有触发已暂缓事项重新出现的来源，所以有效暂缓后的展示降至零。若同时换用新的低信心接收规则，后续行为和展示次数需要另行实测。[旧版逐答复核](archived-confidence-replay.md)

## 重现

本轮代码在 `3abdc0d`。数字摩擦实验测试和平台用量记录测试合计 1,097 项通过。生产小时流程覆盖了跨午夜保留、收到真实家人可用线索后重新选择、到点未收到答复时保留原预约、处置完成后普通用机记录失败等情形。事件测试另核对了过期、错频道和上一次打开时间不匹配等情形。[事件来源回归](../../../../examples/digital_friction_mvp/tests/test_pending_review_event_sources.py)

在新的连续运行中，配合 `--goal-continuity persistent --task-phone-policy separate` 会默认使用 `--pending-review-policy event_v1`。旧账本从第 3 天存档继续时，沿用存档中的策略，缺少该字段时使用 `every_hour`。可显式指定两种策略进行对照。本人曾打开相关频道是可查证的联想线索，这一版还没有测量人物无外界线索时自发想起一件事的概率。

```sh
python examples/digital_friction_mvp/replay_pending_review_events.py \
  agentsociety_data/runs/scheduled_login/scheduled_login_20261129_002350_6efc9b \
  agentsociety_data/sqlite.db /tmp/pending-review-replay.json
```
