# PatroLink

室内巡检场景的链路感知传输与推理调度原型。2026 数智融合大赛项目。

板端（STM32MP257，Linux）通过 2.4 GHz WiFi 把链路指标与视频送到笔记本；本仓库负责采集、预测、调度、评估与展示。

**12 月 13 日现场入口**　[单 SSH 会话操作手册](docs/A-1213.md) · [候选模型与回放证据](analysis/field_1213/README.md)。同学负责板端，A 端仅使用网络接口。模拟码流切档和相机推流独立验收。
[冻结配置](config/field_1213.json) · [板端验收记录](docs/B-1213.md) · [7 组策略消融](analysis/ablation/README.md) · [答辩讲稿与问答](docs/defense-1213.md)
**答辩交付**　[15 页答辩 PPT](docs/defense/PatroLink_答辩_15页.pptx)（[PDF](docs/defense/PatroLink_答辩_15页.pdf)） · [8 分钟讲稿](docs/defense/答辩讲稿_8分钟_对应15页PPT.md) · [模拟答辩要点与 22 个追问](docs/defense/模拟答辩_要点.md)

**离线回放结果**　[汇总表](analysis/ablation/summary.csv)覆盖 12 条轨迹、7 组策略。在 138 次事件中，滞回策略提前命中 39 次，规则策略命中 27 次。代价是静默场景下的误降档从每分钟 0.405 次增至 0.534 次。

**现场验收进度**　已完成实机切档、相机推流、三策略短跑与首轮 15 回合实链对照（5 场景 × 3 策略 × 1 次，45 份日志严格校验 PASS，n=1；wall 场景未有效恶化，见[首轮汇总](analysis/field_1-15_README.md)）。45 回合三轮重复仍待完成。正式采集前，使用[仓库内的正式候选包](models/field_1213/candidate.json)，按[现场手册](docs/A-1213.md)用 `--frozen` 核对候选配置，采集后用同一配置验收和汇总。

## 1. 现在能做什么

| 能力 | 状态 | 命令 |
|---|---|---|
| 链路采集（RTT/丢包/RSSI + 模拟码流） | 可用，MP257 实机联调通过 | `python tools\pc_collect.py doctor --board <板子IP>` |
| 板端运行中切档（`tier` 指令） | 实机四档切换通过，帧号缺口 0 | `python runtime/tests/test_board_tier.py` |
| 相机推流（IMX335 → H.264 → RTP） | 实链联调通过：30 fps / 720p / 0 丢包（热点阻断时用 TCP 中继） | 见 `docs/03-链路与相机采集.md` 第 2 节 |
| 链路风险预测（2 s → 1 s） | 12 条轨迹留一评估、全量重训，旧包留在 `models/` | 见 `models/README.md` |
| 链路调度器（回放 / 在线，三策略） | 三策略各 30 秒实链联调 + 首轮 15 回合实链对照（n=1） | `python scripts/prepare_field.py` |
| 可视化面板 | 可用（总览 / 链路证据 / 决策解释 / 策略对照 / 数据与模型 / 演示脚本） | `streamlit run panel\app.py` |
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
| `docs/defense/` | 答辩 PPT（15 页，pptx + pdf）、8 分钟讲稿、模拟答辩要点与 22 个追问 |
| `docs/B-1213.md` | B 端（同学）联调清单：部署、相机、联合运行、录制 |
| `docs/调度器开发准备.md` | 调度器的开发规格（已按它实现）：仓库现状、接口、策略规则、日志格式、验收标准 |
| `tools/board_node.py` | **板端**节点：UDP 探测回显 + 模拟码流（可在运行中切档）+ 链路状态上报 |
| `tools/pc_collect.py` | **笔记本**采集器：`doctor` 自检、`run` 单条、`plan` 按计划逐条 |
| `tools/rtp_monitor.py` | 相机 RTP 流统计（帧率/码率/丢包/抖动） |
| `tools/video_preview.py` | 相机画面预览与录制（OpenCV 解码） |
| `tools/join_video_link.py` | 视频统计与链路时间线按 PC 时钟对齐 |
| `tools/rtp_tcp_relay.py` | 板端 RTP→TCP 中继（PC 收不到板端 UDP 时使用） |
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
| `scripts/prepare_field.py` | 训练、评估、扫描阈值及严格校验回放，生成独立候选包 |
| `scripts/field.py` | 打印 45 回合计划、七段切档检查、执行和汇总现场回合 |
| `scripts/eval_episode.py` | 把回放 / 在线日志汇总成三策略对比表 |
| `analysis/` | 离线分析产物：报告、分场景表、阈值扫描表与图；三策略回放对比摘要 `p2_policy_summary.csv` |
| `panel/app.py` | 六页签答辩面板，按评估来源加载同一套指标 |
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

在项目根目录执行。以下步骤无需硬件。

```powershell
python scripts/field.py check --candidate models/field_1213/candidate.json --frozen
python scripts/field.py plan --end 45
python -m streamlit run panel/app.py
```

可选重训命令 `python scripts/prepare_field.py` 读取 data/ 顶层 12 组配套探测和帧记录，在 ml/artifacts/field/ 下新建时间戳目录，通过 36 份时间线校验后生成 candidate.json。正式对照直接使用 models/field_1213/ 下的冻结版本，无需重新训练。调度器独立运行时默认仍指向历史包，使用新模型须同时指定模型与阈值。面板从 runtime/ 和 logs/ 读取时间线。侧栏优先选择本机候选，未训练时展示[仓库评估快照](analysis/field_1213/README.md)。操作说明见[面板手册](docs/05-可视化面板.md)。

```powershell
$c = Read-Host "候选 candidate.json 路径"
$cfg = Get-Content -Raw $c | ConvertFrom-Json
python runtime/episode.py --trace data/probe_wall_5m_20261130_220206.csv --model $cfg.model --threshold $cfg.threshold --run-id candidate_wall
python scripts/validate_log.py "runtime/candidate_wall_*.jsonl" --strict
```

## 5. 约定

- **契约优先**：改字段要同步 `schema/timeline.fields.json`、`docs/01-日志字段.md`、`logs/sample_frames.jsonl`，升版本号，并跑 `python scripts/check_contract.py` 与 `python scripts/validate_log.py logs/sample_frames.jsonl --strict`。
- **数据**：真实链路实测为主；`tc netem` 注入用于扩增与对照；合成数据只用于跑通流程，不作为实验证据。
- **设备**：板端为 STM32MP257，节点是 `tools/board_node.py`；ESP32-S3 探针是已移除的历史方案。
- **地址**：文档和代码里不写死设备 IP，每次开机后查出来，用 `--board` 或环境变量 `PATROLINK_BOARD` 传入。
- **流程**：链路采集以 `docs/实地采集流程.md` 为准，计划是 `plans/collect_plan_onsite.json`；要改流程先改手册，再改其他文档。
- **分支**：功能改动走 feature 分支 + PR；CI 必须绿（契约、日志、脚本语法、链路采集回环、RTP 监控、ML 冒烟、调度器、面板冒烟）。
- **环境**：Python 3.10+；契约与日志校验脚本零依赖；调度器的特征、策略、日志写出只依赖 numpy，加载模型才用到 scikit-learn / joblib。CI 用 3.11，没有 pytest，测试文件都能直接运行。文件统一 UTF-8。

## 6. 交付进度（12 月 13 日，12 月 18 日提交）

| 阶段 | 负责人 | 已有证据 | 待验收 |
|---|---|---|---|
| P0 切档 | A 端发指令、同学维护板端 | 实机四档切换通过 | 正式采集前复检 |
| P1 日志 | A | v0.2 主日志不变，labels.csv 增加目标档与应答 | 实链失败和恢复记录 |
| P2 预测与调度 | A | 84 组离线回放、三策略实链短跑 | 现场效果对照 |
| P3 相机 | 同学 | 真画面、29 秒视频链路对齐 | 重拍演示视频 |
| P4 对照 | 共同 | 5 场景 × 3 策略 × 3 轮，顺序已排 | 独立数据与实测结论 |
| P5 面板 | 同学 | 时间线回放 | 现场展示联调 |
| P6 交付 | 共同 | 答辩框架和离线证据 | 实验图表、录屏、最终报告 |

12 月 13 日候选 HGB 阈值为 0.45。静默误报均值约 0.481 次/分。预测器的留一事件预警与调度器的样本内提前降档采用不同采样步长及事件口径，见[指标说明](docs/04-预测器.md)。现场先做短跑，再固定环境、路线、相机负载和模型。首轮为 1–15，后两轮为 16–30、31–45。每回合只执行一种策略，影子记录仅用于比较决策。实链验收按[手册](docs/A-1213.md)执行。
