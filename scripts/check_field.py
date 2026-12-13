"""Audit one or more field.py run directories against the experiment plan."""
import argparse
import csv
import json
import math
from pathlib import Path
import re
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from runtime.features import future_label

from field import plan
import field_freeze
from eval_episode import read_run
from validate_log import DEFAULT_SCHEMA, load_schema, validate_file


def rows(path, required):
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        require(set(required.split()) <= set(reader.fieldnames or []), f"{path.name} 列缺失")
        return list(reader)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def inspect(folder, i, spec, seconds, cfg):
    rep, scene, policy = spec
    label = f"r{rep}_{scene}_{i:02}"
    path = folder / label / f"{label}_{policy}.jsonl"
    run = read_run(path)
    m, ticks = run["meta"], run["ticks"]
    require(m and m["interrupted"] is False, "缺少元数据或中断")
    require(m["executes"] is True and m["mode"] == "online" and m["label"] == label
            and m["run_id"] == path.stem and m["policy"] == policy, "执行身份不符")
    require(m["duration_s"] == seconds and m["tick_s"] == 1, "时长或采样周期不符")
    sha, threshold = cfg["sha256"], cfg["threshold"]
    require(re.fullmatch("[a-f0-9]{64}", sha) and 0 < threshold < 1
            and float(cfg["selection"]["threshold"]) == threshold
            and m["threshold"] == (None if policy == "rule" else threshold), "候选配置不符")
    version = m["model_hash"].split(":")[-1]
    require(version == "f" + sha[:7] or re.fullmatch("[a-f0-9]{7}|[a-f0-9]{40}", version), "模型标识不符")
    issues, _ = validate_file(path, load_schema(DEFAULT_SCHEMA), True)
    require(not issues, str(issues[:1]))
    records = [json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    require([r["event"] for r in records] == ["episode_start"] + ["tick"] * len(ticks) + ["episode_end"]
            and all(r["run_id"] == path.stem for r in records)
            and run["start"]["policy"] == policy, "时间线不完整")
    labels = rows(path.with_suffix(".labels.csv"), "tick_id t_ms label cmd_status target_tier")
    require(len(labels) == len(ticks) == m["ticks"] >= seconds - 2, "tick 数量异常")
    for j, (x, y) in enumerate(zip(ticks, labels)):
        require(x["tick_id"] == int(y["tick_id"]) == j and x["t_ms"] == int(y["t_ms"])
                and y["cmd_status"] in ("idle", "ack", "timeout", "rejected")
                and y["target_tier"] in ("0", "1", "2", "3", "pause")
                and y["label"] in ("0", "1", ""), f"第 {j} 拍无效")
    probes = rows(path.parent / f"{label}.probe.csv", "seq wall_ms lost rtt_ms")
    frames = rows(path.parent / f"{label}.frames_sink.csv", "first_wall_ms complete bytes_recv span_ms frame_id")
    require(len(probes) > int(labels[-1]["probe_idx"]) and any(y["label"] for y in labels)
            and len({p["seq"] for p in probes}) == len(probes), "探测缺失、重复或标签全空")
    for p in probes:
        int(p["wall_ms"])
        require(p["lost"] == "1" or (p["lost"] == "0" and math.isfinite(float(p["rtt_ms"]))
                                    and float(p["rtt_ms"]) >= 0), "探测值无效")
    t0 = run["start"]["t_ms"]
    require(abs(int(probes[0]["wall_ms"]) - t0) < 1000
            and int(probes[-1]["wall_ms"]) >= t0 + (seconds - 1)*1000, "采样时间不符")
    rtt = np.array([float(p["rtt_ms"] or "nan") for p in probes])
    lost = np.array([int(p["lost"]) for p in probes])
    for j, y in enumerate(labels):
        idx = m["window_rows"] - 1 + j*m["rows_per_tick"]
        expected = future_label(rtt, lost, idx, m["horizon_rows"], m["rtt_thresh"], m["loss_thresh"])
        require(int(y["probe_idx"]) == idx and y["label"] == ("" if expected is None else str(expected[0]))
                and ticks[j]["pred_model_hash"] == m["model_hash"], f"第 {j} 拍标签或模型不符")
    statuses = [y["cmd_status"] for y in labels]
    require(statuses.count("ack") == m["cmds_ok"]
            and statuses.count("timeout") + statuses.count("rejected") == m["cmds_failed"], "命令计数不符")
    for key in ("frames_recv", "frames_complete", "bytes_up"):
        require(sum(int(y[key]) for y in labels) == m[key], f"{key} 汇总不符")
    for f in frames:
        require(0 <= float(f["span_ms"]) < math.inf, "帧跨度异常")
        int(f["first_wall_ms"])
        require(f["complete"] in ("0", "1") and int(f["bytes_recv"]) >= 0, "收帧值无效")
    require(len({f["frame_id"] for f in frames}) == len(frames) >= m["frames_recv"], "收帧文件重复或截断")
    signature = (sha, threshold, *(m[k] for k in ("board", "model_hash", "min_dwell_s",
                 "link_down_after_s", "window_rows", "horizon_rows", "rows_per_tick",
                 "rtt_thresh", "loss_thresh")))
    return dict(run, probes=probes, frames=frames, signature=signature, id=i, scene=scene, repeat=rep)


def collect(args):
    specs = dict(enumerate(plan(), 1))
    accepted = {}
    freeze = field_freeze.profile() if getattr(args, "frozen", False) else None
    for folder in args.sessions:
        cfg = json.loads((folder / "candidate.json").read_text(encoding="utf-8-sig"))
        if freeze:
            require(json.loads((folder / "freeze.json").read_text(encoding="utf-8")) == freeze, "冻结记录不符")
            field_freeze.verify(cfg, args.seconds, freeze)
        for row in rows(folder / "plan.csv", "id repeat scene policy seconds"):
            i = int(row["id"])
            if not args.start <= i <= args.end:
                continue
            spec = specs[i]
            require((int(row["repeat"]), row["scene"], row["policy"]) == spec, f"计划冲突 {i}")
            try:
                require(int(row["seconds"]) == args.seconds, "计划时长不符")
                result = inspect(folder, i, spec, args.seconds, cfg)
                if freeze:
                    field_freeze.verify_meta(result["meta"], freeze)
            except (ValueError, OSError, KeyError, TypeError, IndexError, AttributeError) as exc:
                print(f"排除 {folder} #{i} {exc}")
                continue
            require(i not in accepted, f"重复有效回合 {i}，请明确选择会话")
            accepted[i] = result
    missing = sorted(set(range(args.start, args.end + 1)) - accepted.keys())
    require(not missing, f"缺少有效回合 {missing}")
    require(len({r["signature"] for r in accepted.values()}) == 1, "跨回合候选、板端或参数不一致")
    return [accepted[i] for i in sorted(accepted)]


def checked(analysis=False):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("sessions", nargs="+", type=Path)
    ap.add_argument("--start", type=int, default=1)
    ap.add_argument("--end", type=int, default=15)
    ap.add_argument("--seconds", type=int, default=120)
    ap.add_argument("--frozen", action="store_true", help="要求每个会话匹配冻结配置")
    if analysis:
        ap.add_argument("--out", type=Path, default=Path("analysis/field_final"))
    args = ap.parse_args()
    if not 1 <= args.start <= args.end <= 45 or args.seconds < 10:
        ap.error("检查编号范围和时长")
    try:
        runs = collect(args)
    except (OSError, KeyError, ValueError) as exc:
        ap.error(str(exc))
    print(f"通过 {len(runs)} 回合，板端 {runs[0]['meta']['board']}，每回合 {args.seconds} 秒")
    return args, runs


if __name__ == "__main__":
    checked()
