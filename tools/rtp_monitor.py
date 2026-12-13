#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""RTP/H.264 接收监控：统计 CamStream 推流的帧、码率、丢包与抖动。

板端 CamStream（Salacia 仓库）通过 RTP/UDP 推送硬件编码的 H.264（PT 96），
本脚本在 PC 上直接收包，不解码、不依赖 GStreamer/ffmpeg，只做链路与帧级统计，
可选出把 H.264 裸流写盘供离线回放。

查看画面请用 ffplay/VLC（见 docs/03-链路与相机采集.md）。

用法：
    python tools/rtp_monitor.py --port 5000 --duration 60 --out captures/rtp_A
    python tools/rtp_monitor.py --port 5000 --dump-h264        # 同时写 .h264 裸流
"""
from __future__ import annotations

import argparse
import csv
import json
import socket
import struct
import sys
import time
from pathlib import Path


def recv_exact(sock, n: int):
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


def now_us() -> int:
    return time.monotonic_ns() // 1000


class RtpMonitor:
    def __init__(self, port: int, out_dir: Path, pt: int, dump_h264: bool, tcp: str = ""):
        self.port = port
        self.out_dir = out_dir
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.pt = pt
        self.tcp = tcp
        self.dump_h264 = dump_h264

        self.frames_csv = (out_dir / "frames.csv").open("w", encoding="utf-8", newline="")
        self.frame_cols = ["frame_id", "rtp_ts", "first_us", "last_us", "recv_wall_ms",
                           "duration_ms", "packets", "bytes", "lost_packets",
                           "bitrate_kbps", "fps_inst"]
        self.writer = csv.DictWriter(self.frames_csv, fieldnames=self.frame_cols)
        self.writer.writeheader()

        self.h264 = (out_dir / "stream.h264").open("wb") if dump_h264 else None

        self.frames = 0
        self.packets = 0
        self.bytes = 0
        self.lost = 0
        self.first_wall = None
        self.last_wall = None
        self.last_arrival_us = None
        self.last_rtp_ts = None
        self.jitter_us = 0.0
        self.frame_interarrival = []
        self.max_gap_us = 0

        self.cur_ts = None
        self.cur_start = None
        self.cur_packets = 0
        self.cur_bytes = 0
        self.cur_lost = 0
        self.last_seq = None
        self.first_seq = None
        self.t_start = time.monotonic()

        self._fua = None
        self._prev_frame_us = None

    # ---------------- H.264 裸流重组 ----------------
    def _emit_nal(self, nal: bytes):
        if self.h264 is not None and nal:
            self.h264.write(b"\x00\x00\x00\x01")
            self.h264.write(nal)

    def _h264_payload(self, p: bytes):
        if not p:
            return
        nal_type = p[0] & 0x1F
        if nal_type == 28 and len(p) >= 2:            # FU-A 分片
            fu = p[1]
            start, end, typ = fu & 0x80, fu & 0x40, fu & 0x1F
            if start:
                self._fua = bytearray([p[0] & 0xE0 | typ]) + p[2:]
            elif self._fua is not None:
                self._fua += p[2:]
            if end and self._fua is not None:
                self._emit_nal(bytes(self._fua))
                self._fua = None
        elif nal_type == 24:                           # STAP-A
            i = 1
            while i + 2 <= len(p):
                size = int.from_bytes(p[i:i + 2], "big")
                i += 2
                self._emit_nal(p[i:i + size])
                i += size
        else:
            self._emit_nal(p)

    # ---------------- 帧统计 ----------------
    def _start_frame(self, rtp_ts: int, arrival: int):
        if self._prev_frame_us is not None:
            self.frame_interarrival.append(arrival - self._prev_frame_us)
        self.cur_ts = rtp_ts
        self.cur_start = arrival
        self.cur_packets = 0
        self.cur_bytes = 0
        self.cur_lost = 0
        self.first_seq = None

    def _finish_frame(self, arrival: int):
        if self.cur_ts is None:
            return
        self.frames += 1
        dur = max(1, arrival - (self.cur_start or arrival))
        inst_fps = 0.0
        if self._prev_frame_us is not None:
            inst_fps = 1e6 / max(1, self.cur_start - self._prev_frame_us)
        self._prev_frame_us = self.cur_start
        self.writer.writerow({
            "frame_id": self.frames,
            "rtp_ts": self.cur_ts,
            "first_us": self.cur_start,
            "last_us": arrival,
            "recv_wall_ms": int(time.time() * 1000),
            "duration_ms": round(dur / 1000.0, 3),
            "packets": self.cur_packets,
            "bytes": self.cur_bytes,
            "lost_packets": self.cur_lost,
            "bitrate_kbps": round(self.cur_bytes * 8 / (dur / 1e6) / 1000, 1),
            "fps_inst": round(inst_fps, 1),
        })
        self.frames_csv.flush()
        if self.frames % 30 == 0:
            self._print_stats()

    def _print_stats(self):
        elapsed = max(1e-6, time.monotonic() - self.t_start)
        mbps = self.bytes * 8 / elapsed / 1e6
        loss = 100.0 * self.lost / max(1, self.packets + self.lost)
        print(f"[stat] frames={self.frames} packets={self.packets} "
              f"fps={self.frames / elapsed:.1f} bitrate={mbps:.2f} Mbps "
              f"loss={loss:.2f}% jitter={self.jitter_us / 1000:.1f} ms", flush=True)

    # ---------------- 主循环 ----------------
    def run(self, duration: float):
        deadline = time.monotonic() + duration if duration > 0 else None
        if self.tcp:
            host, port_s = self.tcp.rsplit(":", 1)
            sock = socket.create_connection((host, int(port_s)), timeout=10)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.settimeout(1.0)

            def recv_pkt():
                hdr = recv_exact(sock, 4)
                if hdr is None:
                    raise SystemExit("relay 断开")
                n = int.from_bytes(hdr, "big")
                data = recv_exact(sock, n)
                if data is None:
                    raise SystemExit("relay 断开")
                return data, None
            print(f"[net] RTP over TCP {self.tcp} (PT={self.pt or 'any'})")
        else:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 * 1024 * 1024)
            sock.bind(("0.0.0.0", self.port))
            sock.settimeout(0.5)

            def recv_pkt():
                return sock.recvfrom(65535)
            print(f"[net] listening RTP on udp:{self.port} (PT={self.pt or 'any'})")
        try:
            while True:
                if deadline and time.monotonic() > deadline:
                    break
                try:
                    data, _addr = recv_pkt()
                except socket.timeout:
                    continue
                if len(data) < 12:
                    continue
                arrival = now_us()
                b0, b1 = data[0], data[1]
                if (b0 >> 6) != 2:
                    continue
                pt = b1 & 0x7F
                marker = bool(b1 & 0x80)
                if self.pt and pt != self.pt:
                    continue
                seq, rtp_ts = struct.unpack_from("!HI", data, 2)
                cc = b0 & 0x0F
                off = 12 + 4 * cc
                if b0 & 0x10:                       # header extension
                    if len(data) < off + 4:
                        continue
                    ext_len = struct.unpack_from("!H", data, off + 2)[0]
                    off += 4 + 4 * ext_len
                if len(data) <= off:
                    continue
                payload = data[off:]

                if self.first_wall is None:
                    self.first_wall = arrival
                self.last_wall = arrival

                # 抖动（RFC 3550）
                if self.last_arrival_us is not None and self.last_rtp_ts is not None:
                    d = (arrival - self.last_arrival_us) - \
                        (rtp_ts - self.last_rtp_ts) * 1e6 / 90000.0
                    self.jitter_us += (abs(d) - self.jitter_us) / 16.0
                    gap = arrival - self.last_arrival_us
                    self.max_gap_us = max(self.max_gap_us, gap)
                self.last_arrival_us, self.last_rtp_ts = arrival, rtp_ts

                # 序号与丢包
                if self.last_seq is not None:
                    expected = (self.last_seq + 1) & 0xFFFF
                    delta = (seq - expected) & 0xFFFF
                    if 0 < delta < 30000:
                        self.lost += delta
                        self.cur_lost += delta
                    elif delta > 30000:             # 乱序或重复
                        pass
                self.last_seq = seq

                # 帧边界：时间戳变化或 marker
                if self.cur_ts is None:
                    self._start_frame(rtp_ts, arrival)
                elif rtp_ts != self.cur_ts:
                    self._finish_frame(arrival)
                    self._start_frame(rtp_ts, arrival)
                self.packets += 1
                self.cur_packets += 1
                self.cur_bytes += len(payload)
                self.bytes += len(payload)
                self._h264_payload(payload)
                if marker:
                    self._finish_frame(arrival)
                    self.cur_ts = None
        except KeyboardInterrupt:
            print("\n[run] stopped")
        finally:
            sock.close()
            if self.cur_ts is not None:
                self._finish_frame(self.last_wall or now_us())
            self.frames_csv.close()
            if self.h264 is not None:
                self.h264.close()
            self._summary()

    def _summary(self):
        elapsed = max(1e-6, (self.last_wall - self.first_wall) / 1e6) if self.first_wall else \
            time.monotonic() - self.t_start
        loss = 100.0 * self.lost / max(1, self.packets + self.lost)
        inter = sorted(self.frame_interarrival)
        p50 = inter[len(inter) // 2] / 1000 if inter else None
        p95 = inter[int(len(inter) * 0.95)] / 1000 if inter else None
        summary = {
            "frames": self.frames,
            "packets": self.packets,
            "bytes": self.bytes,
            "duration_s": round(elapsed, 2),
            "fps": round(self.frames / elapsed, 2),
            "bitrate_mbps": round(self.bytes * 8 / elapsed / 1e6, 3),
            "loss_rate": round(loss / 100, 4),
            "lost_packets": self.lost,
            "jitter_ms": round(self.jitter_us / 1000, 2),
            "interarrival_p50_ms": round(p50, 2) if p50 else None,
            "interarrival_p95_ms": round(p95, 2) if p95 else None,
            "max_gap_ms": round(self.max_gap_us / 1000, 2),
        }
        (self.out_dir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print("\n──── 汇总 ────")
        print(f"  帧 {summary['frames']} ｜ 包 {summary['packets']} ｜ "
              f"{summary['duration_s']} s ｜ fps {summary['fps']}")
        print(f"  码率 {summary['bitrate_mbps']} Mbps ｜ 丢包 {summary['loss_rate']:.2%} ｜ "
              f"抖动 {summary['jitter_ms']} ms ｜ 最大间隔 {summary['max_gap_ms']} ms")
        print(f"  已保存：{self.out_dir / 'frames.csv'}、summary.json"
              + ("、stream.h264" if self.dump_h264 else ""))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="RTP/H.264 接收监控（CamStream 推流）")
    ap.add_argument("--port", type=int, default=5000)
    ap.add_argument("--tcp", default="", help="通过板端 TCP 中继接收，格式 host:port（防火墙单向阻断时用）")
    ap.add_argument("--duration", type=float, default=60.0, help="监听时长（秒），0 表示不限")
    ap.add_argument("--pt", type=int, default=96, help="RTP 载荷类型，0 表示不过滤")
    ap.add_argument("--out", default="captures/rtp")
    ap.add_argument("--dump-h264", action="store_true", help="同时写 H.264 裸流")
    args = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    RtpMonitor(args.port, Path(args.out), args.pt, args.dump_h264, args.tcp).run(args.duration)
    return 0


if __name__ == "__main__":
    sys.exit(main())
