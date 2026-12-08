"""图表用的 K 线（stockagent/server/chart/bars.py）：还没定下来的那根、周线月线、回放截断、不复权、除权日、分钟 K 线。
数据层换成替身，不联网。"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from stockagent.data import service as ds
from stockagent.markets import MARKET_TZ
from stockagent.server.chart import bars
from stockagent.server.chart.library import ChartError

from .conftest import make_frame

CN = MARKET_TZ["CN"]


def at(y, m, d, hh=16, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=CN)


@pytest.fixture
def history(monkeypatch):
    """2024-01-02 ~ 2024-03-29 的工作日（周三 2024-01-31 是一月最后一个交易日）。原始价 = 前复权价 ÷ 2。"""
    dates = pd.bdate_range("2024-01-02", "2024-03-29")
    n = len(dates)
    close = 10 + np.arange(n) * 0.1
    df = make_frame(close, start="2024-01-02", factor=np.full(n, 2.0))
    df["volume"] = 1000.0 + np.arange(n)
    holder = {"df": df, "events": [{"date": "2024-02-07", "ratio": 1.1, "text": "10 派 3"}], "calls": []}

    def fake_history(sym, start=None, end=None, **kw):
        holder["calls"].append(start)
        return SimpleNamespace(df=holder["df"], quality="vendor", note="前复权", events=holder["events"])

    monkeypatch.setattr(ds, "get_history", fake_history)
    monkeypatch.setattr(ds, "get_quote", lambda sym: {"name": "测试股"})
    return holder


def test_day_after_close_has_no_forming_bar(history):
    b = bars.load("sh600000", "day", count=20, now=at(2024, 3, 29, 16, 0))
    assert b.name == "测试股" and b.period == "day" and not b.forming
    assert len(b.shown) == 20 and b.shown["date"].iloc[-1] == pd.Timestamp("2024-03-29")
    assert b.adjust == "qfq" and b.shown["close"].iloc[-1] == pytest.approx(history["df"]["close"].iloc[-1])


def test_day_during_session_marks_last_bar_forming(history):
    b = bars.load("sh600000", "day", count=20, now=at(2024, 3, 29, 10, 30))
    assert b.forming and b.shown["date"].iloc[-1] == pd.Timestamp("2024-03-29")
    b = bars.load("sh600000", "day", count=20, now=at(2024, 3, 29, 15, 20))        # 收盘了，还没到 15:35
    assert b.forming
    b = bars.load("sh600000", "day", count=20, now=at(2024, 3, 29, 15, 40))
    assert not b.forming


def test_warmup_rows_come_before_shown(history):
    b = bars.load("sh600000", "day", count=20, warmup=15, now=at(2024, 3, 29))
    assert len(b.df) == 35 and b.shown_from == 15 and len(b.shown) == 20
    b = bars.load("sh600000", "day", count=50, warmup=1000, now=at(2024, 3, 29))
    assert len(b.df) == len(history["df"]) and b.shown_from == len(b.df) - 50      # 不够就有多少给多少


def test_unadjusted_uses_raw_prices(history):
    b = bars.load("sh600000", "day", count=10, adjust="none", now=at(2024, 3, 29))
    assert b.shown["close"].iloc[-1] == pytest.approx(history["df"]["close"].iloc[-1] / 2)
    assert b.adjust == "none"


def test_week_and_month(history):
    w = bars.load("sh600000", "week", count=10, now=at(2024, 3, 29, 16, 0))       # 周五收盘以后：这周走完了
    assert not w.forming and w.shown["date"].iloc[-1] == pd.Timestamp("2024-03-29")
    df = history["df"]
    last_week = df[df["date"] >= "2024-03-25"]
    assert w.shown["open"].iloc[-1] == pytest.approx(last_week["open"].iloc[0])
    assert w.shown["high"].iloc[-1] == pytest.approx(last_week["high"].max())
    assert w.shown["volume"].iloc[-1] == pytest.approx(last_week["volume"].sum())
    w = bars.load("sh600000", "week", count=10, now=at(2024, 3, 28, 16, 0))        # 周四：这周还没完
    assert w.forming
    m = bars.load("sh600000", "month", count=10, now=at(2024, 3, 29, 16, 0))       # 3 月 29 日是周五，月底
    assert len(m.shown) == 3 and not m.forming
    assert m.shown["date"].tolist() == [pd.Timestamp("2024-01-31"), pd.Timestamp("2024-02-29"),
                                        pd.Timestamp("2024-03-29")]
    m = bars.load("sh600000", "month", count=10, now=at(2024, 3, 27, 16, 0))
    assert m.forming


def test_period_forming_rules():
    f = bars.period_forming
    assert f(datetime(2024, 3, 29).date(), "week", "CN", at(2024, 3, 29, 10, 0))     # 今天还没定
    assert not f(datetime(2024, 3, 29).date(), "week", "CN", at(2024, 3, 30, 10, 0))  # 周六
    assert not f(datetime(2024, 3, 22).date(), "week", "CN", at(2024, 3, 27, 10, 0))  # 上一周
    assert f(datetime(2024, 3, 27).date(), "month", "CN", at(2024, 3, 27, 16, 0))
    assert not f(datetime(2024, 3, 29).date(), "month", "CN", at(2024, 3, 31, 10, 0))


def test_until_cuts_and_reports_next(history):
    b = bars.load("sh600000", "day", count=10, until="2024-02-07", now=at(2024, 3, 29, 10, 0))
    assert b.shown["date"].iloc[-1] == pd.Timestamp("2024-02-07") and not b.forming
    assert b.next_date == "2024-02-08" and b.total == len(history["df"])
    df = history["df"]
    assert b.left == int((df["date"] > pd.Timestamp("2024-02-07")).sum()) - 1     # 今天（3-29）那根还没定，不算
    later = bars.load("sh600000", "day", count=10, until="2024-02-08", now=at(2024, 3, 29, 10, 0))
    assert later.left == b.left - 1                                                # 往后放一根，少一根
    b = bars.load("sh600000", "day", count=10, until="2024-03-29", now=at(2024, 3, 29, 10, 0))
    assert b.shown["date"].iloc[-1] == pd.Timestamp("2024-03-28")        # 今天这根还没定，回放不用
    assert b.next_date is None
    b = bars.load("sh600000", "day", count=10, until="2024-02-10", now=at(2024, 3, 29))     # 周六 → 停在周五
    assert b.shown["date"].iloc[-1] == pd.Timestamp("2024-02-09") and b.next_date == "2024-02-12"
    w = bars.load("sh600000", "week", count=10, until="2024-02-07", now=at(2024, 3, 29))
    assert w.shown["date"].iloc[-1] == pd.Timestamp("2024-02-07")          # 截到周三的那一周
    assert w.shown["close"].iloc[-1] == pytest.approx(
        history["df"].loc[history["df"]["date"] == "2024-02-07", "close"].iloc[0])
    with pytest.raises(ChartError, match="以前没有"):
        bars.load("sh600000", "day", count=10, until="2023-06-01", now=at(2024, 3, 29))


def test_events_land_on_their_bar(history):
    d = bars.load("sh600000", "day", count=60, now=at(2024, 3, 29))
    assert d.events == [{"date": "2024-02-07", "ex_date": "2024-02-07", "text": "10 派 3"}]
    w = bars.load("sh600000", "week", count=20, now=at(2024, 3, 29))
    assert w.events[0]["date"] == "2024-02-09"                 # 那一周的最后一个交易日
    short = bars.load("sh600000", "day", count=10, now=at(2024, 3, 29))
    assert short.events == []                                   # 不在显示范围里


def test_fetch_window_covers_count_and_warmup(history):
    bars.load("sh600000", "day", count=100, warmup=50, now=at(2024, 3, 29))
    start = history["calls"][-1]
    assert (datetime(2024, 3, 29).date() - start).days >= 150 * 1.5


def test_checks(history):
    with pytest.raises(ChartError, match="周期只能是"):
        bars.load("sh600000", "year")
    with pytest.raises(ChartError, match="复权"):
        bars.load("sh600000", "day", adjust="hfq")
    with pytest.raises(ChartError, match="最多"):
        bars.load("sh600000", "day", count=5)
    with pytest.raises(ChartError, match="2024-05-06"):
        bars.load("sh600000", "day", until="昨天")


def test_minutes(monkeypatch):
    ends = pd.date_range("2024-03-29 09:35", periods=12, freq="5min")
    df = pd.DataFrame({"start": ends - pd.Timedelta(minutes=5), "end": ends, "ts": 0,
                       "open": np.arange(12) + 10.0, "high": np.arange(12) + 10.5, "low": np.arange(12) + 9.5,
                       "close": np.arange(12) + 10.2, "volume": np.full(12, 500.0)})
    got = {}

    def fake(sym, period, count=None, final_only=False, now=None):
        got["period"] = period
        return SimpleNamespace(df=df, last_final=False, approx=False, note="腾讯的分钟 K 线")

    monkeypatch.setattr(ds, "get_minute_bars", fake, raising=False)
    monkeypatch.setattr(ds, "get_quote", lambda sym: {"name": "测试股"})
    b = bars.load("sh600000", "5m", count=10, now=at(2024, 3, 29, 10, 33))
    assert got["period"] == 5 and b.forming and len(b.shown) == 10 and "不复权" in b.note
    assert bars.frame_dates(b.shown, "5m")[-1] == "2024-03-29 10:30"
    t = bars.chart_times(b.shown, "5m")
    assert t[-1] - t[-2] == 300 and t[-1] == int(pd.Timestamp("2024-03-29 10:30", tz="UTC").timestamp())
    r = bars.load("sh600000", "5m", count=10, until="2024-03-29 10:00", now=at(2024, 3, 29, 10, 33))
    assert bars.frame_dates(r.shown, "5m")[-1] == "2024-03-29 10:00" and r.next_date == "2024-03-29 10:05"
    assert not r.forming and r.left == 5                  # 10:05 ~ 10:25 五根；10:30 那根还没走完，不算
    assert bars.chart_times(b.shown, "day")[-1] == "2024-03-29"


def test_minutes_unavailable(monkeypatch):
    monkeypatch.delattr(ds, "get_minute_bars", raising=False)
    with pytest.raises(ChartError, match="分钟 K 线还没接进"):
        bars.load("sh600000", "5m")
