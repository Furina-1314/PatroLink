#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""离线数据分析：分场景指标 + 判定阈值扫描（不依赖板子）。

输入：data/ 顶层 probe_*.csv（12 条实测 trace）与 models/model.joblib（当前部署阈值）。
输出（默认 analysis/）：
    scenario_metrics.csv   每条 trace 的时长、正例率、RTT、模型 AUC / 误报率
    threshold_sweep.csv    阈值 0.05–0.95 下的召回、误报/分钟、提前量
    threshold_sweep.png    "误报率—召回"与"阈值—提前量"曲线
    README.md              自动生成的报告（表格 + 推荐工作点）

方法：留一 trace（LOTO）重新训练 logreg / hgb，得到每条被留出 trace 的样本外概率，
再在样本外概率上扫描阈值——不在测试集上调参，结论可直接用于调度器选型。

用法：
    python ml/analyze_thresholds.py --data data --out analysis --seed 0
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

import build_dataset as bd                    # noqa: E402
import train_predictor as tp                  # noqa: E402

SCENARIO = [
    ("A_1", "干净 1 m"), ("good_desk_2", "干净 1 m"), ("good_desk", "干净 1 m"),
    ("good_3m_open", "干净 3 m"), ("good_corner", "干净远角"),
    ("far_corridor", "干净弱信号"), ("person_3m", "人员走动"),
    ("wall_5m_2", "隔墙 5 m"), ("wall_5m", "隔墙 5 m"),
    ("inject_delay", "注入时延"), ("inject_loss", "注入丢包"),
    ("outage_far", "断连恢复"),
]


def scenario_of(name: str) -> str:
    for key, label in SCENARIO:
        if key in name:
            return label
    return "其他"


def load_all(data_dir: Path):
    traces = {}
    for path in sorted(data_dir.glob("probe_*.csv")):
        t = bd.load_trace(path)
        rows = bd.compute_rows(t, 2.0, 1.0, 0.2, 80.0, 0.03)
        if len(rows) < 30:
            continue
        traces[path.name] = {
            "t": np.array([r["t_s"] for r in rows]),
            "X": np.array([[r[f] for f in bd.FEATURES] for r in rows], dtype=float),
            "y": np.array([r["label"] for r in rows], dtype=int),
            "dur_s": float(t["t"][-1] - t["t"][0]),
        }
    return traces


def loto_probs(traces, seed: int):
    """留一 trace 训练，返回每条 trace 的样本外概率（logreg / hgb）。"""
    names = sorted(traces)
    out = {n: {} for n in names}
    for name in names:
        tr = [n for n in names if n != name]
        Xtr = np.vstack([traces[n]["X"] for n in tr])
        ytr = np.concatenate([traces[n]["y"] for n in tr])
        Xte = traces[name]["X"]
        Xtr_i, Xte_i, _ = tp.impute(Xtr, Xte)
        for mname in ("logreg", "hgb"):
            model = tp.make_models(seed)[mname]
            out[name][mname] = tp.fit_model(mname, model, Xtr_i, ytr, Xte_i)
        out[name]["rule"] = tp.baseline_scores(Xte_i, 80.0, 0.03)[1]
        print(f"  fold {name}: n={len(ytr)} pos={ytr.mean():.1%}")
    return out


def quiet_alarms(t, y, p, th):
    """静默 trace 的误报：预测 1 且当样本标签为 0 的连续段起点数。"""
    n = 0
    prev = 0
    for i in range(len(y)):
        hat = int(p[i] >= th)
        if hat and not prev and y[i] == 0:
            n += 1
        prev = hat
    dur_min = max(1e-6, (t[-1] - t[0]) / 60.0)
    return n, n / dur_min


def episode_stats(t, y, p, th, lookback_s=5.0):
    """标签 0→1 的事件数、被提前命中的事件数、提前量列表。"""
    total = 0
    leads = []
    prev = 0
    for i in range(len(y)):
        if y[i] == 1 and prev == 0:
            total += 1
            onset = t[i]
            first = None
            j = i - 1
            while j >= 0 and t[j] >= onset - lookback_s:
                if p[j] >= th:
                    first = t[j]
                j -= 1
            if first is not None:
                leads.append(onset - first)
        prev = y[i]
    return total, leads


def sweep(traces, probs, model: str, thresholds):
    rows = []
    for th in thresholds:
        tp_all = fp_all = fn_all = 0
        quiet_rates, lead_all = [], []
        total_events = hit_events = 0
        for name, d in traces.items():
            p = probs[name][model]
            y = d["y"]
            hat = (p >= th).astype(int)
            tp_all += int(((hat == 1) & (y == 1)).sum())
            fp_all += int(((hat == 1) & (y == 0)).sum())
            fn_all += int(((hat == 0) & (y == 1)).sum())
            if y.mean() < 0.05:
                _, rate = quiet_alarms(d["t"], y, p, th)
                quiet_rates.append(rate)
            else:
                n_ev, leads = episode_stats(d["t"], y, p, th)
                total_events += n_ev
                hit_events += len(leads)
                lead_all.extend(leads)
        recall = tp_all / max(1, tp_all + fn_all)
        precision = tp_all / max(1, tp_all + fp_all)
        f1 = 2 * precision * recall / max(1e-9, precision + recall)
        rows.append({
            "model": model,
            "threshold": round(float(th), 3),
            "recall": round(recall, 4),
            "precision": round(precision, 4),
            "f1": round(f1, 4),
            "quiet_alarms_mean_per_min": round(float(np.mean(quiet_rates)), 3) if quiet_rates else None,
            "quiet_alarms_max_per_min": round(float(np.max(quiet_rates)), 3) if quiet_rates else None,
            "lead_median_s": round(float(np.median(lead_all)), 2) if lead_all else None,
            "lead_p90_s": round(float(np.percentile(lead_all, 90)), 2) if lead_all else None,
            "events_hit": hit_events,
            "events_total": total_events,
        })
    return rows


def recommend(rows, max_rate: float):
    ok = [r for r in rows if (r["quiet_alarms_mean_per_min"] or 0) <= max_rate
          and r["quiet_alarms_max_per_min"] is not None]
    return max(ok, key=lambda r: (r["recall"], r["precision"], -abs(r["threshold"] - 0.5))) if ok else None


def write_report(out: Path, traces, probs, sweep_rows, shipped_th: float):
    import csv as _csv
    with (out / "scenario_metrics.csv").open("w", encoding="utf-8", newline="") as f:
        w = _csv.writer(f)
        w.writerow(["trace", "scenario", "duration_s", "samples", "pos_rate",
                    "rtt_med_ms", "rtt_p95_ms", "loss_rate",
                    "hgb_auc", "hgb_quiet_alarms_per_min"])
        for name, d in traces.items():
            X = d["X"]
            idx = {k: i for i, k in enumerate(bd.FEATURES)}
            rtt = X[:, idx["rtt_med"]]
            p95 = X[:, idx["rtt_p95"]]
            loss = X[:, idx["loss_rate"]]
            auc = None
            if len(np.unique(d["y"])) > 1:
                from sklearn.metrics import roc_auc_score
                auc = round(float(roc_auc_score(d["y"], probs[name]["hgb"])), 4)
            alarms = None
            if d["y"].mean() < 0.05:
                _, rate = quiet_alarms(d["t"], d["y"], probs[name]["hgb"], shipped_th)
                alarms = round(rate, 2)
            w.writerow([name, scenario_of(name), round(d["dur_s"], 1), len(d["y"]),
                        round(float(d["y"].mean()), 4),
                        round(float(np.nanmedian(rtt)), 2), round(float(np.nanpercentile(p95, 95)), 2),
                        round(float(np.nanmean(loss)), 4), auc, alarms])

    with (out / "threshold_sweep.csv").open("w", encoding="utf-8", newline="") as f:
        w = _csv.DictWriter(f, fieldnames=list(sweep_rows[0].keys()))
        w.writeheader()
        w.writerows(sweep_rows)

    lines = ["# 数据分析报告（分场景指标与阈值扫描）", "",
             "由 `ml/analyze_thresholds.py` 生成，数据为 `data/` 顶层 12 条实测 trace，",
             "概率为留一 trace（LOTO）样本外结果，阈值扫在样本外概率上进行。", "",
             "## 1. 分场景指标", "",
             "| trace | 场景 | 时长 s | 样本 | 正例率 | RTT 中位 | RTT P95 | 丢包 | hgb AUC | 静默误报/分 |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for name, d in traces.items():
        X = d["X"]
        idx = {k: i for i, k in enumerate(bd.FEATURES)}
        auc = "—"
        if len(np.unique(d["y"])) > 1:
            from sklearn.metrics import roc_auc_score
            auc = f"{roc_auc_score(d['y'], probs[name]['hgb']):.3f}"
        alarms = "—"
        if d["y"].mean() < 0.05:
            _, rate = quiet_alarms(d["t"], d["y"], probs[name]["hgb"], shipped_th)
            alarms = f"{rate:.2f}"
        lines.append("| {} | {} | {:.0f} | {} | {:.1%} | {:.2f} | {:.1f} | {:.2%} | {} | {} |".format(
            name, scenario_of(name), d["dur_s"], len(d["y"]), d["y"].mean(),
            float(np.nanmedian(X[:, idx["rtt_med"]])),
            float(np.nanpercentile(X[:, idx["rtt_p95"]], 95)),
            float(np.nanmean(X[:, idx["loss_rate"]])), auc, alarms))

    lines += ["", "## 2. 阈值扫描（hgb）", "",
              "| 阈值 | 召回 | 精确率 | F1 | 静默误报均值/分 | 静默误报最大/分 | 提前量中位 s | 事件命中 |",
              "|---|---|---|---|---|---|---|---|"]
    for r in sweep_rows:
        if abs(r["threshold"] * 20 - round(r["threshold"] * 20)) > 1e-6:
            continue
        if int(round(r["threshold"] * 20)) % 2:
            continue
        lines.append("| {:.2f} | {:.3f} | {:.3f} | {:.3f} | {} | {} | {} | {}/{} |".format(
            r["threshold"], r["recall"], r["precision"], r["f1"],
            r["quiet_alarms_mean_per_min"], r["quiet_alarms_max_per_min"],
            r["lead_median_s"], r["events_hit"], r["events_total"]))

    lines += ["", "## 3. 推荐工作点", ""]
    for target in (0.3, 0.5, 1.0):
        best = recommend(sweep_rows, target)
        if best is None:
            lines.append(f"- 误报 ≤{target} 次/分：无可行阈值")
        else:
            lines.append(
                f"- 误报 ≤{target} 次/分：阈值 **{best['threshold']:.2f}**，召回 {best['recall']:.3f}，"
                f"F1 {best['f1']:.3f}，提前量中位 {best['lead_median_s']} s，"
                f"事件命中 {best['events_hit']}/{best['events_total']}")
    lines += ["", f"> 当前部署模型阈值 {shipped_th:.3f} 来自训练集 5 折 OOF 的 F1 最优点，",
              "> 是否适合调度场景由上表权衡决定。", "",
              "## 4. 用途", "",
              "- 调度器（P2）的模型与阈值依据：按第 3 节的静默误报预算选择阈值；",
              "- 对照实验（P4）的消融基线：把阈值与模型当作两个可调维度；",
              "- 答辩证据（P6）：`docs/04-预测器.md` 第 10 节与 `docs/06-答辩要点.md` 证据清单引用本表。",
              ""]
    (out / "README.md").write_text("\n".join(lines), encoding="utf-8", newline="\n")


def plot(out: Path, sweep_rows, shipped_th: float):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, axes = plt.subplots(1, 2, figsize=(11, 4.2))
    ax = axes[0]
    xs = [r["quiet_alarms_mean_per_min"] for r in sweep_rows]
    ys = [r["recall"] for r in sweep_rows]
    ax.plot(xs, ys, "o-", ms=3, label="hgb (LOTO)")
    for r in sweep_rows:
        if abs(r["threshold"] - shipped_th) < 0.03:
            ax.scatter([r["quiet_alarms_mean_per_min"]], [r["recall"]], s=80,
                       facecolors="none", edgecolors="red", zorder=5,
                       label=f"shipped threshold {shipped_th:.3f}")
    ax.set_xlabel("False alarms on quiet traces (per minute, mean)")
    ax.set_ylabel("Recall")
    ax.set_title("False alarms vs recall")
    ax.grid(alpha=0.3)
    ax.legend(fontsize=8)

    ax = axes[1]
    ths = [r["threshold"] for r in sweep_rows]
    ax.plot(ths, [r["lead_median_s"] for r in sweep_rows], "o-", ms=3)
    ax.axvline(shipped_th, color="red", ls="--", lw=1, label=f"shipped threshold {shipped_th:.2f}")
    ax.set_xlabel("Decision threshold")
    ax.set_ylabel("Lead time median (s)")
    ax.set_title("Threshold vs lead time")
    ax.grid(alpha=0.3)
    ax.legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(out / "threshold_sweep.png", dpi=150)
    plt.close(fig)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="分场景指标 + 阈值扫描（离线，不依赖板子）")
    ap.add_argument("--model", type=Path, default=ROOT / "models" / "model.joblib")
    ap.add_argument("--data", default="data")
    ap.add_argument("--out", default="analysis")
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args(argv)

    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    data_dir = Path(args.data)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    traces = load_all(data_dir)
    if not traces:
        sys.exit(f"没有找到 {data_dir}/probe_*.csv")
    print(f"载入 {len(traces)} 条 trace，共 {sum(len(d['y']) for d in traces.values())} 样本")

    probs = loto_probs(traces, args.seed)

    shipped_th = 0.339
    bundle_path = args.model
    if bundle_path.exists():
        try:
            import joblib
            shipped_th = float(joblib.load(bundle_path)["threshold"])
        except Exception:
            pass

    thresholds = np.round(np.arange(0.05, 0.96, 0.05), 2)
    rows = sweep(traces, probs, "hgb", thresholds) + sweep(traces, probs, "logreg", thresholds)
    write_report(out, traces, probs, [r for r in rows if r["model"] == "hgb"], shipped_th)
    plot(out, [r for r in rows if r["model"] == "hgb"], shipped_th)

    print(f"\n输出：{out}/README.md、scenario_metrics.csv、threshold_sweep.csv、threshold_sweep.png")
    best = recommend([r for r in rows if r["model"] == "hgb"], 0.5)
    if best:
        print(f"推荐（误报≤0.5/分）：阈值 {best['threshold']:.2f}，召回 {best['recall']:.3f}，"
              f"提前量中位 {best['lead_median_s']} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
