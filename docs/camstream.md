# CamStream：板端相机推流与接收监控

相机通路复用已有工程 **Salacia / CamStream**（STM32MP257 + ATK-MCIMX335，IMX335 MIPI CSI-2）。PatroLink 不再重复实现采集，只负责接收侧监控、指标落盘与后续调度接入。

- 对应 Salacia 仓库提交：`f9fed58`（如该工程更新，请同步核对默认设备号、端口与 SDP 生成逻辑）；
- CamStream 源码与其构建方式以 Salacia 仓库为准，本文只记录 PatroLink 侧的对接方式。

```
IMX335(MIPI) → DCMIPP/ISP → V4L2(RGB24) → OpenCL 转 NV12 → 硬件 H.264(v4l2slh264enc)
             → RTP/UDP :5000 → PC（ffplay/VLC 预览；tools/rtp_monitor.py 统计）
```

## 1. 板端（Salacia 仓库）

构建（OpenSTLinux，需 OpenCL 与 GStreamer 开发包）：

```bash
cd Salacia/CamStream
mkdir -p build && cd build
cmake .. && make -j$(nproc)          # 产出 rgb_720p / rgb_1080p
```

运行（默认设备 `/dev/video1`，默认目标 192.168.1.100:5000）：

```bash
# 720p：1280x720，目标码率 3000 kbps，PT 96，RTP/UDP
./rgb_720p /dev/video1 <PC_IP> 5000 3000

# 1080p：1920x1080，目标码率 4000 kbps
./rgb_1080p /dev/video1 <PC_IP> 5000 4000

# 常用命名参数
--sensor-gain N --sensor-exposure N
--isp-profile tl84|d50|none     # 默认 tl84
--isp-contrast none|50|200|dynamic
--gop N --colorimetry bt601|bt709
--dump-frame N --dump-every N --dump-count M
```

注意：`--fps 0` 为不降帧模式，传感器按模式默认节拍运行；运行前确认板端与 PC 能互 ping，PC 防火墙放行入站 UDP 5000。

## 2. PC 端

### 2.1 预览（ffplay / VLC）

CamStream 运行时会生成与接收主机匹配的 SDP（`stream_720p.sdp` / `stream_1080p.sdp`），拷到 PC 后：

```powershell
ffplay -protocol_whitelist file,udp,rtp stream_720p.sdp
# 或
vlc --network-caching=100 stream_720p.sdp
```

动态载荷 96 不支持 `rtp://` 直连，必须用 SDP 文件。

### 2.2 指标监控（本仓库）

```powershell
python tools\rtp_monitor.py --port 5000 --duration 60 --out captures\rtp_A
python tools\rtp_monitor.py --port 5000 --duration 60 --out captures\rtp_A --dump-h264
```

产物：

| 文件 | 内容 |
|---|---|
| `captures/rtp_A/frames.csv` | 逐帧：`frame_id, rtp_ts, first_us, last_us, duration_ms, packets, bytes, lost_packets, bitrate_kbps, fps_inst` |
| `captures/rtp_A/summary.json` | 帧数、包数、fps、码率、丢包率、抖动、帧间隔 P50/P95、最大间隔 |
| `captures/rtp_A/stream.h264` | 可选：重组后的 H.264 裸流（FU-A/STAP-A 已处理），供离线回放 |

监控只解析 RTP 头与 H.264 分片，不解码，CPU 占用低，适合长时间采集。

无板端时用假发送端联调：

```powershell
python tools\fake_rtp_sender.py --port 5000 --frames 100 --fps 25 --loss 0.02
```

## 3. 指标口径

- **fps**：完整帧结束（marker 位）计数 / 时长；
- **码率**：RTP 载荷字节数 / 时长；
- **丢包率**：RTP 序号缺口 / （收包数 + 缺口）；
- **抖动**：RFC 3550 到达间隔偏差的滑动平均；
- **帧间隔 P50/P95**：帧首包到达时刻之差；
- 后续接入 `docs/log-contract.md` 时，这些量映射到 `link_*` 与 `exec_*` 字段（链路侧 kpi 与端到端时延分别记录）。

## 4. 弱网注入（2.4 GHz WiFi）

板端通过 2.4 GHz WiFi 接入时，先在无线接口上注入（接口名以 `ip -4 addr` 为准）：

```bash
sudo tc qdisc add dev wlan0 root netem delay 80ms 20ms loss 2% rate 8mbit
sudo tc qdisc show dev wlan0
sudo tc qdisc del dev wlan0 root        # 恢复
```

2.4 GHz 实测可用吞吐通常 20–40 Mbps（受邻居/干扰影响）：

- 720p / 3 Mbps：余量充足，适合作为主实验配置；
- 1080p / 4 Mbps：可用，但信道拥挤时易出现帧间隔抖动与突发丢包；
- 注入限速低于目标码率时，可在监控侧直接观察到丢包率上升与 fps 下降。

## 5. 故障排查

| 现象 | 原因 | 处理 |
|---|---|---|
| `ffplay` 一直黑屏 | SDP 中目标地址不对 / 防火墙 | 确认 SDP 由本次运行生成且地址为当前 PC；放行 UDP 5000 |
| 监控收不到包 | 端口不符 / 板端未发 | 核对 CamStream 端口参数；PC 上 `netstat -anp UDP` 查看绑定 |
| 画面正常但监控丢包高 | 收包缓冲不足 / 发送过快 | 提高 `SO_RCVBUF`（脚本已设 8 MB）；确认没有其他程序占用 5000 |
| 帧率明显低于设定 | 2.4 GHz 拥塞 / 编码限流 | 降低码率或分辨率；检查 `tc netem` 是否残留 |
| 板端 `/dev/video1` 不存在 | 摄像头未枚举 / 设备号变化 | `v4l2-ctl --list-devices` 确认后改第一个参数 |
| ISP 色彩异常 | profile 不匹配 | 尝试 `--isp-profile d50` 或 `none` |

## 6. 与链路采集的分工

- `tools/board_node.py` + `tools/pc_collect.py`：采 RTT/丢包/RSSI 与模拟码流（见 `docs/board-link.md`）；
- CamStream + `tools/rtp_monitor.py`：采真实视频流与帧级指标；
- 两组数据通过 `frame_id`/时间戳与实验标签对齐，后续统一写入时间线日志。
