#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""预测器封装：models/model.joblib → 13 维特征 → 未来 1 s 内链路恶化的概率。

模型包是 joblib 存的一个 dict（键见 models/README.md）。调度器只用它的 model / features / impute_median；
包里的 threshold 是训练集上 F1 最优的点（0.339），在干净链路上误报偏高，调度器不沿用它，
运行时判定阈值由 runtime/policies.py 的 DEFAULT_THRESHOLD 给出，可在命令行覆盖。
"""
from __future__ import annotations

import hashlib
import re
import subprocess
import warnings
from pathlib import Path

import numpy as np

from features import FEATURES


def _git(args: list[str], cwd: Path) -> str:
    try:
        r = subprocess.run(["git"] + args, capture_output=True, text=True, timeout=5,
                           cwd=str(cwd), check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def model_hash(model_path: Path, kind: str) -> str:
    """模型版本标识，写进日志的 pred_model_hash：<模型>:<代码短哈希>，例如 hgb:5db7ffd。

    模型入库之后，代码短哈希就同时确定了模型和调度器的版本。拿不到 git、或者模型文件相对 HEAD 有改动
    （重训后还没提交）时，短哈希说明不了用的是哪个模型，这时改用模型文件内容的 SHA-256 前 7 位。
    """
    rev = _git(["rev-parse", "--short", "HEAD"], model_path.parent)
    if rev and _git(["ls-files", "--", model_path.name], model_path.parent) and not _git(["status", "--porcelain", "--", str(model_path)], model_path.parent):
        return "%s:%s" % (kind, rev)
    return "%s:f%s" % (kind, hashlib.sha256(model_path.read_bytes()).hexdigest()[:7])


class Predictor:
    """加载一次，逐个样本给概率。"""

    def __init__(self, path):
        import joblib                              # 延后导入：rule 策略不需要模型
        import threadpoolctl                       # scikit-learn 的依赖，一定装着
        self.path = Path(path)
        # 加载时 scikit-learn 发现版本不一致会告警，训练时的版本只写在告警文案里：收下来，换成下面一句清楚的提示
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            b = joblib.load(self.path)
        for w in caught:                           # 版本告警换成 episode.load_predictor 里的一句提示，其余的照常发出
            if "from version" not in str(w.message):
                warnings.warn_explicit(w.message, w.category, w.filename, w.lineno)
        if b.get("feature_version") != "centered-v1":
            warnings.warn("旧模型与新版特征口径不同，仅供联调。请用 scripts/prepare_field.py 重训。")
        self.model = b["model"]
        self.features = list(b["features"])
        if self.features != FEATURES:
            raise SystemExit("%s 的特征顺序与 runtime/features.py 不一致：%s" % (self.path, self.features))
        self.median = np.asarray(b.get("impute_median", np.zeros(len(FEATURES))), dtype=float)
        self.bundle_threshold = float(b.get("threshold", 0.5))     # 只作参考，见文件头
        self.window_s = float(b.get("window_s", 2.0))
        self.horizon_s = float(b.get("horizon_s", 1.0))
        self.rtt_thresh = float(b.get("rtt_thresh", 80.0))
        self.loss_thresh = float(b.get("loss_thresh", 0.03))
        kind = "hgb" if "HistGradientBoosting" in type(self.model).__name__ else type(self.model).__name__.lower()
        self.hash = model_hash(self.path, kind)
        # 概率和库的版本有关：斜率等特征的末位是浮点噪声，落在模型分桶边界两侧时，同一份输入的概率会差出零点几。
        # 把训练时和运行时的版本记下来，写进每一回合的 meta.json，对照实验用训练时的版本复现。
        import sklearn
        trained = sorted({m.group(1) for w in caught for m in [re.search(r"from version (\S+)", str(w.message))] if m})
        self.env = {"sklearn_train": " / ".join(trained) if trained else sklearn.__version__,
                    "sklearn_run": sklearn.__version__, "numpy": np.__version__}
        # 一次只预测一个样本，多线程帮不上忙：OpenMP 按核数（本机 20）开线程时每次预测约 30 ms，
        # 几乎全是线程同步的开销；限成 1 个线程后约 4 ms。这个限制在本对象存活期间一直有效。
        self._omp = threadpoolctl.threadpool_limits(limits=1, user_api="openmp")
        self.proba(np.full(len(FEATURES), np.nan))   # 空跑一次：首次推理要初始化，别让它占掉第一拍

    def close(self) -> None:
        """解除线程数限制（一般不用调用：进程退出时自然恢复）。"""
        self._omp.restore_original_limits()

    def proba(self, x: np.ndarray) -> float:
        """一个 13 维样本的恶化概率；NaN 用训练集中位数填。"""
        xx = np.where(np.isnan(x), self.median, x).reshape(1, -1)
        return float(self.model.predict_proba(xx)[0, 1])
