"""图表的指标库：每个指标有参数、输出、口径说明；算在后端（numpy / pandas），前端只管画。

目标是 TalyxTerminal 内置的那一批（它的 `modules/chart/backend/builtin/` 有 44 个脚本），都做了：衍生品三个（资金费率、
未平仓合约量、期现基差）图表这边做好了，数据要行情模块经注册表给（derivs.py），还没给时指标那一行写明；没做的写在
`NOT_DONE`（现在是空的）。另外加了几个 A 股用户常看的（KDJ、BIAS、
TRIX、DMA、PSY、BRAR、VR、多条均线）。

口径（2026-12-08 定，每个指标的 `basis` 里写明）：
- 通达信里有同名指标的（MA、EXPMA、MACD、KDJ、RSI、BOLL、ATR、CCI、WR、BIAS、MTM、ROC、TRIX、DMA、PSY、BRAR、
  VR、OBV、VOL），算法和默认参数照通达信，和行情页 K 线面板用的 `stockagent/indicators.py` 是同一套
  （EMA 从第一根起算、MACD 柱乘 2、BOLL 和 STD 用样本标准差、ATR 用简单平均）；
- 其余照原作者的定义，或者照 TradingView（Talyx 也照它）：Wilder 平滑（RMA）先用前 N 个值的简单平均起头。

任何一根上的值只用那根及以前的数据（一目均衡表的先行线、迟行线只是画的时候平移，值本身不用未来数据），
所以回放时截断数据算出来的，和全量算出来再截断的一样（`tests/test_chart_library.py` 有截断测试）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable

import numpy as np
import pandas as pd

from ... import indicators as ind

MAX_PERIOD = 1000          # 周期参数的上限（K 线最多也就几千根）


class ChartError(ValueError):
    """请求不对、或者数据不够（提示可以直接给用户看）。"""


# ------------------------------------------------------------------ 定义 ----

@dataclass(frozen=True)
class Param:
    key: str
    label: str
    default: object
    kind: str = "int"                   # int | float | choice
    min: float | None = 1
    max: float | None = MAX_PERIOD
    step: float | None = None
    choices: tuple = ()                 # kind=choice：((值, 名字), ...)

    def public(self) -> dict:
        out = {"key": self.key, "label": self.label, "default": self.default, "kind": self.kind}
        if self.kind == "choice":
            out["choices"] = [{"value": v, "label": t} for v, t in self.choices]
        else:
            out.update({"min": self.min, "max": self.max, "step": self.step or (1 if self.kind == "int" else 0.01)})
        return out


@dataclass(frozen=True)
class Output:
    key: str
    label: str                          # 可以带参数，比如 "MA{n1}"
    style: str = "line"                 # line | dash | dots | step | hist | hist_rise | volume | candle | value | hidden
                                        # candle：画蜡烛，开、高、低取 <key>_open / _high / _low 三条（未平仓合约量）
                                        # value：不画，只在图例的读数里显示，按价格的位数（期现基差的标记价、指数价）
    color: str = "c1"                   # 调色板：c1~c6、up、down、muted；前端按主题换成颜色
    width: int = 1
    offset: int | str = 0               # 画的时候平移几根（正数往右）；字符串 = 取哪个参数的值（一目均衡表）
    offset_sign: int = 1


@dataclass(frozen=True)
class Indicator:
    id: str
    name: str
    short: str
    category: str                       # 均线 / 通道 / 趋势 / 摆动 / 波动 / 成交量
    placement: str                      # price（叠在价格上）| price_bottom（价格区底部，自己的隐藏刻度）| pane（单独一栏）
    params: tuple[Param, ...]
    outputs: tuple[Output, ...]
    fn: Callable[[pd.DataFrame, dict, dict], dict]
    basis: str
    description: str
    levels: tuple[float, ...] = ()
    needs_volume: bool = False
    profile: bool = False               # 成交量分布：返回的是一张价位表，不是逐根的值
    check: Callable[[dict], str | None] | None = None      # 参数之间的约束，返回错误说明

    def public(self) -> dict:
        return {"id": self.id, "name": self.name, "short": self.short, "category": self.category,
                "placement": self.placement, "params": [p.public() for p in self.params],
                "outputs": [{"key": o.key, "label": o.label, "style": o.style, "color": o.color, "width": o.width,
                             **({"offset": o.offset, "offset_sign": o.offset_sign} if o.offset else {})}
                            for o in self.outputs],
                "levels": list(self.levels), "basis": self.basis, "description": self.description,
                "needs_volume": self.needs_volume, "profile": self.profile}


# ------------------------------------------------------------------ 基础运算 ----
# 输入输出都是 float 的 numpy 数组，长度和 K 线一样，算不出的位置是 NaN。

def _s(x) -> pd.Series:
    return pd.Series(np.asarray(x, dtype=float))


def _np(x) -> np.ndarray:
    if isinstance(x, pd.Series):
        return x.to_numpy(dtype=float, na_value=np.nan)
    return np.asarray(x, dtype=float)


def _nan(n: int) -> np.ndarray:
    return np.full(n, np.nan)


def ref(x, n: int) -> np.ndarray:
    """n 根以前的值（通达信 REF）。"""
    x = _np(x)
    out = _nan(len(x))
    if n == 0:
        return x.copy()
    if n < len(x):
        out[n:] = x[:-n]
    return out


def sma(x, n: int) -> np.ndarray:
    return _s(x).rolling(n, min_periods=n).mean().to_numpy()


def rsum(x, n: int) -> np.ndarray:
    return _s(x).rolling(n, min_periods=n).sum().to_numpy()


def hhv(x, n: int) -> np.ndarray:
    return _s(x).rolling(n, min_periods=n).max().to_numpy()


def llv(x, n: int) -> np.ndarray:
    return _s(x).rolling(n, min_periods=n).min().to_numpy()


def stdev(x, n: int, ddof: int = 1) -> np.ndarray:
    if n <= ddof:
        return _nan(len(_np(x)))
    return _s(x).rolling(n, min_periods=n).std(ddof=ddof).to_numpy()


def ema(x, n: int) -> np.ndarray:
    """通达信 EMA：Y = (2X + (N−1)Y′)/(N+1)，从第一个有效值起算（和 `stockagent/indicators.py` 一样）。"""
    return _np(ind.ema(_s(x), n))


def sma_tdx(x, n: int, m: int = 1) -> np.ndarray:
    """通达信 SMA(X,N,M)：Y = (M·X + (N−M)·Y′)/N。"""
    return _np(ind.smoothed(_s(x), n, m))


def _first_full(x: np.ndarray, n: int) -> int | None:
    """第一个"往前 n 个都有值"的位置。"""
    if n > len(x):
        return None
    valid = (~np.isnan(x)).astype(float)
    counts = np.convolve(valid, np.ones(n), mode="valid")
    hit = np.flatnonzero(counts >= n - 1e-9)
    return int(hit[0]) + n - 1 if len(hit) else None


def rma(x, n: int) -> np.ndarray:
    """Wilder 平滑（Pine 的 ta.rma）：先用前 n 个值的简单平均起头，之后 Y = X/n + (1 − 1/n)·Y′。"""
    x = _np(x)
    out = _nan(len(x))
    start = _first_full(x, n)
    if start is None:
        return out
    tail = x[start:].copy()
    tail[0] = x[start - n + 1:start + 1].mean()
    out[start:] = pd.Series(tail).ewm(alpha=1.0 / n, adjust=False).mean().to_numpy()
    return out


def wma(x, n: int) -> np.ndarray:
    """线性加权：最近一根权重 n，往前依次 n−1 … 1。"""
    x = _np(x)
    out = _nan(len(x))
    if len(x) < n:
        return out
    w = np.arange(1, n + 1, dtype=float)
    windows = np.lib.stride_tricks.sliding_window_view(x, n)
    out[n - 1:] = windows @ w / w.sum()
    return out


def avedev(x, n: int) -> np.ndarray:
    """平均绝对偏差（通达信 AVEDEV）：窗口里每个值和窗口均值之差的绝对值的平均。"""
    x = _np(x)
    out = _nan(len(x))
    if len(x) < n:
        return out
    windows = np.lib.stride_tricks.sliding_window_view(x, n)
    out[n - 1:] = np.abs(windows - windows.mean(axis=1, keepdims=True)).mean(axis=1)
    return out


def true_range(h, l, c, first_hl: bool = True) -> np.ndarray:
    """真实波幅：max(高−低, |高−昨收|, |低−昨收|)。第一根没有昨收：first_hl 时取高−低，否则 NaN。"""
    h, l, c = _np(h), _np(l), _np(c)
    pc = ref(c, 1)
    tr = np.fmax(h - l, np.fmax(np.abs(h - pc), np.abs(l - pc)))
    if not first_hl and len(tr):
        tr[0] = np.nan
    return tr


def div(a, b) -> np.ndarray:
    a, b = _np(a), _np(b)
    with np.errstate(divide="ignore", invalid="ignore"):
        out = a / b
    out[~np.isfinite(out)] = np.nan
    return out


def cross_up(a, b) -> np.ndarray:
    """a 上穿 b：前一根 a ≤ b、这一根 a > b（通达信 CROSS）。返回 0/1。"""
    a, b = _np(a), _np(b)
    pa, pb = ref(a, 1), ref(b, 1)
    with np.errstate(invalid="ignore"):
        return ((pa <= pb) & (a > b)).astype(float)


# ------------------------------------------------------------------ 指标 ----

def _cols(df: pd.DataFrame):
    return (df["open"].to_numpy(dtype=float), df["high"].to_numpy(dtype=float), df["low"].to_numpy(dtype=float),
            df["close"].to_numpy(dtype=float), df["volume"].to_numpy(dtype=float))


def _ma(df, p, ctx):
    c = _cols(df)[3]
    return {f"ma{i}": sma(c, p[f"n{i}"]) if p[f"n{i}"] > 0 else _nan(len(c)) for i in (1, 2, 3, 4)}


def _ema(df, p, ctx):
    c = _cols(df)[3]
    return {f"ema{i}": ema(c, p[f"n{i}"]) if p[f"n{i}"] > 0 else _nan(len(c)) for i in (1, 2)}


def _wma(df, p, ctx):
    return {"wma": wma(_cols(df)[3], p["n"])}


def _hma(df, p, ctx):
    c, n = _cols(df)[3], p["n"]
    inner = 2 * wma(c, n // 2) - wma(c, n)
    return {"hma": wma(inner, int(math.floor(math.sqrt(n))))}


def _smma(df, p, ctx):
    return {"smma": rma(_cols(df)[3], p["n"])}


def _vwma(df, p, ctx):
    _, _, _, c, v = _cols(df)
    return {"vwma": div(rsum(c * v, p["n"]), rsum(v, p["n"]))}


ANCHORS = (("auto", "自动（日线按月、周线月线按年）"), ("week", "每周"), ("month", "每月"), ("quarter", "每季"),
           ("year", "每年"))


def period_keys(dates: pd.Series, anchor: str, period: str) -> np.ndarray:
    """每根 K 线属于哪一段（周 / 月 / 季 / 年），返回整数键，同一段的键相同、按时间递增。"""
    if anchor == "auto":
        anchor = "month" if period in ("day", "minute") or period.endswith("m") else "year"
    d = pd.to_datetime(dates)
    if anchor == "week":
        iso = d.dt.isocalendar()
        return (iso["year"].astype(int) * 100 + iso["week"].astype(int)).to_numpy()
    if anchor == "month":
        return (d.dt.year * 100 + d.dt.month).to_numpy()
    if anchor == "quarter":
        return (d.dt.year * 10 + (d.dt.month - 1) // 3).to_numpy()
    if anchor == "year":
        return d.dt.year.to_numpy()
    raise ChartError(f"不认识的分段：{anchor}")


def _vwap(df, p, ctx):
    _, h, l, c, v = _cols(df)
    tp = (h + l + c) / 3
    keys = period_keys(df["date"], p["anchor"], ctx.get("period", "day"))
    g = pd.Series(keys)
    cv = pd.Series(v).groupby(g).cumsum().to_numpy()
    cpv = pd.Series(tp * v).groupby(g).cumsum().to_numpy()
    cp2v = pd.Series(tp * tp * v).groupby(g).cumsum().to_numpy()
    vwap = div(cpv, cv)
    sd = np.sqrt(np.clip(div(cp2v, cv) - vwap * vwap, 0, None))
    k = p["bands"]
    band = sd * k if k > 0 else _nan(len(c))
    return {"vwap": vwap, "upper": vwap + band, "lower": vwap - band}


def _boll(df, p, ctx):
    c = _s(_cols(df)[3])
    up, mid, low = ind.boll(c, p["n"], p["k"])
    return {"mid": _np(mid), "upper": _np(up), "lower": _np(low)}


def _keltner(df, p, ctx):
    _, h, l, c, _ = _cols(df)
    mid = ema(c, p["n"])
    width = rma(true_range(h, l, c), p["atr_n"]) * p["mult"]
    return {"mid": mid, "upper": mid + width, "lower": mid - width}


def _donchian(df, p, ctx):
    _, h, l, _, _ = _cols(df)
    up, low = hhv(h, p["n"]), llv(l, p["n"])
    return {"upper": up, "mid": (up + low) / 2, "lower": low}


def _ichimoku(df, p, ctx):
    _, h, l, c, _ = _cols(df)

    def mid(n):
        return (hhv(h, n) + llv(l, n)) / 2

    tenkan, kijun = mid(p["conv"]), mid(p["base"])
    return {"tenkan": tenkan, "kijun": kijun, "senkou_a": (tenkan + kijun) / 2, "senkou_b": mid(p["span_b"]),
            "chikou": c.copy()}


def psar(h, l, c, start: float, inc: float, mx: float) -> np.ndarray:
    """抛物线转向（Wilder），逐行照 TradingView 文档里 ta.sar 的参考写法：第 2 根起算，
    收盘比上一根高就从上升开始（SAR 取上一根的低点），否则从下降开始。"""
    h, l, c = _np(h), _np(l), _np(c)
    n = len(c)
    out = _nan(n)
    if n < 2:
        return out
    result = maxmin = acc = 0.0
    below = False
    for i in range(1, n):
        first = False
        if i == 1:
            if c[1] > c[0]:
                below, maxmin, result = True, h[1], l[0]
            else:
                below, maxmin, result = False, l[1], h[0]
            first, acc = True, start
        result = result + acc * (maxmin - result)
        if below:
            if result > l[i]:
                first, below = True, False
                result = max(h[i], maxmin)
                maxmin, acc = l[i], start
        elif result < h[i]:
            first, below = True, True
            result = min(l[i], maxmin)
            maxmin, acc = h[i], start
        if not first:
            if below and h[i] > maxmin:
                maxmin, acc = h[i], min(acc + inc, mx)
            elif not below and l[i] < maxmin:
                maxmin, acc = l[i], min(acc + inc, mx)
        if below:
            result = min(result, l[i - 1], l[i - 2]) if i > 1 else min(result, l[i - 1])
        else:
            result = max(result, h[i - 1], h[i - 2]) if i > 1 else max(result, h[i - 1])
        out[i] = result
    return out


def _psar(df, p, ctx):
    _, h, l, c, _ = _cols(df)
    return {"sar": psar(h, l, c, p["start"], p["inc"], p["max"])}


def supertrend(h, l, c, atr_n: int, mult: float) -> tuple[np.ndarray, np.ndarray]:
    """超级趋势，照 TradingView 文档里 ta.supertrend 的参考写法。返回 (线, 方向)，方向 1 = 向上（线在价格下方）、
    −1 = 向下；ATR 还没算出来的那几根都是 NaN。"""
    h, l, c = _np(h), _np(l), _np(c)
    n = len(c)
    atr = rma(true_range(h, l, c), atr_n)
    src = (h + l) / 2
    line, direction = _nan(n), _nan(n)
    prev_up = prev_low = prev_st = np.nan
    for i in range(n):
        upper, lower = src[i] + mult * atr[i], src[i] - mult * atr[i]
        if np.isnan(atr[i]):
            prev_up = prev_low = prev_st = np.nan
            continue
        pl = 0.0 if np.isnan(prev_low) else prev_low
        pu = 0.0 if np.isnan(prev_up) else prev_up
        pc = c[i - 1] if i > 0 else np.nan
        if not (lower > pl or pc < pl):
            lower = pl
        if not (upper < pu or pc > pu):
            upper = pu
        if i == 0 or np.isnan(atr[i - 1]):
            d = 1
        elif prev_st == pu:
            d = -1 if c[i] > upper else 1
        else:
            d = 1 if c[i] < lower else -1
        st = lower if d == -1 else upper
        line[i], direction[i] = st, -d
        prev_up, prev_low, prev_st = upper, lower, st
    return line, direction


def _supertrend(df, p, ctx):
    _, h, l, c, _ = _cols(df)
    line, direction = supertrend(h, l, c, p["atr_n"], p["mult"])
    up = np.where(direction == 1, line, np.nan)
    down = np.where(direction == -1, line, np.nan)
    return {"up": up, "down": down, "line": line, "direction": direction}


def _pivots(df, p, ctx):
    _, h, l, c, _ = _cols(df)
    keys = period_keys(df["date"], p["anchor"], ctx.get("period", "day"))
    g = pd.DataFrame({"k": keys, "h": h, "l": l, "c": c}).groupby("k", sort=True)
    per = pd.DataFrame({"h": g["h"].max(), "l": g["l"].min(), "c": g["c"].last()}).shift(1)
    ph = per["h"].reindex(keys).to_numpy()
    pl = per["l"].reindex(keys).to_numpy()
    pc = per["c"].reindex(keys).to_numpy()
    pp = (ph + pl + pc) / 3
    return {"p": pp, "r1": 2 * pp - pl, "s1": 2 * pp - ph, "r2": pp + (ph - pl), "s2": pp - (ph - pl),
            "r3": ph + 2 * (pp - pl), "s3": pl - 2 * (ph - pp)}


def _macd(df, p, ctx):
    dif, dea, hist = ind.macd(_s(_cols(df)[3]), p["fast"], p["slow"], p["signal"])
    return {"dif": _np(dif), "dea": _np(dea), "macd": _np(hist)}


def compute_rsi(x, n: int) -> np.ndarray:
    """通达信口径的 RSI（`stockagent/indicators.py`），公式里的 RSI() 用它。"""
    return _np(ind.rsi(_s(x), n))


def _rsi(df, p, ctx):
    c = _s(_cols(df)[3])
    return {f"rsi{i}": _np(ind.rsi(c, p[f"n{i}"])) if p[f"n{i}"] > 0 else _nan(len(c)) for i in (1, 2, 3)}


def _rsi_centered(df, p, ctx):
    return {"crsi": _np(ind.rsi(_s(_cols(df)[3]), p["n"])) / 50 - 1}


def _kdj(df, p, ctx):
    _, h, l, c, _ = _cols(df)
    k, d, j = ind.kdj(_s(h), _s(l), _s(c), p["n"], p["m1"], p["m2"])
    return {"k": _np(k), "d": _np(d), "j": _np(j)}


def stoch(src, h, l, n: int) -> np.ndarray:
    """随机指标的原始 %K：100 × (收盘 − N 日最低) / (N 日最高 − N 日最低)（Pine ta.stoch）。"""
    lo, hi = llv(l, n), hhv(h, n)
    return 100 * div(_np(src) - lo, hi - lo)


def _stoch(df, p, ctx):
    _, h, l, c, _ = _cols(df)
    k = stoch(c, h, l, p["k"])
    return {"k": k, "d": sma(k, p["d"])}


def _stoch_rsi(df, p, ctx):
    r = _np(ind.rsi(_s(_cols(df)[3]), p["rsi_n"]))
    k = sma(stoch(r, r, r, p["stoch_n"]), p["k"])
    return {"k": k, "d": sma(k, p["d"])}


def _cci(df, p, ctx):
    _, h, l, c, _ = _cols(df)
    tp = (h + l + c) / 3
    return {"cci": div(tp - sma(tp, p["n"]), 0.015 * avedev(tp, p["n"]))}


def _wr(df, p, ctx):
    _, h, l, c, _ = _cols(df)
    out = {}
    for i in (1, 2):
        n = p[f"n{i}"]
        hi, lo = hhv(h, n), llv(l, n)
        out[f"wr{i}"] = 100 * div(hi - c, hi - lo) if n > 0 else _nan(len(c))
    return out


def dmi(h, l, c, n: int, m: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Wilder 的 DMI / ADX（照 TradingView 文档里 ta.dmi 的参考写法）。"""
    h, l, c = _np(h), _np(l), _np(c)
    up, down = h - ref(h, 1), ref(l, 1) - l
    with np.errstate(invalid="ignore"):
        plus_dm = np.where(np.isnan(up), np.nan, np.where((up > down) & (up > 0), up, 0.0))
        minus_dm = np.where(np.isnan(down), np.nan, np.where((down > up) & (down > 0), down, 0.0))
    trur = rma(true_range(h, l, c, first_hl=False), n)
    plus = pd.Series(100 * div(rma(plus_dm, n), trur)).ffill().to_numpy()
    minus = pd.Series(100 * div(rma(minus_dm, n), trur)).ffill().to_numpy()
    total = plus + minus
    adx = 100 * rma(np.abs(plus - minus) / np.where(total == 0, 1.0, total), m)
    return plus, minus, adx


def _dmi(df, p, ctx):
    _, h, l, c, _ = _cols(df)
    plus, minus, adx = dmi(h, l, c, p["n"], p["m"])
    return {"pdi": plus, "mdi": minus, "adx": adx}


def _ao(df, p, ctx):
    _, h, l, _, _ = _cols(df)
    hl2 = (h + l) / 2
    return {"ao": sma(hl2, p["fast"]) - sma(hl2, p["slow"])}


def _mtm(df, p, ctx):
    c = _cols(df)[3]
    mtm = c - ref(c, p["n"])
    return {"mtm": mtm, "mamtm": sma(mtm, p["m"])}


def _roc(df, p, ctx):
    c = _cols(df)[3]
    prev = ref(c, p["n"])
    roc = 100 * div(c - prev, prev)
    return {"roc": roc, "maroc": sma(roc, p["m"])}


def _uo(df, p, ctx):
    _, h, l, c, _ = _cols(df)
    pc = ref(c, 1)
    bp = c - np.minimum(l, pc)
    tr = np.maximum(h, pc) - np.minimum(l, pc)
    a1, a2, a3 = (div(sma(bp, p[k]), sma(tr, p[k])) for k in ("n1", "n2", "n3"))
    return {"uo": 100 / 7 * (4 * a1 + 2 * a2 + a3)}


def _chop(df, p, ctx):
    _, h, l, c, _ = _cols(df)
    n = p["n"]
    ratio = div(rsum(true_range(h, l, c), n), hhv(h, n) - llv(l, n))
    with np.errstate(divide="ignore", invalid="ignore"):
        out = 100 * np.log10(ratio) / math.log10(n)
    out[~np.isfinite(out)] = np.nan
    return {"chop": out}


def _bias(df, p, ctx):
    c = _cols(df)[3]
    out = {}
    for i in (1, 2, 3):
        n = p[f"n{i}"]
        m = sma(c, n) if n > 0 else _nan(len(c))
        out[f"bias{i}"] = 100 * div(c - m, m)
    return out


def _trix(df, p, ctx):
    c = _cols(df)[3]
    n = p["n"]
    tr = ema(ema(ema(c, n), n), n)
    prev = ref(tr, 1)
    trix = 100 * div(tr - prev, prev)
    return {"trix": trix, "matrix": sma(trix, p["m"])}


def _dma(df, p, ctx):
    c = _cols(df)[3]
    dif = sma(c, p["n1"]) - sma(c, p["n2"])
    return {"dif": dif, "difma": sma(dif, p["m"])}


def _psy(df, p, ctx):
    c = _cols(df)[3]
    with np.errstate(invalid="ignore"):
        rising = (c > ref(c, 1)).astype(float)
    psy = rsum(rising, p["n"]) / p["n"] * 100
    return {"psy": psy, "psyma": sma(psy, p["m"])}


def _brar(df, p, ctx):
    o, h, l, c, _ = _cols(df)
    pc, n = ref(c, 1), p["n"]
    br = 100 * div(rsum(np.maximum(0, h - pc), n), rsum(np.maximum(0, pc - l), n))
    ar = 100 * div(rsum(h - o, n), rsum(o - l, n))
    return {"br": br, "ar": ar}


def _atr(df, p, ctx):
    _, h, l, c, _ = _cols(df)
    return {"atr": _np(ind.atr(_s(h), _s(l), _s(c), p["n"]))}


def _stddev(df, p, ctx):
    return {"std": stdev(_cols(df)[3], p["n"])}


ANNUAL = {"day": 250, "week": 52, "month": 12}


def _hv(df, p, ctx):
    c = _cols(df)[3]
    r = div(c, ref(c, 1)) - 1
    k = ANNUAL.get(ctx.get("period", "day"), 250)
    return {"hv": stdev(r, p["n"]) * math.sqrt(k) * 100}


def _volume(df, p, ctx):
    v = _cols(df)[4]
    return {"vol": v.copy(), "mavol1": sma(v, p["m1"]) if p["m1"] > 0 else _nan(len(v)),
            "mavol2": sma(v, p["m2"]) if p["m2"] > 0 else _nan(len(v))}


def obv(c, v) -> np.ndarray:
    """能量潮：第一根记 0，之后收盘涨加成交量、跌减成交量、平不变。"""
    c, v = _np(c), _np(v)
    step = np.sign(c - ref(c, 1)) * v
    if len(step):
        step[0] = 0.0
    return np.cumsum(np.nan_to_num(step))


def _obv(df, p, ctx):
    _, _, _, c, v = _cols(df)
    o = obv(c, v)
    return {"obv": o, "maobv": sma(o, p["m"])}


def _clv(h, l, c) -> np.ndarray:
    rng = h - l
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(rng > 0, ((c - l) - (h - c)) / np.where(rng > 0, rng, 1.0), 0.0)


def _ad(df, p, ctx):
    _, h, l, c, v = _cols(df)
    return {"ad": np.cumsum(np.nan_to_num(_clv(h, l, c) * v))}


def _cmf(df, p, ctx):
    _, h, l, c, v = _cols(df)
    return {"cmf": div(rsum(_clv(h, l, c) * v, p["n"]), rsum(v, p["n"]))}


def _mfi(df, p, ctx):
    _, h, l, c, v = _cols(df)
    tp = (h + l + c) / 3
    prev = ref(tp, 1)
    mf = tp * v
    with np.errstate(invalid="ignore"):
        pos = np.where(tp > prev, mf, 0.0)
        neg = np.where(tp < prev, mf, 0.0)
    if len(tp):
        pos[0] = neg[0] = np.nan
    up, dn = rsum(pos, p["n"]), rsum(neg, p["n"])
    with np.errstate(divide="ignore", invalid="ignore"):
        out = np.where(dn == 0, np.where(up > 0, 100.0, np.nan), 100 - 100 / (1 + up / np.where(dn == 0, 1, dn)))
    out[np.isnan(up) | np.isnan(dn)] = np.nan
    return {"mfi": out}


def _rvol(df, p, ctx):
    v = _cols(df)[4]
    return {"rvol": div(v, ref(sma(v, p["n"]), 1))}


def _vr(df, p, ctx):
    _, _, _, c, v = _cols(df)
    pc, n = ref(c, 1), p["n"]
    with np.errstate(invalid="ignore"):
        th = rsum(np.where(c > pc, v, 0.0), n)
        tl = rsum(np.where(c < pc, v, 0.0), n)
        tq = rsum(np.where(c == pc, v, 0.0), n)
    vr = 100 * div(th * 2 + tq, tl * 2 + tq)
    if len(vr) >= n:
        vr[n - 1] = np.nan              # 第一个窗口里含着没有昨收的第一根，不算
    return {"vr": vr, "mavr": sma(vr, p["m"])}


# ------------------------------------------------------------- 成交量分布 ----

def volume_profile(df: pd.DataFrame, start: int, end: int, rows: int = 24, value_area: float = 70.0) -> dict:
    """[start, end] 这几根 K 线的成交量按价位分布。

    办法（日 K 没有逐笔，只能估）：每根 K 线的成交量按它的最高、最低之间均匀摊到各个价位格里
    （和格子重叠多少就分多少；一字线全部记进它所在的那一格），收盘 ≥ 开盘的记作「阳线量」，否则「阴线量」。
    控制点（POC）是量最大的一格（一样大取价低的）；价值区从控制点往两边扩，每次并进上下两格里量大的那一格，
    直到占总量的 value_area%。
    """
    seg = df.iloc[start:end + 1]
    if not len(seg):
        raise ChartError("这个区间里没有 K 线")
    o, h, l, c, v = (seg[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close", "volume"))
    if np.isnan(v).all():
        raise ChartError("这张图没有成交量（砖形图等不按时间的图没有）")
    edges, total, up = _spread(o, h, l, c, v, max(1, min(int(rows), 200)))
    poc, a, b = _value_area(total, value_area)
    rows = len(total)
    dates = seg["date"]
    return {"start": _day(dates.iloc[0]), "end": _day(dates.iloc[-1]), "bars": int(len(seg)),
            "rows": [{"lo": float(edges[i]), "hi": float(edges[i + 1]), "volume": float(total[i]),
                      "up": float(up[i]), "down": float(total[i] - up[i])} for i in range(rows)],
            "poc": float((edges[poc] + edges[poc + 1]) / 2), "vah": float(edges[b + 1]), "val": float(edges[a]),
            "value_area": value_area, "total": float(total.sum())}


def _spread(o, h, l, c, v, rows: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """每根的量按最高最低之间和各价位格的重叠摊开（一字线记进它那一格），返回 (格子边界, 各格总量, 各格阳线量)。"""
    lo, hi = float(np.nanmin(l)), float(np.nanmax(h))
    if hi <= lo:
        hi = lo + max(abs(lo) * 1e-6, 1e-9)
    edges = np.linspace(lo, hi, rows + 1)
    total = np.zeros(rows)
    up = np.zeros(rows)
    for bo, bh, bl, bc, bv in zip(o, h, l, c, v):
        if not np.isfinite(bv) or bv <= 0:
            continue
        if bh <= bl:
            k = min(rows - 1, max(0, int(np.searchsorted(edges, bl, side="right")) - 1))
            share = np.zeros(rows)
            share[k] = 1.0
        else:
            overlap = np.clip(np.minimum(edges[1:], bh) - np.maximum(edges[:-1], bl), 0, None)
            share = overlap / (bh - bl)
        total += share * bv
        if bc >= bo:
            up += share * bv
    return edges, total, up


def _value_area(total: np.ndarray, value_area: float) -> tuple[int, int, int]:
    """控制点（量最大的一格，一样大取价低的）和价值区（从控制点往两边扩，每次并进上下两格里量大的那一格，
    一样大往上），返回 (控制点, 价值区最低一格, 最高一格)。"""
    rows = len(total)
    poc = int(np.argmax(total))
    want = total.sum() * value_area / 100.0
    a = b = poc
    got = total[poc]
    while got < want and (a > 0 or b < rows - 1):
        below = total[a - 1] if a > 0 else -1.0
        above = total[b + 1] if b < rows - 1 else -1.0
        if above >= below:
            b += 1
            got += total[b]
        else:
            a -= 1
            got += total[a]
    return poc, a, b


def _day(x) -> str:
    return pd.Timestamp(x).strftime("%Y-%m-%d")


# ------------------------------------------------------ 交易时段成交量分布 ----
# 照 Talyx 的 session_volume_profile.py（它照 TradingView 的 Session Volume Profile）：每个交易日一个分布，
# 量从更小周期的 K 线摊（每根小 K 线的量按它的最高最低和各价位格的重叠分，收盘 ≥ 开盘记阳线量），从这一天的
# 第一根画起，最长占这一天宽度的 70%，控制点画一条横贯这一天的线；价位格数 24、价值区 70%。
# 小周期的选法照 TradingView（Talyx 的 pine/volume_profile.py 的 lower_timeframe）：1~15 分钟的图用 1 分钟线，
# 16~30 分钟用 5 分钟，31~60 分钟用 10 分钟，61~120 分钟 15 分钟，121~240 分钟 30 分钟，更长的 60 分钟。
# 这里没有 10 分钟线，60 分钟的图用 15 分钟线（腾讯的分钟线一样只给最近几百根，15 分钟线盖住的天数比 5 分钟多）。
# 日线、周线、月线上每根 K 线自己就是一段（和 Talyx 一样：日期每根都变），用 60 分钟线摊；分钟线只有最近几百根，
# 更早的那些 K 线没有小周期的数据，不画（写明有几根）。分钟线的图上，没有小周期数据的那几根用它自己摊。
SVP_LOWER = {"1m": "1m", "5m": "1m", "15m": "1m", "30m": "5m", "60m": "15m", "day": "60m", "week": "60m",
             "month": "60m"}
_SVP_MINUTES = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "60m": 60}
SVP_CHOICES = (("auto", "自动（按图的周期选）"), ("1m", "1 分钟"), ("5m", "5 分钟"), ("15m", "15 分钟"),
               ("30m", "30 分钟"), ("60m", "60 分钟"))


def svp_lower(period: str, choice: str = "auto") -> str:
    """摊量用哪个周期的 K 线。分钟线的图上选了不比图小的周期，就用图自己的 K 线。"""
    lower = SVP_LOWER.get(period, "60m") if choice == "auto" else choice
    if _is_minute(period) and _SVP_MINUTES.get(lower, 0) >= _SVP_MINUTES[period]:
        return period
    return lower


def _sig(x: float) -> float:
    return float(f"{x:.6g}")


def session_profiles(df: pd.DataFrame, period: str, intrabars: pd.DataFrame | None, rows: int = 24,
                     value_area: float = 70.0, lower: str | None = None) -> dict:
    """显示的这几根 K 线（df，第 0 根是图上的第一根）每个交易日的成交量分布。

    intrabars：更小周期的 K 线（日期是结束的时刻，价格已经换到和图同一个口径），None 或者和图同周期时用图自己的。
    分钟线的图：一个交易日 = 结束时刻往前一分钟落在同一天的那些 K 线（加密货币 0:00 结束的那根算前一天）；小 K 线
    归到第一根结束时刻不早于它的 K 线里，早于那根 K 线开始的不要。日线及以上：每根 K 线一段，小 K 线按日期归进去。
    返回 {"kind": "sessions", "sessions": [{i0, i1, day, lo, step, up, down, poc, val, vah, a, b, total}], ...}。"""
    n = len(df)
    if not n:
        raise ChartError("没有 K 线")
    rows = max(1, min(int(rows), 100))
    lower = lower or period
    minute = _is_minute(period)
    dates = pd.to_datetime(df["date"]).reset_index(drop=True)
    cols = ("open", "high", "low", "close", "volume")
    own = {k: df[k].to_numpy(dtype=float) for k in cols}
    if minute:
        keys = (dates - pd.Timedelta(minutes=1)).dt.normalize().to_numpy()
        cuts = [0] + [i for i in range(1, n) if keys[i] != keys[i - 1]] + [n]
        spans = [(cuts[k], cuts[k + 1] - 1) for k in range(len(cuts) - 1)]
    else:
        spans = [(i, i) for i in range(n)]
    owner = np.full(0, -1)
    sub = None
    use_sub = intrabars is not None and lower != period and len(intrabars)
    if use_sub:
        sub = {k: intrabars[k].to_numpy(dtype=float) for k in cols}
        ends = pd.to_datetime(intrabars["date"]).reset_index(drop=True)
        if minute:
            chart_end = dates.to_numpy(dtype="datetime64[ns]")
            chart_start = (dates - pd.Timedelta(minutes=_SVP_MINUTES[period])).to_numpy(dtype="datetime64[ns]")
            e = ends.to_numpy(dtype="datetime64[ns]")
            idx = np.searchsorted(chart_end, e, side="left")
            ok = idx < n
            ok[ok] = e[ok] > chart_start[idx[ok]]
        else:
            day = (ends - pd.Timedelta(minutes=1)).dt.normalize()
            chart_day = dates.dt.normalize()
            idx = np.searchsorted(chart_day.to_numpy(dtype="datetime64[ns]"), day.to_numpy(dtype="datetime64[ns]"),
                                  side="left")
            ok = idx < n
            safe = np.where(ok, idx, 0)
            if period == "day":
                same = chart_day.to_numpy()[safe] == day.to_numpy()
            elif period == "week":
                iso_c, iso_d = chart_day.dt.isocalendar(), day.dt.isocalendar()
                same = ((iso_c["year"].to_numpy()[safe] == iso_d["year"].to_numpy())
                        & (iso_c["week"].to_numpy()[safe] == iso_d["week"].to_numpy()))
            else:
                same = ((chart_day.dt.year.to_numpy()[safe] == day.dt.year.to_numpy())
                        & (chart_day.dt.month.to_numpy()[safe] == day.dt.month.to_numpy()))
            ok &= same
        owner = np.where(ok, idx, -1)
    sessions, skipped, self_bars = [], 0, 0
    for i0, i1 in spans:
        parts = []
        if use_sub:
            hit = (owner >= i0) & (owner <= i1)
            if hit.any():
                parts.append({k: sub[k][hit] for k in cols})
            covered = set(owner[hit].tolist())
            lack = [i for i in range(i0, i1 + 1) if i not in covered]
        else:
            lack = list(range(i0, i1 + 1))
        if lack and minute:
            parts.append({k: own[k][lack] for k in cols})        # 分钟线的图：没有小周期数据的那几根用它自己摊
            self_bars += len(lack) if use_sub else 0
        # 日线及以上没有小周期数据的那根不画：一根 K 线自己摊出来几乎是平的，没有意思（Talyx 也是没有就不画）
        if not parts:
            skipped += 1
            continue
        got = {k: np.concatenate([p[k] for p in parts]) for k in cols}
        if not np.isfinite(got["volume"]).any() or np.nansum(got["volume"]) <= 0:
            skipped += 1
            continue
        edges, total, up = _spread(got["open"], got["high"], got["low"], got["close"], got["volume"], rows)
        poc, a, b = _value_area(total, value_area)
        step = float(edges[1] - edges[0])
        sessions.append({"i0": i0, "i1": i1, "day": _day(dates.iloc[i1] - pd.Timedelta(minutes=1) if minute
                                                          else dates.iloc[i1]),
                         "lo": float(edges[0]), "step": step,
                         "up": [_sig(x) for x in up], "down": [_sig(x) for x in total - up],
                         "poc": float((edges[poc] + edges[poc + 1]) / 2), "val": float(edges[a]),
                         "vah": float(edges[b + 1]), "a": a, "b": b, "total": _sig(float(total.sum()))})
    if not sessions:
        raise ChartError("这一段没有更小周期的 K 线可以摊（分钟 K 线只有最近几百根）；换到分钟线，或者往右拖到最近的日子")
    return {"kind": "sessions", "sessions": sessions, "lower": lower, "rows": rows, "value_area": value_area,
            "start": sessions[0]["day"], "end": sessions[-1]["day"], "skipped": skipped, "self_bars": self_bars}


def _vp_session(df, p, ctx):
    period = str(ctx.get("period") or "day")
    lower = svp_lower(period, p["lower"])
    intra = None
    if lower != period:
        load = ctx.get("lower")
        intra = load(lower) if callable(load) else None
        if intra is None or not len(intra):
            if not _is_minute(period):
                raise ChartError(f"没取到 {_SVP_MINUTES[lower]} 分钟 K 线，日线及以上画不出每根的分布")
            lower = period                                     # 分钟线的图：退回用图自己的 K 线
    return {"profile": session_profiles(df, period, intra, p["rows"], p["va"], lower)}


def _vp_fixed(df, p, ctx):
    n = len(df)
    if not n:
        raise ChartError("没有 K 线")
    start = max(0, n - p["bars"])
    return {"profile": volume_profile(df, start, n - 1, p["rows"], p["va"])}


def _vp_visible(df, p, ctx):
    rng = ctx.get("visible") or {}
    n = len(df)
    if not n:
        raise ChartError("没有 K 线")
    dates = df["date"].dt.strftime("%Y-%m-%d").to_numpy() if "date" in df else None
    start, end = 0, n - 1
    if dates is not None and rng.get("from"):
        start = int(np.searchsorted(dates, str(rng["from"]), side="left"))
    if dates is not None and rng.get("to"):
        end = int(np.searchsorted(dates, str(rng["to"]), side="right")) - 1
    start, end = max(0, min(start, n - 1)), max(0, min(end, n - 1))
    if end < start:
        start, end = end, start
    return {"profile": volume_profile(df, start, end, p["rows"], p["va"])}


def _is_minute(period) -> bool:
    period = str(period or "")
    return period.endswith("m") and period[:-1].isdigit()


def _of_delta(df, p, ctx):
    """每根的 Delta 和来历。图表、警报算的时候由 ctx["orderflow"] 给（逐笔 / 小周期推算，见 orderflow.py）；
    没有的时候只能用这根自己的涨跌估。"""
    from . import orderflow                 # 晚一点 import：orderflow 要用这里的 ChartError
    fn = ctx.get("orderflow")
    if fn is not None:
        return fn(p["mode"])
    n = len(df)
    if p["mode"] == "ticks":
        return _nan(n), _nan(n)
    c = _np(df["close"])
    d = orderflow.polarity(df["open"], c, df["volume"], ref(c, 1))
    return d, np.where(np.isnan(d), np.nan, float(orderflow.EST_BAR))


def _delta(df, p, ctx):
    d, est = _of_delta(df, p, ctx)
    return {"delta": d, "est": est}


def _deriv(ctx, kind: str, df) -> dict:
    """加密货币永续合约的数据（derivs.py：经注册表找行情模块要，按 K 线对齐）。"""
    from . import derivs
    fn = ctx.get("derivs")
    if fn is None:
        raise ChartError(derivs.NOT_CRYPTO)
    got = fn(kind, df)
    if not got:
        raise ChartError("K 线太少")
    return got


def _funding(df, p, ctx):
    return {"rate": _deriv(ctx, "funding", df)["rate"]}


def _open_interest(df, p, ctx):
    d = _deriv(ctx, "oi", df)
    return {"oi": d["close"], "oi_open": d["open"], "oi_high": d["high"], "oi_low": d["low"]}


def _basis(df, p, ctx):
    d = _deriv(ctx, "basis", df)
    return {"basis": d["basis"], "mark": d["mark"], "index": d["index"]}


def _cvd(df, p, ctx):
    from . import orderflow
    d, est = _of_delta(df, p, ctx)
    reset = p["reset"]
    if reset == "auto":
        reset = "session" if _is_minute(ctx.get("period")) else "none"
    return {"cvd": orderflow.cvd(d, df, ctx.get("period") or "day", reset), "est": est}


# ------------------------------------------------------------------ 目录 ----

def P(key, label, default, kind="int", lo=1, hi=MAX_PERIOD, step=None, choices=()):
    return Param(key, label, default, kind, lo, hi, step, choices)


def N(key="n", label="周期", default=14, lo=1, hi=MAX_PERIOD):
    return Param(key, label, default, "int", lo, hi)


def OFF(key, label, default):
    """可以填 0 关掉的周期（多条线的指标）。"""
    return Param(key, label, default, "int", 0, MAX_PERIOD)


TDX = "照通达信：算法和默认参数和通达信同名指标一样，和行情页的 K 线面板是同一套代码。"

INDICATORS: tuple[Indicator, ...] = (
    # ---------------------------------------------------------------- 均线
    Indicator("ma", "均线", "MA", "均线", "price",
              (OFF("n1", "周期 1", 5), OFF("n2", "周期 2", 10), OFF("n3", "周期 3", 20), OFF("n4", "周期 4", 60)),
              (Output("ma1", "MA{n1}", color="c1"), Output("ma2", "MA{n2}", color="c2"),
               Output("ma3", "MA{n3}", color="c3"), Output("ma4", "MA{n4}", color="c4")),
              _ma, TDX + "简单算术平均；周期填 0 关掉那条线。", "最近 N 根收盘价的平均（最多四条）。"),
    Indicator("ema", "指数均线", "EXPMA", "均线", "price", (OFF("n1", "周期 1", 12), OFF("n2", "周期 2", 50)),
              (Output("ema1", "EMA{n1}", color="c1"), Output("ema2", "EMA{n2}", color="c2")),
              _ema, TDX + "Y = (2·收盘 + (N−1)·昨日 Y) / (N+1)，从第一根起算；TradingView 的 EMA 起头不同，"
              "开头几十根数值会有差别，之后一致。", "越近的收盘价权重越大的平均。"),
    Indicator("wma", "加权均线", "WMA", "均线", "price", (N(default=9),), (Output("wma", "WMA{n}"),), _wma,
              "线性加权：最近一根权重 N，往前依次 N−1 … 1（TradingView 同口径）。", "按远近线性加权的平均。"),
    Indicator("hma", "赫尔均线", "HMA", "均线", "price", (N(default=9, lo=2),), (Output("hma", "HMA{n}"),), _hma,
              "Alan Hull 的定义：WMA(2·WMA(收盘, N/2) − WMA(收盘, N), √N)，N/2 和 √N 向下取整（TradingView 同口径）。",
              "滞后更小的均线。"),
    Indicator("smma", "平滑均线", "SMMA", "均线", "price", (N(default=9),), (Output("smma", "SMMA{n}"),), _smma,
              "Wilder 平滑（RMA）：先取前 N 根的简单平均起头，之后 Y = 收盘/N + (1 − 1/N)·昨日 Y（TradingView 同口径）。",
              "又叫 RMA，RSI、ATR 里用的那种平滑。"),
    Indicator("vwma", "成交量加权均线", "VWMA", "均线", "price", (N(default=20),), (Output("vwma", "VWMA{n}"),),
              _vwma, "N 根里 收盘×成交量 之和 ÷ 成交量之和（TradingView 同口径）。", "量大的那几天权重大。",
              needs_volume=True),
    Indicator("vwap", "成交量加权均价", "VWAP", "均线", "price",
              (P("anchor", "重新起算", "auto", "choice", choices=ANCHORS),
               P("bands", "标准差带倍数（0 不画）", 1.0, "float", 0, 5, 0.5)),
              (Output("vwap", "VWAP", color="c1", width=2), Output("upper", "上带", "dash", "c2"),
               Output("lower", "下带", "dash", "c2")),
              _vwap, "典型价 (高+低+收)/3 按成交量加权，每段（周 / 月 / 季 / 年）开头重新起算；带宽是同一段里按成交量加权的"
              "标准差。日 K 没有日内的逐笔，所以日线上不能按「每天」起算（那样每根都等于它自己的典型价）。",
              "这一段里买卖的平均成本线。", needs_volume=True),
    # ---------------------------------------------------------------- 通道
    Indicator("boll", "布林线", "BOLL", "通道", "price", (N(default=20), P("k", "倍数", 2.0, "float", 0.1, 10, 0.1)),
              (Output("mid", "中轨", color="c1"), Output("upper", "上轨", color="c2"), Output("lower", "下轨", color="c3")),
              _boll, TDX + "中轨是 N 日均线，上下轨是 中轨 ± 倍数 × N 日样本标准差（除以 N−1；TradingView 用总体标准差，"
              "带子略窄）。", "价格围绕均线的波动范围。"),
    Indicator("keltner", "肯特纳通道", "KC", "通道", "price",
              (N(default=20), N("atr_n", "ATR 周期", 10), P("mult", "倍数", 2.0, "float", 0.1, 10, 0.1)),
              (Output("mid", "中线", color="c1"), Output("upper", "上轨", color="c2"), Output("lower", "下轨", color="c3")),
              _keltner, "中线是 N 日指数均线（通达信式，从第一根起算），带宽是 Wilder 平滑的 ATR × 倍数（Talyx、TradingView 的做法）。",
              "用真实波幅画的通道。"),
    Indicator("donchian", "唐奇安通道", "DC", "通道", "price", (N(default=20),),
              (Output("upper", "上轨", color="c2"), Output("mid", "中线", color="c1"), Output("lower", "下轨", color="c3")),
              _donchian, "上轨 N 根最高价、下轨 N 根最低价（含当根），中线取两者平均。", "N 根里的最高最低。"),
    Indicator("ichimoku", "一目均衡表", "Ichimoku", "趋势", "price",
              (N("conv", "转换线周期", 9), N("base", "基准线周期", 26), N("span_b", "先行 B 周期", 52),
               N("disp", "平移", 26, lo=2)),
              (Output("tenkan", "转换线", color="c1"), Output("kijun", "基准线", color="c2"),
               Output("senkou_a", "先行 A", color="up", offset="disp"),
               Output("senkou_b", "先行 B", color="down", offset="disp"),
               Output("chikou", "迟行线", color="c4", offset="disp", offset_sign=-1)),
              _ichimoku, "细田悟一的定义：转换线、基准线、先行 B 都是 (N 根最高 + N 根最低)/2，先行 A 是前两条的平均。"
              "先行线往右、迟行线往左各平移（平移 − 1）根画（TradingView、Talyx 的画法）；导出的数据是没平移的值，"
              "所以任何一根上的值都只用到那根以前的数据。", "转换线、基准线和云带。"),
    Indicator("psar", "抛物线转向", "SAR", "趋势", "price",
              (P("start", "起始加速", 0.02, "float", 0.001, 1, 0.01), P("inc", "加速步长", 0.02, "float", 0.001, 1, 0.01),
               P("max", "加速上限", 0.2, "float", 0.01, 1, 0.01)),
              (Output("sar", "SAR", "dots", "c1"),), _psar,
              "Wilder 的定义，逐行照 TradingView 文档里 ta.sar 的参考写法（通达信的 SAR 用 N 日高低点起头，开头几根不同）。",
              "跟着趋势移动的点。", check=lambda p: "起始加速和加速步长不能超过上限" if p["start"] > p["max"] or p["inc"] > p["max"] else None),
    Indicator("supertrend", "超级趋势", "ST", "趋势", "price",
              (N("atr_n", "ATR 周期", 10), P("mult", "倍数", 3.0, "float", 0.1, 20, 0.1)),
              (Output("up", "向上", color="up", width=2), Output("down", "向下", color="down", width=2),
               Output("line", "线", "hidden"), Output("direction", "方向（1 向上 / −1 向下）", "hidden")),
              _supertrend, "Olivier Seban 的定义，照 TradingView 文档里 ta.supertrend 的参考写法：(高+低)/2 ± 倍数 × Wilder ATR，"
              "收盘穿过另一侧的线时换方向。", "跟踪趋势的线，向上时在价格下方。"),
    Indicator("pivots", "枢轴点", "Pivots", "趋势", "price", (P("anchor", "按哪一段", "auto", "choice", choices=ANCHORS),),
              tuple(Output(k, k.upper(), "step", c) for k, c in
                    (("p", "c1"), ("r1", "down"), ("r2", "down"), ("r3", "down"), ("s1", "up"), ("s2", "up"), ("s3", "up"))),
              _pivots, "传统算法：上一段（周 / 月 / 季 / 年）的最高 H、最低 L、收盘 C 算 P = (H+L+C)/3，"
              "R1 = 2P − L、S1 = 2P − H、R2 = P + (H − L)、S2 = P − (H − L)、R3 = H + 2(P − L)、S3 = L − 2(H − P)，"
              "整段画同一个值。", "按上一段的高低收算出的参考位。"),
    # ---------------------------------------------------------------- 摆动
    Indicator("macd", "平滑异同平均", "MACD", "摆动", "pane",
              (N("fast", "快线", 12), N("slow", "慢线", 26), N("signal", "信号线", 9)),
              (Output("dif", "DIF", color="c1"), Output("dea", "DEA", color="c2"), Output("macd", "MACD", "hist")),
              _macd, TDX + "DIF = EMA(快) − EMA(慢)，DEA = EMA(DIF, 信号)，柱 = 2 × (DIF − DEA)（TradingView 的柱不乘 2）。",
              "两条均线的差和它的平滑。", levels=(0,),
              check=lambda p: "快线周期要小于慢线周期" if p["fast"] >= p["slow"] else None),
    Indicator("rsi", "相对强弱", "RSI", "摆动", "pane", (OFF("n1", "周期 1", 6), OFF("n2", "周期 2", 12), OFF("n3", "周期 3", 24)),
              (Output("rsi1", "RSI{n1}", color="c1"), Output("rsi2", "RSI{n2}", color="c2"), Output("rsi3", "RSI{n3}", color="c3")),
              _rsi, TDX + "SMA(上涨幅度, N, 1) ÷ SMA(涨跌幅度绝对值, N, 1) × 100（就是 Wilder 平滑，起头和 TradingView 不同，"
              "开头几十根有差别）。", "一段时间里涨的力量占多少。", levels=(70, 50, 30)),
    Indicator("rsi_centered", "居中 RSI", "CRSI", "摆动", "pane", (N(default=14),), (Output("crsi", "CRSI{n}"),),
              _rsi_centered, "RSI ÷ 50 − 1，换算到 −1 ~ 1、0 居中（Talyx 的 Centered RSI）。", "RSI 换个刻度。", levels=(0,)),
    Indicator("kdj", "随机指标", "KDJ", "摆动", "pane", (N(default=9), N("m1", "M1", 3), N("m2", "M2", 3)),
              (Output("k", "K", color="c1"), Output("d", "D", color="c2"), Output("j", "J", color="c3")),
              _kdj, TDX + "RSV = (收盘 − N 日最低)/(N 日最高 − N 日最低) × 100，K = SMA(RSV, M1, 1)，D = SMA(K, M2, 1)，"
              "J = 3K − 2D。", "收盘在近期高低区间里的位置。", levels=(80, 50, 20)),
    Indicator("stoch", "随机振荡", "Stoch", "摆动", "pane", (N("k", "%K 周期", 14), N("d", "%D 平滑", 3)),
              (Output("k", "%K", color="c1"), Output("d", "%D", color="c2")),
              _stoch, "TradingView 的 Stochastic：%K = 100 × (收盘 − N 根最低)/(N 根最高 − N 根最低)，%D = %K 的 M 根简单平均。",
              "和 KDJ 同源，平滑方式不同。", levels=(80, 50, 20)),
    Indicator("stoch_rsi", "随机 RSI", "StochRSI", "摆动", "pane",
              (N("rsi_n", "RSI 周期", 14), N("stoch_n", "随机周期", 14), N("k", "K 平滑", 3), N("d", "D 平滑", 3)),
              (Output("k", "K", color="c1"), Output("d", "D", color="c2")),
              _stoch_rsi, "对 RSI 再算随机振荡（TradingView 的 Stoch RSI）；RSI 用上面通达信式的那个。", "RSI 在近期高低区间里的位置。",
              levels=(80, 50, 20)),
    Indicator("cci", "顺势指标", "CCI", "摆动", "pane", (N(default=14),), (Output("cci", "CCI{n}"),),
              _cci, TDX + "典型价 TP = (高+低+收)/3，CCI = (TP − TP 的 N 日均值)/(0.015 × TP 的 N 日平均绝对偏差)"
              "（TradingView 默认周期是 20）。", "偏离平均的程度。", levels=(100, 0, -100)),
    Indicator("wr", "威廉指标", "WR", "摆动", "pane", (OFF("n1", "周期 1", 10), OFF("n2", "周期 2", 6)),
              (Output("wr1", "WR{n1}", color="c1"), Output("wr2", "WR{n2}", color="c2")),
              _wr, TDX + "WR = 100 × (N 日最高 − 收盘)/(N 日最高 − N 日最低)，0 在上、100 在下"
              "（TradingView 的 %R 是它的相反数，范围 −100 ~ 0）。", "收盘离近期最高价有多远。", levels=(80, 50, 20)),
    Indicator("dmi", "趋向指标", "DMI", "趋势", "pane", (N(default=14), N("m", "ADX 平滑", 14)),
              (Output("pdi", "+DI", color="up"), Output("mdi", "−DI", color="down"), Output("adx", "ADX", color="c1")),
              _dmi, "Wilder 的原始定义（照 TradingView 文档里 ta.dmi 的参考写法，用 Wilder 平滑）；"
              "通达信的 DMI 用 N 日求和、ADX 用简单平均、默认 14 / 6，数值有差别。", "多空力量和趋势强度。",
              levels=(25,)),
    Indicator("ao", "动量震荡", "AO", "摆动", "pane", (N("fast", "快线", 5), N("slow", "慢线", 34)),
              (Output("ao", "AO", "hist_rise"),), _ao,
              "Bill Williams 的定义：(高+低)/2 的 5 根简单平均 − 34 根简单平均；柱子比上一根高画涨色、低画跌色。",
              "中价的快慢均线之差。", levels=(0,), check=lambda p: "快线周期要小于慢线周期" if p["fast"] >= p["slow"] else None),
    Indicator("mtm", "动量", "MTM", "摆动", "pane", (N(default=12), N("m", "均线", 6)),
              (Output("mtm", "MTM", color="c1"), Output("mamtm", "MAMTM", color="c2")),
              _mtm, TDX + "MTM = 收盘 − N 日前收盘，MAMTM 是它的 M 日均线（Talyx 的 Momentum 是 N 根涨跌幅，见 ROC）。",
              "N 日的价格变化。", levels=(0,)),
    Indicator("roc", "变动率", "ROC", "摆动", "pane", (N(default=12), N("m", "均线", 6)),
              (Output("roc", "ROC", color="c1"), Output("maroc", "MAROC", color="c2")),
              _roc, TDX + "ROC = 100 × (收盘 − N 日前收盘)/N 日前收盘，MAROC 是它的 M 日均线。", "N 日涨跌幅（%）。",
              levels=(0,)),
    Indicator("uo", "终极振荡", "UO", "摆动", "pane", (N("n1", "短", 7), N("n2", "中", 14, lo=2), N("n3", "长", 28, lo=3)),
              (Output("uo", "UO"),), _uo,
              "Larry Williams 的定义：买压 = 收盘 − min(最低, 昨收)，真实区间 = max(最高, 昨收) − min(最低, 昨收)，"
              "UO = 100/7 × (4·短期比 + 2·中期比 + 长期比)，比 = 买压之和 ÷ 区间之和。", "三个周期合起来的买压。",
              levels=(70, 50, 30),
              check=lambda p: "三个周期要从短到长" if not p["n1"] < p["n2"] < p["n3"] else None),
    Indicator("chop", "震荡指数", "CHOP", "波动", "pane", (N(default=14, lo=2),), (Output("chop", "CHOP{n}"),), _chop,
              "E. W. Dreiss 的定义：100 × log10(N 根真实波幅之和 ÷ (N 根最高 − N 根最低)) ÷ log10(N)；"
              "第一根没有昨收，真实波幅取高 − 低。", "数值高说明来回震荡、低说明走得直。", levels=(61.8, 38.2)),
    Indicator("bias", "乖离率", "BIAS", "摆动", "pane", (OFF("n1", "周期 1", 6), OFF("n2", "周期 2", 12), OFF("n3", "周期 3", 24)),
              (Output("bias1", "BIAS{n1}", color="c1"), Output("bias2", "BIAS{n2}", color="c2"),
               Output("bias3", "BIAS{n3}", color="c3")),
              _bias, TDX + "BIAS = 100 × (收盘 − N 日均线)/N 日均线（Talyx 的 Trend Distance 是同一个东西除以 100）。",
              "收盘离均线多远（%）。", levels=(0,)),
    Indicator("trix", "三重指数平滑", "TRIX", "摆动", "pane", (N(default=12), N("m", "均线", 9)),
              (Output("trix", "TRIX", color="c1"), Output("matrix", "MATRIX", color="c2")),
              _trix, TDX + "TR = EMA(EMA(EMA(收盘, N), N), N)，TRIX = 100 × (TR − 昨日 TR)/昨日 TR，MATRIX 是它的 M 日均线。",
              "三重平滑后的变化率。", levels=(0,)),
    Indicator("dma", "平行线差", "DMA", "摆动", "pane", (N("n1", "短", 10), N("n2", "长", 50), N("m", "均线", 10)),
              (Output("dif", "DIF", color="c1"), Output("difma", "DIFMA", color="c2")),
              _dma, TDX + "DIF = 短期均线 − 长期均线，DIFMA 是 DIF 的 M 日均线。", "两条均线的差。", levels=(0,),
              check=lambda p: "短周期要小于长周期" if p["n1"] >= p["n2"] else None),
    Indicator("psy", "心理线", "PSY", "摆动", "pane", (N(default=12), N("m", "均线", 6)),
              (Output("psy", "PSY", color="c1"), Output("psyma", "PSYMA", color="c2")),
              _psy, TDX + "PSY = N 日里收盘比前一日高的天数 ÷ N × 100。", "N 日里上涨天数占比。", levels=(75, 50, 25)),
    Indicator("brar", "情绪指标", "BRAR", "摆动", "pane", (N(default=26),),
              (Output("br", "BR", color="c1"), Output("ar", "AR", color="c2")),
              _brar, TDX + "BR = Σmax(0, 最高 − 昨收)/Σmax(0, 昨收 − 最低) × 100，AR = Σ(最高 − 开盘)/Σ(开盘 − 最低) × 100，"
              "都是 N 日之和。", "人气和意愿。", levels=(100,)),
    # ---------------------------------------------------------------- 波动
    Indicator("atr", "真实波幅均值", "ATR", "波动", "pane", (N(default=14),), (Output("atr", "ATR{n}"),),
              _atr, TDX + "真实波幅的 N 日简单平均（TradingView 用 Wilder 平滑，数值接近但不相等）。", "平均每根的波动幅度。"),
    Indicator("stddev", "标准差", "STD", "波动", "pane", (N(default=20, lo=2),), (Output("std", "STD{n}"),),
              _stddev, "N 根收盘价的样本标准差（除以 N−1，和布林线、通达信 STD 一样；TradingView 用总体标准差）。",
              "收盘价的离散程度。"),
    Indicator("hv", "历史波动率", "HV", "波动", "pane", (N(default=20, lo=2),), (Output("hv", "HV{n}（年化 %）"),),
              _hv, "每根的涨跌幅（收盘 ÷ 上一根收盘 − 1）取 N 根样本标准差，再乘 √(一年的根数) × 100 年化："
              "日线按 250、周线 52、月线 12（和行情页的「20 日年化波动率」同口径）。", "已经发生的波动有多大。"),
    # ---------------------------------------------------------------- 成交量
    Indicator("volume", "成交量", "VOL", "成交量", "price_bottom", (OFF("m1", "均线 1", 5), OFF("m2", "均线 2", 10)),
              (Output("vol", "成交量", "volume"), Output("mavol1", "MA{m1}", color="c1"), Output("mavol2", "MA{m2}", color="c2")),
              _volume, TDX + "柱子按当根收盘 ≥ 开盘画涨色、否则跌色；画在价格区的底部，用自己的刻度（Talyx、TradingView 的放法）。",
              "每根的成交量（股）。", needs_volume=True),
    Indicator("obv", "能量潮", "OBV", "成交量", "pane", (N("m", "均线", 30),),
              (Output("obv", "OBV", color="c1"), Output("maobv", "MAOBV", color="c2")),
              _obv, "Granville 的定义：从第一根起累加，收盘比上一根高加当根成交量、低减、平不变（第一根记 0）；"
              "MAOBV 是它的 M 日均线（通达信的做法）。累加的起点不同数值就不同，要看的是走向。", "量价配合的累计。",
              needs_volume=True),
    Indicator("ad", "累积派发线", "A/D", "成交量", "pane", (), (Output("ad", "A/D"),), _ad,
              "Marc Chaikin 的定义：每根的 CLV = ((收 − 低) − (高 − 收))/(高 − 低)（高 = 低时记 0），A/D 是 CLV × 成交量 的累加。",
              "收在高位还是低位，按量累计。", needs_volume=True),
    Indicator("cmf", "蔡金资金流", "CMF", "成交量", "pane", (N(default=20),), (Output("cmf", "CMF{n}"),), _cmf,
              "Marc Chaikin 的定义：N 根里 CLV × 成交量 之和 ÷ 成交量之和。", "N 根里资金偏向流入还是流出。", levels=(0,),
              needs_volume=True),
    Indicator("mfi", "资金流量", "MFI", "成交量", "pane", (N(default=14),), (Output("mfi", "MFI{n}"),), _mfi,
              "典型价 TP = (高+低+收)/3，TP 比上一根高的记正资金流 TP×量、低的记负资金流，"
              "MFI = 100 − 100/(1 + N 根正流之和 ÷ N 根负流之和)（第一根没有上一根，不计）。", "带成交量的 RSI。",
              levels=(80, 50, 20), needs_volume=True),
    Indicator("rvol", "相对成交量", "RVOL", "成交量", "pane", (N(default=20),), (Output("rvol", "RVOL{n}"),), _rvol,
              "当根成交量 ÷ 前 N 根（不含当根）的平均成交量（行情页「量比」的算法；Talyx 用中位数再减 1）。",
              "今天的量是平时的几倍。", levels=(1,), needs_volume=True),
    Indicator("vr", "成交量变异率", "VR", "成交量", "pane", (N(default=26), N("m", "均线", 6)),
              (Output("vr", "VR", color="c1"), Output("mavr", "MAVR", color="c2")),
              _vr, TDX + "N 日里 上涨日成交量 TH、下跌日 TL、平盘日 TQ，VR = 100 × (2·TH + TQ)/(2·TL + TQ)。",
              "涨的日子和跌的日子的量比。", levels=(100,), needs_volume=True),
    Indicator("vp_visible", "成交量分布（可见范围）", "VPVR", "成交量", "price",
              (P("rows", "价位格数", 24, lo=4, hi=200), P("va", "价值区 %", 70.0, "float", 10, 100, 5)),
              (Output("profile", "分布", "profile"),), _vp_visible,
              "图上看得见的那一段 K 线，每根的成交量按它的最高最低均匀摊到各价位格（日 K 没有逐笔，只能这样估）；"
              "控制点是量最大的一格，价值区从控制点往两边扩到总量的 N%。拖动、缩放后按新的可见范围重算。",
              "这一段里哪些价位成交多。", needs_volume=True, profile=True),
    Indicator("vp_fixed", "成交量分布（最近 N 根）", "VP", "成交量", "price",
              (P("bars", "最近几根", 120, lo=5, hi=5000), P("rows", "价位格数", 24, lo=4, hi=200),
               P("va", "价值区 %", 70.0, "float", 10, 100, 5)),
              (Output("profile", "分布", "profile"),), _vp_fixed,
              "和可见范围的那个一样算，范围固定是最近 N 根；要指定起止日期，用左边画线工具里的「成交量分布」框一段。",
              "最近一段里哪些价位成交多。", needs_volume=True, profile=True),
    Indicator("vp_session", "交易时段成交量分布", "SVP", "成交量", "price",
              (P("rows", "价位格数", 24, lo=1, hi=100), P("va", "价值区 %", 70.0, "float", 1, 100, 5),
               P("lower", "摊量用的周期", "auto", "choice", choices=SVP_CHOICES)),
              (Output("profile", "分布", "profile"),), _vp_session,
              "照 Talyx（它照 TradingView 的 Session Volume Profile）：每个交易日一个分布，量从更小周期的 K 线摊——"
              "每根小 K 线的量按它的最高最低和各价位格的重叠分，收盘 ≥ 开盘记阳线量；控制点是量最大的一格，价值区从"
              "控制点往两边扩到这一天总量的 N%。自动选的周期：1~15 分钟的图用 1 分钟线，30 分钟用 5 分钟，60 分钟用"
              " 15 分钟（TradingView 用 10 分钟，这里没有），日线及以上用 60 分钟线，每根 K 线自己一段。分钟 K 线只有"
              "最近几百根，更早的日子没有小周期数据：日线上不画，分钟线上用那根 K 线自己摊。加密货币按 UTC 分日。",
              "每天哪些价位成交多。", needs_volume=True, profile=True),
    Indicator("delta", "成交量差（Delta）", "Delta", "订单流", "pane",
              (P("mode", "数据", "auto", "choice", choices=(("auto", "自动（没有逐笔时推算）"), ("ticks", "只用逐笔"))),),
              (Output("delta", "Delta", style="hist"), Output("est", "推算", style="hidden")),
              _delta, "照 Talyx：Delta = 主动买量 − 主动卖量（A 股是外盘 − 内盘）。自动模式下，没有逐笔成交的那些 K 线用"
              "更小周期的 K 线推算（每根小 K 线收涨记 +成交量、收跌记 −成交量、平盘和上一根的收盘比），小周期也没有就用"
              "这根 K 线自己的涨跌估；推算出来的那几根画得淡一些。只用逐笔：没有逐笔的就空着。",
              "每根 K 线里主动买比主动卖多多少。", needs_volume=True),
    Indicator("cvd", "累计成交量差（CVD）", "CVD", "订单流", "pane",
              (P("mode", "数据", "auto", "choice", choices=(("auto", "自动（没有逐笔时推算）"), ("ticks", "只用逐笔"))),
               P("reset", "归零", "auto", "choice",
                 choices=(("auto", "自动（分钟线每天归零）"), ("session", "每天归零"), ("none", "不归零")))),
              (Output("cvd", "CVD", width=2), Output("est", "推算", style="hidden")),
              _cvd, "照 Talyx：把每根的 Delta（算法见 Delta）一根根加起来；按天归零时每个交易日从 0 起。"
              "没有 Delta 的那根空着，累计数照旧往下接。累加的起点不同数值就不同，要看的是走向。",
              "主动买卖差的累计。", needs_volume=True),
    # 衍生品：照 Talyx 的 Funding Rate / Open Interest / Derivatives Basis，数据由行情模块给（derivs.py）
    Indicator("funding_rate", "资金费率", "资金费率", "衍生品", "pane", (),
              (Output("rate", "资金费率", style="hist"),),       # 单位 %，写在说明里（图例里和名字重复就不显示）
              _funding, "照 Talyx：同名的币安 U 本位永续每次结算的资金费率 × 100（单位 %），从这次结算起一直画到下一次；"
              "正的是多头付给空头，负的反过来。数据是行情模块取的币安公开行情，一次最多 1000 次结算，再早的 K 线空着。"
              "只有加密货币有。",
              "永续合约多空双方之间定期结算的费率。", levels=(0,)),
    Indicator("open_interest", "未平仓合约量", "OI", "衍生品", "pane", (),
              (Output("oi", "OI", style="candle"), Output("oi_open", "开", style="hidden"),
               Output("oi_high", "高", style="hidden"), Output("oi_low", "低", style="hidden")),
              _open_interest, "照 Talyx：每根 K 线里未平仓合约量的开高低收画成蜡烛（开盘接上一根的收盘），比上一根收得高"
              "一种颜色、低另一种。点来自同名的币安 U 本位永续（1 分钟、5 分钟线用 5 分钟一个点，15、30、60 分钟线用同样长的，"
              "日线用 4 小时，周线月线用 1 天），一根里没有点的照上一个点画平的；币安只给最近 30 天，更早的 K 线空着。单位是基础币。"
              "只有加密货币有。",
              "还没平掉的合约有多少。"),
    Indicator("derivatives_basis", "期现基差", "基差", "衍生品", "pane", (),
              (Output("basis", "基差", style="hist"), Output("mark", "标记价", style="value"),
               Output("index", "指数价", style="value")),
              _basis, "照 Talyx：100 × (标记价 − 指数价) ÷ 指数价（单位 %），画成柱子；图例的读数里另有标记价、指数价。"
              "标记价、指数价是同名币安 U 本位永续的公开行情（行情模块取的）。只有加密货币有。",
              "永续合约的标记价比现货指数高（低）多少。", levels=(0,)),
)

BY_ID: dict[str, Indicator] = {i.id: i for i in INDICATORS}

# Talyx 内置而这里没做的，和原因（给 notes 和 /api/chart/meta 用）
NOT_DONE: tuple = ()          # 资金费率、未平仓合约量、期现基差 12-09 做完：数据经注册表取行情模块的三个工具（derivs.py）

CATEGORIES = ("均线", "通道", "趋势", "摆动", "波动", "成交量", "订单流", "衍生品")


def catalog() -> list[dict]:
    return [i.public() for i in INDICATORS]


def normalize(ind_id: str, params: dict | None) -> tuple[Indicator, dict]:
    """补默认值、做类型和范围检查，返回 (定义, 参数)。"""
    if ind_id not in BY_ID:
        raise ChartError(f"没有这个指标：{str(ind_id)[:40]}")
    spec = BY_ID[ind_id]
    params = dict(params or {})
    known = {p.key for p in spec.params}
    unknown = [k for k in params if k not in known]
    if unknown:
        raise ChartError(f"{spec.name}没有参数 {'、'.join(map(str, unknown[:5]))}")
    out: dict = {}
    for p in spec.params:
        v = params.get(p.key, p.default)
        if p.kind == "choice":
            if v not in [c[0] for c in p.choices]:
                raise ChartError(f"{spec.name}的「{p.label}」只能是：{'、'.join(c[1] for c in p.choices)}")
        else:
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                raise ChartError(f"{spec.name}的「{p.label}」要是数字")
            if p.kind == "int":
                if int(v) != v:
                    raise ChartError(f"{spec.name}的「{p.label}」要是整数")
                v = int(v)
            else:
                v = float(v)
            if (p.min is not None and v < p.min) or (p.max is not None and v > p.max):
                raise ChartError(f"{spec.name}的「{p.label}」要在 {p.min:g} 到 {p.max:g} 之间")
        out[p.key] = v
    if spec.check is not None:
        problem = spec.check(out)
        if problem:
            raise ChartError(f"{spec.name}：{problem}")
    return spec, out


def warmup(ind_id: str, params: dict) -> int:
    """要多取多少根前面的 K 线，显示出来的那段才不受起头影响（指数平滑类按 3 倍周期算，最多 1000）。"""
    spec = BY_ID.get(ind_id)
    if spec is None:
        return 0
    nums = [v for k, v in params.items() if isinstance(v, int) and not isinstance(v, bool) and k not in ("rows",)]
    biggest = max(nums or [0])
    if ind_id in ("vp_fixed", "vp_visible", "ad", "obv", "vwap", "pivots", "cvd", "delta", "funding_rate",
                  "open_interest", "derivatives_basis"):
        return 0 if ind_id != "pivots" else 260
    return int(min(1000, biggest * 3 + 10))


def label(text: str, params: dict) -> str:
    try:
        return text.format(**params)
    except (KeyError, IndexError, ValueError):
        return text


def compute(ind_id: str, params: dict | None, df: pd.DataFrame, ctx: dict | None = None) -> dict:
    """算一个指标。返回 {"outputs": {key: ndarray}} 或 {"profile": {...}}；数据不够时抛 ChartError。"""
    spec, p = normalize(ind_id, params)
    ctx = dict(ctx or {})
    if spec.needs_volume and ("volume" not in df or df["volume"].isna().all()):
        # 图例上已经写着指标的名字，这句话里不再重复
        raise ChartError("砖形图这类不按时间的图没有成交量" + ("" if spec.id == "volume" else "，这个指标算不了"))
    result = spec.fn(df, p, ctx)
    if spec.profile:
        return {"spec": spec, "params": p, "profile": result["profile"]}
    outputs = {}
    for o in spec.outputs:
        arr = np.asarray(result[o.key], dtype=float)
        if len(arr) != len(df):
            raise ChartError(f"{spec.name}的输出长度不对")
        outputs[o.key] = arr
    return {"spec": spec, "params": p, "outputs": outputs}


def offset_of(o: Output, params: dict) -> int:
    """输出画的时候平移几根（一目均衡表：平移参数 − 1）。"""
    if isinstance(o.offset, str):
        return o.offset_sign * (int(params.get(o.offset, 0)) - 1)
    return o.offset_sign * int(o.offset or 0)
