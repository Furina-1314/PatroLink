#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""三种确定性调度策略：输入一个 tick 的链路观测，输出动作。纯逻辑，不碰 socket 和文件，回放与在线共用。

档位（与 tools/board_node.py 的 tier 指令同一张表）：
    L0 约 4 Mbps → L1 约 3 Mbps → L2 约 2 Mbps → L3 约 1 Mbps（保底档）；另有"暂停"（停发码流）。

三种策略共享的执行规则：
    - 降档（downscale）一次只降一档，立即生效，并清零连续计数；已在 L3 则保持；
    - skip_upload 只在断连时用；链路不再断连后，按当前档重启码流；
    - 升档用 keep 配合（act_name 仍是 keep，exec_switched 记 1），每次只升一档，
      且距上次切换至少停留 min_dwell_ticks 个 tick。
三种策略只差两处：
    rule        降档只看实测：RTT 中位 > 80 ms 或丢包 ≥ 3%；升档要 zone==good 连续 2 个 tick
    lookahead   在 rule 之上，预测概率 ≥ 阈值也降档（reason 优先记 pred_degrade_<p>）；升档同 rule
    hysteresis  降档同 lookahead；升档另外要求连续 2 个 tick 低风险（p < 0.40 且 zone==good）
消融对应：rule = 去预测，lookahead = 去滞回，hysteresis = 完整方案。
"""
from __future__ import annotations

import math
from dataclasses import dataclass

FRAG_SIZE, FRAG_HDR_SIZE = 1200, 8          # 模拟码流每个 UDP 包的字节数，同 tools/pc_collect.py
TIER_MBPS = (4.0, 3.0, 2.0, 1.0)            # 档位 0–3 的线路码率
TIER_KB = (FRAG_SIZE - FRAG_HDR_SIZE) / 1024.0                       # 每帧的内容量：正好一个包
TIER_FPS = tuple(mbps * 1e6 / 8.0 / FRAG_SIZE for mbps in TIER_MBPS)  # 每档的帧率，算式同 pc_collect.parse_load("<n>mbps")
FLOOR = len(TIER_MBPS) - 1                  # 保底档
POLICIES = ("rule", "lookahead", "hysteresis")

DEFAULT_THRESHOLD = 0.50                    # 运行时判定阈值；依据 analysis/README.md，不用模型包里的 0.339
LOW_RISK = 0.40                             # hysteresis 升档要求的"低风险"上限
GOOD_RTT_MS, GOOD_LOSS = 50.0, 0.01         # zone = good
BAD_RTT_MS, BAD_LOSS = 80.0, 0.03           # zone = bad，同时也是 rule 的降档条件
MIN_DWELL_TICKS = 5                         # 升档前的最小停留（1 秒一个 tick，即 5 秒）
GOOD_TICKS = 2                              # 升档前要求连续良好的 tick 数


def tier_params(level: int) -> dict:
    """某一档的码流参数（写进 act_params）。"""
    return {"tier": level, "kb": round(TIER_KB, 5), "fps": round(TIER_FPS[level], 3)}


def zone_of(rtt_med: float, loss: float, link_down: bool = False) -> str:
    """链路三档：good = RTT 中位 < 50 ms 且丢包 < 1%；bad = RTT 中位 > 80 ms 或丢包 ≥ 3% 或断连；其余 warn。"""
    if link_down:
        return "bad"
    has_rtt = not math.isnan(rtt_med)
    if has_rtt and rtt_med < GOOD_RTT_MS and loss < GOOD_LOSS:
        return "good"
    if (has_rtt and rtt_med > BAD_RTT_MS) or loss >= BAD_LOSS:
        return "bad"
    return "warn"


def risk_of(p: float) -> int:
    """风险等级：p < 0.4 低（0），0.4 ≤ p < 0.7 中（1），≥ 0.7 高（2）。"""
    return 0 if p < 0.4 else 1 if p < 0.7 else 2


@dataclass
class Observation:
    """一个 tick 上调度器能看到的东西：都来自此刻之前的探测行。"""
    rtt_med: float
    rtt_p95: float
    rtt_std: float
    loss: float
    p: float | None = None            # 模型给出的未来 1 s 恶化概率；rule 策略恒为 None
    link_down: bool = False           # 超过约定秒数没有收到任何探测回包
    down_for_s: float = 0.0           # 断连已经持续多少秒

    @property
    def zone(self) -> str:
        return zone_of(self.rtt_med, self.loss, self.link_down)


@dataclass
class Decision:
    act_name: str
    tier: int | None                  # 这个动作之后所在的档；None 表示暂停
    switched: bool                    # 码流状态是否变了（降档、升档、暂停、重启）
    reason: str                       # act_reason 标签
    why: str                          # 给人看的一句话

    @property
    def params(self) -> dict:
        """act_params：带档位的动作写档位和码流参数，其余写 {}。"""
        if self.act_name == "downscale" or (self.act_name == "keep" and self.switched):
            return tier_params(self.tier)
        return {}


def _link_text(obs: Observation) -> str:
    rtt = "—" if math.isnan(obs.rtt_med) else "%.1f ms" % obs.rtt_med
    return "RTT 中位 %s，丢包 %.1f%%" % (rtt, 100.0 * obs.loss)


class Scheduler:
    """一个策略实例的逐 tick 状态机：当前档、暂停标志、上次切换的时刻、两个连续计数。"""

    def __init__(self, policy: str, threshold: float = DEFAULT_THRESHOLD,
                 min_dwell_ticks: int = MIN_DWELL_TICKS, good_ticks: int = GOOD_TICKS):
        if policy not in POLICIES:
            raise ValueError("未知策略 %r，可选：%s" % (policy, " / ".join(POLICIES)))
        self.policy, self.threshold = policy, float(threshold)
        self.min_dwell_ticks, self.good_ticks = int(min_dwell_ticks), int(good_ticks)
        self.tier, self.paused = 0, False
        self.tick_id, self.last_switch_tick = -1, -int(min_dwell_ticks)
        self.good_streak = self.low_streak = 0

    @property
    def state(self):
        """当前码流状态：档位 0–3，或 None（暂停）。"""
        return None if self.paused else self.tier

    def trigger(self, obs: Observation):
        """降档条件。返回 (reason 标签, 说明) 或 None。"""
        if self.policy != "rule" and obs.p is not None and obs.p >= self.threshold:
            return ("pred_degrade_%.2f" % obs.p,
                    "预测未来 1 s 恶化的概率 %.2f ≥ 阈值 %.2f（%s）" % (obs.p, self.threshold, _link_text(obs)))
        rtt_bad = not math.isnan(obs.rtt_med) and obs.rtt_med > BAD_RTT_MS
        loss_bad = obs.loss >= BAD_LOSS
        # 两个都超时，记超出比例更大的那个
        if rtt_bad and (not loss_bad or obs.rtt_med / BAD_RTT_MS >= obs.loss / BAD_LOSS):
            return ("rtt_%.1f_hold" % obs.rtt_med,
                    "RTT 中位 %.1f ms > %.0f ms（丢包 %.1f%%）" % (obs.rtt_med, BAD_RTT_MS, 100.0 * obs.loss))
        if loss_bad:
            return ("loss_%.3f_hold" % obs.loss,
                    "丢包 %.1f%% ≥ %.0f%%（%s）" % (100.0 * obs.loss, 100.0 * BAD_LOSS, _link_text(obs)))
        return None

    def decide(self, obs: Observation) -> Decision:
        self.tick_id += 1
        zone = obs.zone
        # 连续计数：断连时清零
        if obs.link_down:
            self.good_streak = self.low_streak = 0
        else:
            self.good_streak = self.good_streak + 1 if zone == "good" else 0
            low = obs.p is not None and obs.p < LOW_RISK and zone == "good"
            self.low_streak = self.low_streak + 1 if low else 0

        # 1) 断连：skip_upload 只在这里用
        if obs.link_down:
            return self._emit("skip_upload", None, "link_lost_hold",
                              "已 %.0f 秒没有任何探测回包，链路断开 → 暂停上传" % obs.down_for_s)
        # 2) 暂停中，链路不再断连：按当前档重启
        if self.paused:
            return self._emit("keep", self.tier, "link_recovered",
                              "链路恢复（回包重新到达）→ 按当前档 L%d 重启码流（约 %g Mbps）"
                              % (self.tier, TIER_MBPS[self.tier]))
        # 3) 降档：只降一档，已在保底档则保持
        trig = self.trigger(obs)
        if trig:
            reason, text = trig
            if self.tier < FLOOR:
                new = self.tier + 1
                return self._emit("downscale", new, reason,
                                  "%s → 降一档到 L%d（约 %g Mbps）" % (text, new, TIER_MBPS[new]))
            return self._emit("keep", self.tier, reason, "%s，但已在保底档 L%d，保持" % (text, FLOOR))
        # 4) 升档：连续良好够久，且距上次切换已满最小停留
        streak = self.low_streak if self.policy == "hysteresis" else self.good_streak
        since = self.tick_id - self.last_switch_tick
        if self.tier > 0 and streak >= self.good_ticks and since >= self.min_dwell_ticks:
            new = self.tier - 1
            how = ("链路良好且低风险（p < %.2f）已连续 %d 秒" % (LOW_RISK, streak)
                   if self.policy == "hysteresis" else "链路良好已连续 %d 秒" % streak)
            if new == 0:
                return self._emit("keep", 0, "link_good_conf_ok",
                                  "%s，距上次切换已满 %d 秒 → 升回最高档 L0（约 %g Mbps）"
                                  % (how, since, TIER_MBPS[0]))
            return self._emit("keep", new, "link_recovered",
                              "%s，距上次切换已满 %d 秒 → 升一档到 L%d（约 %g Mbps）"
                              % (how, since, new, TIER_MBPS[new]))
        # 5) 保持
        if zone == "good":
            if self.tier == 0:
                return self._emit("keep", 0, "link_good_hold", "链路良好（%s），已是最高档 L0，保持" % _link_text(obs))
            return self._emit("keep", self.tier, "link_good_hold",
                              "链路良好（%s），但升档条件未满足（连续良好 %d/%d 秒，距上次切换 %d/%d 秒）→ 暂不升档，保持 L%d"
                              % (_link_text(obs), streak, self.good_ticks, since, self.min_dwell_ticks, self.tier))
        return self._emit("keep", self.tier, "link_warn_hold",
                          "链路一般（%s），未到降档条件 → 保持 L%d" % (_link_text(obs), self.tier))

    def _emit(self, act_name: str, new_state, reason: str, why: str) -> Decision:
        switched = new_state != self.state
        if switched:
            self.last_switch_tick, self.good_streak, self.low_streak = self.tick_id, 0, 0
        if new_state is None:
            self.paused = True                   # 档位不动，恢复后按它重启
        else:
            self.paused, self.tier = False, new_state
        return Decision(act_name, new_state, switched, reason, why)
