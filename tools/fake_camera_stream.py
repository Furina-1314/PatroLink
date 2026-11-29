#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""假采集端：模拟板端推流，用于在没有 MP257 时测试 PC 接收端。

    python tools/fake_board_stream.py --host 127.0.0.1 --port 9001 --frames 30 --fps 10

可模拟弱网效果：
    --delay-ms 100 --jitter-ms 20 --loss 0.02
"""
from __future__ import annotations

import argparse
import io
import random
import socket
import struct
import sys
import time
import zlib

MAGIC = b"PL"
VERSION = 1
HEADER = struct.Struct("<2sBBIQQHHII")


def make_jpeg(w: int, h: int, quality: int, fid: int) -> bytes:
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (w, h), (18, 24, 38))
    d = ImageDraw.Draw(img)
    x0 = (fid * 11) % max(1, w - 120)
    d.rectangle([x0, h // 3, x0 + 120, h // 3 + 120], fill=(255, 140, 0))
    d.text((10, 10), f"fake frame {fid}", fill=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="假采集端（联调 PC 接收端用）")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9001)
    ap.add_argument("--frames", type=int, default=30)
    ap.add_argument("--fps", type=float, default=10.0)
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=720)
    ap.add_argument("--quality", type=int, default=75)
    ap.add_argument("--delay-ms", type=float, default=0.0)
    ap.add_argument("--jitter-ms", type=float, default=0.0)
    ap.add_argument("--loss", type=float, default=0.0)
    args = ap.parse_args(argv)

    sock = socket.create_connection((args.host, args.port), timeout=5)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    interval = 1.0 / args.fps if args.fps > 0 else 0
    sent = dropped = 0
    t_next = time.monotonic()
    for fid in range(1, args.frames + 1):
        jpeg = make_jpeg(args.width, args.height, args.quality, fid)
        if random.random() < args.loss:
            dropped += 1
        else:
            if args.delay_ms:
                time.sleep(max(0.0, (args.delay_ms + random.uniform(-args.jitter_ms, args.jitter_ms)) / 1000))
            cap_ms = int(time.monotonic() * 1000)
            hdr = HEADER.pack(MAGIC, VERSION, 0, fid, cap_ms, cap_ms,
                              args.width, args.height, len(jpeg), zlib.crc32(jpeg))
            sock.sendall(hdr + jpeg)
            sent += 1
        if interval:
            t_next += interval
            wait = t_next - time.monotonic()
            if wait > 0:
                time.sleep(wait)
    sock.close()
    print(f"sent={sent} dropped={dropped}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
