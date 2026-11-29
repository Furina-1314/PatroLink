# MP257 采集端推流协议（JPEG over TCP）

用于 STM32MP257F-DK（Linux）→ PC 的直连数据通路，不经 ESP32 中转。

## 1. 传输方式

- 传输层：TCP，板端作为客户端连接 PC，PC 监听固定端口（默认 9001）；
- 每帧一条消息，头部固定 36 字节，随后为完整 JPEG 数据；
- 板端断线后每 2 s 重连；PC 端接受重连并继续记录。

## 2. 帧头格式（小端）

| 偏移 | 长度 | 字段 | 说明 |
|---|---|---|---|
| 0 | 2 | `magic` | 固定 `0x50 0x4C`（"PL"） |
| 2 | 1 | `version` | 固定 `0x01` |
| 3 | 1 | `flags` | 保留，置 0 |
| 4 | 4 | `frame_id` | 帧序号，从 0 递增 |
| 8 | 8 | `cap_ms` | 板端单调时钟（毫秒），帧采集/编码完成时刻 |
| 16 | 8 | `send_ms` | 板端单调时钟（毫秒），发包时刻 |
| 24 | 2 | `width` | 图像宽度 |
| 26 | 2 | `height` | 图像高度 |
| 28 | 4 | `jpeg_len` | JPEG 字节数 |
| 32 | 4 | `crc32` | JPEG 数据的 CRC32 |

结构体格式：`<2sBBIQQHHII`。

## 3. 时间与延迟

- 板端 `cap_ms/send_ms` 为板端单调时钟，PC 收到时刻为 PC 时钟，二者**不在同一时间基准**；
- 因此可先比较：板内延迟 `send_ms - cap_ms`、PC 端帧间隔、吞吐；
- 需要端到端时延时，用 NTP 将板端与 PC 对齐（板端 `chronyc`/`systemd-timesyncd` 指向 PC 或同一时钟源），再计算 `PC 接收时刻 - cap_ms`；
- 对齐之前，跨端时延只作趋势参考，不作为实验结论。

## 4. 弱网注入

在板端以太网接口上使用 `tc netem`：

```bash
# 100 ms 延迟 + 20 ms 抖动 + 2% 丢包 + 限速 10 Mbit/s
sudo tc qdisc add dev eth0 root netem delay 100ms 20ms loss 2% rate 10mbit
sudo tc qdisc show dev eth0

# 需要修改时先删除再添加
sudo tc qdisc del dev eth0 root
```

该注入作用于板端出口，PC 端看到的到达时间即包含注入影响；参数写入实验记录。

## 5. 断线与重连

- 板端发送失败即丢弃当前帧（计入丢帧），关闭连接后每 2 s 重连；
- PC 端接受新连接后继续按 `frame_id` 记录，落盘文件名包含时间戳，避免覆盖。
