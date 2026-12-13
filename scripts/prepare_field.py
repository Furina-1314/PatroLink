"""Build a separate, validated deployment candidate without changing models/."""
import csv
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from datetime import datetime

ROOT = Path(__file__).resolve().parents[1]


def choose(rows):
    eligible = [r for r in rows if r["quiet_alarms_mean_per_min"] and
                float(r["quiet_alarms_mean_per_min"]) <= 0.5 and r["quiet_alarms_max_per_min"]]
    if not eligible:
        raise SystemExit("没有满足静默平均误报 ≤ 0.5 次/分的候选阈值，请检查扫描表。")
    return max(eligible, key=lambda r: (float(r["recall"]), float(r["precision"]),
                                        -abs(float(r["threshold"]) - 0.5)))


def main():
    os.chdir(ROOT)
    os.environ.setdefault("OMP_NUM_THREADS", "2")
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    out = Path("ml/artifacts/field") / datetime.now().strftime("%Y%m%d_%H%M%S")
    out.mkdir(parents=True)
    # Candidate stays outside tracked models/.
    model = out / "model.joblib"
    dataset = out / "dataset.csv"
    traces = sorted(Path("data").glob("probe_*.csv"))
    if len(traces) != 12:
        raise SystemExit("预期 12 条基准 trace，实地新数据请单独保存。")

    def run(*args):
        subprocess.run([sys.executable, *args], check=True)

    missing = [p.name for p in traces if not p.with_name(p.name.replace("probe_", "frames_sink_", 1)).is_file()]
    if missing:
        raise SystemExit(f"严格回放缺少配套 frames_sink 文件：{missing}")
    run("runtime/tests/test_features.py")
    run("runtime/tests/test_policies.py")
    run("ml/build_dataset.py", "--traces", "data/probe_*.csv", "--out", dataset)
    run("ml/train_predictor.py", "--data", dataset, "--split", "trace", "--seed", "0",
        "--no-plot", "--out", out)
    import joblib
    import sklearn
    import numpy
    bundle = joblib.load(model)
    with dataset.open(encoding="utf-8-sig") as f:
        names = [r["trace"] for r in csv.DictReader(f)]
    if (bundle.get("feature_version") != "centered-v1" or bundle["train_rows"] != len(names)
            or sorted(set(names)) != bundle["train_traces"] or len(set(names)) != len(traces)):
        raise SystemExit("训练包与输入不一致")
    run("ml/analyze_thresholds.py", "--out", out, "--model", model)
    with (out / "threshold_sweep.csv").open(encoding="utf-8-sig") as f:
        choice = choose(list(csv.DictReader(f)))
    replay = out / "replay"
    run("runtime/episode.py", "--trace", "data/probe_*.csv", "--out", replay,
        "--model", model, "--threshold", choice["threshold"])
    if len(list(replay.glob("*.jsonl"))) != 3 * len(traces):
        raise SystemExit("三策略回放数量异常")
    run("scripts/validate_log.py", str(replay / "*.jsonl"), "--strict")
    run("scripts/eval_episode.py", str(replay / "*.jsonl"), "--out", out / "replay.csv")
    config = dict(model=model.as_posix(), sha256=hashlib.sha256(model.read_bytes()).hexdigest(),
                  threshold=float(choice["threshold"]), selection=choice, sklearn=sklearn.__version__,
                  numpy=numpy.__version__, python=sys.version, joblib=joblib.__version__)
    (out / "candidate.json").write_text(json.dumps(config, indent=2), encoding="utf-8")
    print("候选包", out / "candidate.json", "阈值", choice["threshold"], "回放仅用于自检")


if __name__ == "__main__":
    main()
