#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""调度器的滑窗特征与事后标签，口径与 ml/build_dataset.py 的 compute_rows 逐数一致。

回放和在线共用：探测行按序号顺序 push 进 FeatureWindow，凑满 w 行之后，每个 tick 用最近 w 行算 13 维特征。
特征只看过去；标签（未来 1 s 是否恶化）只在事后算，供评估对照，不进特征，也不进时间线日志。

只依赖 numpy。口径一偏，模型就会悄悄失效，所以 runtime/tests/test_features.py 拿 data/ 的实测 trace
逐样本对照 compute_rows；改动本文件或 build_dataset.py 之后都要跑一遍。
"""
from __future__ import annotations

import csv
import json
import warnings
from collections import deque
from pathlib import Path

import numpy as np

FEATURES = [
    "rtt_med", "rtt_p95", "rtt_std", "rtt_min", "rtt_max", "rtt_slope",
    "loss_rate", "jitter_med", "rssi_med", "rssi_std", "rssi_slope",
    "valid_ratio", "rtt_delta",
]

NO_RSSI = -32768                        # 板端读不到 RSSI 时回包里的值，当作缺失


def _stats(x: np.ndarray):
    """忽略 NaN 的中位数、P95、标准差、最小、最大、斜率（同 build_dataset.stats）。"""
    v = x[~np.isnan(x)]
    if v.size == 0:
        return (np.nan,) * 6
    # 有效点仍以 0..n-1 编号。中心化最小二乘避免拟合常量截距产生伪斜率。
    if np.all(v == v[0]):
        a = float(v[0])
        return a, a, 0.0, a, a, 0.0
    slope = 0.0
    if v.size > 2:
        t = np.arange(v.size, dtype=float) - (v.size - 1) / 2
        slope = round(float(np.sum(t * (v - v[0])) / np.sum(t * t)), 12)
    return (float(np.median(v)), float(np.percentile(v, 95)), round(float(np.std(v)), 12),
            float(np.min(v)), float(np.max(v)), slope)


def window_features(rtt: np.ndarray, rssi: np.ndarray, lost: np.ndarray) -> np.ndarray:
    """对一个窗口（三个等长数组，按时间先后）算 13 维特征，顺序同 FEATURES。"""
    w = rtt.size
    med, p95, std, mn, mx, slope = _stats(rtt)
    r_med, _p95, r_std, _mn, _mx, r_slope = _stats(rssi)
    loss_rate = float(np.mean(lost))
    diffs = np.abs(np.diff(rtt)) if w > 2 else np.array([np.nan])
    jitter = float(np.nanmedian(diffs)) if np.any(~np.isnan(diffs)) else np.nan
    valid = float(np.mean(~np.isnan(rtt)))
    has_rtt = bool(np.any(~np.isnan(rtt)))
    if has_rtt:                           # 窗口前 1/4 段全是丢包时中位数为 NaN，numpy 会告警，结果不变
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            delta = float(med - np.nanmedian(rtt[: max(1, w // 4)]))
    else:
        delta = np.nan
    return np.array([med, p95, std, mn, mx, slope, loss_rate, jitter,
                     r_med, r_std, r_slope, valid, round(delta, 12)])


def future_label(rtt: np.ndarray, lost: np.ndarray, i: int, h: int,
                 rtt_thresh: float, loss_thresh: float):
    """第 i 行之后 h 行这个未来窗口是否恶化，同 compute_rows 的标签口径。

    返回 (label, 未来 RTT P95, 未来丢包率)；未来窗口不完整（trace 到头）时返回 None。
    """
    if i + h >= lost.size:
        return None
    f = rtt[i + 1:i + 1 + h]
    fut_p95 = float(np.nanpercentile(f, 95)) if np.any(~np.isnan(f)) else np.nan
    fut_loss = float(np.mean(lost[i + 1:i + 1 + h]))
    degraded = int((not np.isnan(fut_p95) and fut_p95 >= rtt_thresh) or fut_loss >= loss_thresh)
    return degraded, fut_p95, fut_loss


def rows_for(seconds: float, dt: float) -> int:
    """按采样间隔把秒数换成行数（同 compute_rows 的取整方式）。"""
    return max(1, int(round(seconds / dt)))


class FeatureWindow:
    """最近 w 行探测的滑窗。"""

    def __init__(self, w: int):
        self.w = max(3, int(w))
        self._rtt = deque(maxlen=self.w)
        self._rssi = deque(maxlen=self.w)
        self._lost = deque(maxlen=self.w)
        self.n = 0                                   # 一共推入了多少行

    def push(self, rtt_ms, rssi_dbm, lost: int) -> None:
        self._rtt.append(np.nan if rtt_ms is None else float(rtt_ms))
        self._rssi.append(np.nan if rssi_dbm is None else float(rssi_dbm))
        self._lost.append(int(lost))
        self.n += 1

    @property
    def full(self) -> bool:
        return self.n >= self.w

    def window(self):
        """(rtt, rssi, lost) 三个等长数组，按时间先后排列。"""
        return (np.array(self._rtt, dtype=float),
                np.array(self._rssi, dtype=float),
                np.array(self._lost, dtype=int))

    def features(self):
        """13 维特征；窗口还没凑满时返回 None。"""
        return window_features(*self.window()) if self.full else None


# ---------------- 读实测 trace ----------------
class ProbeTrace:
    """一条 probe_*.csv：按时间排好的四个数组，外加每行回包到达的时刻。"""

    def __init__(self, path, timeout_ms: float = 200.0):
        self.path = Path(path)
        self.name = self.path.name
        wall, rtt, rssi, lost, reply = [], [], [], [], []
        with self.path.open(encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                wall.append(float(row["wall_ms"]))
                rtt.append(float(row["rtt_ms"]) if row["rtt_ms"] not in ("", None) else np.nan)
                r = float(row["rssi_dbm"]) if row.get("rssi_dbm") not in ("", None) else np.nan
                rssi.append(np.nan if r == NO_RSSI else r)
                lost.append(int(row["lost"]))
                # 回包到达的时刻：按时到的用 wall_ms + rtt，迟到回包用 wall_ms + late_rtt_ms；没有回包为 NaN
                if row["rtt_ms"] not in ("", None):
                    reply.append(wall[-1] + float(row["rtt_ms"]))
                elif row.get("late_rtt_ms") not in ("", None):
                    reply.append(wall[-1] + float(row["late_rtt_ms"]))
                else:
                    reply.append(np.nan)
        order = np.argsort(wall, kind="stable")
        self.wall_ms = np.array(wall)[order]
        self.t = self.wall_ms / 1000.0                  # 秒，同 build_dataset.load_trace
        self.rtt = np.array(rtt, dtype=float)[order]
        self.rssi = np.array(rssi, dtype=float)[order]
        self.lost = np.array(lost, dtype=int)[order]
        self.reply_ms = np.array(reply, dtype=float)[order]
        # 这一行定局的时刻：回了包的是 发送时刻 + RTT，没回的是 发送时刻 + 超时
        self.settle_ms = np.where(np.isnan(self.rtt), self.wall_ms + timeout_ms, self.wall_ms + self.rtt)

    def __len__(self):
        return self.wall_ms.size

    @property
    def dt(self) -> float:
        """相邻两行的间隔（秒），同 compute_rows 的取法。"""
        return float(np.median(np.diff(self.t))) if len(self) > 1 else 0.05

    def label(self):
        """采集标签：probe_<标签>_<日期>_<时间>.csv 里的 <标签>。"""
        stem = self.path.stem
        return stem[6:].rsplit("_", 2)[0] if stem.startswith("probe_") else stem

    def frames_path(self):
        """同一次采集的 frames_sink 文件（和 probe 文件在同一目录、时间戳相同）；没有则返回 None。"""
        p = self.path.with_name(self.path.name.replace("probe_", "frames_sink_", 1))
        return p if p.is_file() else None

    def meta(self) -> dict:
        p = self.path.with_suffix(".json")
        if not p.is_file():
            return {}
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            return {}
