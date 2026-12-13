"""Plot offline leave-one-trace-out results separately from online trials."""
import argparse
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

COLORS = dict(rule="#566783", lookahead="#ce6129", hysteresis="#008577")


def save(fig, path):
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


def offline(src, out):
    folds = json.loads((src / "metrics.json").read_text(encoding="utf-8"))["folds"]
    table = pd.read_csv(src / "threshold_sweep.csv")
    out.mkdir(parents=True, exist_ok=True)
    fig, ax = plt.subplots(figsize=(9, 5))
    for k, name in enumerate(("rule", "logreg", "hgb")):
        values = [(f["baselines"] if k == 0 else f)[name]["auc"] for f in folds]
        ax.scatter(values, np.arange(len(folds)) + (k-1)*.18, label=name, color=list(COLORS.values())[k])
    ax.set_yticks(range(len(folds)), [f["fold"][6:].rsplit("_", 2)[0] for f in folds])
    ax.axvline(.5, ls=":", color="gray")
    ax.set(title="Offline | leave-one-trace-out ROC AUC", xlabel="AUC (undefined folds omitted)", xlim=(0, 1.03))
    ax.legend(loc="upper left")
    save(fig, out / "auc.png")
    fig, ax = plt.subplots(figsize=(8, 4))
    for name, g in table.groupby("model"):
        x, y = g.quiet_alarms_mean_per_min, g.lead_median_s
        ax.plot(x, y, ".-", label=name)
        for i in range(0, len(g), 4):
            ax.annotate(f"{g.threshold.iloc[i]:g}", (x.iloc[i], y.iloc[i]), xytext=(3, 5), textcoords="offset points")
    ax.axvline(.5, color="gray", ls=":", label="0.5 alarms/min")
    ax.set(xlabel="Quiet false alarms / min (mean)", ylabel="Median lead on hits (s)",
           title="Offline | threshold sweep", xscale="log")
    ax.margins(x=.1, y=.25)
    ax.legend()
    save(fig, out / "lead.png")


def online(runs, df, details, out):
    fig, axes = plt.subplots(1, 2, figsize=(11, 4))
    for policy, g in df.groupby("policy"):
        axes[0].scatter(g.recv_mbps_mean, g.frame_complete_rate, color=COLORS[policy], label=policy)
    axes[0].set(xlabel="Received Mbps", ylabel="Complete / observed frames", title="Individual trials")
    axes[0].legend()
    df.groupby(["scene", "policy"]).switch_per_min.mean().unstack().plot.bar(ax=axes[1], color=COLORS, rot=0)
    axes[1].set(ylabel="Mean decisions switching / min", xlabel="", title="Switching by scene")
    save(fig, out / "delivery.png")
    for (rep, scene), g in df.groupby(["repeat", "scene"]):
        fig, ax = plt.subplots(figsize=(9, 3))
        for r in runs:
            if r["id"] not in g.id.values:
                continue
            policy = r["meta"]["policy"]
            t0 = r["start"]["t_ms"]
            points = [(0, 0)] + [((int(y["t_ms"])-t0)/1000, 4 if y["target_tier"] == "pause"
                                  else int(y["target_tier"])) for y in r["labels"].values()]
            points.append((r["meta"]["duration_s"], points[-1][1]))
            ax.step(*zip(*points), where="post", label=policy, color=COLORS[policy],
                    ls=["-", "--", ":"][list(COLORS).index(policy)])
        ax.set_yticks(range(5), ["L0", "L1", "L2", "L3", "Pause"])
        ax.set(title=f"{scene} / repeat {rep} | target tiers in separate trials", xlabel="Trial time (s)")
        ax.legend(loc="upper left", bbox_to_anchor=(1, 1))
        save(fig, out / f"r{rep}_{scene}.png")
    fig, ax = plt.subplots(figsize=(9, 3))
    if details.empty:
        ax.text(.5, .5, "No pause observed", ha="center", transform=ax.transAxes)
    else:
        for i, row in details.iterrows():
            if pd.isna(row.delay_s):
                ax.text(i, 0, "N/A", ha="center")
            else:
                ax.scatter(i, row.delay_s, color="#008577")
        ax.set_xticks(range(len(details)), details.id.astype(str))
    ax.set(title="Resume decision to first new complete frame", xlabel="Trial ID per pause", ylabel="Delay (s)")
    save(fig, out / "recovery.png")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("archive", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    offline(args.archive, args.out)
