#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PatroLink 六页签演示面板，运行 python -m streamlit run panel/app.py。"""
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
sys.path.insert(0, str(ROOT / "panel"))
from evidence import load_evidence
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
    df = df.sort_values("wall_ms", kind="stable").reset_index(drop=True)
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
def load_bundle(model_path: str, version: int) -> dict:
    import joblib
    return joblib.load(model_path)


# ---------------------------------------------------------------- 计算
def trace_arrays(df: pd.DataFrame):
    return {
        "name": "panel",
        "t": df["t_s"].to_numpy(dtype=float),
        "rtt": df["rtt_ms"].to_numpy(dtype=float),
        "rssi": df["rssi_dbm"].to_numpy(dtype=float),
        "lost": df["lost"].to_numpy(dtype=int),
    }


def predict_trace(df: pd.DataFrame, bundle: dict, threshold: float):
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
        "thr": threshold,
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
    segs = (degradation_segments(pred["t"], pred["y"]) if pred is not None else
            actual_segments(t, rtt_smooth, loss_smooth, rtt_th, loss_th))

    fig = make_subplots(rows=3, cols=1, shared_xaxes=True,
                        row_heights=[0.52, 0.28, 0.20], vertical_spacing=0.06,
                        specs=[[{"secondary_y": True}], [{}], [{}]],
                        subplot_titles=("RTT 与预测概率", "RSSI", "丢包率（2s 平滑）"))
    for x0, x1 in segs:
        fig.add_vrect(x0=x0, x1=x1, fillcolor=DEGRADE_FILL, line_width=0,
                      layer="below", row=1, col=1, exclude_empty_subplots=False)
        fig.add_vrect(x0=x0, x1=x1, fillcolor=DEGRADE_FILL, line_width=0,
                      layer="below", row=2, col=1, exclude_empty_subplots=False)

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
        subplot_titles=("链路 RTT 与预测概率", "执行耗时（码流阶段为调度耗时）", "奖励 / 丢包"))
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
                                 name="执行耗时（ms）", line=dict(color=TEAL, width=1.6)),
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
POLICY_LABEL = {"rule": "规则基线", "lookahead": "一步前瞻", "hysteresis": "预测+滞回",
                "fixed": "固定 L0", "fixed_pause": "固定 L0+暂停", "no_dwell": "去最小停留",
                "no_rssi": "去 RSSI 特征"}
POLICY_COLOR = {"rule": GRAY, "lookahead": ORANGE, "hysteresis": NAVY}
POLICY_ORDER = ["fixed", "fixed_pause", "rule", "lookahead", "hysteresis", "no_dwell", "no_rssi"]


def policy_aggregate(df: pd.DataFrame) -> pd.DataFrame:
    rows = []
    groups = list(df.groupby("policy"))
    groups.sort(key=lambda kv: POLICY_ORDER.index(kv[0]) if kv[0] in POLICY_ORDER else 99)
    for name, g in groups:
        hits = float(pd.to_numeric(g["hit"], errors="coerce").fillna(0).sum())
        events = float(pd.to_numeric(g["events"], errors="coerce").fillna(0).sum())
        lead = pd.to_numeric(g["lead_median_s"], errors="coerce").dropna()
        q = g[pd.to_numeric(g["quiet"], errors="coerce") == 1]
        fd_src = q
        rows.append({
            "策略": name,
            "说明": POLICY_LABEL.get(name, name),
            "提前降档": f"{int(hits)}/{int(events)}",
            "静默误降/分": round(float(pd.to_numeric(fd_src["false_down_per_min"], errors="coerce").mean()), 3),
            "平均目标码率 Mbps": round(float(pd.to_numeric(g["wire_mbps_mean"], errors="coerce").mean()), 2),
            "切换/分": round(float(pd.to_numeric(g["switch_per_min"], errors="coerce").mean()), 2),
            "降档/分": round(float(pd.to_numeric(g["down_per_min"], errors="coerce").mean()), 2),
            "各轨迹提前量中位数的中位数 s": round(float(lead.median()), 2) if len(lead) else None,
        })
    return pd.DataFrame(rows)


def fig_policy_bars(agg: pd.DataFrame):
    fig = go.Figure()
    for col, color in (("静默误降/分", ORANGE), ("切换/分", TEAL), ("平均目标码率 Mbps", NAVY)):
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
- **策略对照**：比较提前降档、静默误降和切换频率
- **数据与模型**：数据覆盖与指标
- **演示脚本**：现场怎么说"""
    )
    with st.expander("开发设置（演示时不用改）", expanded=False):
        traces_dir = st.text_input("traces 目录", str(ROOT / "data"))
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
    archive = ROOT / "analysis" / "field_1213"
    candidates = [d for d in reversed(artifact_dirs(Path(artifacts_root)))
                  if (d / "candidate.json").is_file()]
    sources = candidates + [archive]
    labels = [f"本机候选 · {d.name}" for d in candidates] + ["仓库评估 · 12 月 13 日"]
    selected = st.selectbox("评估来源", range(len(sources)), format_func=labels.__getitem__)
    source = sources[selected]
    model_dir = source if source != archive else None
    try:
        metrics, ps, sweep, point = load_evidence(source)
    except (OSError, ValueError, KeyError, IndexError) as exc:
        st.error(f"评估数据不可用，请检查来源或切换到仓库评估。{exc}")
        st.stop()
    threshold = float(point["threshold"])
    st.caption(f"预测器按轨迹留一评估，预警阈值为 {threshold:.2f}。")
    if not model_dir:
        st.caption("仓库评估仅含统计表。运行 scripts/prepare_field.py 后可选本机候选并查看预测曲线。")

deployment = metrics["deployment"]
count = len(deployment["train_traces"])
outage = next((f["hgb"]["auc"] for f in metrics["folds"] if "outage_far" in f["fold"]), None)
outage_text = "—" if outage is None else f"{outage:.4f}"
lead_text = "—" if pd.isna(point.lead_median_s) else f"{point.lead_median_s:.1f} s"
alarm_text = f"{point.quiet_alarms_mean_per_min:.3f} 次/分"
auc_text = (f"断连 AUC {outage_text}，平均 AUC 为 HGB {metrics['models']['hgb']['auc_mean']:.4f}、"
            f"规则 {metrics['models']['rule']['auc_mean']:.4f}")
ablation_pt = ROOT / "analysis" / "ablation" / "per_trace.csv"
using_ablation = ablation_pt.is_file()
ps_view = pd.read_csv(ablation_pt) if using_ablation else ps
agg = policy_aggregate(ps_view)
if using_ablation:
    policy_kind = "离线消融（按轨迹留一）"
    policy_detail = "每次留出一条轨迹回放，用其余轨迹训练模型。切换侧栏评估来源不会改变这组对照。"
else:
    policy_kind = "样本内回放"
    policy_detail = f"使用「{labels[selected]}」的 replay.csv，在训练轨迹上回放部署模型。"
policy_thresholds = sorted(ps_view.loc[~ps_view.policy.isin(["rule", "fixed", "fixed_pause"]), "threshold"].dropna().unique())
threshold_text = "、".join(f"{v:.2f}" for v in policy_thresholds)
policy_summary = f"{policy_kind}，{ps_view['trace'].nunique()} 条轨迹，{len(agg)} 组配置"
if threshold_text:
    policy_summary += f"，预测降档阈值 {threshold_text}"
st.sidebar.caption(policy_summary)
policy_rows = agg.set_index("策略")
tradeoff = "，".join(
    f"{title} {policy_rows.loc[name, '提前降档']}"
    for name, title in (("rule", "规则"), ("lookahead", "前瞻"), ("hysteresis", "滞回"))
)
tradeoff = f"提前降档命中数 / 事件数：{tradeoff}"

tabs = st.tabs(["总览", "链路证据", "决策解释", "策略对照", "数据与模型", "演示脚本"])

# ---------------- Tab 1: 总览
with tabs[0]:
    st.subheader("链路预测与传输调度")
    st.markdown(
        "**PatroLink 根据过去 2 秒的链路观测预测未来 1 秒的恶化风险，"
        "按风险调整模拟码流档位，并记录每次决策与板端应答。**")
    arch = ROOT / "docs" / "images" / "panel-arch.png"
    if arch.is_file():
        st.image(str(arch), width="stretch")
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("实测链路 trace", f"{count} 条")
    c2.metric("断连场景 AUC", outage_text)
    c3.metric("命中事件提前量中位", lead_text)
    c4.metric(f"静默误报（阈值 {threshold:.2f}）", alarm_text)
    st.dataframe(pd.DataFrame([
        {"性质": "实测数据", "证据": f"{count} 条轨迹，{deployment['train_rows']:,} 个训练窗口"},
        {"性质": "留一评估", "证据": auc_text},
        {"性质": policy_kind, "证据": tradeoff},
    ]), width="stretch", hide_index=True)
    st.caption(f"非静默轨迹提前预警 {int(point.events_hit)}/{int(point.events_total)}。"
               "预测未来 1 秒，提前量取事件前 5 秒内首次预警到事件的距离。")

# ---------------- Tab 2: 链路证据
with tabs[1]:
    st.subheader("链路证据：一条真实 trace 与预测")
    if using_demo:
        st.warning("当前显示的是**合成演示数据**（traces/demo）——只用于预览面板；"
                   "请在开发设置中切换到实测目录。")
    if not trace_files:
        st.info("还没有采集数据。先按 `docs/03-链路与相机采集.md` 跑：\n\n"
                "`python tools/pc_collect.py run --board <板子IP>`")
    else:
        names = [Path(f).stem for f in trace_files]
        sel = st.selectbox("选择一条 trace", range(len(names)),
                           format_func=names.__getitem__)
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
                model_path = model_dir / "model.joblib"
                bundle = load_bundle(str(model_path), model_path.stat().st_mtime_ns)
            except Exception as exc:
                st.warning(f"模型加载失败：{exc}")
        pred = predict_trace(df, bundle, threshold) if bundle else None

        fig = fig_replay(df, pred, (lo, hi))
        st.plotly_chart(fig, width="stretch")

        if pred is not None:
            leads = lead_times(pred)
            m1, m2, m3 = st.columns(3)
            m1.metric("预测覆盖", f"{len(pred['t'])} 个窗口")
            m2.metric("提前量中位", f"{np.median(leads):.1f} s" if leads else "—")
            m3.metric("判定阈值", f"{pred['thr']:.2f}")
            st.caption("背景表示未来 1 秒内的恶化标签。事件前 5 秒内概率达到调度阈值才计为预警。")
        else:
            st.caption("背景依据 2 秒平滑指标。未加载候选模型，仅展示链路测量值。")
        if pred is not None:
            st.caption("此处为单条轨迹的模型回放。总览的提前量来自留一评估。")

# ---------------- Tab 3: 决策解释
with tabs[2]:
    st.subheader("决策解释：这一拍为什么切档")
    files = timeline_files()
    if not files:
        st.info("还没有时间线日志。调度器每跑一个回合写一份 `runtime/<run_id>.jsonl`"
                "（`python runtime/episode.py --trace …` 回放，或 `--mode online` 在线）；"
                "现在可以先看 `logs/sample_frames.jsonl` 的格式。")
    else:
        names = [str(Path(f).relative_to(ROOT)) for f in files]
        sel = st.radio("选择时间线日志", options=names, index=0)
        timeline_path = Path(files[names.index(sel)])
        meta_path = timeline_path.with_suffix(".meta.json")
        if meta_path.is_file():
            log_meta = json.loads(meta_path.read_text(encoding="utf-8"))
            log_threshold = log_meta.get("threshold")
            st.caption(f"日志策略 {log_meta.get('policy')} · 阈值 {log_threshold} · 模型 {log_meta.get('model_hash')}")
            if log_threshold is not None and log_threshold != threshold:
                st.warning("此日志阈值和所选评估不同，请勿混用。")
        else:
            st.caption("独立样例或未附元数据的日志，无法确认其模型与所选评估一致。")
        raw = load_timeline(str(timeline_path))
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
                peak = pd.to_numeric(ticks["pred_p_degrade_1s"], errors="coerce").max()
                c4.metric("最高 P(恶化)", "—" if pd.isna(peak) else f"{peak:.2f}")

            st.plotly_chart(fig_timeline(ticks), width="stretch")
            st.caption("码流阶段耗时为调度计算及控制指令等待时间，不能用作相机到显示的端到端时延。")
            st.caption("绿虚线 = 动作切换时刻（降档、升档、暂停、重启）；橙线 = 预测概率（右轴）。"
                       "回答“为何降级”看下面的决策表和单 tick 详情。")

            st.markdown("**决策记录**")
            dec = decision_table(ticks)
            if "act_name" in ticks.columns:
                dec = dec[switched_mask(ticks).values]
            st.dataframe(dec, width="stretch", hide_index=True)

            st.markdown("**单 tick 详情**")
            change_idx = ticks.index[switched_mask(ticks)].tolist() or [0]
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
    st.subheader(f"策略对照：{policy_kind}")
    st.caption(f"{policy_summary}。{policy_detail}")
    st.dataframe(agg, width="stretch", hide_index=True)
    st.plotly_chart(fig_policy_bars(agg), width="stretch")
    st.caption("提前降档按事件累计。码率与每分钟切换次数按轨迹等权平均，静默误降仅统计静默轨迹。")
    with st.expander("逐轨迹明细"):
        st.dataframe(ps_view, width="stretch", hide_index=True)

with tabs[4]:
    st.subheader("模型与基线（留一评估）")
    st.dataframe(pd.DataFrame(metrics["models"]).T, width="stretch")
    st.plotly_chart(fig_metric_bars(metrics), width="stretch")
    st.caption("AUC 按非静默且含两类标签的折平均。各折 F1 和召回按折内阈值计算。")
    st.subheader("候选工作点与阈值扫描")
    st.markdown(f"阈值 **{threshold:.2f}** · 窗口召回 **{point.recall:.2%}** · "
                f"提前量中位 **{lead_text}** · 静默误报均值 **{alarm_text}**")
    st.dataframe(sweep, width="stretch", hide_index=True)
    scenario_csv = source / "scenario_metrics.csv"
    if scenario_csv.is_file():
        with st.expander("分场景指标（误报列按模型包 F1 阈值统计）"):
            st.dataframe(pd.read_csv(scenario_csv), width="stretch", hide_index=True)
    for fname in ("threshold_sweep.png", "roc_pr.png", "timeseries.png"):
        if (source / fname).is_file():
            st.image(str(source / fname), width="stretch")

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
                    f"所选评估实际训练窗口数 {deployment['train_rows']:,}")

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
        f"""
### 60 秒讲法

1. **问题**：巡检设备经过遮挡区域时，链路可能出现时延和丢包。我们测量设备能提前应对多少次恶化，以及平稳时误降多少次。
2. **装置**：一块 STM32MP257 板端节点（20 Hz UDP 探测 + 可控打流），配 2.4 GHz WiFi 和板端 `netem` 注入，同一链路条件可以反复复现。
3. **方法**：用过去 2 秒的 RTT/丢包/RSSI 预测未来 1 秒是否恶化；调度器据此提前降档，升档带滞回。
4. **证据**：{count} 条轨迹、{deployment['train_rows']:,} 个窗口。{auc_text}。阈值 {threshold:.2f}，命中提前量中位 {lead_text}，静默误报均值 {alarm_text}。
5. **策略对照**：{policy_summary}。{tradeoff}。

### 现场操作顺序

1. **总览**：先指架构图，讲“端 → 链路 → 预测 → 调度 → 日志”闭环，再指四个数字；
2. **链路证据**：选 `wall_5m`（隔墙，RTT 台阶）与 `good_desk`（平稳）作对比，指出橙色背景前的预测抬头与提前量；
3. **决策解释**：核对日志来源，展示切档时的概率、动作与原因；
4. **策略对照**：比较三种策略的命中次数、静默误降和切换频率；
5. **数据与模型**：说明窗口、事件和轨迹三个统计单位的差别。

### 评委可能追问

| 问题 | 回答要点 |
|---|---|
| 预测准吗？ | {auc_text}。 |
| 阈值怎么定的？ | 静默平均误报 ≤0.5 次/分时选召回最高的阈值，本次为 {threshold:.2f}。 |
| 如何复核调档？ | 对照决策原因、板端应答与后续接收码率。 |
| 数据从哪里来？ | 预测器使用 {count} 条实测轨迹，覆盖不同距离、遮挡和人工注入的弱网条件。 |
| 现场如何对照？ | 首轮在 5 个场景中分别测试 3 种策略，每个组合运行 1 次，共 15 回合。每回合由一种策略控制模拟码流，另外两种记录影子决策。 |
"""
    )
