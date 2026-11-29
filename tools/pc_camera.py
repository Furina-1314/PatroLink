#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PC 接收端：接收板端（STM32MP257）推来的 JPEG 帧，落盘并记录指标。

用法：
    python pc/frame_receiver.py --bind 0.0.0.0 --port 9001 --save-dir captures
    python pc/frame_receiver.py --preview            # 边收边预览（需要 opencv）
    python pc/frame_receiver.py --max-frames 100     # 收满 100 帧自动退出

协议见 docs/mp257-stream-protocol.md。
"""
from __future__ import annotations

import argparse
import csv
import socket
import struct
import sys
import time
from datetime import datetime
from pathlib import Path

MAGIC = b"PL"
VERSION = 1
HEADER = struct.Struct("<2sBBIQQHHII")
CSV_FIELDS = ["recv_wall_ms", "frame_id", "board_cap_ms", "board_send_ms",
              "board_latency_ms", "bytes", "kbps_inst", "crc_ok",
              "width", "height", "file"]


def recv_exact(conn: socket.socket, n: int):
    buf = bytearray()
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


def listen(bind: str, port: int) -> socket.socket:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((bind, port))
    srv.listen(1)
    print(f"[net] listening on {bind}:{port}")
    return srv


def run(args) -> int:
    import zlib
    try:
        import cv2
        have_cv2 = True
    except ImportError:
        have_cv2 = False

    out_dir = Path(args.save_dir) / args.label
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = Path(args.save_dir) / f"frames_{args.label}.csv"
    csv_new = not csv_path.exists()

    srv = listen(args.bind, args.port)
    total = crc_err = 0
    total_bytes = 0
    t_start = time.time()
    last_recv = None
    writer = None
    csv_file = None

    try:
        while True:
            conn, addr = srv.accept()
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            print(f"[net] client {addr[0]}:{addr[1]} connected")
            if csv_file is None:
                csv_file = csv_path.open("a", encoding="utf-8", newline="")
                writer = csv.DictWriter(csv_file, fieldnames=CSV_FIELDS)
                if csv_new:
                    writer.writeheader()
            try:
                while True:
                    hdr = recv_exact(conn, HEADER.size)
                    if hdr is None:
                        break
                    magic, ver, _flags, fid, cap_ms, send_ms, w, h, length, crc = \
                        HEADER.unpack(hdr)
                    if magic != MAGIC or ver != VERSION:
                        print("[warn] 帧头非法，断开重连")
                        break
                    payload = recv_exact(conn, length)
                    if payload is None:
                        break
                    ok = (zlib.crc32(payload) & 0xFFFFFFFF) == crc
                    if not ok:
                        crc_err += 1
                        continue

                    recv_ms = int(time.time() * 1000)
                    inst = 0.0
                    if last_recv is not None:
                        inst = (len(payload) * 8) / max(1e-3, (recv_ms - last_recv) / 1000) / 1000
                    last_recv = recv_ms

                    name = f"{fid:07d}_{recv_ms}.jpg"
                    (out_dir / name).write_bytes(payload)
                    writer.writerow({
                        "recv_wall_ms": recv_ms, "frame_id": fid,
                        "board_cap_ms": cap_ms, "board_send_ms": send_ms,
                        "board_latency_ms": send_ms - cap_ms, "bytes": len(payload),
                        "kbps_inst": round(inst, 1), "crc_ok": 1,
                        "width": w, "height": h, "file": name,
                    })
                    csv_file.flush()

                    total += 1
                    total_bytes += len(payload)
                    if total % 20 == 0:
                        elapsed = max(1e-6, time.time() - t_start)
                        print(f"[stat] frames={total} fps={total / elapsed:.1f} "
                              f"kbps={total_bytes * 8 / elapsed / 1000:.0f} "
                              f"crc_err={crc_err}", flush=True)

                    if args.preview and have_cv2:
                        import numpy as np
                        img = cv2.imdecode(np.frombuffer(payload, dtype=np.uint8),
                                           cv2.IMREAD_COLOR)
                        if img is not None:
                            scale = min(1.0, 960 / max(img.shape[:2]))
                            if scale < 1.0:
                                img = cv2.resize(img, None, fx=scale, fy=scale)
                            cv2.imshow("PatroLink receiver", img)
                            if cv2.waitKey(1) == 27:
                                raise KeyboardInterrupt

                    if args.max_frames and total >= args.max_frames:
                        raise KeyboardInterrupt
            except (ConnectionResetError, BrokenPipeError):
                print("[net] client disconnected")
            finally:
                conn.close()
                print(f"[net] connection closed (total={total})")
    except KeyboardInterrupt:
        print("\n[run] stopped")
    finally:
        srv.close()
        if csv_file:
            csv_file.close()
        if args.preview and have_cv2:
            try:
                cv2.destroyAllWindows()
            except Exception:
                pass

    elapsed = max(1e-6, time.time() - t_start)
    print(f"[done] frames={total} crc_err={crc_err} "
          f"avg_size={total_bytes / max(1, total) / 1024:.1f} KB "
          f"fps={total / elapsed:.1f} "
          f"kbps={total_bytes * 8 / elapsed / 1000:.0f}")
    print(f"[done] 帧文件：{out_dir}")
    print(f"[done] 记录：{csv_path}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="PatroLink PC 接收端（JPEG over TCP）")
    ap.add_argument("--bind", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=9001)
    ap.add_argument("--save-dir", default="captures")
    ap.add_argument("--label", default=datetime.now().strftime("%Y%m%d_%H%M%S"),
                    help="本次采集标签（决定子目录与 CSV 文件名）")
    ap.add_argument("--max-frames", type=int, default=0)
    ap.add_argument("--preview", action="store_true", help="实时预览（需 opencv）")
    args = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
