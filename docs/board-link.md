# 板端链路节点与 PC 采集器

用于在真实链路上采集链路 KPI 与"模拟视频码流"的收发数据。板端为任意 Linux 设备（已在 STM32MP257F-DK 实机联调通过），PC 端负责发起测量与落盘。

```
[板端 tools/board_node.py]  UDP 9000 探测回显 / UDP 9002 控制 / UDP 9001 模拟码流分片 ──► [PC tools/pc_collect.py]
```

## 1. 板端

把仓库拷到板端后，只需保持一条命令运行：

```bash
python3 tools/board_node.py
python3 tools/board_node.py --iface wlan0      # 自动识别不到无线接口时指定
python3 tools/board_node.py --no-rssi          # 板端没有 iw 或不需要 RSSI
python3 tools/board_node.py --selftest         # 只读几次链路状态，不启动服务
```

Linux 无线接口建议关闭省电：`sudo iw dev <接口名> set power_save off`。

需要开机自启时可使用 `tools/patrolink-node.service` 与 `tools/board_start.sh`、`tools/board_stop.sh`。

## 2. PC 端

依赖仅标准库：

```powershell
# 自检：板子与 PC 链路是否通，失败时给出原因
python tools\pc_collect.py doctor --board <板子IP>

# 只采探测数据
python tools\pc_collect.py run --board <板子IP> --label A_fwd_1 --duration 90 --route A --direction fwd

# 带载：板端同时按约 4 Mbps 发送模拟视频码流
python tools\pc_collect.py run --board <板子IP> --label A_load --duration 60 --load 4mbps

# 按计划逐条采（计划格式与 plans/collect_plan.json 相同，可加 load/repeat）
python tools\pc_collect.py plan --board <板子IP> --plan plans/collect_plan.json

# 计划里没写 load 的条目默认只做探测；要让它们都带上码流，加 --load
python tools\pc_collect.py plan --board <板子IP> --plan plans/collect_plan.json --load 4mbps
```

产物为 `probe_<标签>_<时间>.csv/.json` 与 `manifest.csv`，格式与 `pc/probe_link.py` 兼容，可直接交给 `ml/build_dataset.py` 与 `panel/`。

计划文件的相对路径先按当前目录找，找不到再按仓库根目录找；不带 `--out` 时数据写到仓库根目录下的 `traces/`，在哪个目录下运行都一样。实地采集的完整步骤见 `docs/实地采集流程.md`，对应的计划是 `plans/collect_plan_onsite.json`。

端口：探测 UDP 9000、控制 UDP 9002、帧接收 UDP 9001。首次运行需在防火墙提示中允许 Python 入站 UDP 9001。

## 3. 与相机采集的分工

- 本文件所述工具：采**链路 KPI + 模拟负载**，用于训练链路风险预测器、做链路对照实验；
- 相机通路（Salacia/CamStream + `tools/rtp_monitor.py`）：采**真实摄像头视频流**，用于视觉管线与端到端时延，见 `docs/camstream.md`；
- 两者产物分开存放，统一由 `docs/log-contract.md` 的字段规范接入后续分析。
