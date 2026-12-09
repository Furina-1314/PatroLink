# PatroLink

室内巡检场景的链路感知传输与推理调度原型。2026 数智融合大赛项目。

板端（STM32MP257，Linux）通过 2.4 GHz WiFi 把链路指标与视频送到笔记本；本仓库负责采集、预测、评估与展示。

## 1. 现在能做什么

| 能力 | 状态 | 命令 |
|---|---|---|
| 链路采集（RTT/丢包/RSSI + 模拟码流） | 可用，MP257 实机联调通过 | `python tools\pc_collect.py doctor --board <板子IP>` |
| 相机推流（IMX335 → H.264 → RTP） | 板端已编译验证，待联调 | 见 `docs/03-链路与相机采集.md` 第 2 节 |
| 链路风险预测（2 s → 1 s） | 已用 `data/` 12 条实测数据训练，产物入库 `models/` | 见 `models/README.md` |
| 可视化面板 | 可用 | `streamlit run panel\app.py` |
| 离线数据分析（分场景 / 阈值扫描） | 可用（`data/` 12 条实测） | `python ml/analyze_thresholds.py` |

## 2. 文件地图（找不到东西时看这里）

| 路径 | 作用 |
|---|---|
| `docs/00-选型与修改说明.md` | 设备、地址、流程、文档结构的约定与理由，以及每次修改的记录 |
| `docs/实地采集流程.md` | **链路采集的操作手册**：出发前检查、开机、自检、逐条采集、点位、注入、续采、备份、训练 |
| `docs/01-日志字段.md` | 时间线日志的 47 个字段（契约，改字段先看这里） |
| `docs/02-动作契约.md` | 调度动作 7 个 + `act_reason` 标签 |
| `docs/03-链路与相机采集.md` | 两条通路概览、链路采集的入口命令、相机推流（CamStream）与相机排障 |
| `docs/04-预测器.md` | 预测器原理、指标口径、训练与结果解读 |
| `docs/05-可视化面板.md` | 面板启动、页签说明、数据源 |
| `docs/06-答辩要点.md` | 对比现有方案、创新点、预设问答 |
| `tools/board_node.py` | **板端**节点：UDP 探测回显 + 模拟码流 + 链路状态上报 |
| `tools/pc_collect.py` | **笔记本**采集器：`doctor` 自检、`run` 单条、`plan` 按计划逐条 |
| `tools/rtp_monitor.py` | 相机 RTP 流统计（帧率/码率/丢包/抖动） |
| `tools/fake_rtp_sender.py` | 无板端时模拟 RTP，联调监控用 |
| `tools/panel_smoke.py` | 面板冒烟测试（CI 用） |
| `tools/board_start.sh` / `board_stop.sh` / `patrolink-node.service` | 板端节点启停与开机自启 |
| `plans/collect_plan_onsite.json` | 实地采集计划：11 条、约 63 分钟 |
| `ml/build_dataset.py` | 把 `data/probe_*.csv` 切成 2 s 窗口样本 |
| `ml/train_predictor.py` | 训练 + 评估（留一 trace / 时间划分） |
| `ml/make_demo_traces.py` | 合成演示数据（只用于跑通流程） |
| `ml/analyze_thresholds.py` | 分场景指标 + 判定阈值扫描（离线，不依赖板子） |
| `analysis/` | 离线分析产物：报告、分场景表、阈值扫描表与图 |
| `panel/app.py` | Streamlit 面板：采集回放 / 模型评估 / 数据总览 |
| `scripts/check_contract.py` | 校验文档表格与 `schema/timeline.fields.json` 一致 |
| `scripts/validate_log.py` | 校验时间线日志（字段、类型、时延自洽） |
| `scripts/read_log.py` | 读取日志示例 |
| `schema/timeline.fields.json` | 字段契约的机器可读版本 |
| `logs/sample_frames.jsonl` | 合法样例日志 |
| `traces/` | 采集输出（不入库），确认质量后把保留条目移入 `data/` |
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

## 4. 训练与面板

```powershell
# 训练（正式数据集在 data/；traces/ 里新采的数据确认质量后移入 data/）
python ml\build_dataset.py --traces "data/probe_*.csv" --out ml\artifacts\dataset.csv
python ml\train_predictor.py --data ml\artifacts\dataset.csv --split trace --out ml\artifacts\trace

# 面板
streamlit run panel\app.py        # http://localhost:8501
```

指标口径见 `docs/04-预测器.md`；面板说明见 `docs/05-可视化面板.md`。

## 5. 约定

- **契约优先**：改字段要同步 `schema/timeline.fields.json`、`docs/01-日志字段.md`、`logs/sample_frames.jsonl`，升版本号，并跑 `python scripts/check_contract.py` 与 `python scripts/validate_log.py logs/sample_frames.jsonl --strict`。
- **数据**：真实链路实测为主；`tc netem` 注入用于扩增与对照；合成数据只用于跑通流程，不作为实验证据。
- **设备**：板端为 STM32MP257，节点是 `tools/board_node.py`；ESP32-S3 探针是已移除的历史方案。
- **地址**：文档和代码里不写死设备 IP，每次开机后查出来，用 `--board` 或环境变量 `PATROLINK_BOARD` 传入。
- **流程**：链路采集以 `docs/实地采集流程.md` 为准，计划是 `plans/collect_plan_onsite.json`；要改流程先改手册，再改其他文档。
- **分支**：功能改动走 feature 分支 + PR；CI 必须绿（契约、日志、脚本语法、面板冒烟、RTP 监控、链路采集回环）。
- **环境**：Python 3.10+；只有 `scripts/` 三个脚本零依赖；文件统一 UTF-8。

## 6. 下一步待办（2026-12-06 制定；12-18 交作品）

已完成：实地采集（`data/` 12 条 trace：11-30 全部 11 个点位，12-04 重采断连条目，见 `data/README.md`）与预测器实测重训（`models/`，留一法评估见 `models/metrics.json`）。

当前结论（决定下面 P2 的做法，依据 `models/metrics.json`）：平均口径下模型与 rule 基线接近（logreg AUC 0.72、hgb 0.73、rule 0.73）；预测的价值在**断连场景**（logreg AUC 0.96）与**提前量**（中位 4.4 s，基线没有）；hgb 在干净链路误报最高 2.98 次/分，logreg 在注入丢包场景接近失效（AUC 0.54）。**调度器用哪个模型、阈值取多少，先做选型再写闭环。**

| # | 任务 | 谁 | 时间 | 需要板子 | 验收 |
|---|---|---|---|---|---|
| P0 | 板端支持运行中切档 | Fzl | 12-06～08 | 仅实链验证 | 切档不中断码流，码率变化在笔记本侧可见 |
| P1 | 时间线日志 v0.2 | Fzl | 12-08～10 | 否 | 一回合日志过 `validate_log.py --strict` |
| P2 | 模型选型 + 调度器三策略 | Fzl | 12-10～13 | 仅在线验证 | `--policy rule\|lookahead\|hysteresis` 同一回合可对比 |
| P3 | 相机联调（CamStream → rtp_monitor） | 同学 | 12-08～12 | 是 | 有真画面；视频码率记进日志 |
| P4 | 对照实验与消融 | 共同 | 12-13～16 | 部分 | 主结果表 + "提前量—误报率"散点 |
| P5 | 面板接入时间线日志 | 同学 | 12-12～15 | 否 | 能回答"这一帧为何降级" |
| P6 | 报告与演示 | 共同 | 12-15～18 | 录制需要 | 12-18 可提交 |

### P0 板端运行中切档
- `tools/board_node.py` 的 `frames` 支持运行中改码率（或新增 `tier` 指令），切换不停流；切档动作写进日志（`exec_switched`）。
- 档位映射到 `docs/02-动作契约.md` 的动作（例如 4/3/2 Mbps 对应 1080p/720p/480p 档）。
- 逻辑可先在本机回环开发（`board_node.py` 在 Windows 上也能运行），实链验证放在板子会话 1。

### P1 时间线日志 v0.2
- 每回合一个 JSONL，逐秒快照：链路特征（13 个）、`pred_p_degrade` / `pred_risk` / `pred_model_hash`、动作 + `act_reason` + `exec_switched`、帧统计。
- 同步升版：`schema/timeline.fields.json`、`docs/01`、`logs/sample_frames.jsonl`、`scripts/check_contract.py`、`scripts/validate_log.py`。

### P2 模型选型 + 调度器三策略
- 先选型：分场景指标对比 logreg / hgb / rule，扫描判定阈值画"误报—召回"权衡曲线，结论写进 `docs/04`。
- 三策略：`rule`（阈值反应）/ `lookahead`（加载 `models/model.joblib`，概率超阈值即降档）/ `hysteresis`（升档需连续 2 s 低风险）。
- 离线回放：对 `data/` 已有 trace 重放决策，调试不占板子；回放与在线共用同一套决策代码。

### P3 相机联调
- CamStream 推流到笔记本，`tools/rtp_monitor.py` 出帧统计；与链路采集同开时把视频码率写进日志；更新本表"现在能做什么"。

### P4 对照实验与消融
- 三策略 × 场景（干净 / 隔墙 / 走动 / 注入 / 断连），回放为主、实链复测为辅；消融：去预测（=rule）、去滞回。

### P5 面板接入时间线日志
- 回放一回合：决策、链路、帧三层对照。

### P6 报告与演示
- `docs/06` 证据清单按最终实验补全；PPT、演示脚本、一键复现检查。

### 板子会话安排（集中三次，每次按 `docs/实地采集流程.md` 第 1 节做准备）
1. 约 12-09：部署 P0；切档实链验证；P2 在线首跑一回合，日志落盘过校验。
2. 约 12-12：P3 相机联调；三策略在线各跑一遍。
3. 约 12-15/16：P4 实链实验；演示录制。
