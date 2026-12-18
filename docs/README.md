# PatroLink 文档导航

以下命令从仓库根目录运行。先按[现场手册](A-1213.md)核对 Python 构建和依赖版本。只看实验结果时可直接打开下表的报告。

## 按任务查找

| 任务 | 操作说明 | 代码或结果 |
|---|---|---|
| 了解设备和网络 | [选型与变更](00-选型与修改说明.md) | [板端节点](../tools/board_node.py) |
| 采集训练数据 | [实地采集流程](实地采集流程.md) | [数据台账](../data/README.md) |
| 接收相机视频 | [链路与相机采集](03-链路与相机采集.md)、[板端清单](B-1213.md) | [视频与链路同步记录](../analysis/video_link_join.json) |
| 训练与评估 | [预测器](04-预测器.md) | [候选评估](../analysis/field_1213/README.md) |
| 理解调度动作 | [日志字段](01-日志字段.md)、[动作契约](02-动作契约.md) | [策略实现](../runtime/policies.py) |
| 回放与对比 | [面板操作](05-可视化面板.md) | [七组消融](../analysis/ablation/README.md) |
| 运行现场实验 | [电脑端操作](A-1213.md) | [首轮 15 回合](../analysis/field_1-15_README.md) |
| 准备演示 | [结果与问答](06-答辩要点.md)、[三分钟讲稿](defense-1213.md) | [冻结参数](../config/field_1213.json) |

## 离线检查

```powershell
python scripts/check_contract.py
python scripts/validate_log.py logs/sample_frames.jsonl --strict --summary
python scripts/field.py check --candidate models/field_1213/candidate.json --frozen
python scripts/field.py plan --end 15
```

前两条检查日志格式，第三条检查正式候选并执行一次推理，最后一条打印计划。以上操作均不连接板子。

## 模型和阈值

- **正式实验**使用[候选配置](../models/field_1213/candidate.json)指定的 HGB 模型和 0.45 阈值。运行时通过 `scripts/field.py run --candidate models/field_1213/candidate.json --frozen` 传入。每回合 120 秒。
- **独立调度**直接运行 [episode.py](../runtime/episode.py) 时，默认加载历史模型 `models/model.joblib`，阈值为 0.50。复现正式候选的回放需同时指定 `--model` 和 `--threshold`。回放本身不会执行冻结检查。
- **重新训练**用 [prepare_field.py](../scripts/prepare_field.py) 生成独立目录。保留配套的模型、候选配置和评估结果。新模型与冻结模型的文件摘要可能不同。

## 三种统计口径

| 对象 | 统计单位 | 结果与含义 |
|---|---|---|
| 预测器 | 以 0.2 秒步长生成窗口，统计非静默轨迹的事件 | 171 次事件中预警 89 次。命中事件的提前量中位数为 4.2 秒，计算时向事件前回看 5 秒。模型预测时域为 1 秒。 |
| 离线调度 | 每秒决策一次，12 条轨迹各跑 7 组配置 | 同一批 138 次事件中，规则、前瞻、滞回分别提前降档 27、40、39 次。各折用另外 11 条轨迹训练。 |
| 现场调度 | 每回合执行一种策略，另外两种记录影子决策 | 5 个场景各测 3 种策略，每组合 1 回合。实际执行回合分别命中 11/28、8/20、15/38。45 份日志对应 15 回合。 |

静默误报统计模型预警，静默误降统计降档动作。处于最低档时，预测概率超过阈值也可能保持原档。相机视频独立编码，调度动作控制四档模拟码流。

## 历史资料

[调度器开发准备](调度器开发准备.md)记录实现前的接口设计。[历史模型](../models/README.md)与预测器第 7、10、11 节对应早期实验。候选目录的 [replay.csv](../analysis/field_1213/replay.csv) 使用全量拟合模型在训练轨迹上回放，和逐轨迹留出的七组消融分开报告。
