#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""板端 RTP→TCP 中继（仅当 PC 收不到板端 UDP 时使用）。

背景：某些热点/防火墙只允许"PC 先发起"的连接，板子主动发出的 UDP 会被丢。
本脚本在板端监听 TCP，PC 主动连上来后，把本地 UDP 收到的 RTP 数据报
按 [4 字节长度][数据] 转发，PC 端用 `rtp_monitor.py --tcp host:port` 接收。

板端：
    python3 tools/rtp_tcp_relay.py --udp-port 5000 --tcp-port 5005
    # CamStream 目标改成板子自己的地址：
    ./rgb_720p /dev/video1 192.168.137.124 5000 3000

PC：
    python tools/rtp_monitor.py --tcp 192.168.137.124:5005 --duration 60 --out captures/rtp_cam --dump-h264
"""
from __future__ import annotations

import argparse
import socket
import sys
import time


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="板端 RTP→TCP 中继")
    ap.add_argument("--udp-port", type=int, default=5000)
    ap.add_argument("--tcp-port", type=int, default=5005)
    ap.add_argument("--bind", default="0.0.0.0")
    args = ap.parse_args(argv)

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((args.bind, args.tcp_port))
    srv.listen(1)
    print(f"[relay] TCP :{args.tcp_port} 等待 PC 连接；UDP :{args.udp_port} 接收 CamStream")

    while True:
        conn, addr = srv.accept()
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        print(f"[relay] PC {addr[0]}:{addr[1]} 已连接")
        udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        udp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        udp.bind((args.bind, args.udp_port))
        udp.settimeout(1.0)
        n = b = 0
        t0 = time.time()
        try:
            while True:
                try:
                    data, _ = udp.recvfrom(65535)
                except socket.timeout:
                    if time.time() - t0 > 5:
                        print("[relay] 5 秒没有 UDP 数据，结束本连接")
                        break
                    continue
                conn.sendall(len(data).to_bytes(4, "big") + data)
                n += 1
                b += len(data)
                if n % 300 == 0:
                    print(f"[relay] 已转发 {n} 包 / {b/1e6:.1f} MB", flush=True)
        except (BrokenPipeError, ConnectionResetError):
            print("[relay] PC 断开")
        finally:
            udp.close()
            conn.close()


if __name__ == "__main__":
    sys.exit(main())
