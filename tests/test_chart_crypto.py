"""图表认加密货币交易对（BTCUSDT）：代码识别、币安 K 线按 UTC 划分、还没走完的那根、回放、订单流按 UTC 对齐、警报、盘口梯。

币安的接口全换成替身（data/crypto.py 的 klines、depth），不联网。"""

from __future__ import annotations

import math
from datetime import datetime, timezone

import pytest

from stockagent.data import crypto
from stockagent.data import service as ds
from stockagent.server.chart import alerts as al
from stockagent.server.chart import bars as bars_mod
from stockagent.server.chart import extras, series
from stockagent.server.chart import orderflow as of
from stockagent.server.chart.library import ChartError
from stockagent.server.chart.store import ChartStore

NOW = datetime(2026, 12, 9, 3, 30, 20, tzinfo=timezone.utc)
MS = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "30m": 1_800_000, "1h": 3_600_000, "1d": 86_400_000}
PRICE = {"BTCUSDT": 90_000.0, "XRPUSDT": 2.3}


@pytest.fixture
def binance(monkeypatch):
    calls = []
    now_ms = int(NOW.timestamp() * 1000)

    def klines(symbol, interval="1d", limit=300):
        calls.append((symbol, interval, limit))
        ms = MS[interval]
        last_open = now_ms - now_ms % ms
        base = PRICE[symbol]
        rows = []
        for k in range(limit):
            o = last_open - (limit - 1 - k) * ms
            mid = base * (1 + 0.01 * math.sin(k / 7) + 0.0005 * k)
            rows.append([o, mid, mid * 1.002, mid * 0.998, mid * 1.001, 10.0 + k % 5, o + ms - 1, (10.0 + k % 5) * mid])
        return rows

    def depth(symbol, limit=20):
        calls.append((symbol, "depth", limit))
        p = PRICE[symbol]
        return {"bids": [[p - i, 1.0 + i] for i in range(limit)], "asks": [[p + 1 + i, 2.0 + i] for i in range(limit)]}

    def no_stock_data(*a, **k):
        raise AssertionError("加密货币不该去取股票的数据")

    monkeypatch.setattr(crypto, "klines", klines)
    monkeypatch.setattr(crypto, "depth", depth)
    monkeypatch.setattr(ds, "get_history", no_stock_data)
    monkeypatch.setattr(ds, "get_quote", no_stock_data)
    monkeypatch.setattr(ds, "search", no_stock_data)
    return calls


def test_pairs_are_recognised_without_the_stock_search():
    assert bars_mod.resolve("btcusdt") == bars_mod.CryptoSymbol("BTCUSDT")
    sym = bars_mod.resolve("ETHUSDT")
    assert (sym.market, sym.canonical, sym.kind, sym.base) == ("CRYPTO", "ETHUSDT", "crypto", "ETH")
    for bad in ("USDCUSDT", "BTCUPUSDT", "BTCBUSD", "USDT", "600519.SH"):
        assert bars_mod.crypto_symbol(bad) is None                 # 稳定币、杠杆代币、不是对 USDT 的、股票
    assert bars_mod.tz_of("CRYPTO") is timezone.utc


def test_daily_bars_are_utc_days_and_the_last_one_is_forming(binance):
    b = bars_mod.load("BTCUSDT", "day", count=50, warmup=20, now=NOW)
    assert binance[-1] == ("BTCUSDT", "1d", 71)
    assert b.name == "BTC/USDT" and b.adjust == "none" and b.note == bars_mod.CRYPTO_NOTE
    assert b.df["date"].iloc[-1] == datetime(2026, 12, 9) and b.forming          # 12-09（UTC）这根还没走完
    assert len(b.shown) == 50 and b.shown_from == 20
    assert b.df["date"].diff().dropna().dt.days.eq(1).all()                      # 天天有，周末也有
    later = bars_mod.load("BTCUSDT", "day", count=50, now=datetime(2026, 12, 10, 0, 0, 5, tzinfo=timezone.utc))
    assert later.df["date"].iloc[-1] == datetime(2026, 12, 9) and not later.forming   # 过了 UTC 0 点，这根走完了


def test_minute_bars_carry_their_end_time_like_a_share_minutes(binance):
    b = bars_mod.load("BTCUSDT", "5m", count=30, now=NOW)
    assert binance[-1] == ("BTCUSDT", "5m", 31)                                # 多要一根：回放时丢掉没走完的那根还够
    assert b.df["date"].iloc[-1] == datetime(2026, 12, 9, 3, 35) and b.forming   # 03:30~03:35 这根，记 03:35
    assert bars_mod.frame_dates(b.df, "5m")[-1] == "2026-12-09 03:35"
    h1 = bars_mod.load("BTCUSDT", "60m", count=24, now=NOW)
    assert binance[-1][1] == "1h" and h1.df["date"].iloc[-1] == datetime(2026, 12, 9, 4, 0)


def test_weeks_and_months_come_from_daily_bars(binance):
    w = bars_mod.load("BTCUSDT", "week", count=20, now=NOW)
    assert binance[-1] == ("BTCUSDT", "1d", min(1000, 20 * 7 + 7))
    assert w.forming and w.df["date"].iloc[-1] == datetime(2026, 12, 9)          # 这一周还没完（周三）
    assert bars_mod.period_forming(datetime(2026, 12, 7).date(), "week", "CRYPTO", NOW)
    assert not bars_mod.period_forming(datetime(2026, 11, 30).date(), "week", "CRYPTO", NOW)
    m = bars_mod.load("BTCUSDT", "month", count=12, now=NOW)
    assert m.forming and len(m.df) <= 12


def test_replay_uses_finished_bars_only(binance):
    b = bars_mod.load("BTCUSDT", "day", count=30, until="2026-12-01", now=NOW)
    assert b.df["date"].iloc[-1] == datetime(2026, 12, 1) and not b.forming
    assert b.next_date == "2026-12-02" and b.left == 7                           # 12-02 ~ 12-08，12-09 还没走完不算
    today = bars_mod.load("BTCUSDT", "day", count=30, until="2026-12-09", now=NOW)
    assert today.df["date"].iloc[-1] == datetime(2026, 12, 8) and today.left == 0
    m = bars_mod.load("BTCUSDT", "5m", count=20, until="2026-12-09 03:00", now=NOW)
    assert m.df["date"].iloc[-1] == datetime(2026, 12, 9, 3, 0) and m.next_date == "2026-12-09 03:05" and m.left == 6
    with pytest.raises(ChartError, match="1000"):
        bars_mod.load("BTCUSDT", "day", count=30, until="2020-01-01", now=NOW)


def test_series_reports_the_pair_with_a_tick_that_fits_its_price(binance):
    out = series.build({"symbol": "BTCUSDT", "period": "day", "count": 60,
                        "indicators": [{"uid": "m", "id": "ma", "params": {"n1": 5}}]}, now=NOW)
    assert (out["symbol"], out["market"], out["kind"], out["name"]) == ("BTCUSDT", "CRYPTO", "crypto", "BTC/USDT")
    assert out["tick"] == 0.01 and out["forming"] is True
    assert len(out["indicators"][0]["outputs"][0]["values"]) == 60
    cheap = series.build({"symbol": "XRPUSDT", "period": "day", "count": 30}, now=NOW)
    assert cheap["tick"] == pytest.approx(1e-4)                                  # 5 位有效数字，同币安 XRP 的价位


def recorded_crypto(period: int, rows: list[dict]) -> dict:
    return {"symbol": "BTCUSDT", "market": "CRYPTO", "period": period, "unit": "BTC", "timezone": "UTC",
            "step": 1.0, "min_step": 1.0, "source": "币安归集成交", "recording": "running", "bars": rows}


def test_recorded_orderflow_is_keyed_in_utc():
    day_open = int(datetime(2026, 12, 8, tzinfo=timezone.utc).timestamp() * 1000)
    got = of.from_market(recorded_crypto(1440, [{"open_time": day_open, "ts": day_open // 1000 + 86400,
                                                 "end": "2026-12-09 00:00", "buy": 5.0, "sell": 3.0, "neutral": 0,
                                                 "coverage": "full", "levels": [[90000, 2.0, 1.0, 0]]}]),
                         bars_mod.resolve("BTCUSDT"), "day")
    assert list(got["bars"]) == ["2026-12-08"]                                   # 开始那天，不是结束的 12-09
    assert got["side_kind"] == "aggressor" and got["note"] == of.RECORDED_NOTE_CRYPTO and got["recording"] == "running"
    end = int(datetime(2026, 12, 9, 3, 5, tzinfo=timezone.utc).timestamp())
    got = of.from_market(recorded_crypto(5, [{"open_time": (end - 300) * 1000, "ts": end, "buy": 1.0, "sell": 2.0}]),
                         bars_mod.resolve("BTCUSDT"), "5m")
    assert list(got["bars"]) == ["2026-12-09 03:05"]                             # 结束的时刻，和图表的分钟线一样
    assert of.from_market(recorded_crypto(5, []), bars_mod.resolve("ETHUSDT"), "5m") is None   # 别的交易对的不用
    assert of.footprint_support(bars_mod.resolve("BTCUSDT"), "5m") is None
    assert of.heatmap_support(bars_mod.resolve("BTCUSDT")) is None


def test_crypto_alerts_use_binance_bars_not_stock_quotes(binance, tmp_path, monkeypatch):
    monkeypatch.setattr(ds, "get_quotes", lambda syms: (_ for _ in ()).throw(AssertionError(f"不该取股票行情：{syms}")))
    alert = al.check_alert({"symbol": "btcusdt", "period": "day", "frequency": "every",
                            "conditions": [{"left": {"kind": "price"}, "op": "greater",
                                            "right": {"kind": "value", "value": 1000}}]})
    assert alert["symbol"] == "BTCUSDT" and alert["market"] == "CRYPTO"
    fp = al.check_alert({"symbol": "BTCUSDT", "period": "5m", "conditions": [
        {"left": {"kind": "footprint", "side": "buy"}, "op": "greater", "right": {"kind": "value", "value": 0}}]},
        trades_ok=True)
    assert fp["market"] == "CRYPTO"                                              # 足迹图的条件加密货币也能用
    store = ChartStore(tmp_path / "chart.db")
    store.add_alert(alert)
    engine = al.AlertEngine(store, lambda *a: None, feed=al.Feed())
    fired = engine.check(NOW)
    assert len(fired) == 1 and fired[0]["symbol"] == "BTCUSDT"
    assert ("BTCUSDT", "1d", 1000) in binance                                   # 币安 K 线的最后一根就是盘中这根
    store.close()


def test_crypto_order_book_comes_from_binance_depth(binance):
    out = extras.orderbook("BTCUSDT")
    assert out["levels"] == extras.CRYPTO_DEPTH and len(out["bids"]) == extras.CRYPTO_DEPTH
    assert out["bids"][0] == {"price": 90000.0, "volume": 1.0} and out["asks"][0]["price"] == 90001.0
    assert "BTC" in out["note"] and ("BTCUSDT", "depth", extras.CRYPTO_DEPTH) in binance
    assert extras.minute_distribution("BTCUSDT")["rows"] == []


def test_heatmap_for_crypto_points_at_the_market_module():
    """加密货币的盘口快照行情模块在录，页面直接去取（pane.js 的 loadBooks）；走到图表后端说明页面取不到：说清楚，能看示例。"""
    import pandas as pd
    sym = bars_mod.resolve("BTCUSDT")
    df = pd.DataFrame({"date": pd.date_range("2026-12-09 03:01", periods=5, freq="min"), "open": 9e4, "high": 9.01e4,
                       "low": 8.99e4, "close": 9e4, "volume": 1.0})
    got = of.heatmap(sym, "1m", df, False)
    assert not got["available"] and got["can_sample"] and "行情模块" in got["reason"]
    smp = of.heatmap(sym, "1m", df, True)
    assert smp["sample"] and len(smp["snapshots"]) == 5
