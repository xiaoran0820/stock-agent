"""加密货币永续合约的三个指标（资金费率、未平仓合约量、期现基差）：按 K 线对齐、找行情模块要数的参数、没数据时
指标那一行的说法，图、导出、警报、给助手的工具都经注册表取数。

行情模块的三个工具（约定在 docs/tx-chart-notes.md 3.5，行情模块还没做）和币安 K 线全是替身，不联网。"""

from __future__ import annotations

import math
import time
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from stockagent.config import Settings
from stockagent.data import crypto
from stockagent.data import service as ds
from stockagent.data.http import DataError
from stockagent.markets import Symbol
from stockagent.server.app import create_app
from stockagent.server.chart import alerts as al
from stockagent.server.chart import bars as bars_mod
from stockagent.server.chart import derivs, series
from stockagent.server.chart import library as lib
from stockagent.server.chart.library import ChartError
from stockagent.server.chart.store import ChartStore
from stockagent.server.registry import ToolUnavailable

NOW = datetime(2026, 12, 9, 3, 30, 20, tzinfo=timezone.utc)
NOW_S = NOW.timestamp()
MINUTE_END = int(NOW_S) - int(NOW_S) % 60
MS = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "30m": 1_800_000, "1h": 3_600_000, "1d": 86_400_000}
CSRF = {"X-Requested-With": "stockagent"}
BTC = bars_mod.CryptoSymbol("BTCUSDT")
THREE = [{"uid": "f", "id": "funding_rate"}, {"uid": "o", "id": "open_interest"}, {"uid": "b", "id": "derivatives_basis"}]


@pytest.fixture(autouse=True)
def fresh_cache():
    derivs._cache.clear()
    yield
    derivs._cache.clear()


def fake_klines(monkeypatch, now_ms: int) -> None:
    def klines(symbol, interval="1d", limit=300):
        ms = MS[interval]
        last_open = now_ms - now_ms % ms
        rows = []
        for k in range(limit):
            o = last_open - (limit - 1 - k) * ms
            mid = 90_000 * (1 + 0.01 * math.sin(k / 7))
            rows.append([o, mid, mid * 1.002, mid * 0.998, mid * 1.001, 10.0, o + ms - 1, 10.0 * mid])
        return rows

    def no_stock_data(*a, **k):
        raise AssertionError("加密货币不该去取股票的数据")

    monkeypatch.setattr(crypto, "klines", klines)
    for name in ("get_history", "get_quote", "get_quotes", "search"):
        monkeypatch.setattr(ds, name, no_stock_data)


@pytest.fixture
def binance(monkeypatch):
    fake_klines(monkeypatch, int(NOW_S * 1000))


class Market:
    """行情模块那三个工具的替身：照约定的参数造数（旧的在前），记下每次调用。"""

    def __init__(self):
        self.calls = []

    def read(self, name, args):
        self.calls.append((name, dict(args)))
        end, count = args["end"], args["count"]
        if name == "market_funding_rates":
            last = end - end % (8 * 3600)
            return {"symbol": args["symbol"], "venue": "binance", "items": [
                {"ts": last - (count - 1 - k) * 8 * 3600, "rate": 0.0001 * (1 if k % 2 else -1), "mark": 9e4}
                for k in range(count)]}
        step = args["period"] * 60
        last = end - end % step
        if name == "market_open_interest":
            return {"symbol": args["symbol"], "period": args["period"], "unit": "BTC", "items": [
                {"ts": last - (count - 1 - k) * step, "oi": 80_000.0 + k} for k in range(count)]}
        if name == "market_mark_index":
            return {"symbol": args["symbol"], "period": args["period"], "items": [
                {"open_time": (last - (count - 1 - k) * step) * 1000, "mark": 90_010.0 + k, "index": 90_000.0 + k}
                for k in range(count)]}
        raise ToolUnavailable(name)


def test_funding_is_carried_from_each_settlement_to_the_next():
    ends = np.arange(1, 11) * 3600.0
    got = derivs.align_funding([{"ts": 7200, "rate": 0.0001}, {"ts": 28800, "rate": -0.0002}, {"ts": "坏的", "rate": 1}],
                               ends - 3600, ends)["rate"]
    assert math.isnan(got[0])                                       # 第一次结算以前的空着
    assert list(got[1:7]) == pytest.approx([0.01] * 6)              # 单位是 %：0.0001 → 0.01
    assert list(got[7:]) == pytest.approx([-0.02] * 3)              # 结束在 8 点那根起用新的一次


def test_open_interest_candles_open_at_the_last_close_and_fill_the_bars_between_points():
    t0 = 1_800_000_000 - 1_800_000_000 % 300
    ends = t0 + 60.0 * np.arange(1, 25)                             # 24 根 1 分钟线，5 分钟才一个点
    starts = ends - 60
    pts = [{"ts": t0, "oi": 95.0}, {"ts": t0 + 300, "oi": 100.0}, {"ts": t0 + 600, "oi": 110.0}]
    got = derivs.align_oi(pts, starts, ends, 5)
    o, h, l, c = (got[k] for k in ("open", "high", "low", "close"))
    assert list(o[:4]) == [95.0] * 4 and list(c[:4]) == [95.0] * 4               # 两个点之间照上一个点画平的
    assert (o[4], h[4], l[4], c[4]) == (95.0, 100.0, 95.0, 100.0)                 # 有点的那根：开盘接上一根的收盘
    assert (o[9], c[9]) == (100.0, 110.0)
    assert c[20] == 110.0 and math.isnan(c[21])                       # 开始时离最后一个点超过两个间隔：断了，空着
    hour = t0 + 3600.0 * np.arange(1, 3)                             # 60 分钟线、15 分钟一个点：盘中这根下一个点还没到
    forming = derivs.align_oi([{"ts": t0 + 3600, "oi": 7.0}], hour - 3600, hour, 15)
    assert forming["close"][1] == 7.0 and forming["open"][1] == 7.0
    late = derivs.align_oi(pts[1:], starts, ends, 5)
    assert all(math.isnan(v) for v in late["close"][:4]) and late["open"][4] == 100.0      # 第一个点以前的空着


def test_basis_takes_the_mark_kline_that_ends_in_each_bar():
    days = pd.DataFrame({"date": pd.to_datetime(["2026-12-07", "2026-12-08", "2026-12-09"])})
    starts, ends = derivs.bar_bounds(days, "day")
    items = [{"open_time": int(s) * 1000, "mark": m, "index": x}
             for s, m, x in zip(starts, (101.0, 99.0, 50.0), (100.0, 100.0, 0.0))]
    got = derivs.align_basis(items, starts, ends, 1440)
    assert got["basis"][0] == pytest.approx(1.0) and got["basis"][1] == pytest.approx(-1.0)
    assert math.isnan(got["basis"][2]) and got["mark"][2] == 50.0                 # 指数价是 0：基差空着，标记价照给
    weeks = pd.DataFrame({"date": pd.to_datetime(["2026-12-06", "2026-12-13"])})  # 周线记在这一段最后一天
    ws, we = derivs.bar_bounds(weeks, "week")
    daily = [{"open_time": int(we[0] + 86400 * k) * 1000, "mark": 100.0 + k, "index": 100.0} for k in range(7)]
    wk = derivs.align_basis(daily, ws, we, 1440)
    assert math.isnan(wk["mark"][0]) and wk["mark"][1] == 106.0                   # 一根里有几根日线：取最后一根


def test_no_bar_uses_numbers_from_after_it_ends():
    """回放时截断：每根只用结束时刻以前的数，往后多给的点不改变前面那些根。"""
    t0 = 1_800_000_000 - 1_800_000_000 % 3600
    ends = t0 + 3600.0 * np.arange(1, 21)
    starts = ends - 3600
    ts = t0 + 900.0 * np.arange(0, 81)                              # 每 15 分钟一个点

    def run(when):
        f = derivs.align_funding([{"ts": t, "rate": math.sin(t)} for t in when], starts, ends)["rate"]
        oi = derivs.align_oi([{"ts": t, "oi": 100 + math.sin(t)} for t in when], starts, ends, 15)
        b = derivs.align_basis([{"open_time": (t - 900) * 1000, "mark": 101 + math.sin(t), "index": 100.0}
                                for t in when], starts, ends, 15)["basis"]
        return f, oi["open"], oi["high"], oi["low"], oi["close"], b

    for full, part in zip(run(ts), run(ts[ts <= ends[9]])):
        np.testing.assert_allclose(part[:10], full[:10], equal_nan=True)


def test_requests_ask_for_enough_points_within_the_limits():
    ends = (int(NOW_S) // 60 + 1) * 60 + 60.0 * np.arange(-599, 1)               # 600 根 1 分钟线，最后一根还没走完
    starts = ends - 60

    def req(kind, period="1m", s=starts, e=ends):
        return derivs.request(kind, "BTCUSDT", period, s, e, NOW_S)

    assert req("funding") == {"symbol": "BTCUSDT", "count": 12, "end": MINUTE_END}          # 截到现在、取整到分钟
    assert req("oi") == {"symbol": "BTCUSDT", "period": 5, "count": 121, "end": MINUTE_END}
    assert req("basis") == {"symbol": "BTCUSDT", "period": 1, "count": 601, "end": MINUTE_END}
    days = pd.DataFrame({"date": pd.date_range("2024-03-15", periods=1000)})
    ds_, de = derivs.bar_bounds(days, "day")
    assert (req("funding", "day", ds_, de)["count"], req("oi", "day", ds_, de)["count"],
            req("basis", "day", ds_, de)["count"]) == (1000, 500, 1001)                    # 不超过约定的上限
    assert req("oi", "day", ds_, de)["period"] == 240
    assert req("basis", "1m", starts[:100], ends[:100])["end"] == int(ends[99])            # 回放停在以前：截到那根


def test_the_indicator_row_says_why_when_there_is_nothing_to_draw():
    df = pd.DataFrame({"date": pd.date_range("2026-12-01", periods=5), "open": 1.0, "high": 1.0, "low": 1.0,
                       "close": 1.0, "volume": 1.0})
    with pytest.raises(ChartError, match="只有加密货币"):
        lib.compute("funding_rate", {}, df, {"period": "day"})
    assert derivs.loader(Symbol("600519", "SH"), "day", Market().read) is None

    def ctx(read):
        return {"period": "day", "derivs": derivs.loader(BTC, "day", read, NOW)}

    def raising(exc):
        def read(name, args):
            raise exc
        return read

    with pytest.raises(ChartError, match="行情模块没给资金费率的数据（它多半没起来，「看板」页上会写原因）"):
        lib.compute("funding_rate", {}, df, ctx(raising(ToolUnavailable("没有这个工具"))))
    with pytest.raises(ChartError, match="未平仓合约量没取到：合约接口连不上"):
        lib.compute("open_interest", {}, df, ctx(raising(DataError("合约接口连不上"))))
    with pytest.raises(ChartError, match=r"行情模块出错（KeyError）"):
        lib.compute("derivatives_basis", {}, df, ctx(raising(KeyError("items"))))
    with pytest.raises(ChartError, match="格式不对"):
        lib.compute("funding_rate", {}, df, ctx(lambda name, args: {"items": "不是列表"}))
    with pytest.raises(ChartError, match="资金费率没取到：币安合约没有 XYZUSDT 的资金费率：多半是没有这个永续合约"):
        lib.compute("funding_rate", {}, df, ctx(raising(DataError("币安合约没有 XYZUSDT 的资金费率：多半是没有这个永续合约"))))
    with pytest.raises(ChartError, match="未平仓合约量一条都没有：要的时间早于最近 30 天，币安不给。"):     # 回空列表加说明
        lib.compute("open_interest", {}, df, ctx(lambda name, args: {"items": [], "notes": [
            "数据来自币安合约的公开行情。", "要的时间早于最近 30 天，币安不给。"]}))
    with pytest.raises(ChartError, match="行情模块没给"):                           # 这条路没接上注册表也这么说
        lib.compute("funding_rate", {}, df, {"period": "day", "derivs": derivs.loader(BTC, "day", None, NOW)})


def test_the_chart_draws_all_three_from_the_market_tools(binance):
    m = Market()
    read = m.read
    req = {"symbol": "BTCUSDT", "period": "60m", "count": 48, "indicators": THREE}
    out = series.build(req, None, NOW, None, read)
    res = {r["uid"]: r for r in out["indicators"]}
    assert not any(r.get("error") for r in res.values()), res
    args = dict(m.calls)
    assert sorted(args) == ["market_funding_rates", "market_mark_index", "market_open_interest"]
    assert all(a["symbol"] == "BTCUSDT" and a["end"] == MINUTE_END for a in args.values())
    assert args["market_open_interest"]["period"] == 60 and args["market_mark_index"]["period"] == 60

    def vals(uid, key):
        return next(o["values"] for o in res[uid]["outputs"] if o["key"] == key)

    def items(name):
        return Market().read(name, args[name])["items"]

    # 最后一根是盘中这根（03:00~04:00）：资金费率用 00:00 那次结算；OI 一小时一个点，04:00 的还没到，照 03:00 的画平的
    assert vals("f", "rate")[-1] == pytest.approx(items("market_funding_rates")[-1]["rate"] * 100)
    oi = items("market_open_interest")
    assert vals("o", "oi")[-1] == vals("o", "oi_open")[-1] == oi[-1]["oi"]
    assert vals("o", "oi_open")[-2] == oi[-2]["oi"] and vals("o", "oi")[-2] == oi[-1]["oi"]      # 上一根：02:00 开、03:00 收
    mk = items("market_mark_index")[-1]
    assert vals("b", "basis")[-1] == pytest.approx(100 * (mk["mark"] - mk["index"]) / mk["index"], abs=1e-6)  # 留 6 位小数
    assert vals("b", "mark")[-1] == mk["mark"]
    styles = {o["key"]: o["style"] for r in res.values() for o in r["outputs"]}
    assert styles["oi"] == "candle" and styles["mark"] == styles["index"] == "value" and styles["rate"] == "hist"
    n = len(m.calls)
    series.build(req, None, NOW, None, read)
    assert len(m.calls) == n                                        # 同一分钟里再画一次：60 秒内不再去取


def test_alerts_and_scans_read_the_same_numbers(binance, tmp_path):
    m = Market()
    feed = al.Feed(derivs=m.read)
    fr = feed.frame(BTC, "60m", "qfq", None, NOW, live=False)
    o = al.check_operand({"kind": "indicator", "id": "funding_rate"}, "左边")
    assert o["output"] == "rate" and np.isfinite(al.operand_series(o, fr)[-1])
    alert = al.check_alert({"symbol": "BTCUSDT", "period": "60m", "frequency": "every", "conditions": [
        {"left": {"kind": "indicator", "id": "derivatives_basis", "output": "basis"}, "op": "greater",
         "right": {"kind": "value", "value": 0}}]})
    store = ChartStore(tmp_path / "chart.db")
    store.add_alert(alert)
    fired = al.AlertEngine(store, lambda *a: None, feed=al.Feed(derivs=Market().read)).check(NOW)
    assert len(fired) == 1                                          # 替身的标记价比指数价高 10：基差是正的
    store.close()


def test_routes_and_the_assistant_tool_go_through_the_registry(monkeypatch, tmp_path):
    fake_klines(monkeypatch, int(time.time() * 1000))
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path / "data", agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=False)
    with TestClient(create_app(settings), base_url="http://localhost:8000", client=("127.0.0.1", 50000),
                    headers=CSRF) as c:
        reg = c.app.state.modules
        real = reg.tools
        monkeypatch.setattr(reg, "tools", lambda: [t for t in real() if t["name"] not in derivs.TOOLS.values()])
        body = {"symbol": "BTCUSDT", "period": "60m", "count": 30, "indicators": THREE}
        r = c.post("/api/chart/series", json=body)
        assert r.status_code == 200
        errors = [x.get("error") or "" for x in r.json()["indicators"]]
        assert all("行情模块没给" in e for e in errors), errors              # 行情模块没登记：说明写在指标那一行，图照常
        m = Market()
        fakes = [{"name": n, "effects": ["read"], "handler": (lambda a, n=n: m.read(n, a))} for n in derivs.TOOLS.values()]
        monkeypatch.setattr(reg, "tools", lambda: [t for t in real() if t["name"] not in derivs.TOOLS.values()] + fakes)
        r = c.post("/api/chart/series", json=body).json()
        assert not any(x.get("error") for x in r["indicators"]) and len(m.calls) == 3
        csv = c.post("/api/chart/export?format=csv", json=body)
        assert csv.status_code == 200 and "资金费率_资金费率" in csv.text.splitlines()[0]
        tool = next(t for t in reg.tools() if t["name"] == "chart_read_indicators")
        got = tool["handler"]({"symbol": "BTCUSDT", "period": "60m", "rows": 5,
                               "indicators": [{"id": "open_interest"}]})
        assert "error" not in got["indicators"][0] and len(got["indicators"][0]["lines"]["OI"]) == 5
