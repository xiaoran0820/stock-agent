"""复盘模块的走势位置（server/review/trend.py）：纯计算，数都是手算核对的。"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from stockagent.server.review import trend


def _frame(closes, dates, spread=0.5, volume=None):
    c = np.asarray(closes, dtype=float)
    return pd.DataFrame({"date": pd.DatetimeIndex(dates), "open": c, "high": c + spread, "low": c - spread, "close": c,
                         "volume": np.full(len(c), 1000.0) if volume is None else np.asarray(volume, dtype=float)})


def linear():
    """2025-01-02 起 300 个工作日，收盘 10、10.1、10.2…39.9；高低 ±0.5；成交量 1000，最后一根 3000。"""
    dates = pd.bdate_range("2025-01-02", periods=300)
    vol = np.full(300, 1000.0)
    vol[-1] = 3000.0
    return _frame(10 + 0.1 * np.arange(300), dates, volume=vol), dates


def test_linear_series_by_hand():
    df, dates = linear()
    out = trend.summarize(df, 252)
    assert out["close"] == pytest.approx(39.9) and out["bars"] == 300
    assert out["as_of"] == dates[-1].strftime("%Y-%m-%d")
    ma = out["ma"]
    assert ma["ma5"]["value"] == pytest.approx(39.7)                 # 39.5 ~ 39.9 的平均
    assert ma["ma5"]["above"] is True
    assert ma["ma5"]["distance_pct"] == pytest.approx(round((39.9 / 39.7 - 1) * 100, 2))
    assert ma["ma250"]["value"] == pytest.approx(27.45)              # 第 50 ~ 299 根：10 + 0.1 × 174.5
    assert out["alignment"] == "bull"
    r = out["returns"]
    assert r["d5"] == pytest.approx(round((39.9 / 39.4 - 1) * 100, 2))
    assert r["d250"] == pytest.approx(round((39.9 / 14.9 - 1) * 100, 2))
    last_2025 = list(dates.strftime("%Y-%m-%d")).index("2025-12-31")   # 上一年最后一根
    assert r["ytd"] == pytest.approx(round((39.9 / (10 + 0.1 * last_2025) - 1) * 100, 2))
    v = out["volatility"]
    # 真实波幅：高低差 1.0，和前收的差 0.6、0.4，所以每根都是 1.0
    assert v["atr14"] == pytest.approx(1.0) and v["atr_pct"] == pytest.approx(round(1 / 39.9 * 100, 2))
    assert v["max_drawdown_pct"] == pytest.approx(0.0)              # 一路涨，没有回撤
    d = out["day"]
    assert d["change_pct"] == pytest.approx(round((39.9 / 39.8 - 1) * 100, 2))
    assert d["volume_ratio"] == pytest.approx(3.0) and d["limit"] is None
    assert out["range52"]["high"] == pytest.approx(40.4) and out["range52"]["high_date"] == d["date"]
    assert out["range52"]["full_year"] is True


def test_alternating_series_range_and_volatility_by_hand():
    """30 根，收盘在 100、101 之间来回跳（±1%），高低 ±1。"""
    dates = pd.bdate_range("2026-11-02", periods=30)
    closes = [100.0 if i % 2 == 0 else 101.0 for i in range(30)]
    out = trend.summarize(_frame(closes, dates, spread=1.0), 252)
    r52 = out["range52"]
    assert (r52["high"], r52["low"]) == (102.0, 99.0)
    assert r52["high_date"] == dates[1].strftime("%Y-%m-%d") and r52["low_date"] == dates[0].strftime("%Y-%m-%d")
    assert r52["position_pct"] == pytest.approx(round((101 - 99) / 3 * 100, 1))
    assert r52["from_high_pct"] == pytest.approx(round((101 / 102 - 1) * 100, 2))
    assert r52["from_low_pct"] == pytest.approx(round((101 / 99 - 1) * 100, 2))
    assert r52["bars"] == 30 and r52["full_year"] is False
    # 近 20 个对数收益：10 个 +ln1.01、10 个 −ln1.01，平均 0，样本标准差 = ln1.01 × √(20/19)
    a = math.log(1.01)
    assert out["volatility"]["d20"] == pytest.approx(round(a * math.sqrt(20 / 19) * math.sqrt(252) * 100, 2))
    assert out["volatility"]["d60"] is None and out["volatility"]["d250"] is None   # 根数不够
    assert out["volatility"]["max_drawdown_pct"] == pytest.approx(round((100 / 101 - 1) * 100, 2))
    assert out["ma"]["ma60"]["value"] is None and out["alignment"] is None           # 不到 60 根，看不出排列
    assert out["returns"]["d60"] is None and out["returns"]["ytd"] is None


def test_falling_series_is_bear_alignment():
    dates = pd.bdate_range("2026-01-02", periods=80)
    out = trend.summarize(_frame(100 - 0.5 * np.arange(80), dates), 252)
    assert out["alignment"] == "bear"
    assert out["ma"]["ma20"]["above"] is False
    assert trend.ALIGNMENT_TEXT[out["alignment"]] == "空头排列"


def test_day_change_uses_raw_close_and_limit_marks():
    dates = pd.bdate_range("2026-12-01", periods=6)
    df = _frame([10, 10, 10, 10, 10, 11], dates)
    df["raw_close"] = df["close"] / 2                               # 前复权价是原始价的 2 倍
    df["up_close"] = [False] * 5 + [True]
    d = trend.day_change(df)
    assert d["close"] == pytest.approx(5.5)                          # 显示原始收盘价
    assert d["change_pct"] == pytest.approx(10.0)                    # 涨跌幅用前复权价
    assert d["change_5d_pct"] == pytest.approx(10.0)
    assert d["limit"] == "up" and d["volume_ratio"] == pytest.approx(1.0)   # 6 根：前 5 根的均量 1000
    assert trend.day_change(df.iloc[1:])["volume_ratio"] is None      # 只有 5 根，算不出量比
    df["up_close"] = False
    df["dn_close"] = [False] * 5 + [True]
    assert trend.day_change(df)["limit"] == "down"


def test_too_short_raises():
    with pytest.raises(ValueError):
        trend.summarize(_frame([10.0], pd.bdate_range("2026-12-01", periods=1)), 252)


def test_volume_ratio_is_against_the_previous_five_bars():
    """量比和行情页、名词解释的同一个意思：分母是前 5 根的均量，不是前 20 根的。"""
    dates = pd.bdate_range("2026-11-02", periods=26)
    vol = [1000.0] * 20 + [2000.0] * 5 + [4000.0]                   # 前 5 根均量 2000；前 20 根的会是 1250
    d = trend.day_change(_frame(np.full(26, 10.0), dates, volume=vol))
    assert d["volume_ratio"] == pytest.approx(2.0)
