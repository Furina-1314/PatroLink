#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""时间线日志（timeline.jsonl，契约 v0.2）的写出。

一回合一个文件：首行 episode_start，逐 tick 一行，末行 episode_end。字段契约见 docs/01-日志字段.md，
机器可读版本在 schema/timeline.fields.json；写完用 scripts/validate_log.py 校验。
只依赖标准库。
"""
from __future__ import annotations

import json
import math
from pathlib import Path

SCHEMA_VERSION = "0.2"


def clean(value):
    """换成能进 JSON 的值：NaN → null，numpy 标量 → Python 标量。"""
    if isinstance(value, dict):
        return {k: clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    if type(value).__module__ == "numpy":
        value = value.item()
    if isinstance(value, float):
        return None if math.isnan(value) else value
    return value


def pct(values, q: float):
    if not values:
        return None
    s = sorted(values)
    k = (len(s) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


class TimelineWriter:
    """一个回合的 JSONL。每写一行就落盘，在线运行时面板可以边跑边看。"""

    def __init__(self, path, run_id: str, ep_id: int = 1):
        self.path, self.run_id, self.ep_id = Path(path), run_id, int(ep_id)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._f = self.path.open("w", encoding="utf-8", newline="\n")
        self.n_ticks = self.n_switched = self.bytes_up = 0
        self.latency = []

    def _write(self, event: str, rec: dict) -> None:
        out = {"schema_version": SCHEMA_VERSION, "event": event,
               "run_id": self.run_id, "ep_id": self.ep_id}
        out.update(rec)
        self._f.write(json.dumps(clean(out), ensure_ascii=False, separators=(",", ":")) + "\n")
        self._f.flush()

    def start(self, t_ms: int, policy: str, route=None) -> None:
        self._write("episode_start", {"t_ms": int(t_ms), "policy": policy, "route": route})

    def tick(self, rec: dict) -> None:
        self.n_ticks += 1
        self.n_switched += int(rec["exec_switched"])
        self.bytes_up += int(rec["exec_bytes_up"])
        self.latency.append(float(rec["exec_t_total_ms"]))
        self._write("tick", rec)

    def end(self, t_ms: int) -> None:
        """回合汇总：ep_success / ep_reward_sum 要有视觉任务才有定义，码流阶段不写。"""
        p95 = pct(self.latency, 0.95)
        self._write("episode_end", {
            "t_ms": int(t_ms), "ep_bytes_up": self.bytes_up,
            "ep_p95_lat_ms": None if p95 is None else round(p95, 1), "ep_switches": self.n_switched})

    def close(self) -> None:
        if not self._f.closed:
            self._f.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
