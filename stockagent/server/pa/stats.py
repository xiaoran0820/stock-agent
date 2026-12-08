"""撮合规则（事后跟踪和形态统计共用）、形态统计和对照（终端版方案 5.6）、下一根 / 下一段的历史频率（8.3）。

撮合规则（收盘后看日 K 判断，和回测一样不看盘中先后）：
- 市价单：下一根开盘成交。
- 限价单（做多）：开盘就在挂单价以下 → 按开盘价成交；否则最低价碰到挂单价 → 按挂单价成交。
  开盘已经跌破止损 → 作废（没触发就失效）：形态在成交前就破了。
- 突破单（做多）：开盘就在挂单价以上 → 按开盘价成交（跳空）；否则最高价碰到 → 按挂单价成交。
  没成交而最低价先碰到止损 → 作废。
- 挂单最多等 TRIGGER_BARS 根，过了没成交就到期作废。
- 成交那一根只查止损（同一根里先后不知道，按对自己不利的算），A 股当天买的不能卖，成交那一根什么都不查。
  A 股的分钟线：成交那天剩下的几根也都不查，最早下一个交易日的第一根才能卖（`days` 给每根属于哪个交易日）。
- 之后每根：开盘跳过止损 / 止盈按开盘价出；否则碰到止损按止损价出、碰到止盈按止盈价出；同一根两个都碰到按止损算。
- 成交后拿满 HOLD_BARS 根还没出场，按那一根收盘了结（到期）；A 股分钟线上那一根还在成交当天的话，推到下一个交易日的第一根。
做空完全对称（价格取负来算）。R = 计划里的入场到止损的距离；r_multiple = (出场 − 成交) ÷ R。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

from ...markets import TradingRules
from ..features.kline import KlineFeatures
from ..quant.evidence import validate_evidence
from .plan import HOLD_BARS, TRIGGER_BARS, plan_for_stats

SLIPPAGE = 0.0005           # 每边 0.05% 的滑点（和回测的默认值一样）
OOS_RATIO = 0.3             # 最后 30% 的时间算样本外
SCAN_START = 60             # 从第 60 根开始扫（60 均线有了，把握度的几项核对才齐）
FLAT_ATR = 0.1              # 下一根实体不到 0.1 个 ATR 算平
PHASE_HORIZON = 10          # 下一段：10 根以后的周期位置
MIN_SAMPLES = 30            # 预测的样本下限（和证据门槛一样是 30）
Z95 = 1.96


@dataclass
class Outcome:
    status: str                 # waiting / triggered / stopped / target / invalidated / expired
    fill_idx: int | None = None
    fill_price: float | None = None
    exit_idx: int | None = None
    exit_price: float | None = None
    exit_kind: str | None = None    # stop / target / time
    end_idx: int | None = None      # 判断到了第几根

    @property
    def closed(self) -> bool:
        return self.fill_idx is not None and self.exit_idx is not None


def simulate(o: np.ndarray, h: np.ndarray, lo: np.ndarray, c: np.ndarray, start: int, last: int, *,
             direction: str, order_type: str, entry: float, stop: float, take_profit: float,
             t_plus_1: bool = False, trigger_bars: int = TRIGGER_BARS, hold_bars: int = HOLD_BARS,
             days: np.ndarray | None = None) -> Outcome:
    """从第 start 根开始（信号那根的下一根）按撮合规则走到第 last 根。返回的价格是真实价格。
    `days`：分钟线上每根属于哪个交易日（同一天的数一样）；T+1 时成交当天剩下的都不能卖。日线不用给。"""
    s = 1.0 if direction == "long" else -1.0
    if s < 0:
        o, h, lo, c = -o, -lo, -h, -c
        entry, stop, take_profit = -entry, -stop, -take_profit

    def back(x: float | None) -> float | None:
        return None if x is None else float(s * x)

    if start > last:
        return Outcome("waiting", end_idx=last)
    fill_idx = fill = None
    for j in range(start, min(last, start + trigger_bars - 1) + 1):
        oj, hj, lj = o[j], h[j], lo[j]
        px = None
        if order_type == "market":
            px = oj
        elif order_type == "limit":
            if oj <= stop:
                return Outcome("invalidated", end_idx=j, exit_idx=None)
            if oj <= entry:
                px = oj
            elif lj <= entry:
                px = entry
        else:
            if oj >= entry:
                px = oj
            elif hj >= entry:
                px = entry
            elif lj <= stop:
                return Outcome("invalidated", end_idx=j)
        if px is not None:
            fill_idx, fill = j, float(px)
            break
    if fill_idx is None:
        if last >= start + trigger_bars - 1:
            return Outcome("expired", end_idx=start + trigger_bars - 1)
        return Outcome("waiting", end_idx=last)

    if not t_plus_1 and lo[fill_idx] <= stop:
        px = stop if fill > stop else fill
        return Outcome("stopped", fill_idx, back(fill), fill_idx, back(px), "stop", fill_idx)
    sell_from, expire = fill_idx + 1, fill_idx + hold_bars
    if t_plus_1 and days is not None:                  # 分钟线：成交那天剩下的几根卖不了
        while sell_from <= last and days[sell_from] == days[fill_idx]:
            sell_from += 1
        expire = max(expire, sell_from)
    for k in range(sell_from, min(last, expire) + 1):
        if o[k] <= stop:
            return Outcome("stopped", fill_idx, back(fill), k, back(o[k]), "stop", k)
        if o[k] >= take_profit:
            return Outcome("target", fill_idx, back(fill), k, back(o[k]), "target", k)
        if lo[k] <= stop:
            return Outcome("stopped", fill_idx, back(fill), k, back(stop), "stop", k)
        if h[k] >= take_profit:
            return Outcome("target", fill_idx, back(fill), k, back(take_profit), "target", k)
        if k == expire:
            return Outcome("expired", fill_idx, back(fill), k, back(c[k]), "time", k)
    return Outcome("triggered", fill_idx, back(fill), end_idx=last)


def r_multiple(direction: str, entry: float, stop: float, fill: float, exit_: float) -> float:
    risk = abs(entry - stop)
    if risk <= 0:
        return 0.0
    s = 1.0 if direction == "long" else -1.0
    return round(s * (exit_ - fill) / risk, 2)


def round_trip_cost_pct(rules: TradingRules, price: float) -> float:
    """一买一卖的费用（%）：佣金、印花税、其他费用、每边 0.05% 滑点。不算最低佣金（按比例的近似）。"""
    per_side = rules.commission_rate + rules.other_fee_rate + SLIPPAGE
    if rules.commission_per_share and price > 0:
        per_side += rules.commission_per_share / price
    return (2 * per_side + rules.stamp_duty_buy + rules.stamp_duty_sell) * 100


@dataclass
class Trade:
    signal_idx: int
    fill_idx: int
    exit_idx: int
    setup: str
    grade: str
    ret_pct: float
    r: float
    exit_kind: str


@dataclass
class Scan:
    trades: list[Trade]         # 逐日：每个会出计划、而且成交并结束了的日子各算一笔（相邻几天可能是同一段行情）
    t0: int
    last: int
    split: int
    open_at_end: int = 0        # 到第 last 根还没结束的（还在等或者还拿着），不算
    signals: int = 0            # 会出计划的日子
    unfilled: int = 0           # 出了计划但没成交就作废或到期的

    def independent(self, trades: list[Trade] | None = None) -> list[Trade]:
        """不重叠的那些：一个人照做、一笔没结束不开下一笔时实际会做的。年化和最大回撤按它们算。"""
        out: list[Trade] = []
        for tr in trades if trades is not None else self.trades:
            if not out or tr.signal_idx >= out[-1].exit_idx:
                out.append(tr)
        return out


def scan_trades(feats: KlineFeatures, direction: str, stance, tick: float, risk_pct: float, rules: TradingRules,
                last: int | None = None, t0: int = SCAN_START) -> Scan:
    """方案 5.6：逐日按同样的规则看能不能出计划（不看证据闸门和"不来回翻"），能出就按跟踪的撮合规则走到底。
    只用第 last 根以前的数据：到第 last 根还没结束的不算。"""
    last = feats.n - 1 if last is None else last
    t0 = min(t0, max(0, last))
    split = t0 + int((last - t0 + 1) * (1 - OOS_RATIO))
    scan = Scan([], t0, last, split)
    o, h, lo, c = feats.o, feats.h, feats.l, feats.c
    days = feats.day_index if feats.intraday else None
    s = 1.0 if direction == "long" else -1.0
    for t in range(t0, last):
        plan = plan_for_stats(feats, t, direction, stance, tick, risk_pct)
        if plan is None:
            continue
        scan.signals += 1
        out = simulate(o, h, lo, c, t + 1, last, direction=direction, order_type=plan.order_type, entry=plan.entry,
                       stop=plan.stop_loss, take_profit=plan.take_profit, t_plus_1=rules.t_plus_1, days=days)
        if out.closed:
            cost = round_trip_cost_pct(rules, out.fill_price)
            ret = s * (out.exit_price - out.fill_price) / out.fill_price * 100 - cost
            scan.trades.append(Trade(t, out.fill_idx, out.exit_idx, plan.setup.id, plan.setup.grade, round(ret, 4),
                                     r_multiple(direction, plan.entry, plan.stop_loss, out.fill_price, out.exit_price),
                                     out.exit_kind or ""))
        elif out.status in ("waiting", "triggered"):
            scan.open_at_end += 1
        else:
            scan.unfilled += 1
    return scan


INTRADAY_NO_ANNUAL = "分钟线的样本外只有几个交易日，从几天外推到一年没有意义，所以不年化（年化一项填 0）；最大回撤照算"


def span_years(first: str, last: str) -> float:
    """两个 K 线时刻标签（`bar_labels` 给的，日期或日期 + 时分）之间隔了几年（日历时间）。"""
    return (pd.Timestamp(last) - pd.Timestamp(first)).total_seconds() / (365.25 * 86400)


def _equity_stats(rets: list[float], years: float) -> tuple[float, float]:
    """每笔都按满仓复利：返回 (年化 %, 最大回撤 %)。"""
    eq, peak, mdd = 1.0, 1.0, 0.0
    for r in rets:
        eq *= 1 + r / 100
        peak = max(peak, eq)
        mdd = min(mdd, eq / peak - 1)
    if years <= 0 or eq <= 0:
        ann = -100.0 if eq <= 0 else 0.0
    else:
        ann = (eq ** (1 / years) - 1) * 100
    return round(ann, 2), round(mdd * 100, 2)


def baseline(c: np.ndarray, start: int, last: int, hold: int, direction: str, rules: TradingRules) -> float | None:
    """对照：从 start 到 last 每天收盘进场、持有 hold 根后按收盘出场，平均每笔收益（扣同样的费用）。"""
    s = 1.0 if direction == "long" else -1.0
    idx = np.arange(start, last - hold + 1)
    if len(idx) == 0:
        return None
    rets = [s * (c[d + hold] / c[d] - 1) * 100 - round_trip_cost_pct(rules, float(c[d])) for d in idx]
    return round(float(np.mean(rets)), 2)


def _summary(trades: list[Trade]) -> dict:
    """一批交易的笔数、胜率、平均每笔、平均 R、出场方式。"""
    n = len(trades)
    return {"sample_size": n,
            "win_rate": round(sum(1 for t in trades if t.ret_pct > 0) / n, 4) if n else 0.0,
            "avg_return_pct": round(float(np.mean([t.ret_pct for t in trades])), 2) if n else 0.0,
            "avg_r": round(float(np.mean([t.r for t in trades])), 2) if n else None,
            "exits": {k: sum(1 for t in trades if t.exit_kind == k) for k in ("stop", "target", "time")}}


def mean_hold(trades: list[Trade]) -> int:
    """对照用的持有根数：这批交易从成交到出场的平均根数（没有交易时取最长持有的一半）。"""
    return max(1, int(round(float(np.mean([t.exit_idx - t.fill_idx for t in trades]))))) if trades else HOLD_BARS // 2


def pattern_evidence(scan: Scan, feats: KlineFeatures, direction: str, rules: TradingRules, *, evidence_id: str,
                     subject: str, computed_at: str, data_source: str) -> tuple:
    """形态统计的证据（只统计样本外）和对照。返回 (Evidence, context, 额外的统计)。

    五个数（笔数、胜率、平均每笔、年化、最大回撤）都按**不重叠的**算（方案 5.6，leader 12-08 定）：一个人照规则做、
    一笔没结束不开下一笔时实际会做的那些。相邻几天的逐日样本常是同一段行情、甚至同一根成交，不是独立的，
    拿它去过"30 笔"的门槛是虚的。逐日的数放在 `daily` 里照样给。对照的持有根数也按不重叠的那批算。"""
    oos = [tr for tr in scan.trades if tr.signal_idx >= scan.split]
    ins = [tr for tr in scan.trades if tr.signal_idx < scan.split]
    solo = scan.independent(oos)
    solo_in = scan.independent(ins)
    main = _summary(solo)
    years = span_years(feats.dates[min(scan.split, scan.last)], feats.dates[scan.last])
    ann, mdd = _equity_stats([tr.ret_pct for tr in solo], years)
    if feats.intraday:
        ann = 0.0                   # 分钟线的样本外只有几个交易日，从几天外推到一年没有意义：不年化（明细里写明）
    hold = mean_hold(solo)
    c = feats.c
    s = 1.0 if direction == "long" else -1.0
    base = baseline(c, scan.split, scan.last, hold, direction, rules)
    buy_hold = round(s * (c[scan.last] / c[min(scan.split, scan.last)] - 1) * 100, 2)
    ev = validate_evidence({
        "evidence_id": evidence_id, "kind": "pattern_stat", "subject": subject, "symbol_scope": "single",
        "sample_size": main["sample_size"], "win_rate": main["win_rate"], "avg_return_pct": main["avg_return_pct"],
        "annualized_pct": ann, "max_drawdown_pct": mdd, "out_of_sample": True,
        "computed_at": computed_at, "data_source": data_source,
    })
    context = {"baseline_avg_return_pct": base, "buy_hold_pct": buy_hold, "holding_days": hold}
    daily = _summary(oos)
    extra = {
        "window": {"start": feats.dates[min(scan.split, scan.last)], "end": feats.dates[scan.last]},
        "counting": "independent",
        "in_sample": {**{k: v for k, v in _summary(solo_in).items() if k in ("sample_size", "win_rate", "avg_return_pct")},
                      "daily_sample_size": len(ins),
                      "start": feats.dates[scan.t0], "end": feats.dates[max(scan.t0, scan.split - 1)]},
        "avg_r": main["avg_r"], "exits": main["exits"],
        "daily": daily,
        "signals": scan.signals, "unfilled": scan.unfilled, "open_at_end": scan.open_at_end,
    }
    if feats.intraday:
        extra["annualized"] = INTRADAY_NO_ANNUAL
    return ev, context, extra


# ------------------------------------------------------------ 预测：历史频率 ----

def _wilson(k: int, n: int, z: float = Z95) -> tuple[float, float]:
    if n == 0:
        return 0.0, 1.0
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def percentages(counts: dict[str, int]) -> dict[str, int]:
    """按最大余数法取整成加起来正好 100 的百分数。"""
    total = sum(counts.values())
    if total == 0:
        return {k: 0 for k in counts}
    raw = {k: v * 100 / total for k, v in counts.items()}
    out = {k: int(math.floor(v)) for k, v in raw.items()}
    rest = 100 - sum(out.values())
    for k in sorted(raw, key=lambda k: (-(raw[k] - out[k]), list(counts).index(k)))[:rest]:
        out[k] += 1
    return out


def bar_outcome(feats: KlineFeatures, d: int) -> str:
    """第 d + 1 根收阳、收阴还是平：实体不到第 d 根时 ATR 的 0.1 倍算平。"""
    atr = feats.snapshot(d).atr
    body = feats.c[d + 1] - feats.o[d + 1]
    if body > FLAT_ATR * atr:
        return "up"
    if body < -FLAT_ATR * atr:
        return "down"
    return "flat"


NEXT_BAR_KEYS = ("up", "down", "flat")
PHASE_KEYS = ("impulse", "pullback", "consolidation", "reversal_watch")


def _predict(cond: list[str], base: list[str], keys: tuple[str, ...]) -> dict:
    n = len(cond)
    cnt = {k: cond.count(k) for k in keys}
    bcnt = {k: base.count(k) for k in keys}
    base_pct = percentages(bcnt)
    nb = len(base)
    out = {"samples": n, "base_samples": nb, "base_rate": base_pct, "probabilities": percentages(cnt) if n else None,
           "unpredictable": True, "pick": None, "interval": None, "why": ""}
    if n < MIN_SAMPLES:
        out["why"] = "few"
        return out
    pick = max(keys, key=lambda k: (cnt[k], -keys.index(k)))
    lo, hi = _wilson(cnt[pick], n)
    base_p = bcnt[pick] / nb if nb else 0.0
    out["interval"] = (round(lo * 100, 1), round(hi * 100, 1))
    out["pick"] = pick
    if lo <= base_p <= hi:
        out["why"] = "same"
        return out
    out["unpredictable"] = False
    out["why"] = "diff"
    return out


def next_bar(feats: KlineFeatures, t: int, t0: int = SCAN_START) -> dict:
    """在第 t 根以前的历史里找周期位置和最后一根偏向都和第 t 根一样的日子，数它们的下一根。只用第 t 根以前的数据。"""
    snap = feats.snapshot(t)
    key = (snap.cycle_position, snap.bar.bias)
    cond, base = [], []
    for d in range(min(t0, t), t):
        out = bar_outcome(feats, d)
        base.append(out)
        sd = feats.snapshot(d)
        if (sd.cycle_position, sd.bar.bias) == key:
            cond.append(out)
    res = _predict(cond, base, NEXT_BAR_KEYS)
    res["key"] = {"cycle_position": key[0], "bias": key[1]}
    return res


def next_phase(feats: KlineFeatures, t: int, t0: int = SCAN_START, horizon: int = PHASE_HORIZON) -> dict:
    """同样的办法看 horizon 根以后的周期位置；条件是周期位置和趋势结构。"""
    snap = feats.snapshot(t)
    key = (snap.cycle_position, snap.trend)
    cond, base = [], []
    for d in range(min(t0, t), t - horizon + 1):
        sd, later = feats.snapshot(d), feats.snapshot(d + horizon).cycle_position
        base.append(later)
        if (sd.cycle_position, sd.trend) == key:
            cond.append(later)
    res = _predict(cond, base, PHASE_KEYS)
    res["key"] = {"cycle_position": key[0], "trend": key[1]}
    res["horizon"] = horizon
    return res


def brier(probabilities: dict[str, float], actual: str) -> float:
    """多分类 Brier 分数：各项（概率 − 是否发生）的平方和，概率用 0~1。"""
    return round(sum((p / 100 - (1.0 if k == actual else 0.0)) ** 2 for k, p in probabilities.items()), 4)
