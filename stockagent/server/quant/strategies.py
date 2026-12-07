"""策略库。每个策略把行情变成"目标仓位"序列（0~1），由引擎负责撮合。

目标仓位在每根 K 线收盘后确定，只用到当根及之前的数据（没有未来函数）；
引擎默认在下一根 K 线开盘成交。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable

import numpy as np
import pandas as pd

from ... import indicators as ind
from . import expr as expr_mod


class StrategyError(ValueError):
    """策略名或参数不合法。"""


@dataclass(frozen=True)
class Param:
    name: str
    label: str
    type: str                 # int | float | choice | bool | expr
    default: object
    min: float | None = None
    max: float | None = None
    choices: tuple[str, ...] = ()
    help: str = ""


@dataclass(frozen=True)
class Strategy:
    name: str
    title: str
    summary: str
    params: tuple[Param, ...]
    fn: Callable[[pd.DataFrame, dict, int], np.ndarray] = field(repr=False, compare=False, default=None)  # type: ignore[assignment]

    def spec(self) -> dict:
        return {
            "name": self.name, "title": self.title, "summary": self.summary,
            "params": [{k: v for k, v in {
                "name": p.name, "label": p.label, "type": p.type, "default": p.default,
                "min": p.min, "max": p.max, "choices": list(p.choices) or None, "help": p.help or None,
            }.items() if v is not None} for p in self.params],
        }


def _hold_state(entry: pd.Series, exit_: pd.Series) -> np.ndarray:
    """入场/出场信号 -> 持仓状态（0/1）。同一天两者都触发时按出场处理。"""
    e = entry.fillna(False).to_numpy(dtype=bool)
    x = exit_.fillna(False).to_numpy(dtype=bool)
    out = np.zeros(len(e))
    holding = False
    for i in range(len(e)):
        if holding and x[i]:
            holding = False
        elif not holding and e[i] and not x[i]:
            holding = True
        out[i] = 1.0 if holding else 0.0
    return out


def _ma(x: pd.Series, n: int, kind: str) -> pd.Series:
    return ind.ema(x, n) if kind == "ema" else ind.sma(x, n)


def _flag(cond: pd.Series) -> np.ndarray:
    return cond.fillna(False).to_numpy(dtype=bool).astype(float)


# ---------------------------------------------------------------- 各策略 ----

def _buy_hold(df, p, i0):
    return np.ones(len(df))


def _ma_cross(df, p, i0):
    if p["fast"] >= p["slow"]:
        raise StrategyError("双均线策略要求 快线周期 < 慢线周期")
    fast, slow = _ma(df["close"], p["fast"], p["ma_type"]), _ma(df["close"], p["slow"], p["ma_type"])
    return _flag((fast > slow) & slow.notna() & ind.sma(df["close"], p["slow"]).notna())


def _ma_trend(df, p, i0):
    m = _ma(df["close"], p["period"], p["ma_type"])
    return _flag((df["close"] > m) & ind.sma(df["close"], p["period"]).notna())


def _macd(df, p, i0):
    if p["fast"] >= p["slow"]:
        raise StrategyError("MACD 要求 快线周期 < 慢线周期")
    dif, dea, _ = ind.macd(df["close"], p["fast"], p["slow"], p["signal"])
    cond = dif > dea
    if p["above_zero"]:
        cond &= dif > 0
    ready = pd.Series(np.arange(len(df)) >= p["slow"] + p["signal"], index=df.index)
    return _flag(cond & ready)


def _rsi(df, p, i0):
    if p["buy_below"] >= p["sell_above"]:
        raise StrategyError("RSI 策略要求 买入阈值 < 卖出阈值")
    r = ind.rsi(df["close"], p["period"])
    return _hold_state(r < p["buy_below"], r > p["sell_above"])


def _kdj(df, p, i0):
    k, d, j = ind.kdj(df["high"], df["low"], df["close"], p["n"], p["m1"], p["m2"])
    entry = ind.cross_above(k, d)
    if p["buy_below"] < 100:
        entry &= k < p["buy_below"]
    ready = pd.Series(np.arange(len(df)) >= p["n"] * 3, index=df.index)
    return _hold_state(entry & ready, ind.cross_below(k, d))


def _bollinger(df, p, i0):
    up, mid, low = ind.boll(df["close"], p["period"], p["k"])
    c = df["close"]
    if p["mode"] == "breakout":
        return _hold_state(c > up, c < mid)
    return _hold_state(c < low, c > (up if p["exit_at"] == "upper" else mid))


def _donchian(df, p, i0):
    hi = ind.highest(df["high"], p["entry"]).shift(1)
    lo = ind.lowest(df["low"], p["exit"]).shift(1)
    return _hold_state(df["close"] > hi, df["close"] < lo)


def _momentum(df, p, i0):
    ret = df["close"].pct_change(p["lookback"])
    return _flag(ret > p["threshold_pct"] / 100.0)


def _grid(df, p, i0):
    c = df["close"].to_numpy()
    base = float(c[max(i0 - 1, 0)])
    step, levels = p["step_pct"] / 100.0, p["levels"]
    x = (c / base - 1.0) / step
    # 离基准价走满了几整格，向上向下都往 0 的方向取整（1e-9 抵消浮点误差：正好 -5% 要算跌满 1 格）
    k = np.where(x >= 0, np.floor(x + 1e-9), np.ceil(x - 1e-9))
    return np.clip(0.5 - k / (2.0 * levels), 0.0, 1.0)


def _custom(df, p, i0):
    try:
        entry = expr_mod.evaluate(p["buy_when"], df)
        exit_ = expr_mod.evaluate(p["sell_when"], df)
    except expr_mod.ExprError as exc:
        raise StrategyError(str(exc)) from None
    return _hold_state(entry, exit_)


# 下面三个是这个项目自己加的（docs/strategy-plan.md 第 5.2 节），参数取文献里的常用值，没有在任何股票上调过。

def _monthly(raw: np.ndarray, df: pd.DataFrame) -> np.ndarray:
    """每月第一个交易日收盘后按 raw 调整一次，月中不变（第一根也算一次调整）。只看当天和前一天的日期，不用未来数据。"""
    d = df["date"]
    month = (d.dt.year * 12 + d.dt.month).to_numpy()
    start = np.ones(len(df), dtype=bool)
    start[1:] = month[1:] != month[:-1]
    last = np.maximum.accumulate(np.where(start, np.arange(len(df)), 0))
    return np.asarray(raw, dtype=float)[last]


def _chandelier(df, p, i0):
    """海龟的突破入场 + LeBeau 的吊灯止损：收盘价突破前 N 日最高价转为持有；
    持有期间收盘价跌破「持有以来的最高价 − k × ATR」转为空仓。同一天既突破又跌破止损线，按空仓算。"""
    high, close = df["high"].to_numpy(dtype=float), df["close"].to_numpy(dtype=float)
    hi = ind.highest(df["high"], p["entry"]).shift(1).to_numpy(dtype=float)
    atr = ind.atr(df["high"], df["low"], df["close"], p["atr_period"]).to_numpy(dtype=float)
    k = p["atr_mult"]
    out = np.zeros(len(df))
    holding, peak = False, 0.0
    for i in range(len(df)):
        if holding:
            peak = max(peak, high[i])
            holding = not close[i] < peak - k * atr[i]
        elif np.isfinite(hi[i]) and np.isfinite(atr[i]) and close[i] > hi[i]:
            peak = high[i]
            holding = not close[i] < peak - k * atr[i]
        out[i] = 1.0 if holding else 0.0
    return out


def _vol_target(df, p, i0):
    """Moskowitz、Ooi、Pedersen（2012）的时间序列动量，只做多：每月调整一次，过去 N 日涨了就持有，
    仓位 = min(1, 目标波动 ÷ 近期年化波动)，四舍五入到 10%；没涨空仓。近期波动按日收益的指数加权标准差估（质心 vol_com 日）。"""
    close = df["close"]
    mom = close / close.shift(p["lookback"]) - 1.0
    sigma = (close / close.shift(1) - 1.0).ewm(com=p["vol_com"], min_periods=p["vol_com"]).std() * np.sqrt(252)
    with np.errstate(divide="ignore", invalid="ignore"):
        size = np.minimum(1.0, (p["target_vol_pct"] / 100.0) / sigma.to_numpy(dtype=float))
    size = np.floor(size * 10 + 0.5) / 10                      # 四舍五入到 10%（np.round 遇到 .5 取偶）
    ready = mom.notna().to_numpy() & np.isfinite(size)
    raw = np.where(ready & (mom.to_numpy(dtype=float) > 0), size, 0.0)
    return _monthly(raw, df)


def _trend_vote(df, p, i0):
    """Hurst、Ooi、Pedersen（2017）把 1、3、12 个月的时间序列动量合在一起；这里做成只做多的多数表决：
    每月调整一次，短、中、长三个周期里至少 need 个是涨的就持有。"""
    if not p["short"] < p["mid"] < p["long"]:
        raise StrategyError("三个周期要从短到长：短周期 < 中周期 < 长周期")
    close = df["close"]
    votes = sum((close / close.shift(p[k]) - 1.0 > 0).astype(int) for k in ("short", "mid", "long"))
    ready = close.shift(p["long"]).notna()
    return _monthly(_flag((votes >= p["need"]) & ready), df)


_MA_TYPE = Param("ma_type", "均线类型", "choice", "sma", choices=("sma", "ema"), help="sma 简单均线 / ema 指数均线")

STRATEGIES: dict[str, Strategy] = {s.name: s for s in [
    Strategy("buy_hold", "买入持有", "区间开始时买入并一直持有，常用作对照基准。", (), _buy_hold),
    Strategy("ma_cross", "双均线交叉", "快线在慢线上方时持有（金叉买入、死叉卖出），趋势跟随。", (
        Param("fast", "快线周期", "int", 5, 2, 250),
        Param("slow", "慢线周期", "int", 20, 3, 500),
        _MA_TYPE,
    ), _ma_cross),
    Strategy("ma_trend", "单均线趋势", "收盘价站上 N 日均线持有，跌破卖出。", (
        Param("period", "均线周期", "int", 20, 2, 500),
        _MA_TYPE,
    ), _ma_trend),
    Strategy("macd", "MACD 金叉死叉", "DIF 在 DEA 上方时持有；可要求 DIF 同时在零轴上方。", (
        Param("fast", "快线周期", "int", 12, 2, 100),
        Param("slow", "慢线周期", "int", 26, 3, 250),
        Param("signal", "信号线周期", "int", 9, 2, 100),
        Param("above_zero", "仅零轴上方", "bool", False, help="为真时只在 DIF>0 时持有"),
    ), _macd),
    Strategy("rsi", "RSI 超卖反弹", "RSI 低于买入阈值时买入，高于卖出阈值时卖出，均值回归。", (
        Param("period", "RSI 周期", "int", 14, 2, 100),
        Param("buy_below", "买入阈值", "float", 30, 1, 60),
        Param("sell_above", "卖出阈值", "float", 70, 40, 99),
    ), _rsi),
    Strategy("kdj", "KDJ 金叉死叉", "K 上穿 D 买入、下穿卖出；可限定只在低位金叉时买。", (
        Param("n", "RSV 周期", "int", 9, 2, 100),
        Param("m1", "K 平滑", "int", 3, 1, 20),
        Param("m2", "D 平滑", "int", 3, 1, 20),
        Param("buy_below", "金叉时 K 上限", "float", 100, 5, 100, help="设 100 表示不限制；如 30 表示只做低位金叉"),
    ), _kdj),
    Strategy("bollinger", "布林带", "reversion：跌破下轨买入、回到中轨（或上轨）卖出；breakout：突破上轨买入、跌破中轨卖出。", (
        Param("period", "周期", "int", 20, 5, 250),
        Param("k", "标准差倍数", "float", 2.0, 0.5, 4.0),
        Param("mode", "模式", "choice", "reversion", choices=("reversion", "breakout")),
        Param("exit_at", "回归模式卖点", "choice", "mid", choices=("mid", "upper")),
    ), _bollinger),
    Strategy("donchian", "唐奇安通道突破（海龟）", "收盘价突破前 N 日最高价买入，跌破前 M 日最低价卖出。", (
        Param("entry", "入场通道周期", "int", 20, 2, 250),
        Param("exit", "出场通道周期", "int", 10, 2, 250),
    ), _donchian),
    Strategy("momentum", "动量", "过去 N 日涨幅高于阈值时持有，否则空仓。", (
        Param("lookback", "回看天数", "int", 60, 2, 500),
        Param("threshold_pct", "涨幅阈值(%)", "float", 0.0, -50, 200),
    ), _momentum),
    Strategy("grid", "网格交易", "以区间起点价格为基准持半仓，离基准价每跌满一格加一档仓位、每涨满一格减一档，适合震荡行情。", (
        Param("step_pct", "格距(%)", "float", 5.0, 0.5, 30),
        Param("levels", "单侧格数", "int", 4, 1, 20, help="基准价上下各多少格；跌满格数满仓，涨满格数清仓"),
    ), _grid),
    Strategy("chandelier", "突破 + 吊灯止损", "收盘价突破前 N 日最高价时持有；持有以后，收盘价跌破「持有以来的最高价 − k × ATR」时空仓。"
             "海龟的突破入场加上随价格上移的止损线。", (
        Param("entry", "突破周期", "int", 55, 5, 250, help="收盘价高过前这么多天的最高价时转为持有"),
        Param("atr_period", "ATR 周期", "int", 22, 2, 100),
        Param("atr_mult", "ATR 倍数", "float", 3.0, 0.5, 10, help="止损线 = 持有以来的最高价 − 倍数 × ATR"),
    ), _chandelier),
    Strategy("vol_target", "动量 + 波动率定仓", "每月第一个交易日调整一次：过去 N 日涨了就持有，没涨就空仓；"
             "持有时仓位 = 目标波动 ÷ 近期波动（最多满仓），波动大时拿得少。", (
        Param("lookback", "动量回看天数", "int", 252, 20, 750, help="252 个交易日约 12 个月"),
        Param("target_vol_pct", "目标年化波动(%)", "float", 40.0, 5, 100,
              help="近期年化波动高于它时按比例减仓；40% 大约是单只股票的平均波动"),
        Param("vol_com", "波动估计质心(日)", "int", 60, 5, 250, help="按日收益的指数加权标准差估近期波动，越大越平滑"),
    ), _vol_target),
    Strategy("trend_vote", "三个周期表决", "每月第一个交易日调整一次：看过去短、中、长三个周期的涨跌，"
             "至少有指定个数是涨的就持有，否则空仓。", (
        Param("short", "短周期", "int", 21, 5, 250, help="21 个交易日约 1 个月"),
        Param("mid", "中周期", "int", 63, 10, 500, help="63 个交易日约 3 个月"),
        Param("long", "长周期", "int", 252, 20, 750, help="252 个交易日约 12 个月"),
        Param("need", "持有需要的票数", "int", 2, 1, 3, help="1：任一周期涨就持有；3：三个都涨才持有"),
    ), _trend_vote),
    Strategy("custom", "自定义条件", "用条件表达式定义买入和卖出条件（见表达式语法）。", (
        Param("buy_when", "买入条件", "expr", "", help="例：cross_above(ma(close,5), ma(close,20)) and volume > 1.5*ma(volume,20)"),
        Param("sell_when", "卖出条件", "expr", "", help="例：close < ma(close,20) or rsi(14) > 80"),
    ), _custom),
]}


def list_strategies() -> list[dict]:
    return [s.spec() for s in STRATEGIES.values()]


def normalize_params(name: str, params: dict | None) -> dict:
    """补默认值、做类型转换和范围检查。"""
    if name not in STRATEGIES:
        raise StrategyError(f"没有名为 {name} 的策略，可用：{'、'.join(STRATEGIES)}")
    strat = STRATEGIES[name]
    params = dict(params or {})
    known = {p.name for p in strat.params}
    unknown = [k for k in params if k not in known]
    if unknown:
        raise StrategyError(f"策略 {name} 没有参数 {unknown}，可用参数：{sorted(known) or '无'}")
    out: dict = {}
    for p in strat.params:
        v = params.get(p.name, p.default)
        try:
            if p.type in ("int", "float"):
                if isinstance(v, bool):
                    raise ValueError
                x = float(v)                    # "inf"、1e999 在这里变成 inf；几百位的整数会抛 OverflowError
                if not math.isfinite(x):
                    raise StrategyError(f"参数 {p.name} 不是有效数字")
                if p.type == "int" and x != int(x):
                    raise ValueError
                v = int(x) if p.type == "int" else x
            elif p.type == "bool":
                if isinstance(v, str):
                    v = v.strip().lower() in ("1", "true", "yes", "是")
                v = bool(v)
            elif p.type == "choice":
                v = str(v).lower()
                if v not in p.choices:
                    raise StrategyError(f"参数 {p.name} 只能取 {list(p.choices)}")
            elif p.type == "expr":
                v = str(v or "").strip()
                if not v:
                    raise StrategyError(f"自定义策略必须提供 {p.name}（{p.label}）")
                try:                            # 先解析一遍：语法错在这里报，不然要到算预热（warmup_bars）时才漏出来
                    expr_mod.max_window(v)
                except expr_mod.ExprError as exc:
                    raise StrategyError(f"{p.label}：{exc}") from None
        except StrategyError:
            raise
        except (TypeError, ValueError, OverflowError):
            shown = repr(v) if len(repr(v)) <= 40 else repr(v)[:37] + "..."
            raise StrategyError(f"参数 {p.name}（{p.label}）应为 {p.type} 类型，收到 {shown}") from None
        if p.type in ("int", "float"):
            if (p.min is not None and v < p.min) or (p.max is not None and v > p.max):
                raise StrategyError(f"参数 {p.name}（{p.label}）应在 {p.min:g} ~ {p.max:g} 之间，收到 {v:g}")
        out[p.name] = v
    return out


# 新加的三个策略按实际用到的窗口算预热（指数加权取 3 倍质心；每月调整的再留一个月），
# 不套下面"每个数字参数都当周期、乘 3"的通用算法：252 日的窗口按通用算法要预热 761 根，取数多出两年。
# 吊灯止损带状态（持有以来的最高价）：窗口 + 1 根只够指标，区间开头"是不是持有"还取决于预热给了几根
# （默认参数 61 根时，40 条随机行情 2000 个起点里 6.5% 开头状态和给全部历史时不一样），所以按 3 倍窗口留，量过是 0。
_WARMUP = {
    "chandelier": lambda p: 3 * max(p["entry"], p["atr_period"]),
    "vol_target": lambda p: max(p["lookback"] + 1, 3 * p["vol_com"]) + 25,
    "trend_vote": lambda p: p["long"] + 1 + 25,
}


def warmup_bars(name: str, params: dict) -> int:
    """指标需要的预热 K 线数（指数平滑类取 3 倍周期）。"""
    if name in _WARMUP:
        full = {p.name: p.default for p in STRATEGIES[name].params}
        full.update(params or {})
        return int(min(max(60, _WARMUP[name](full) + 5), 1600))
    windows = [int(v) for k, v in params.items()
               if isinstance(v, (int, float)) and not isinstance(v, bool) and k not in ("levels",)]
    if name == "custom":
        windows = [expr_mod.max_window(params["buy_when"]), expr_mod.max_window(params["sell_when"])]
    biggest = max([w for w in windows if w > 0] or [1])
    return int(min(max(60, biggest * 3 + 5), 1600))


def compute_target(name: str, params: dict, df: pd.DataFrame, i0: int) -> np.ndarray:
    target = np.asarray(STRATEGIES[name].fn(df, params, i0), dtype=float)
    if len(target) != len(df):
        raise StrategyError("策略输出长度与行情不一致")
    return np.clip(np.nan_to_num(target, nan=0.0), 0.0, 1.0)


def describe(name: str, params: dict) -> str:
    """生成人能读懂的一行策略说明。"""
    p = params
    if name == "buy_hold":
        return "买入持有"
    if name == "ma_cross":
        return f"{p['fast']}/{p['slow']}日{'EMA' if p['ma_type'] == 'ema' else ''}双均线"
    if name == "ma_trend":
        return f"站上{p['period']}日{'EMA' if p['ma_type'] == 'ema' else '均'}线持有"
    if name == "macd":
        return f"MACD({p['fast']},{p['slow']},{p['signal']})" + ("零轴上方" if p["above_zero"] else "")
    if name == "rsi":
        return f"RSI{p['period']} <{p['buy_below']:g}买 >{p['sell_above']:g}卖"
    if name == "kdj":
        return f"KDJ({p['n']},{p['m1']},{p['m2']})金叉" + (f"(K<{p['buy_below']:g})" if p["buy_below"] < 100 else "")
    if name == "bollinger":
        return f"布林带({p['period']},{p['k']:g}){'突破' if p['mode'] == 'breakout' else '回归'}"
    if name == "donchian":
        return f"唐奇安通道({p['entry']}/{p['exit']})"
    if name == "momentum":
        return f"{p['lookback']}日动量>{p['threshold_pct']:g}%"
    if name == "grid":
        return f"网格(格距{p['step_pct']:g}% ×{p['levels']}格)"
    if name == "chandelier":
        return f"{p['entry']}日突破 + 吊灯止损({p['atr_period']}日ATR×{p['atr_mult']:g})"
    if name == "vol_target":
        return f"{p['lookback']}日动量 + 波动率定仓(目标{p['target_vol_pct']:g}%)"
    if name == "trend_vote":
        return f"{p['short']}/{p['mid']}/{p['long']}日涨跌表决(至少{p['need']}票)"
    if name == "custom":
        return "自定义条件"
    return name
