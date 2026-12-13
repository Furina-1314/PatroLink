"""A 端现场助手。默认仅打印实验顺序，只有 tiers 和 run 会访问板子。"""
import argparse
import csv
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
SCENES = ("clean", "wall", "walk", "flap", "outage")
POLICIES = ("rule", "lookahead", "hysteresis")


def plan():
    for repeat in range(3):
        for i, scene in enumerate(SCENES):
            for j in range(3):
                yield repeat + 1, scene, POLICIES[(repeat + i + j) % 3]


def write(path, cols, rows):
    with path.open("x", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(cols)
        writer.writerows(rows)


def tiers(board_ip, out):
    sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "runtime")]
    from pc_collect import Board, Sink, FRAME_COLS
    from policies import TIER_FPS
    board = Board(board_ip, 9002)
    if not (board.call("hello") or {}).get("ok"):
        raise SystemExit("节点未应答，请同学检查节点与地址")
    sink = Sink("0.0.0.0", 9001)
    sink.start()
    results = []
    stopped = False
    try:
        for level in (0, 1, 2, 3, 2, 1, 0):
            t0 = time.time()
            reply = board.call("tier", level=level, port=9001)
            t1 = time.time()
            if not reply or not reply.get("ok") or reply.get("level") != level:
                raise SystemExit(f"L{level} 应答异常 {reply}")
            time.sleep(10)
            fps = sum(t1 + 1 <= r[0] / 1000 < t1 + 9 for r in sink.rows) / 8
            results.append((level, int(t0*1000), int(t1*1000), TIER_FPS[level], fps))
            print(f"L{level} 实收 {fps:.1f} fps，目标 {TIER_FPS[level]:.1f} fps")
    finally:
        try:
            stopped = (board.call("frames", on=False, timeout=10) or {}).get("ok")
        finally:
            sink.stop()
            write(out / "frames.csv", FRAME_COLS, sink.rows)
            write(out / "tiers.csv", ["level", "sent_ms", "ack_ms", "target_fps", "recv_fps"], results)
            if not stopped:
                print("停流未确认，请同学检查板端！")
    ids = sorted({r[1] for r in sink.rows})
    gaps = ids[-1] - ids[0] + 1 - len(ids) if ids else None
    print("接收帧号缺口", gaps, "（含无线丢包，需与板端核对）")
    if not stopped or gaps != 0 or any(abs(r[4]/r[3]-1) > 0.12 for r in results):
        raise SystemExit("切档需要复核，见原始帧和应答记录")


def candidate(path):
    import sklearn
    import numpy
    import joblib
    c = json.loads(path.read_text(encoding="utf-8"))
    model = Path(c["model"])
    if not 0 < float(c["threshold"]) < 1 or float(c["selection"]["threshold"]) != c["threshold"]:
        raise SystemExit("候选阈值与扫描记录不一致")
    if (hashlib.sha256(model.read_bytes()).hexdigest() != c["sha256"]
            or (sklearn.__version__, numpy.__version__, joblib.__version__, sys.version)
            != (c["sklearn"], c["numpy"], c["joblib"], c["python"])):
        raise SystemExit("模型或环境与训练记录不同，请使用原训练环境")
    return c


def main():
    os.chdir(ROOT)
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("action", choices=["plan", "check", "tiers", "run"], nargs="?", default="plan")
    ap.add_argument("--board", default=os.environ.get("PATROLINK_BOARD"))
    ap.add_argument("--candidate", type=Path)
    ap.add_argument("--start", type=int, default=1)
    ap.add_argument("--end", type=int, default=15)
    ap.add_argument("--duration", type=int, default=120)
    ap.add_argument("--frozen", action="store_true", help="严格按 12/13 正式配置检查或运行")
    args = ap.parse_args()
    spec = None
    if args.frozen:
        if args.action not in ("check", "run"):
            ap.error("--frozen 仅用于 check 或 run")
        import field_freeze
        spec = field_freeze.profile()
    if not 1 <= args.start <= args.end <= 45 or args.duration < 10:
        ap.error("回合编号须满足 1 ≤ start ≤ end ≤ 45，时长至少 10 秒")
    rows = list(enumerate(plan(), 1))[args.start-1:args.end]
    if args.action == "plan":
        for i, (rep, scene, policy) in rows:
            print(f"{i:02}  第{rep}轮  {scene:8} {policy}")
        return
    if args.action in ("check", "run"):
        if not args.candidate:
            ap.error("请用 --candidate 指定 prepare_field.py 产出的 candidate.json")
        if spec:
            try:
                field_freeze.verify(json.loads(args.candidate.read_text(encoding="utf-8")), args.duration, spec)
            except ValueError as exc:
                ap.error(str(exc))
        config = candidate(args.candidate)
        if args.action == "check":
            sys.path.insert(0, str(ROOT / "runtime"))
            from predictor import Predictor
            import numpy as np
            predictor = Predictor(config["model"])
            try:
                p = predictor.proba(np.full(13, np.nan))
                if not 0 <= p <= 1:
                    raise SystemExit("模型自检概率异常")
                print("候选包校验通过", config["sha256"], "阈值", config["threshold"])
            finally:
                predictor.close()
            return
    if not args.board:
        ap.error("请设置 PATROLINK_BOARD 或 --board")
    out = Path("traces") / ("field_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
    out.mkdir(parents=True)
    print("数据目录", out.resolve())
    if args.action == "tiers":
        tiers(args.board, out)
        return
    if spec:
        (out / "freeze.json").write_bytes(field_freeze.PROFILE.read_bytes())
    (out / "candidate.json").write_bytes(args.candidate.read_bytes())
    write(out / "plan.csv", ["id", "repeat", "scene", "policy", "seconds"],
          [(i, *row, args.duration) for i, row in rows])
    logs = []
    for i, (rep, scene, policy) in rows:
        label = f"r{rep}_{scene}_{i:02}"
        print(f"第 {i} 回合 {scene} / {policy}，确认相机负载与场景已复位。")
        if input("回车开始，输入 q 退出：").strip():
            break
        if spec and candidate(args.candidate) != config:
            raise SystemExit("候选包在采集中变化")
        folder = out / label
        log = folder / f"{label}_{policy}.jsonl"
        shadows = [p for p in POLICIES if p != policy]
        subprocess.run([sys.executable, "runtime/episode.py", "--mode", "online", "--board", args.board,
                        "--no-time-sync", "--duration", str(args.duration), "--policy", policy,
                        "--shadow", *shadows, "--label", label, "--run-id", label, "--out", folder,
                        "--model", config["model"], "--threshold", str(config["threshold"]),
                        *(field_freeze.runtime_args(spec) if spec else [])], check=True)
        subprocess.run([sys.executable, "scripts/validate_log.py", str(folder / "*.jsonl"), "--strict"], check=True)
        meta = json.loads(log.with_suffix(".meta.json").read_text(encoding="utf-8"))
        if spec:
            field_freeze.verify_meta(meta, spec)
        if meta["interrupted"] or not meta["executes"] or not meta["ticks"]:
            raise SystemExit(f"回合未完成，保留原始文件。请从 --start {i} 续跑")
        print("指令失败次数", meta["cmds_failed"], "请核对 labels.csv 的应答和后续收帧")
        logs.append(log)
        subprocess.run([sys.executable, "scripts/eval_episode.py", *logs, "--out", out / "summary.csv"], check=True)


if __name__ == "__main__":
    main()
