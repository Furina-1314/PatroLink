#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PatroLink 可视化面板（Streamlit）。

六个页签：
    1) 采集回放：一条 trace 的 RTT/RSSI/丢包曲线 + 恶化区间 + 模型预测概率 + 提前量
    2) 时间线回放：读 timeline.jsonl，按 tick 画链路/预测/动作/耗时，回答"这一帧为何降级"
    3) 策略对比：rule / lookahead / hysteresis 三策略回放汇总（analysis/p2_policy_summary.csv）
    4) 模型评估：AUC/F1/误报/提前量对比（含基线）、ROC/PR、离线阈值扫描
    5) 数据总览：manifest 记账表、场景覆盖、缺失项提醒
    6) 使用说明：演示时怎么点、怎么说

运行：
    pip install -r requirements.txt        # 含 streamlit / plotly
    streamlit run panel/app.py
    浏览器打开 http://localhost:8501
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ml"))
from build_dataset import FEATURES, compute_rows, load_trace  # noqa: E402

NAVY = "#2F5597"
ORANGE = "#C55A11"
TEAL = "#1F7A6C"
GRAY = "#8C8C8C"
DEGRADE_FILL = "rgba(197,90,17,0.12)"

st.set_page_config(page_title="PatroLink 可视化面板", layout="wide")


# ---------------------------------------------------------------- 数据访问
@st.cache_data(show_spinner=False)
def list_traces(traces_dir: str):
    d = Path(traces_dir)
    if not d.is_dir():
        return []
    files = sorted(p for p in d.glob("*.csv")
                   if p.name != "manifest.csv"
                   and not p.name.startswith(("boardlink_", "frames_sink_")))
    return [str(p) for p in files]


@st.cache_data(show_spinner=False)
def load_trace_df(path_str: str) -> pd.DataFrame:
    df = pd.read_csv(path_str, encoding="utf-8-sig")
    for col in ("rtt_ms", "rssi_dbm"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df["lost"] = pd.to_numeric(df["lost"], errors="coerce").fillna(1).astype(int)
    df = df.sort_values("wall_ms").reset_index(drop=True)
    df["t_s"] = (df["wall_ms"] - df.loc[0, "wall_ms"]) / 1000.0
    return df


@st.cache_data(show_spinner=False)
def load_meta(path_str: str) -> dict:
    p = Path(path_str).with_suffix(".json")
    if not p.is_file():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


@st.cache_data(show_spinner=False)
def manifest_df(traces_dir: str) -> pd.DataFrame:
    p = Path(traces_dir) / "manifest.csv"
    if not p.is_file():
        return pd.DataFrame()
    df = pd.read_csv(p, encoding="utf-8-sig")
    return df


def artifact_dirs(artifacts_root: Path):
    out = []
    if artifacts_root.is_dir():
        for d in sorted(artifacts_root.rglob("model.joblib")):
            out.append(d.parent)
    return out


@st.cache_resource(show_spinner=False)
def load_bundle(model_path: str) -> dict:
    import joblib
    return joblib.load(model_path)


@st.cache_data(show_spinner=False)
def metrics_of(dir_str: str) -> dict:
    p = Path(dir_str) / "metrics.json"
    if not p.is_file():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


# ---------------------------------------------------------------- 计算
def trace_arrays(df: pd.DataFrame):
    return {
        "name": "panel",
        "t": df["t_s"].to_numpy(dtype=float),
        "rtt": df["rtt_ms"].to_numpy(dtype=float),
        "rssi": df["rssi_dbm"].to_numpy(dtype=float),
        "lost": df["lost"].to_numpy(dtype=int),
    }


def predict_trace(df: pd.DataFrame, bundle: dict):
    arr = trace_arrays(df)
    w = float(bundle.get("window_s", 2.0))
    h = float(bundle.get("horizon_s", 1.0))
    s = float(bundle.get("step_s", 0.2))
    rows = compute_rows(arr, w, h, s,
                        float(bundle.get("rtt_thresh", 80.0)),
                        float(bundle.get("loss_thresh", 0.03)))
    if not rows:
        return None
    X = np.array([[r[f] for f in FEATURES] for r in rows], dtype=float)
    med = np.asarray(bundle.get("impute_median", np.zeros(len(FEATURES))))
    X = np.where(np.isnan(X), med, X)
    p = bundle["model"].predict_proba(X)[:, 1]
    return {
        "t": np.array([r["t_s"] for r in rows]),
        "p": p,
        "y": np.array([r["label"] for r in rows], dtype=int),
        "thr": float(bundle.get("threshold", 0.5)),
        "rtt_thresh": float(bundle.get("rtt_thresh", 80.0)),
        "loss_thresh": float(bundle.get("loss_thresh", 0.03)),
        "w": w, "h": h, "s": s,
    }


def degradation_segments(t: np.ndarray, y: np.ndarray):
    """把连续 label=1 的窗口合并成区间，用于画背景色块。"""
    segs, start = [], None
    for i, v in enumerate(y):
        if v == 1 and start is None:
            start = t[i]
        elif v == 0 and start is not None:
            segs.append((start, t[i]))
            start = None
    if start is not None:
        segs.append((start, t[-1] + 0.2))
    return segs


def lead_times(pred: dict, lookback: float = 5.0):
    """每个恶化事件前，最早被预测到的时间差（秒）。"""
    t, p, y, thr = pred["t"], pred["p"], pred["y"], pred["thr"]
    leads, prev = [], 0
    for i in range(len(y)):
        if y[i] == 1 and prev == 0:
            onset = t[i]
            first = None
            j = i - 1
            while j >= 0 and t[j] >= onset - lookback:
                if p[j] >= thr:
                    first = t[j]
                j -= 1
            if first is not None:
                leads.append(onset - first)
        prev = y[i]
    return leads


def rolling_mean(x: np.ndarray, k: int) -> np.ndarray:
    if k <= 1:
        return x
    out = np.full_like(x, np.nan, dtype=float)
    for i in range(len(x)):
        lo = max(0, i - k + 1)
        v = x[lo:i + 1]
        v = v[~np.isnan(v)]
        if v.size:
            out[i] = float(np.mean(v))
    return out


# ---------------------------------------------------------------- 图
def actual_segments(t, rtt_smooth, loss_smooth, rtt_th, loss_th):
    """按"真实指标"标出恶化区间：RTT 平滑值超阈值 或 丢包率超阈值。"""
    bad = []
    for i in range(len(t)):
        r = rtt_smooth[i] if not np.isnan(rtt_smooth[i]) else 0.0
        l = loss_smooth[i] if not np.isnan(loss_smooth[i]) else 0.0
        bad.append(1 if (r >= rtt_th or l >= loss_th) else 0)
    segs, start_i = [], None
    for i, v in enumerate(bad):
        if v == 1 and start_i is None:
            start_i = i
        elif v == 0 and start_i is not None:
            segs.append((float(t[start_i]), float(t[i])))
            start_i = None
    if start_i is not None:
        segs.append((float(t[start_i]), float(t[-1])))
    return segs


def lead_times(df: pd.DataFrame, pred: dict, lookback: float = 5.0):
    """真实恶化区间起点 之前，最早被预测到的时间差（秒）。"""
    t_raw = df["t_s"].to_numpy(dtype=float)
    rtt = df["rtt_ms"].to_numpy(dtype=float)
    lost = df["lost"].to_numpy(dtype=int)
    dt = float(np.nanmedian(np.diff(t_raw))) if len(t_raw) > 2 else 0.05
    k = max(1, int(round(2.0 / dt)))
    rtt_s = rolling_mean(rtt, k)
    loss_s = rolling_mean(lost.astype(float), k)
    rtt_th = float(pred.get("rtt_thresh", 80.0))
    loss_th = float(pred.get("loss_thresh", 0.03))
    segs = actual_segments(t_raw, rtt_s, loss_s, rtt_th, loss_th)

    leads = []
    for seg_start, _ in segs:
        before = np.where(pred["t"] < seg_start)[0]
        first = None
        for j in before[::-1]:
            if pred["t"][j] < seg_start - lookback:
                break
            if pred["p"][j] >= pred["thr"]:
                first = float(pred["t"][j])
        if first is not None:
            leads.append(seg_start - first)
    return leads


def fig_replay(df: pd.DataFrame, pred: dict | None, window: tuple[float, float]):
    t = df["t_s"].to_numpy()
    rtt = df["rtt_ms"].to_numpy(dtype=float)
    rssi = df["rssi_dbm"].to_numpy(dtype=float)
    lost = df["lost"].to_numpy(dtype=int)
    dt = float(np.nanmedian(np.diff(t))) if len(t) > 2 else 0.05
    k = max(1, int(round(2.0 / dt)))
    rtt_smooth = rolling_mean(rtt, k)
    loss_smooth = rolling_mean(lost.astype(float), k)

    rtt_th = float(pred.get("rtt_thresh", 80.0)) if pred else 80.0
    loss_th = float(pred.get("loss_thresh", 0.03)) if pred else 0.03
    segs = actual_segments(t, rtt_smooth, loss_smooth, rtt_th, loss_th)

    fig = make_subplots(rows=3, cols=1, shared_xaxes=True,
                        row_heights=[0.52, 0.28, 0.20], vertical_spacing=0.06,
                        specs=[[{"secondary_y": True}], [{}], [{}]],
                        subplot_titles=("RTT 与预测概率", "RSSI", "丢包率（2s 平滑）"))
    for x0, x1 in segs:
        fig.add_vrect(x0=x0, x1=x1, fillcolor=DEGRADE_FILL, line_width=0,
                      layer="below", row=1, col=1)
        fig.add_vrect(x0=x0, x1=x1, fillcolor=DEGRADE_FILL, line_width=0,
                      layer="below", row=2, col=1)

    fig.add_trace(go.Scatter(x=t, y=rtt, mode="markers", name="RTT 采样",
                             marker=dict(size=3, color=NAVY, opacity=0.30)),
                  row=1, col=1)
    fig.add_trace(go.Scatter(x=t, y=rtt_smooth, mode="lines", name="RTT 2s 均值",
                             line=dict(color=NAVY, width=2)), row=1, col=1)
    fig.add_trace(go.Scatter(x=t, y=np.full_like(t, rtt_th), mode="lines",
                             name=f"RTT 阈值 {rtt_th:g} ms",
                             line=dict(color=GRAY, dash="dash", width=1)),
                  row=1, col=1)

    if pred is not None:
        fig.add_trace(go.Scatter(x=pred["t"], y=pred["p"], mode="lines",
                                 name="预测 P(恶化)",
                                 line=dict(color=ORANGE, width=2)),
                      row=1, col=1, secondary_y=True)
        fig.add_hline(y=pred["thr"], line=dict(color=ORANGE, dash="dot", width=1),
                      row=1, col=1, secondary_y=True,
                      annotation_text=f"判定阈值 {pred['thr']:.2f}",
                      annotation_position="bottom left")
    fig.update_yaxes(title_text="RTT (ms)", row=1, col=1, secondary_y=False)
    fig.update_yaxes(title_text="P(恶化)", row=1, col=1, secondary_y=True,
                     range=[-0.03, 1.05], showgrid=False)

    fig.add_trace(go.Scatter(x=t, y=rssi, mode="lines", name="RSSI",
                             line=dict(color=TEAL, width=1.4)), row=2, col=1)
    fig.update_yaxes(title_text="dBm", row=2, col=1)

    fig.add_trace(go.Scatter(x=t, y=loss_smooth * 100, mode="lines",
                             name="丢包率(%)", fill="tozeroy",
                             line=dict(color=ORANGE, width=1.2)), row=3, col=1)
    fig.update_yaxes(title_text="%", row=3, col=1)
    fig.update_xaxes(title_text="时间 (s)", row=3, col=1)
    fig.update_layout(height=680, margin=dict(l=10, r=10, t=40, b=10),
                      legend=dict(orientation="h", yanchor="bottom", y=1.02),
                      hovermode="x unified")
    fig.update_xaxes(range=list(window))
    return fig


def fig_metric_bars(metrics: dict):
    models = metrics.get("models", {})
    if not models:
        return None
    names = list(models)
    fig = go.Figure()
    for key, label, color in (("auc_mean", "AUC", NAVY), ("f1_mean", "F1", ORANGE),
                              ("recall_mean", "Recall", TEAL)):
        fig.add_trace(go.Bar(name=label, x=names,
                             y=[models[m].get(key, 0) for m in names],
                             marker_color=color))
    fig.update_layout(barmode="group", height=320, margin=dict(l=10, r=10, t=30, b=10),
                      legend=dict(orientation="h", yanchor="bottom", y=1.02),
                      yaxis_range=[0, 1])
    return fig


# ---------------------------------------------------------------- 时间线
def timeline_files():
    out = []
    for name in ("runtime", "logs"):
        d = ROOT / name
        if d.is_dir():
            out.extend(sorted(d.glob("*.jsonl")))
    return [str(p) for p in out]


@st.cache_data(show_spinner=False)
def load_timeline(path_str: str) -> pd.DataFrame:
    rows = []
    for line in Path(path_str).read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return pd.DataFrame(rows)


def timeline_ticks(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df
    t = df[df["event"] == "tick"].copy() if "event" in df.columns else df.copy()
    if "t_ms" in t.columns and len(t):
        t["t_s"] = (pd.to_numeric(t["t_ms"], errors="coerce")
                    - float(pd.to_numeric(t["t_ms"], errors="coerce").min())) / 1000.0
    else:
        t["t_s"] = np.arange(len(t), dtype=float)
    return t.reset_index(drop=True)


def switched_mask(t: pd.DataFrame) -> pd.Series:
    """哪些 tick 改变了码流状态（降档、升档、暂停、重启）。

    v0.2 日志有 exec_switched；旧的帧级日志没有这个字段，退回按 act_name 是否变化来判断。
    """
    if "exec_switched" in t.columns:
        return pd.to_numeric(t["exec_switched"], errors="coerce").fillna(0).astype(int) == 1
    changed = t["act_name"].astype(str).ne(t["act_name"].astype(str).shift(1))
    changed.iloc[:1] = False
    return changed


def fig_timeline(t: pd.DataFrame):
    cols = set(t.columns)
    fig = make_subplots(
        rows=3, cols=1, shared_xaxes=True,
        row_heights=[0.46, 0.28, 0.26], vertical_spacing=0.07,
        specs=[[{"secondary_y": True}], [{}], [{"secondary_y": True}]],
        subplot_titles=("链路 RTT 与预测概率", "单帧端到端耗时", "奖励 / 丢包"))
    x = t["t_s"]
    if "link_rtt_ms" in cols:
        fig.add_trace(go.Scatter(x=x, y=pd.to_numeric(t["link_rtt_ms"], errors="coerce"),
                                 name="链路 RTT", line=dict(color=NAVY, width=1.6)),
                      row=1, col=1)
    if "pred_p_degrade_1s" in cols:
        fig.add_trace(go.Scatter(x=x, y=pd.to_numeric(t["pred_p_degrade_1s"], errors="coerce"),
                                 name="P(恶化)", line=dict(color=ORANGE, width=1.6)),
                      row=1, col=1, secondary_y=True)
    if "act_name" in cols:
        for _, row in t[switched_mask(t)].iterrows():
            fig.add_vline(x=row["t_s"], line=dict(color=TEAL, dash="dot", width=1),
                          row=1, col=1)
    if "exec_t_total_ms" in cols:
        fig.add_trace(go.Scatter(x=x, y=pd.to_numeric(t["exec_t_total_ms"], errors="coerce"),
                                 name="端到端耗时", line=dict(color=TEAL, width=1.6)),
                      row=2, col=1)
    elif "infer_time_ms" in cols:
        fig.add_trace(go.Scatter(x=x, y=pd.to_numeric(t["infer_time_ms"], errors="coerce"),
                                 name="推理耗时", line=dict(color=TEAL, width=1.6)),
                      row=2, col=1)
    # 奖励只有带视觉任务的 tick 才有；码流阶段的 tick 没有奖励，看丢包率。两样都有时分左右轴
    has_reward = "rw_total" in cols and pd.to_numeric(t["rw_total"], errors="coerce").notna().any()
    if has_reward:
        fig.add_trace(go.Scatter(x=x, y=pd.to_numeric(t["rw_total"], errors="coerce"),
                                 name="奖励 rw_total", line=dict(color=ORANGE, width=1.4)),
                      row=3, col=1)
    if "link_loss_rate" in cols:
        fig.add_trace(go.Scatter(x=x, y=pd.to_numeric(t["link_loss_rate"], errors="coerce") * 100,
                                 name="丢包率 (%)", line=dict(color=TEAL if has_reward else ORANGE, width=1.4)),
                      row=3, col=1, secondary_y=has_reward)
    fig.update_yaxes(title_text="ms", row=1, col=1, secondary_y=False)
    fig.update_yaxes(title_text="P", row=1, col=1, secondary_y=True, range=[-0.03, 1.05])
    fig.update_yaxes(title_text="奖励" if has_reward else "丢包 %", row=3, col=1, secondary_y=False)
    if has_reward:
        fig.update_yaxes(title_text="丢包 %", row=3, col=1, secondary_y=True)
    fig.update_xaxes(title_text="时间 (s)", row=3, col=1)
    fig.update_layout(height=680, margin=dict(l=10, r=10, t=70, b=10),
                      legend=dict(orientation="h", yanchor="top", y=-0.18),
                      hovermode="x unified")
    return fig


def decision_table(t: pd.DataFrame) -> pd.DataFrame:
    cols = [c for c in ("t_s", "frame_id", "act_name", "act_reason", "why",
                        "pred_p_degrade_1s", "pred_risk", "exec_switched") if c in t.columns]
    return t[cols] if cols else t


# ---------------------------------------------------------------- 策略对比
POLICY_LABEL = {"rule": "规则基线", "lookahead": "一步前瞻", "hysteresis": "预测+滞回"}
POLICY_COLOR = {"rule": GRAY, "lookahead": ORANGE, "hysteresis": NAVY}


@st.cache_data(show_spinner=False)
def policy_summary() -> pd.DataFrame:
    p = ROOT / "analysis" / "p2_policy_summary.csv"
    if not p.is_file():
        return pd.DataFrame()
    return pd.read_csv(p, encoding="utf-8-sig")


def policy_aggregate(df: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for name, g in df.groupby("policy"):
        hits = float(pd.to_numeric(g["hit"], errors="coerce").fillna(0).sum())
        events = float(pd.to_numeric(g["events"], errors="coerce").fillna(0).sum())
        lead = pd.to_numeric(g["lead_median_s"], errors="coerce").dropna()
        q = g[pd.to_numeric(g["quiet"], errors="coerce") == 1]
        fd_src = q if len(q) else g
        rows.append({
            "策略": name,
            "说明": POLICY_LABEL.get(name, name),
            "提前降档": f"{int(hits)}/{int(events)}",
            "静默误降/分": round(float(pd.to_numeric(fd_src["false_down_per_min"], errors="coerce").mean()), 3),
            "平均发送 Mbps": round(float(pd.to_numeric(g["wire_mbps_mean"], errors="coerce").mean()), 2),
            "切换/分": round(float(pd.to_numeric(g["switch_per_min"], errors="coerce").mean()), 2),
            "降档/分": round(float(pd.to_numeric(g["down_per_min"], errors="coerce").mean()), 2),
            "提前量中位 s": round(float(lead.median()), 2) if len(lead) else None,
        })
    return pd.DataFrame(rows)


def fig_policy_bars(agg: pd.DataFrame):
    fig = go.Figure()
    for col, color in (("静默误降/分", ORANGE), ("切换/分", TEAL), ("平均发送 Mbps", NAVY)):
        fig.add_trace(go.Bar(name=col, x=agg["说明"], y=agg[col], marker_color=color))
    fig.update_layout(barmode="group", height=340, margin=dict(l=10, r=10, t=30, b=10),
                      legend=dict(orientation="h", yanchor="bottom", y=1.02))
    return fig


# ---------------------------------------------------------------- UI
st.title("PatroLink · 巡检视觉传输闭环")
st.caption("总览 → 链路证据 → 决策解释 → 策略对照 → 数据与模型。全部数字来自实测数据与离线评估，不手工补数。")

with st.sidebar:
    st.header("演示导航")
    st.markdown(
        """- **总览**：一句话与关键数字
- **链路证据**：真实 trace 与预测
- **决策解释**：逐 tick 的动作与原因
- **策略对照**：三策略回放对比
- **数据与模型**：数据覆盖与指标
- **演示脚本**：现场怎么说"""
    )
    with st.expander("开发设置（演示时不用改）", expanded=False):
        traces_dir = st.text_input("traces 目录", str(ROOT / "traces"))
        artifacts_root = st.text_input("模型产物目录", str(ROOT / "ml" / "artifacts"))
        if st.button("刷新缓存"):
            st.cache_data.clear()
            st.cache_resource.clear()
            st.rerun()
    trace_files = list_traces(traces_dir)
    using_demo = False
    if not trace_files:
        demo = list_traces(str(ROOT / "traces" / "demo"))
        if demo:
            trace_files = demo
            using_demo = True
    model_dirs = artifact_dirs(Path(artifacts_root))
    if not model_dirs and (ROOT / "models" / "model.joblib").is_file():
        model_dirs = [ROOT / "models"]
    model_dir = None
    if model_dirs:
        labels = [str(d.relative_to(ROOT)) for d in model_dirs]
        idx = st.selectbox("预测模型", range(len(labels)), format_func=lambda i: labels[i])
        model_dir = str(model_dirs[idx])
    st.markdown("---")
    st.caption("实测数据：2026-11-29 ~ 12-04（12 条 trace）。")

tabs = st.tabs(["总览", "链路证据", "决策解释", "策略对照", "数据与模型", "演示脚本"])

# ---------------- Tab 1: 总览
with tabs[0]:
    st.subheader("一句话")
    st.markdown(
        "**网络一差，巡检就慢、就瞎。PatroLink 用过去 2 秒的链路历史预测未来 1 秒，"
        "提前降档，并把每一次决策写进可复核的时间线日志。**")
    arch = ROOT / "docs" / "images" / "panel-arch.png"
    if arch.is_file():
        st.image(str(arch), width="stretch")
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("实测链路 trace", "12 条")
    c2.metric("断连场景 AUC", "0.96")
    c3.metric("预测提前量中位", "4.4 s")
    c4.metric("静默误报（阈值 0.50）", "0.38 次/分")

    st.markdown("**三条结论（按证据强度）**")
    st.dataframe(pd.DataFrame([
        {"结论": "链路条件可控可复现", "证据": "板端 netem 注入 150 ms / 10%，实测 RTT 155 ms / 丢包 10.1%",
         "性质": "实链实测"},
        {"结论": "预测的价值在提前量与断连，不在平均 AUC", "证据": "断连 AUC 0.96；平均口径 0.73，与规则基线持平",
         "性质": "留一 trace 评估"},
        {"结论": "预测前馈降低静默误降、代价是切换变多", "证据": "静默误降 0.41 → 0.02 次/分，切换 3.11 → 3.85 次/分",
         "性质": "样本内回放，待实链"},
    ]), width="stretch", hide_index=True)
    st.caption("口径：预测与策略结论来自 `analysis/`（留一 trace 回放）；实链对照实验在 P4 阶段补。"
               "评委追问时先说明“哪些是实测、哪些是回放”。")

# ---------------- Tab 2: 链路证据
with tabs[1]:
    st.subheader("链路证据：一条真实 trace 与预测")
    if using_demo:
        st.warning("当前显示的是**合成演示数据**（traces/demo）——只用于预览面板；"
                   "真实数据放进 traces/ 后会自动切换。")
    if not trace_files:
        st.info("还没有采集数据。先按 `docs/03-链路与相机采集.md` 跑：\n\n"
                "`python tools/pc_collect.py run --board <板子IP>`")
    else:
        names = [Path(f).stem for f in trace_files]
        sel = st.selectbox("选择一条 trace", range(len(names)),
                           format_func=lambda i: names[i])
        path = trace_files[sel]
        df = load_trace_df(path)
        meta = load_meta(path).get("dataset", {})

        c1, c2, c3, c4, c5 = st.columns(5)
        c1.metric("时长", f"{df['t_s'].iloc[-1]:.0f} s")
        c2.metric("收包率", f"{1 - df['lost'].mean():.1%}")
        c3.metric("RTT 中位", f"{np.nanmedian(df['rtt_ms']):.1f} ms")
        c4.metric("RTT P95", f"{np.nanpercentile(df['rtt_ms'], 95):.1f} ms")
        c5.metric("RSSI 中位", f"{np.nanmedian(df['rssi_dbm']):.0f} dBm")
        if meta:
            st.caption("场景：距离 {} m ｜ 遮挡 {} ｜ 信道 {} ｜ 热点 {} ｜ {}".format(
                meta.get("distance_m"), meta.get("obstacle"), meta.get("channel"),
                meta.get("hotspot"), meta.get("note", "")))

        dur = float(df["t_s"].iloc[-1])
        lo, hi = st.slider("显示区间 (s)", 0.0, max(dur, 1.0), (0.0, max(dur, 1.0)), 0.5)

        bundle = None
        if model_dir:
            try:
                bundle = load_bundle(str(Path(model_dir) / "model.joblib"))
            except Exception as exc:
                st.warning(f"模型加载失败：{exc}")
        pred = predict_trace(df, bundle) if bundle else None

        fig = fig_replay(df, pred, (lo, hi))
        st.plotly_chart(fig, width="stretch")

        if pred is not None:
            leads = lead_times(df, pred)
            m1, m2, m3 = st.columns(3)
            m1.metric("预测覆盖", f"{len(pred['t'])} 个窗口")
            m2.metric("提前量中位", f"{np.median(leads):.1f} s" if leads else "—")
            m3.metric("判定阈值", f"{pred['thr']:.2f}")
            st.caption("橙色背景 = 真实恶化窗口（由未来 1 s 的 RTT/丢包算出）；橙线 = 模型预测概率，"
                       "线在背景之前抬起就是“提前预警”。")
        else:
            st.caption("橙色背景 = 真实恶化窗口。侧边栏选一个已训练模型，可叠加预测概率曲线。")

        with st.expander("看这张图该说什么（答辩口径）"):
            st.markdown(
                "- **先指背景**：这些橙色区间是“真的变差了”的时间段；\n"
                "- **再指橙线**：模型概率在背景之前抬头，说明它提前看到了；\n"
                "- **最后指 RTT/RSSI**：恶化前 1–2 s，RTT 先抬、RSSI 先掉、丢包最后才来——这就是可用的前兆。")

# ---------------- Tab 3: 决策解释
with tabs[2]:
    st.subheader("决策解释：这一帧为什么降级")
    files = timeline_files()
    if not files:
        st.info("还没有时间线日志。调度器每跑一个回合写一份 `runtime/<run_id>.jsonl`"
                "（`python runtime/episode.py --trace …` 回放，或 `--mode online` 在线）；"
                "现在可以先看 `logs/sample_frames.jsonl` 的格式。")
    else:
        names = [str(Path(f).relative_to(ROOT)) for f in files]
        sel = st.radio("选择时间线日志", options=names, index=0)
        raw = load_timeline(files[names.index(sel)])
        ticks = timeline_ticks(raw)
        if ticks.empty:
            st.warning("这份日志里没有 `event=tick` 的记录。")
        else:
            c1, c2, c3, c4 = st.columns(4)
            c1.metric("tick 数", len(ticks))
            if "t_s" in ticks.columns and len(ticks) > 1:
                c2.metric("时长", f"{ticks['t_s'].iloc[-1]:.1f} s")
            if "act_name" in ticks.columns:
                c3.metric("动作切换", int(switched_mask(ticks).sum()))
            if "pred_p_degrade_1s" in ticks.columns:
                c4.metric("最高 P(恶化)", f"{pd.to_numeric(ticks['pred_p_degrade_1s'], errors='coerce').max():.2f}")

            st.plotly_chart(fig_timeline(ticks), width="stretch")
            st.caption("绿虚线 = 动作切换时刻（降档、升档、暂停、重启）；橙线 = 预测概率（右轴）。"
                       "回答“为何降级”看下面的决策表和单 tick 详情。")

            st.markdown("**决策记录**")
            dec = decision_table(ticks)
            if "act_name" in ticks.columns:
                dec = dec[switched_mask(ticks).values]
            st.dataframe(dec, width="stretch", hide_index=True)

            st.markdown("**单 tick 详情**")
            if "act_name" in ticks.columns:
                ch = ticks["act_name"].astype(str).ne(ticks["act_name"].astype(str).shift(1))
                change_idx = [int(i) for i in ticks.index[ch.fillna(False)][1:]] or [0]
            else:
                change_idx = [0]
            idx = st.selectbox("选择 tick（默认跳到第一次动作切换）",
                               options=list(range(len(ticks))), index=change_idx[0])
            row = ticks.iloc[idx]
            st.caption(f"t={row['t_s']:.2f}s ｜ frame_id={row['frame_id'] if 'frame_id' in ticks else '-'}")
            reason = row.get("why") or row.get("act_reason")
            if reason:
                st.success(f"**为什么这样做：{row.get('act_name')}** — {reason}")
            info = json.loads(row.to_json())
            with st.expander("查看该 tick 的全部字段", expanded=False):
                st.json(info)

# ---------------- Tab 4: 策略对照
with tabs[3]:
    st.subheader("策略对照：三策略在同一批 trace 上回放")
    ps = policy_summary()
    if ps.empty:
        st.info("""还没有策略回放汇总。生成方法：

`python runtime/episode.py --mode replay --trace data/probe_wall_5m_*.csv --out runtime`

`python scripts/eval_episode.py "runtime/p2_replay_*.jsonl" --out analysis/p2_policy_summary.csv`""")
    else:
        agg = policy_aggregate(ps)
        st.subheader("三策略回放汇总（样本内自检，非实链结论）")
        st.dataframe(agg, width="stretch", hide_index=True)
        st.plotly_chart(fig_policy_bars(agg), width="stretch")
        st.caption("数据来自 `analysis/p2_policy_summary.csv`；预测策略降低静默误降，但切换更频繁，"
                   "提前命中未超过规则基线——答辩时按这个口径如实表述。")
        with st.expander("逐 trace 明细"):
            st.dataframe(ps, width="stretch", hide_index=True)

# ---------------- Tab 5: 数据与模型
with tabs[4]:
    st.subheader("数据与模型")
    if not model_dirs:
        st.info("还没有训练产物。先跑：\n\n"
                "`python ml/build_dataset.py --traces \"traces/probe_*.csv\"`\n\n"
                "`python ml/train_predictor.py --data ml/artifacts/dataset.csv --split trace`")
    else:
        metrics = metrics_of(model_dir)
        if not metrics:
            st.warning("该模型目录下没有 metrics.json")
        else:
            st.subheader("模型 vs 基线（各 fold 平均）")
            rows = []
            for name, v in metrics.get("models", {}).items():
                rows.append({
                    "模型": name,
                    "AUC": v.get("auc_mean"),
                    "F1": v.get("f1_mean"),
                    "Recall": v.get("recall_mean"),
                    "PR-AUC": v.get("pr_auc_mean"),
                })
            st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)

            fig = fig_metric_bars(metrics)
            if fig is not None:
                st.plotly_chart(fig, width="stretch")

            lead = metrics.get("lead_time_s")
            quiet = []
            for f in metrics.get("folds", []):
                if f.get("quiet"):
                    for m in ("rule", "logreg", "hgb"):
                        src = f.get(m) or f["baselines"].get(m)
                        if src:
                            quiet.append({"trace": f["fold"], "模型": m,
                                          "误报/分钟": src.get("alarms_per_min")})
            cc1, cc2 = st.columns([1, 1])
            with cc1:
                st.markdown("**预测提前量**")
                if lead:
                    st.metric("中位数", f"{lead.get('median')} s")
                    st.caption(f"P90 {lead.get('p90')} s ｜ 事件数 {lead.get('n_events')}")
                else:
                    st.caption("该划分下没有统计到提前量")
            with cc2:
                st.markdown("**静默 trace 的误报率**")
                if quiet:
                    st.dataframe(pd.DataFrame(quiet), width="stretch", hide_index=True)
                else:
                    st.caption("本次划分没有静默 trace（建议下次采 2 条全程良好的）")

            sweep_csv = ROOT / "analysis" / "threshold_sweep.csv"
            scenario_csv = ROOT / "analysis" / "scenario_metrics.csv"
            if sweep_csv.is_file():
                st.markdown("---")
                st.subheader("离线阈值扫描（`analysis/`）")
                sw = pd.read_csv(sweep_csv)
                sel_model = st.selectbox("扫描模型", sorted(sw["model"].unique()),
                                         key="sweep_model")
                sub = sw[sw["model"] == sel_model]
                st.dataframe(sub, width="stretch", hide_index=True)
                img = ROOT / "analysis" / "threshold_sweep.png"
                if img.is_file():
                    st.image(str(img), width="stretch")
                rates = pd.to_numeric(sub["quiet_alarms_mean_per_min"], errors="coerce")
                ok = sub[rates <= 0.5]
                if not ok.empty:
                    best = ok.sort_values("recall", ascending=False).iloc[0]
                    st.success(
                        f"建议阈值 {best['threshold']:.2f}：静默误报 "
                        f"{best['quiet_alarms_mean_per_min']:.2f} 次/分，"
                        f"召回 {best['recall']:.3f}，提前量中位 {best['lead_median_s']} s")
                if scenario_csv.is_file():
                    with st.expander("分场景指标（scenario_metrics.csv）"):
                        st.dataframe(pd.read_csv(scenario_csv), width="stretch", hide_index=True)
                st.caption("生成命令：`python ml/analyze_thresholds.py --data data --out analysis`")

            imgs = st.columns(2)
            for col, fname, title in ((imgs[0], "roc_pr.png", "ROC / PR 曲线"),
                                      (imgs[1], "timeseries.png", "预测概率 vs 真实恶化")):
                p = Path(model_dir) / fname
                with col:
                    st.markdown(f"**{title}**")
                    if p.is_file():
                        st.image(str(p), width="stretch")
                    else:
                        st.caption("未生成该图（训练时加了 --no-plot？）")

    st.markdown("---")
    st.subheader("数据总览：覆盖与质量")
    man = manifest_df(traces_dir)
    if not man.empty:
        st.subheader("采集记账表（manifest.csv）")
        st.dataframe(man, width="stretch", hide_index=True)
        if "obstacle" in man.columns:
            st.markdown("**场景覆盖**")
            cov = man.groupby("obstacle").size().reset_index(name="条数")
            st.dataframe(cov, width="stretch", hide_index=True)
            goods = int((man["obstacle"] == "none").sum()) if "obstacle" in man else 0
            if goods < 2:
                st.warning("全程良好（obstacle=none）的 trace 少于 2 条：模型误报率会高估自己，建议补采。")
    elif trace_files:
        st.info("没有 manifest.csv，直接从 CSV 估算统计：")
        rows = []
        for f in trace_files:
            df = load_trace_df(f)
            rows.append({
                "trace": Path(f).stem,
                "时长(s)": round(float(df["t_s"].iloc[-1]), 1),
                "收包率": round(float(1 - df["lost"].mean()), 4),
                "RTT中位(ms)": round(float(np.nanmedian(df["rtt_ms"])), 1),
                "RTT P95(ms)": round(float(np.nanpercentile(df["rtt_ms"], 95)), 1),
                "RSSI中位(dBm)": round(float(np.nanmedian(df["rssi_dbm"])), 1),
            })
        st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
    else:
        st.info("还没有数据。")

    st.markdown("---")
    st.markdown("**数据规模估算**")
    if trace_files:
        total_s = 0.0
        total_n = 0
        for f in trace_files:
            df = load_trace_df(f)
            total_s += float(df["t_s"].iloc[-1])
            total_n += len(df)
        st.markdown(f"- 共 {len(trace_files)} 条，合计 {total_s/60:.1f} 分钟，{total_n} 个包；"
                    f"约 {total_n/20/0.2:.0f} 个滑窗样本（20 Hz、步长 0.2 s）")

    join_csv = ROOT / "analysis" / "video_link_join.csv"
    join_json = ROOT / "analysis" / "video_link_join.json"
    st.markdown("---")
    st.subheader("视频与链路对齐（CamStream）")
    if join_csv.is_file():
        jd = pd.read_csv(join_csv, encoding="utf-8-sig")
        t = (jd["sec_wall_ms"] - jd["sec_wall_ms"].min()) / 1000.0
        fig = make_subplots(specs=[[{"secondary_y": True}]])
        fig.add_trace(go.Scatter(x=t, y=jd["video_mbps"], name="视频 Mbps",
                                 line=dict(color=ORANGE, width=1.6)), secondary_y=False)
        fig.add_trace(go.Scatter(x=t, y=jd["link_loss_rate"], name="链路丢包率",
                                 line=dict(color=TEAL, width=1.4)), secondary_y=True)
        fig.update_yaxes(title_text="Mbps", secondary_y=False)
        fig.update_yaxes(title_text="丢包率", secondary_y=True)
        fig.update_xaxes(title_text="时间 (s)")
        fig.update_layout(height=320, margin=dict(l=10, r=10, t=30, b=10),
                          legend=dict(orientation="h", yanchor="bottom", y=1.02),
                          hovermode="x unified")
        st.plotly_chart(fig, width="stretch")
        if join_json.is_file():
            js = json.loads(join_json.read_text(encoding="utf-8"))
            st.caption(f"视频均值 {js.get('video_mbps_mean')} Mbps / {js.get('video_fps_mean')} fps；"
                       f"与链路丢包相关系数 {js.get('corr_video_mbps_vs_link_loss')}；"
                       f"共 {js.get('seconds')} 秒。")
        with st.expander("逐秒对齐表"):
            st.dataframe(jd, width="stretch", hide_index=True)
    else:
        st.caption("还没有对齐数据。命令："
                   "`python tools/join_video_link.py --rtp captures/rtp_x/frames.csv "
                   "--timeline runtime/p2_*.jsonl --out analysis`")

# ---------------- Tab 6: 演示脚本
with tabs[5]:
    st.markdown(
        """
### 60 秒讲法

1. **问题**：巡检机器人靠无线链路，网络一差，画质和时延都保不住；传统做法是卡了再降，掉的那一下必然丢帧。
2. **装置**：一块 STM32MP257 板端节点（20 Hz UDP 探测 + 可控打流），配 2.4 GHz WiFi 和板端 `netem` 注入，同一链路条件可以反复复现。
3. **方法**：用过去 2 秒的 RTT/丢包/RSSI 预测未来 1 秒是否恶化；调度器据此提前降档，升档带滞回。
4. **证据**：12 条实测 trace、19,335 个样本；断连场景 AUC 0.96，提前量中位 4.4 秒；阈值 0.50 时静默误报 0.38 次/分。
5. **边界**：预测平均 AUC 与规则基线持平，策略收益目前是样本内回放，实链对照在下一阶段补——这一点我们主动写明。

### 现场操作顺序

1. **总览**：先指架构图，讲“端 → 链路 → 预测 → 调度 → 日志”闭环，再指四个数字；
2. **链路证据**：选 `wall_5m`（隔墙，RTT 台阶）与 `good_desk`（平稳）作对比，指出橙色背景前的预测抬头与提前量；
3. **决策解释**：选 wall_5m 的 hysteresis 日志，指一次“预测 0.88 → 降档”的记录，念出 `act_reason` 与 `why`；
4. **策略对照**：讲静默误降从 0.41 降到 0.02，同时承认切换变多、实链未验；
5. **数据与模型**：指 12 条 trace 的覆盖与留一指标，说明图表都能从仓库数据复现。

### 评委可能追问

| 问题 | 回答要点 |
|---|---|
| 预测准吗？ | 断连 0.96，平均与规则持平；价值在提前量和低误报，不在“更准的模型”。 |
| 阈值怎么定的？ | 留一样本外扫描，约束静默误报 ≤0.5 次/分取最高召回；0.45~0.50 都可用。 |
| 和已有方案的区别？ | 真实链路可复现 + 预测前馈 + 决策日志可复核，不是又一个大屏。 |
| 数据是不是自造的？ | 12 条真实 WiFi 采集，带距离/遮挡/注入参数；注入与合成只用于扩增和联调。 |
| 局限？ | 类 URLLC 的 WiFi，不是 5G 专网；单机器人；策略收益待实链对照。 |

### 不做什么

- 不手工补数：所有曲线从 `data/`、`runtime/`、`analysis/` 现算；
- 不在评委面前演示调参：所有参数已冻结在仓库里，现场只切换预置日志与 trace。
"""
    )
