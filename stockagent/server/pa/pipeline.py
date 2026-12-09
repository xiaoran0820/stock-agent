"""价格行为分析的程序模式（终端版方案 5.2~5.7、8.2~8.4）。

一次分析：取定下来的 K 线 → 特征和六个问题 → 诊断 → 方向和入场形态 → 止损止盈仓位 → 证据（形态统计 + 三个自有策略）
→ 五道闸门 → 决策 → 一致性检查 → 下一根 / 下一段的历史频率 → 和上一次对照 → 存记录。

返回的形状照方案 5.7 的约定；在约定之外加了几个键（stance、draft、next_bar、next_phase、features、disclaimer），
都写在 `docs/terminal-server-notes.md` 里。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from ...data import service as ds
from ...data.http import DataError
from ...markets import MARKET_TZ, Symbol, TradingRules, day_bar_final, default_rules
from ..features.kline import KlineFeatures, Snapshot, bar_labels, snapshot_dict
from ..quant import runner
from ..quant.evidence import (
    CORE_STRATEGIES, DEFAULT_THRESHOLD, Evidence, EvidenceThreshold, build_core_strategy_evidences, validate_evidence,
)
from ..quant.strategies import STRATEGIES
from . import checks as checks_mod
from . import stats, texts, track as track_mod
from .db import FINAL_OUTCOMES, PaStore
from .decision import validate_decision
from .decision_tree import ALL_NODES, evaluate_decision_tree
from .diagnosis import validate_diagnosis
from .plan import Choice, choose, fmt, tick_size, trend_direction
from .stance import HARD_MIN_RR, Stance, get as get_stance

YEARS = {"1d": 8, "1w": 15, "1M": 20}       # 各周期取几年日线：日线 8 年约 1950 根；周线 15 年约 780 根；月线 20 年 240 根
PERIOD = {"1d": "day", "1w": "week", "1M": "month"}
# 分钟周期（方案 8.4）：数据来自行情模块的 ds.get_minute_bars，只取得到最近一段（A 股最多 320 根、港股最近 5 个交易日、
# 美股约 1000 根），不复权。1 分钟只有 A 股有、只取得到一天多，不做。三个自有策略的证据照旧用日 K（取 YEARS["1d"] 年）。
INTRADAY = {"5m": 5, "15m": 15, "30m": 30, "60m": 60}
TIMEFRAME_IDS = ("1d", "1w", "1M", *INTRADAY)
TF_ALIASES = {"1d": "1d", "d": "1d", "day": "1d", "daily": "1d",
              "1w": "1w", "w": "1w", "week": "1w", "weekly": "1w",
              "1M": "1M", "1mo": "1M", "m": "1M", "month": "1M", "monthly": "1M",
              **{k: tf for tf, n in INTRADAY.items() for k in (tf, f"{n}min", f"m{n}")}, "1h": "60m", "h1": "60m"}
MINUTE_SOURCES = {"tencent_mkline": "腾讯财经", "tencent_5day": "腾讯财经（五日分时合成）", "sina_us_mink": "新浪财经"}
MIN_BARS = 80           # 至少 80 根定下来的 K 线：60 均线 + 20 根区间
RISK_DEFAULT, RISK_MIN, RISK_MAX = 1.0, 0.1, 5.0
CORE_OOS = 0.3


class PaError(ValueError):
    """请求不对（参数、数据不够）。消息原样给人看。"""


def normalize_timeframe(tf: str | None) -> str:
    key = str(tf or "1d").strip()
    out = TF_ALIASES.get(key) or TF_ALIASES.get(key.lower())
    if out is None:
        raise PaError("周期只能是日线（1d）、周线（1w）、月线（1M），或者 5、15、30、60 分钟（5m、15m、30m、60m）；"
                      "1 分钟线只取得到一天多，不做")
    return out


def is_intraday(tf: str) -> bool:
    return tf in INTRADAY


def normalize_risk(risk: float | None) -> float:
    if risk is None:
        return RISK_DEFAULT
    try:
        r = float(risk)
    except (TypeError, ValueError):
        raise PaError("单笔风险额度要是数字（百分比）") from None
    if not math.isfinite(r) or not RISK_MIN <= r <= RISK_MAX:
        raise PaError(f"单笔风险额度要在 {RISK_MIN:g}% 到 {RISK_MAX:g}% 之间")
    return round(r, 2)


# ------------------------------------------------------------------ 取数 ----

@dataclass
class Bars:
    sym: Symbol
    name: str
    timeframe: str
    unit: str
    df: pd.DataFrame            # 这个周期的、已经定下来的 K 线
    daily: pd.DataFrame         # 已经定下来的日 K（三个自有策略、最小价位用）
    quality: str
    quality_note: str
    events: list[dict]
    exhausted: bool
    degraded: bool
    dropped_day: bool           # 去掉了今天还没定下来的日 K
    dropped_period: bool        # 去掉了还没过完的这一周 / 这个月
    tick: float
    rules: TradingRules
    lot: int
    now: datetime
    intraday: bool = False      # 分钟周期
    approx: bool = False        # 港股的分钟 K 线由分时合成，开高低是近似的
    source: str = ""            # 分钟 K 线的来源（MINUTE_SOURCES 的键）
    cut_from: str | None = None  # 分钟 K 线这段里有除权除息：只用这一天起的（不复权价前后对不上）
    dropped_bars: int = 0       # 分钟线去掉的还没定下来的根数


def _week_done(market: str, local: datetime) -> bool:
    return local.weekday() >= 5 or (local.weekday() == 4 and day_bar_final(market, local))


def _month_done(market: str, local: datetime) -> bool:
    d = local.date()
    nxt = d + timedelta(days=1)
    while nxt.month == d.month:
        if nxt.weekday() < 5:
            return False
        nxt += timedelta(days=1)
    return d.weekday() >= 5 or day_bar_final(market, local)


def finalize_period(daily: pd.DataFrame, timeframe: str, market: str, now: datetime) -> tuple[pd.DataFrame, bool]:
    """日线合成周线 / 月线，去掉还没过完的那一根（不识别节假日：这一周的最后一个交易日是节假日时，要等到周末才算过完）。"""
    if timeframe == "1d" or len(daily) == 0:
        return daily, False
    out = ds.resample(daily, PERIOD[timeframe])
    local = now.astimezone(MARKET_TZ[market])
    last = pd.Timestamp(daily["date"].iloc[-1]).date()
    if timeframe == "1w":
        same = last.isocalendar()[:2] == local.date().isocalendar()[:2]
        done = _week_done(market, local)
    else:
        same = (last.year, last.month) == (local.year, local.month)
        done = _month_done(market, local)
    if same and not done:
        return out.iloc[:-1].reset_index(drop=True), True
    return out, False


def minute_frame(mb, events: list[dict]) -> tuple[pd.DataFrame, str | None]:
    """行情模块的分钟 K（`ds.MinuteBars`）换成分析用的表：date = 这根走完的时刻。分钟 K 是不复权价，这一段里有除权除息的话
    前后的价位对不上，只留最后一次除权那天起的（除权日那天的已经是除权后的价）。返回 (表, 从哪天起切的)。"""
    m = mb.df
    df = pd.DataFrame({"date": pd.to_datetime(m["end"]),
                       **{k: m[k].astype(float).to_numpy() for k in ("open", "high", "low", "close", "volume")}})
    if not len(df):
        return df, None
    first = df["date"].iloc[0].strftime("%Y-%m-%d")
    inside = [str(e["date"]) for e in events if str(e.get("date") or "") > first]
    if not inside:
        return df, None
    cut = max(inside)
    return df[df["date"] >= pd.Timestamp(cut)].reset_index(drop=True), cut


def load_bars(symbol: str, timeframe: str, now: datetime | None = None) -> Bars:
    sym = ds.resolve(symbol)
    tz = MARKET_TZ[sym.market]
    now = (now or datetime.now(tz)).astimezone(tz)
    start = now.date() - timedelta(days=int(365.25 * YEARS.get(timeframe, YEARS["1d"])))
    hist = ds.get_history(sym, start=start)
    daily, dropped_day = ds.complete_bars(hist.df, sym.market, now)
    daily = daily[daily["date"] >= pd.Timestamp(start)].reset_index(drop=True)
    extra: dict = {}
    if timeframe in INTRADAY:
        mb = ds.get_minute_bars(sym, INTRADAY[timeframe], final_only=True, now=now)
        df, cut = minute_frame(mb, hist.events)
        dropped_period, dropped_day = False, False      # 分钟线用到最后一根定下来的分钟 K；日 K 定没定下来只影响自有策略那几条
        extra = dict(intraday=True, approx=bool(mb.approx), source=mb.source, cut_from=cut, dropped_bars=int(mb.dropped))
    else:
        df, dropped_period = finalize_period(daily, timeframe, sym.market, now)
    name, lot = sym.code, None
    try:
        q = ds.get_quote(sym)
        name = q.get("name") or name
        lot = q.get("lot_size")
    except DataError:
        pass
    rules = default_rules(sym, int(lot) if lot else None)
    return Bars(sym=sym, name=name, timeframe=timeframe, unit=texts.UNIT[timeframe], df=df, daily=daily,
                quality=hist.quality, quality_note=hist.note, events=list(hist.events), exhausted=hist.exhausted,
                degraded=hist.degraded, dropped_day=dropped_day, dropped_period=dropped_period,
                tick=tick_size(sym, daily), rules=rules, lot=rules.lot_size, now=now, **extra)


def _quality_text(bars: Bars) -> str:
    return {"total_return": "按涨跌幅复权", "vendor": "腾讯前复权", "raw": "未复权"}.get(bars.quality, bars.quality)


def _data_source(bars: Bars) -> str:
    labels, _ = bar_labels(bars.df["date"].iloc[[0, -1]])
    if bars.intraday:
        src = MINUTE_SOURCES.get(bars.source, bars.source or "行情接口")
        how = "不复权" + ("，开高低由分时合成、是近似的" if bars.approx else "")
        return f"{src}{bars.unit} K（{how}）· {bars.sym.canonical} · {labels[0]}~{labels[1]}"
    return f"腾讯财经{bars.unit} K（{_quality_text(bars)}）· {bars.sym.canonical} · {labels[0]}~{labels[1]}"


def _core_source(bars: Bars) -> str:
    """三个自有策略用的日 K 的来源。"""
    if not bars.intraday:
        return _data_source(bars).replace(f"{bars.unit} K", "日 K")
    d0, d1 = (pd.Timestamp(bars.daily["date"].iloc[i]).strftime("%Y-%m-%d") for i in (0, -1))
    return f"腾讯财经日 K（{_quality_text(bars)}）· {bars.sym.canonical} · {d0}~{d1}"


def _compact(as_of: str) -> str:
    """编号里用的 as_of：只留数字（20261209、分钟线 202612091035）。"""
    return re.sub(r"\D", "", as_of)


def spaced_unit(bars: Bars) -> str:
    """接在"根""的"后面的周期单位：分钟线以数字开头，前面空一格（"320 根 5 分钟 K"）。"""
    return f" {bars.unit}" if bars.unit[:1].isdigit() else bars.unit


def _as_of_text(bars: Bars, as_of: str, weekday: bool = True) -> str:
    wd = f"（周{'一二三四五六日'[date.fromisoformat(as_of[:10]).weekday()]}）" if weekday else ""
    if bars.intraday:
        return f"截至 {as_of[:10]}{wd}{' ' if not wd else ''}{as_of[11:]} 走完的那根{spaced_unit(bars)} K"
    return f"截至 {as_of}{wd}{' ' if not wd else ''}收盘的{bars.unit} K"


def _computed_at(bars: Bars) -> str:
    return bars.now.replace(microsecond=0).isoformat()


def _as_of_iso(bars: Bars, as_of: str) -> str:
    """诊断里的 as_of：最后一根那天的收盘时刻（当地时区）；分钟线是这根走完的时刻。"""
    if len(as_of) > 10:
        return datetime.strptime(as_of, "%Y-%m-%d %H:%M").replace(tzinfo=MARKET_TZ[bars.sym.market]).isoformat()
    close_t = {"CN": (15, 0), "HK": (16, 0), "US": (16, 0)}[bars.sym.market]
    d = date.fromisoformat(as_of)
    return datetime(d.year, d.month, d.day, *close_t, tzinfo=MARKET_TZ[bars.sym.market]).isoformat()


# ------------------------------------------------------------------ 证据 ----

def _ev_id(as_of: str, idx: int) -> str:
    return f"ev_{_compact(as_of)}_{idx:03d}"


def _evidence_item(ev: Evidence, label: str, context: dict | None, threshold: EvidenceThreshold,
                   detail: dict | None = None) -> dict:
    reason = ev.threshold_failure_reason(threshold, context)
    item = {**ev.to_dict(), "qualified": reason is None, "fail_reason": reason, "label": label, "context": context}
    if detail is not None:
        item["detail"] = detail
    return item


def core_evidence(bars: Bars, as_of: str, threshold: EvidenceThreshold) -> list[dict]:
    """三个自有策略在这只股票同一段日 K 上的回测（样本外 = 最后 30%）。本金按一手的价格放大，免得贵的股票一笔都成交不了。"""
    df = bars.daily
    if len(df) < 120:
        return []
    raw_max = float(df["raw_close"].max()) if "raw_close" in df else float(df["close"].max())
    capital = max(100_000.0, runner._nice_capital(raw_max * bars.lot * 10))
    details: dict = {}
    try:
        evs = build_core_strategy_evidences(
            df, market=bars.sym, out_of_sample=True, oos_ratio=CORE_OOS, computed_at=_computed_at(bars),
            data_source=_core_source(bars), id_prefix=f"ev_{_compact(as_of)}",
            initial_capital=capital, details=details)
    except ValueError:
        return []
    c = df["close"].to_numpy(dtype=float)
    out = []
    for name in CORE_STRATEGIES:
        ev = evs[name]
        frames = (details.get(name) or {}).get("frames") or [{}]
        fr = frames[0]
        closed = [t for t in fr.get("trades", []) if not t.get("open")]
        i0, i1 = int(fr.get("i0", 0)), int(fr.get("i1", len(c) - 1))
        hold = max(1, int(round(float(np.mean([t["bars"] for t in closed]))))) if closed else 10
        ctx = {"baseline_avg_return_pct": stats.baseline(c, i0, i1, hold, "long", bars.rules),
               "buy_hold_pct": round((c[i1] / c[i0] - 1) * 100, 2), "holding_days": hold}
        title = STRATEGIES[name].title
        out.append(_evidence_item(ev, f"{title}（自有策略）· 这只股票的回测", ctx, threshold,
                                  {"window": {"start": df["date"].iloc[i0].strftime("%Y-%m-%d"),
                                              "end": df["date"].iloc[i1].strftime("%Y-%m-%d")},
                                   "initial_capital": capital}))
    return out


def pattern_evidence(bars: Bars, feats: KlineFeatures, direction: str, stance: Stance, risk_pct: float, as_of: str,
                     idx: int, threshold: EvidenceThreshold) -> dict:
    scan = stats.scan_trades(feats, direction, stance, bars.tick, risk_pct, bars.rules)
    ev, ctx, extra = stats.pattern_evidence(
        scan, feats, direction, bars.rules, evidence_id=_ev_id(as_of, idx),
        subject=f"price_action_{direction}_{stance.id}", computed_at=_computed_at(bars), data_source=_data_source(bars))
    label = f"价格行为规则 · {texts.LABELS['direction'][direction]} · {stance.label} · 这只股票的形态统计"
    return _evidence_item(ev, label, ctx, threshold, extra)


def pool_evidence(raw: dict, direction: str, stance: Stance, as_of: str, idx: int,
                  threshold: EvidenceThreshold) -> dict:
    """后台算好的股票池形态统计（`pool.py`）做成一条证据。"""
    pool = raw["pool"]
    ev = validate_evidence({
        "evidence_id": _ev_id(as_of, idx), "kind": "pattern_stat", "subject": f"price_action_{direction}_{stance.id}_pool",
        "symbol_scope": raw["symbol_scope"], "sample_size": raw["sample_size"], "win_rate": raw["win_rate"],
        "avg_return_pct": raw["avg_return_pct"], "annualized_pct": raw["annualized_pct"],
        "max_drawdown_pct": raw["max_drawdown_pct"], "out_of_sample": True, "computed_at": raw["computed_at"],
        "data_source": raw["data_source"],
    })
    label = f"价格行为规则 · {texts.LABELS['direction'][direction]} · {stance.label} · 股票池「{pool['name']}」的形态统计"
    return _evidence_item(ev, label, dict(raw["context"]), threshold, {**raw["detail"], "pool": pool})


def _pool_patterns(pool_lookup, bars: Bars, tf: str, direction: str, st: Stance, as_of: str, idx: int,
                   threshold: EvidenceThreshold) -> tuple[list[dict], str | None]:
    """问一下股票池的形态统计（只读存好的，不等、不联网）。返回 (证据, 说明)。"""
    if pool_lookup is None:
        return [], None
    if bars.intraday:
        return [], texts.INTRADAY_POOL_NOTE
    raw, note = pool_lookup(symbol=bars.sym.canonical, market=bars.sym.market, timeframe=tf, stance=st,
                            direction=direction, as_of=as_of)
    return ([pool_evidence(raw, direction, st, as_of, idx, threshold)] if raw else []), note


def evidence_threshold() -> EvidenceThreshold:
    return DEFAULT_THRESHOLD


# ------------------------------------------------------------------ 预测 ----

def _predictions(feats: KlineFeatures, t: int) -> tuple[dict, dict]:
    nb, nph = stats.next_bar(feats, t), stats.next_phase(feats, t)
    lab = texts.LABELS
    snap = feats.snapshot(t)

    def text_bar() -> str:
        cond = f"周期位置是「{lab['cycle_position'][snap.cycle_position]}」、最后一根「{lab['bias'][snap.bar.bias]}」"
        if nb["samples"] == 0:
            return f"历史上没有{cond}的时候，看不出来"
        p, b = nb["probabilities"], nb["base_rate"]
        s = (f"历史上{cond}的 {nb['samples']} 根里，下一根收阳 {p['up']}%、收阴 {p['down']}%、平 {p['flat']}%；"
             f"不分条件时是 {b['up']}% / {b['down']}% / {b['flat']}%。")
        if nb["why"] == "few":
            return s + f"样本不到 {stats.MIN_SAMPLES}，看不出来"
        lo, hi = nb["interval"]
        pick = lab["next_bar"][nb["pick"]]
        if nb["why"] == "same":
            return s + f"「{pick}」的 95% 区间 {lo:g}%~{hi:g}% 包含基准 {b[nb['pick']]}%，和基准比不出差别，看不出来"
        return s + f"「{pick}」的 95% 区间 {lo:g}%~{hi:g}% 不含基准 {b[nb['pick']]}%"

    def text_phase() -> str:
        cond = f"周期位置是「{lab['cycle_position'][snap.cycle_position]}」、趋势「{lab['trend'][snap.trend]}」"
        if nph["samples"] == 0:
            return f"历史上没有{cond}的时候，看不出来"
        p = nph["probabilities"]
        parts = "、".join(f"{lab['cycle_position'][k]} {p[k]}%" for k in stats.PHASE_KEYS)
        s = f"历史上{cond}的 {nph['samples']} 根里，{nph['horizon']} 根以后：{parts}。"
        if nph["why"] == "few":
            return s + f"样本不到 {stats.MIN_SAMPLES}，看不出来"
        lo, hi = nph["interval"]
        pick = lab["cycle_position"][nph["pick"]]
        base = nph["base_rate"][nph["pick"]]
        if nph["why"] == "same":
            return s + f"「{pick}」的 95% 区间 {lo:g}%~{hi:g}% 包含基准 {base}%，看不出来"
        return s + f"「{pick}」的 95% 区间 {lo:g}%~{hi:g}% 不含基准 {base}%"

    bar_conds = [f"周期位置 = {lab['cycle_position'][snap.cycle_position]}", f"最后一根 = {lab['bias'][snap.bar.bias]}"]
    phase_conds = [f"周期位置 = {lab['cycle_position'][snap.cycle_position]}", f"趋势 = {lab['trend'][snap.trend]}"]
    next_bar = {
        "unpredictable": nb["unpredictable"],
        "direction": None if nb["unpredictable"] else nb["pick"],
        "probabilities": None if nb["unpredictable"] else nb["probabilities"],
        "reasoning": text_bar(),
        "basis": {"samples": nb["samples"], "base_rate": nb["base_rate"], "conditions": bar_conds, "method": "history",
                  "conditional": nb["probabilities"], "flat_atr": stats.FLAT_ATR},
        "note": texts.PREDICTION_NOTE,
    }
    next_phase = {
        "unpredictable": nph["unpredictable"],
        "phase": None if nph["unpredictable"] else nph["pick"],
        "probabilities": None if nph["unpredictable"] else nph["probabilities"],
        "reasoning": text_phase(),
        "basis": {"samples": nph["samples"], "base_rate": nph["base_rate"], "conditions": phase_conds, "method": "history",
                  "conditional": nph["probabilities"], "horizon": nph["horizon"]},
        "note": texts.PREDICTION_NOTE,
    }
    return next_bar, next_phase


def _majority(rates: dict) -> str:
    return max(rates, key=lambda k: (rates[k], -list(rates).index(k)))


def resolve_predictions(store: PaStore, symbol: str, timeframe: str, feats: KlineFeatures) -> None:
    """对还没对答案的预测：下一根 / 10 根以后已经定下来的，记下实际结果、是否命中、Brier 分数。"""
    pos = {d: i for i, d in enumerate(feats.dates)}
    for p in store.pending_predictions(symbol, timeframe):
        i = pos.get(p["as_of"])
        if i is None:
            continue
        j = i + int(p["horizon"])
        if j > feats.n - 1:
            continue
        actual = stats.bar_outcome(feats, i) if p["kind"] == "next_bar" else feats.snapshot(j).cycle_position
        base = p["base_rate"]
        probs = p["probabilities"]
        store.resolve_prediction(
            p, actual=actual,
            hit=None if p["unpredictable"] or not p["predicted"] else p["predicted"] == actual,
            base_hit=_majority(base) == actual,
            brier=None if not probs else stats.brier(probs, actual),
            base_brier=stats.brier(base, actual))


def unresolvable_predictions(store: PaStore, symbol: str, timeframe: str, feats: KlineFeatures,
                             method: str = "history") -> int:
    """分钟周期：分析的那根已经滚出能取到的那一段（比现在取得到的第一根还早），这些预测再也对不了答案，一直算没对过的。
    日线、周线、月线不算：那里找不到多半是停牌或者数据源改了，不是取不到。
    按方法分开数（按历史数的 history、AI 模式下模型给的 ai），和 `prediction_stats` 里两份命中率各自的条数对得上。"""
    if timeframe not in INTRADAY or not feats.n:
        return 0
    first = feats.dates[0]
    return sum(1 for p in store.pending_predictions(symbol, timeframe)
               if (p.get("method") or "history") == method and str(p["as_of"]) < first)


def _hit_stats(rows: list[dict]) -> dict:
    out = {}
    for kind in ("next_bar", "next_phase"):
        rs = [r for r in rows if r["kind"] == kind]
        pred = [r for r in rs if not r["unpredictable"] and r["predicted"]]
        n = len(pred)
        out[kind] = {
            "resolved": len(rs), "predictable": n, "unpredictable": len(rs) - n,
            "hits": sum(1 for r in pred if r["hit"]),
            "hit_rate": round(sum(1 for r in pred if r["hit"]) / n, 4) if n else None,
            "brier": round(float(np.mean([r["brier"] for r in pred])), 4) if n else None,
            "baseline": {"hit_rate": round(sum(1 for r in pred if r["base_hit"]) / n, 4) if n else None,
                         "brier": round(float(np.mean([r["base_brier"] for r in pred])), 4) if n else None,
                         "rule": "永远猜不分条件的历史里最常见的那种"},
        }
    return out


def prediction_stats(store: PaStore, symbol: str | None = None, timeframe: str | None = None,
                     unresolvable: int | None = None, unresolvable_ai: int | None = None) -> dict:
    """预测的命中率。按历史数的（history）放在最外层；AI 模式下模型给的（ai）单独算一份放在 `ai` 里，不混在一起。
    unresolvable / unresolvable_ai：分钟周期里核对不了的条数，两种方法分开数（`unresolvable_predictions`，
    带 symbol 查的时候才数得出来，没数就是 None）。"""
    rows = store.resolved_predictions(symbol, timeframe)
    hist = [r for r in rows if r.get("method", "history") == "history"]
    by_ai = [r for r in rows if r.get("method") == "ai"]
    total = store.count_predictions(symbol, timeframe, method="history")
    total_ai = store.count_predictions(symbol, timeframe, method="ai")
    notes = [texts.PREDICTION_NOTE,
             "只算已经对过答案的：下一根要等它定下来，下一段要等 10 根以后。"
             "再分析一次这只股票、或者带 symbol 查这里，会补上还没对的。"]
    if timeframe in INTRADAY:
        notes.append("分钟周期的预测要趁分析的那根还在能取到的那一段里对答案（分钟 K 只取得到最近一段），滚出去以后就核对不了")
    if unresolvable:
        notes.append(f"{unresolvable} 条分钟周期的预测核对不了：分析的那根已经滚出能取到的那一段，一直算没对过答案的，不进命中率")
    # 还能对答案、只是还没到时候的：记下的减去对过的、再减去核对不了的（都核对不了时就没有这一句，免得和上一句对不上）
    waiting = total - len(hist) - (unresolvable or 0)
    if waiting > 0 and not hist:
        notes.append(f"其余 {waiting} 条还没到对答案的时候" if unresolvable else "记下的预测还都没到对答案的时候")
    if total_ai:
        notes.append("AI 模式下模型给的预测单独算，和按历史数的分开对照")
    if unresolvable_ai:
        notes.append(f"AI 模式下模型给的另有 {unresolvable_ai} 条核对不了（也是分析的那根滚出去了）")
    return {"symbol": symbol, "timeframe": timeframe, "recorded": total, "unresolvable": unresolvable, **_hit_stats(hist), "notes": notes,
            "ai": {"recorded": total_ai, "unresolvable": unresolvable_ai, **_hit_stats(by_ai)} if total_ai else None}


# --------------------------------------------------------------- 上一次 ----

def _relation(prev: dict, action: str, direction: str) -> str:
    pd_ = prev.get("decision") or {}
    if pd_.get("action") == action and (pd_.get("direction") or "none") == direction:
        return "same"
    if {pd_.get("direction"), direction} == {"long", "short"}:
        return "reversed"
    return "changed"


def _previous(store: PaStore | None, bars: Bars, feats_for_track: pd.DataFrame, as_of: str) -> dict | None:
    if store is None:
        return None
    prev = store.previous_run(bars.sym.canonical, bars.timeframe, as_of)
    if prev is None or prev["payload"] is None:
        return None
    payload, ref = prev["payload"], prev["ref"] or {}
    status = None
    if payload.get("plan"):
        tr = ref.get("final") or track_mod.track(ref, feats_for_track)
        status = tr["status"]
        if status and not ref.get("final"):
            store.set_outcome(prev["row"]["id"], status, tr)
    return {"record_id": payload.get("record_id"), "as_of": payload.get("as_of"), "payload": payload,
            "plan_direction": (payload.get("plan") or {}).get("direction"), "plan_status": status}


def _previous_public(prev: dict | None, action: str, direction: str, store: PaStore | None, bars: Bars) -> dict | None:
    if prev is None:
        return None
    payload = prev["payload"]
    rel = _relation(payload, action, direction)
    lab = texts.LABELS
    pd_ = payload.get("decision") or {}
    note = (f"上一次（{prev['as_of']}，{texts.LABELS['mode'].get(payload.get('mode'), '')}）："
            f"{lab['action'].get(pd_.get('action'), pd_.get('action'))}"
            + (f"，{lab['direction'][pd_['direction']]}" if pd_.get("direction") in ("long", "short") else "")
            + f"；这次{lab['relation'][rel]}")
    if prev["plan_status"]:
        note += f"；上一次的计划{lab['status'].get(prev['plan_status'], prev['plan_status'])}"
    prediction = None
    if store is not None:
        prediction = {}
        method = "ai" if payload.get("mode") == "ai" else "history"       # 上一次是 AI 模式的，先取模型给的那份
        for kind in ("next_bar", "next_phase"):
            p = (store.get_prediction(bars.sym.canonical, bars.timeframe, prev["as_of"], kind, method)
                 or store.get_prediction(bars.sym.canonical, bars.timeframe, prev["as_of"], kind, "history"))
            if p is None:
                continue
            prediction[kind] = {"unpredictable": p["unpredictable"], "predicted": p["predicted"],
                                "probabilities": p["probabilities"], "actual": p["actual"], "hit": p["hit"],
                                "method": p["method"]}
        prediction = prediction or None
    return {"record_id": prev["record_id"], "as_of": prev["as_of"], "relation": rel, "plan_status": prev["plan_status"],
            "note": note, "prediction": prediction}


# ------------------------------------------------------------- 诊断和闸门 ----

def risk_events(bars: Bars, feats: KlineFeatures, snap: Snapshot) -> list[str]:
    out = []
    t, df = snap.t, bars.df
    recent = set(feats.days[max(0, t - 19):t + 1])            # 除权除息按交易日比（分钟线的标签带时分）
    for e in bars.events:
        if e.get("date") in recent:
            out.append(f"最近 20 根里有除权除息（{e['date']}{('，' + e['text']) if e.get('text') else ''}）")
            break
    if bars.timeframe == "1d" and bars.sym.market == "CN":
        row = df.iloc[t]
        if bool(row.get("up_close", False)):
            out.append("最后一根收在涨停价")
        elif bool(row.get("dn_close", False)):
            out.append("最后一根收在跌停价")
    if bars.timeframe == "1d":
        ds_ = pd.to_datetime(df["date"]).iloc[max(0, t - 19):t + 1]
        gaps = ds_.diff().dt.days.dropna()
        if len(gaps) and gaps.max() > 10:
            out.append(f"最近 20 根里有停牌（两根 K 线相隔 {int(gaps.max())} 天）")
    if bars.exhausted and len(bars.daily) < 250:
        out.append(f"上市不满一年（只有 {len(bars.daily)} 根日 K）")
    if bars.degraded:
        out.append("复权数据暂时没取到，用的是未复权价，除权前后的价位会对不上")
    if bars.sym.kind == "index":
        out.append("指数不能直接交易")
    return out


def _answer_texts(snap: Snapshot, tick: float) -> dict:
    lab = texts.LABELS
    sh = " → ".join(fmt(p, tick) for _, p in snap.swing_highs) or "不够两个"
    sl = " → ".join(fmt(p, tick) for _, p in snap.swing_lows) or "不够两个"
    near = snap.nearest
    return {
        "q1_trend_structure": f"{lab['q1_trend_structure'][snap.trend]}：摆动高点 {sh}，摆动低点 {sl}",
        "q2_range_position": (f"{lab['q2_range_position'][snap.range_answer]}"
                              + (f"（{snap.range_pos * 100:.0f}%，区间 {fmt(snap.range_low, tick)}~{fmt(snap.range_high, tick)}）"
                                 if snap.range_pos is not None else "")),
        "q3_last_bar_strength": (f"{lab['q3_last_bar_strength'][snap.bar.quality]}：{snap.bar.pattern}，"
                                 f"实体占 {snap.bar.body_ratio * 100:.0f}%，收在 {snap.bar.close_pos * 100:.0f}% 处，"
                                 f"{lab['bias'][snap.bar.bias]}"),
        "q4_volume_state": (f"{lab['q4_volume_state'][snap.volume_state]}"
                            + (f"（量比 {snap.vol_ratio:.2f}）" if snap.vol_ratio is not None else "（没有成交量数据）")),
        "q5_near_key_level": (f"{lab['q5_near_key_level']['near' if snap.near else 'far']}"
                              + (f"：最近的是{near.label} {fmt(near.price, tick)}，{near.distance_atr:+.2f} 个 ATR"
                                 if near else "")),
        "q6_volatility_state": (f"{lab['q6_volatility_state'][snap.volatility_state]}"
                                + (f"（ATR5 ÷ ATR20 = {snap.vola_ratio:.2f}）" if snap.vola_ratio is not None else "")),
    }


def _diagnosis(bars: Bars, snap: Snapshot, as_of: str, events: list[str]) -> dict:
    d = {
        "symbol": bars.sym.canonical, "market": bars.sym.market, "timeframe": bars.timeframe,
        "as_of": _as_of_iso(bars, as_of), "trend": snap.trend, "cycle_position": snap.cycle_position,
        "key_levels": [{"price": lv.price, "kind": lv.kind, "distance_pct": lv.distance_pct} for lv in snap.levels[:8]],
        "volume_state": snap.volume_state, "volatility_state": snap.volatility_state,
        "last_bar_signal": {"quality": snap.bar.quality, "pattern": snap.bar.pattern},
        "risk_events": events, "confidence": snap.confidence,
    }
    return validate_diagnosis(d).to_dict()


def _scope_name(p: dict) -> str:
    if p.get("symbol_scope") == "single":
        return "这只股票的形态统计"
    pool = (p.get("detail") or {}).get("pool") or {}
    return f"股票池「{pool.get('name') or pool.get('id') or '?'}」的形态统计"


def _below_baseline(p: dict) -> bool:
    base = (p.get("context") or {}).get("baseline_avg_return_pct")
    return base is None or float(p["avg_return_pct"]) < float(base)


def evidence_gate(patterns: list[dict], threshold: EvidenceThreshold, rr: float, has_plan: bool,
                  st: Stance) -> tuple[bool, str, dict | None, float | None]:
    """闸门三看哪条证据（方案 5.6 最后一条，leader 12-08 定）：单只的和股票池的形态统计都摆出来；
    够样本（≥ 门槛笔数）的都不能低于对照，而且至少有一条达标，才算过。样本不够的那条不参与判定（数字照样给人看）。
    实际依据的那条：达标的里面单只的在前、股票池的在后，取第一条；交易者方程用它的胜率（不重叠的）。
    返回 (过没过, 说明, 依据的那条, 交易者方程的 R)。"""
    if not patterns:
        return False, "没有形态统计", None, None
    enough = [p for p in patterns if p["sample_size"] >= threshold.min_sample_size]
    if threshold.require_beat_baseline:
        below = [p for p in enough if _below_baseline(p)]
        if below:
            parts = []
            for p in below:
                base = (p.get("context") or {}).get("baseline_avg_return_pct")
                parts.append(f"{_scope_name(p)}样本外不重叠的 {p['sample_size']} 笔平均每笔 {p['avg_return_pct']:+.2f}%，"
                             + (f"低于对照 {base:+.2f}%" if base is not None else "没有对照"))
            return False, "够样本的形态统计不能低于对照：" + "；".join(parts), None, None
    qualified = [p for p in patterns if p["qualified"]]
    if not qualified:
        parts = [f"{_scope_name(p)}：" + (p.get("fail_reason") or "").split("未达标: ", 1)[-1] for p in patterns]
        return False, "形态统计没达标（" + "；".join(parts) + "）", None, None
    cited = qualified[0]
    if not has_plan:
        return False, "没有计划，算不了交易者方程", cited, None
    edge = _edge(cited["win_rate"], rr)
    win = cited["win_rate"] * 100
    if edge < st.min_edge:
        return False, (f"交易者方程（按{_scope_name(cited)}的胜率）：胜率 {win:.0f}% × 盈亏比 {rr:.2f} − {100 - win:.0f}%"
                       f" = {edge:+.2f}R，「{st.label}」要求至少 {st.min_edge:g}R"), cited, edge
    base = cited["context"]["baseline_avg_return_pct"]
    return True, (f"{_scope_name(cited)}达标（样本外不重叠的 {cited['sample_size']} 笔，平均 {cited['avg_return_pct']:+.2f}%，"
                  f"对照 {base:+.2f}%）；交易者方程 {edge:+.2f}R"), cited, edge


def _edge(win_rate: float, rr: float) -> float:
    """交易者方程：胜率 × 盈亏比 − (1 − 胜率)，单位 R。"""
    return round(win_rate * rr - (1 - win_rate), 3)


def _tree_nodes(trace, answer_texts: dict, lab: dict) -> list[dict]:
    spec = {n.node_id: n for n in ALL_NODES}
    out = []
    for rec in trace.nodes:
        n = spec[rec.node_id]
        if rec.stage == "diagnosis":
            at = answer_texts.get(rec.node_id, "")
        else:
            at = rec.note
        out.append({"node_id": rec.node_id, "order": rec.order, "stage": rec.stage, "question": n.question,
                    "answer": rec.answer, "answer_text": at, "passed": rec.passed, "note": rec.note})
    return out


# ------------------------------------------------------------------ 主流程 ----

def plain(obj):
    """把 numpy 的数换成 Python 自己的（存库、出接口都要能转 JSON）；NaN、无穷大换成 None。"""
    if isinstance(obj, dict):
        return {k: plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [plain(v) for v in obj]
    if isinstance(obj, np.generic):
        obj = obj.item()
    if isinstance(obj, float) and not math.isfinite(obj):
        return None
    return obj


def request_key(symbol: str, timeframe: str, as_of: str, risk_pct: float, mode: str, stance: str) -> str:
    digest = hashlib.sha1(json.dumps({"risk_pct": risk_pct, "mode": mode, "stance": stance}, sort_keys=True)
                          .encode()).hexdigest()[:12]
    return f"{symbol}|{timeframe}|{as_of}|{digest}"


def analyze(symbol: str, *, timeframe: str = "1d", risk_pct: float | None = None, stance: str | None = None,
            store: PaStore | None = None, save: bool = True, now: datetime | None = None,
            bars: Bars | None = None, mode: str = "program", mode_note: str | None = None,
            pool_lookup=None) -> dict:
    """程序模式的一次分析（AI 模式在 `ai.py`，先调这里拿程序的结果，降级也是它自己处理）。
    `mode` / `mode_note`：结果里写的模式和加在 notes 里的一句说明（"ai_degraded" 给直接调用、想存一条降级记录的地方用），
    存进库的记录和返回的一样（去重的键也按它算）。
    `pool_lookup`：查股票池形态统计的函数（`pool.PoolStats.lookup`），没有就只看单只的。"""
    if mode not in ("program", "ai_degraded"):
        raise PaError("mode 只能是 program 或 ai_degraded")
    tf = normalize_timeframe(timeframe)
    risk = normalize_risk(risk_pct)
    st = get_stance(stance)
    bars = bars or load_bars(symbol, tf, now)
    if len(bars.df) < MIN_BARS:
        raise PaError(f"{bars.name} 只有 {len(bars.df)} 根定下来的{spaced_unit(bars)} K，至少要 {MIN_BARS} 根才分析"
                      + ("（分钟线只取得到最近一段，换短一点的周期试试）" if bars.intraday else ""))
    feats = KlineFeatures(bars.df, bars.unit)
    T = feats.n - 1
    snap = feats.snapshot(T)
    as_of = feats.dates[T]
    threshold = evidence_threshold()
    lab = texts.LABELS
    sym = bars.sym
    is_index = sym.kind == "index"

    # 上一次（先刷新它的跟踪结果，"不来回翻"要用）
    prev = _previous(store, bars, bars.df, as_of)
    if store is not None:
        for r in store.open_runs(sym.canonical, tf):
            tr = track_mod.track(json.loads(r["ref"]), bars.df)
            if tr["status"] and tr["status"] != r["outcome"]:
                store.set_outcome(r["id"], tr["status"], tr)
        resolve_predictions(store, sym.canonical, tf, feats)        # 以前的预测先对答案，"上一次"里要显示

    # 方向
    direction = trend_direction(snap.trend)
    blockers: list[str] = []
    short_allowed = sym.market != "CN"
    if direction == "none":
        blockers.append("趋势是震荡（第 1 问），没有可以顺着做的方向")
    elif direction == "short" and not short_allowed:
        blockers.append("趋势向下，但 A 股普通账户不能做空，下降趋势里不出计划")
    if snap.confidence < st.min_confidence:
        blockers.append(f"诊断把握度 {snap.confidence:g} 低于「{st.label}」这一档的下限 {st.min_confidence:g}")
    cont = checks_mod.continuity_check(prev, direction)
    if not cont["ok"]:
        blockers.append(cont["message"])

    # 形态和计划
    can_plan = direction in ("long", "short") and (direction == "long" or short_allowed)
    choice = choose(feats, snap, direction, st, bars.tick, risk) if can_plan else Choice(None, None, False, [])
    plan = choice.plan

    # 证据
    evidence = core_evidence(bars, as_of, threshold)
    patterns: list[dict] = []
    pool_note = None
    if can_plan:
        patterns.append(pattern_evidence(bars, feats, direction, st, risk, as_of, len(CORE_STRATEGIES) + 1, threshold))
        pooled, pool_note = _pool_patterns(pool_lookup, bars, tf, direction, st, as_of, len(CORE_STRATEGIES) + 2,
                                           threshold)
        patterns.extend(pooled)
        evidence.extend(patterns)

    # 闸门
    rr = plan.rr_ratio if plan else 0.0
    rr_note = ""
    if plan is None and can_plan:
        rr_note = "没有算得出入场、止损、止盈三个价的形态（多半是上方没有前高、也量不出最近一段的幅度）"
    elif plan is not None and rr < st.min_rr:
        rr_note = f"盈亏比 {rr:.2f} 低于「{st.label}」这一档的下限 {st.min_rr:g}"
    elif plan is not None:
        rr_note = f"盈亏比 {rr:.2f}，「{st.label}」这一档的下限是 {st.min_rr:g}"
    ev_ok, ev_note, cited = False, "", None
    if patterns:
        ev_ok, ev_note, cited, _ = evidence_gate(patterns, threshold, rr, plan is not None, st)
    risk_note = (f"仓位上限按你设的单笔风险额度 {risk:g}% 算出（{plan.position_size_pct:g}%），不会超"
                 if plan else "没有计划")
    if is_index:
        entry_ok, entry_note = False, "指数不能直接交易，没有入场方式（可以看对应的 ETF）"
    elif choice.setup is None:
        entry_ok, entry_note = False, "没有认得出的入场形态"
    elif choice.accepted:
        entry_ok = True
        entry_note = (f"{lab['setup'][choice.setup.id]}（{choice.setup.grade} 档：{lab['grade'][choice.setup.grade]}），"
                      f"用{lab['order_type'][choice.setup.order_type]}")
    else:
        entry_ok = False
        entry_note = (f"能认出的只有{lab['setup'][choice.setup.id]}的 {choice.setup.grade} 档（{lab['grade'][choice.setup.grade]}），"
                      f"「{st.label}」这一档不认")
    answers = snap.answers()
    trace = evaluate_decision_tree(
        answers, proposed_direction=direction, rr_ratio=rr, evidence_qualified=ev_ok, within_risk_budget=True,
        entry_setup=choice.setup.id if choice.setup else "none", direction_blockers=blockers, min_rr=max(st.min_rr, HARD_MIN_RR),
        rr_note=rr_note, evidence_note=ev_note, risk_note=risk_note, entry_accepted=entry_ok, entry_note=entry_note)
    action, order_type = trace.final_action, trace.final_order_type
    trade = action == "trade" and plan is not None

    # 决策
    diag = _diagnosis(bars, snap, as_of, risk_events(bars, feats, snap))
    diag_ref = f"diag_{sym.canonical}_{tf}_{as_of.replace(' ', '_').replace(':', '')}"
    evidence_store = {e["evidence_id"]: Evidence(**{k: e[k] for k in Evidence.__dataclass_fields__}) for e in evidence}
    ctx_map = {e["evidence_id"]: e["context"] for e in evidence if e.get("context")}
    raw_decision = {
        "action": action, "order_type": order_type if trade else "none",
        "direction": direction if direction in ("long", "short") and can_plan else "none",
        "entry": plan.entry if trade else 0.0, "stop_loss": plan.stop_loss if trade else 0.0,
        "take_profit": plan.take_profit if trade else 0.0, "rr_ratio": plan.rr_ratio if trade else 0.0,
        "position_size_pct": plan.position_size_pct if trade else 0.0, "confidence": snap.confidence,
        "evidence_ids": ([cited["evidence_id"]] if trade and cited else [p["evidence_id"] for p in patterns]),
        "diagnosis_ref": diag_ref,
        "notes": trace.reason,
    }
    verdict = validate_decision(raw_decision, evidence_store=evidence_store, diagnosis_refs={diag_ref},
                                threshold=threshold, evidence_context=ctx_map)
    decision = verdict.decision.to_dict()
    if verdict.downgraded:              # 第二道把关：引用的证据按门槛重新核对，没过就降成观察，计划不给
        trade = False

    plan_public = plan.public() if trade else None
    checks = ([{"id": "final_bars", "ok": True,
                "message": "只用已经定下来的 K 线" + ("（今天的日 K 还没定下来，没用）" if bars.dropped_day else
                                                 f"（最后 {bars.dropped_bars} 根还没定下来，没用）" if bars.dropped_bars else "")}]
              + checks_mod.diagnosis_checks(diag, snap)
              + checks_mod.plan_checks(plan_public, snap, risk, short_allowed=short_allowed)
              + [cont,
                 {"id": "evidence_recheck", "ok": not verdict.downgraded,
                  "message": ("决策引用的证据按门槛重新核对过" if not verdict.downgraded else
                              "决策引用的证据重新核对没过，结论降成观察：" + "；".join(verdict.downgrade_reasons))}])
    draft = None
    if st.draft and not trade and plan is not None:
        draft = {**plan.public(), "blocked_by": [trace.reason] + list(verdict.downgrade_reasons)}

    next_bar, next_phase = _predictions(feats, T)
    notes = [_as_of_text(bars, as_of)]
    if mode_note:
        notes.append(mode_note)
    notes.extend(intraday_notes(bars))
    if bars.dropped_day:
        notes.append("今天的日 K 还没定下来（收盘后还要等一会儿），用的是上一个交易日为止的数据")
    if bars.dropped_period:
        notes.append(f"这一{'周' if tf == '1w' else '个月'}还没过完，最后一根{bars.unit} K 不算")
    if bars.degraded and bars.quality_note:
        notes.append(bars.quality_note)
    if pool_note:
        notes.append(pool_note)
    if is_index:
        notes.append("指数不能直接交易，这里只给诊断和证据")
    if direction == "short" and not short_allowed:
        notes.append("A 股普通账户不能做空：下降趋势里不出计划")
    if st.id != "conservative":
        notes.append(f"交易倾向是「{st.label}」：" + "；".join(st.effects()[:4]))
    notes.append("策略是纪律，不是预测：每个结论都附上了证据、对照和局限")

    result = {
        "record_id": None, "symbol": sym.canonical, "name": bars.name, "market": sym.market, "timeframe": tf,
        "as_of": as_of, "mode": mode, "stance": st.public(), "risk_pct": risk, "notes": notes,
        "diagnosis": diag, "answers": answers, "levels": [lv.to_dict() for lv in snap.levels],
        "tree": {"nodes": _tree_nodes(trace, _answer_texts(snap, bars.tick), lab), "stopped_at": trace.stopped_at,
                 "final_action": trace.final_action, "final_order_type": trace.final_order_type, "reason": trace.reason},
        "decision": decision, "plan": plan_public, "draft": draft, "evidence": evidence, "checks": checks,
        "previous": _previous_public(prev, decision["action"], decision["direction"], store, bars),
        "next_bar": next_bar, "next_phase": next_phase, "usage": None,
        "features": {**snapshot_dict(snap), "tick": bars.tick, "lot": bars.lot},
        "intraday": intraday_info(bars),
        "disclaimer": texts.DISCLAIMER,
    }
    result = plain(result)

    if store is not None and save:
        persist(store, result, bars=bars, close=float(snap.close), key_mode=mode)
        save_predictions(store, result, method="history", next_bar=result["next_bar"], next_phase=result["next_phase"])
    return result


def intraday_notes(bars: Bars) -> list[str]:
    """分钟周期要知道的几件事（日线、周线、月线没有）。"""
    if not bars.intraday:
        return []
    lab = labels_of(bars)
    out = [f"分钟周期只取得到最近一段：这次是 {lab[0]} ~ {lab[1]} 的 {len(bars.df)} 根{spaced_unit(bars)} K（不复权价）；"
           "证据只有这只股票自己这一段的，样本外只有几十根，形态统计多半到不了 30 笔"]
    if bars.dropped_bars:
        out.append(f"最后 {bars.dropped_bars} 根{spaced_unit(bars)} K 还没定下来（走完以后再过 2 分钟才算；收盘那根要等到 A 股 15:35、"
                   "港股美股 16:20），没用")
    if bars.cut_from:
        out.append(f"{bars.cut_from} 有除权除息：分钟 K 是不复权价，前后对不上，只用这一天起的")
    elif bars.degraded:
        out.append("复权数据没取到，认不出这一段分钟 K 里有没有除权除息；有的话前后的价位对不上")
    if bars.approx:
        out.append("港股的分钟 K 由每分钟的价格合成，开高低比真实的窄一点，碰没碰到止损止盈会有出入")
    if bars.rules.t_plus_1:
        out.append("A 股当天买的当天不能卖：分钟线上按交易日算，成交那天剩下的几根都不能出场")
    return out


def intraday_info(bars: Bars) -> dict | None:
    """分钟周期的几样，给页面画图、写说明用（日线、周线、月线是 None）：这一段从哪根到哪根（时刻标签和 as_of 同一套）、几根、
    来源、开高低是不是近似的（港股）、从哪天起用的（这一段里有除权除息时）、去掉了几根还没定下来的、复权数据没取到（认不出除权），
    以及股票池的形态统计为什么没有。"""
    if not bars.intraday:
        return None
    first, last = labels_of(bars)
    return {"period": INTRADAY.get(bars.timeframe), "first": first, "last": last, "bars": int(len(bars.df)),
            "source": bars.source, "approx": bool(bars.approx), "cut_from": bars.cut_from,
            "dropped_bars": int(bars.dropped_bars), "degraded": bool(bars.degraded), "pool_note": texts.INTRADAY_POOL_NOTE}


def labels_of(bars: Bars) -> list[str]:
    return bar_labels(bars.df["date"].iloc[[0, -1]])[0] if len(bars.df) else ["", ""]


def persist(store: PaStore, result: dict, *, bars: Bars, close: float, key_mode: str) -> str:
    """存一条分析记录（去重的键按"股票 + 周期 + 数据日期 + 请求摘要"，key_mode 进摘要），返回记录 id，
    result["record_id"] 也改成它。AI 模式（`ai.py`）也走这里。"""
    tf, as_of = result["timeframe"], result["as_of"]
    ref = track_mod.make_ref(as_of, close, result.get("plan"), bars.rules.t_plus_1, tf, bars.tick)
    key = request_key(result["symbol"], tf, as_of, result["risk_pct"], key_mode, (result.get("stance") or {}).get("id", ""))
    result["record_id"] = store.save_run(result, key, ref)
    return result["record_id"]


def save_predictions(store: PaStore, result: dict, *, method: str, next_bar: dict | None = None,
                     next_phase: dict | None = None) -> None:
    """记下这次的预测（method：history 按历史数的 / ai 模型给的），等下一根、下一段定下来对答案。"""
    for kind, p in (("next_bar", next_bar), ("next_phase", next_phase)):
        if p is None:
            continue
        store.save_prediction(
            symbol=result["symbol"], timeframe=result["timeframe"], as_of=result["as_of"], kind=kind, method=method,
            horizon=1 if kind == "next_bar" else stats.PHASE_HORIZON, unpredictable=p["unpredictable"],
            predicted=p.get("direction") if kind == "next_bar" else p.get("phase"),
            probabilities=p["probabilities"], base_rate=p["basis"]["base_rate"])


def evidence_for(symbol: str, *, timeframe: str = "1d", stance: str | None = None, risk_pct: float | None = None,
                 now: datetime | None = None, bars: Bars | None = None, pool_lookup=None) -> dict:
    """`GET /api/evidence`：三个自有策略 + 价格行为规则做多（港股、美股再加做空）的形态统计（单只的；
    有存好的股票池统计也一起给）。"""
    tf = normalize_timeframe(timeframe)
    st = get_stance(stance)
    risk = normalize_risk(risk_pct)
    bars = bars or load_bars(symbol, tf, now)
    if len(bars.df) < MIN_BARS:
        raise PaError(f"{bars.name} 只有 {len(bars.df)} 根定下来的{spaced_unit(bars)} K，至少要 {MIN_BARS} 根才算证据"
                      + ("（分钟线只取得到最近一段，换短一点的周期试试）" if bars.intraday else ""))
    feats = KlineFeatures(bars.df, bars.unit)
    as_of = feats.dates[-1]
    threshold = evidence_threshold()
    evidence = core_evidence(bars, as_of, threshold)
    idx = len(CORE_STRATEGIES) + 1
    pool_notes: list[str] = []
    for direction in ("long", "short") if bars.sym.market != "CN" else ("long",):
        evidence.append(pattern_evidence(bars, feats, direction, st, risk, as_of, idx, threshold))
        idx += 1
        pooled, note = _pool_patterns(pool_lookup, bars, tf, direction, st, as_of, idx, threshold)
        evidence.extend(pooled)
        idx += len(pooled)
        if note and note not in pool_notes:
            pool_notes.append(note)
    notes = [_as_of_text(bars, as_of, weekday=False), *intraday_notes(bars), *texts.EVIDENCE_NOTES, *pool_notes]
    if bars.sym.market == "CN":
        notes.append("A 股普通账户不能做空，只算做多方向")
    return plain({"symbol": bars.sym.canonical, "name": bars.name, "timeframe": tf, "as_of": as_of, "stance": st.public(),
                  "evidence": evidence, "notes": notes, "intraday": intraday_info(bars), "disclaimer": texts.DISCLAIMER})


def track_run(store: PaStore, rid: str, now: datetime | None = None) -> dict | None:
    ref = store.get_ref(rid)
    if ref is None:
        return None
    if ref.get("final"):
        return ref["final"]                     # 结果已经定了，不再取行情
    payload = store.get_run(rid) or {}
    bars = load_bars(payload.get("symbol") or "", ref.get("timeframe") or "1d", now)
    out = track_mod.track(ref, bars.df)
    if out["status"]:
        store.set_outcome(rid, out["status"], out)
    try:
        resolve_predictions(store, bars.sym.canonical, bars.timeframe, KlineFeatures(bars.df, bars.unit))
    except (ValueError, IndexError):
        pass
    return out
