#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回放器测试：同 trace 同策略同阈值两次回放逐字节相同（只有实测耗时 exec_t_total_ms 及其派生的 ep_p95_lat_ms 除外）；
日志过 validate_log.py --strict；回放时喂给模型的特征就是 compute_rows 的样本；断连 trace 上走完降档→暂停→重启。

    python -m pytest runtime/tests/test_replay.py
    python runtime/tests/test_replay.py
"""
from __future__ import annotations

import csv
import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import DEFAULT_MODEL, MODEL, ROOT, run_tests  # noqa: E402

import build_dataset as bd  # noqa: E402
import episode  # noqa: E402
from features import FEATURES  # noqa: E402
from policies import POLICIES  # noqa: E402

DATA = ROOT / "data"
QUIET = DATA / "probe_A_1_20261129_192129.csv"                 # 60 秒，全程良好
OUTAGE = DATA / "probe_outage_far_20261204_234211.csv"         # 两个完整的断连→恢复循环


def _replay(out: Path, trace: Path, *extra) -> None:
    episode.main(["--trace", str(trace), "--out", str(out), "--run-id", "t", "--model", str(MODEL), *extra])


def _lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines()


def _ticks(path: Path) -> list[dict]:
    return [json.loads(x) for x in _lines(path) if '"event":"tick"' in x]


def _validate(path: Path) -> None:
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "validate_log.py"), str(path), "--strict", "--quiet"],
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stdout + r.stderr


def _without_exec_time(line: str) -> str:
    """去掉实测耗时及其派生值：tick 的 exec_t_total_ms 和回合汇总的 ep_p95_lat_ms。"""
    rec = json.loads(line)
    rec.pop("exec_t_total_ms", None)
    rec.pop("ep_p95_lat_ms", None)
    return json.dumps(rec, sort_keys=True)


def test_replay_is_deterministic_and_valid():
    with tempfile.TemporaryDirectory() as tmp:
        a, b = Path(tmp) / "a", Path(tmp) / "b"
        _replay(a, QUIET)
        _replay(b, QUIET)
        for policy in POLICIES:
            for suffix in (".jsonl", ".labels.csv", ".meta.json"):
                la, lb = _lines(a / ("t_%s%s" % (policy, suffix))), _lines(b / ("t_%s%s" % (policy, suffix)))
                assert len(la) == len(lb) > 3
                if suffix == ".jsonl":
                    assert [_without_exec_time(x) for x in la] == [_without_exec_time(x) for x in lb], policy
                else:
                    assert la == lb, (policy, suffix)
            _validate(a / ("t_%s.jsonl" % policy))


def test_features_fed_to_model_are_training_samples():
    """回放每个 tick 的 probe_idx 都落在 compute_rows 的取样点上，13 维特征与它相等。"""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp)
        _replay(out, OUTAGE, "--policy", "hysteresis")
        aux = list(csv.DictReader((out / "t_hysteresis.labels.csv").open(encoding="utf-8")))
        rows = bd.compute_rows(bd.load_trace(OUTAGE), 2.0, 1.0, 0.2, 80.0, 0.03)
        assert len(aux) > 300 and len(rows) > 1500
        for k, a in enumerate(aux):              # compute_rows 每 4 行一个样本，tick 每 20 行一个：第 k 个 tick 对应第 5k 个样本
            idx = int(a["probe_idx"])
            assert idx == 39 + 20 * k and idx % 4 == 39 % 4
            if 5 * k >= len(rows):               # 回放的最后一个 tick 在 trace 末尾，未来窗口不完整，没有标签
                assert a["label"] == "" and k == len(aux) - 1
                continue
            row = rows[5 * k]
            for name in FEATURES:
                x, y = float(a[name]), float(row[name])
                assert x == y or (x != x and y != y), (k, name, x, y)
            assert int(a["label"]) == row["label"]


def test_outage_trace_pauses_and_resumes():
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp)
        _replay(out, OUTAGE, "--policy", "hysteresis")
        path = out / "t_hysteresis.jsonl"
        _validate(path)
        ticks = _ticks(path)
        cur, paused, tiers = 0, False, []
        for i, t in enumerate(ticks):
            tier = t["act_params"].get("tier")
            if t["act_name"] == "downscale":
                assert tier == cur + 1, "downscale 必须只降一档"
                cur = tier
            elif t["act_name"] == "skip_upload":
                assert t["act_reason"] == "link_lost_hold" and t["act_params"] == {}
                # 暂停的第一拍记切换，之后不记；第一拍的码流统计是暂停之前那一秒的，之后都是 0
                first = not paused
                assert t["exec_switched"] == int(first)
                if not first:
                    assert t["exec_bytes_up"] == 0 and t["exec_success"] == 0
                paused = True
            elif t["exec_switched"]:              # keep + 切换 = 升档，或断连恢复后按当前档重启
                assert t["act_reason"] in ("link_recovered", "link_good_conf_ok")
                if paused:
                    assert tier == cur
                    paused = False
                else:
                    assert tier == cur - 1
                    cur = tier
            tiers.append(cur)
        assert max(tiers) == 3 and not paused                       # 降到了保底档，结尾恢复
        assert any(t["link_rtt_ms"] is None and t["link_zone"] == "bad" for t in ticks)  # 整窗丢包时 RTT 为 null
        # 预测参与了决策：每一拍都有概率；因为概率降的档，reason 记 pred_degrade_<p>，动作是降一档
        # （已在保底档时是保持）。入库的模型在这条 trace 上应当至少先于实测丢包报出一次恶化
        # （重训后不再如此，说明模型变了，要重新评估）
        assert all(t["pred_p_degrade_1s"] is not None and t["pred_model_hash"] for t in ticks)
        by_pred = [t for t in ticks if t["act_reason"].startswith("pred_degrade_")]
        assert all(t["pred_p_degrade_1s"] >= 0.5 and t["act_name"] in ("downscale", "keep") for t in by_pred)
        assert by_pred or MODEL != DEFAULT_MODEL, "入库的模型在断连 trace 上一次都没有提前预警"


if __name__ == "__main__":
    raise SystemExit(run_tests(globals()))
