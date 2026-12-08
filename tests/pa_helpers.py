"""价格行为测试共用的合成行情（不联网）。"""

from __future__ import annotations

from datetime import date, datetime

import numpy as np
import pandas as pd

from stockagent.markets import MARKET_TZ, default_rules, parse_symbol
from stockagent.server.pa import pipeline as pl


def frame(seed: int = 7, n: int = 1900, start: date = date(2019, 1, 2), base: float = 50.0,
          trend: float = 0.0002, body: float = 0.012) -> pd.DataFrame:
    """带多轮涨跌的日线：几段周期波 + 随机游走。价格取到分，像真实的 A 股日 K。"""
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range(start, periods=n)
    t = np.arange(n, dtype=float)
    wave = 0.25 * np.sin(2 * np.pi * t / 140.0 + seed) + 0.12 * np.sin(2 * np.pi * t / 55.0)
    drift = trend * t + rng.normal(0, 0.015, size=n).cumsum()
    close = np.maximum(base * np.exp(wave + 0.3 * drift), 2.0)
    open_ = np.concatenate([[close[0]], close[:-1]]) * (1 + rng.normal(0, body, size=n))
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.008, size=n)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.008, size=n)))
    vol = rng.integers(500_000, 3_000_000, size=n).astype(float)
    df = pd.DataFrame({"date": dates, "open": np.round(open_, 2), "high": np.round(high, 2), "low": np.round(low, 2),
                       "close": np.round(close, 2), "volume": vol})
    df["high"] = df[["open", "high", "close"]].max(axis=1)
    df["low"] = df[["open", "low", "close"]].min(axis=1)
    for k in ("open", "high", "low", "close"):
        df["raw_" + k] = df[k]
    df["factor"] = 1.0
    for k in ("up_open", "dn_open", "up_close", "dn_close"):
        df[k] = False
    return df


def bars_for(df: pd.DataFrame, code: str = "600519", timeframe: str = "1d", now: datetime | None = None,
             name: str = "测试股", **over) -> pl.Bars:
    sym = parse_symbol(code)
    if now is None:
        last = df["date"].iloc[-1].date()
        now = datetime(last.year, last.month, last.day, 20, 0, tzinfo=MARKET_TZ[sym.market])
    d, dropped = pl.finalize_period(df, timeframe, sym.market, now)
    rules = default_rules(sym)
    fields = dict(sym=sym, name=name, timeframe=timeframe, unit=pl.texts.UNIT[timeframe], df=d, daily=df,
                  quality="total_return", quality_note="", events=[], exhausted=False, degraded=False,
                  dropped_day=False, dropped_period=dropped, tick=pl.tick_size(sym, df), rules=rules,
                  lot=rules.lot_size, now=now)
    fields.update(over)
    return pl.Bars(**fields)


def patch_loader(monkeypatch, frames: dict[str, pd.DataFrame] | None = None, default_seed: int = 7) -> dict:
    """把 pipeline.load_bars 换成合成行情；返回记录每次调用的字典。"""
    calls: dict = {"n": 0}

    def fake(symbol: str, timeframe: str, now=None):
        calls["n"] += 1
        code = str(symbol).strip()
        df = (frames or {}).get(code)
        if df is None:
            df = frame(default_seed)
        return bars_for(df, code, timeframe)

    monkeypatch.setattr(pl, "load_bars", fake)
    return calls
