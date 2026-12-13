#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CamStream 画面预览与录制（OpenCV/FFmpeg 后端）。

用板端生成的 SDP 文件接收 RTP/H.264，实时显示并可选录制 MP4，同时输出每秒统计。

用法：
    python tools/video_preview.py --sdp stream_720p.sdp
    python tools/video_preview.py --sdp stream_720p.sdp --record demo.mp4 --seconds 60
    python tools/video_preview.py --sdp stream_720p.sdp --no-window --seconds 10

没有 OpenCV 解码能力时，改用 ffplay/VLC：
    ffplay -protocol_whitelist file,udp,rtp stream_720p.sdp
依赖：opencv-python（本机已有）。SDP 由 CamStream 启动时生成，c= 地址为接收主机。
"""
from __future__ import annotations

import argparse
import csv
import os
import sys
import time
from pathlib import Path

# FFmpeg 默认禁止 SDP 里的 RTP 协议，OpenCV 需要显式放行
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS",
                      "protocol_whitelist;file,udp,rtp|stimeout;5000000")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="CamStream RTP 预览/录制")
    ap.add_argument("--sdp", default="stream_720p.sdp", help="CamStream 生成的 SDP 文件")
    ap.add_argument("--file", default="", help="改为解码本地 H.264 裸流（rtp_monitor --dump-h264 的产物）")
    ap.add_argument("--record", default="", help="录制到 MP4（可选）")
    ap.add_argument("--seconds", type=float, default=0, help="运行时长，0 表示直到退出")
    ap.add_argument("--no-window", action="store_true", help="不弹窗（只录制/统计）")
    ap.add_argument("--out", default="captures/video", help="统计 CSV 输出目录")
    args = ap.parse_args(argv)

    try:
        import cv2
    except ImportError:
        sys.exit("需要 opencv-python：pip install opencv-python")

    if args.file:
        src = Path(args.file)
        if not src.is_file():
            sys.exit(f"找不到文件：{src}")
    else:
        src = Path(args.sdp)
        if not src.is_file():
            sys.exit(f"找不到 SDP：{src}。CamStream 启动时会生成；确认路径与 c= 地址。")
    cap = cv2.VideoCapture(str(src))
    if not cap.isOpened():
        sys.exit(
            "无法打开流。检查：\n"
            "  1) 板端 CamStream 正在推流，端口 5000 未被占用；\n"
            "  2) SDP 里的 c= 地址是这台电脑；\n"
            "  3) Windows 防火墙已放行 UDP 5000；\n"
            "  4) 仍失败时改用 ffplay/VLC（见脚本顶部说明）。")

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    stats_path = out_dir / "video_stats.csv"
    stats = stats_path.open("w", encoding="utf-8", newline="")
    w = csv.writer(stats)
    w.writerow(["wall_ms", "fps", "width", "height"])

    writer = None
    if args.record:
        fourcc = cv2.VideoWriter_fourcc(*"mp4v")
        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        wdt = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)) or 1280
        hgt = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)) or 720
        writer = cv2.VideoWriter(args.record, fourcc, fps, (wdt, hgt))
        print(f"[rec] {args.record} {wdt}x{hgt} @ {fps:.0f} fps")

    n, t0, last = 0, time.time(), time.time()
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                print("[stream] 没有新帧（对端停止或丢包）")
                time.sleep(0.5)
                if args.seconds and time.time() - t0 > args.seconds:
                    break
                continue
            n += 1
            if writer is not None:
                writer.write(frame)
            if not args.no_window:
                cv2.imshow("PatroLink CamStream", frame)
                if cv2.waitKey(1) & 0xFF in (27, ord("q")):
                    break
            if time.time() - last >= 1.0:
                fps = n / max(1e-6, time.time() - t0)
                h, wd = frame.shape[:2]
                w.writerow([int(time.time() * 1000), round(fps, 1), wd, h])
                stats.flush()
                print(f"[stat] {n} 帧 ｜ {fps:.1f} fps ｜ {wd}x{h}")
                last = time.time()
            if args.seconds and time.time() - t0 >= args.seconds:
                break
    except KeyboardInterrupt:
        print("\n[run] stopped")
    finally:
        cap.release()
        if writer is not None:
            writer.release()
        stats.close()
        if not args.no_window:
            try:
                cv2.destroyAllWindows()
            except Exception:
                pass
    print(f"[done] {n} 帧 ｜ 统计：{stats_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
