"""行情模块装在真实的应用上：/api/market/… 的接口、给助手的工具、数据源页、健康记录存盘。网络全是替身。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from stockagent.config import Settings
from stockagent.data import health
from stockagent.data.http import DataError
from stockagent.data import service as ds
from stockagent.server.app import create_app
from stockagent.server.market import api as market_api
from stockagent.server.market import sources as sources_mod

from .test_market2_fakes import fake_net, no_recommending, sample  # noqa: F401

CSRF = {"X-Requested-With": "stockagent"}          # 写操作要带（server/auth.py），和 tests/test_server.py 一样


@pytest.fixture
def client(tmp_path, fake_net, monkeypatch):
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path / "data", agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=False)

    def lookup(texts):
        out = []
        for t in texts:
            sym = ds.resolve(t) if "." in t else None
            out.append({"input": t, "symbol": sym.canonical, "name": f"名{sym.code}", "market": sym.market,
                        "kind": sym.kind} if sym else {"input": t, "error": "认不出"})
        return out
    monkeypatch.setattr(market_api, "lookup", lookup)
    sources_mod.reset_cooldown()
    with TestClient(create_app(settings), base_url="http://localhost:8000", client=("127.0.0.1", 50000),
                    headers=CSRF) as c:
        c.fake_net = fake_net
        c.settings = settings
        yield c
    sources_mod.reset_cooldown()


def test_module_is_registered_with_tools(client):
    mods = {m["id"]: m for m in client.get("/api/modules").json()["modules"]}
    assert mods["market"]["ok"] and mods["market"]["features"] == ["market"]
    assert set(mods["market"]["tools"]) == {"market_overview", "market_movers", "market_sectors", "market_events",
                                            "market_watchlist_events", "market_orderflow_bars",
                                            "market_provider_bars", "market_provider_quote",
                                            "market_funding_rates", "market_open_interest", "market_mark_index"}
    assert "market" in client.get("/api/status").json()["features"]
    tools = market_api._tools(client.app.state.market["watchlists"], client.app.state.market["recorder"],
                              client.app.state.market["providers"])
    assert len(tools) == 11
    for t in tools:
        assert t["effects"] == ["read"]
        no_recommending(t["title"] + t["description"])
    meta = client.get("/api/market/meta").json()
    assert meta["minute_periods"] == [1, 5, 15, 30, 60] and meta["watchlist_max"] == 200


def test_watchlist_endpoints(client):
    r = client.post("/api/market/watchlists", json={"name": "港美"})
    lid = r.json()["id"]
    r = client.post(f"/api/market/watchlists/{lid}/items", json={"symbols": ["00700.HK", "AAPL.US", "瞎写"]})
    assert r.json()["added"] == ["00700.HK", "AAPL.US"] and r.json()["skipped"][0]["reason"] == "认不出"
    gid = client.post(f"/api/market/watchlists/{lid}/groups", json={"name": "港股"}).json()["groups"][0]["id"]
    r = client.put(f"/api/market/watchlists/{lid}/layout", json={"groups": [{"id": gid, "symbols": ["00700.HK"]}],
                                                                  "ungrouped": ["AAPL.US"]})
    assert r.status_code == 200 and r.json()["groups"][0]["items"][0]["symbol"] == "00700.HK"
    assert client.patch(f"/api/market/watchlists/{lid}/groups/{gid}", json={"collapsed": True}).json()["groups"][0]["collapsed"]
    assert client.delete(f"/api/market/watchlists/{lid}/items/AAPL.US").status_code == 200
    assert client.delete(f"/api/market/watchlists/{lid}/items/AAPL.US").status_code == 404
    assert client.get("/api/market/watchlists/9999").status_code == 404
    assert client.delete("/api/market/watchlists/0").status_code == 400
    assert client.post("/api/market/watchlists", json={"name": "港美"}).status_code == 400
    lists = client.get("/api/market/watchlists").json()["lists"]
    assert lists[0]["default"] and lists[1]["name"] == "港美" and lists[1]["count"] == 1
    # 默认自选加的股票，原来的 /api/watchlist 也看得到
    client.post("/api/market/watchlists/0/items", json={"symbols": ["600036.SH"]})
    store = client.app.state.market["watchlists"].store
    assert "600036.SH" in [w["symbol"] for w in store.watchlist()]


def test_watchlist_view_survives_quote_failure(client, monkeypatch):
    """表是本机存的：行情取不到时照样给表，带上 quote_error，页面留着上次的价格并说一句。"""
    client.post("/api/market/watchlists/0/items", json={"symbols": ["600036.SH"]})

    def broken(symbols):
        raise DataError("无法连接数据源 qt.gtimg.cn：ReadTimeout")
    monkeypatch.setattr(ds, "get_quotes", broken)
    r = client.get("/api/market/watchlists/0", params={"quotes": True})
    body = r.json()
    assert r.status_code == 200 and body["quotes"] == {} and "ReadTimeout" in body["quote_error"]
    assert "600036.SH" in [i["symbol"] for i in body["ungrouped"]] + [i["symbol"] for g in body["groups"] for i in g["items"]]
    assert "quote_error" not in client.get("/api/market/watchlists/0").json()


def test_formula_endpoints(client, monkeypatch):
    from stockagent import screen
    pool = screen._Pool([{"symbol": "600000.SH", "name": "甲", "market": "CN", "board": "主板", "pe_ttm": 8.0,
                          "pb": 0.6, "market_cap": 3e11, "price": 9.0, "change_pct": 0.5, "suspended": False}],
                        1, 1796700000.0, False, [])
    monkeypatch.setattr(screen, "_load_pool", lambda u, w: pool)
    monkeypatch.setattr(screen, "_benchmarks", lambda m, u: {})
    assert client.post("/api/market/formula/check", json={"formula": "市盈率 <"}).json()["pos"] == 5
    r = client.post("/api/market/formula/run", json={"universe": "hs300", "formula": "市盈率 < 10 and 市净率 < 1"})
    assert r.status_code == 200 and r.json()["items"][0]["symbol"] == "600000.SH"
    key = r.json()["record_key"]
    runs = client.get("/api/market/formula/runs").json()["runs"]
    assert runs[0]["key"] == key and runs[0]["matched"] == 1
    assert client.get(f"/api/market/formula/runs/{key}").json()["formula"] == "市盈率 < 10 and 市净率 < 1"
    bad = client.post("/api/market/formula/run", json={"universe": "hs300", "formula": "市盈率 <"})
    assert bad.status_code == 400 and bad.json()["pos"] == 5 and "没写完" in bad.json()["error"]
    assert client.get("/api/market/formula/meta").json()["functions"][0]["name"] == "abs"


def test_minute_bars_and_crypto_endpoints(client):
    client.fake_net.add(lambda u, p: "mkline" in u and p["param"].startswith("sh600519,m5"),
                        sample("tencent_mkline_600519_m5.json"))
    r = client.get("/api/market/minute-bars", params={"symbol": "600519.SH", "period": 5, "count": 2})
    body = r.json()
    assert r.status_code == 200 and body["columns"][:3] == ["start", "end", "ts"] and len(body["bars"]) == 2
    assert body["bars"][-1][1] == "2026-12-08 15:00" and body["timezone"] == "Asia/Shanghai"
    assert client.get("/api/market/minute-bars", params={"symbol": "600519.SH", "period": 7}).status_code == 400
    client.fake_net.add("ticker/24hr", sample("binance_ticker_mini.json"))
    client.fake_net.add("klines", sample("binance_klines_btc_1d.json"))
    c = client.get("/api/market/crypto", params={"limit": 3}).json()
    assert [i["symbol"] for i in c["items"]] == ["BTCUSDT", "ETHUSDT", "SOLUSDT"] and c["majors"][0]["base"] == "BTC"
    for n in c["notes"]:
        no_recommending(n)
    k = client.get("/api/market/crypto/klines", params={"symbol": "btcusdt", "interval": "1d", "limit": 10}).json()
    assert k["symbol"] == "BTCUSDT" and len(k["bars"]) == 10
    assert client.get("/api/market/crypto/klines", params={"symbol": "BTC-USD"}).status_code == 400


def test_overview_endpoints(client):
    client.fake_net.add("rank/pt/getRank", sample("tencent_sectors_hy.json"))
    hm = client.get("/api/market/heatmap", params={"market": "CN", "kind": "hy"}).json()
    assert len(hm["items"]) == 31
    assert client.get("/api/market/heatmap", params={"market": "HK"}).status_code == 400
    client.fake_net.add("getBoardRankList", sample("tencent_rank_cn_gainers.json"))
    mv = client.get("/api/market/movers", params={"market": "CN", "kind": "gainers", "limit": 8}).json()
    assert len(mv["items"]) == 8
    client.fake_net.add("rank/pt/getRank", {"code": -1, "msg": "param error"})
    assert client.get("/api/market/heatmap", params={"market": "CN", "kind": "gn"}).status_code == 502


def test_sources_page_and_cooldown(client):
    client.fake_net.add("data-api.binance.vision", sample("binance_klines_btc_1d.json")[:1])
    rows = client.get("/api/market/sources").json()["sources"]
    assert {r["id"] for r in rows} >= {"tencent_quote", "eastmoney_datacenter", "binance", "nasdaq", "wscn"}
    assert all(r["key_required"] is False for r in rows)
    r = client.post("/api/market/sources/binance/test").json()
    assert r["ok"] and r["source"]["state"] == "ok"
    again = client.post("/api/market/sources/binance/test")
    assert again.status_code == 400 and "刚测过" in again.json()["error"]
    client.fake_net.add("hq.sinajs.cn", "")
    r = client.post("/api/market/sources/sina_quote/test").json()
    assert r["ok"] is False and r["source"]["state"] == "failing" and r["source"]["fail_count"] == 1
    assert client.post("/api/market/sources/sina_history/test").status_code == 400
    assert client.post("/api/market/sources/nope/test").status_code == 400
    top = client.get("/api/market/sources").json()
    assert top["sources"][0]["id"] == "sina_quote" and top["problems"] == 1          # 出问题的排最前


def test_health_is_saved_on_close_and_loaded_on_start(tmp_path, fake_net):
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path / "data", agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=False)
    fake_net.add("data-api.binance.vision", sample("binance_klines_btc_1d.json"))
    with TestClient(create_app(settings), base_url="http://localhost:8000", client=("127.0.0.1", 50000),
                    headers=CSRF) as c:
        sources_mod.reset_cooldown()
        assert c.post("/api/market/sources/binance/test").json()["ok"]
    health.reset()
    with TestClient(create_app(settings), base_url="http://localhost:8000", client=("127.0.0.1", 50000)) as c:
        row = next(r for r in c.get("/api/market/sources").json()["sources"] if r["id"] == "binance")
        assert row["last_ok_at"] and row["state"] == "ok"
