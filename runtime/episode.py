#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""调度器：1 秒一个 tick 的调度闭环。

探测数据 → 13 维特征（runtime/features.py）→ models/model.joblib 预测未来 1 s 的恶化概率 →
三种确定性策略之一给出动作（runtime/policies.py）→ 执行 → 逐秒写时间线日志（runtime/timeline.py）。
回放与在线共用同一套特征、预测、决策和写日志的代码，只有"数据从哪来、动作怎么执行"不同：

    回放  探测行和码流来自 data/ 的实测 trace，按 trace 的时间轴推进，不需要板子。动作在本地改档：
          虚拟码流按档位对实测 frames_sink 等间隔抽帧（L1 留 3/4、L2 留 1/2、L3 留 1/4，暂停记 0），
          每一帧的送达状态沿用实测记录——所以回放里的码流统计是 trace 驱动的估算，不是实测。
    在线  探测行来自 Probe，码流由板端发出、笔记本的 Sink 接收；动作发给板端执行
          （tier 指令切档，frames 指令停发）。--shadow 里的策略只记决策、不发指令，用于同一回合对比。

tick 的节拍：探测 20 Hz 时每 20 行（= 1 秒）一个 tick，特征窗口是最近 40 行（= 2 秒）。
同一回合的各策略用同一个 tick 网格，日志按 tick_id 对齐。

每个回合的产物（默认写到 runtime/，可用 --out 改）：
    <run_id>.jsonl       时间线日志，契约 v0.2；面板"时间线回放"页签直接能读
    <run_id>.labels.csv  事后标签与辅助统计（未来 1 s 是否恶化、13 维特征、码流帧数），只供评估，不进日志
    <run_id>.meta.json   这一回合的参数（策略、阈值、模型标识等）
在线模式另外写出与采集器同格式的 <回合名>.probe.csv / .frames_sink.csv / .boardlink.csv。

用法（仓库根目录下）：
    # 回放：一条 trace × 三种策略；不给 --frames 时自动用同一次采集的 frames_sink 文件
    python runtime/episode.py --trace data/probe_wall_5m_20261130_220206.csv
    python runtime/episode.py --trace "data/probe_*.csv"                 # 全部 trace × 三种策略
    python scripts/validate_log.py "runtime/*.jsonl" --strict
    python scripts/eval_episode.py "runtime/p2_replay_*.jsonl" --out analysis/p2_policy_summary.csv

    # 在线：需要板端运行 tools/board_node.py
    python runtime/episode.py --mode online --board <板子IP> --label wall_5m --duration 120 --policy hysteresis
    python runtime/episode.py --mode online --board <板子IP> --duration 120 --policy hysteresis --shadow rule lookahead
"""
from __future__ import annotations

import argparse
import csv
import glob
import json
import math
import os
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from pc_collect import (FRAME_COLS, PROBE_COLS, Board, Probe, Sink, countdown,  # noqa: E402
                        raise_timer_resolution, safe_label, summarize, sync_clock)

from features import FEATURES, FeatureWindow, ProbeTrace, future_label, rows_for  # noqa: E402
from policies import POLICIES, TIER_FPS, TIER_KB, TIER_MBPS, Observation, Scheduler, risk_of  # noqa: E402
from timeline import TimelineWriter  # noqa: E402

AUX_COLS = (["tick_id", "t_ms", "probe_idx", "label", "fut_p95_ms", "fut_loss_rate"] + FEATURES
            + ["frames_recv", "frames_complete", "bytes_up", "raw_frames_recv", "raw_frames_complete", "raw_bytes_recv",
               "target_tier", "last_ack_tier", "cmd_status", "cmd_ms"])
STREAM_COLS = ["pc_wall_ms", "board_wall_ms", "rssi", "channel", "band", "tx_rate", "rx_rate", "signal_avg",
               "tx_retries", "tx_failed", "beacon_loss", "rx_bytes", "tx_bytes", "ap_id"]


def _num(v, nd: int):
    """取整；None / NaN 返回 None。"""
    return None if v is None or (isinstance(v, float) and math.isnan(v)) else round(float(v), nd)


def load_predictor(args):
    """加载模型包。rule 策略的决策不看概率，但模型在就照样加载，日志里照记概率供对照。"""
    if args.no_model:
        return None
    path = Path(args.model)
    if not path.is_file():
        if args.policy == ["rule"] and not args.shadow:
            print("  没找到模型 %s：pred_* 记 null" % path)
            return None
        raise SystemExit("找不到模型 %s。训练方法见 models/README.md，或用 --model 指定。" % path)
    from predictor import Predictor
    pred = Predictor(path)
    if pred.env["sklearn_train"] != pred.env["sklearn_run"]:
        print("  ⚠ 模型是用 scikit-learn %s 训练的，现在是 %s：同一份输入的概率会明显不同（实测约一半的拍不同），"
              "对照实验请用训练时的版本。" % (pred.env["sklearn_train"], pred.env["sklearn_run"]))
    return pred


# ---------------- 执行器：动作怎么落地 ----------------
def keep_mask(frame_id: np.ndarray, tier: int) -> np.ndarray:
    """回放的抽帧规则：按帧号等间隔留帧，L1 留 3/4、L2 留 1/2、L3 留 1/4。"""
    if tier == 0:
        return np.ones(frame_id.size, dtype=bool)
    if tier == 1:
        return frame_id % 4 != 2
    if tier == 2:
        return frame_id % 2 == 0
    return frame_id % 4 == 0


class FrameLog:
    """一份 frames_sink_*.csv：按到达时刻排好的码流帧记录。"""

    def __init__(self, path):
        wall, fid, nbytes, ok = [], [], [], []
        with Path(path).open(encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                wall.append(int(row["first_wall_ms"]))
                fid.append(int(row["frame_id"]))
                nbytes.append(int(row["bytes_recv"]))
                ok.append(int(row["complete"]))
        order = np.argsort(wall, kind="stable")
        self.wall_ms = np.array(wall, dtype=np.int64)[order]
        self.frame_id = np.array(fid, dtype=np.int64)[order]
        self.bytes = np.array(nbytes, dtype=np.int64)[order]
        self.complete = np.array(ok, dtype=np.int64)[order]

    def range(self, t_prev_ms: float, t_ms: float):
        """到达时刻落在 (t_prev_ms, t_ms] 里的帧的下标范围 [lo, hi)。"""
        return (int(np.searchsorted(self.wall_ms, t_prev_ms, side="right")),
                int(np.searchsorted(self.wall_ms, t_ms, side="right")))

    def latest(self, t_ms: float):
        """t_ms 之前（含）最新到达的那一帧：(帧号, 到达时刻)；一帧都没有返回 None。"""
        hi = int(np.searchsorted(self.wall_ms, t_ms, side="right"))
        return (int(self.frame_id[hi - 1]), int(self.wall_ms[hi - 1])) if hi > 0 else None


class VirtualStream:
    """回放的执行器：本地改档。先统计上一秒的码流，再把这一 tick 的动作用到虚拟码流上。"""

    def __init__(self, log: FrameLog | None):
        self.log, self.tier, self.paused = log, 0, False

    def window_stats(self, t_prev_ms: float, t_ms: float) -> dict:
        out = {"bytes_up": 0, "frames": 0, "frames_ok": 0, "thr_mbps": None,
               "raw_frames": 0, "raw_frames_ok": 0, "raw_bytes": 0}
        if self.log is None:
            return out
        lo, hi = self.log.range(t_prev_ms, t_ms)
        raw_ok, raw_b = self.log.complete[lo:hi], self.log.bytes[lo:hi]
        out.update(raw_frames=hi - lo, raw_frames_ok=int(raw_ok.sum()), raw_bytes=int(raw_b.sum()),
                   thr_mbps=round(float(raw_b.sum()) * 8 / 1e6 / max(1e-6, (t_ms - t_prev_ms) / 1000.0), 3))
        if not self.paused:
            keep = keep_mask(self.log.frame_id[lo:hi], self.tier)
            out.update(bytes_up=int(raw_b[keep].sum()), frames=int(keep.sum()), frames_ok=int(raw_ok[keep].sum()))
        return out

    def apply(self, decision, link_down: bool = False) -> float:
        self.paused = decision.tier is None
        if not self.paused:
            self.tier = decision.tier
        return 0.0

    def latest_frame(self, t_ms: float):
        return self.log.latest(t_ms) if self.log is not None else None


class BoardStream:
    """在线的执行器：码流由板端发、Sink 收；动作经控制通道发给板端。

    板端只认"现在该是哪一档"：想要的状态和板端确认过的不一致时就（重）发指令。指令在链路断的时候发不到，
    所以不假设"上一条一定送到了"——链路恢复后由调度器的重启动作再发一次，自然对齐。
    """

    def __init__(self, board: Board, sink: Sink, port: int):
        self.board, self.sink, self.port = board, sink, port
        self.want = self.acked = 0                # 想要的档 / 板端确认过的档；None 表示暂停（停发码流）
        self.status = "idle"
        self.seen = 0                             # sink.rows 里已经记过账的行数
        self.cmd_ms = self.cmd_ok = self.cmd_fail = 0.0

    def window_stats(self, t_prev_ms: float, t_ms: float) -> dict:
        rows = self.sink.rows[self.seen:]         # sink 线程只往后面追加，这里取走新增的部分
        self.seen += len(rows)
        nbytes, ok = sum(r[5] for r in rows), sum(r[6] for r in rows)
        return {"bytes_up": int(nbytes), "frames": len(rows), "frames_ok": int(ok),
                "thr_mbps": round(nbytes * 8 / 1e6 / max(1e-6, (t_ms - t_prev_ms) / 1000.0), 3),
                "raw_frames": len(rows), "raw_frames_ok": int(ok), "raw_bytes": int(nbytes)}

    def apply(self, decision, link_down: bool = False) -> float:
        """把动作发给板端，返回这条指令等了多久（秒）；没发指令返回 0。

        码流状态变了（decision.switched）就一定发：板端的指令是幂等的，上一条指令的应答即使丢了，
        这一条也能把板端拉回想要的状态。状态没变时，想要的状态和板端确认过的不一致才补发，
        而且只在链路没断的时候发——链路断着发不到，等恢复后由重启动作对齐。
        """
        self.status = "idle"
        self.want = decision.tier
        if not (decision.switched or (self.want != self.acked and not link_down)):
            return 0.0
        t0 = time.perf_counter()
        if self.want is None:
            r = self.board.call("frames", on=False, tries=1, timeout=0.5)
        else:
            r = self.board.call("tier", level=self.want, port=self.port, tries=1, timeout=0.5)
        ms = (time.perf_counter() - t0) * 1000.0
        self.cmd_ms += ms
        if r and r.get("ok") and (self.want is None or r.get("level") == self.want):
            self.status = "ack"
            self.acked, self.cmd_ok = self.want, self.cmd_ok + 1
        else:
            self.status = "rejected" if r else "timeout"
            self.cmd_fail += 1
        return ms / 1000.0

    def latest_frame(self, t_ms: float):
        """t_ms 之前（含）到达的最新一帧完整帧：(帧号, 到达时刻)；没有返回 None。"""
        for r in reversed(self.sink.rows[max(0, self.seen - 300):self.seen]):
            if r[0] <= t_ms and r[6] == 1:
                return int(r[1]), int(r[0])
        return None


# ---------------- 一个回合 ----------------
@dataclass
class Tick:
    """一个 tick 上所有策略共用的输入。obs / features / frame_ref 在 run_tick 里算出来。"""
    tick_id: int
    t_ms: int                                  # 决策时刻（Unix 毫秒）
    t_prev_ms: float                           # 上一个 tick 的时刻：码流统计统计的是 (t_prev_ms, t_ms] 这一秒
    link_down: bool
    down_for_s: float
    probe_ref: tuple                           # 特征窗口最后一行探测的 (序号, 发送时刻)，没有码流帧时顶替 frame_id / t_frame_ms
    t0: float                                  # 这个 tick 开始计算的时刻（perf_counter）
    label_info: tuple | None = None            # 事后标签 (label, 未来 P95, 未来丢包率)；在线模式回合结束后才补
    obs: Observation | None = None
    features: np.ndarray | None = None
    frame_ref: tuple | None = None


class Runner:
    """一个策略在一回合里的全部状态：调度器、执行器、日志、事后标签表。

    drives=False 是"影子"策略：和执行策略看同一份码流统计，但只记决策、不发指令（在线模式同一回合对比用）。
    """

    def __init__(self, policy: str, out_dir: Path, run_id: str, scheduler: Scheduler, executor, drives: bool):
        self.policy, self.scheduler, self.executor, self.drives = policy, scheduler, executor, drives
        self.path = out_dir / (run_id + ".jsonl")
        self.log = TimelineWriter(self.path, run_id)
        self.aux = []
        self.n_down = self.n_up = self.n_skip = self.n_resume = 0
        self.frames = self.frames_ok = self.bytes = 0
        self.wire_sum = 0.0
        self.last = None                           # (观测, 决策)，实时打印用

    def step(self, tick: Tick, p, predictor, stats: dict | None = None) -> None:
        before = self.scheduler.state
        d = self.scheduler.decide(tick.obs)
        if stats is None:                     # 回放：各策略有自己的虚拟码流，各算各的
            stats = self.executor.window_stats(tick.t_prev_ms, tick.t_ms)
        cmd_s = self.executor.apply(d, tick.obs.link_down) if self.drives else 0.0
        exec_ms = (time.perf_counter() - tick.t0) * 1000.0
        if d.switched:
            if d.act_name == "downscale":
                self.n_down += 1
            elif d.act_name == "skip_upload":
                self.n_skip += 1
            elif before is None:
                self.n_resume += 1
            else:
                self.n_up += 1
        self.frames += stats["frames"]
        self.frames_ok += stats["frames_ok"]
        self.bytes += stats["bytes_up"]
        self.wire_sum += 0.0 if d.tier is None else TIER_MBPS[d.tier]
        self.last = (tick.obs, d)
        p4 = _num(p, 4)
        self.log.tick({
            "t_ms": tick.t_ms, "tick_id": tick.tick_id,
            "frame_id": tick.frame_ref[0], "t_frame_ms": tick.frame_ref[1],
            "link_rtt_ms": _num(tick.obs.rtt_med, 3), "link_jitter_ms": _num(tick.obs.rtt_std, 3),
            "link_loss_rate": round(tick.obs.loss, 4), "link_thr_mbps": stats["thr_mbps"],
            "link_zone": tick.obs.zone,
            "pred_p_degrade_1s": p4, "pred_rtt_p95_ms": _num(tick.obs.rtt_p95, 1),
            "pred_risk": None if p4 is None else risk_of(p4),
            "pred_model_hash": predictor.hash if predictor else None,
            "act_name": d.act_name, "act_params": d.params, "act_reason": d.reason,
            "exec_switched": int(d.switched),
            "exec_t_total_ms": round(exec_ms, 3), "exec_t_uplink_ms": round(cmd_s * 1000.0, 3),
            "exec_bytes_up": int(stats["bytes_up"]), "exec_retx": 0,
            "exec_success": int(stats["frames"] > 0 and stats["frames"] == stats["frames_ok"]),
            "why": ("影子决策（未执行）：" if not self.drives else "") + d.why,
        })
        label, fut_p95, fut_loss = tick.label_info if tick.label_info else (None, None, None)
        physical = self.drives and isinstance(self.executor, BoardStream)
        self.aux.append({
            "target_tier": "pause" if d.tier is None else d.tier,
            "last_ack_tier": ("pause" if self.executor.acked is None else self.executor.acked) if physical else "",
            "cmd_status": self.executor.status if physical else ("shadow" if not self.drives else "replay"),
            "cmd_ms": round(cmd_s * 1000, 3) if physical and self.executor.status != "idle" else "",
            "tick_id": tick.tick_id, "t_ms": tick.t_ms, "probe_idx": tick.probe_ref[0],
            "label": label, "fut_p95_ms": _num(fut_p95, 3), "fut_loss_rate": _num(fut_loss, 4),
            **{name: float(v) for name, v in zip(FEATURES, tick.features)},
            "frames_recv": stats["frames"], "frames_complete": stats["frames_ok"], "bytes_up": stats["bytes_up"],
            "raw_frames_recv": stats["raw_frames"], "raw_frames_complete": stats["raw_frames_ok"],
            "raw_bytes_recv": stats["raw_bytes"],
        })

    def stats(self) -> dict:
        return {"ticks": self.log.n_ticks, "down": self.n_down, "up": self.n_up, "skip": self.n_skip,
                "resume": self.n_resume, "switches": self.log.n_switched,
                "final_tier": self.scheduler.state, "frames_recv": self.frames, "frames_complete": self.frames_ok,
                "bytes_up": self.bytes}


def run_tick(runners, window: FeatureWindow, predictor, tick: Tick, new_rows, stats: dict | None = None) -> None:
    """一个 tick：喂入新定局的探测行 → 特征 → 预测 → 每个策略各自决策、执行、写一行日志。

    stats 是上一秒的码流统计（这一 tick 的动作执行之前的）。在线模式各策略看的是板端同一路码流，
    由调用方算好传进来，执行策略和影子策略记的是同一组数；回放不传，各策略按自己的虚拟码流统计。
    """
    for row in new_rows:                      # 回放给 3 元组，在线多带一个发送时刻
        window.push(row[0], row[1], row[2])
    x = window.features()
    p = predictor.proba(x) if predictor else None
    tick.features = x
    tick.obs = Observation(float(x[0]), float(x[1]), float(x[2]), float(x[6]), p, tick.link_down, tick.down_for_s)
    tick.frame_ref = runners[0].executor.latest_frame(tick.t_ms) or tick.probe_ref
    for r in runners:
        r.step(tick, p, predictor, stats)


def write_csv(path: Path, cols, rows) -> None:
    with Path(path).open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        w.writerows(rows)


def write_json(path: Path, payload) -> None:
    Path(path).write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")


def finish_runners(runners, t_end_ms: int, meta_of, label_fn=None) -> None:
    """写回合汇总行、事后标签表和参数。在线模式的标签到这里才补（要用整段探测数据）。"""
    for r in runners:
        if label_fn:
            for row in r.aux:
                lab = label_fn(row["probe_idx"])
                if lab:                           # trace 到头、未来窗口不完整的 tick 没有标签
                    row["label"], row["fut_p95_ms"], row["fut_loss_rate"] = lab[0], _num(lab[1], 3), _num(lab[2], 4)
        r.log.end(t_end_ms)
        r.log.close()
        write_csv(r.path.with_suffix(".labels.csv"), AUX_COLS,
                  [[row[c] for c in AUX_COLS] for row in r.aux])
        write_json(r.path.with_suffix(".meta.json"), meta_of(r))


def print_summary(r: "Runner", duration_s: float, has_frames: bool) -> None:
    mins = max(duration_s / 60.0, 1e-6)
    print("  %-11s %4d 个 tick ｜ 降档 %d 次（%.2f/分）升档 %d 次 暂停 %d 次 ｜ 平均发送码率 %.2f Mbps ｜ %s ｜ %s"
          % (r.policy, r.log.n_ticks, r.n_down, r.n_down / mins, r.n_up, r.n_skip,
             r.wire_sum / max(1, r.log.n_ticks),
             ("码流完整率 %.2f%%" % (100.0 * r.frames_ok / max(1, r.frames))) if has_frames else "没有码流数据",
             r.path.name))


def tick_grid(predictor, args, dt: float):
    """(特征窗口行数, 未来窗口行数, 每个 tick 的行数)：按采样间隔换算，和训练时的 40 / 20 一致。"""
    w = rows_for(predictor.window_s if predictor else 2.0, dt)
    h = rows_for(predictor.horizon_s if predictor else 1.0, dt)
    return w, h, rows_for(args.tick, dt)


def label_fn_of(rtt: np.ndarray, lost: np.ndarray, h: int, rtt_thresh: float, loss_thresh: float):
    return lambda idx: future_label(rtt, lost, idx, h, rtt_thresh, loss_thresh)


# ---------------- 回放 ----------------
def replay(args) -> int:
    files = []
    for pattern in args.trace:
        files.extend(sorted(glob.glob(pattern)))
    files = [Path(f) for f in files if Path(f).is_file()]
    if not files:
        raise SystemExit("没找到 trace：%s" % args.trace)
    if args.frames and len(files) > 1:
        raise SystemExit("--frames 只能配一条 --trace；多条 trace 会各自找同一次采集的 frames_sink 文件。")
    predictor = load_predictor(args)
    for path in files:
        trace = ProbeTrace(path, args.timeout * 1000.0)
        frames = Path(args.frames) if args.frames else (None if args.no_frames else trace.frames_path())
        replay_trace(args, trace, frames, predictor)
    print("\n校验与评估：\n  python scripts/validate_log.py \"%s/*.jsonl\" --strict\n"
          "  python scripts/eval_episode.py \"%s/p2_replay_*.jsonl\" --out analysis/p2_policy_summary.csv"
          % (args.out, args.out))
    return 0


def link_state(reply_ms: np.ndarray, first_ms: float, idx: int, t_ms: float, down_after_ms: float, lookback: int):
    """断连判定：最近一次收到回包的时刻距今超过 down_after_ms。只看到这一 tick 为止已经到达的回包。"""
    seg = reply_ms[max(0, idx + 1 - lookback):idx + 1]
    seg = seg[~np.isnan(seg) & (seg <= t_ms)]
    last = float(seg.max()) if seg.size else first_ms
    return (t_ms - last > down_after_ms), (t_ms - last) / 1000.0


def replay_trace(args, trace: ProbeTrace, frames, predictor) -> None:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    w, h, n_tick = tick_grid(predictor, args, trace.dt)
    dwell = max(1, int(round(args.min_dwell / args.tick)))
    rtt_thresh = predictor.rtt_thresh if predictor else 80.0
    loss_thresh = predictor.loss_thresh if predictor else 0.03
    down_after_ms = args.link_down_after * 1000.0
    lookback = int(args.link_down_after / trace.dt) + 10
    route = trace.label()
    base = args.run_id or "p2_replay_%s" % safe_label(route)
    log = FrameLog(frames) if frames else None

    runners = [Runner(policy, out, "%s_%s" % (base, policy),
                      Scheduler(policy, args.threshold, dwell), VirtualStream(log), True)
               for policy in args.policy]
    t0_ms, t_end_ms = int(trace.wall_ms[0]), int(trace.wall_ms[0])
    for r in runners:
        r.log.start(t0_ms, r.policy, route)
    common = {"trace": str(trace.path), "frames": str(frames) if frames else None, "label": route,
              "window_rows": w, "horizon_rows": h, "rows_per_tick": n_tick, "min_dwell_ticks": dwell,
              "model_hash": predictor.hash if predictor else None,
              "bundle_threshold": predictor.bundle_threshold if predictor else None,
              "env": predictor.env if predictor else None,
              "rtt_thresh": rtt_thresh, "loss_thresh": loss_thresh, "interrupted": False}
    print("%s：%d 行探测（%.0f 秒）｜ 窗口 %d 行，每 %d 行一个 tick ｜ 码流数据 %s"
          % (trace.name, len(trace), trace.dt * (len(trace) - 1), w, n_tick, "有" if log else "无"))

    window, tick_id, i = FeatureWindow(w), 0, 0
    label_of = label_fn_of(trace.rtt, trace.lost, h, rtt_thresh, loss_thresh)

    def meta_of(r: Runner) -> dict:
        return {"mode": "replay", "run_id": r.log.run_id, "policy": r.policy, "executes": r.drives,
                "tick_s": args.tick, "threshold": None if r.policy == "rule" else args.threshold,
                "min_dwell_s": args.min_dwell, "link_down_after_s": args.link_down_after,
                "model": None if args.no_model else str(args.model), "t_end_ms": t_end_ms,
                **common, **r.stats()}

    try:
        while True:
            stop = w - 1 + tick_id * n_tick            # 这个 tick 的特征窗口最后一行
            if stop >= len(trace):
                break
            new_rows = [(trace.rtt[j], trace.rssi[j], trace.lost[j]) for j in range(i, stop + 1)]
            i = stop + 1
            t_ms = int(round(float(trace.settle_ms[stop])))   # 这一行定局的时刻 = 可以做决策的最早时刻
            t_end_ms = t_ms
            link_down, down_for = link_state(trace.reply_ms, float(trace.wall_ms[0]), stop, t_ms,
                                             down_after_ms, lookback)
            run_tick(runners, window, predictor,
                     Tick(tick_id, t_ms, t_ms - args.tick * 1000.0, link_down, down_for,
                          (stop, int(trace.wall_ms[stop])), time.perf_counter(), label_of(stop)),
                     new_rows)
            tick_id += 1
        if not tick_id:
            raise SystemExit("%s 太短，凑不满一个特征窗口。" % trace.name)
        finish_runners(runners, t_end_ms, meta_of)
    finally:
        for r in runners:                             # 中途出错也要把日志文件关掉
            r.log.close()
    for r in runners:
        print_summary(r, (t_end_ms - t0_ms) / 1000.0, log is not None)


# ---------------- 在线 ----------------
class RowFeed(threading.Thread):
    """把 Probe 里已经定局的探测行按序号交给调度器线程。

    一行"定局" = 收到回包，或者发出超过 timeout 仍没有回包（记丢包）。只交连续定局的那一段：
    某一行还没定局时，它后面的行即使已经有结果也先不交，这样交给调度器的顺序和训练时的样本顺序一致。
    """

    def __init__(self, probe: Probe, w: int, n_tick: int, down_after_s: float):
        super().__init__(daemon=True)
        self.probe, self.w, self.n_tick, self.down_after = probe, w, n_tick, float(down_after_s)
        self.cond = threading.Condition()
        self.rows = []                     # 已定局的行：(rtt_ms, rssi_dbm, lost, wall_ms)，按序号排列
        self.handed = 0                    # 已经交给调度器的行数
        self.n_replies_seen = 0
        self.last_reply_ms = None          # 最近一次看到新回包的时刻
        self.stopped = threading.Event()

    def run(self):
        while not self.stopped.is_set():
            try:
                self.poll()
            except Exception as exc:       # 这个线程不能把整个回合带崩
                print("  ⚠ 读取探测行出错：%s" % exc, flush=True)
            time.sleep(0.005)

    def poll(self):
        with self.cond:
            n = self.probe.n_replies
            if n != self.n_replies_seen:   # 收到了新的回包（迟到的也算，和采集器的断连提示同一口径）
                self.n_replies_seen, self.last_reply_ms = n, int(time.time() * 1000)
            with self.probe.lock:
                now = time.perf_counter()
                while True:
                    seq = len(self.rows) + 1
                    row = self.probe.results.get(seq)
                    if row is None:
                        e = self.probe.pending.get(seq)
                        if e is None or now - e[2] < self.probe.timeout:
                            break          # 还没定局，或者还没发出
                        row = [e[1], seq, "", "", 1, "", "", e[3]]
                    self.rows.append((None if row[2] == "" else float(row[2]),
                                      None if row[3] == "" else float(row[3]), int(row[4]), int(row[1])))
            self.cond.notify_all()

    def wait_tick(self, tick_id: int, deadline: float):
        """等到第 tick_id 个 tick 的特征窗口凑满，返回这一拍新定局的探测行；到了 deadline 还没凑满返回 None。

        每一拍只交到这个 tick 该用的那一行为止：调度线程被唤醒得晚时，后面几行可能也已定局，
        但它们留给下一拍，这样每一拍的窗口始终是网格上的 40 行（和训练样本同一口径）。
        """
        need = self.w + tick_id * self.n_tick
        with self.cond:
            while len(self.rows) < need:
                left = deadline - time.perf_counter()
                if left <= 0:
                    return None
                self.cond.wait(min(left, 0.2))
            new, self.handed = self.rows[self.handed:need], need
            return new

    def link_down(self, t_ms: int):
        """断连判定：最近一次收到回包距今超过约定秒数；一个回包都没收到过时，从第一行探测算起。"""
        with self.cond:
            last, first = self.last_reply_ms, (self.rows[0][3] if self.rows else None)
        ref = last if last is not None else first
        if ref is None:
            return False, 0.0
        return (t_ms - ref) / 1000.0 > self.down_after, (t_ms - ref) / 1000.0


def online(args) -> int:
    if len(args.policy) != 1:
        raise SystemExit("在线模式一次只执行一种策略：--policy 给一个，其余的用 --shadow 只记决策。")
    predictor = load_predictor(args)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    label = safe_label(args.label)
    started = datetime.now()
    base = args.run_id or "p2_online_%s_%s" % (label, started.strftime("%Y%m%d_%H%M%S"))
    w, h, n_tick = tick_grid(predictor, args, 1.0 / args.hz)
    dwell = max(1, int(round(args.min_dwell / args.tick)))
    rtt_thresh = predictor.rtt_thresh if predictor else 80.0
    loss_thresh = predictor.loss_thresh if predictor else 0.03
    Probe.mark_probes = not args.no_probe_qos
    policies = args.policy + list(args.shadow)

    print("回合 %s ｜ %.0f 秒 ｜ 执行 %s ｜ 影子 %s ｜ 阈值 %.2f ｜ 板端 %s ｜ 输出 %s"
          % (base, args.duration, args.policy[0], "、".join(args.shadow) or "无",
             args.threshold, args.board, out.resolve()))
    board = Board(args.board, args.ctrl_port)
    hello = board.call("hello")
    node = hello.get("node") if hello and hello.get("ok") else None
    if not node:
        raise SystemExit("控制通道（UDP %d）不通：在线模式需要板端运行 tools/board_node.py。"
                         "先运行 python tools/pc_collect.py doctor 查原因。" % args.ctrl_port)
    board.call("reset")
    sync_clock(board, args)
    try:
        sink = Sink(args.sink_bind, args.sink_port)
    except OSError as exc:
        raise SystemExit("笔记本无法监听 UDP %d（%s）。换一个 --sink-port，或关掉占用端口的程序。" % (args.sink_port, exc))
    stop_stream = threading.Event()
    streamer = threading.Thread(target=board.stream_loop, args=(stop_stream,), daemon=True)
    streamer.start()
    board.call("stream", on=True, port=board.stream_port, period_ms=args.stream_ms)
    sink.start()
    r = board.call("frames", on=True, kb=TIER_KB, fps=TIER_FPS[0], seconds=0, port=args.sink_port)   # 从 L0 开始
    if not r or not r.get("ok"):
        raise SystemExit("板端没有应答“开始发码流”。")

    probe = Probe(args.board, args.probe_port, args.hz, args.timeout, args.late_timeout)
    feed = RowFeed(probe, w, n_tick, args.link_down_after)
    stream = BoardStream(board, sink, args.sink_port)
    runners = [Runner(p, out, "%s_%s" % (base, p), Scheduler(p, args.threshold, dwell), stream, k == 0)
               for k, p in enumerate(policies)]
    window = FeatureWindow(w)
    countdown(args.countdown)
    for r_ in runners:
        r_.log.start(int(time.time() * 1000), r_.policy, label)
    t_start = time.perf_counter()
    probe.start()
    feed.start()

    tick_id, interrupted, t_ms, t_print, failed = 0, False, None, t_start, None
    try:
        while True:
            new = feed.wait_tick(tick_id, t_start + args.duration)
            if new is None:
                break
            now = int(time.time() * 1000)
            link_down, down_for = feed.link_down(now)
            tick = Tick(tick_id, now, t_ms if t_ms is not None else now - args.tick * 1000.0,
                        link_down, down_for, (feed.handed - 1, new[-1][3]), time.perf_counter())
            run_tick(runners, window, predictor, tick, new, stats=stream.window_stats(tick.t_prev_ms, tick.t_ms))
            t_ms, tick_id = now, tick_id + 1
            if args.progress > 0 and time.perf_counter() - t_print >= args.progress:
                t_print = time.perf_counter()
                obs, d = runners[0].last
                print("  [%4.0fs] tick %d ｜ %s ｜ RTT 中位 %s ms ｜ 丢包 %.1f%% ｜ p %s ｜ %s → %s ｜ 帧 完整 %d/%d"
                      % (t_print - t_start, tick_id, datetime.now().strftime("%H:%M:%S"),
                         "—" if math.isnan(obs.rtt_med) else "%.1f" % obs.rtt_med, 100.0 * obs.loss,
                         "—" if obs.p is None else "%.2f" % obs.p, d.act_name,
                         "暂停" if d.tier is None else "L%d" % d.tier,
                         sink.n_ok, sink.n_frames), flush=True)
    except KeyboardInterrupt:
        interrupted = True
        print("\n  已中断。")
    except Exception as exc:                   # 出错也要停流、落盘、关文件，收尾之后再把异常抛出去
        failed = exc
    finally:
        try:
            # 收尾。板子不可达时“停止码流”指令会等满超时（outage_far 实测卡住近一分半），先探一下再发
            node_frames = None
            if board.call("hello", tries=1, timeout=2) is None:
                print("  ⚠ 板子现在不可达：跳过“停止码流”指令直接收尾；探测数据不受影响，"
                      "板端会在下一条开始收帧时重置。", flush=True)
            else:
                node_frames = (board.call("frames", on=False, timeout=30) or {}).get("frames")
            feed.stopped.set()
            probe.stop()
            time.sleep(0.8)                    # 等没收齐的帧被记为不完整
            sink.stop()
            board.call("stream", on=False)
            stop_stream.set()
            streamer.join(1.0)
            rows = probe.rows()
            if not rows:                       # 倒计时阶段就按了 Ctrl+C
                print("  没有开始（已取消），不写文件。")
            elif failed is None:               # 中途出错时不把半截结果当成功写出
                finish_online(args, runners, base, label, started, rows, sink, board, node_frames, stream,
                              predictor, h, dwell, w, n_tick, rtt_thresh, loss_thresh, interrupted, tick_id)
        finally:
            for r_ in runners:
                r_.log.close()
    if failed is not None:
        raise failed
    return 0


def finish_online(args, runners, base, label, started, rows, sink, board, node_frames, stream,
                  predictor, h, dwell, w, n_tick, rtt_thresh, loss_thresh, interrupted, tick_id) -> None:
    """在线回合的收尾：落盘探测/码流/链路状态，写回合汇总、事后标签和参数，打印结果。"""
    out = Path(args.out)
    write_csv(out / (base + ".probe.csv"), PROBE_COLS, rows)
    write_csv(out / (base + ".frames_sink.csv"), FRAME_COLS, sink.rows)
    if board.link_rows:
        write_csv(out / (base + ".boardlink.csv"), STREAM_COLS, board.link_rows)
    common = {"label": label, "board": args.board, "started_at": started.isoformat(timespec="seconds"),
              "duration_s": args.duration, "window_rows": w, "horizon_rows": h, "rows_per_tick": n_tick,
              "min_dwell_ticks": dwell, "model_hash": predictor.hash if predictor else None,
              "bundle_threshold": predictor.bundle_threshold if predictor else None,
              "env": predictor.env if predictor else None,
              "rtt_thresh": rtt_thresh, "loss_thresh": loss_thresh, "interrupted": interrupted,
              "probe_csv": base + ".probe.csv", "frames_sink_csv": base + ".frames_sink.csv",
              "boardlink_csv": base + ".boardlink.csv" if board.link_rows else None,
              "board_frames": node_frames, "cmds_ok": stream.cmd_ok, "cmds_failed": stream.cmd_fail}

    def meta_of(r_: Runner) -> dict:
        return {"mode": "online", "run_id": r_.log.run_id, "policy": r_.policy, "executes": r_.drives,
                "tick_s": args.tick, "threshold": None if r_.policy == "rule" else args.threshold,
                "min_dwell_s": args.min_dwell, "link_down_after_s": args.link_down_after,
                "model": None if args.no_model else str(args.model),
                "t_end_ms": int(time.time() * 1000), **common, **r_.stats()}

    rtt = np.array([np.nan if row[2] == "" else float(row[2]) for row in rows])
    lost = np.array([int(row[4]) for row in rows])
    finish_runners(runners, int(time.time() * 1000), meta_of,
                   label_fn_of(rtt, lost, h, rtt_thresh, loss_thresh))
    s = summarize(rows)
    print("\n完成 %s：%d 个 tick ｜ 探测 收 %d/%d（丢 %.1f%%）｜ RTT 中位 %s ms ｜ P95 %s ms ｜ 控制指令成功 %d、失败 %d"
          % (base, tick_id, s["received"], s["sent"], 100 * s["loss_rate"], s["rtt_ms"]["median"],
             s["rtt_ms"]["p95"], stream.cmd_ok, stream.cmd_fail))
    if node_frames:
        print("        板端：%s" % json.dumps(node_frames, ensure_ascii=False))
    for r_ in runners:
        print_summary(r_, tick_id * args.tick, True)


# ---------------- 入口 ----------------
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="调度器：回放（不需要板子）或在线（板端节点）跑一个调度回合")
    ap.add_argument("--mode", choices=["replay", "online"], default="replay")
    ap.add_argument("--policy", nargs="+", choices=POLICIES, default=list(POLICIES),
                    help="回放：跑哪几种策略（默认三种都跑）。在线：只给一个，由它执行")
    ap.add_argument("--shadow", nargs="*", choices=POLICIES, default=[],
                    help="仅在线：这些策略只记决策、不发指令，和执行策略看同一份数据")
    ap.add_argument("--threshold", type=float, default=0.50, help="预测概率达到它就降档（默认 0.50）")
    ap.add_argument("--min-dwell", type=float, default=5.0, help="升档前距上次切换至少停留多少秒（默认 5）")
    ap.add_argument("--link-down-after", type=float, default=3.0, help="多少秒没有回包算断连（默认 3）")
    ap.add_argument("--tick", type=float, default=1.0, help="决策间隔（秒，默认 1）")
    ap.add_argument("--model", default=str(ROOT / "models" / "model.joblib"))
    ap.add_argument("--no-model", action="store_true", help="不加载模型（只适合跑 rule）")
    ap.add_argument("--out", default=str(ROOT / "runtime"), help="输出目录（默认 runtime/）")
    ap.add_argument("--run-id", default="",
                    help="回放默认 p2_replay_<标签>，在线默认 p2_online_<标签>_<时间>；每个策略的文件名再加 _<策略>")
    ap.add_argument("--timeout", type=float, default=0.2,
                    help="回包超过这么多秒没到就记为丢包（回放里也是一行定局的最晚时刻）")

    r = ap.add_argument_group("回放")
    r.add_argument("--trace", nargs="+", default=[], help="probe_*.csv，可以给多个或用通配符")
    r.add_argument("--frames", default="", help="frames_sink_*.csv；不给就找同一次采集的那一份")
    r.add_argument("--no-frames", action="store_true", help="不用码流数据（码流统计记为无）")

    o = ap.add_argument_group("在线")
    o.add_argument("--board", default=os.environ.get("PATROLINK_BOARD"),
                   help="板端节点的 IP（也可用环境变量 PATROLINK_BOARD 设置）")
    o.add_argument("--label", default="online", help="这一回合的名字，用在文件名和 route 里")
    o.add_argument("--duration", type=float, default=60.0, help="跑多少秒")
    o.add_argument("--countdown", type=int, default=0, help="开始前倒数多少秒")
    o.add_argument("--progress", type=float, default=5.0, help="实时打印的间隔（秒），0 = 关闭")
    o.add_argument("--probe-port", type=int, default=9000)
    o.add_argument("--ctrl-port", type=int, default=9002)
    o.add_argument("--sink-port", type=int, default=9001, help="笔记本收帧的端口")
    o.add_argument("--sink-bind", default="0.0.0.0", help="笔记本收帧的监听地址")
    o.add_argument("--hz", type=float, default=20.0, help="探测频率")
    o.add_argument("--late-timeout", type=float, default=1.0, help="迟到的回包最多等多久")
    o.add_argument("--stream-ms", type=int, default=200, help="板端上报链路状态的间隔（毫秒）")
    o.add_argument("--no-time-sync", action="store_true", help="不把板子的时钟同步成笔记本的时间")
    o.add_argument("--no-probe-qos", action="store_true", help="不给探测包打低时延标记")
    return ap


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass
    raise_timer_resolution()
    if len(set(args.policy) | set(args.shadow)) != len(args.policy) + len(args.shadow):
        raise SystemExit("--policy 和 --shadow 里有重复的策略。")
    if args.mode == "replay":
        if not args.trace:
            raise SystemExit("回放需要 --trace，例如 --trace data/probe_wall_5m_20261130_220206.csv")
        return replay(args)
    if not args.board:
        raise SystemExit("在线模式需要 --board（板端节点的 IP），或者先设置环境变量 PATROLINK_BOARD。")
    return online(args)


if __name__ == "__main__":
    raise SystemExit(main())
