# PatroLink

面向室内巡检场景的链路感知传输与推理调度原型系统。2026 数智融和大赛参赛项目。

## 1. 项目简介

巡检机器人的视觉任务依赖上行链路：一旦链路恶化，帧率、分辨率与推理位置都需要临时调整。常见做法是固定配置、等到超时或丢包后再补救（反应式），或者只在仿真环境中验证（不可复核）。

本项目构建一条可复现的采集与链路实验装置，包括：

1. 链路采集：板端（任意 Linux，已在 STM32MP257F-DK 实机联调）运行 `tools/board_node.py`，PC 端 `tools/pc_collect.py` 发起 UDP 探测、接收模拟视频码流，采集 RTT/丢包/RSSI 与带载指标；
2. 相机采集：复用已有工程 Salacia/CamStream（STM32MP257 + ATK-MCIMX335），IMX335 经 DCMIPP/ISP 采集、OpenCL 转 NV12、硬件 H.264 编码后以 RTP/UDP 推送到 PC；
3. 链路注入：在板端网络接口用 `tc netem` 注入延迟、抖动、丢包与限速，构造类 URLLC 约束；
4. 预测与调度：用过去 2 s 的链路指标预测未来 1 s 是否恶化，调度器据此提前调整帧率、分辨率与上传策略；
5. 记录与评估：统一时间线日志 + 面板 + 对照实验；ESP32-S3 探针保留作为无线场景下的可选测量工具。

结论边界：链路为"类 URLLC 约束"的以太网/WiFi 实测与可控注入，不宣称 5G 专网；视觉模型使用现成轻量模型，不训练、不比较检测精度。

## 2. 当前进度

| 模块 | 状态 | 位置 |
|---|---|---|
| 日志与动作契约 v0.1 | 完成 | `docs/log-contract.md`、`docs/action-contract.md`、`schema/timeline.fields.json` |
| 板端链路节点 + PC 采集器 | 完成（STM32MP257 实机联调通过） | `tools/board_node.py`、`tools/pc_collect.py`、`docs/board-link.md` |
| 相机源 | 复用 Salacia/CamStream（IMX335 + 硬件 H.264 + RTP/UDP，已真机验证） | 外部仓库 `Salacia/CamStream` |
| 视频接收监控 | 完成（RTP 解析、帧/码率/丢包/抖动统计） | `tools/rtp_monitor.py`、`docs/camstream.md` |
| ESP32-S3 链路探针（可选，无线场景） | 固件编译通过（`esp32:esp32:esp32s3`，core 3.3.10） | `firmware/esp32s3_probe/`、`pc/probe_link.py` |
| 采集编排 | 完成（含 manifest 记账） | `pc/collect_dataset.py`、`plans/` |
| 链路风险预测器 | 代码完成（合成数据验证），待实测数据重训 | `ml/` |
| 可视化面板 | 完成（采集回放 / 模型评估 / 数据总览） | `panel/app.py` |
| 视觉推理管线 | 未开始 | — |
| 调度闭环与对照实验 | 未开始 | — |

## 3. 快速开始

```powershell
# 环境（Python 3.10+；核心校验脚本零依赖，其余按需安装）
pip install -r requirements.txt

# 1) 契约校验（不需要硬件）
python scripts/check_contract.py
python scripts/validate_log.py logs/sample_frames.jsonl --strict --summary

# 2) 链路采集：板端节点 + PC 采集器，详见 docs/board-link.md
python tools\pc_collect.py doctor --board <板子IP>
python tools\pc_collect.py run --board <板子IP> --label A_fwd_1 --duration 90

# 3) 相机采集：板端 CamStream 推流 + PC 监控，详见 docs/camstream.md
#    板端（Salacia 仓库构建后）：
#    ./rgb_720p /dev/video1 <PC_IP> 5000 3000
python tools\rtp_monitor.py --port 5000 --duration 60 --out captures\rtp_A
#    预览：ffplay -protocol_whitelist file,udp,rtp stream_720p.sdp

# 4) 链路探针（可选，无线场景）：无硬件时先自检
python tools/fake_esp32_probe.py                # 终端 A
python pc/probe_link.py --host 127.0.0.1 --udp-port 9000 --http-port 8080 --duration 5 --label selftest

#    真机：烧录固件后（见 docs/experiment-protocol.md）
python pc/collect_dataset.py --host 192.168.137.2 --dry-run
python pc/collect_dataset.py --host 192.168.137.2

# 5) 训练与评估
python ml/make_demo_traces.py                     # 合成数据，仅用于跑通流程
python ml/build_dataset.py --traces "traces/demo/*.csv"
python ml/train_predictor.py --data ml/artifacts/dataset.csv --split trace --out ml/artifacts/trace

# 6) 可视化面板
streamlit run panel/app.py                        # http://localhost:8501
python tools/panel_smoke.py                       # 无浏览器冒烟测试
```

## 4. 仓库结构

```
PatroLink/
├─ docs/                      # 文档（契约、实验、模型、面板、答辩）
├─ firmware/esp32s3_probe/    # ESP32-S3 链路探针固件
├─ pc/                        # 采集与测量（probe_link / collect_dataset）
├─ plans/                     # 采集计划（默认 9 条 / CI 迷你计划）
├─ ml/                        # 数据集构建、预测器训练与评估
├─ panel/                     # Streamlit 可视化面板
├─ scripts/                   # 契约校验、日志读取、一致性检查
├─ schema/                    # 机器可读字段契约
├─ logs/                      # 样例时间线日志
├─ tools/                     # 板端节点、PC 采集器、RTP 监控、假节点、冒烟测试
├─ traces/                    # 采集产物（默认不入库）
└─ .github/workflows/ci.yml   # 持续集成
```

## 5. 实验与数据规范

- **契约优先**：字段改动需同步 `schema/timeline.fields.json`、`docs/log-contract.md`、`logs/sample_frames.jsonl`，升版本号，并运行 `scripts/check_contract.py` 与 `scripts/validate_log.py --strict`。
- **数据来源优先级**：真实链路实测为主（以太网 `tc netem` 或无线实测）；可控注入用于扩增；纯仿真仅用于流程验证与极端场景测试，不作为训练与测试证据。
- **划分原则**：主指标采用留一 trace（LOTO）；测试集必须包含全程良好的 trace；注入数据只进训练集。
- **分支与提交**：功能改动走 feature 分支与 PR；提交前本地运行 CI 同等检查（`docs/` 校验、日志校验、面板冒烟）。CI 配置见 `.github/workflows/ci.yml`。

## 6. 文档索引

| 文档 | 内容 |
|---|---|
| [docs/log-contract.md](docs/log-contract.md) | 共享时间线日志字段表（47 字段，v0.1） |
| [docs/action-contract.md](docs/action-contract.md) | 调度动作契约（7 个动作、reason 标签） |
| [docs/board-link.md](docs/board-link.md) | 板端链路节点 + PC 采集器：端口、命令、产物与分工 |
| [docs/camstream.md](docs/camstream.md) | 相机通路：CamStream 构建与运行、PC 预览、RTP 监控、弱网注入、故障排查 |
| [docs/experiment-protocol.md](docs/experiment-protocol.md) | 链路探针硬件与采集设置、9 条采集计划、注入方法、故障排查 |
| [docs/实地采集流程.md](docs/实地采集流程.md) | 实地采集操作手册：开机、自检、逐条采集、注入、备份与训练（配套 `plans/collect_plan_onsite.json`） |
| [docs/predictor.md](docs/predictor.md) | 预测器：标签、特征、划分、基线、评估与接入 |
| [docs/panel.md](docs/panel.md) | 可视化面板：启动、页签、数据源 |
| [docs/defense.md](docs/defense.md) | 答辩要点：与现有方案对比、创新点、预设问答 |

## 7. 环境与依赖

- Python 3.10+；`scripts/` 下三个脚本仅依赖标准库；
- 其余依赖见 `requirements.txt`（pandas、numpy、scikit-learn、joblib、matplotlib、streamlit、plotly）；
- 训练与推理均可在普通笔记本 CPU 上完成，无需 GPU；
- 文件统一 UTF-8（无 BOM）。

## 8. 阶段计划

| 周次 | 内容 | 验收物 |
|---|---|---|
| W1 | 板端链路采集 + CamStream 相机联调、`tc netem` 注入 | 链路 trace + 720p RTP 推流 + 注入前后对比 |
| W2 | 日志字段 v0.2（接入链路与帧字段）、推理管线骨架 | 一回合日志通过校验 |
| W3 | 预测器改用实测数据训练与评估 | AUC/提前量/误报报告 |
| W4 | 调度器（规则 + 一步前瞻 + 滞回） | 三策略可运行 |
| W5 | 面板接入时间线日志 | 决策可解释的回放 |
| W6 | 对照实验（40 回合）与消融 | 主结果图与指标表 |
| W7 | 报告与答辩材料 | PPT、演示视频 |
| W8 | 打包、复现检查、答辩演练 | 一键复现 |
