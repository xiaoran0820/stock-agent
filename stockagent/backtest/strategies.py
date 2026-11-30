"""策略库。每个策略把行情变成"目标仓位"序列（0~1），由引擎负责撮合。

目标仓位在每根 K 线收盘后确定，只用到当根及之前的数据（没有未来函数）；
引擎默认在下一根 K 线开盘成交。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

import numpy as np
import pandas as pd

from .. import indicators as ind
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
    k = np.floor((c / base - 1.0) / step + 1e-9)
    return np.clip(0.5 - k / (2.0 * levels), 0.0, 1.0)


def _custom(df, p, i0):
    try:
        entry = expr_mod.evaluate(p["buy_when"], df)
        exit_ = expr_mod.evaluate(p["sell_when"], df)
    except expr_mod.ExprError as exc:
        raise StrategyError(str(exc)) from None
    return _hold_state(entry, exit_)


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
    Strategy("grid", "网格交易", "以区间起点价格为基准持半仓，每下跌一格加仓、每上涨一格减仓，适合震荡行情。", (
        Param("step_pct", "格距(%)", "float", 5.0, 0.5, 30),
        Param("levels", "单侧格数", "int", 4, 1, 20, help="基准价上下各多少格；跌满格数满仓，涨满格数清仓"),
    ), _grid),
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
            if p.type == "int":
                if isinstance(v, bool) or float(v) != int(float(v)):
                    raise ValueError
                v = int(float(v))
            elif p.type == "float":
                if isinstance(v, bool):
                    raise ValueError
                v = float(v)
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
        except StrategyError:
            raise
        except (TypeError, ValueError):
            raise StrategyError(f"参数 {p.name}（{p.label}）应为 {p.type} 类型，收到 {v!r}") from None
        if p.type in ("int", "float"):
            if not np.isfinite(v):
                raise StrategyError(f"参数 {p.name} 不是有效数字")
            if (p.min is not None and v < p.min) or (p.max is not None and v > p.max):
                raise StrategyError(f"参数 {p.name}（{p.label}）应在 {p.min:g} ~ {p.max:g} 之间，收到 {v:g}")
        out[p.name] = v
    return out


def warmup_bars(name: str, params: dict) -> int:
    """指标需要的预热 K 线数（指数平滑类取 3 倍周期）。"""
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
    if name == "custom":
        return "自定义条件"
    return name
