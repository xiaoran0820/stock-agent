"""价格行为的特征（server/features/kline.py）：不看未来、摆动点、单根形态；最小价位；周线月线只用过完的。不联网。"""

from __future__ import annotations

from datetime import datetime

import numpy as np
import pandas as pd
import pytest

from .pa_helpers import bars_for, frame
from stockagent.markets import MARKET_TZ, parse_symbol
from stockagent.server.features import kline as fk
from stockagent.server.features.kline import KlineFeatures, snapshot_dict
from stockagent.server.pa import pipeline as pl
from stockagent.server.pa.plan import fmt, tick_size


def _view(feats: KlineFeatures, t: int) -> dict:
    s = feats.snapshot(t)
    return pl.plain({"nums": snapshot_dict(s), "answers": s.answers(), "levels": [lv.to_dict() for lv in s.levels],
                     "cycle": s.cycle_position, "confidence": s.confidence, "agreement": s.agreement,
                     "bar": vars(s.bar), "swings": [s.swing_highs, s.swing_lows]})


def _mangle_after(df: pd.DataFrame, t: int, seed: int = 99) -> pd.DataFrame:
    """把第 t 根以后整段换成完全不同的行情（价格、量都换）。"""
    out = df.copy()
    rng = np.random.default_rng(seed)
    k = len(out) - t - 1
    scale = rng.uniform(0.3, 3.0, size=k)
    for col in ("open", "high", "low", "close"):
        out.loc[t + 1:, col] = out.loc[t + 1:, col].to_numpy() * scale
    out.loc[t + 1:, "high"] = out.loc[t + 1:, ["open", "high", "low", "close"]].max(axis=1) * 1.05
    out.loc[t + 1:, "low"] = out.loc[t + 1:, ["open", "high", "low", "close"]].min(axis=1) * 0.95
    out.loc[t + 1:, "volume"] = rng.integers(1, 10_000_000, size=k).astype(float)
    return out


@pytest.mark.parametrize("seed", [3, 7])
def test_snapshot_never_looks_ahead(seed):
    """第 t 根的特征：用整段算、只用到第 t 根算、把第 t 根以后整段改掉再算，三者一模一样。"""
    df = frame(seed, n=700)
    full = KlineFeatures(df)
    for t in (80, 251, 400, 555, 690):
        cut = KlineFeatures(df.iloc[:t + 1])
        changed = KlineFeatures(_mangle_after(df, t))
        assert _view(full, t) == _view(cut, t) == _view(changed, t), t


def test_swings_need_three_bars_on_the_right():
    """摆动高点要等右边 3 根收完才算确认。"""
    c = [10, 11, 12, 13, 20, 13, 12, 11, 10, 9, 8]
    df = pd.DataFrame({"date": pd.bdate_range("2024-01-01", periods=len(c)), "open": c, "high": [x + 0.5 for x in c],
                       "low": [x - 0.5 for x in c], "close": c, "volume": [1000.0] * len(c)})
    f = KlineFeatures(df)
    assert f.swing_high_idx == [4]
    assert f.confirmed(6, highs=True, count=2) == []          # 第 4 根右边只走了 2 根
    assert f.confirmed(7, highs=True, count=2) == [4]


def test_bar_shapes():
    rows = [
        (10.0, 10.9, 9.9, 10.8),   # 大阳线：实体占九成、收在最高附近
        (10.0, 10.05, 8.8, 9.95),  # 锤头线：长下影
        (10.1, 10.3, 9.9, 10.11),  # 十字星（比前一根高出一点、没包住它）
    ]
    base = [(10.0, 10.2, 9.8, 10.0)] * 25
    for o, h, lo, c in rows:
        data = base + [(o, h, lo, c)]
        df = pd.DataFrame(data, columns=["open", "high", "low", "close"])
        df.insert(0, "date", pd.bdate_range("2024-01-01", periods=len(df)))
        df["volume"] = 1000.0
        shape = KlineFeatures(df).bar_shape(len(df) - 1)
        if c == 10.8:
            assert shape.quality == "strong" and shape.bias == "bull"
        elif c == 9.95:
            assert shape.pattern == "锤头线" and shape.bias == "bull"
        else:
            assert shape.pattern == "十字星" and shape.bias == "neutral"


def test_levels_are_named_and_sorted_by_distance():
    df = frame(7, n=600)
    s = KlineFeatures(df).snapshot(599)
    assert s.levels, "至少要有均线、整数关口"
    dist = [abs(lv.distance_atr) for lv in s.levels]
    assert dist == sorted(dist)
    for lv in s.levels:
        assert lv.role in ("support", "resistance") and lv.label
        assert (lv.role == "support") == (lv.price <= s.close)
    assert any("均线" in lv.label for lv in s.levels)


def test_confidence_is_on_the_documented_grid():
    df = frame(5, n=500)
    f = KlineFeatures(df)
    grid = {round(0.1 + 0.8 * k / 5, 4) for k in range(6)}
    for t in range(100, 500, 7):
        assert round(f.snapshot(t).confidence, 4) in grid


# ------------------------------------------------------------- 最小价位 ----

def _df(prices: list[float]) -> pd.DataFrame:
    df = pd.DataFrame({"date": pd.bdate_range("2024-01-01", periods=len(prices)), "close": prices})
    for k in ("open", "high", "low"):
        df[k] = df["close"]
    for k in ("open", "high", "low", "close"):
        df["raw_" + k] = df[k]
    return df


def test_tick_sizes():
    assert tick_size(parse_symbol("600519"), _df([1500.0] * 30)) == 0.01
    assert tick_size(parse_symbol("510300"), _df([4.123] * 30)) == 0.001
    assert tick_size(parse_symbol("AAPL"), _df([190.12] * 30)) == 0.01
    assert tick_size(parse_symbol("SNDL"), _df([0.8123] * 30)) == 0.0001
    # 港股：旧价位表（20~100 元是 0.05），但实际价格都能被 0.05 整除才用 0.05
    assert tick_size(parse_symbol("00700"), _df([380.2, 381.4, 379.8] * 10)) == 0.2
    assert tick_size(parse_symbol("00005"), _df([65.05, 65.10, 64.95] * 10)) == 0.05
    assert fmt(12.3456, 0.01) == "12.35" and fmt(0.81234, 0.0001) == "0.8123"


# ---------------------------------------------------------- 周线、月线 ----

def _daily(start: str, end: str) -> pd.DataFrame:
    d = frame(1, n=len(pd.bdate_range(start, end)), start=pd.Timestamp(start).date())
    return d


def test_unfinished_week_is_dropped():
    df = _daily("2026-10-05", "2026-11-25")             # 最后一天是周三
    wed_evening = datetime(2026, 11, 25, 20, 0, tzinfo=MARKET_TZ["CN"])
    out, dropped = pl.finalize_period(df, "1w", "CN", wed_evening)
    assert dropped and pd.Timestamp(out["date"].iloc[-1]).date().isoformat() == "2026-11-20"

    df = _daily("2026-10-05", "2026-11-27")             # 周五
    fri_before = datetime(2026, 11, 27, 15, 10, tzinfo=MARKET_TZ["CN"])
    fri_after = datetime(2026, 11, 27, 15, 40, tzinfo=MARKET_TZ["CN"])
    assert pl.finalize_period(df, "1w", "CN", fri_before)[1] is True
    out, dropped = pl.finalize_period(df, "1w", "CN", fri_after)
    assert not dropped and pd.Timestamp(out["date"].iloc[-1]).date().isoformat() == "2026-11-27"


def test_unfinished_month_is_dropped():
    df = _daily("2026-06-01", "2026-11-18")
    mid = datetime(2026, 11, 18, 20, 0, tzinfo=MARKET_TZ["US"])
    out, dropped = pl.finalize_period(df, "1M", "US", mid)
    assert dropped and pd.Timestamp(out["date"].iloc[-1]).month == 10

    df = _daily("2026-06-01", "2026-11-30")             # 11 月最后一个工作日
    after = datetime(2026, 11, 30, 16, 30, tzinfo=MARKET_TZ["US"])
    out, dropped = pl.finalize_period(df, "1M", "US", after)
    assert not dropped and pd.Timestamp(out["date"].iloc[-1]).month == 11


def test_weekly_bars_feed_the_analysis():
    df = frame(2, n=1900)
    bars = bars_for(df, "00700.HK", timeframe="1w")
    r = pl.analyze("00700.HK", timeframe="1w", bars=bars, save=False)
    assert r["timeframe"] == "1w" and r["notes"][0].endswith("周 K")
    assert any("周均线" in lv["label"] for lv in r["levels"])
    assert len(bars.df) < len(df) / 4


def test_timeframe_and_risk_validation():
    assert pl.normalize_timeframe("week") == "1w" and pl.normalize_timeframe("1M") == "1M"
    assert [pl.normalize_timeframe(x) for x in ("5m", "15min", "m30", "1h", "60M")] == ["5m", "15m", "30m", "60m", "60m"]
    for bad in ("1m", "2h", "tick"):                                  # 1 分钟线不做
        with pytest.raises(pl.PaError):
            pl.normalize_timeframe(bad)
    assert pl.normalize_risk(None) == 1.0
    for bad in (0, 9, "x", float("nan")):
        with pytest.raises(pl.PaError):
            pl.normalize_risk(bad)


def test_thresholds_in_meta_match_code():
    from stockagent.server.pa import texts
    th = texts.meta(False)["thresholds"]
    assert th["swing_k"] == fk.SWING_K and th["range_bars"] == fk.RANGE_BARS and th["near_atr"] == fk.NEAR_ATR
