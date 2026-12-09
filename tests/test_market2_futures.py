"""永续合约的三样（data/futures.py）和行情模块登记给图表的三个只读工具。替身是 2026-12-09 从 fapi.binance.com 录的。

参数和返回照图表会话定的约定（docs/tx-chart-notes.md 3.5）：参数不对抛 ValueError，取不到抛 DataError。
"""

from __future__ import annotations

import pytest

from stockagent.data import futures
from stockagent.data.http import DataError
from stockagent.server.market import api as market_api
from stockagent.server.market import sources as sources_mod

from .test_market2_api import client  # noqa: F401
from .test_market2_fakes import fake_net, no_recommending, sample  # noqa: F401

NOW = 1_796_781_377          # 2026-12-09 01:56 UTC，录样例的时候；样例里最后一根标记价 K 线到 01:59:59.999 才走完


@pytest.fixture(autouse=True)
def _clear(monkeypatch):
    monkeypatch.setattr(futures, "_now", lambda: NOW)
    market_api._derivs_cache.clear()
    yield
    market_api._derivs_cache.clear()


def _routes(fake_net):
    fake_net.add("/fapi/v1/fundingRate", sample("fapi_funding.json"))
    fake_net.add("/futures/data/openInterestHist", sample("fapi_open_interest.json"))
    fake_net.add("/fapi/v1/markPriceKlines", sample("fapi_mark_klines.json"))
    fake_net.add("/fapi/v1/indexPriceKlines", sample("fapi_index_klines.json"))


def test_funding_rates(fake_net):
    _routes(fake_net)
    got = futures.funding_rates("btcusdt", 3)
    assert got["symbol"] == "BTCUSDT" and got["source"] == "binance_futures" and len(got["items"]) == 3
    first = sample("fapi_funding.json")[-3]
    assert got["items"][0] == {"ts": first["fundingTime"] // 1000, "rate": float(first["fundingRate"]),
                               "mark": float(first["markPrice"])}
    assert [i["ts"] for i in got["items"]] == sorted(i["ts"] for i in got["items"])
    url, params = fake_net.calls[-1]
    assert params["symbol"] == "BTCUSDT" and params["limit"] == 3 and "endTime" not in params
    futures.funding_rates("BTCUSDT", 10, end=1_796_700_000)
    assert fake_net.calls[-1][1]["endTime"] == 1_796_700_000 * 1000 + 999          # 秒换成毫秒，含这一秒
    futures.funding_rates("BTCUSDT", 10, end=NOW + 3600)
    assert fake_net.calls[-1][1]["endTime"] == NOW * 1000 + 999                     # 不晚于现在
    no_recommending(str(got))


def test_open_interest_and_mark_index(fake_net, monkeypatch):
    _routes(fake_net)
    oi = futures.open_interest("BTCUSDT", 5, 6)
    assert fake_net.calls[-1][1]["period"] == "5m" and oi["unit"] == "BTC" and oi["period"] == 5
    assert oi["items"][0]["oi"] == float(sample("fapi_open_interest.json")[0]["sumOpenInterest"])
    assert oi["items"][0]["value"] > oi["items"][0]["oi"]
    futures.open_interest("BTCUSDT", 1440, 2)
    assert fake_net.calls[-1][1]["period"] == "1d"
    before = len(fake_net.calls)
    old = futures.open_interest("BTCUSDT", 60, 10, end=NOW - 40 * 86400)
    assert old["items"] == [] and len(fake_net.calls) == before and "30 天" in old["notes"][-1]   # 早于 30 天不去问

    mi = futures.mark_index("BTCUSDT", 60, 4)
    marks, index = sample("fapi_mark_klines.json"), sample("fapi_index_klines.json")
    assert [i["open_time"] for i in mi["items"]] == [r[0] for r in marks]
    assert mi["items"][0] == {"open_time": marks[0][0], "mark": float(marks[0][4]), "index": float(index[0][4])}
    assert mi["last_final"] is False                                               # 录的时候最后一根还没走完
    monkeypatch.setattr(futures, "_now", lambda: marks[-1][6] / 1000 + 1)
    assert futures.mark_index("BTCUSDT", 60, 4)["last_final"] is True
    calls = {u.rsplit("/", 1)[-1]: p for u, p in fake_net.calls[-2:]}
    assert calls["markPriceKlines"]["symbol"] == "BTCUSDT" and calls["indexPriceKlines"]["pair"] == "BTCUSDT"
    assert calls["markPriceKlines"]["interval"] == "1h"
    fake_net.add("/fapi/v1/indexPriceKlines", index[:-1])                           # 少最后一根指数价：那根不给，说明
    mi2 = futures.mark_index("BTCUSDT", 60, 4)
    assert len(mi2["items"]) == 3 and any("没有指数价" in n for n in mi2["notes"])
    assert mi2["items"][-1]["open_time"] == marks[-2][0] and mi2["last_final"] is True   # 看的是给出来的最后一根


def test_bad_arguments_and_upstream_errors(fake_net):
    for call in (lambda: futures.funding_rates("BTCUSD", 10), lambda: futures.funding_rates("BTCUSDT", 0),
                 lambda: futures.funding_rates("BTCUSDT", 1001), lambda: futures.open_interest("BTCUSDT", 1, 10),
                 lambda: futures.mark_index("BTCUSDT", 2, 10), lambda: futures.mark_index("BTCUSDT", 60, 1501),
                 lambda: futures.funding_rates("BTCUSDT", 10, end="昨天")):
        with pytest.raises(ValueError):
            call()
    assert fake_net.calls == []                                                    # 参数不对就不发请求
    fake_net.add("/fapi/v1/fundingRate", {"code": -1121, "msg": "Invalid symbol."}, 400)
    with pytest.raises(DataError, match="没有 DOGEUSDT 这个永续合约"):
        futures.funding_rates("DOGEUSDT", 10)
    fake_net.add("/fapi/v1/fundingRate", [])                                  # 没有这个永续时这两个接口回空列表、200
    fake_net.add("/futures/data/openInterestHist", [])
    with pytest.raises(DataError, match="没有 ZZZZUSDT 的资金费率"):
        futures.funding_rates("ZZZZUSDT", 10)
    with pytest.raises(DataError, match="没有 ZZZZUSDT 的未平仓合约量"):
        futures.open_interest("ZZZZUSDT", 60, 10)
    early = futures.funding_rates("ZZZZUSDT", 10, end=NOW - 86400)               # 要以前的：空着，说一句
    assert early["items"] == [] and "还没有这个永续合约" in early["notes"][-1]
    assert futures.open_interest("ZZZZUSDT", 60, 10, end=NOW - 86400)["items"] == []
    fake_net.add("/futures/data/openInterestHist", {"msg": "maintenance"})
    with pytest.raises(DataError, match="格式不对|maintenance"):
        futures.open_interest("BTCUSDT", 60, 10)
    fake_net.add("/fapi/v1/markPriceKlines", [["坏的"]])
    with pytest.raises(DataError, match="解析不出来"):
        futures.mark_index("BTCUSDT", 60, 10)


def test_tools_for_the_chart_module(fake_net):
    _routes(fake_net)
    tools = {t["name"]: t for t in market_api._tools(None)}
    for name in ("market_funding_rates", "market_open_interest", "market_mark_index"):
        assert tools[name]["effects"] == ["read"]
        no_recommending(tools[name]["description"])
    got = tools["market_funding_rates"]["handler"]({"symbol": "BTCUSDT", "count": 6})
    assert len(got["items"]) == 6 and got["venue"] == "binance-usdm"
    again = tools["market_funding_rates"]["handler"]({"symbol": "BTCUSDT", "count": 6})
    assert again is got and fake_net.hits("fundingRate") == 1                     # 30 秒内同样的请求用上次的
    tools["market_mark_index"]["handler"]({"symbol": "BTCUSDT", "period": None, "count": None, "end": None})
    assert fake_net.calls[-1][1]["interval"] == "1h" and fake_net.calls[-1][1]["limit"] == 500    # null 当没给
    oi = tools["market_open_interest"]["handler"]({"symbol": "BTCUSDT", "period": 5, "count": 6})
    assert set(oi) >= {"symbol", "period", "unit", "items", "source", "notes"}
    mi = tools["market_mark_index"]["handler"]({"symbol": "BTCUSDT", "period": 60, "count": 4})
    assert set(mi["items"][0]) == {"open_time", "mark", "index"} and "last_final" in mi
    with pytest.raises(ValueError):
        tools["market_open_interest"]["handler"]({"symbol": "BTCUSDT", "period": 7})
    fake_net.add("/fapi/v1/fundingRate", {"code": -1121, "msg": "Invalid symbol."}, 400)
    for _ in range(2):                                                             # 取不到的也记 30 秒，不再去碰
        with pytest.raises(DataError, match="没有 PEPEUSDT"):
            tools["market_funding_rates"]["handler"]({"symbol": "PEPEUSDT"})
    assert fake_net.hits("fundingRate") == 2


def test_registry_read_and_sources_page(client, fake_net):
    _routes(fake_net)
    registry = client.app.state.modules                                         # 图表经 deps.registry.read 这样调
    got = registry.read("market_funding_rates", {"symbol": "BTCUSDT", "count": 2})
    assert len(got["items"]) == 2
    spec = next(t for t in registry.tools() if t["name"] == "market_mark_index")
    assert spec["effects"] == ["read"]
    assert "binance_futures" in sources_mod.PROBES
    r = client.post("/api/market/sources/binance_futures/test")
    assert r.status_code == 200 and r.json()["ok"] is True


def test_the_chart_side_lines_up_with_these_tools(client, fake_net):
    """图表那边（server/chart/derivs.py）经真的注册表调这三个工具、按 K 线对齐：约定（tx-chart-notes 3.5）的两头对得上。
    模块之间不互相 import 是说产品代码；测试里把两头接起来看。"""
    from datetime import datetime, timezone

    import pandas as pd

    from stockagent.server.chart import bars as chart_bars
    from stockagent.server.chart import derivs as chart_derivs

    _routes(fake_net)
    chart_derivs._cache.clear()
    marks, index = sample("fapi_mark_klines.json"), sample("fapi_index_klines.json")
    ends = [r[0] // 1000 + 3600 for r in marks]                     # 60 分钟线按结束的时刻记（UTC，不带时区）
    df = pd.DataFrame({"date": pd.to_datetime(ends, unit="s")})
    now = datetime.fromtimestamp(NOW, tz=timezone.utc)
    load = chart_derivs.loader(chart_bars.CryptoSymbol("BTCUSDT"), "60m", client.app.state.modules.read, now)
    try:
        basis = load("basis", df)
        assert basis["basis"].tolist() == pytest.approx(
            [100 * (float(m[4]) - float(x[4])) / float(x[4]) for m, x in zip(marks, index)])
        sent = fake_net.calls[-2][1]                                # 给不给 end 是图表那边定的（最后一根没走完时不给）
        assert sent["interval"] == "1h" and sent["limit"] >= len(marks)
        assert sent.get("endTime", NOW * 1000 + 999) <= NOW * 1000 + 999

        def asked(path):                                            # 图表要了几条：工具只给最后这么多条
            return [q for u, q in fake_net.calls if path in u][-1]["limit"]

        rate = load("funding", df)["rate"].tolist()
        funding = sample("fapi_funding.json")[-asked("fundingRate"):]
        want = [float([r for r in funding if r["fundingTime"] // 1000 <= e][-1]["fundingRate"]) * 100 for e in ends]
        assert rate == pytest.approx(want)

        oi = load("oi", df)
        points = [float(r["sumOpenInterest"]) for r in sample("fapi_open_interest.json")][-asked("openInterestHist"):]
        assert all(v != v for v in oi["close"][:-1])                # 样例的点都在最后一根里，前面几根空着
        assert (oi["open"][-1], oi["close"][-1], oi["high"][-1]) == (points[0], points[-1], max(points))
    finally:
        chart_derivs._cache.clear()
