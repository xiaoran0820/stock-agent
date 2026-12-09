"""要自己密钥的四家（Tushare Pro、Alpaca、Sharadar、Databento）：只对本机的模拟服务。

没有任何一家的真实密钥（也不该有），这里核对的是：请求的格式照文档、密钥只出现在该在的地方（请求体、请求头、
Basic 认证），从不出现在网址里；各家的错误码说成人话；Databento 先问价、超过上限不取；助手不替人取按量收费的。
"""

from __future__ import annotations

import base64
import json
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs

import pytest

from stockagent.data.providers import Config, NotConfigured, ProviderError
from stockagent.data.providers.base import UpstreamError
from stockagent.data.providers.keyed import Alpaca, Databento, Sharadar, Tushare
from stockagent.server.market import api as market_api
from stockagent.server.market.providers import Hub, ProviderInputError

from .test_market2_api import CSRF, client  # noqa: F401
from .test_market2_fakes import fake_net, no_recommending  # noqa: F401
from .test_market2_providers import Mock, mock  # noqa: F401

BJ = timezone(timedelta(hours=8))


def point(p, mock, path: str = ""):
    p.base = f"{mock.url}{path}"
    p.hosts = ("127.0.0.1",)
    p.min_interval = 0.0
    p.rpm = lambda cfg: 0.0                    # 设置里「每分钟最多请求几次」的默认值会让每次等 0.3~1.2 秒，测试里不等
    return p


def no_secret_in_urls(mock, *secrets):
    for r in mock.requests:
        for s in secrets:
            assert s not in r["raw"], r["raw"]


# ------------------------------------------------------------ Tushare Pro ----

def tushare_daily(req):
    body = json.loads(req["body"])
    if body["token"] != "ts-token-123":
        return 200, {"code": 40101, "msg": "抱歉，您的token不对，请确认。", "data": None}, {}
    if body["api_name"] != "daily":
        return 200, {"code": 40203, "msg": "抱歉，您没有访问该接口的权限", "data": None}, {}
    assert body["params"]["ts_code"] in ("000001.SZ", "600519.SH")
    return 200, {"code": 0, "msg": "", "data": {
        "fields": ["ts_code", "trade_date", "open", "high", "low", "close", "pre_close", "change", "pct_chg", "vol", "amount"],
        "items": [[body["params"]["ts_code"], "20261208", 11.2, 11.5, 11.1, 11.4, 11.2, 0.2, 1.79, 1234.5, 1400.0],
                  [body["params"]["ts_code"], "20261205", 11.0, 11.3, 10.9, 11.2, 11.0, 0.2, 1.82, 1000.0, 1100.0]]}}, {}


def test_tushare(mock):
    ts = point(Tushare(), mock)
    mock.add("/", tushare_daily)
    good = Config(ts, {}, {"token": "ts-token-123"})
    now = int(time.time())
    out = ts.bars(good, "600519", "1d", now - 30 * 86400, now)
    assert out["code"] == "600519.SH" and out["adjust"] == "none"
    d1, d2 = (datetime(2026, 12, 5, tzinfo=BJ), datetime(2026, 12, 8, tzinfo=BJ))
    assert [b[0] for b in out["bars"]] == [int(d1.timestamp()), int(d2.timestamp())]       # 按时间排好；北京时间 0 点
    assert out["bars"][1][5] == 123450                                                     # 手 → 股
    req = json.loads(mock.requests[-1]["body"])
    assert req["api_name"] == "daily" and req["params"]["start_date"] <= req["params"]["end_date"]
    assert mock.requests[-1]["method"] == "POST" and mock.requests[-1]["raw"] == "/"       # token 在请求体里
    assert ts.test(good)["ok"]
    with pytest.raises(NotConfigured, match="token 不对"):
        ts.bars(Config(ts, {}, {"token": "wrong"}), "000001.SZ", "1d", now - 86400 * 5, now)
    with pytest.raises(NotConfigured, match="还没有填"):
        ts.bars(Config(ts), "000001.SZ", "1d", now - 86400 * 5, now)
    for bad in ("000001.SH", "510300.SH", "00700.HK", "AAPL"):                             # 指数、ETF、港美股
        with pytest.raises(ProviderError):
            ts.bars(good, bad, "1d", now - 86400 * 5, now)
    mock.add("/", {"code": 40203, "msg": "抱歉，您每分钟最多访问该接口50次", "data": None})
    with pytest.raises(UpstreamError, match="访问太频繁"):
        ts.bars(good, "000001.SZ", "1d", now - 86400 * 5, now)
    mock.add("/", {"code": 2002, "msg": "权限不足", "data": None})
    with pytest.raises(ProviderError, match="积分不够"):
        ts.bars(good, "000001.SZ", "1d", now - 86400 * 5, now)
    no_secret_in_urls(mock, "ts-token-123")


# ------------------------------------------------------------ Alpaca ----

def test_alpaca_pages_headers_and_delay(mock):
    al = point(Alpaca(), mock)
    now = int(time.time())
    t0 = now - 3 * 86400
    t0 -= t0 % 60

    def bars(req):
        assert req["headers"]["apca-api-key-id"] == "AK-test" and req["headers"]["apca-api-secret-key"] == "SK-secret"
        q = req["query"]
        if "page_token" not in q:
            return 200, {"bars": {"AAPL": [{"t": datetime.fromtimestamp(t0, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                            "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 100, "n": 3, "vw": 1.2}]},
                         "next_page_token": "p2"}, {}
        return 200, {"bars": {"AAPL": [{"t": datetime.fromtimestamp(t0 + 60, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                        "o": 1.5, "h": 2.5, "l": 1, "c": 2, "v": 50}]}, "next_page_token": None}, {}
    mock.add("/v2/stocks/bars", bars)
    cfg = Config(al, {"adjustment": "raw"}, {"key_id": "AK-test", "secret_key": "SK-secret"})
    out = al.bars(cfg, "AAPL.US", "1m", now - 9 * 86400, now)
    assert [b[0] for b in out["bars"]] == [t0, t0 + 60] and out["adjust"] == "none"
    assert any("一次最多取 7 天" in n for n in out["notes"])                    # 要了 9 天的 1 分钟 K 线，截到 7 天
    q = mock.requests[0]["query"]
    assert q["timeframe"] == ["1Min"] and q["feed"] == ["sip"] and q["adjustment"] == ["raw"] and q["limit"] == ["10000"]
    end = datetime.strptime(q["end"][0], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    assert end <= now - 15 * 60                                       # 免费账号最近 15 分钟的 SIP 取不到
    assert any("15 分钟" in n for n in out["notes"]) and any("盘前盘后" in n for n in out["notes"])
    assert mock.requests[1]["query"]["page_token"] == ["p2"]
    with pytest.raises(ProviderError, match="只有"):
        al.bars(cfg, "AAPL", "1h", now - 86400, now)
    with pytest.raises(ProviderError):
        al.bars(cfg, "600519.SH", "1d", now - 86400 * 10, now)
    mock.add("/v2/stocks/bars", {"message": "subscription does not permit querying recent SIP data"}, status=403)
    with pytest.raises(UpstreamError, match="403.*subscription"):
        al.bars(cfg, "AAPL", "1d", now - 86400 * 10, now)
    no_secret_in_urls(mock, "AK-test", "SK-secret")


# ------------------------------------------------------------ Sharadar ----

def test_sharadar_header_and_cursor(mock):
    sh = point(Sharadar(), mock, "/api/v3/datatables/SHARADAR")
    cols = [{"name": n, "type": "x"} for n in ("ticker", "date", "open", "high", "low", "close", "volume", "closeadj",
                                               "closeunadj", "lastupdated")]

    def sep(req):
        assert req["headers"]["x-api-token"] == "NDL-key" and "api_key" not in req["query"]
        q = req["query"]
        assert q["ticker"] == ["AAPL"] and q["date.gte"] and q["date.lte"]
        if "qopts.cursor_id" not in q:
            return 200, {"datatable": {"data": [["AAPL", "2018-12-20", 160.4, 162.1, 155.3, 156.8, 64773000, 150.1, 156.8,
                                                 "2023-01-01"]], "columns": cols}, "meta": {"next_cursor_id": "c2"}}, {}
        return 200, {"datatable": {"data": [["AAPL", "2018-12-21", 156.9, 158.2, 149.6, 150.7, 95744000, 144.3, 150.7,
                                             "2023-01-01"]], "columns": cols}, "meta": {"next_cursor_id": None}}, {}
    mock.add("/api/v3/datatables/SHARADAR/SEP.json", sep)
    cfg = Config(sh, {}, {"api_key": "NDL-key"})
    r = sh.test(cfg)
    assert r["ok"] and "2018-12-21" in r["message"]
    assert len(mock.requests) == 2 and mock.requests[1]["query"]["qopts.cursor_id"] == ["c2"]
    mock.add("/api/v3/datatables/SHARADAR/SEP.json", {"quandl_error": {"code": "QEPx02",
                                                                         "message": "You do not have permission to view this dataset."}},
             status=403)
    with pytest.raises(UpstreamError, match="permission"):
        sh.bars(cfg, "AAPL", "1d", 0, int(time.time()))
    no_secret_in_urls(mock, "NDL-key")


# ------------------------------------------------------------ Databento ----

def test_databento_cost_guard_and_basic_auth(mock):
    db = point(Databento(), mock, "/v0")
    key = "db-TESTKEY000"
    auth = "Basic " + base64.b64encode(f"{key}:".encode()).decode()
    price = {"value": "0.0123"}

    def cost(req):
        assert req["method"] == "POST" and req["headers"]["authorization"] == auth
        form = parse_qs(req["body"].decode())
        assert form["dataset"] == ["XNAS.ITCH"] and form["schema"] == ["ohlcv-1d"] and form["stype_in"] == ["raw_symbol"]
        return 200, price["value"], {"Content-Type": "application/json"}

    def get_range(req):
        assert req["headers"]["authorization"] == auth
        form = parse_qs(req["body"].decode())
        assert form["encoding"] == ["json"] and form["pretty_px"] == ["true"] and form["pretty_ts"] == ["true"]
        lines = [{"hd": {"ts_event": "2026-12-07T00:00:00.000000000Z", "rtype": 35, "publisher_id": 2, "instrument_id": 1},
                  "open": "192.900000000", "high": "195.000000000", "low": "191.500000000", "close": "194.100000000",
                  "volume": "50080539"},
                 {"hd": {"ts_event": "2026-12-08T00:00:00.000000000Z", "rtype": 35, "publisher_id": 2, "instrument_id": 1},
                  "open": "194.000000000", "high": "196.000000000", "low": "193.000000000", "close": "195.500000000",
                  "volume": "40000000"}]
        return 200, "\n".join(json.dumps(x) for x in lines) + "\n", {"Content-Type": "application/json"}
    mock.add("/v0/metadata.get_cost", cost)
    mock.add("/v0/timeseries.get_range", get_range)
    cfg = Config(db, {"max_cost": 0.05}, {"api_key": key})
    now = int(time.time())
    out = db.bars(cfg, "AAPL", "1d", now - 10 * 86400, now)
    assert [b[4] for b in out["bars"]] == [194.1, 195.5] and out["cost_usd"] == 0.0123
    assert out["bars"][0][0] == int(datetime(2026, 12, 7, tzinfo=timezone.utc).timestamp())
    assert any("0.0123" in n for n in out["notes"])
    price["value"] = "0.75"                                           # 超过上限：问了价就停，不去取
    calls = len([r for r in mock.requests if r["path"].endswith("get_range")])
    with pytest.raises(ProviderError, match="超过了设置里的上限"):
        db.bars(cfg, "AAPL", "1d", now - 10 * 86400, now)
    assert len([r for r in mock.requests if r["path"].endswith("get_range")]) == calls
    with pytest.raises(ProviderError, match="只有日线"):
        db.bars(Config(db, {"dataset": "EQUS.SUMMARY"}, {"api_key": key}), "AAPL", "1m", now - 86400, now)
    mock.add("/v0/metadata.list_datasets", ["GLBX.MDP3", "XNAS.ITCH"])
    assert db.test(cfg)["ok"]
    r = db.test(Config(db, {"dataset": "EQUS.MINI"}, {"api_key": key}))
    assert r["ok"] is False and "EQUS.MINI" in r["message"]
    assert all(r["path"] != "/v0/timeseries.get_range" for r in mock.requests[-2:])   # 测试只调不收费的接口
    mock.add("/v0/metadata.list_datasets", {"detail": "Authentication failed."}, status=401)
    with pytest.raises(UpstreamError, match="401.*Authentication failed"):
        db.test(cfg)
    no_secret_in_urls(mock, key)


# ------------------------------------------------------------ 页面和助手 ----

def test_keyed_sources_in_hub_and_tools(client, tmp_path):
    hub = client.app.state.market["providers"]
    data = client.get("/api/market/providers").json()
    byid = {p["id"]: p for p in data["providers"]}
    for pid in ("tushare", "alpaca", "sharadar", "databento"):
        p = byid[pid]
        assert p["kind"] == "key" and p["enabled"] is False and p["missing"] and "模拟服务" in p["verified"]
        assert all(v is False for v in p["secrets_set"].values())
        no_recommending(json.dumps(p, ensure_ascii=False))
    assert byid["alpaca"]["missing"] == ["API Key ID", "Secret Key"]
    r = client.put("/api/market/providers/alpaca", json={"enabled": True, "secrets": {"key_id": "AK-1"}})
    assert r.status_code == 200 and r.json()["missing"] == ["Secret Key"] and not r.json()["ready"]
    assert client.get("/api/market/providers/alpaca/bars", params={"symbol": "AAPL"}).status_code == 400
    r = client.post("/api/market/providers/alpaca/test", headers=CSRF)          # 没填全：不发请求，也不记一条失败
    assert r.status_code == 400 and "Secret Key" in r.json()["error"]
    assert client.get("/api/market/providers").json()["providers"][4]["last_test"] is None
    tools = {t["name"]: t for t in market_api._tools(client.app.state.market["watchlists"],
                                                     client.app.state.market["recorder"], hub)}
    enum = tools["market_provider_bars"]["input_schema"]["properties"]["source"]["enum"]
    assert "databento" not in enum and "tushare" in enum
    with pytest.raises(ValueError, match="按量收费"):
        tools["market_provider_bars"]["handler"]({"source": "databento", "symbol": "AAPL"})
    hub2 = Hub(tmp_path, [Databento()])
    hub2.update("databento", settings={"max_cost": 2})
    assert hub2.view("databento")["settings"]["max_cost"] == 2
    with pytest.raises(ProviderInputError):
        hub2.update("databento", settings={"max_cost": 1000})
