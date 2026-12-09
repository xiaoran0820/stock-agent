"""可登记的数据源（data/providers + server/market/providers）：不要密钥的三家、保存设置和密钥、接口、助手工具。

取数都发往本机起的模拟服务（127.0.0.1），不碰真实接口。Yahoo、Dukascopy 的样例是照它们的格式造的（2026-12-09
这台电脑上 Yahoo 回 429、Dukascopy 连不上，没有真实样例）；Swissquote、CoinGecko 用的是真实取到的样例。
"""

from __future__ import annotations

import json
import lzma
import os
import stat
import struct
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

from stockagent.data.http import DataError
from stockagent.data.providers import Config, Field, Provider, ProviderError, create_all
from stockagent.data.providers.base import UpstreamError, make_bars
from stockagent.data.providers.coingecko import CoinGecko
from stockagent.data.providers.precious import PreciousSpot, aggregate, best_bbo, decode_bi5, mid_rows
from stockagent.data.providers.yahoo import USER_AGENT as YAHOO_AGENT, Yahoo, yahoo_code
from stockagent.server.market import api as market_api
from stockagent.server.market.providers import Hub, ProviderInputError

from .test_market2_api import CSRF, client  # noqa: F401
from .test_market2_fakes import fake_net, no_recommending, sample  # noqa: F401


# ------------------------------------------------------------ 本机的模拟服务 ----

class Mock:
    """按路径回固定的内容（或者按请求现算：callable(请求) -> (状态码, 内容, 请求头)），记下每个请求
    （方法、路径、查询参数、请求头、请求体）。"""

    def __init__(self):
        self.routes: dict[str, object] = {}
        self.requests: list[dict] = []
        mock = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                self.serve()

            def do_POST(self):  # noqa: N802
                self.serve()

            def serve(self):
                parts = urlsplit(self.path)
                size = int(self.headers.get("Content-Length") or 0)
                req = {"method": self.command, "path": parts.path, "query": parse_qs(parts.query), "raw": self.path,
                       "headers": {k.lower(): v for k, v in self.headers.items()},
                       "body": self.rfile.read(size) if size else b""}
                mock.requests.append(req)
                route = mock.routes.get(parts.path, (404, b'{"error":"not found"}', {}))
                status, body, headers = route(req) if callable(route) else route
                if isinstance(body, (dict, list)):
                    body = json.dumps(body).encode()
                elif isinstance(body, str):
                    body = body.encode()
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def add(self, path: str, body, status: int = 200, headers: dict | None = None) -> None:
        if callable(body):
            self.routes[path] = body
            return
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.routes[path] = (status, body, headers or {"Content-Type": "application/json"})

    def paths(self) -> list[str]:
        return [r["path"] for r in self.requests]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def mock():
    m = Mock()
    yield m
    m.close()


def local(p: Provider, mock: Mock) -> Provider:
    """把一家数据源指到模拟服务上，不等节奏。"""
    p.hosts = ("127.0.0.1",)
    p.min_interval = 0.0
    if isinstance(p, PreciousSpot):
        p.dukascopy = f"{mock.url}/datafeed"
        p.swissquote = f"{mock.url}/public-quotes/bboquotes/instrument"
    elif isinstance(p, CoinGecko):
        p.base = f"{mock.url}/api/v3"
    else:
        p.base = mock.url
    return p


# ------------------------------------------------------------ 样例 ----

def yahoo_chart(stamps, closes, *, price=None, prev=None, tz="America/New_York"):
    n = len(stamps)
    return {"chart": {"result": [{
        "meta": {"currency": "USD", "symbol": "AAPL", "regularMarketPrice": price, "chartPreviousClose": prev,
                 "regularMarketTime": stamps[-1] if stamps else None, "exchangeTimezoneName": tz,
                 "shortName": "Apple Inc."},
        "timestamp": stamps,
        "indicators": {"quote": [{"open": [c and c - 0.5 for c in closes], "high": [c and c + 1.0 for c in closes],
                                  "low": [c and c - 1.0 for c in closes], "close": closes,
                                  "volume": [1000 * (i + 1) for i in range(n)]}]}}], "error": None}}


def bi5(records) -> bytes:
    """照 Dukascopy 的格式造一个 .bi5：每条 24 字节，大端 >5If（秒、开、收、低、高、量），LZMA 压缩。"""
    raw = b"".join(struct.pack(">5If", sec, o, c, lo, h, v) for sec, o, c, lo, h, v in records)
    return lzma.compress(raw, format=lzma.FORMAT_ALONE)


def past_weekday(days_back: int = 10) -> datetime:
    day = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days_back)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


# ------------------------------------------------------------ Yahoo ----

def test_yahoo_code_mapping():
    assert yahoo_code("600519.SH") == ("600519.SS", "CN")
    assert yahoo_code("000001.SZ") == ("000001.SZ", "CN")
    assert yahoo_code("00700.HK") == ("0700.HK", "HK")
    assert yahoo_code("09988.HK") == ("9988.HK", "HK")
    assert yahoo_code("HSI.HK") == ("^HSI", "HK")
    assert yahoo_code("AAPL.US") == ("AAPL", "US")
    assert yahoo_code("BRK.B.US") == ("BRK-B", "US")
    assert yahoo_code("INX.US") == ("^GSPC", "US")
    for raw in ("^VIX", "GC=F", "EURUSD=X", "600519.SS", "AAPL"):
        assert yahoo_code(raw) == (raw, "")
    with pytest.raises(ProviderError):
        yahoo_code("430047.BJ")                      # 北交所的写法没核对过，不猜
    with pytest.raises(ProviderError):
        yahoo_code("AA PL&x=1")                      # 不认识的字符不拼进网址


def test_yahoo_intraday_bars(mock):
    y = local(Yahoo(), mock)
    now = int(time.time())
    base = now - now % 300 - 3600
    stamps = [base + 300 * i for i in range(6)] + [base + 1800 + 17]        # 最后一行带秒：最新成交，不是一根 K 线
    closes = [100.0, 101.0, None, 102.123456, 103.0, 104.0, 104.5]
    mock.add("/v8/finance/chart/AAPL", yahoo_chart(stamps, closes, price=104.5, prev=99.0))
    out = y.bars(Config(y), "AAPL.US", "5m", now - 7200, now)
    assert out["code"] == "AAPL" and out["interval"] == "5m" and out["adjust"] == "split"
    assert [b[0] for b in out["bars"]] == [base, base + 300, base + 900, base + 1200, base + 1500]
    assert out["bars"][2][4] == 102.1235                                       # 4 位小数
    assert out["columns"] == ["ts", "open", "high", "low", "close", "volume"]
    assert any("拆股" in n for n in out["notes"])
    q = mock.requests[-1]["query"]
    assert q["interval"] == ["5m"] and int(q["period1"][0]) == now - 7200


def test_yahoo_depth_hk_hour_and_unknown(mock):
    y = local(Yahoo(), mock)
    now = int(time.time())
    mock.add("/v8/finance/chart/AAPL", yahoo_chart([now - now % 60 - 600], [1.0]))
    out = y.bars(Config(y), "AAPL", "1m", now - 40 * 86400, now)            # 1 分钟只能取 30 天，一次 7 天
    assert int(mock.requests[-1]["query"]["period1"][0]) >= now - 7 * 86400
    with pytest.raises(ProviderError, match="30 天"):
        y.bars(Config(y), "AAPL", "1m", now - 50 * 86400, now - 40 * 86400)
    with pytest.raises(ProviderError, match="港股"):
        y.bars(Config(y), "00700.HK", "1h", now - 86400, now)
    mock.add("/v8/finance/chart/NOPE", {"chart": {"result": None, "error": {
        "code": "Not Found", "description": "No data found, symbol may be delisted"}}}, status=404)
    with pytest.raises(ProviderError, match="Yahoo 没有 NOPE"):
        y.bars(Config(y), "NOPE", "1d", now - 86400 * 30, now)
    assert y.status.fail_count == 1 and "NOPE" in y.status.last_error
    assert out["bars"]


def test_yahoo_quote_and_test(mock):
    y = local(Yahoo(), mock)
    mock.add("/v8/finance/chart/AAPL", yahoo_chart([1796500000], [231.5], price=231.5, prev=229.0))
    mock.add("/v8/finance/chart/%5EVIX", yahoo_chart([1796500000], [17.25], price=17.25, prev=18.0))
    mock.add("/v8/finance/chart/^VIX", yahoo_chart([1796500000], [17.25], price=17.25, prev=18.0))
    rows = y.quote(Config(y), ["AAPL.US", "^VIX", "NOPE"])
    assert rows[0]["code"] == "AAPL" and rows[0]["price"] == 231.5 and rows[0]["prev_close"] == 229.0
    assert rows[0]["change_pct"] == round((231.5 / 229 - 1) * 100, 2) and rows[0]["delayed"] is True
    assert rows[1]["code"] == "^VIX" and rows[1]["change_pct"] == round((17.25 / 18 - 1) * 100, 2)
    assert rows[2]["price"] is None and "NOPE" in rows[2]["error"]           # 一只没有不拖累别的
    assert all(r["query"].get("range") == ["1d"] for r in mock.requests)
    assert y.test(Config(y))["ok"]
    with pytest.raises(ProviderError, match="最多"):
        y.quote(Config(y), ["AAPL"] * 11)


# ------------------------------------------------------------ 贵金属现货 ----

def test_bi5_decode_mid_and_weekend():
    day = past_weekday()
    base = int(day.timestamp())
    bid = decode_bi5(bi5([(0, 2650000, 2651000, 2649000, 2652000, 1.5), (60, 2651000, 2650500, 2650000, 2651500, 2.0)]),
                     base)
    ask = decode_bi5(bi5([(0, 2650400, 2651400, 2649400, 2652400, 1.0), (60, 2651400, 2650900, 2650400, 2651900, 1.0)]),
                     base)
    assert bid[base] == (2650.0, 2652.0, 2649.0, 2651.0, 1.5)                # 记录里的顺序是开、收、低、高
    rows = mid_rows(bid, ask)
    assert rows[0] == [base, 2650.2, 2652.2, 2649.2, 2651.2, 2.5]
    assert decode_bi5(b"", base) == {}                                        # 周末、假日的文件是空的
    with pytest.raises(UpstreamError):
        decode_bi5(b"not lzma", base)
    sat = int(datetime(2026, 11, 7, 12, tzinfo=timezone.utc).timestamp())     # 周六：成交量为 0 的填充行去掉
    assert mid_rows({sat: (1.0, 1.0, 1.0, 1.0, 0.0)}, {}) == []
    assert mid_rows({base: (1.0, 1.0, 1.0, 1.0, 0.0)}, {}) != []             # 工作日的 0 量行留着
    five = aggregate([[base + 60 * i, 1.0 + i, 2.0 + i, 0.5, 1.5 + i, 1.0] for i in range(7)], 300)
    assert [b[0] for b in five] == [base, base + 300]
    assert five[0] == [base, 1.0, 6.0, 0.5, 5.5, 5.0]


def test_swissquote_best_bbo():
    xau = best_bbo(sample("swissquote_xau.json"))
    assert xau["profile"] == "prime" and xau["bid"] < xau["ask"] and xau["ts"] > 1.7e9
    xag = best_bbo(sample("swissquote_xag.json"))
    assert xag["profile"] == "prime" and 1 < xag["mid"] < 1000
    assert best_bbo([{"spreadProfilePrices": [{"spreadProfile": "elite", "bid": 2, "ask": 3}]}])["profile"] == "elite"
    assert best_bbo({"oops": 1}) is None and best_bbo([{"spreadProfilePrices": [{"bid": 0, "ask": 1}]}]) is None


def test_precious_bars_and_quote(mock):
    p = local(PreciousSpot(), mock)
    day = past_weekday()
    path = f"/datafeed/XAUUSD/{day.year:04d}/{day.month - 1:02d}/{day.day:02d}"         # 月份从 0 开始
    recs = [(60 * i, 2650000 + i * 100, 2650050 + i * 100, 2649900 + i * 100, 2650200 + i * 100, 1.0) for i in range(10)]
    mock.add(f"{path}/BID_candles_min_1.bi5", bi5(recs), headers={"Content-Type": "application/octet-stream"})
    mock.add(f"{path}/ASK_candles_min_1.bi5", bi5([(s, o + 300, c + 300, lo + 300, h + 300, v)
                                                   for s, o, c, lo, h, v in recs]),
             headers={"Content-Type": "application/octet-stream"})
    start = int(day.timestamp())
    out = p.bars(Config(p), "XAU/USD", "1m", start, start + 600)
    assert out["code"] == "XAUUSD" and len(out["bars"]) == 10 and out["bars"][0][1] == 2650.15
    again = p.bars(Config(p), "XAUUSD", "5m", start, start + 600)          # 过去的日子的文件留在内存里，不再取
    assert len(again["bars"]) == 2 and len(mock.requests) == 2
    mock.add("/public-quotes/bboquotes/instrument/XAU/USD", sample("swissquote_xau.json"))
    q = p.quote(Config(p), ["XAUUSD", "XAGUSD"])
    assert q[0]["price"] and q[0]["bid"] < q[0]["ask"] and q[0]["source_detail"] == "Swissquote"
    assert q[1]["price"] is None and q[1]["error"]
    with pytest.raises(ProviderError, match="XAUUSD"):
        p.bars(Config(p), "XPTUSD", "1m", start, start + 600)
    today = int(datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    out = p.bars(Config(p), "XAUUSD", "1m", today, today + 3600)
    assert out["bars"] == [] and any("今天" in n for n in out["notes"])     # 当天的文件不去取


def test_precious_test_reports_parts(mock):
    p = local(PreciousSpot(), mock)
    mock.add("/public-quotes/bboquotes/instrument/XAU/USD", sample("swissquote_xau.json"))
    r = p.test(Config(p))                                                   # Dukascopy 那边 404：部分能用
    assert r["ok"] is False and r["partial"] and [x["ok"] for x in r["parts"]] == [True, False]


# ------------------------------------------------------------ CoinGecko ----

def test_coingecko_quote_top_and_key_header(mock):
    cg = local(CoinGecko(), mock)
    mock.add("/api/v3/coins/markets", sample("coingecko_markets.json"))
    mock.add("/api/v3/simple/price", sample("coingecko_simple.json"))
    rows = cg.quote(Config(cg), ["BTC", "ethereum"])
    assert rows[0]["code"] == "bitcoin" and rows[0]["rank"] == 1 and rows[0]["market_cap"] > 1e11
    assert rows[1]["code"] == "ethereum" and rows[1]["change_basis"] == "24 小时"
    assert all("x-cg-demo-api-key" not in r["headers"] for r in mock.requests)
    top = cg.top(Config(cg), 5)
    assert [c["rank"] for c in top["coins"]] == [1, 2, 3, 4, 5] and top["attribution"] == "Data provided by CoinGecko"
    assert mock.paths().count("/api/v3/coins/markets") == 1                # 6 分钟内用上次的
    key = "CG-test-key-0001"
    cfg = Config(cg, {}, {"demo_key": key})
    assert cg.test(cfg)["ok"]
    last = mock.requests[-1]
    assert last["headers"]["x-cg-demo-api-key"] == key and key not in last["raw"]       # 密钥只在请求头里
    with pytest.raises(ProviderError, match="找不到"):
        cg.resolve(Config(cg), "^ZZZ")


def test_coingecko_series(mock):
    cg = local(CoinGecko(), mock)
    mock.add("/api/v3/coins/bitcoin/market_chart", {"prices": [[1796688000000, 47000.0], [1796774400000, 47500.0]],
                                                    "market_caps": [[1796688000000, 9.4e11], [1796774400000, 9.5e11]],
                                                    "total_volumes": [[1796688000000, 3e10], [1796774400000, 3.1e10]]})
    out = cg.series(Config(cg), "bitcoin", 2)
    assert out["rows"] == [[1796688000, 47000.0, 9.4e11, 3e10], [1796774400, 47500.0, 9.5e11, 3.1e10]]
    assert mock.requests[-1]["query"]["interval"] == ["daily"]


# ------------------------------------------------------------ 发请求的规矩 ----

def test_request_rules(mock):
    y = local(Yahoo(), mock)
    cfg = Config(y)
    with pytest.raises(ProviderError, match="不是这家登记的主机"):
        y.request(cfg, "GET", "https://example.com/v8/finance/chart/AAPL")
    y.hosts = ("example.com",)
    with pytest.raises(ProviderError, match="https"):
        y.request(cfg, "GET", "http://example.com/x")
    local(y, mock)
    mock.add("/v8/finance/chart/REDIR", b"", status=302, headers={"Location": f"{mock.url}/elsewhere"})
    with pytest.raises(UpstreamError, match="跳转"):
        y.bars(cfg, "REDIR", "1d", 0, int(time.time()))
    assert "/elsewhere" not in mock.paths()                                 # 不跟过去
    mock.add("/v8/finance/chart/LIMIT", {"error": "Too Many Requests"}, status=429)
    before = len(mock.requests)
    with pytest.raises(UpstreamError, match="429"):
        y.bars(cfg, "LIMIT", "1d", 0, int(time.time()))
    sent = mock.requests[before:]
    # 被限流就停在那里：只发这一次，不重试，不先去别处握手，也不换个请求头再试（界线写在 yahoo.py 的 USER_AGENT 上面）
    assert [r["path"] for r in sent] == ["/v8/finance/chart/LIMIT"]
    assert sent[0]["headers"]["user-agent"] == YAHOO_AGENT and "cookie" not in sent[0]["headers"]
    assert y._session.trust_env is False                                    # 不用环境变量里的代理和凭据


def test_every_provider_declares_itself():
    for p in create_all():
        d = p.describe()
        assert d["id"] and d["name"] and d["kind"] in ("public", "key", "local") and d["provides"] and d["verified"]
        assert set(d["intervals"]) <= {"1m", "5m", "15m", "1h", "1d"}
        assert all(h and "/" not in h for h in d["hosts"])
        no_recommending(json.dumps(d, ensure_ascii=False))


# ------------------------------------------------------------ 保存设置和密钥 ----

class FakeKeyed(Provider):
    id = "fake"
    name = "假数据源"
    kind = "key"
    markets = ("US",)
    provides = ("测试用",)
    intervals = ("1d",)
    quotes = True
    verified = "测试用"
    fields = (Field("token", "密钥", kind="secret", required=True),
              Field("rpm", "每分钟请求数", kind="number", default=0, min=0, max=10000),
              Field("plan", "套餐", kind="select", default="free", options=(("free", "免费"), ("pro", "付费"))))

    def __init__(self):
        super().__init__()
        self.calls = 0

    def test(self, cfg):
        return {"ok": True, "message": f"能用，密钥 {len(cfg.secret('token'))} 位"}

    def quote(self, cfg, symbols):
        self.calls += 1
        cfg.secret("token")
        return [{"symbol": s, "price": 1.0} for s in symbols]

    def bars(self, cfg, symbol, interval, start, end):
        self.calls += 1
        return make_bars(self, symbol, symbol, interval, [[start, 1, 2, 0.5, 1.5, 10]], adjust="none")


def test_hub_settings_secrets_and_file(tmp_path):
    hub = Hub(tmp_path, [FakeKeyed()])
    v = hub.view("fake")
    assert v["enabled"] is False and v["secrets_set"] == {"token": False} and v["missing"] == ["密钥"]
    assert v["settings"] == {"rpm": 0, "plan": "free"} and not v["ready"]
    with pytest.raises(ProviderInputError, match="还没打开"):
        hub.quote("fake", ["AAPL"])
    secret = "sk-test-abcdef123456"
    v = hub.update("fake", enabled=True, settings={"rpm": "120", "plan": "pro"}, secrets={"token": secret})
    assert v["ready"] and v["secrets_set"] == {"token": True} and v["settings"] == {"rpm": 120, "plan": "pro"}
    assert secret not in json.dumps(v) and secret not in json.dumps(hub.overview())
    path = tmp_path / "market_sources.json"
    if os.name == "posix":                                                  # 权限位只在 POSIX 系统上有意义
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert secret in path.read_text(encoding="utf-8")
    t = hub.test("fake")
    assert t["ok"] and hub.view("fake")["last_test"]["ok"]
    hub.update("fake", secrets={"token": ""})                               # 空着 = 不改
    assert hub.config("fake").secret("token") == secret and hub.view("fake")["last_test"]["ok"]
    hub.update("fake", secrets={"token": "sk-other"})                       # 换了密钥，上次的测试作废
    assert hub.view("fake")["last_test"] is None
    for bad in ({"settings": {"nope": 1}}, {"settings": {"token": "x"}}, {"secrets": {"plan": "x"}},
                {"settings": {"rpm": 99999}}, {"settings": {"plan": "gold"}}, {"secrets": {"token": "a b"}},
                {"clear": ["nope"]}):
        with pytest.raises(ValueError):
            hub.update("fake", **bad)
    assert hub.config("fake").secret("token") == "sk-other"                 # 校验没过的一项也没改
    hub2 = Hub(tmp_path, [FakeKeyed()])                                     # 重启以后还在
    assert hub2.view("fake")["enabled"] and hub2.config("fake").get("plan") == "pro"
    hub2.update("fake", clear=["token"])
    assert hub2.view("fake")["missing"] == ["密钥"]
    with pytest.raises(ProviderInputError, match="还缺"):
        hub2.quote("fake", ["AAPL"])
    path.write_text("{oops")
    assert Hub(tmp_path, [FakeKeyed()]).view("fake")["enabled"] is False     # 文件坏了当没有


def test_hub_cache_and_errors(tmp_path):
    fake = FakeKeyed()
    hub = Hub(tmp_path, [fake])
    hub.update("fake", enabled=True, secrets={"token": "k1"})
    a = hub.quote("fake", ["AAPL", "MSFT"])
    b = hub.quote("fake", ["AAPL", "MSFT"])
    assert a == b and fake.calls == 1
    hub.bars("fake", "AAPL", "1d", count=10)
    with pytest.raises(ProviderInputError, match="只有"):
        hub.bars("fake", "AAPL", "5m")
    with pytest.raises(ProviderInputError, match="周期"):
        hub.bars("fake", "AAPL", "2h")
    hub.update("fake", secrets={"token": "k2"})                             # 换了密钥，缓存也作废
    hub.quote("fake", ["AAPL", "MSFT"])
    assert fake.calls == 3

    def down(cfg, symbols):
        raise UpstreamError("假数据源连不上")
    fake.quote = down
    with pytest.raises(DataError, match="连不上"):                         # 对方的问题 → 502
        hub.quote("fake", ["X"])

    def bad(cfg, symbols):
        raise ProviderError("代码不对")
    fake.quote = bad
    with pytest.raises(ProviderInputError, match="代码不对"):              # 填的不对 → 400
        hub.quote("fake", ["Y"])


# ------------------------------------------------------------ 接口和助手工具 ----

def test_provider_endpoints(client, mock):
    hub = client.app.state.market["providers"]
    local(hub.providers["coingecko"], mock)
    mock.add("/api/v3/simple/price", sample("coingecko_simple.json"))
    mock.add("/api/v3/coins/markets", sample("coingecko_markets.json"))
    data = client.get("/api/market/providers").json()
    ids = [p["id"] for p in data["providers"]]
    assert ids[:3] == ["yahoo", "precious", "coingecko"]
    assert all(p["enabled"] is False for p in data["providers"])            # 默认都关着
    assert client.get("/api/market/providers/coingecko/quote", params={"symbols": "bitcoin"}).status_code == 400
    assert not mock.requests                                                # 没打开时一个请求都不发
    r = client.post("/api/market/providers/coingecko/test")
    assert r.status_code == 200 and r.json()["ok"] and r.json()["provider"]["last_test"]["ok"]
    key = "CG-demo-secret-42"
    r = client.put("/api/market/providers/coingecko", json={"enabled": True, "secrets": {"demo_key": key}})
    assert r.status_code == 200 and r.json()["secrets_set"] == {"demo_key": True} and key not in r.text
    assert key not in client.get("/api/market/providers").text
    r = client.get("/api/market/providers/coingecko/quote", params={"symbols": "bitcoin,ethereum"})
    assert r.status_code == 200 and [q["code"] for q in r.json()["quotes"]] == ["bitcoin", "ethereum"]
    assert mock.requests[-1]["headers"]["x-cg-demo-api-key"] == key
    r = client.get("/api/market/providers/coingecko/top", params={"limit": 3})
    assert [c["id"] for c in r.json()["coins"]] == ["bitcoin", "ethereum", "tether"]
    assert client.put("/api/market/providers/nope", json={"enabled": True}).status_code == 404
    assert client.put("/api/market/providers/coingecko", json={"settings": {"x": 1}}).status_code == 400
    r = client.get("/api/market/providers/coingecko/bars", params={"symbol": "bitcoin", "interval": "1d"})
    assert r.status_code == 400 and "只有" in r.json()["error"]


def test_provider_tools(client, mock):
    hub = client.app.state.market["providers"]
    local(hub.providers["yahoo"], mock)
    tools = {t["name"]: t for t in market_api._tools(client.app.state.market["watchlists"],
                                                     client.app.state.market["recorder"], hub)}
    bars, quote = tools["market_provider_bars"], tools["market_provider_quote"]
    assert bars["effects"] == ["read"] and quote["effects"] == ["read"]
    assert "yahoo" in bars["input_schema"]["properties"]["source"]["enum"]
    for t in (bars, quote):
        no_recommending(t["title"] + t["description"])
    with pytest.raises(ValueError, match="还没打开"):
        bars["handler"]({"source": "yahoo", "symbol": "AAPL"})
    now = int(time.time())
    mock.add("/v8/finance/chart/AAPL", yahoo_chart([now - 86400 * 2, now - 86400], [10.0, 11.0]))
    hub.update("yahoo", enabled=True)
    out = bars["handler"]({"source": "yahoo", "symbol": "AAPL", "interval": "1d", "count": 5})
    assert [b[4] for b in out["bars"]] == [10.0, 11.0]


def test_precious_errors_name_the_source(mock):
    p = local(PreciousSpot(), mock)
    p.label_for = lambda host: "Dukascopy"                                  # 模拟服务的主机是 127.0.0.1，这里指定
    day = past_weekday()
    path = f"/datafeed/XAUUSD/{day.year:04d}/{day.month - 1:02d}/{day.day:02d}/BID_candles_min_1.bi5"
    mock.add(path, b"", status=503)
    with pytest.raises(UpstreamError, match="Dukascopy 回了 HTTP 503"):           # 西文名后面空一格
        p.bars(Config(p), "XAUUSD", "1m", int(day.timestamp()), int(day.timestamp()) + 600)
    assert PreciousSpot().label_for("datafeed.dukascopy.com") == "Dukascopy"
    assert PreciousSpot().label_for("forex-data-feed.swissquote.com") == "Swissquote"
