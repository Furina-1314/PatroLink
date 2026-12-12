#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""板端 tier 指令的本机回环自测：起一个真实的 tools/board_node.py 进程（127.0.0.1），
运行中依次切 L1 → L3 → L0，在笔记本侧检查：
    - 每一档实测到的帧率跟着变（约 416 / 312 / 104 帧/秒），和应答里的设定值一致；
    - 帧号连续、切换瞬间没有停顿（不停流）；
    - 板端汇总里的码流分段首尾相接，切档次数正确；
    - 停流之后 tier 也能单独把码流按该档启动起来；非法 level 被拒绝。
没有板子时用它验证 P0；实链上的验证留给板子会话。

    python -m pytest runtime/tests/test_board_tier.py
    python runtime/tests/test_board_tier.py
"""
from __future__ import annotations

import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import ROOT, run_tests  # noqa: E402

from pc_collect import Board, Sink  # noqa: E402
from policies import TIER_FPS, TIER_KB, TIER_MBPS  # noqa: E402

SEG = 1.8                 # 每一档持续多少秒
TOL = 0.12                # 实测帧率与设定值允许的相对偏差


def free_ports(n: int) -> list[int]:
    """借 n 个当前空闲的端口：先绑到 0 号端口读出系统分配的号，再放开。"""
    socks, ports = [], []
    for _ in range(n):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind(("127.0.0.1", 0))
        socks.append(s)
        ports.append(s.getsockname()[1])
    for s in socks:
        s.close()
    return ports


class BoardProcess:
    """在子进程里跑 tools/board_node.py，等它的控制通道通了再返回。"""

    def __init__(self, tmp: Path):
        self.probe_port, self.sink_port, self.ctrl_port = free_ports(3)
        self.log = (tmp / "node.log").open("w", encoding="utf-8")
        self.proc = subprocess.Popen(
            [sys.executable, str(ROOT / "tools" / "board_node.py"), "--bind", "127.0.0.1",
             "--probe-port", str(self.probe_port), "--ctrl-port", str(self.ctrl_port), "--out", str(tmp / "board")],
            stdout=self.log, stderr=subprocess.STDOUT)
        self.board = Board("127.0.0.1", self.ctrl_port)
        deadline = time.perf_counter() + 15
        while not self.board.call("hello", tries=1, timeout=0.5):
            if self.proc.poll() is not None or time.perf_counter() > deadline:
                self.close()
                raise AssertionError("板端节点没有启动：%s" % (tmp / "node.log").read_text(encoding="utf-8")[-500:])

    def close(self):
        try:
            self.board.sock.close()
        except OSError:
            pass
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.log.close()


def fps_between(rows, lo: float, hi: float) -> float:
    """到达时刻落在 [lo, hi) 秒内的帧数 ÷ 时长。"""
    return sum(1 for x in rows if lo <= x[0] / 1000.0 < hi) / (hi - lo)


def test_tier_switches_rate_without_stopping_stream():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:   # Windows 上日志文件可能还被人占用，删不掉就算了
        node = BoardProcess(Path(tmp))
        sink = Sink("127.0.0.1", node.sink_port)
        sink.start()
        try:
            r = node.board.call("frames", on=True, kb=TIER_KB, fps=TIER_FPS[0], seconds=0, port=node.sink_port)
            assert r and r.get("ok"), r
            t0, applied_at = time.time(), []
            time.sleep(SEG)
            for level in (1, 3, 0):
                r = node.board.call("tier", level=level, port=node.sink_port)
                assert r and r.get("ok") and r.get("applied"), r
                assert r["level"] == level and r["kb"] == TIER_KB and r["fps"] == TIER_FPS[level]
                assert r["wire_mbps"] == TIER_MBPS[level]
                applied_at.append(time.time())
                time.sleep(SEG)
            bad = node.board.call("tier", level=7)
            assert bad and bad.get("ok") is False, bad
            r = node.board.call("frames", on=False, timeout=30)
            time.sleep(0.8)                               # 等没收齐的帧被记为不完整
        finally:
            sink.stop()
            node.close()
        # [first_wall_ms, frame_id, n_frag, n_recv, n_lost, bytes, complete, span_ms]
        rows = sorted(sink.rows, key=lambda x: x[1])
        ids = [x[1] for x in rows]
        assert len(ids) > 2000 and ids[-1] - ids[0] + 1 == len(ids), "回环上帧号应当连续（切档不停流）"
        assert all(x[6] == 1 for x in rows), "回环上帧都应当完整"

        # 每一档取中段（切档后留 0.3 秒过渡）算实测帧率：段界依次是开始时刻、三次切档、最后一次切档后 SEG 秒
        bounds = [t0] + applied_at + [applied_at[-1] + SEG]
        levels = (0, 1, 3, 0)
        measured = [fps_between(rows, bounds[k] + 0.3, bounds[k + 1] - 0.3) for k in range(4)]
        print("  实测帧率 L0/L1/L3/L0 = %.1f / %.1f / %.1f / %.1f（设定 %s）" % (
            *measured, " / ".join("%.1f" % TIER_FPS[x] for x in levels)))
        for got, level in zip(measured, levels):
            assert abs(got - TIER_FPS[level]) / TIER_FPS[level] < TOL, (level, got)
        # 切换瞬间没有停顿：每次切档前后 0.25 秒里，相邻两帧的最大间隔不超过 50 ms（最低档的帧间隔是 9.6 ms）
        times = sorted(x[0] / 1000.0 for x in rows)
        for t in applied_at:
            near = [x for x in times if t - 0.25 <= x <= t + 0.25]
            assert len(near) >= 20, (t, len(near))
            assert max(b - a for a, b in zip(near, near[1:])) < 0.05, t

        summary = r.get("frames") or {}
        rates = summary.get("rates") or []
        print("  板端汇总：%s" % {k: summary.get(k) for k in ("frames_sent", "frames_acked", "tier_changes")})
        assert summary.get("tier_changes") == 3 and len(rates) == 4
        assert rates[0]["frame_id_from"] == ids[0] and rates[-1]["frame_id_from"] <= ids[-1]
        starts = [x["frame_id_from"] for x in rates]
        assert starts == sorted(starts) and len(set(starts)) == 4
        assert [x["fps"] for x in rates] == [round(TIER_FPS[x], 3) for x in levels]
        # 相邻两段首尾相接：按每段的帧率和时长推算，后一段的起点落在前一段起点之后、总帧数之内
        assert all(a["frame_id_from"] < b["frame_id_from"] <= ids[-1] for a, b in zip(rates, rates[1:]))
        assert summary.get("frames_acked", 0) >= 0.98 * summary.get("frames_sent", 1)


def test_tier_starts_stream_when_stopped():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:   # Windows 上日志文件可能还被人占用，删不掉就算了
        node = BoardProcess(Path(tmp))
        sink = Sink("127.0.0.1", node.sink_port)
        sink.start()
        try:
            r = node.board.call("tier", level=2, port=node.sink_port)     # 之前没有码流：等价于按 L2 开始发
            assert r and r.get("ok") and r.get("applied"), r
            t0 = time.time()
            time.sleep(2.0)
            node.board.call("frames", on=False, timeout=30)
            time.sleep(0.8)
        finally:
            sink.stop()
            node.close()
        rows = sorted(sink.rows, key=lambda x: x[1])
        fps = fps_between(rows, t0 + 0.3, t0 + 1.7)
        print("  停流后 tier 单独启动：实测 %.1f 帧/秒（设定 %.1f）" % (fps, TIER_FPS[2]))
        assert abs(fps - TIER_FPS[2]) / TIER_FPS[2] < TOL
        assert [x[1] for x in rows] == list(range(rows[0][1], rows[-1][1] + 1))


if __name__ == "__main__":
    raise SystemExit(run_tests(globals()))
