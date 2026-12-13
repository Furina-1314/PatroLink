"""Load one consistent evaluation snapshot for the entire panel."""
import hashlib
import json
from pathlib import Path

import pandas as pd


def load_evidence(directory: Path):
    metrics = json.loads((directory / "metrics.json").read_text(encoding="utf-8"))
    replay = pd.read_csv(directory / "replay.csv")
    sweep = pd.read_csv(directory / "threshold_sweep.csv")
    config = directory / "candidate.json"
    thresholds = replay.loc[replay.policy != "rule", "threshold"]
    if thresholds.isna().any() or thresholds.nunique() != 1:
        raise ValueError("预测策略回放缺少统一阈值")
    threshold = float(thresholds.iloc[0])
    if config.exists():
        cfg = json.loads(config.read_text(encoding="utf-8"))
        if float(cfg["threshold"]) != threshold:
            raise ValueError("候选配置与回放阈值不一致")
        if hashlib.sha256((directory / "model.joblib").read_bytes()).hexdigest() != cfg["sha256"]:
            raise ValueError("候选模型校验失败")
    rows = sweep[(sweep.model == "hgb") & (sweep.threshold == threshold)]
    if len(rows) != 1:
        raise ValueError("阈值扫描缺少唯一对应工作点")
    traces = {Path(t).stem.removeprefix("probe_").rsplit("_", 2)[0]
              for t in metrics["deployment"]["train_traces"]}
    expected = {(p, t) for p in ("rule", "lookahead", "hysteresis") for t in traces}
    if (not replay["mode"].eq("replay").all() or len(replay) != len(expected)
            or set(zip(replay.policy, replay.trace)) != expected):
        raise ValueError("三策略回放与训练轨迹列表不匹配")
    return metrics, replay, sweep, rows.iloc[0]
