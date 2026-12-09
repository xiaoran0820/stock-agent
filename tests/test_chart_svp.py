"""交易时段成交量分布（SVP，照 Talyx 的 session_volume_profile.py）：分日、小 K 线归到哪一根、摊量、控制点和价值区、
没有小周期数据时怎么办、小周期的选法、前复权的日线换到同一个口径、整条取图。不联网。"""

from __future__ import annotations

from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest

from stockagent.data import crypto
from stockagent.data import service as ds
from stockagent.server.chart import bars as bars_mod
from stockagent.server.chart import library as lib
from stockagent.server.chart import series
from stockagent.server.chart.library import ChartError


def frame(ends, o, h, l, c, v):
    return pd.DataFrame({"date": pd.to_datetime(ends), "open": o, "high": h, "low": l, "close": c,
                         "volume": np.asarray(v, dtype=float)})


def a_share_5m(days=("2026-12-07", "2026-12-08")):
    """两天的 5 分钟线：每天 9:35 ~ 11:30、13:05 ~ 15:00，48 根。"""
    ends = []
    for d in days:
        t = pd.Timestamp(f"{d} 09:30")
        for k in range(24):
            ends.append(t + pd.Timedelta(minutes=5 * (k + 1)))
        t = pd.Timestamp(f"{d} 13:00")
        for k in range(24):
            ends.append(t + pd.Timedelta(minutes=5 * (k + 1)))
    n = len(ends)
    px = np.full(n, 10.0)
    return frame(ends, px, px + 0.1, px - 0.1, px, np.full(n, 100.0))


def one_minute_inside(chart: pd.DataFrame, price_of=lambda end: 10.0, vol=10.0, extra=True):
    """chart 每根 5 分钟线里的 5 根 1 分钟线（extra：另外放两根图上没有的，前一个交易日的、图开始以前的）。"""
    ends = []
    for e in chart["date"]:
        ends += [e - pd.Timedelta(minutes=4 - k) for k in range(5)]
    more = [pd.Timestamp("2026-12-04 15:00"), chart["date"].iloc[0] - pd.Timedelta(minutes=5)] if extra else []
    ends = sorted(more + ends)
    px = np.array([price_of(e) for e in ends])
    return frame(ends, px, px + 0.01, px - 0.01, px + 0.005, np.full(len(ends), vol))


def test_lower_period_follows_tradingview_with_15m_for_hourly():
    assert [lib.svp_lower(p) for p in ("1m", "5m", "15m", "30m", "60m", "day", "week", "month")] == \
        ["1m", "1m", "1m", "5m", "15m", "60m", "60m", "60m"]
    assert lib.svp_lower("5m", "30m") == "5m"          # 分钟线的图上选了不比图小的周期：用图自己的
    assert lib.svp_lower("day", "5m") == "5m"
    assert lib.svp_lower("30m", "1m") == "1m"


def test_one_profile_per_trading_day_from_intrabars():
    chart = a_share_5m()
    # 第二天 14:00 以后（14:01 ~ 15:00 结束的 60 根 1 分钟线）在 10.5 上下，其他时候在 10 上下
    hot = lambda e: 10.5 if (e.day == 8 and (e.hour, e.minute) > (14, 0)) else 10.0      # noqa: E731
    intra = one_minute_inside(chart, hot)
    out = lib.session_profiles(chart, "5m", intra, rows=10, value_area=70, lower="1m")
    assert out["kind"] == "sessions" and out["lower"] == "1m"
    s1, s2 = out["sessions"]
    assert (s1["i0"], s1["i1"], s1["day"]) == (0, 47, "2026-12-07")
    assert (s2["i0"], s2["i1"], s2["day"]) == (48, 95, "2026-12-08")
    # 第一天只有 48 × 5 根 1 分钟线（前一天的、图开始以前的那两根不算），量 = 240 × 10
    assert s1["total"] == pytest.approx(2400.0)
    assert s2["total"] == pytest.approx(2400.0)
    # 第二天：14:00 以后 12 根 5 分钟线 = 60 根 1 分钟线在 10.5，180 根在 10.0 → 控制点在下面那格
    assert s2["lo"] == pytest.approx(9.99) and s2["poc"] < 10.1
    rows = np.array(s2["up"]) + np.array(s2["down"])
    assert rows[-1] == pytest.approx(600.0) and rows.max() == pytest.approx(1800.0)
    assert sum(s2["down"]) == 0                         # 收盘都比开盘高，全是阳线量
    assert s2["a"] <= int(np.argmax(rows)) <= s2["b"]
    assert out["skipped"] == 0 and out["self_bars"] == 0


def test_missing_intrabars_fall_back_to_the_bar_on_minute_charts():
    chart = a_share_5m()
    intra = one_minute_inside(chart.iloc[60:], extra=False)   # 第二天 9:30 ~ 10:30 那 12 根没有 1 分钟线
    out = lib.session_profiles(chart, "5m", intra, rows=6, lower="1m")
    s1, s2 = out["sessions"]
    assert s1["total"] == pytest.approx(48 * 100.0)     # 第一天全按 5 分钟线自己摊
    assert s2["total"] == pytest.approx(12 * 100.0 + 36 * 50.0)
    assert out["self_bars"] == 48 + 12


def test_crypto_day_ends_at_utc_midnight():
    ends = pd.date_range("2026-12-08 23:45", periods=6, freq="5min")             # 23:45 ... 00:10
    px = np.array([100.0, 101, 102, 200, 201, 202])
    chart = frame(ends, px, px + 1, px - 1, px, np.full(6, 5.0))
    out = lib.session_profiles(chart, "5m", None, rows=4)
    a, b = out["sessions"]
    assert (a["i0"], a["i1"], a["day"]) == (0, 3, "2026-12-08")                 # 00:00 结束的那根算前一天
    assert (b["i0"], b["i1"], b["day"]) == (4, 5, "2026-12-09")


def test_daily_bars_use_hourly_intrabars_and_skip_days_without_them():
    days = pd.to_datetime(["2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08"])
    chart = frame(days, [10, 10, 10, 10.0], [11, 11, 11, 11.0], [9, 9, 9, 9.0], [10, 10, 10, 10.0], [400] * 4)
    hours = []
    for d in days[2:]:
        hours += [d + pd.Timedelta(hours=h, minutes=m) for h, m in ((10, 30), (11, 30), (14, 0), (15, 0))]
    px = np.array([9.5, 9.5, 10.5, 10.5] * 2)
    intra = frame(hours + [pd.Timestamp("2026-12-09 10:30")], np.append(px, 12), np.append(px + 0.2, 12.2),
                  np.append(px - 0.2, 11.8), np.append(px + 0.1, 12.1), [100.0] * 9)
    out = lib.session_profiles(chart, "day", intra, rows=8, lower="60m")
    assert [s["i0"] for s in out["sessions"]] == [2, 3] and out["skipped"] == 2
    assert all(s["total"] == pytest.approx(400.0) for s in out["sessions"])     # 12-09 的不在图上，不算
    with pytest.raises(ChartError, match="更小周期"):
        lib.session_profiles(chart.iloc[:2], "day", intra, lower="60m")


def test_weekly_bars_collect_their_own_week():
    weeks = pd.to_datetime(["2026-11-27", "2026-12-04"])                         # 周五
    chart = frame(weeks, [10, 10.0], [11, 11.0], [9, 9.0], [10, 10.0], [500, 500])
    ends = pd.to_datetime(["2026-11-24 15:00", "2026-11-30 10:30", "2026-12-04 15:00", "2026-12-07 10:30"])
    intra = frame(ends, [10, 10, 10, 10.0], [10.2] * 4, [9.8] * 4, [10.1] * 4, [1, 2, 3, 4])
    out = lib.session_profiles(chart, "week", intra, rows=4, lower="60m")
    assert [s["total"] for s in out["sessions"]] == [1.0, 5.0]                   # 12-07 是下一周的，不算


def test_qfq_daily_charts_scale_intrabars_by_that_days_ratio(monkeypatch):
    sym = ds.resolve("600519.SH")
    minutes = pd.DataFrame({"end": ["2026-12-04 15:00", "2026-12-07 10:30", "2026-12-08 15:00"],
                            "open": [20.0, 20, 20], "high": [21.0, 21, 21], "low": [19.0, 19, 19],
                            "close": [20.0, 20, 20], "volume": [1.0, 1, 1]})

    class MB:
        df = minutes
        last_final = True
        approx = False
        note = "测试"

    monkeypatch.setattr(ds, "get_minute_bars", lambda s, m, now=None: MB(), raising=False)
    hist = pd.DataFrame({"date": pd.to_datetime(["2026-12-04", "2026-12-07"]), "close": [9.0, 10.0],
                         "raw_close": [18.0, 20.0]})
    monkeypatch.setattr(ds, "get_history", lambda s, start=None: type("H", (), {"df": hist})())
    got = bars_mod.intrabars(sym, "60m", "qfq", now=datetime(2026, 12, 8, 16, tzinfo=timezone.utc))
    assert got["close"].tolist() == [10.0, 10.0, 20.0]       # 12-04 × 0.5、12-07 × 0.5、12-08 查不到按 1
    raw = bars_mod.intrabars(sym, "60m", "none", now=datetime(2026, 12, 8, 16, tzinfo=timezone.utc))
    assert raw["close"].tolist() == [20.0, 20.0, 20.0]
    with pytest.raises(ValueError):
        bars_mod.intrabars(sym, "day")


def test_series_draws_session_profiles_for_a_crypto_chart(monkeypatch):
    now = datetime(2026, 12, 9, 2, 0, 30, tzinfo=timezone.utc)
    now_ms = int(now.timestamp() * 1000)
    asked = []

    def klines(symbol, interval="1d", limit=300):
        asked.append((interval, limit))
        ms = {"1m": 60_000, "5m": 300_000}[interval]
        last = now_ms - now_ms % ms
        return [[last - (limit - 1 - k) * ms, 100.0 + k % 7, 101.0 + k % 7, 99.0 + k % 7, 100.5 + k % 7, 2.0,
                 last - (limit - 1 - k) * ms + ms - 1, 200.0] for k in range(limit)]

    monkeypatch.setattr(crypto, "klines", klines)
    out = series.build({"symbol": "BTCUSDT", "period": "5m", "count": 300,
                        "indicators": [{"uid": "s", "id": "vp_session", "params": {"rows": 12}}]}, now=now)
    prof = out["indicators"][0]["profile"]
    assert prof["kind"] == "sessions" and prof["lower"] == "1m" and prof["rows"] == 12
    assert [s["day"] for s in prof["sessions"]] == ["2026-12-08", "2026-12-09"]
    assert ("1m", 1000) in asked
    first, last = prof["sessions"]
    assert first["i0"] == 0 and last["i1"] == len(out["bars"]["t"]) - 1
    assert prof["self_bars"] > 0                                  # 1 分钟线只有最近 1000 根，更早的用 5 分钟线自己摊
    assert len(first["up"]) == 12 and first["a"] <= first["b"]
