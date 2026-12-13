"""A reproducible, opt-in profile for the 12/13 field candidate."""
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROFILE = ROOT / "config/field_1213.json"


def profile():
    return json.loads(PROFILE.read_text(encoding="utf-8"))


def verify(cfg, seconds, spec):
    for key in ("sha256", "threshold", "sklearn", "numpy", "joblib"):
        if cfg.get(key) != spec[key]:
            raise ValueError(f"冻结配置不符：{key}")
    if seconds != spec["seconds"] or float(cfg["selection"]["threshold"]) != spec["threshold"]:
        raise ValueError("检查回合时长与阈值扫描记录")
    for name, digest in spec["sources"].items():
        data = (ROOT / name).read_text(encoding="utf-8").rstrip().encode("utf-8")
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"冻结版本后源码已变动：{name}")


def verify_meta(meta, spec):
    for key, value in spec["runtime"].items():
        if meta.get(key) != value:
            raise ValueError(f"执行参数偏离冻结值：{key}")


def runtime_args(spec):
    return [v for key in ("tick_s", "min_dwell_s", "link_down_after_s")
            for v in ("--" + key[:-2].replace("_", "-"), str(spec["runtime"][key]))]
