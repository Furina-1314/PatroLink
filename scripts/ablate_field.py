"""Offline leave-one-trace-out scheduling study. No board or deployed model required."""
import argparse
import csv
import json
from pathlib import Path
import sys

import numpy as np
import sklearn
from threadpoolctl import threadpool_limits

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runtime"))
sys.path.insert(0, str(ROOT))
from episode import link_state
from features import FEATURES, ProbeTrace, future_label, rows_for, window_features
from policies import Decision, Observation, Scheduler
from ml.build_dataset import compute_rows
from ml.train_predictor import fit_model, impute, make_models
from eval_episode import evaluate

THRESHOLD = .45
VARIANTS = ("fixed", "fixed_pause", "rule", "lookahead", "hysteresis", "no_dwell", "no_rssi")


class FixedPause(Scheduler):
    """Keep L0 with only the existing link-loss pause and resume logic."""
    def trigger(self, obs):
        return None


def training_rows(trace):
    data = dict(name=trace.name, t=trace.t, rtt=trace.rtt, rssi=trace.rssi, lost=trace.lost)
    rows = compute_rows(data, 2., 1., .2, 80., .03)
    if not rows:
        raise ValueError(f"Trace too short: {trace.name}")
    return np.array([[r[k] for k in FEATURES] for r in rows]), np.array([r["label"] for r in rows])


def fold(data, held):
    train = [v for name, v in data.items() if name != held]
    return np.vstack([x for x, y in train]), np.concatenate([y for x, y in train])


def predict(train, target, remove_rssi=False):
    x, y = train
    if remove_rssi:
        keep = [i for i, k in enumerate(FEATURES) if not k.startswith("rssi_")]
        x, target = x[:, keep], target[:, keep]
    x, target, _ = impute(x, target)
    return fit_model("hgb", make_models(0)["hgb"], x, y, target)


def grid(trace):
    w, h = rows_for(2., trace.dt), rows_for(1., trace.dt)
    for i in range(w-1, len(trace), h):
        past = slice(i-w+1, i+1)
        x = window_features(trace.rtt[past], trace.rssi[past], trace.lost[past])
        t = round(float(trace.settle_ms[i]))
        down, gap = link_state(trace.reply_ms, trace.wall_ms[0], i, t, 3000., int(3/trace.dt)+10)
        label = future_label(trace.rtt, trace.lost, i, h, 80., .03)
        yield t, x, down, gap, "" if label is None else str(label[0])


def replay(name, variant, samples, probabilities):
    policy = variant if variant in ("rule", "lookahead") else "hysteresis"
    scheduler = (FixedPause("rule") if variant == "fixed_pause" else
                 Scheduler(policy, THRESHOLD, min_dwell_ticks=0 if variant == "no_dwell" else 5))
    ticks, labels = [], {}
    for j, (t, x, down, gap, label) in enumerate(samples):
        p = None if probabilities is None else float(probabilities[j])
        obs = Observation(x[0], x[1], x[2], x[6], p, down, gap)
        d = Decision("keep", 0, False, "fixed", "L0") if variant == "fixed" else scheduler.decide(obs)
        ticks.append(dict(t_ms=t, tick_id=j, act_name=d.act_name,
                          act_params=d.params, exec_switched=d.switched))
        labels[j] = dict(label=label, frames_recv="", frames_complete="", bytes_up="",
                         raw_frames_recv="", raw_frames_complete="", raw_bytes_recv="")
    meta = dict(mode="replay", label=name, tick_s=1., policy=variant,
                threshold=None if probabilities is None else THRESHOLD)
    row = evaluate(dict(start={}, meta=meta, ticks=ticks, labels=labels))
    return {k: v for k, v in row.items() if not k.startswith("_") and
            k not in ("has_frames", "frame_complete_rate", "recv_mbps_mean", "raw_complete_rate", "raw_mbps_mean")}


def summary(rows):
    for variant in VARIANTS:
        group = [r for r in rows if r["policy"] == variant]
        quiet = [r["false_down_per_min"] for r in group if r["quiet"]]
        totals = {k: sum(r[k] for r in group) for k in ("hit", "events", "late", "missed", "already_low")}
        means = {k: round(float(np.mean([r[k] for r in group])), 4)
                 for k in ("wire_mbps_mean", "switch_per_min", "share_L3", "share_skip")}
        yield dict(policy=variant, traces=len(group), **totals, quiet_n=len(quiet),
                   quiet_false_down_per_min=round(float(np.mean(quiet)), 4) if quiet else None, **means)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--archive", type=Path, default=ROOT/"analysis/field_1213/metrics.json")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    names = [f["fold"] for f in json.loads(args.archive.read_text(encoding="utf-8"))["folds"]]
    if len(set(names)) != len(names) or len(names) < 2:
        ap.error("Need distinct trace names for at least two folds")
    traces = [ProbeTrace(ROOT/"data"/name) for name in names]
    data = {tr.name: training_rows(tr) for tr in traces}
    rows = []
    with threadpool_limits(limits=1):
        for tr in traces:
            samples = list(grid(tr))
            target = np.stack([s[1] for s in samples])
            train = fold(data, tr.name)
            full, reduced = predict(train, target), predict(train, target, True)
            for v in VARIANTS:
                p = None if v in ("fixed", "fixed_pause", "rule") else reduced if v == "no_rssi" else full
                rows.append(replay(tr.name, v, samples, p))
            print(tr.name, len(samples), flush=True)
    args.out.mkdir(parents=True, exist_ok=True)
    for filename, table in (("per_trace.csv", rows), ("summary.csv", list(summary(rows)))):
        with (args.out/filename).open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(table[0]), lineterminator="\n")
            writer.writeheader()
            writer.writerows(table)
    print("Python", sys.version.split()[0], "NumPy", np.__version__, "sklearn", sklearn.__version__)


if __name__ == "__main__":
    main()
