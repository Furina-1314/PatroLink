#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""特征器回归测试：runtime/features.py 对 data/ 每条实测 trace 算出的 13 维特征和标签，
必须与 ml/build_dataset.py 的 compute_rows 逐样本相等（最大绝对差 < 1e-9，NaN 对 NaN）。

    python -m pytest runtime/tests/test_features.py
    python runtime/tests/test_features.py
"""
from __future__ import annotations

import sys
import warnings
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import ROOT, run_tests  # noqa: E402

import build_dataset as bd  # noqa: E402
from features import FEATURES, FeatureWindow, ProbeTrace, future_label, rows_for  # noqa: E402

TOL = 1e-9


def _gap(a: float, b: float) -> float:
    """两个数的差；两边都是 NaN 记 0，只有一边是 NaN 记 inf。"""
    if np.isnan(a) and np.isnan(b):
        return 0.0
    return abs(a - b)


def test_features_match_build_dataset():
    traces = sorted((ROOT / "data").glob("probe_*.csv"))
    assert traces, "data/ 下没有 probe_*.csv"
    worst, n = 0.0, 0
    for path in traces:
        tr = ProbeTrace(path)
        with warnings.catch_warnings():         # 参考实现在"窗口前 1/4 全丢包"时会告警，这里只比数值
            warnings.simplefilter("ignore", RuntimeWarning)
            rows = bd.compute_rows(bd.load_trace(path), 2.0, 1.0, 0.2, 80.0, 0.03)
        w, h, s = rows_for(2.0, tr.dt), rows_for(1.0, tr.dt), rows_for(0.2, tr.dt)
        assert (w, h, s) == (40, 20, 4), f"{tr.name}: 20 Hz 下应为 w/h/s = 40/20/4，实际 {w}/{h}/{s}"

        fw = FeatureWindow(w)
        k = 0
        for i in range(len(tr)):
            rtt, rssi = tr.rtt[i], tr.rssi[i]
            fw.push(None if np.isnan(rtt) else rtt, None if np.isnan(rssi) else rssi, int(tr.lost[i]))
            # 与 compute_rows 相同的取样位置：窗口从第 w-1 行起凑满，每 s 行一个样本，未来窗口要完整
            if i >= w - 1 and (i - (w - 1)) % s == 0 and i + h < len(tr):
                x = fw.features()
                row = rows[k]
                k += 1
                assert len(x) == len(FEATURES)
                for j, name in enumerate(FEATURES):
                    gap = _gap(float(x[j]), float(row[name]))
                    worst = max(worst, gap)
                    assert gap < TOL, f"{tr.name} 行 {i} 特征 {name}: {x[j]!r} != {row[name]!r}"
                lab = future_label(tr.rtt, tr.lost, i, h, 80.0, 0.03)
                assert lab[0] == row["label"], f"{tr.name} 行 {i} 标签 {lab[0]} != {row['label']}"
                n += 1
        assert k == len(rows), f"{tr.name}: 样本数 {k} != compute_rows 的 {len(rows)}"
    assert n > 1000
    print(f"  {len(traces)} 条 trace，{n} 个样本，13 列特征与标签逐样本一致，最大绝对差 {worst:.3g}")


def test_window_only_holds_past_rows():
    fw = FeatureWindow(4)
    for v in (1.0, 2.0, 3.0):
        fw.push(v, -50, 0)
        assert fw.features() is None            # 没凑满不算
    fw.push(4.0, -50, 0)
    x = fw.features()
    assert abs(x[0] - 2.5) < 1e-9 and abs(x[5] - 1.0) < 1e-9        # 中位数 2.5，斜率 1
    fw.push(100.0, -50, 1)                      # 最老的 1.0 被挤出窗口
    rtt, _rssi, lost = fw.window()
    assert list(rtt) == [2.0, 3.0, 4.0, 100.0] and list(lost) == [0, 0, 0, 1]


def test_all_lost_window_is_nan_rtt():
    """整窗丢包：RTT 类特征为 NaN，丢包率为 1，不抛异常。"""
    fw = FeatureWindow(40)
    for _ in range(40):
        fw.push(None, None, 1)
    x = fw.features()
    d = dict(zip(FEATURES, x))
    assert np.isnan(d["rtt_med"]) and d["loss_rate"] == 1.0 and d["valid_ratio"] == 0.0
    assert np.isnan(d["rtt_delta"]) and np.isnan(d["jitter_med"])


def test_equal_timestamps_keep_input_order():
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "probe_ties.csv"
        path.write_text("wall_ms,rtt_ms,rssi_dbm,lost\n" +
                        "".join(f"1000,{i},-40,0\n" for i in range(40)), encoding="utf-8")
        assert list(bd.load_trace(path)["rtt"]) == list(range(40))


def test_constant_and_linear_windows():
    from features import window_features
    v = np.full(40, 3.1)
    x = dict(zip(FEATURES, window_features(v, np.full(40, -47.), np.zeros(40))))
    for key in ("rssi_slope", "rtt_slope", "rssi_std", "rtt_std", "rtt_delta"):
        assert x[key] == 0.0, (key, x[key])
    for step in (-0.25, 0.001, 2.0):
        s = bd.stats(10 + step * np.arange(40))
        assert s["slope"] == step, s
    assert bd.stats(np.array([1., np.nan, 2., 3.]))["slope"] == 1.
    assert bd.stats(np.array([3., 4.]))["slope"] == 0.


if __name__ == "__main__":
    raise SystemExit(run_tests(globals()))
