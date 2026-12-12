# -*- coding: utf-8 -*-
"""测试公用：把 runtime/、ml/、tools/ 加进 import 路径，并提供不依赖 pytest 的入口。

每个测试文件既可以用 pytest 跑（python -m pytest runtime/tests），也可以直接运行
（python runtime/tests/test_features.py）——CI 里没有装 pytest，走的是后一种。
"""
from __future__ import annotations

import os
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for _sub in ("runtime", "ml", "tools"):
    if str(ROOT / _sub) not in sys.path:
        sys.path.insert(0, str(ROOT / _sub))

DEFAULT_MODEL = ROOT / "models" / "model.joblib"
# 测试默认用入库的模型。它的 pickle 绑着训练时的 scikit-learn 版本，CI 上的版本不一定能加载，
# 所以 CI 通过环境变量 PATROLINK_MODEL 换成 ML 冒烟步骤刚训练出来的模型。
MODEL = Path(os.environ["PATROLINK_MODEL"]) if os.environ.get("PATROLINK_MODEL") else DEFAULT_MODEL


def run_tests(namespace: dict) -> int:
    """按 pytest 的命名约定跑完模块里的 test_* 函数，返回进程退出码。"""
    tests = [(name, fn) for name, fn in sorted(namespace.items())
             if name.startswith("test_") and callable(fn)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"PASS {name}")
        except Exception:
            failed += 1
            print(f"FAIL {name}")
            traceback.print_exc()
    print(f"{len(tests) - failed}/{len(tests)} 通过")
    return 1 if failed else 0
