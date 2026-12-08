"""入场形态、止损、止盈、仓位上限、最小价位（终端版方案 5.3、8.2、8.4）。

做多做空共用一套规则：做空时把价格取负、高低互换（"翻成做多来算"），算完再翻回来。
所以下面的说明都按做多写：支撑在下、阻力在上、止损在入场下方。

三种入场形态（P0 规格第 11 问）各分几档，倾向决定认到哪一档（`stance.py`）：
- 回踩不破（限价单）：收盘下方 1 个 ATR 内有支撑（任一种关键位），最近 3 根的最低价碰到过支撑附近（0.25 个 ATR 内）。
  A：最近 3 根收盘都没破支撑，这一根偏多且收在上三分之一；B：没破、这一根不偏空；C：只有这一根碰到、收在支撑上方。
  限价挂在支撑上方 0.1 个 ATR（不高于收盘），保护位 = 支撑。
- 放量突破（突破单）：关键位 = 最近确认的摆动高点。
  A：这一根收盘从下方越过关键位、放量、收在上三分之一；B：越过、收在上三分之一且量不萎缩，或放量且收在上半部。
  突破单挂在这一根最高价上方一个最小价位（等下一根继续往上才成交），保护位 = 关键位（原来的阻力变支撑）。
  C：还没越过、收盘离关键位不到 1 个 ATR、波动没在扩张：突破单挂在关键位上方一个最小价位，保护位 = 下方最近的支撑。
- 强势放量（市价单，以收盘为参考）：A：这一根强、偏多、放量，上方 1 个 ATR 内没有前高；
  B：强但量持平，或中等但放量，上方 0.5 个 ATR 内没有前高。保护位 = 这一根的最低价。
- D（只有极度激进认）：顺着趋势按收盘价进，保护位 = 下方 3 个 ATR 内最近的支撑，没有就按 2 个 ATR。

止损 = min(保护位 − 0.5 个 ATR, 入场 − 1 个 ATR)：保护位再让出半个平均波幅，且至少一个平均波幅（日线一天的正常波动），
免得被正常的波动扫掉。止盈 = 入场上方最近的前高（摆动高点或 250 根内最高）；没有时按最近一段上涨的高度量出去
（最近的摆动高点 − 它之前的摆动低点，从入场往上加）。整数关口和均线不当止盈位：它们是参考，不是结构。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import pandas as pd

from ...markets import Symbol
from ..features.kline import KlineFeatures, Level, Snapshot

TRIGGER_BARS = 5        # 挂单后最多等 5 根还没成交就作废（方案 5.5 的 N）
HOLD_BARS = 20          # 成交后最多拿 20 根，没碰到止损止盈就按收盘了结（方案 5.5 的 M）
SUPPORT_ZONE_ATR = 1.0
TEST_ATR = 0.25
HOLD_LOOKBACK = 3
LIMIT_ABOVE_ATR = 0.1
STOP_PAD_ATR = 0.5
MIN_STOP_ATR = 1.0
APPROACH_ATR = 1.0
CLEAR_RES_ATR = 1.0
CLEAR_RES_ATR_B = 0.5
D_SUPPORT_ATR = 3.0
D_FALLBACK_ATR = 2.0

SETUP_PRIORITY = {"pullback_hold": 0, "volume_breakout": 1, "strong_expanding": 2}
ORDER_TYPE = {"pullback_hold": "limit", "volume_breakout": "breakout", "strong_expanding": "market"}

# 港交所旧的最小价位表（2025-08 起分阶段缩小，这张表只在从数据里推断不出时用）
_HK_TABLE = [(0.25, 0.001), (0.5, 0.005), (10, 0.01), (20, 0.02), (100, 0.05), (200, 0.1), (500, 0.2),
             (1000, 0.5), (2000, 1.0), (5000, 2.0), (float("inf"), 5.0)]
_HK_CANDIDATES = (5.0, 2.0, 1.0, 0.5, 0.2, 0.1, 0.05, 0.02, 0.01, 0.005, 0.002, 0.001)


def _hk_table_tick(price: float) -> float:
    for upper, tick in _HK_TABLE:
        if price < upper:
            return tick
    return 5.0


def tick_size(sym: Symbol, df: pd.DataFrame) -> float:
    """最小价位。A 股股票 0.01、基金 0.001；美股 1 美元以上 0.01、以下 0.0001；港股按最近 20 根的原始价格推断：
    取不超过旧价位表、又能整除全部价格的最大一档（新规只会缩小价位，所以不会超过旧表）。"""
    last = float(df["close"].iloc[-1]) if len(df) else 0.0
    if sym.market == "CN":
        return 0.001 if sym.kind == "etf" else 0.01
    if sym.market == "US":
        return 0.01 if last >= 1 else 0.0001
    cap = _hk_table_tick(last)
    cols = [c for c in ("raw_open", "raw_high", "raw_low", "raw_close") if c in df]
    if not cols or len(df) == 0:
        return cap
    vals = df[cols].tail(20).to_numpy(dtype=float).ravel()
    vals = vals[(vals > 0) & pd.notna(vals)]
    if len(vals) == 0:
        return cap
    for tick in _HK_CANDIDATES:
        if tick > cap + 1e-12:
            continue
        q = vals / tick
        if (abs(q - q.round()) < 1e-6).all():
            return tick
    return cap


def decimals(tick: float) -> int:
    return max(0, -math.floor(math.log10(tick) + 1e-9)) if tick > 0 else 2


def fmt(price: float | None, tick: float) -> str:
    return "—" if price is None else f"{price:.{decimals(tick)}f}"


def _floor(x: float, tick: float) -> float:
    return round(math.floor(x / tick + 1e-9) * tick, decimals(tick) + 2)


def _ceil(x: float, tick: float) -> float:
    return round(math.ceil(x / tick - 1e-9) * tick, decimals(tick) + 2)


@dataclass(frozen=True)
class Setup:
    id: str             # pullback_hold / volume_breakout / strong_expanding
    grade: str          # A / B / C / D
    direction: str      # long / short
    order_type: str     # limit / breakout / market
    entry: float        # 真实价格（已按最小价位取整）
    protect: float      # 保护位（真实价格）
    protect_label: str
    note: str           # 为什么认定（给人看的）


@dataclass
class Plan:
    setup: Setup
    direction: str
    order_type: str
    entry: float
    stop_loss: float
    take_profit: float
    rr_ratio: float
    position_size_pct: float
    risk_pct: float
    stop_distance_pct: float
    basis: dict = field(default_factory=dict)

    def public(self) -> dict:
        return {"direction": self.direction, "order_type": self.order_type, "entry": self.entry,
                "stop_loss": self.stop_loss, "take_profit": self.take_profit, "rr_ratio": self.rr_ratio,
                "position_size_pct": self.position_size_pct, "risk_pct": self.risk_pct,
                "setup": {"id": self.setup.id, "grade": self.setup.grade}, "basis": dict(self.basis)}


class _View:
    """翻成做多的视角：做空时价格取负、高低互换、前高前低互换。"""

    def __init__(self, feats: KlineFeatures, snap: Snapshot, direction: str) -> None:
        self.s = 1.0 if direction == "long" else -1.0
        self.f, self.snap, self.t = feats, snap, snap.t
        if self.s > 0:
            self.o, self.h, self.l, self.c = feats.o, feats.h, feats.l, feats.c
        else:
            self.o, self.h, self.l, self.c = -feats.o, -feats.l, -feats.h, -feats.c
        bar = snap.bar
        self.cp = bar.close_pos if self.s > 0 else 1 - bar.close_pos
        flip = {"bull": "bear", "bear": "bull", "neutral": "neutral"}
        self.bias = bar.bias if self.s > 0 else flip[bar.bias]
        kind_flip = {"prev_high": "prev_low", "prev_low": "prev_high"}
        self.levels: list[tuple[float, str, Level]] = [
            (self.s * lv.price, lv.kind if self.s > 0 else kind_flip.get(lv.kind, lv.kind), lv) for lv in snap.levels]

    def swings(self, highs: bool, count: int) -> list[tuple[int, float]]:
        real_highs = highs if self.s > 0 else not highs
        arr = self.f.h if real_highs else self.f.l
        return [(i, self.s * float(arr[i])) for i in self.f.confirmed(self.t, real_highs, count)]

    def real(self, x: float) -> float:
        return self.s * x


def find_setups(feats: KlineFeatures, snap: Snapshot, direction: str, tick: float) -> list[Setup]:
    """这一根收盘时，按规则能认出的全部入场形态（各档都列出来，倾向在外面挑）。"""
    v = _View(feats, snap, direction)
    t, atr = v.t, snap.atr
    c = float(v.c[t])
    out: list[Setup] = []

    def add(sid: str, grade: str, entry_l: float, protect_l: float, label: str, note: str) -> None:
        if sid == "pullback_hold":
            entry_l = _floor(entry_l, tick)
        elif sid == "volume_breakout":
            entry_l = _ceil(entry_l, tick)
        out.append(Setup(sid, grade, direction, ORDER_TYPE[sid], v.real(entry_l), v.real(protect_l), label, note))

    supports = sorted([(p, lv) for p, kind, lv in v.levels if p <= c], key=lambda x: -x[0])
    struct_above = sorted(p for p, kind, lv in v.levels if p > c and kind == "prev_high")

    # 回踩不破
    if snap.cycle_position != "reversal_watch" and supports and t >= 1:
        S, lv = supports[0]
        if c - S <= SUPPORT_ZONE_ATR * atr:
            lo = slice(max(0, t - HOLD_LOOKBACK + 1), t + 1)
            tested = float(v.l[lo].min()) <= S + TEST_ATR * atr
            held = bool((v.c[lo] >= S).all())
            strong_close = v.bias == "bull" and v.cp >= 2 / 3
            entry = min(c, S + LIMIT_ABOVE_ATR * atr)
            if tested and held and strong_close:
                add("pullback_hold", "A", entry, S, lv.label, f"最近 {HOLD_LOOKBACK} 根回踩到{lv.label}附近没有收破，这一根收在高位")
            elif tested and held and v.bias != "bear":
                add("pullback_hold", "B", entry, S, lv.label, f"最近 {HOLD_LOOKBACK} 根回踩到{lv.label}附近没有收破，但这一根没收在高位")
            elif float(v.l[t]) <= S + TEST_ATR * atr and c >= S:
                add("pullback_hold", "C", entry, S, lv.label, f"这一根刚碰到{lv.label}附近，还没经过几根确认")

    # 放量突破
    highs = v.swings(True, 1)
    if highs and t >= 1 and snap.cycle_position != "reversal_watch":
        K = highs[-1][1]
        c1 = float(v.c[t - 1])
        vol = snap.volume_state
        if c1 <= K < c:
            entry = float(v.h[t]) + tick
            if vol == "expanding" and v.cp >= 2 / 3:
                add("volume_breakout", "A", entry, K, "突破的前高", "这一根放量收过了最近的摆动高点，收在高位；等下一根越过这一根的最高价才成交")
            elif (vol != "shrinking" and v.cp >= 2 / 3) or (vol == "expanding" and v.cp >= 0.5):
                add("volume_breakout", "B", entry, K, "突破的前高", "这一根收过了最近的摆动高点，但量能或收盘位置差一些")
        elif c < K and K - c <= APPROACH_ATR * atr and snap.volatility_state != "expanding":
            if supports:
                P, plv = supports[0]
                plabel = plv.label
            else:
                P, plabel = float(v.l[t]), "这一根的低点"
            add("volume_breakout", "C", K + tick, P, plabel, "离最近的摆动高点不到 1 个平均波幅，还没突破；突破单挂在它上方")

    # 强势放量
    if v.bias == "bull":
        q, vol = snap.bar.quality, snap.volume_state
        near_a = [p for p in struct_above if p - c < CLEAR_RES_ATR * atr]
        near_b = [p for p in struct_above if p - c < CLEAR_RES_ATR_B * atr]
        low = float(v.l[t])
        if q == "strong" and vol == "expanding" and not near_a:
            add("strong_expanding", "A", c, low, "这一根的低点", "这一根实体大、收在高位、放量，上方 1 个平均波幅内没有前高")
        elif ((q == "strong" and vol == "normal") or (q == "medium" and vol == "expanding")) and not near_b:
            add("strong_expanding", "B", c, low, "这一根的低点", "这一根偏强，量能或实体差一些")

    # D：只要算得出三个价
    near_sup = [(p, lv) for p, lv in supports if c - p <= D_SUPPORT_ATR * atr]
    if near_sup:
        P, plv = near_sup[0]
        add("strong_expanding", "D", c, P, plv.label, "按规则顺着趋势以收盘价为参考进场")
    else:
        add("strong_expanding", "D", c, c - D_FALLBACK_ATR * atr, "收盘下方 2 个平均波幅",
            "按规则顺着趋势以收盘价为参考进场（下方近处没有支撑）")

    grade_order = {"A": 0, "B": 1, "C": 2, "D": 3}
    out.sort(key=lambda s: (grade_order[s.grade], SETUP_PRIORITY[s.id]))
    return out


def build_plan(feats: KlineFeatures, snap: Snapshot, setup: Setup, tick: float, risk_pct: float) -> Plan | None:
    """按形态算止损、止盈、盈亏比、仓位上限。算不出（没有止盈位、止损不合理）时返回 None。"""
    direction = setup.direction
    v = _View(feats, snap, direction)
    atr = snap.atr
    entry_l = v.s * setup.entry
    protect_l = v.s * setup.protect
    stop_l = _floor(min(protect_l - STOP_PAD_ATR * atr, entry_l - MIN_STOP_ATR * atr), tick)

    above = sorted((p, lv) for p, kind, lv in v.levels if kind == "prev_high" and p > entry_l)
    if above:
        tp_l, tp_lv = above[0]
        tp_basis = f"入场{'上' if direction == 'long' else '下'}方最近的{'前高' if direction == 'long' else '前低'}：{tp_lv.label}"
    else:
        highs = v.swings(True, 1)
        if not highs:
            return None
        ih, hp = highs[-1]
        lows_before = [(i, p) for i, p in v.swings(False, 6) if i < ih]
        if not lows_before:
            return None
        leg = hp - lows_before[-1][1]
        if leg <= 0:
            return None
        tp_l = entry_l + leg
        tp_basis = (f"入场{'上' if direction == 'long' else '下'}方没有{'前高' if direction == 'long' else '前低'}，"
                    f"按最近一段{'上涨' if direction == 'long' else '下跌'}的幅度 {fmt(leg, tick)} 量出去")
    tp_l = _floor(tp_l, tick)
    if not (stop_l < entry_l < tp_l):
        return None
    entry, stop, tp = v.real(entry_l), v.real(stop_l), v.real(tp_l)
    if stop <= 0 or tp <= 0 or entry <= 0:
        return None
    risk_per = entry_l - stop_l
    rr = round((tp_l - entry_l) / risk_per, 2)
    dist_pct = risk_per / abs(entry_l) * 100
    pos = round(min(100.0, risk_pct / dist_pct * 100), 1)
    side = "下" if direction == "long" else "上"
    entry_basis = {
        "limit": f"{setup.note}；限价挂在{setup.protect_label} {fmt(setup.protect, tick)} {'上' if direction == 'long' else '下'}方 0.1 个平均波幅（不超过收盘价）",
        "breakout": f"{setup.note}；突破单 {fmt(entry, tick)}",
        "market": f"{setup.note}；以最后收盘价 {fmt(entry, tick)} 为参考，下一根开盘按市价",
    }[setup.order_type]
    basis = {
        "entry": entry_basis,
        "stop_loss": f"保护位（{setup.protect_label} {fmt(setup.protect, tick)}）{side}方再让 0.5 个平均波幅，且离入场至少 1 个平均波幅"
                     f"（ATR {fmt(atr, tick)}）",
        "take_profit": f"{tp_basis}（{fmt(tp, tick)}）",
        "position": f"单笔风险额度 {risk_pct:g}% ÷ 止损距离 {dist_pct:.2f}% ≈ {pos:g}%（最多 100%）；"
                    "只是按你设的额度算出的上限",
    }
    return Plan(setup=setup, direction=direction, order_type=setup.order_type, entry=entry, stop_loss=stop,
                take_profit=tp, rr_ratio=rr, position_size_pct=pos, risk_pct=risk_pct,
                stop_distance_pct=round(dist_pct, 3), basis=basis)


def trend_direction(trend: str) -> str:
    return {"up": "long", "down": "short"}.get(trend, "none")


@dataclass
class Choice:
    setup: Setup | None         # 用的形态：倾向认的那个；都不认时是算得出三个价的第一个（给草案用）
    plan: Plan | None
    accepted: bool              # 倾向认不认这个形态
    candidates: list[Setup]


def choose(feats: KlineFeatures, snap: Snapshot, direction: str, stance, tick: float, risk_pct: float) -> Choice:
    """按倾向挑形态：先找倾向认的、算得出三个价、盈亏比够下限的；没有就退一步，找倾向认的、算得出三个价的
    （闸门二会写明盈亏比不够）；倾向都不认时，挑算得出三个价的第一个，只给草案用。"""
    cands = find_setups(feats, snap, direction, tick)
    accepted: list[tuple[Setup, Plan]] = []
    for s in cands:
        if stance.accepts(s.grade, snap.confidence, snap.cycle_position):
            p = build_plan(feats, snap, s, tick, risk_pct)
            if p is not None:
                if p.rr_ratio >= stance.min_rr:
                    return Choice(s, p, True, cands)
                accepted.append((s, p))
    if accepted:
        return Choice(accepted[0][0], accepted[0][1], True, cands)
    for s in cands:
        p = build_plan(feats, snap, s, tick, risk_pct)
        if p is not None:
            return Choice(s, p, False, cands)
    return Choice(None, None, False, cands)


def plan_for_stats(feats: KlineFeatures, t: int, direction: str, stance, tick: float, risk_pct: float) -> Plan | None:
    """形态统计用：第 t 根收盘时，除了证据和"不来回翻"以外的闸门全过，才算出了一份计划。"""
    snap = feats.snapshot(t)
    if trend_direction(snap.trend) != direction or snap.confidence < stance.min_confidence:
        return None
    ch = choose(feats, snap, direction, stance, tick, risk_pct)
    if not ch.accepted or ch.plan is None or ch.plan.rr_ratio < max(stance.min_rr, 1.0):
        return None
    return ch.plan
