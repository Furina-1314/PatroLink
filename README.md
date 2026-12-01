# PatroLink

室内巡检场景的链路感知传输与推理调度原型。2026 数智融合大赛项目。

板端（STM32MP257，Linux）通过 2.4 GHz WiFi 把链路指标与视频送到笔记本；本仓库负责采集、预测、评估与展示。

## 1. 现在能做什么

| 能力 | 状态 | 命令 |
|---|---|---|
| 链路采集（RTT/丢包/RSSI + 模拟码流） | 可用，MP257 实机联调通过 | `python tools\pc_collect.py doctor --board <板子IP>` |
| 相机推流（IMX335 → H.264 → RTP） | 板端已编译验证，待联调 | 见 `docs/03-链路与相机采集.md` 第 2 节 |
| 链路风险预测（2 s → 1 s） | 代码完成，待实测数据重训 | `python ml\train_predictor.py ...` |
| 可视化面板 | 可用 | `streamlit run panel\app.py` |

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

## 6. 阶段计划

| 周次 | 内容 | 产出 |
|---|---|---|
| W1 | 实地采集 11 条 + `netem` 注入 | `data/` 全套 trace |
| W2 | 日志 v0.2 接入链路/帧字段 | 一回合日志通过校验 |
| W3 | 实测数据重训预测器 | AUC / 提前量 / 误报报告 |
| W4 | 调度器（规则 + 一步前瞻 + 滞回） | 三策略可运行 |
| W5–W6 | 对照实验与消融 | 主结果图与指标表 |
| W7–W8 | 报告、答辩、复现检查 | PPT、演示、一键复现 |
