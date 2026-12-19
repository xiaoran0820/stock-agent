"""走势位置：一份已经定下来的日 K（前复权）上的 52 周位置、均线、几段涨跌幅、波动、量比。都是纯计算，不取数。

口径（文字在 texts.STOCK_NOTES）：
- 52 周 = 最近一根往前 365 天（日历日）以内的日 K；最高、最低用最高价、最低价。
- 均线是收盘价的简单移动平均（indicators.sma），根数不够就是 None。
- 涨跌幅 = 最近收盘 ÷ N 根以前的收盘 − 1；年初至今对的是上一年最后一根的收盘。
- 年化波动率 = 日对数收益的样本标准差 × √一年的交易日数（markets.default_rules 的 periods_per_year）。
- ATR 用 indicators.atr（14 日真实波幅的简单平均）；最大回撤用 52 周窗口里的收盘价。
- 量比 = 最近一根成交量 ÷ 前 5 根的平均成交量（和行情页、名词解释里的「量比」同一个意思：比前 5 个交易日放量还是缩量）。
`tests/test_review_trend.py` 有手算核对的样例。
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from ... import indicators as ind

VOLUME_BASE = 5                  # 量比的分母：前几根的平均成交量

MA_PERIODS = (5, 10, 20, 60, 120, 250)
RETURN_WINDOWS = (5, 20, 60, 120, 250)
VOL_WINDOWS = (20, 60, 250)
ALIGN = (5, 10, 20, 60)          # 多头 / 空头排列看这四条


def _r(x, digits: int = 4):
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return round(v, digits) if math.isfinite(v) else None


def day_change(df: pd.DataFrame) -> dict:
    """最近一根的涨跌：收盘、涨跌幅（前复权收盘对前一根）、5 日涨跌幅、量比，A 股另有涨停、跌停收盘的标记。"""
    c = df["close"].astype(float).to_numpy()
    v = df["volume"].astype(float).to_numpy()
    n = len(c)
    out = {"date": df["date"].iloc[-1].strftime("%Y-%m-%d"), "close": _r(df["raw_close"].iloc[-1] if "raw_close" in df else c[-1]),
           "change_pct": _r((c[-1] / c[-2] - 1) * 100, 2) if n >= 2 and c[-2] > 0 else None,
           "change_5d_pct": _r((c[-1] / c[-6] - 1) * 100, 2) if n >= 6 and c[-6] > 0 else None,
           "volume_ratio": None, "limit": None}
    if n >= VOLUME_BASE + 1:
        base = float(np.mean(v[-VOLUME_BASE - 1:-1]))
        out["volume_ratio"] = _r(v[-1] / base, 2) if base > 0 else None
    if "up_close" in df and bool(df["up_close"].iloc[-1]):
        out["limit"] = "up"
    elif "dn_close" in df and bool(df["dn_close"].iloc[-1]):
        out["limit"] = "down"
    return out


def summarize(df: pd.DataFrame, periods_per_year: int) -> dict:
    """一份完整日 K（按日期升序、至少 2 根）上的走势位置。"""
    if len(df) < 2:
        raise ValueError("日 K 不到 2 根，算不出走势位置")
    c = df["close"].astype(float)
    cv = c.to_numpy()
    n = len(cv)
    last_date = df["date"].iloc[-1]
    close = float(cv[-1])

    window = df[df["date"] > last_date - pd.Timedelta(days=365)]
    hi_i, lo_i = window["high"].astype(float).idxmax(), window["low"].astype(float).idxmin()
    hi, lo = float(df.loc[hi_i, "high"]), float(df.loc[lo_i, "low"])
    range52 = {
        "high": _r(hi), "high_date": df.loc[hi_i, "date"].strftime("%Y-%m-%d"),
        "low": _r(lo), "low_date": df.loc[lo_i, "date"].strftime("%Y-%m-%d"),
        "position_pct": _r((close - lo) / (hi - lo) * 100, 1) if hi > lo else None,
        "from_high_pct": _r((close / hi - 1) * 100, 2) if hi > 0 else None,
        "from_low_pct": _r((close / lo - 1) * 100, 2) if lo > 0 else None,
        "bars": int(len(window)),
        "full_year": bool(df["date"].iloc[0] <= last_date - pd.Timedelta(days=365)),
    }

    mas = {}
    for p in MA_PERIODS:
        m = _r(ind.sma(c, p).iloc[-1]) if n >= p else None
        mas[f"ma{p}"] = {"period": p, "value": m,
                         "above": None if m is None else close > m,
                         "distance_pct": None if not m else _r((close / m - 1) * 100, 2)}
    vals = [mas[f"ma{p}"]["value"] for p in ALIGN]
    if any(x is None for x in vals):
        alignment = None
    elif all(a > b for a, b in zip(vals, vals[1:])):
        alignment = "bull"
    elif all(a < b for a, b in zip(vals, vals[1:])):
        alignment = "bear"
    else:
        alignment = "mixed"

    returns = {f"d{p}": (_r((close / cv[-1 - p] - 1) * 100, 2) if n > p and cv[-1 - p] > 0 else None)
               for p in RETURN_WINDOWS}
    prev_year = df[df["date"].dt.year < last_date.year]
    returns["ytd"] = _r((close / float(prev_year["close"].iloc[-1]) - 1) * 100, 2) if len(prev_year) else None

    logret = np.diff(np.log(cv))
    vol = {f"d{p}": (_r(float(np.std(logret[-p:], ddof=1)) * math.sqrt(periods_per_year) * 100, 2)
                     if len(logret) >= p else None) for p in VOL_WINDOWS}
    atr = ind.atr(df["high"].astype(float), df["low"].astype(float), c, 14).iloc[-1] if n >= 15 else None
    wc = window["close"].astype(float).to_numpy()
    peak = np.maximum.accumulate(wc)
    max_dd = float(np.min(wc / peak - 1)) * 100 if len(wc) else None
    volatility = {**vol, "atr14": _r(atr), "atr_pct": _r(atr / close * 100, 2) if atr and close else None,
                  "max_drawdown_pct": _r(max_dd, 2), "periods_per_year": int(periods_per_year)}

    return {"as_of": last_date.strftime("%Y-%m-%d"), "close": _r(close), "bars": n, "range52": range52,
            "ma": mas, "alignment": alignment, "returns": returns, "volatility": volatility,
            "day": day_change(df)}


ALIGNMENT_TEXT = {"bull": "多头排列", "bear": "空头排列", "mixed": "交织", None: "根数不够，看不出"}
