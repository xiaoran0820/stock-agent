"""分钟 K 线（ds.get_minute_bars）：三个市场的来源、单位、时段网格、"定下来没有"。样本是 2026-12-08 收盘后录的。"""

from __future__ import annotations

from datetime import datetime

import pytest

from stockagent.data import service as ds
from stockagent.data.http import DataError
from stockagent.markets import CN_TZ, US_TZ

from .test_market2_fakes import fake_net, sample  # noqa: F401

EVENING = datetime(2026, 12, 8, 20, 0, tzinfo=CN_TZ)


def _cn(fake_net):
    fake_net.add(lambda u, p: "mkline" in u and p["param"].startswith("sh600519,m5"), sample("tencent_mkline_600519_m5.json"))
    fake_net.add(lambda u, p: "mkline" in u and p["param"].startswith("sh000001,m60"), sample("tencent_mkline_000001_m60.json"))


def test_cn_bars_start_end_and_units(fake_net):
    _cn(fake_net)
    mb = ds.get_minute_bars("600519.SH", 5, now=EVENING)
    df = mb.df
    assert mb.source == "tencent_mkline" and not mb.approx and mb.last_final
    assert list(df.columns) == ["start", "end", "ts", "open", "high", "low", "close", "volume"]
    last = df.iloc[-1]
    assert str(last["end"]) == "2026-12-08 15:00:00" and str(last["start"]) == "2026-12-08 14:55:00"
    assert last["ts"] == int(datetime(2026, 12, 8, 15, 0, tzinfo=CN_TZ).timestamp())
    assert (df["high"] >= df[["open", "close"]].max(axis=1)).all() and (df["low"] <= df[["open", "close"]].min(axis=1)).all()
    assert df["volume"].iloc[0] % 100 == 0                               # 手换成了股
    hour = ds.get_minute_bars("000001.SH", 60, now=EVENING).df
    assert [str(t)[11:16] for t in hour["start"].tail(4)] == ["09:30", "10:30", "13:00", "14:00"]
    assert [str(t)[11:16] for t in hour["end"].tail(4)] == ["10:30", "11:30", "14:00", "15:00"]
    assert len(ds.get_minute_bars("600519.SH", 5, count=3, now=EVENING).df) == 3
    assert fake_net.hits("mkline") == 2                                 # 同一份缓存，count 不同不重复取


def test_final_only_drops_unfinished(fake_net):
    _cn(fake_net)
    at_1510 = datetime(2026, 12, 8, 15, 10, tzinfo=CN_TZ)              # 收盘那根要等到 15:35（盘后固定价格交易）
    mb = ds.get_minute_bars("600519.SH", 5, now=at_1510)
    assert mb.last_final is False and mb.dropped == 0
    mb = ds.get_minute_bars("600519.SH", 5, final_only=True, now=at_1510)
    assert mb.dropped == 1 and str(mb.df["end"].iloc[-1]) == "2026-12-08 14:55:00" and mb.last_final
    at_1456 = datetime(2026, 12, 8, 14, 56, tzinfo=CN_TZ)              # 14:55 那根刚结束 1 分钟，还没过 2 分钟的宽限
    mb = ds.get_minute_bars("600519.SH", 5, final_only=True, now=at_1456)
    assert str(mb.df["end"].iloc[-1]) == "2026-12-08 14:50:00"
    assert ds.get_minute_bars("600519.SH", 5, final_only=True, now=EVENING).dropped == 0


def test_hk_bars_from_five_day_points(fake_net):
    fake_net.add("day/query", sample("tencent_5day_hk00700.json"))
    mb = ds.get_minute_bars("00700.HK", 5, now=EVENING)
    assert mb.source == "tencent_5day" and mb.approx
    df = mb.df
    days = sample("tencent_5day_hk00700.json")["data"]["hk00700"]["data"]
    last_day = sorted(days, key=lambda d: d["date"])[-1]
    pts = [line.split() for line in last_day["data"]]
    first = df[df["end"] == datetime(2026, 12, 8, 9, 35)].iloc[0]
    in_first = [p for p in pts if "0930" <= p[0] <= "0935"]           # 09:30 的开盘点算进第一根
    assert first["open"] == float(in_first[0][1]) and first["close"] == float(in_first[-1][1])
    assert first["high"] == max(float(p[1]) for p in in_first) and first["volume"] == float(in_first[-1][2])
    last = df.iloc[-1]
    assert str(last["end"]) == "2026-12-08 16:00:00" and str(last["start"]) == "2026-12-08 15:55:00"
    total = sum(float(p[2]) for p in pts[-1:])                          # 当天累计量 = 各根之和
    assert df[df["end"].dt.date == datetime(2026, 12, 8).date()]["volume"].sum() == pytest.approx(total)
    hour = ds.get_minute_bars("00700.HK", 60, now=EVENING).df
    assert set(str(t)[11:16] for t in hour["end"]) <= {"10:30", "11:30", "12:00", "14:00", "15:00", "16:00"}
    with pytest.raises(DataError):
        ds.get_minute_bars("00700.HK", 1, now=EVENING)


def test_us_bars_from_sina(fake_net):
    fake_net.add("US_MinKService", sample("sina_us_mink_aapl_15.txt"))
    mb = ds.get_minute_bars("AAPL.US", 15, now=datetime(2026, 12, 8, 18, 0, tzinfo=US_TZ))
    df = mb.df
    assert mb.source == "sina_us_mink" and len(df) == 80 and mb.last_final
    last = df.iloc[-1]
    assert str(last["end"])[11:] == "16:00:00" and str(last["start"])[11:] == "15:45:00"
    assert last["ts"] == int(last["end"].to_pydatetime().replace(tzinfo=US_TZ).timestamp())   # 纽约时间
    with pytest.raises(ValueError):
        ds.get_minute_bars("AAPL.US", 7)


def test_bucket_grid():
    b = ds._bucket
    assert b("HK", datetime(2026, 12, 8, 12, 0), 60) == (datetime(2026, 12, 8, 11, 30), datetime(2026, 12, 8, 12, 0))
    assert b("US", datetime(2026, 12, 8, 16, 0), 60) == (datetime(2026, 12, 8, 15, 30), datetime(2026, 12, 8, 16, 0))
    assert b("CN", datetime(2026, 12, 8, 9, 30), 5) == (datetime(2026, 12, 8, 9, 30), datetime(2026, 12, 8, 9, 35))
    assert b("CN", datetime(2026, 12, 8, 13, 0), 30) == (datetime(2026, 12, 8, 13, 0), datetime(2026, 12, 8, 13, 30))
    assert b("CN", datetime(2026, 12, 8, 12, 0), 5) is None             # 午休
