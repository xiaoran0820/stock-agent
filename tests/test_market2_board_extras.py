"""看板里用上登记的数据源（server/market/board_extras.py）和 CoinGecko 的总市值、板块。

取数都发往本机起的模拟服务。CoinGecko 的 /global、/coins/categories 和 Yahoo 的 ^TNX 是 2026-12-09 真实取到的
（板块那份只留了白名单里的和白名单外市值最大的 8 个，去掉了长说明和图片地址）；别的 Yahoo 代码、Dukascopy 是照格式造的。
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

import pytest

from stockagent.data.providers import Config
from stockagent.data.providers import yahoo as yahoo_mod
from stockagent.data.providers.coingecko import CATEGORY_MIN_CAP, CoinGecko
from stockagent.server.market import board_extras

from .test_market2_api import CSRF, client  # noqa: F401
from .test_market2_fakes import fake_net, no_recommending, sample  # noqa: F401
from .test_market2_providers import bi5, local, mock, yahoo_chart  # noqa: F401


@pytest.fixture(autouse=True)
def fresh_prev():
    board_extras._prev.clear()
    board_extras._prev_pending.clear()
    yield
    board_extras._prev.clear()
    board_extras._prev_pending.clear()


def chart(mock, code: str, body, status: int = 200) -> None:
    for path in (f"/v8/finance/chart/{code}", f"/v8/finance/chart/{code.replace('^', '%5E')}"):
        mock.add(path, body, status)


def metal_day(mock, code: str, close_points: int) -> None:
    """Dukascopy 的日线文件：昨天（UTC）一根，买价收在 close_points，卖价高 300 点（中间价多 0.15）。"""
    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    day = today - timedelta(days=1)
    sec = int((day - day.replace(month=1, day=1)).total_seconds())
    rec = [(sec, close_points - 1000, close_points, close_points - 2000, close_points + 1000, 5.0)]
    for side, add in (("BID", 0), ("ASK", 300)):
        mock.add(f"/datafeed/{code}/{day.year:04d}/{side}_candles_day_1.bi5",
                 bi5([(s, o + add, c + add, lo + add, h + add, v) for s, o, c, lo, h, v in rec]),
                 headers={"Content-Type": "application/octet-stream"})


def enable(client, hub, mock, *pids) -> None:
    for pid in pids:
        local(hub.providers[pid], mock)
        assert client.put(f"/api/market/providers/{pid}", json={"enabled": True}).status_code == 200


# ------------------------------------------------------------ CoinGecko ----

def test_coingecko_global_and_categories(mock):
    cg = local(CoinGecko(), mock)
    mock.add("/api/v3/global", sample("coingecko_global.json"))
    mock.add("/api/v3/coins/categories", sample("coingecko_categories.json"))
    g = cg.global_stats(Config(cg))
    assert g["total_market_cap"] > 1e12 and g["btc_dominance"] == 54.37 and g["eth_dominance"] == 9.97
    assert g["change_24h_pct"] == -2.75 and g["updated"] == 1796777961 and g["attribution"] == "Data provided by CoinGecko"
    cats = cg.categories(Config(cg))
    labels = [c["label"] for c in cats["categories"]]
    assert len(labels) == len(set(labels)) and labels[0] == "公链（L1）"
    caps = [c["market_cap"] for c in cats["categories"]]
    assert caps == sorted(caps, reverse=True) and min(caps) >= CATEGORY_MIN_CAP
    ids = {c["id"] for c in cats["categories"]}
    assert {"non-fungible-tokens-nft", "liquid-staking"} <= ids                  # id 变了的两个按名字认出来
    assert not ids & {"smart-contract-platform", "stablecoins", "liquid-staking-tokens", "made-in-usa"}
    assert mock.requests[-1]["query"]["order"] == ["market_cap_desc"]
    cg.global_stats(Config(cg))
    cg.categories(Config(cg))
    assert len(mock.requests) == 2                                               # 6 / 8 分钟内用上次的


# ------------------------------------------------------------ 全球看板 ----

def test_global_extras_offer_when_off(client, mock):
    r = client.get("/api/market/board/global/extras")
    assert r.status_code == 200
    data = r.json()
    assert data["groups"] == [] and [o["provider"] for o in data["offers"]] == ["yahoo", "precious"]
    assert all(o["adds"] and o["enabled"] is False and not o["unavailable"] for o in data["offers"])
    assert not mock.requests                                                     # 没打开时一个请求都不发
    no_recommending(r.text)


def test_global_extras_groups(client, mock):
    hub = client.app.state.market["providers"]
    enable(client, hub, mock, "yahoo", "precious")
    chart(mock, "^VIX", yahoo_chart([1796500000], [15.2], price=15.2, prev=14.8))
    chart(mock, "^IRX", yahoo_chart([1796500000], [4.1], price=4.1, prev=4.12))
    chart(mock, "^FVX", yahoo_chart([1796500000], [4.4], price=4.4, prev=4.39))
    chart(mock, "^TNX", sample("yahoo_chart_tnx_1d.json"))                      # 真实返回：5.004，昨收也是 5.004
    chart(mock, "^TYX", yahoo_chart([1796500000], [5.3], price=5.3, prev=5.25))
    mock.add("/public-quotes/bboquotes/instrument/XAU/USD", sample("swissquote_xau.json"))
    mock.add("/public-quotes/bboquotes/instrument/XAG/USD", sample("swissquote_xag.json"))
    metal_day(mock, "XAUUSD", 2650000)
    metal_day(mock, "XAGUSD", 31000)
    r = client.get("/api/market/board/global/extras")
    data = r.json()
    assert data["offers"] == [] and data["errors"] == []
    assert [(g["name"], g["after"]) for g in data["groups"]] == [("波动率", "欧洲"), ("利率", "波动率"), ("贵金属现货", "商品")]
    vix = data["groups"][0]["items"][0]
    assert vix["price"] == 15.2 and vix["change"] == pytest.approx(0.4) and vix["change_pct"] == round((15.2 / 14.8 - 1) * 100, 2)
    rates = {it["code"]: it for it in data["groups"][1]["items"]}
    assert rates["^TNX"]["price"] == 5.004 and rates["^TNX"]["bp"] == 0.0 and rates["^TNX"]["unit"] == "%"
    assert rates["^IRX"]["bp"] == -2.0 and rates["^IRX"]["change_pct"] is None and rates["^IRX"]["dp"] == 3
    assert rates["^TYX"]["bp"] == 5.0
    gold, silver = data["groups"][2]["items"]
    assert gold["bid"] < gold["price"] < gold["ask"] and gold["change"] == pytest.approx(gold["price"] - 2650.15, abs=1e-6)
    assert gold["change_pct"] == round((gold["price"] / 2650.15 - 1) * 100, 2) and gold["dp"] == 2
    assert silver["change"] == pytest.approx(silver["price"] - 31.15, abs=1e-6) and silver["dp"] == 3
    assert len(data["notes"]) == 2 and not any("没有涨跌" in n for n in data["notes"])
    no_recommending(r.text)
    agents = {q["headers"]["user-agent"] for q in mock.requests if q["path"].startswith("/v8/")}
    assert agents == {yahoo_mod.USER_AGENT} and "Chrome" not in yahoo_mod.USER_AGENT     # 照实说是客户端，不冒充浏览器
    before = len(mock.requests)
    client.get("/api/market/board/global/extras")                                # 报价 30 秒、昨收 10 分钟内不再取
    assert len(mock.requests) == before


def test_global_extras_failures_stay_in_their_block(client, mock, monkeypatch):
    hub = client.app.state.market["providers"]
    enable(client, hub, mock, "yahoo", "precious")
    for code in ("^VIX", "^IRX", "^FVX", "^TNX", "^TYX"):
        chart(mock, code, {"chart": {"result": None, "error": {"description": "Too Many Requests"}}}, 429)
    mock.add("/public-quotes/bboquotes/instrument/XAU/USD", sample("swissquote_xau.json"))
    mock.add("/public-quotes/bboquotes/instrument/XAG/USD", sample("swissquote_xag.json"))
    data = client.get("/api/market/board/global/extras").json()                  # Dukascopy 那边 404：没有昨收
    rates = data["groups"][1]["items"]
    assert all(it["error"] and "price" not in it for it in rates)
    gold = data["groups"][2]["items"][0]
    assert gold["price"] and gold["change"] is None and gold["change_pct"] is None
    assert any("没有涨跌" in n for n in data["notes"])

    board_extras._prev.clear()
    monkeypatch.setattr(board_extras, "EXTRAS_WAIT", 0.3)

    def slow(req):
        time.sleep(1.5)
        return 200, sample("swissquote_xau.json"), {"Content-Type": "application/json"}

    hub._cache.clear()
    mock.add("/public-quotes/bboquotes/instrument/XAU/USD", slow)
    t0 = time.monotonic()
    data = client.get("/api/market/board/global/extras").json()
    assert time.monotonic() - t0 < 1.4                                           # 慢的不等
    assert any(e["source"] == "贵金属现货" and "没取完" in e["error"] for e in data["errors"])
    assert [g["name"] for g in data["groups"]] == ["波动率", "利率"]


def test_metal_prevs_wait_once_for_all(client, mock, monkeypatch):
    hub = client.app.state.market["providers"]
    enable(client, hub, mock, "precious")
    mock.add("/public-quotes/bboquotes/instrument/XAU/USD", sample("swissquote_xau.json"))
    mock.add("/public-quotes/bboquotes/instrument/XAG/USD", sample("swissquote_xag.json"))
    year = datetime.now(timezone.utc).year

    def slow(req):
        time.sleep(1.0)
        return 404, b"", {}

    for code in ("XAUUSD", "XAGUSD"):
        for side in ("BID", "ASK"):
            mock.add(f"/datafeed/{code}/{year:04d}/{side}_candles_day_1.bi5", slow)
    monkeypatch.setattr(board_extras, "PREV_WAIT", 0.6)
    board_extras._prev.clear()
    t0 = time.monotonic()
    data = client.get("/api/market/board/global/extras").json()
    assert time.monotonic() - t0 < 1.1                                           # 两个一起等，不是一个接一个
    gold, silver = data["groups"][0]["items"]
    assert gold["price"] and gold["change"] is None and silver["change"] is None


# ------------------------------------------------------------ 加密货币看板 ----

def test_crypto_extras(client, mock):
    r = client.get("/api/market/board/crypto/extras", params={"part": "global"})
    assert r.json()["offers"][0]["provider"] == "coingecko" and not mock.requests
    assert client.get("/api/market/board/crypto/extras", params={"part": "nope"}).status_code == 400
    hub = client.app.state.market["providers"]
    enable(client, hub, mock, "coingecko")
    mock.add("/api/v3/global", sample("coingecko_global.json"))
    mock.add("/api/v3/coins/categories", sample("coingecko_categories.json"))
    mock.add("/api/v3/coins/markets", sample("coingecko_markets.json"))
    g = client.get("/api/market/board/crypto/extras", params={"part": "global"}).json()
    assert g["global"]["btc_dominance"] == 54.37 and g["attribution"] == "Data provided by CoinGecko"
    c = client.get("/api/market/board/crypto/extras", params={"part": "categories"}).json()
    assert c["categories"][0]["label"] == "公链（L1）" and c["notes"]
    t = client.get("/api/market/board/crypto/extras", params={"part": "top"}).json()
    assert t["columns"]["BTC"]["rank"] == 1 and t["columns"]["ETH"]["rank"] == 2 and t["columns"]["BTC"]["market_cap"] > 1e11
    assert mock.paths() == ["/api/v3/global", "/api/v3/coins/categories", "/api/v3/coins/markets"]
    for part in ("global", "categories", "top"):                                 # 再取用缓存
        client.get("/api/market/board/crypto/extras", params={"part": part})
    assert len(mock.requests) == 3
    mock.routes.clear()
    hub._cache.clear()
    hub.providers["coingecko"]._memos.clear()
    e = client.get("/api/market/board/crypto/extras", params={"part": "global"}).json()
    assert e["errors"][0]["source"] == "CoinGecko" and "404" in e["errors"][0]["error"]
    no_recommending(c["notes"][0] + t["notes"][0])
