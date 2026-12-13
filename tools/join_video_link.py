#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 CamStream 视频统计与链路时间线按 PC 时钟对齐。

输入：
    --rtp       tools/rtp_monitor.py 产出的 frames.csv（含 recv_wall_ms）
    --timeline  runtime 时间线 JSONL（tick 里带 t_ms 与 link_*/pred_*）
输出：
    analysis/video_link_join.csv   每秒一行：视频 fps/码率/丢包 + 链路 RTT/丢包/预测/动作
    analysis/video_link_join.json  摘要（时长、均值、相关系数）

用途：回答"视频质量变化是不是链路变化导致的"，并给面板提供对齐后的曲线。

    python tools/join_video_link.py --rtp captures/rtp_A/frames.csv \
        --timeline runtime/p2_replay_wall_5m_hysteresis.jsonl --out analysis
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

import numpy as np


def load_timeline(path: Path):
    rows = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if r.get("event") != "tick":
            continue
        if "t_ms" not in r:
            continue
        rows.append({
            "t_ms": float(r["t_ms"]),
            "rtt": r.get("link_rtt_ms"),
            "loss": r.get("link_loss_rate"),
            "pred": r.get("pred_p_degrade_1s"),
            "act": r.get("act_name"),
        })
    rows.sort(key=lambda x: x["t_ms"])
    return rows


def load_rtp(path: Path):
    rows = []
    with path.open(encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            try:
                rows.append({
                    "wall": int(float(r["recv_wall_ms"])),
                    "bytes": int(float(r["bytes"])),
                    "lost": int(float(r.get("lost_packets") or 0)),
                })
            except (KeyError, ValueError):
                continue
    rows.sort(key=lambda x: x["wall"])
    return rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="视频统计与链路时间线对齐")
    ap.add_argument("--rtp", required=True, help="rtp_monitor 的 frames.csv")
    ap.add_argument("--timeline", required=True, help="runtime 时间线 JSONL")
    ap.add_argument("--out", default="analysis")
    args = ap.parse_args(argv)

    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    rtp_path, tl_path = Path(args.rtp), Path(args.timeline)
    if not rtp_path.is_file():
        sys.exit(f"找不到 {rtp_path}")
    if not tl_path.is_file():
        sys.exit(f"找不到 {tl_path}")

    rtp = load_rtp(rtp_path)
    ticks = load_timeline(tl_path)
    if not rtp:
        sys.exit("RTP frames.csv 为空或缺少 recv_wall_ms（用新版 rtp_monitor 重新采集）")
    if not ticks:
        sys.exit("时间线里没有 tick 记录")

    # 按秒聚合视频
    bins = {}
    for r in rtp:
        sec = r["wall"] // 1000 * 1000
        b = bins.setdefault(sec, {"bytes": 0, "lost": 0, "frames": 0})
        b["bytes"] += r["bytes"]
        b["lost"] += r["lost"]
        b["frames"] += 1

    tick_t = np.array([t["t_ms"] for t in ticks], dtype=float)
    out_rows = []
    for sec in sorted(bins):
        b = bins[sec]
        lo, hi = sec, sec + 1000
        idx = np.where((tick_t >= lo) & (tick_t < hi))[0]
        if len(idx) == 0:
            continue
        rtts = [ticks[i]["rtt"] for i in idx if ticks[i]["rtt"] is not None]
        losses = [ticks[i]["loss"] for i in idx if ticks[i]["loss"] is not None]
        preds = [ticks[i]["pred"] for i in idx if ticks[i]["pred"] is not None]
        acts = [ticks[i]["act"] for i in idx if ticks[i]["act"]]
        out_rows.append({
            "sec_wall_ms": sec,
            "video_fps": b["frames"],
            "video_mbps": round(b["bytes"] * 8 / 1e6, 3),
            "video_lost_packets": b["lost"],
            "link_rtt_ms": round(float(np.mean(rtts)), 2) if rtts else None,
            "link_loss_rate": round(float(np.mean(losses)), 4) if losses else None,
            "pred_p_max": round(float(np.max(preds)), 4) if preds else None,
            "act_names": ",".join(sorted(set(acts))),
        })

    if not out_rows:
        sys.exit("没有可对齐的秒（视频与时间线时间不重叠，检查是否同一台 PC 的时钟）")

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    csv_path = out / "video_link_join.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(out_rows[0].keys()))
        w.writeheader()
        w.writerows(out_rows)

    def corr(a, b):
        pairs = [(x, y) for x, y in zip(a, b) if x is not None and y is not None]
        if len(pairs) < 3:
            return None
        xs, ys = zip(*pairs)
        if len(set(xs)) < 2 or len(set(ys)) < 2:
            return None
        return round(float(np.corrcoef(xs, ys)[0, 1]), 3)

    summary = {
        "rtp_frames_csv": str(rtp_path),
        "timeline": str(tl_path),
        "seconds": len(out_rows),
        "video_mbps_mean": round(float(np.mean([r["video_mbps"] for r in out_rows])), 3),
        "video_fps_mean": round(float(np.mean([r["video_fps"] for r in out_rows])), 2),
        "link_loss_mean": round(float(np.mean([r["link_loss_rate"] for r in out_rows
                                               if r["link_loss_rate"] is not None])), 4),
        "corr_video_mbps_vs_link_loss": corr(
            [r["video_mbps"] for r in out_rows],
            [r["link_loss_rate"] for r in out_rows]),
        "corr_video_mbps_vs_rtt": corr(
            [r["video_mbps"] for r in out_rows],
            [r["link_rtt_ms"] for r in out_rows]),
    }
    (out / "video_link_join.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[join] {len(out_rows)} 秒 → {csv_path}")
    print(f"[join] 视频均值 {summary['video_mbps_mean']} Mbps / {summary['video_fps_mean']} fps；"
          f"与链路丢包相关系数 {summary['corr_video_mbps_vs_link_loss']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
