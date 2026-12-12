# PatroLink

室内巡检场景的链路感知传输与推理调度原型。2026 数智融合大赛项目。

板端（STM32MP257，Linux）通过 2.4 GHz WiFi 把链路指标与视频送到笔记本；本仓库负责采集、预测、调度、评估与展示。

## 1. 现在能做什么

| 能力 | 状态 | 命令 |
|---|---|---|
| 链路采集（RTT/丢包/RSSI + 模拟码流） | 可用，MP257 实机联调通过 | `python tools\pc_collect.py doctor --board <板子IP>` |
| 板端运行中切档（`tier` 指令） | 本机回环自测通过，待实链验证 | `python runtime/tests/test_board_tier.py` |
| 相机推流（IMX335 → H.264 → RTP） | 板端已编译验证，待联调 | 见 `docs/03-链路与相机采集.md` 第 2 节 |
| 链路风险预测（2 s → 1 s） | 已用 `data/` 12 条实测数据训练，产物入库 `models/` | 见 `models/README.md` |
| 链路调度器（回放 / 在线，三策略） | 回放可用（`data/` 12 条实测）；在线已在本机回环跑通，待实链验证 | `python runtime\episode.py --trace data/probe_*.csv` |
| 可视化面板 | 可用（采集回放 / 时间线回放 / 模型评估 / 数据总览） | `streamlit run panel\app.py` |
| 离线数据分析（分场景 / 阈值扫描） | 可用（`data/` 12 条实测） | `python ml/analyze_thresholds.py` |

## 2. 文件地图（找不到东西时看这里）

| 路径 | 作用 |
|---|---|
| `docs/00-选型与修改说明.md` | 设备、地址、流程、文档结构的约定与理由，以及每次修改的记录 |
| `docs/实地采集流程.md` | **链路采集的操作手册**：出发前检查、开机、自检、逐条采集、点位、注入、续采、备份、训练 |
| `docs/01-日志字段.md` | 时间线日志的 50 个字段（契约 v0.2，改字段先看这里） |
| `docs/02-动作契约.md` | 调度动作、`act_reason` 标签与码流档位（契约 v0.2） |
| `docs/03-链路与相机采集.md` | 两条通路概览、链路采集的入口命令、相机推流（CamStream）与相机排障 |
| `docs/04-预测器.md` | 预测器原理、指标口径、训练与结果解读；调度器怎么用概率（第 8 节）、阈值选型（第 10 节）、三策略回放对比（第 11 节） |
| `docs/05-可视化面板.md` | 面板启动、页签说明（含时间线回放）、数据源 |
| `docs/06-答辩要点.md` | 对比现有方案、创新点、预设问答 |
| `docs/调度器开发准备.md` | 调度器的开发规格（已按它实现）：仓库现状、接口、策略规则、日志格式、验收标准 |
| `tools/board_node.py` | **板端**节点：UDP 探测回显 + 模拟码流（可在运行中切档）+ 链路状态上报 |
| `tools/pc_collect.py` | **笔记本**采集器：`doctor` 自检、`run` 单条、`plan` 按计划逐条 |
| `tools/rtp_monitor.py` | 相机 RTP 流统计（帧率/码率/丢包/抖动） |
| `tools/fake_rtp_sender.py` | 无板端时模拟 RTP，联调监控用 |
| `tools/panel_smoke.py` | 面板冒烟测试（CI 用；把能选的时间线日志逐条打开） |
| `tools/board_start.sh` / `board_stop.sh` / `patrolink-node.service` | 板端节点启停与开机自启 |
| `plans/collect_plan_onsite.json` | 实地采集计划：11 条、约 63 分钟 |
| `ml/build_dataset.py` | 把 `data/probe_*.csv` 切成 2 s 窗口样本 |
| `ml/train_predictor.py` | 训练 + 评估（留一 trace / 时间划分） |
| `ml/make_demo_traces.py` | 合成演示数据（只用于跑通流程） |
| `ml/analyze_thresholds.py` | 分场景指标 + 判定阈值扫描（离线，不依赖板子） |
| `runtime/episode.py` | **调度器入口**：回放（不需要板子）或在线跑一个调度回合；`--policy rule\|lookahead\|hysteresis` |
| `runtime/features.py` / `policies.py` / `predictor.py` / `timeline.py` | 特征（与训练样本同口径）、三种策略、预测器封装、时间线日志写出 |
| `runtime/tests/` | 调度器的测试：特征对齐、策略、回放确定性、板端 `tier` 指令、在线闭环（本机回环） |
| `scripts/eval_episode.py` | 把回放 / 在线日志汇总成三策略对比表 |
| `analysis/` | 离线分析产物：报告、分场景表、阈值扫描表与图；三策略回放对比摘要 `p2_policy_summary.csv` |
| `panel/app.py` | Streamlit 面板：采集回放 / 时间线回放 / 模型评估 / 数据总览 |
| `scripts/check_contract.py` | 校验文档表格与 `schema/timeline.fields.json` 一致 |
| `scripts/validate_log.py` | 校验时间线日志（字段、类型、时延自洽、码流阶段的规则） |
| `scripts/read_log.py` | 读取日志示例 |
| `schema/timeline.fields.json` | 字段契约的机器可读版本 |
| `logs/sample_frames.jsonl` | 合法样例日志（v0.2：视觉阶段 + 码流阶段） |
| `traces/` | 采集输出（不入库），确认质量后把保留条目移入 `data/` |
| `runtime/*.jsonl` 等 | 调度器每回合的产物：日志、事后标签 `.labels.csv`、参数 `.meta.json`（不入库）；面板"时间线回放"直接读 |
| `data/` | **入库的正式采集数据集**：12 条正式 trace、台账 `manifest.csv` 与质量说明（`data/README.md`） |

历史方案（ESP32-S3 链路探针）已被 STM32MP257 板端节点取代，相关代码已移除；需要时从 git 历史恢复。设备、地址、流程的约定和理由见 `docs/00-选型与修改说明.md`。

## 3. 三分钟跑通链路

```powershell
pip install -r requirements.txt

# 板端（SSH 登录后）：查地址、启动节点
# ip -4 addr show wlan0
# cd /home/root/patrolink && ./start.sh

# 笔记本：地址不写死，先设一次环境变量（命令提示符里写成 set PATROLINK_BOARD=<板子IP>）
$env:PATROLINK_BOARD="<板子IP>"

# 一键自检，最后一行应为"链路已跑通"
python tools\pc_collect.py doctor

# 采一条：30 秒，带 4 Mbps 模拟码流
python tools\pc_collect.py run --label test --duration 30 --load 4mbps
```

产物在 `traces/`：`probe_*.csv/.json`、`boardlink_*.csv`、`frames_sink_*.csv`、`manifest.csv`；确认质量后移入 `data/` 入库。
每条命令也可以直接带 `--board <板子IP>`。完整流程（出发前检查、开机、自检、点位、注入、续采、判读、备份）见 `docs/实地采集流程.md`。

## 4. 训练、调度与面板

```powershell
# 训练（正式数据集在 data/；traces/ 里新采的数据确认质量后移入 data/）
python ml\build_dataset.py --traces "data/probe_*.csv" --out ml\artifacts\dataset.csv
python ml\train_predictor.py --data ml\artifacts\dataset.csv --split trace --out ml\artifacts\trace

# 调度器 · 回放（不需要板子）：一条 trace × 三种策略，产物在 runtime/
python runtime\episode.py --trace data/probe_wall_5m_20261130_220206.csv
python runtime\episode.py --trace "data/probe_*.csv"                        # 全部 12 条
python scripts\validate_log.py "runtime/*.jsonl" --strict
python scripts\eval_episode.py "runtime/p2_replay_*.jsonl" --out analysis/p2_policy_summary.csv

# 调度器 · 在线（板端节点在运行；地址的传法和采集一样）
python runtime\episode.py --mode online --label wall_5m --duration 120 --policy hysteresis
python runtime\episode.py --mode online --label wall_5m --duration 120 --policy hysteresis --shadow rule lookahead

# 面板（"时间线回放"页签直接读 runtime/ 里的日志）
streamlit run panel\app.py        # http://localhost:8501
```

回放和在线共用同一套特征、预测、决策代码；三策略的差别、档位、防抖规则见 `docs/02-动作契约.md`，取法的理由见 `docs/00-选型与修改说明.md` 的 2.8。
回放结果是样本内的（模型就是用这 12 条 trace 训练的），怎么读见 `docs/04-预测器.md` 第 11 节。
指标口径见 `docs/04-预测器.md`；面板说明见 `docs/05-可视化面板.md`。

## 5. 约定

- **契约优先**：改字段要同步 `schema/timeline.fields.json`、`docs/01-日志字段.md`、`logs/sample_frames.jsonl`，升版本号，并跑 `python scripts/check_contract.py` 与 `python scripts/validate_log.py logs/sample_frames.jsonl --strict`。
- **数据**：真实链路实测为主；`tc netem` 注入用于扩增与对照；合成数据只用于跑通流程，不作为实验证据。
- **设备**：板端为 STM32MP257，节点是 `tools/board_node.py`；ESP32-S3 探针是已移除的历史方案。
- **地址**：文档和代码里不写死设备 IP，每次开机后查出来，用 `--board` 或环境变量 `PATROLINK_BOARD` 传入。
- **流程**：链路采集以 `docs/实地采集流程.md` 为准，计划是 `plans/collect_plan_onsite.json`；要改流程先改手册，再改其他文档。
- **分支**：功能改动走 feature 分支 + PR；CI 必须绿（契约、日志、脚本语法、链路采集回环、RTP 监控、ML 冒烟、调度器、面板冒烟）。
- **环境**：Python 3.10+；`scripts/` 四个脚本零依赖；调度器的特征、策略、日志写出只依赖 numpy，加载模型才用到 scikit-learn / joblib。CI 用 3.11，没有 pytest，测试文件都能直接运行。文件统一 UTF-8。

## 6. 下一步待办（2026-12-06 制定；12-18 交作品）

已完成：实地采集（`data/` 12 条 trace：11-30 全部 11 个点位，12-04 重采断连条目，见 `data/README.md`）与预测器实测重训（`models/`，留一法评估见 `models/metrics.json`）。

当前结论（决定下面 P2 的做法，依据 `models/metrics.json`）：平均口径下模型与 rule 基线接近（logreg AUC 0.72、hgb 0.73、rule 0.73）；预测的价值在**断连场景**（logreg AUC 0.96）与**提前量**（中位 4.4 s，基线没有）；hgb 在干净链路误报最高 2.98 次/分，logreg 在注入丢包场景接近失效（AUC 0.54）。调度器用哪个模型、阈值取多少，先做选型再写闭环。（12-12 已定：梯度提升、阈值 0.50，见 `docs/04` 第 10 节。）

| # | 任务 | 谁 | 时间 | 需要板子 | 验收 | 进度（12-12） |
|---|---|---|---|---|---|---|
| P0 | 板端支持运行中切档 | Fzl | 12-06～08 | 仅实链验证 | 切档不中断码流，码率变化在笔记本侧可见 | 代码完成，本机回环通过；**实链验证待做** |
| P1 | 时间线日志 v0.2 | Fzl | 12-08～10 | 否 | 一回合日志过 `validate_log.py --strict` | 完成 |
| P2 | 模型选型 + 调度器三策略 | Fzl | 12-10～13 | 仅在线验证 | `--policy rule\|lookahead\|hysteresis` 同一回合可对比 | 完成；在线闭环本机回环通过，**实链验证待做** |
| P3 | 相机联调（CamStream → rtp_monitor） | 同学 | 12-08～12 | 是 | 有真画面；视频码率记进日志 | 待联调 |
| P4 | 对照实验与消融 | 共同 | 12-13～16 | 部分 | 主结果表 + "提前量—误报率"散点 | 工具就绪，有样本内试跑；对照实验待做 |
| P5 | 面板接入时间线日志 | 同学 | 12-12～15 | 否 | 能回答"这一帧为何降级" | 完成（时间线回放页签） |
| P6 | 报告与演示 | 共同 | 12-15～18 | 录制需要 | 12-18 可提交 | 按计划 |

### P0 板端运行中切档
- `tools/board_node.py` 新增 `tier` 指令：`tier level=0..3` 对应约 4 / 3 / 2 / 1 Mbps，切换不停流、帧号连续；当时没有码流在发，就按这一档开始发。
- 档位映射到 `docs/02-动作契约.md` 的动作（4/3/2/1 Mbps 对应 L0–L3，L3 是保底档）。
- 本机回环自测：`python runtime/tests/test_board_tier.py`（实测帧率跟着档位变、切换瞬间没有停顿、帧号连续）。**实链验证放在板子会话。**

### P1 时间线日志 v0.2
- 一回合一个 JSONL，逐秒快照：链路特征对应的统计量、`pred_p_degrade_1s` / `pred_risk` / `pred_model_hash`、动作 + `act_reason` + `exec_switched`、码流统计；共 50 个字段。
- 已同步升版：`schema/timeline.fields.json`、`docs/01`、`logs/sample_frames.jsonl`、`scripts/check_contract.py`、`scripts/validate_log.py`。
- 13 维特征本身不进日志，写在同名的 `.labels.csv` 里（和事后标签一起，供评估对照）。

### P2 模型选型 + 调度器三策略
- 选型：分场景指标对比 logreg / hgb / rule，扫描判定阈值，结论在 `docs/04` 第 10 节。
- 三策略在 `runtime/policies.py`：`rule`（只看实测）/ `lookahead`（加载 `models/model.joblib`，概率 ≥ 0.50 即降档）/ `hysteresis`（升档另需连续 2 拍低风险）。
- 回放与在线共用同一套决策代码；回放不占板子。在线一回合执行一种策略，其余用 `--shadow` 只记决策，同一份数据下对比。
- 测试：`python runtime/tests/test_*.py`（可以直接运行，也可以 `python -m pytest runtime/tests`）。
- 样本内的回放对比（12 条实测 × 三策略）在 `analysis/p2_policy_summary.csv`，怎么读见 `docs/04` 第 11 节：带预测的策略静默误降少得多，但滞回和前瞻在这批数据上几乎分不出来。

### P3 相机联调
- CamStream 推流到笔记本，`tools/rtp_monitor.py` 出帧统计；与链路采集同开时把视频码率写进日志；更新本表"现在能做什么"。

### P4 对照实验与消融
- 三策略 × 场景（干净 / 隔墙 / 走动 / 注入 / 断连），回放为主、实链复测为辅；消融：去预测（=rule）、去滞回。
- 工具已就绪：`python runtime/episode.py --trace …` 加 `python scripts/eval_episode.py`。现有回放用的是训练过的 12 条 trace（样本内），正式对照要另采数据；设计场景时要覆盖链路反复抖动的情况，否则滞回和前瞻分不出来。

### P5 面板接入时间线日志
- 回放一回合：决策、链路、帧三层对照（"时间线回放"页签读 `runtime/*.jsonl`）。

### P6 报告与演示
- `docs/06` 证据清单按最终实验补全；PPT、演示脚本、一键复现检查。

### 板子会话安排（集中三次，每次按 `docs/实地采集流程.md` 第 1 节做准备）
1. 约 12-09：部署 P0；切档实链验证；P2 在线首跑一回合，日志落盘过校验。
2. 约 12-12：P3 相机联调；三策略在线各跑一遍。
3. 约 12-15/16：P4 实链实验；演示录制。

截至 12-12 还欠板子的两件事，并入下一次板子会话：`tier` 切档的实链验证（第 1 项），调度器在线模式首跑（第 1、2 项）。在线前先把板端的 `tools/board_node.py` 更新到带 `tier` 指令的版本。
