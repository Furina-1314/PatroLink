#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""假 RTP/H.264 发送端：在没有板端时测试 tools/rtp_monitor.py。

    python tools/fake_rtp_sender.py --port 5000 --frames 100 --fps 25

可模拟丢包（--loss）与抖动（--jitter-ms），用于验证监控脚本的丢包/抖动统计。
"""
from __future__ import annotations

import argparse
import os
import random
import socket
import struct
import sys
import time


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="假 RTP/H.264 发送端")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=5000)
    ap.add_argument("--frames", type=int, default=60)
    ap.add_argument("--fps", type=float, default=25.0)
    ap.add_argument("--packets-per-frame", type=int, default=6)
    ap.add_argument("--bytes-per-packet", type=int, default=1000)
    ap.add_argument("--pt", type=int, default=96)
    ap.add_argument("--loss", type=float, default=0.0)
    ap.add_argument("--jitter-ms", type=float, default=0.0)
    args = ap.parse_args(argv)

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    seq = 0
    ts = 0
    interval = 1.0 / args.fps if args.fps > 0 else 0.0
    t_next = time.monotonic()
    sent = dropped = 0
    for f in range(args.frames):
        for k in range(args.packets_per_frame):
            marker = 0x80 if k == args.packets_per_frame - 1 else 0x00
            hdr = struct.pack("!BBHII", 0x80, marker | (args.pt & 0x7F),
                              seq & 0xFFFF, ts & 0xFFFFFFFF, 0x12345678)
            payload = bytes([0x65 if k == 0 else 0x41]) + \
                os.urandom(max(1, args.bytes_per_packet - 1))
            if random.random() >= args.loss:
                if args.jitter_ms:
                    time.sleep(max(0.0, random.uniform(0, args.jitter_ms) / 1000.0))
                sock.sendto(hdr + payload, (args.host, args.port))
                sent += 1
            else:
                dropped += 1
            seq += 1
        ts = (ts + int(90000 / args.fps)) & 0xFFFFFFFF
        if interval:
            t_next += interval
            wait = t_next - time.monotonic()
            if wait > 0:
                time.sleep(wait)
    sock.close()
    print(f"sent_packets={sent} dropped_packets={dropped} frames={args.frames}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
