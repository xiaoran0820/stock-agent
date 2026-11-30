"""技术指标。口径尽量与国内行情软件（通达信 / 同花顺）一致。输入输出均为 pandas Series。"""

from __future__ import annotations

import numpy as np
import pandas as pd


def sma(x: pd.Series, n: int) -> pd.Series:
    return x.rolling(n, min_periods=n).mean()


def ema(x: pd.Series, n: int) -> pd.Series:
    # 通达信 EMA：Y = (2·X + (N-1)·Y') / (N+1)，首值取第一根
    return x.ewm(span=n, adjust=False).mean()


def smoothed(x: pd.Series, n: int, m: int = 1) -> pd.Series:
    """通达信 SMA(X, N, M)：Y = (M·X + (N-M)·Y') / N"""
    return x.ewm(alpha=m / n, adjust=False).mean()


def std(x: pd.Series, n: int) -> pd.Series:
    return x.rolling(n, min_periods=n).std(ddof=1)


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    diff = close.diff()
    up = smoothed(diff.clip(lower=0), n)
    total = smoothed(diff.abs(), n)
    out = 100 * up / total.replace(0, np.nan)
    out.iloc[:n] = np.nan
    return out


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> tuple[pd.Series, pd.Series, pd.Series]:
    """返回 (DIF, DEA, MACD 柱)。柱 = 2 × (DIF - DEA)。"""
    dif = ema(close, fast) - ema(close, slow)
    dea = ema(dif, signal)
    return dif, dea, 2 * (dif - dea)


def kdj(high: pd.Series, low: pd.Series, close: pd.Series, n: int = 9, m1: int = 3, m2: int = 3
        ) -> tuple[pd.Series, pd.Series, pd.Series]:
    llv = low.rolling(n, min_periods=1).min()
    hhv = high.rolling(n, min_periods=1).max()
    span = (hhv - llv).replace(0, np.nan)
    rsv = ((close - llv) / span * 100).fillna(50.0)
    k = smoothed(rsv, m1)
    d = smoothed(k, m2)
    return k, d, 3 * k - 2 * d


def boll(close: pd.Series, n: int = 20, k: float = 2.0) -> tuple[pd.Series, pd.Series, pd.Series]:
    """返回 (上轨, 中轨, 下轨)。"""
    mid = sma(close, n)
    sd = std(close, n)
    return mid + k * sd, mid, mid - k * sd


def atr(high: pd.Series, low: pd.Series, close: pd.Series, n: int = 14) -> pd.Series:
    prev = close.shift(1)
    tr = pd.concat([high - low, (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)
    return tr.rolling(n, min_periods=n).mean()


def highest(x: pd.Series, n: int) -> pd.Series:
    return x.rolling(n, min_periods=n).max()


def lowest(x: pd.Series, n: int) -> pd.Series:
    return x.rolling(n, min_periods=n).min()


def cross_above(a: pd.Series, b: pd.Series | float) -> pd.Series:
    b = b if isinstance(b, pd.Series) else pd.Series(b, index=a.index)
    return (a > b) & (a.shift(1) <= b.shift(1))


def cross_below(a: pd.Series, b: pd.Series | float) -> pd.Series:
    b = b if isinstance(b, pd.Series) else pd.Series(b, index=a.index)
    return (a < b) & (a.shift(1) >= b.shift(1))


def snapshot(df: pd.DataFrame) -> dict:
    """最新一根 K 线上的常用指标值 + 客观状态描述（不含买卖建议）。"""
    c, h, l, v = df["close"], df["high"], df["low"], df["volume"]
    n = len(df)

    def last(s: pd.Series, digits: int = 3):
        val = s.iloc[-1] if len(s) else np.nan
        return None if pd.isna(val) else round(float(val), digits)

    out: dict = {"bars": n, "close": last(c)}
    mas = {}
    for p in (5, 10, 20, 60, 120, 250):
        if n >= p:
            mas[f"ma{p}"] = last(sma(c, p))
    out["ma"] = mas
    dif, dea, hist = macd(c)
    out["macd"] = {"dif": last(dif), "dea": last(dea), "hist": last(hist)}
    out["rsi"] = {f"rsi{p}": last(rsi(c, p), 2) for p in (6, 12, 24) if n > p}
    k, d, j = kdj(h, l, c)
    out["kdj"] = {"k": last(k, 2), "d": last(d, 2), "j": last(j, 2)}
    if n >= 20:
        up, mid, lowb = boll(c)
        out["boll"] = {"upper": last(up), "mid": last(mid), "lower": last(lowb)}
        out["atr14"] = last(atr(h, l, c, 14))
        vol_ma5 = v.rolling(5).mean().shift(1).iloc[-1]
        out["volume_vs_5d_avg"] = round(float(v.iloc[-1] / vol_ma5), 2) if vol_ma5 else None

    states: list[str] = []
    price = float(c.iloc[-1])
    for p in (20, 60, 250):
        m = mas.get(f"ma{p}")
        if m:
            states.append(f"收盘价在{p}日均线{'上方' if price >= m else '下方'}（偏离{(price / m - 1) * 100:+.1f}%）")
    if all(f"ma{p}" in mas for p in (5, 10, 20, 60)):
        seq = [mas["ma5"], mas["ma10"], mas["ma20"], mas["ma60"]]
        if seq == sorted(seq, reverse=True):
            states.append("5/10/20/60日均线多头排列")
        elif seq == sorted(seq):
            states.append("5/10/20/60日均线空头排列")
    if n >= 35:
        if bool(cross_above(dif, dea).iloc[-1]):
            states.append("MACD 当日金叉")
        elif bool(cross_below(dif, dea).iloc[-1]):
            states.append("MACD 当日死叉")
        else:
            states.append(f"MACD：DIF {'高于' if dif.iloc[-1] > dea.iloc[-1] else '低于'} DEA，"
                          f"DIF 在零轴{'上方' if dif.iloc[-1] > 0 else '下方'}")
    r14 = rsi(c, 14).iloc[-1] if n > 14 else np.nan
    if not pd.isna(r14):
        zone = "超买区(>70)" if r14 > 70 else "超卖区(<30)" if r14 < 30 else "中性区间"
        states.append(f"RSI14={r14:.1f}，处于{zone}")
    if "boll" in out and out["boll"]["upper"] is not None:
        b = out["boll"]
        if price > b["upper"]:
            states.append("收盘价在布林上轨之上")
        elif price < b["lower"]:
            states.append("收盘价在布林下轨之下")
    for days in (5, 20, 60, 120, 250):
        if n > days:
            out.setdefault("returns_pct", {})[f"{days}d"] = round(float(c.iloc[-1] / c.iloc[-1 - days] - 1) * 100, 2)
    if n >= 250:
        hi, lo = float(h.iloc[-250:].max()), float(l.iloc[-250:].min())
        out["range_250d"] = {"high": round(hi, 3), "low": round(lo, 3),
                             "position_pct": round((price - lo) / (hi - lo) * 100, 1) if hi > lo else None}
    if n > 21:
        rets = c.pct_change().iloc[-20:]
        out["volatility_20d_annualized_pct"] = round(float(rets.std(ddof=1) * np.sqrt(250) * 100), 1)
    out["states"] = states
    return out
