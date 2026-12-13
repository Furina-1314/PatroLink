#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""评估调度回合：读 runtime/<run_id>.jsonl 和同名的 .labels.csv / .meta.json，每个策略每条 trace 出一行。

零第三方依赖。指标口径：
    档位停留占比      每个 tick 之前那一秒所处的档（动作从下一秒才生效），L0–L3 与"暂停"各占多少
    平均发送码率      按档位标称值加权（4 / 3 / 2 / 1 Mbps，暂停为 0）
    切换次数/分       降档、升档、暂停分开计；总切换 = exec_switched=1 的 tick 数
    降档提前量        事后标签 0→1 的跳变是恶化起点 onset。onset 之前 5 秒内有降档算"提前命中"，
                      提前量 = onset − 首次降档（正数）；没有的话看 onset 之后 5 秒内有没有降档，
                      有算"滞后"，记负数；都没有、且当时并不在保底档或暂停，算"漏掉"
    静默误降/分       一段连续的 downscale，如果它第一拍之后的那 1 秒并没有恶化（标签为 0），算一次误降。
                      "静默误降"指全程良好的 trace（标签为 1 的 tick 少于 5%）上的这个数
    码流完整率与实收  这一策略名下收到的帧里完整的比例，以及平均实收 Mbps（来自 labels.csv 的逐 tick 帧统计）

用法：
    python scripts/eval_episode.py "runtime/p2_replay_*.jsonl"
    python scripts/eval_episode.py "runtime/p2_replay_*.jsonl" --out analysis/p2_policy_summary.csv
"""
from __future__ import annotations

import argparse
import csv
import glob
import json
import sys
from pathlib import Path

TIER_MBPS = (4.0, 3.0, 2.0, 1.0)
LOOKBACK_S = 5.0            # onset 前后各找这么久
ORDER = ["rule", "lookahead", "hysteresis"]
QUIET_POS_RATE = 0.05       # 标签为 1 的比例低于它算"全程良好"，与 ml/analyze_thresholds.py 一致

COLS = ["policy", "trace", "mode", "threshold", "quiet", "ticks", "duration_s",
        "share_L0", "share_L1", "share_L2", "share_L3", "share_skip", "wire_mbps_mean",
        "down_per_min", "up_per_min", "skip_per_min", "switch_per_min",
        "events", "hit", "late", "missed", "already_low", "lead_median_s", "first_down_median_s",
        "false_down", "false_down_per_min",
        "has_frames", "frame_complete_rate", "recv_mbps_mean", "raw_complete_rate", "raw_mbps_mean"]


def read_run(path: Path) -> dict:
    start, ticks = {}, []
    with path.open(encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            if rec.get("event") == "episode_start":
                start = rec
            elif rec.get("event") == "tick":
                ticks.append(rec)
    meta_path, label_path = path.with_suffix(".meta.json"), path.with_suffix(".labels.csv")
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
    labels = {}
    if label_path.is_file():
        with label_path.open(encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                labels[int(row["tick_id"])] = row
    return {"path": path, "start": start, "ticks": ticks, "meta": meta, "labels": labels}


def median(values):
    s = sorted(values)
    return None if not s else s[len(s) // 2] if len(s) % 2 else (s[len(s) // 2 - 1] + s[len(s) // 2]) / 2.0


def evaluate(run: dict) -> dict:
    ticks, labels = run["ticks"], run["labels"]
    meta = run["meta"]
    n = len(ticks)
    t = [float(x["t_ms"]) / 1000.0 for x in ticks]
    tick_s = float(meta.get("tick_s", 1.0))
    dt = [(t[i] - t[i - 1]) if i else tick_s for i in range(n)]
    duration = sum(dt)
    mins = max(duration / 60.0, 1e-6)

    # 逐 tick 走一遍状态机：state[k] 是第 k 个 tick 做决策之前码流所处的状态（None = 暂停）
    state, cur, paused = [], 0, False
    n_down = n_up = n_skip = n_switch = 0
    for x in ticks:
        state.append(None if paused else cur)
        tier = (x.get("act_params") or {}).get("tier")
        if x["act_name"] == "downscale":
            cur, paused = tier, False
        elif x["act_name"] == "skip_upload":
            paused = True
        elif x["exec_switched"] and tier is not None:
            cur, paused = tier, False
        if x["exec_switched"]:
            n_switch += 1
            n_down += x["act_name"] == "downscale"
            n_skip += x["act_name"] == "skip_upload"
            n_up += x["act_name"] == "keep"
    share = [0.0] * 5
    for k, s in enumerate(state):
        share[4 if s is None else s] += dt[k]
    share = [x / max(duration, 1e-9) for x in share]
    wire = sum(share[i] * (0.0 if i == 4 else TIER_MBPS[i]) for i in range(5))

    # 标签：-1 表示没有（trace 到头，未来窗口不完整）
    lab = [int(labels[x["tick_id"]]["label"]) if x["tick_id"] in labels and labels[x["tick_id"]]["label"] != "" else -1
           for x in ticks]
    known = [v for v in lab if v >= 0]
    pos_rate = (sum(known) / len(known)) if known else 0.0
    look = max(1, int(round(LOOKBACK_S / tick_s)))
    downs = [k for k, x in enumerate(ticks) if x["act_name"] == "downscale"]

    # 恶化事件：标签 0→1 的跳变（开头就是 1 也算一个事件）
    hit, late, missed, already, leads, firsts = 0, 0, 0, 0, [], []
    prev = 0
    for e, v in enumerate(lab):
        if v != 1 or prev == 1:
            prev = v
            continue
        prev = 1
        ahead = [k for k in downs if e - look <= k < e]
        after = [k for k in downs if e <= k <= e + look]
        if ahead:
            hit, lead = hit + 1, t[e] - t[ahead[0]]
            leads.append(lead)
        elif after:
            late, lead = late + 1, -(t[after[0]] - t[e])
        elif state[e] is None or state[e] == 3:
            already, lead = already + 1, None         # 恶化来的时候已经在保底档或暂停，没有档可降
        else:
            missed, lead = missed + 1, None
        if lead is not None:
            firsts.append(lead)
        prev = v

    # 静默误降：一段连续的 downscale，第一拍之后那 1 秒并没有恶化
    false_down = 0
    for k in downs:
        if k == 0 or ticks[k - 1]["act_name"] != "downscale":
            if lab[k] == 0:
                false_down += 1

    def total(col):
        return sum(int(labels[x["tick_id"]][col]) for x in ticks if x["tick_id"] in labels and labels[x["tick_id"]][col] != "")
    frames, frames_ok, nbytes = total("frames_recv"), total("frames_complete"), total("bytes_up")
    raw_n, raw_ok, raw_b = total("raw_frames_recv"), total("raw_frames_complete"), total("raw_bytes_recv")
    has_frames = bool(meta.get("frames") or meta.get("frames_sink_csv"))
    return {
        "policy": run["start"].get("policy") or meta.get("policy"), "trace": meta.get("label") or run["start"].get("route"),
        "mode": meta.get("mode"), "threshold": meta.get("threshold"),
        "quiet": int(known and pos_rate < QUIET_POS_RATE), "ticks": n, "duration_s": round(duration, 1),
        "share_L0": round(share[0], 4), "share_L1": round(share[1], 4), "share_L2": round(share[2], 4),
        "share_L3": round(share[3], 4), "share_skip": round(share[4], 4), "wire_mbps_mean": round(wire, 3),
        "down_per_min": round(n_down / mins, 3), "up_per_min": round(n_up / mins, 3),
        "skip_per_min": round(n_skip / mins, 3), "switch_per_min": round(n_switch / mins, 3),
        "events": hit + late + missed + already, "hit": hit, "late": late, "missed": missed, "already_low": already,
        "lead_median_s": None if not leads else round(median(leads), 2),
        "first_down_median_s": None if not firsts else round(median(firsts), 2),
        "false_down": false_down, "false_down_per_min": round(false_down / mins, 3),
        "has_frames": int(has_frames), "frame_complete_rate": round(frames_ok / frames, 4) if frames else None,
        "recv_mbps_mean": round(nbytes * 8 / 1e6 / max(duration, 1e-9), 3) if has_frames else None,
        "raw_complete_rate": round(raw_ok / raw_n, 4) if raw_n else None,
        "raw_mbps_mean": round(raw_b * 8 / 1e6 / max(duration, 1e-9), 3) if has_frames else None,
        "_leads": leads, "_pos_rate": pos_rate,
    }


def fmt(v, nd=2):
    return "—" if v is None else ("%.*f" % (nd, v))


def print_report(rows: list[dict]) -> None:
    print("每策略每 trace 一行：")
    print("%-12s %-15s %5s %-11s %7s %6s %6s %6s  %-13s %7s %6s %6s %6s" % (
        "策略", "trace", "静默", "L0/L1/L2/L3/暂停", "码率", "降/分", "升/分", "误降/分",
        "事件 提前/滞后/漏", "提前量", "完整率", "实收", "发送"))
    for r in rows:
        print("%-12s %-15s %5s %-11s %7s %6s %6s %6s  %-13s %7s %6s %6s %6s" % (
            r["policy"], r["trace"], "是" if r["quiet"] else "",
            "/".join("%.0f" % (100 * r[k]) for k in ("share_L0", "share_L1", "share_L2", "share_L3", "share_skip")),
            fmt(r["wire_mbps_mean"]), fmt(r["down_per_min"]), fmt(r["up_per_min"]), fmt(r["false_down_per_min"]),
            "%d  %d/%d/%d" % (r["events"], r["hit"], r["late"], r["missed"]), fmt(r["lead_median_s"], 1),
            fmt(None if r["frame_complete_rate"] is None else 100 * r["frame_complete_rate"], 1),
            fmt(r["recv_mbps_mean"]), fmt(r["wire_mbps_mean"])))

    print("\n各策略汇总（trace 之间取平均；提前量是所有提前命中事件合在一起的中位数）：")
    print("%-12s %2s %-14s %8s %-13s %9s %8s %8s %8s" % (
        "策略", "n", "命中/事件", "提前量中位", "静默误降/分", "码率Mbps", "切换/分", "暂停占比", "实收Mbps"))
    for policy in sorted({r["policy"] for r in rows}, key=lambda p: ORDER.index(p) if p in ORDER else 9):
        rs = [r for r in rows if r["policy"] == policy]
        quiet = [r for r in rs if r["quiet"]]
        leads = [x for r in rs for x in r["_leads"]]
        print("%-12s %2d %-14s %8s %-13s %9s %8s %8s %8s" % (
            policy, len(rs), "%d/%d" % (sum(r["hit"] for r in rs), sum(r["events"] for r in rs)),
            fmt(median(leads), 1),
            ("%s / %s" % (fmt(avg(r["false_down_per_min"] for r in quiet)),
                          fmt(max(r["false_down_per_min"] for r in quiet)))) if quiet else "—",
            fmt(avg(r["wire_mbps_mean"] for r in rs)), fmt(avg(r["switch_per_min"] for r in rs)),
            fmt(avg(r["share_skip"] for r in rs), 3),
            fmt(avg(r["recv_mbps_mean"] for r in rs if r["recv_mbps_mean"] is not None))))
    if "replay" in {r["mode"] for r in rows}:
        print("\n注意：回放若使用训练数据，属于样本内结果，")
        print("      会比留一法乐观；回放的码流统计是按档位对实测帧抽帧的估算，不是实测。")
        print("      预测器的留一评估与调度回放口径不同，请查同一候选包的 threshold_sweep.csv。")


def avg(values):
    values = list(values)
    return sum(values) / len(values) if values else None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="评估调度回合：每策略每 trace 一行")
    ap.add_argument("paths", nargs="+", help="runtime/<run_id>.jsonl，可以给通配符")
    ap.add_argument("--out", default="", help="把汇总表写成 CSV")
    args = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    files = []
    for pattern in args.paths:
        files.extend(sorted(glob.glob(pattern)) if any(c in pattern for c in "*?[") else [pattern])
    files = [Path(f) for f in files if Path(f).is_file()]
    if not files:
        print("未找到回合日志：", args.paths)
        return 1

    rows = []
    for path in files:
        try:
            run = read_run(path)
            if run["meta"].get("mode") == "online" and not run["meta"].get("executes"):
                print("跳过未执行策略（共享接收统计）：", path)
                continue
            row = evaluate(run)
        except (KeyError, ValueError) as exc:
            print("跳过 %s：%s" % (path, exc))
            continue
        rows.append(row)
    if not rows:
        return 1
    rows.sort(key=lambda r: (str(r["trace"]), ORDER.index(r["policy"]) if r["policy"] in ORDER else 9))
    print_report(rows)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=COLS)
            w.writeheader()
            w.writerows({k: r[k] for k in COLS} for r in rows)
        print("\n已保存：%s（%d 行）" % (out, len(rows)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
