#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""在线模式的本机回环集成测试（不需要板子）。

在子进程里跑真实的板端节点（tools/board_node.py 的三个线程），从笔记本发来第一个探测包起按时间表改它的
探测丢包率，模拟"链路变差（25% 丢包）→ 断连（全部不回包 6 秒）→ 恢复"；笔记本侧跑
episode.py --mode online（执行 rule，hysteresis 作影子），检查整条在线闭环：
    - 变差后逐档降到保底档 L3，tier 指令都被板端确认；
    - 断连满 3 秒后 skip_upload，板端真的停流（之后实收 0 字节）；
    - 恢复后按当前档重启（tier），码流恢复、帧号接着排；
    - 重启后链路一直良好，之后每停留满 5 秒升一档；
    - 日志过 validate_log.py --strict；探测、码流、链路状态按采集器的格式落盘；
    - 影子策略只记决策不发指令，码流统计和执行策略记的是同一组数；
    - 同一份探测数据拿回放器重跑 rule，和在线实际执行的决策逐 tick 相同。

执行的是 rule：它的决策只看实测的 RTT 和丢包，换哪个模型结论都一样（CI 上用的是临时训练的模型）；
模型照样加载、逐拍预测并写进日志，所以预测这一段也在闭环里跑到了。
断言都按"结构"写（降档的档位序列、暂停之后是哪一拍、离重启多少拍升档），不依赖某一拍具体落在第几秒，
所以机器慢一点、拍晚个几百毫秒也不影响结论。

    python -m pytest runtime/tests/test_online_loopback.py
    python runtime/tests/test_online_loopback.py
"""
from __future__ import annotations

import argparse
import csv
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import MODEL, ROOT, run_tests  # noqa: E402

import episode  # noqa: E402
from pc_collect import Board  # noqa: E402
from test_board_tier import free_ports  # noqa: E402

# (从第一个探测包到达起多少秒, 探测丢包率)：一开始就变差，5.5 秒起断连，11.5 秒恢复
SCHEDULE = [(0.0, 0.25), (5.5, 1.0), (11.5, 0.0)]
DURATION = 22.0                 # 首拍在第 2 秒、之后每秒一拍，共 21 拍（tick 0–20）
DWELL = 5                       # --min-dwell 默认 5 秒 = 5 拍


def board_child(out: Path, probe_port: int, ctrl_port: int) -> None:
    """子进程入口：在本进程里跑板端节点，按时间表改探测丢包率。"""
    import board_node as bn
    args = argparse.Namespace(out=str(out), drop=0.0, late_every=0, late_ms=350.0, no_probe_qos=False)
    monitor = bn.LinkMonitor(None, 250, out)
    monitor.start()
    probe = bn.ProbeServer("127.0.0.1", probe_port, monitor, args)
    node = bn.Node(args, monitor, probe, "测试：不读 RSSI")
    ctrl = bn.CtrlServer(node, "127.0.0.1", ctrl_port)
    probe.start()
    ctrl.start()
    print("board ready", flush=True)
    while not probe.n_req:      # 时间表从笔记本发来第一个探测包算起：它加载模型要几秒，不能从节点启动算
        time.sleep(0.01)
    t0 = time.perf_counter()
    while True:
        t = time.perf_counter() - t0
        args.drop = [rate for start, rate in SCHEDULE if t >= start][-1]
        time.sleep(0.02)


def _ticks(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if '"event":"tick"' in x]


def _validate(path: Path) -> None:
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "validate_log.py"), str(path), "--strict", "--quiet"],
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stdout + r.stderr


def test_online_episode_over_loopback():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:   # Windows 上日志文件可能还被人占用，删不掉就算了
        tmp = Path(tmp)
        probe_port, sink_port, ctrl_port = free_ports(3)
        log = (tmp / "board.log").open("w", encoding="utf-8")
        child = subprocess.Popen(
            [sys.executable, __file__, "--board-child", str(tmp / "boardlog"), str(probe_port), str(ctrl_port)],
            stdout=log, stderr=subprocess.STDOUT)
        try:
            board = Board("127.0.0.1", ctrl_port)
            deadline = time.perf_counter() + 15
            while not board.call("hello", tries=1, timeout=0.5):
                if child.poll() is not None or time.perf_counter() > deadline:
                    raise AssertionError("板端子进程没有启动：%s" % (tmp / "board.log").read_text(encoding="utf-8")[-500:])
                time.sleep(0.1)
            board.sock.close()
            out = tmp / "out"
            # 走真正的命令行入口（含提高定时器精度）；回环上不做时钟同步
            code = episode.main([
                "--mode", "online", "--board", "127.0.0.1", "--probe-port", str(probe_port),
                "--ctrl-port", str(ctrl_port), "--sink-port", str(sink_port), "--sink-bind", "127.0.0.1",
                "--label", "loopback", "--duration", str(DURATION), "--out", str(out), "--run-id", "t",
                "--policy", "rule", "--shadow", "hysteresis", "--model", str(MODEL),
                "--progress", "0", "--no-time-sync"])
        finally:
            child.terminate()
            try:
                child.wait(5)
            except subprocess.TimeoutExpired:
                child.kill()
            log.close()
        assert code == 0, code

        for name in ("t.probe.csv", "t.frames_sink.csv", "t_rule.jsonl", "t_rule.labels.csv",
                     "t_hysteresis.jsonl", "t_hysteresis.meta.json"):
            assert (out / name).is_file(), "没有生成 %s" % name
        ticks = _ticks(out / "t_rule.jsonl")
        _validate(out / "t_rule.jsonl")
        _validate(out / "t_hysteresis.jsonl")
        assert 18 <= len(ticks) <= 21, len(ticks)
        with (out / "t_rule.labels.csv").open(encoding="utf-8") as f:
            aux = list(csv.DictReader(f))
        # 每一拍的特征窗口正好是网格上的 40 行：窗口最后一行的探测序号是 39, 59, 79, …（从 0 数）
        assert [int(row["probe_idx"]) for row in aux] == [39 + 20 * k for k in range(len(ticks))], "tick 没有对齐到 20 行的网格"

        # 降档：头三拍逐档降到保底档，每一步都是 tier 指令
        downs = [t for t in ticks if t["act_name"] == "downscale"]
        assert [t["act_params"]["tier"] for t in downs] == [1, 2, 3], [t["act_reason"] for t in ticks[:5]]
        assert [t["tick_id"] for t in downs] == [0, 1, 2], [t["tick_id"] for t in downs]
        assert all(t["exec_switched"] and t["exec_t_uplink_ms"] > 0 for t in downs)
        # 断连：skip_upload。第一拍发"停止码流"并记切换，之后每拍只是保持暂停；窗口全是丢包，RTT 为空
        skips = [i for i, t in enumerate(ticks) if t["act_name"] == "skip_upload"]
        assert 2 <= len(skips) <= 5, skips
        assert skips == list(range(skips[0], skips[-1] + 1)), "暂停应当是连续的几拍"
        assert all(ticks[i]["act_reason"] == "link_lost_hold" and ticks[i]["link_rtt_ms"] is None for i in skips)
        assert ticks[skips[0]]["exec_switched"] == 1 and ticks[skips[0]]["exec_t_uplink_ms"] > 0
        assert all(ticks[i]["exec_switched"] == 0 and ticks[i]["exec_t_uplink_ms"] == 0 for i in skips[1:])
        # 板端真的停了流：停流指令生效前已经在途的几帧之外，之后每一拍实收 0 字节
        assert ticks[skips[0] + 1]["exec_bytes_up"] <= 1200 * 104 // 2, ticks[skips[0] + 1]["exec_bytes_up"]   # L3 半秒的量
        assert all(ticks[i]["exec_bytes_up"] == 0 and ticks[i]["exec_success"] == 0
                   for i in range(skips[0] + 2, skips[-1] + 1))
        # 恢复：暂停结束后的第一拍按当前档 L3 重启，之后码流恢复
        r = skips[-1] + 1
        after = ticks[r]
        assert (after["act_name"], after["act_reason"], after["exec_switched"]) == ("keep", "link_recovered", 1)
        assert after["act_params"]["tier"] == 3 and after["exec_t_uplink_ms"] > 0
        assert sum(t["exec_bytes_up"] for t in ticks[r + 1:r + 3]) > 2 * 1200 * 80, "重启后码流没有恢复"   # L3 约 104 帧/秒
        fids = [t["frame_id"] for t in ticks]
        assert fids == sorted(fids) and len(set(fids)) > 10, "帧号应当单调递增（重启后接着排）"
        # 重启后链路一直良好：每停留满 5 拍升一档（L3 → L2 → L1），回合里没有别的切换
        ups = [t for t in ticks[r + 1:] if t["exec_switched"]]
        want = [ticks[r]["tick_id"] + DWELL * k for k in (1, 2) if r + DWELL * k < len(ticks)]
        assert [t["tick_id"] for t in ups] == want, [(t["tick_id"], t["act_name"], t["act_reason"]) for t in ticks[r:]]
        assert all(t["act_name"] == "keep" and t["exec_t_uplink_ms"] > 0 for t in ups)
        assert [t["act_params"]["tier"] for t in ups] == [3 - k for k in range(1, len(want) + 1)]
        assert all(ticks[u + 1]["exec_bytes_up"] > 1200 * 150 for u in want if u + 1 < len(ticks))   # L2 约 208 帧/秒
        # 指令数与实际切换一一对应：每一次切换发一条，全部被板端确认
        meta = json.loads((out / "t_rule.meta.json").read_text(encoding="utf-8"))
        assert meta["cmds_ok"] == sum(t["exec_switched"] for t in ticks) and meta["cmds_failed"] == 0, meta["cmds_ok"]
        assert meta["policy"] == "rule" and meta["executes"] is True and meta["threshold"] is None, meta
        assert (meta["down"], meta["skip"], meta["resume"], meta["up"]) == (3, 1, 1, len(ups)), meta
        sent = meta["board_frames"]["frames_sent"]
        assert sent > 0 and meta["board_frames"]["frames_acked"] >= 0.98 * sent, meta["board_frames"]

        # 影子策略：只记决策，why 里注明未执行；码流统计和执行策略记的是同一组数
        shadow = _ticks(out / "t_hysteresis.jsonl")
        assert len(shadow) == len(ticks)
        assert all(t["why"].startswith("影子决策（未执行）：") and t["exec_t_uplink_ms"] == 0 for t in shadow)
        assert [t["exec_bytes_up"] for t in shadow] == [t["exec_bytes_up"] for t in ticks]
        assert [t["pred_p_degrade_1s"] for t in shadow] == [t["pred_p_degrade_1s"] for t in ticks]   # 同一拍同一个概率
        smeta = json.loads((out / "t_hysteresis.meta.json").read_text(encoding="utf-8"))
        assert smeta["policy"] == "hysteresis" and smeta["executes"] is False and smeta["skip"] == 1, smeta

        # 事后标签：除了末尾未来窗口不完整的 tick，都有；断连前后的两类都在
        labels = [row["label"] for row in aux]
        assert len(labels) == len(ticks) and "" not in labels[:-1] and "1" in labels and "0" in labels

        # 回放与在线同一套决策：把这次在线记下的探测数据交给回放器跑 rule，逐 tick 的动作和在线实际执行的相同
        episode.main(["--trace", str(out / "t.probe.csv"), "--out", str(tmp / "replay"), "--run-id", "t",
                      "--policy", "rule", "--no-frames", "--no-model"])
        replayed = _ticks(tmp / "replay" / "t_rule.jsonl")
        key = lambda t: (t["act_name"], t["act_params"], t["exec_switched"])  # noqa: E731
        assert len(replayed) >= len(ticks), (len(replayed), len(ticks))
        assert [key(t) for t in replayed[:len(ticks)]] == [key(t) for t in ticks], "在线与回放的 rule 决策不一致"


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--board-child":
        board_child(Path(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]))
    else:
        raise SystemExit(run_tests(globals()))
