"""合成行情：测试用（测试一律不联网），也给演示和手工核对用。不是真实数据，页面上不会当真实数据显示。

一只股票的走势由代码决定（同一个代码每次生成的一样）：对数收益是正态的随机游走，可以带一个"因子"
（某个已知量越高、之后几天的收益越高），用来检验因子评估能不能把它找出来。分红送转按给定的日子和比例处理：
原价在除权日跳一下，复权因子跟着变，复权价连续。
"""

from __future__ import annotations

import hashlib
from datetime import date

import numpy as np

from .warehouse import Bars, Panel


def _seed(text: str) -> int:
    return int(hashlib.sha1(text.encode("utf-8")).hexdigest()[:8], 16)


def business_days(start: date, end: date) -> np.ndarray:
    days = np.arange(np.datetime64(start, "D"), np.datetime64(end, "D") + np.timedelta64(1, "D"))
    weekday = (days.astype("datetime64[D]").view("int64") - 4) % 7          # 1970-01-01 是星期四
    return days[weekday < 5]


def synthetic_bars(symbol: str, start: date = date(2016, 1, 1), end: date = date(2024, 12, 31), *,
                   market: str = "CN", listed: date | None = None, drift: float = 0.0003, vol: float = 0.02,
                   actions: tuple[tuple[str, float], ...] = (), seed: int | None = None, price: float = 20.0) -> Bars:
    """actions：[(除权日, 比例)]，比例 = 除权后的原价 ÷ 除权前（10 送 10 是 0.5）。"""
    rng = np.random.default_rng(_seed(symbol) if seed is None else seed)
    dates = business_days(listed or start, end)
    n = len(dates)
    ret = rng.normal(drift, vol, n)
    ret[0] = 0.0
    adj_close = price * np.exp(np.cumsum(ret))
    gap = rng.normal(0, vol / 4, n)
    adj_open = adj_close * np.exp(-ret + gap) if n else adj_close           # 开盘在前一天收盘附近
    adj_open[0] = adj_close[0]
    hi = np.maximum(adj_open, adj_close) * (1 + np.abs(rng.normal(0, vol / 3, n)))
    lo = np.minimum(adj_open, adj_close) * (1 - np.abs(rng.normal(0, vol / 3, n)))
    factor = np.ones(n)
    for day, ratio in sorted(actions, reverse=True):                          # 从后往前：除权日以前的因子乘上比例
        k = int(np.searchsorted(dates, np.datetime64(day)))
        factor[:k] *= ratio
    raw = lambda a: np.round(a / factor, 2)
    volume = np.round(rng.uniform(2e6, 2e7, n), -2)
    return Bars(symbol, market, dates, raw(adj_open), raw(hi), raw(lo), raw(adj_close), volume, factor,
                source="合成数据（测试用）", exhausted=listed is not None)


def synthetic_panel(n_symbols: int = 12, start: date = date(2018, 1, 1), end: date = date(2022, 12, 30), *,
                    signal: float = 0.0, horizon: int = 5, seed: int = 1, market: str = "US",
                    lots: int = 1, vol: float = 0.02) -> tuple[Panel, np.ndarray]:
    """直接造一个面板（不经过数据仓）。signal > 0 时埋一个"因子"：每天一个随机打分 s，
    之后 horizon 天里每天的收益多出 signal × s。返回 (面板, 打分表)。打分只在当天收盘后才知道。"""
    rng = np.random.default_rng(seed)
    dates = business_days(start, end)
    t, n = len(dates), n_symbols
    score = rng.normal(0, 1, (t, n))
    noise = rng.normal(0.0002, vol, (t, n))
    boost = np.zeros((t, n))
    if signal:
        for k in range(1, horizon + 1):                 # 第 i 天的打分影响 i+1 … i+horizon 天
            boost[k:] += signal * score[:-k] / horizon
    ret = noise + boost
    close = 50 * np.exp(np.cumsum(ret, axis=0))
    opn = np.empty_like(close)
    opn[0] = close[0]
    opn[1:] = close[:-1] * np.exp(rng.normal(0, vol / 5, (t - 1, n)))
    high = np.maximum(opn, close) * 1.005
    low = np.minimum(opn, close) * 0.995
    volume = np.round(1e6 * np.exp(rng.normal(0, 0.3, (t, n))))     # 最后才抽，前面的数不受影响
    zeros = np.zeros((t, n), dtype=bool)
    symbols = [f"S{j:03d}.US" if market == "US" else f"{600000 + j:06d}.SH" for j in range(n)]
    panel = Panel("synthetic", market, symbols, [f"合成{j}" for j in range(n)], np.full(n, lots), dates, opn, high,
                  low, close, volume, np.ones((t, n)), zeros, zeros.copy(), zeros.copy(), zeros.copy(),
                  ["合成数据（测试用）"], "synthetic")
    return panel, score
