#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""面板冒烟测试（不需要浏览器）：用 Streamlit 的 AppTest 把六个页签跑一遍，
再把"时间线回放"里能选的日志逐条打开，确认每一份都能画出来。

CI 里跑；本地也可以先跑一次确认面板没写崩：
    python tools/panel_smoke.py
"""
from __future__ import annotations

import sys
from pathlib import Path

from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parent.parent


def exceptions(at: AppTest) -> str:
    return "\n".join(f"  - {e.value}" for e in at.exception)


def main() -> int:
    app = ROOT / "panel" / "app.py"
    if not app.is_file():
        print("找不到 panel/app.py")
        return 1
    at = AppTest.from_file(str(app), default_timeout=120)
    at.run()
    if at.exception:
        print("面板抛异常：")
        print(exceptions(at))
        return 1
    labels = [t.label for t in at.tabs]
    expect = ["总览", "链路证据", "决策解释", "策略对照", "数据与模型", "演示脚本"]
    missing = [x for x in expect if x not in labels]
    if missing:
        print(f"缺少页签：{missing}（实际 {labels}）")
        return 1

    expected = {str(p.relative_to(ROOT)) for d in ("runtime", "logs")
                for p in (ROOT / d).glob("*.jsonl")}
    def picker():
        return next((s for s in at.radio if s.label == "选择时间线日志"), None)

    box = picker()
    if not expected or box is None or set(box.options) != expected:
        print("时间线控件缺失或日志列表不完整", expected)
        return 1
    opened = 0
    for name in sorted(expected):
        picker().set_value(name)
        at.run()
        if at.exception or picker() is None or picker().value != name:
            print(f"未能打开 {name}：{exceptions(at)}")
            return 1
        if not any(m.label == "tick 数" and int(m.value) > 0 for m in at.metric):
            print(f"未渲染有效的 tick：{name}")
            return 1
        opened += 1

    print(f"面板 OK：{len(labels)} 个页签 {labels}，"
          f"{len(at.metric)} 个指标，{len(at.dataframe)} 个表格；时间线日志逐条打开了 {opened} 份")
    return 0


if __name__ == "__main__":
    sys.exit(main())
