#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""STM32MP257F-DK 采集端：摄像头 → JPEG → TCP 推流到 PC。

运行在板端 Linux 上（Python 3.8+）。默认使用 GStreamer 采集 MIPI CSI-2 摄像头：

    python3 capture_stream.py --pc-ip 192.168.1.100

无摄像头时可先用合成图像验证通路：

    python3 capture_stream.py --pc-ip 192.168.1.100 --source synthetic --fps 10

协议见 docs/mp257-stream-protocol.md。
"""
from __future__ import annotations

import argparse
import json
import shlex
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path

MAGIC = b"PL"
VERSION = 1
HEADER = struct.Struct("<2sBBIQQHHII")   # 36 字节，见协议文档


def now_ms() -> int:
    return int(time.monotonic() * 1000)


def jpeg_frames_from_gst(pipeline: str, device: str, width: int, height: int,
                         fps: float, quality: int):
    """启动 gst-launch-1.0 并从 stdout 解析连续的 JPEG 帧。"""
    cmd = ["gst-launch-1.0", "-q"] + shlex.split(pipeline)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            bufsize=0)
    if proc.stdout is None:
        raise SystemExit("无法读取 gst-launch 输出")
    buf = bytearray()
    try:
        while True:
            chunk = proc.stdout.read(65536)
            if not chunk:
                break
            buf.extend(chunk)
            while True:
                start = buf.find(b"\xff\xd8")
                if start < 0:
                    if len(buf) > 2:
                        del buf[: len(buf) - 1]
                    break
                end = buf.find(b"\xff\xd9", start)
                if end < 0:
                    break
                yield bytes(buf[start:end + 2])
                del buf[: end + 2]
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except Exception:
            proc.kill()


def synthetic_frames(width: int, height: int, quality: int):
    """无摄像头时的合成帧：渐变背景 + 移动方块 + 帧序号。"""
    from PIL import Image, ImageDraw

    fid = 0
    while True:
        fid += 1
        img = Image.new("RGB", (width, height))
        px = img.load()
        for y in range(height):
            for x in range(0, width, 4):
                v = (x * 255) // max(1, width - 1)
                px[x, y] = (v // 3, v // 2, v)
                for k in range(1, 4):
                    if x + k < width:
                        px[x + k, y] = px[x, y]
        d = ImageDraw.Draw(img)
        x0 = (fid * 7) % max(1, width - 80)
        d.rectangle([x0, height // 3, x0 + 80, height // 3 + 80], fill=(255, 140, 0))
        d.text((8, 8), f"frame {fid} {width}x{height}", fill=(255, 255, 255))
        import io
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality)
        yield buf.getvalue()


def cv2_frames(device: str, width: int, height: int, fps: float, quality: int):
    import cv2

    cap = cv2.VideoCapture(device, cv2.CAP_V4L2)
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
    cap.set(cv2.CAP_PROP_FPS, fps)
    if not cap.isOpened():
        raise SystemExit(f"无法打开摄像头 {device}")
    try:
        ok, frame = cap.read()
        while ok:
            ok2, enc = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
            if ok2:
                yield enc.tobytes()
            if fps > 0:
                time.sleep(1.0 / fps)
            ok, frame = cap.read()
    finally:
        cap.release()


def connect(pc_ip: str, pc_port: int, retry_s: float = 2.0) -> socket.socket:
    while True:
        try:
            s = socket.create_connection((pc_ip, pc_port), timeout=5)
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            print(f"[net] connected to {pc_ip}:{pc_port}")
            return s
        except OSError as exc:
            print(f"[net] connect failed ({exc}); retry in {retry_s:g}s")
            time.sleep(retry_s)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="MP257 采集端：摄像头 → JPEG → TCP")
    ap.add_argument("--pc-ip", required=True, help="PC 的 IP")
    ap.add_argument("--pc-port", type=int, default=9001)
    ap.add_argument("--source", choices=["gst", "cv2", "synthetic"], default="gst")
    ap.add_argument("--device", default="/dev/video0")
    ap.add_argument("--pipeline", default="",
                    help="自定义 GStreamer pipeline（省略时按分辨率/帧率/质量生成）")
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=720)
    ap.add_argument("--fps", type=float, default=10.0)
    ap.add_argument("--quality", type=int, default=80)
    ap.add_argument("--frames", type=int, default=0, help="发送帧数，0 表示不限")
    ap.add_argument("--log", default="", help="逐帧日志 JSONL 路径（可选）")
    ap.add_argument("--retry-s", type=float, default=2.0)
    args = ap.parse_args(argv)

    pipeline = args.pipeline or (
        f"v4l2src device={args.device} ! videoconvert ! "
        f"video/x-raw,format=RGB,width={args.width},height={args.height},"
        f"framerate={int(args.fps)}/1 ! jpegenc quality={args.quality} ! fdsink"
    )

    if args.source == "gst":
        frames = jpeg_frames_from_gst(pipeline, args.device, args.width, args.height,
                                      args.fps, args.quality)
        print(f"[gst] pipeline: {pipeline}")
    elif args.source == "cv2":
        frames = cv2_frames(args.device, args.width, args.height, args.fps, args.quality)
    else:
        frames = synthetic_frames(args.width, args.height, args.quality)

    log = open(args.log, "a", encoding="utf-8") if args.log else None
    sock = connect(args.pc_ip, args.pc_port, args.retry_s)
    sent = dropped = total_bytes = 0
    last_ms = now_ms()
    next_frame_s = time.monotonic()
    fid = 0
    t_start = time.time()
    try:
        for jpeg in frames:
            fid += 1
            cap_ms = now_ms()
            import zlib
            hdr = HEADER.pack(MAGIC, VERSION, 0, fid, cap_ms, now_ms(),
                              args.width, args.height, len(jpeg), zlib.crc32(jpeg))
            try:
                sock.sendall(hdr + jpeg)
                sent += 1
                total_bytes += len(jpeg)
            except OSError as exc:
                print(f"[net] send failed ({exc}); reconnecting")
                dropped += 1
                try:
                    sock.close()
                except Exception:
                    pass
                sock = connect(args.pc_ip, args.pc_port, args.retry_s)
                continue

            if log:
                log.write(json.dumps({
                    "frame_id": fid, "cap_ms": cap_ms, "bytes": len(jpeg),
                    "interval_ms": cap_ms - last_ms, "w": args.width, "h": args.height,
                }) + "\n")
                log.flush()
            last_ms = cap_ms

            if sent % 20 == 0:
                elapsed = max(1e-6, time.time() - t_start)
                print(f"[stat] sent={sent} dropped={dropped} "
                      f"fps={sent / elapsed:.1f} "
                      f"kbps={total_bytes * 8 / elapsed / 1000:.0f}", flush=True)
            # 合成源没有硬件节拍，按 --fps 限速；摄像头源由设备决定帧率
            if args.source == "synthetic" and args.fps > 0:
                next_frame_s += 1.0 / args.fps
                wait = next_frame_s - time.monotonic()
                if wait > 0:
                    time.sleep(wait)

            if args.frames and sent >= args.frames:
                break
    except KeyboardInterrupt:
        print("\n[run] interrupted")
    finally:
        try:
            sock.close()
        except Exception:
            pass
        if log:
            log.close()
    print(f"[done] sent={sent} dropped={dropped}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
