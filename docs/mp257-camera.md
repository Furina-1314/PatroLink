# STM32MP257F-DK 采集端使用说明

采集端由 STM32MP257F-DK（Linux）与 MIPI CSI-2 摄像头组成，视频经以太网/WiFi 直连 PC，**不经 ESP32 中转**。链路约束由板端 `tc netem` 注入。

```
[MP257F-DK Linux]  MIPI CSI-2 摄像头 → GStreamer → JPEG → TCP ──以太网/WiFi──► [PC] 接收/落盘/评估
```

## 1. 板端环境检查

SSH 或直接在板端终端执行：

```bash
# 摄像头设备
v4l2-ctl --list-devices
v4l2-ctl --list-formats-ext -d /dev/video0

# 采集工具是否齐全
gst-launch-1.0 --version
python3 --version

# 快速验证摄像头出图（100 帧后退出，不保存）
gst-launch-1.0 -v v4l2src device=/dev/video0 num-buffers=100 ! fakesink
```

`v4l2-ctl` / `gst-launch-1.0` 缺失时安装：

```bash
sudo apt update
sudo apt install -y v4l2-utils gstreamer1.0-tools gstreamer1.0-plugins-good \
                    gstreamer1.0-plugins-bad gstreamer1.0-plugins-ugly python3-pil
```

## 2. 网络连接

三种方式任选，板端需要能访问 PC 的 IP：

| 方式 | 说明 | 注意 |
|---|---|---|
| 网线直连 PC | 板端网口 ↔ PC 网口（PC 无网口时用 USB 转网口） | 需手工设同网段 IP，带宽稳定，推荐做对照实验 |
| 同一路由器 | 板端与 PC 接同一路由器 | 校园网可能限制设备互访，需确认 |
| 板端 WiFi | DK 若带 WiFi 模块，连手机热点 | 与 PC 需在同一热点下 |

查看板端地址：`ip -4 addr`；查看 PC 地址：`ipconfig`（Windows）。

## 3. 板端推流

把 `tools/board_camera.py` 拷到板端（scp 或 git clone）：

```bash
# 合成图像自测（不接摄像头，先验证网络通路）
python3 tools/board_camera.py --pc-ip <PC_IP> --source synthetic --fps 10

# MIPI 摄像头（默认 1280x720 JPEG，质量 80）
python3 tools/board_camera.py --pc-ip <PC_IP>

# 指定设备、分辨率、帧率、质量
python3 tools/board_camera.py --pc-ip <PC_IP> --device /dev/video0 \
    --width 1280 --height 720 --fps 10 --quality 80

# 自定义 GStreamer pipeline（不同板型/摄像头 ISP 链路不同时使用）
python3 tools/board_camera.py --pc-ip <PC_IP> \
    --pipeline "v4l2src device=/dev/video0 ! videoconvert ! video/x-raw,format=RGB,width=1280,height=720,framerate=10/1 ! jpegenc quality=80 ! fdsink"
```

## 4. PC 端接收

```powershell
pip install -r requirements.txt
python tools\pc_camera.py --port 9001 --save-dir captures --label routeA_good
python tools\pc_camera.py --port 9001 --preview        # 实时预览（需 opencv）
```

产物：

- `captures/<label>/*.jpg`：逐帧 JPEG；
- `captures/frames_<label>.csv`：`recv_wall_ms, frame_id, board_cap_ms, board_send_ms, board_latency_ms, bytes, kbps_inst, crc_ok, width, height, file`；
- 终端每 20 帧打印一次帧率与码率。

没有板端硬件时可用 `python tools/fake_camera_stream.py` 联调 PC 端。

## 5. 弱网注入（板端）

```bash
# 100 ms 延迟 + 20 ms 抖动 + 2% 丢包 + 10 Mbit/s 限速
sudo tc qdisc add dev eth0 root netem delay 100ms 20ms loss 2% rate 10mbit
sudo tc qdisc show dev eth0

# 修改前先删除
sudo tc qdisc del dev eth0 root
```

实验记录中写明接口名与参数。板端出口注入后，PC 端看到的到达时间已包含链路影响。

## 6. 时间基准

板端与 PC 时钟不同步，直接比较 `recv_wall_ms - board_cap_ms` 没有意义。对齐方式：

```bash
# 板端（以 PC 为时间源，或使用同一 NTP 服务器）
sudo timedatectl set-ntp true
chronyc sources -v
```

对齐后再计算端到端时延；未对齐时只使用板内延迟（`board_send_ms - board_cap_ms`）、帧间隔与吞吐。

## 7. 带宽估算

| 分辨率 | JPEG 质量 | 单帧大小（经验值） | 10 fps 码率 |
|---|---|---|---|
| 640×480 | 75 | 30–60 KB | 2.4–4.8 Mbit/s |
| 1280×720 | 80 | 80–160 KB | 6.4–12.8 Mbit/s |
| 1920×1080 | 80 | 180–320 KB | 14–26 Mbit/s |

千兆以太网与 5 GHz WiFi 均可承载 720p@10fps；2.4 GHz WiFi 需降到 640×480 或降低帧率。

## 8. 故障排查

| 现象 | 原因 | 处理 |
|---|---|---|
| `/dev/video0` 不存在 | 摄像头未被识别、设备树/media pipeline 未配置 | `dmesg \| grep -i csi`；`media-ctl -p` 检查链路；确认排线方向 |
| `v4l2src` 报 not negotiated | 分辨率/格式不支持 | 用 `v4l2-ctl --list-formats-ext` 查看支持项后调整 pipeline |
| 板端连不上 PC | IP/防火墙/网段错误 | PC 防火墙放行 9001；`ping` 互通后再推流 |
| PC 收到 0 帧 | pipeline 无输出 | 先用 `gst-launch ... ! fakesink` 验证采集 |
| 帧率远低于设定 | 编码能力/网络带宽不足 | 降分辨率或质量；检查 `tc netem` 是否残留限速 |
| 花屏/CRC 错误 | 网络丢包或 MTU 问题 | 降低码率；确认 TCP 未被中间设备截断 |

## 9. 与后续模块的衔接

- 帧数据落盘后可复用 `ml/` 与 `panel/` 做指标与展示；
- 时间线日志接入后（`docs/log-contract.md`），每帧记录 `frame_id / t_frame_ms / exec_*`，面板切换为逐帧时间线；
- 链路条件由 `tc netem` 参数与实验记录共同描述，作为对照实验的分组依据。
