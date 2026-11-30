"""测试公用：构造不联网的合成行情；记录对话后端回调的小工具。"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest


def make_frame(closes, opens=None, highs=None, lows=None, factor=None, start="2024-01-02", **flags) -> pd.DataFrame:
    """用给定的收盘价序列造一份引擎可用的行情表（默认无涨跌停、因子为 1）。"""
    c = np.asarray(closes, dtype=float)
    n = len(c)
    o = np.asarray(opens, dtype=float) if opens is not None else c.copy()
    h = np.asarray(highs, dtype=float) if highs is not None else np.maximum(o, c)
    l = np.asarray(lows, dtype=float) if lows is not None else np.minimum(o, c)
    f = np.asarray(factor, dtype=float) if factor is not None else np.ones(n)
    df = pd.DataFrame({
        "date": pd.bdate_range(start, periods=n),
        "open": o, "high": h, "low": l, "close": c, "volume": np.full(n, 1e6),
        "raw_open": o / f, "raw_high": h / f, "raw_low": l / f, "raw_close": c / f, "factor": f,
    })
    for name in ("up_open", "dn_open", "up_close", "dn_close"):
        df[name] = np.asarray(flags.get(name, np.zeros(n, dtype=bool)), dtype=bool)
    return df


@pytest.fixture
def random_frame() -> pd.DataFrame:
    rng = np.random.default_rng(7)
    n = 420
    close = 50 * np.exp(np.cumsum(rng.normal(0.0004, 0.02, n)))
    open_ = close * (1 + rng.normal(0, 0.004, n))
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.006, n)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.006, n)))
    df = make_frame(close, open_, high, low)
    df["volume"] = rng.uniform(5e5, 5e6, n)
    return df


class Recorder:
    """顶替 TurnSink：把对话后端的每次回调记下来，供断言。"""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def __getattr__(self, name):
        def record(*args):
            self.calls.append((name, *args))
        return record

    def of(self, name: str) -> list[tuple]:
        return [c for c in self.calls if c[0] == name]

    def names(self) -> list[str]:
        out: list[str] = []
        for c in self.calls:
            if not (out and out[-1] == c[0] == "delta"):      # 连续的文字片段合并成一个
                out.append(c[0])
        return out
