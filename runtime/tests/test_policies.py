#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""三种调度策略的行为测试：降档只降一档、升档要连续良好 + 最小停留、滞回、断连暂停与恢复，
以及 act_reason 标签都登记在 docs/02-动作契约.md 里。

    python -m pytest runtime/tests/test_policies.py
    python runtime/tests/test_policies.py
"""
from __future__ import annotations

import json
import math
import random
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import ROOT, run_tests  # noqa: E402

import pc_collect  # noqa: E402
from policies import (BAD_LOSS, BAD_RTT_MS, FLOOR, POLICIES, TIER_MBPS, Observation,  # noqa: E402
                      Scheduler, risk_of, tier_params, zone_of)

NAN = float("nan")


def obs(rtt=5.0, loss=0.0, p=None, link_down=False, down_for=0.0):
    return Observation(rtt, rtt * 1.5 if not math.isnan(rtt) else NAN, 1.0, loss, p, link_down, down_for)


def down(o, **kw):
    return Observation(NAN, NAN, NAN, 1.0, o, True, kw.get("for_s", 3.4))


def test_zone_and_risk_levels():
    assert zone_of(5.0, 0.0) == "good" and zone_of(49.9, 0.0099) == "good"
    assert zone_of(65.0, 0.02) == "warn" and zone_of(5.0, 0.02) == "warn"
    assert zone_of(90.0, 0.0) == "bad" and zone_of(5.0, 0.03) == "bad"
    assert zone_of(5.0, 0.0, link_down=True) == "bad" and zone_of(NAN, 1.0) == "bad"
    assert (risk_of(0.0), risk_of(0.3999), risk_of(0.4), risk_of(0.69), risk_of(0.7), risk_of(1.0)) == (0, 0, 1, 1, 2, 2)


def test_tier_table_matches_collector():
    """档位表的算式与 pc_collect.parse_load("<n>mbps") 相同：4 / 3 / 2 / 1 Mbps。"""
    for level, mbps in enumerate(TIER_MBPS):
        kb, fps = pc_collect.parse_load("%gmbps" % mbps)
        prm = tier_params(level)
        assert prm["tier"] == level and abs(prm["kb"] - kb) < 1e-5 and abs(prm["fps"] - fps) < 1e-3
        assert mbps == round(pc_collect.wire_mbps(kb, fps), 3) == TIER_MBPS[FLOOR] * (FLOOR - level + 1)
    assert tier_params(FLOOR)["fps"] == 104.167


def test_rule_downgrades_one_tier_per_tick_and_holds_at_floor():
    s = Scheduler("rule")
    d = s.decide(obs())
    assert (d.act_name, d.switched, d.reason, d.params) == ("keep", False, "link_good_hold", {})
    d = s.decide(obs(rtt=96.3, p=0.99))            # rule 不看预测概率
    assert (d.act_name, d.tier, d.switched, d.reason) == ("downscale", 1, True, "rtt_96.3_hold")
    assert d.params["tier"] == 1 and d.params["kb"] == 1.16406 and d.params["fps"] == 312.5
    d = s.decide(obs(loss=0.052))
    assert (d.act_name, d.tier, d.reason) == ("downscale", 2, "loss_0.052_hold")
    d = s.decide(obs(loss=0.052))
    assert (d.act_name, d.tier) == ("downscale", 3)
    d = s.decide(obs(loss=0.10))                   # 已在保底档：保持，reason 仍是触发它的条件
    assert (d.act_name, d.switched, d.reason, d.params) == ("keep", False, "loss_0.100_hold", {})


def test_upgrades_need_good_streak_and_min_dwell():
    for policy in POLICIES:
        s = Scheduler(policy)
        for _ in range(3):                         # 降到 L3，最后一次切换在第 2 个 tick
            s.decide(obs(loss=0.1))
        hist = [s.decide(obs(p=0.10)) for _ in range(20)]      # 之后一直良好且低风险
        ups = [(i + 3, d.tier) for i, d in enumerate(hist) if d.switched]
        # 停留满 5 个 tick、连续良好满 2 个 tick 才升档：之后每 5 个 tick 升一档，直到 L0
        assert ups == [(7, 2), (12, 1), (17, 0)], (policy, ups)
        assert [d.reason for d in hist if d.switched] == ["link_recovered", "link_recovered", "link_good_conf_ok"]
        assert all(d.act_name == "keep" and d.params == {} for d in hist if not d.switched)


def test_lookahead_uses_prediction_with_priority():
    s = Scheduler("lookahead")
    d = s.decide(obs(p=0.57))
    assert (d.act_name, d.tier, d.reason) == ("downscale", 1, "pred_degrade_0.57")
    assert s.decide(obs(rtt=120.0, p=0.91)).reason == "pred_degrade_0.91"      # 两个条件都满足：预测优先
    assert s.decide(obs(rtt=120.0, p=0.20)).reason == "rtt_120.0_hold"         # 没到阈值，仍按实测降档
    d = Scheduler("lookahead", threshold=0.55).decide(obs(p=0.52))             # 阈值可以覆盖
    assert d.act_name == "keep" and d.reason == "link_good_hold"


def test_hysteresis_upgrade_needs_low_risk():
    a, b = Scheduler("lookahead"), Scheduler("hysteresis")
    for s in (a, b):
        for _ in range(3):
            s.decide(obs(loss=0.1))               # 降到 L3
    mid = obs(p=0.45)                             # zone==good，但不算低风险（0.40 ≤ p < 0.50）
    ha = [a.decide(mid) for _ in range(6)]
    hb = [b.decide(mid) for _ in range(6)]
    assert [d.tier for d in ha if d.switched] == [2]            # lookahead：够久就升档
    assert not any(d.switched for d in hb)                      # hysteresis：一直不升档
    assert all(d.reason == "link_good_hold" for d in hb)
    assert not b.decide(obs(p=0.39)).switched                    # 转为低风险：要连续 2 个 tick
    d = b.decide(obs(p=0.39))
    assert d.switched and d.tier == 2


def test_link_down_pauses_and_restarts_at_same_tier():
    s = Scheduler("hysteresis")
    s.decide(obs(loss=0.2)), s.decide(obs(loss=0.2))            # L2
    d = s.decide(down(0.9))
    assert (d.act_name, d.tier, d.switched, d.reason, d.params) == ("skip_upload", None, True, "link_lost_hold", {})
    d = s.decide(down(0.9, for_s=4.4))
    assert d.act_name == "skip_upload" and not d.switched
    d = s.decide(obs(loss=0.5, p=0.9))           # 回包恢复：先按当前档重启（skip_upload 只在断连时用）
    assert (d.act_name, d.tier, d.switched, d.reason) == ("keep", 2, True, "link_recovered")
    assert d.params["tier"] == 2
    d = s.decide(obs(loss=0.5, p=0.9))           # 重启之后的下一拍才继续按条件降档
    assert (d.act_name, d.tier) == ("downscale", 3)


def test_invariants_on_random_walk():
    for policy in POLICIES:
        s, rng = Scheduler(policy), random.Random(7)
        for _ in range(4000):
            rtt = rng.choice([3.0, 20.0, 65.0, 90.0, 200.0, NAN])
            loss = rng.choice([0.0, 0.005, 0.02, 0.05, 0.5, 1.0])
            o = obs(rtt, loss, None if policy == "rule" else rng.random(),
                    link_down=rng.random() < 0.05, down_for=3.2)
            before, d, after = s.state, s.decide(o), s.state
            assert d.switched == (before != after)
            if d.act_name == "downscale":         # 只降一档，不会放大
                assert before is not None and after == before + 1
            elif d.act_name == "skip_upload":     # 只在断连时
                assert o.link_down and after is None
            else:
                assert not o.link_down and after is not None
                if d.switched:                    # 重启（档位不变）或升一档
                    assert before is None or after == before - 1
            if o.link_down:
                assert d.act_name == "skip_upload"


def test_reason_labels_are_registered():
    """所有 act_reason 标签都登记在 docs/02 里，且满足 schema 的字符约束。"""
    doc = (ROOT / "docs" / "02-动作契约.md").read_text(encoding="utf-8-sig")
    literals = ["link_lost_hold", "link_recovered", "link_good_conf_ok", "link_good_hold", "link_warn_hold"]
    for label in literals + ["pred_degrade_<p>", "loss_<r>_hold", "rtt_<v>_hold"]:
        assert "`%s`" % label in doc, "docs/02 没有登记标签 %s" % label
    schema = json.loads((ROOT / "schema" / "timeline.fields.json").read_text(encoding="utf-8-sig"))
    pattern = next(f["pattern"] for f in schema["fields"] if f["name"] == "act_reason")
    families = [re.compile(r"^pred_degrade_\d\.\d{2}$"), re.compile(r"^loss_\d\.\d{3}_hold$"),
                re.compile(r"^rtt_\d+\.\d_hold$")]
    rng, seen = random.Random(3), set()
    scripted = [obs(), obs(p=0.6), obs(loss=0.2, p=0.2), obs(rtt=100.0), down(0.9), obs(p=0.1), obs(rtt=65.0, p=0.1)] \
        + [obs(p=0.1)] * 14                      # 走一遍：保持、预测降档、丢包降档、RTT 降档、断连、重启、warn、两次升档回 L0
    for policy in POLICIES:
        s = Scheduler(policy)
        for o in scripted:
            seen.add(s.decide(o).reason)
        for _ in range(1500):
            rtt = rng.choice([3.0, 65.0, 90.0, 155.3, NAN])
            o = obs(rtt, rng.choice([0.0, 0.042, 0.5, 1.0]), rng.random(),
                    link_down=rng.random() < 0.1, down_for=3.2)
            seen.add(s.decide(o).reason)
    assert seen >= set(literals), set(literals) - seen      # 每个字面标签都被覆盖到
    for label in seen:
        assert re.fullmatch(pattern, label), label
        assert label in literals or any(f.fullmatch(label) for f in families), label


if __name__ == "__main__":
    raise SystemExit(run_tests(globals()))
