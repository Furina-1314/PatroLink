#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""面板冒烟测试（不需要浏览器）：用 Streamlit 的 AppTest 把五个页签跑一遍。

CI 里跑；本地也可以先跑一次确认面板没写崩：
    python tools/panel_smoke.py
"""
from __future__ import annotations

import sys
from pathlib import Path

from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    app = ROOT / "panel" / "app.py"
    if not app.is_file():
        print("找不到 panel/app.py")
        return 1
    at = AppTest.from_file(str(app), default_timeout=120)
    at.run()
    if at.exception:
        print("面板抛异常：")
        for e in at.exception:
            print("  -", e.value)
        return 1
    labels = [t.label for t in at.tabs]
    expect = ["采集回放", "时间线回放", "模型评估", "数据总览", "使用说明"]
    missing = [x for x in expect if x not in labels]
    if missing:
        print(f"缺少页签：{missing}（实际 {labels}）")
        return 1
    print(f"面板 OK：{len(labels)} 个页签 {labels}，"
          f"{len(at.metric)} 个指标，{len(at.dataframe)} 个表格")
    return 0


if __name__ == "__main__":
    sys.exit(main())
