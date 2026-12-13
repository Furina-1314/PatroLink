"""Aggregate validated physical runs. Each policy has its own exposure."""
import numpy as np
import pandas as pd

from check_field import checked
from eval_episode import evaluate
from plot_field import online


def ratio(a, b):
    return a / b if b else None


def recovery(labels, frames, end):
    """Pair each pause with its own resume and first new complete frame."""
    attempts = []
    paused = False
    for y in labels:
        t = int(y["t_ms"])
        if y["target_tier"] == "pause":
            if not paused:
                attempts.append(dict(pause_ms=t, resume_ms=None, delay_s=None))
            paused = True
        elif paused:
            attempts[-1]["resume_ms"] = t
            paused = False
    for i, a in enumerate(attempts):
        t = a["resume_ms"]
        if t is None:
            continue
        stop = attempts[i+1]["pause_ms"] if i+1 < len(attempts) else end
        finish = min((start + span for start, span in frames if t <= start and start + span < stop),
                     default=None)
        if finish is not None:
            a["delay_s"] = (finish - t) / 1000
    return attempts


def summarize(r):
    d = evaluate(r)
    leads = d.pop("_leads")
    d.pop("_pos_rate")
    for key in ("raw_complete_rate", "raw_mbps_mean", "has_frames"):
        del d[key]
    m = r["meta"]
    start = r["start"]["t_ms"]
    seconds = m["duration_s"]
    end = start + seconds * 1000
    frames = [f for f in r["frames"] if start <= int(f["first_wall_ms"]) < end]
    complete = [(int(f["first_wall_ms"]), float(f["span_ms"])) for f in frames if f["complete"] == "1"]
    probes = [p for p in r["probes"] if start <= int(p["wall_ms"]) < end]
    rtt = [float(p["rtt_ms"]) for p in probes if p["lost"] == "0"]
    labels = list(r["labels"].values())
    statuses = [y["cmd_status"] for y in labels if y["cmd_status"] != "idle"]
    attempts = recovery(labels, complete, end)
    d.update(id=r["id"], scene=r["scene"], repeat=r["repeat"], source=str(r["path"]),
             board=m["board"], sha256=r["signature"][0], candidate_threshold=r["signature"][1],
             decision_s=d.pop("duration_s"), seconds=seconds,
             frames=len(frames), complete=len(complete), frame_complete_rate=ratio(len(complete), len(frames)),
             recv_mbps_mean=sum(int(f["bytes_recv"]) for f in frames)*8/1e6/seconds,
             probes=len(probes), lost=len(probes)-len(rtt),
             p95_ms=float(np.percentile(rtt, 95)) if rtt else None,
             commands=len(statuses), ack=statuses.count("ack"), cmd_success=ratio(statuses.count("ack"), len(statuses)),
             hit_rate=ratio(d["hit"], d["events"]), pauses=len(attempts),
             recovered=sum(a["delay_s"] is not None for a in attempts))
    return d, leads, attempts


def aggregate(group):
    df = pd.DataFrame([row for row, _, _ in group])
    quiet = df[df.quiet == 1]
    leads = [v for _, values, _ in group for v in values]
    delays = [a["delay_s"] for _, _, attempts in group for a in attempts if a["delay_s"] is not None]
    sums = {k: int(df[k].sum()) for k in ("events", "hit", "commands", "ack", "frames", "complete",
                                          "pauses", "recovered", "lost", "probes")}
    means = {k: df[k].dropna().mean() for k in ("recv_mbps_mean", "switch_per_min", "share_L3", "share_skip")}
    return dict(**sums, **means, n=len(df), quiet_n=len(quiet), rtt_n=df.p95_ms.count(),
                mean_run_p95_ms=df.p95_ms.dropna().mean(),
                hit_rate=ratio(sums["hit"], sums["events"]),
                cmd_success=ratio(sums["ack"], sums["commands"]),
                frame_complete_rate=ratio(sums["complete"], sums["frames"]),
                quiet_false_down_per_min=ratio(60*quiet.false_down.sum(), quiet.decision_s.sum()),
                lead_median_s=np.median(leads) if leads else None,
                recovery_median_s=np.median(delays) if delays else None)


def report(runs, out):
    results = [summarize(r) for r in runs]
    groups, events = {}, []
    for item in results:
        d, _, attempts = item
        events.extend(dict(id=d["id"], **a) for a in attempts)
        for scene in (d["scene"], "ALL"):
            groups.setdefault((scene, d["policy"]), []).append(item)
    summary = pd.DataFrame([dict(scene=s, policy=p, **aggregate(g)) for (s, p), g in groups.items()])
    df = pd.DataFrame([x[0] for x in results])
    details = pd.DataFrame(events, columns=["id", "pause_ms", "resume_ms", "delay_s"])
    out.mkdir(parents=True, exist_ok=False)
    for name, table in (("runs", df), ("summary", summary), ("recovery", details)):
        table.to_csv(out / (name + ".csv"), index=False, encoding="utf-8-sig")
    online(runs, df, details, out)
    print(out.resolve())


if __name__ == "__main__":
    args, runs = checked(True)
    report(runs, args.out)
