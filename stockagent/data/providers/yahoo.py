"""Yahoo Finance（不要密钥）：美股、港股、A 股的 K 线和延时报价，外加指数、汇率、期货、美债收益率。

Yahoo 没有公开的接口文档。这里照的是 TalyxTerminal（Apache-2.0）yfinance 数据源开头写的实测结论，代码是自己写的：
- 只用 `/v8/finance/chart/{代码}`（不用要 crumb 的 v7 报价接口）；没有一次取多只的 K 线接口；
- 分钟 K 线只能取最近 30 天、每次最多 7 天；5、15 分钟最近 60 天；1 小时最近 730 天；
- 价格和成交量按之后的拆股调整过（分红没有调整，调整分红的在 adjclose 里，这里不用）；数值是 float32 舍入的，取 4 位小数；
- 不认识的代码回 404，或者回一个没有价格的空壳；
- 港股的 1 小时 K 线下午从 :30 开始，和港股自己的时段对不上，所以港股不给 1 小时。
2026-12-08 晚上、12-09 凌晨从这台电脑试，query1 / query2 都回 HTTP 429（带上 fc.yahoo.com 的 cookie 也一样）；12-09 早上
9 点（北京时间）再试，query1 取到了 ^TNX 的报价和 5 天日线（存成 tests/market2_samples/yahoo_chart_tnx_1d.json）。
12-09 上午 10 点前后发现 429 跟着请求头走：同一时刻，带项目共用的那串 Chrome 浏览器的 User-Agent（data/http.py）回 429，
照实写成客户端的（见 USER_AGENT）取到了 ^VIX、^TNX。所以这一家自己设请求头，共用的那串没动。
12-09 中午 leader 照页面的用法又取了 5 次（软件自己的代码、这个请求头）：^VIX 的报价，「测一下」（AAPL 5 天日线），AAPL、00700.HK
各 30 天的日 K，AAPL 3 天的 5 分钟 K 线，都取到了，根数和时刻对得上。A 股代码、汇率、期货，1 分钟、15 分钟、1 小时 K 线还没有
真的取过，那部分的解析是照格式造的样例测的。页面上照实写。
"""

from __future__ import annotations

import time

from .base import Config, Field, Provider, ProviderError, Quote, check_range, make_bars, parse_canonical, raw_code

_INTERVAL = {"1m": "1m", "5m": "5m", "15m": "15m", "1h": "60m", "1d": "1d"}
_DEPTH_DAYS = {"1m": 30, "5m": 60, "15m": 60, "1h": 730}     # 最远能取到多少天以前
_SPAN_DAYS = {"1m": 7, "5m": 59, "15m": 59, "1h": 729}       # 一次最多跨多少天
_US_INDEX = {"DJI": "^DJI", "IXIC": "^IXIC", "INX": "^GSPC", "SPX": "^GSPC", "NDX": "^NDX"}
_HK_INDEX = {"HSI": "^HSI", "HSCEI": "^HSCE"}
QUOTE_MAX = 10
# 请求头里照实说自己是个取数的客户端（"compatible; …" 是客户端、爬虫常用的写法），不冒充浏览器，也不写这个软件和用户的名字。
# 2026-12-09 实测：用项目共用的那串 Chrome 浏览器的 User-Agent（data/http.py），Yahoo 回 429；换成这个，同一时间取到了 ^VIX、^TNX。
# 这一条 leader 12-09 定了留着：照实说自己是什么，不算绕开对方的限制。界线在这里——哪天这个请求头也被回 429，就照实显示
# "被限流"、停在那里（base.request 不重试）：不换别的请求头轮着试，不加 cookie / crumb 握手，不换主机，不模仿浏览器的 TLS 指纹。
# 那些是绕开对方的限制，这个软件不做（tests/test_market2_providers.py 的 test_request_rules 守着"只发一次"）。
USER_AGENT = "Mozilla/5.0 (compatible; market-data-client/1.0)"


def yahoo_code(text: str) -> tuple[str, str]:
    """本软件的代码（600519.SH、00700.HK、AAPL.US、HSI.HK）→ Yahoo 的写法；别的写法（^VIX、GC=F、EURUSD=X、
    600519.SS）原样用。返回 (Yahoo 代码, 市场)，市场是 CN / HK / US，原样用的是空字符串。"""
    sym = parse_canonical(text)
    if sym is None:
        return raw_code(text), ""
    code = sym.code
    if sym.market == "CN":
        if sym.exchange == "BJ":
            raise ProviderError("Yahoo 的北交所代码写法没核对过，没有换算：要试的话直接填 Yahoo 的写法")
        return f"{code}.{'SS' if sym.exchange == 'SH' else 'SZ'}", "CN"
    if sym.market == "HK":
        if not code.isdigit():
            if code not in _HK_INDEX:
                raise ProviderError(f"港股指数 {code} 在 Yahoo 上的写法没核对过：直接填 Yahoo 的写法（比如 ^HSI）")
            return _HK_INDEX[code], "HK"
        return f"{code.lstrip('0').zfill(4)}.HK", "HK"            # 00700 → 0700.HK
    if code in _US_INDEX:
        return _US_INDEX[code], "US"
    return code.replace(".", "-"), "US"                      # BRK.B → BRK-B


class Yahoo(Provider):
    id = "yahoo"
    name = "Yahoo Finance"
    vendor = "Yahoo"
    kind = "public"
    markets = ("US", "HK", "CN", "INDEX", "FX", "FUTURES", "RATES")
    provides = ("美股、港股、A 股的 K 线和延时报价",
                "指数、汇率、期货、美债收益率（^VIX、^TNX、EURUSD=X、GC=F 这类代码）")
    intervals = ("1m", "5m", "15m", "1h", "1d")
    quotes = True
    base = "https://query2.finance.yahoo.com"
    hosts = ("query2.finance.yahoo.com",)
    docs = "Yahoo 没有公开文档；照 TalyxTerminal（Apache-2.0）yfinance 数据源的实测说明，用 /v8/finance/chart"
    verified = ("2026-12-09 从这台电脑取到过 ^VIX、^TNX 的报价和日线，AAPL、00700.HK 的日 K，AAPL 的 5 分钟 K 线"
                "（请求头冒充浏览器时它回 HTTP 429，照实写成客户端以后取到的）；"
                "A 股代码、汇率、期货和 1 分钟、15 分钟、1 小时 K 线没有真的取过")
    uses = ("看板全球页的「波动率」「利率」两组", "数据源页「试一下」取 K 线和报价", "助手的「从登记的数据源取 K 线 / 查报价」两个工具")
    limits = ("非官方接口，随时可能改或限流；分钟 K 线只能取最近 30 天（一次 7 天），5、15 分钟最近 60 天，1 小时最近 730 天；"
              "价格按之后的拆股调整过，分红没有调整；港股不给 1 小时 K 线（Yahoo 的时段和港股对不上）；报价是延时的")
    min_interval = 0.5
    code_help = "本软件的写法（AAPL、00700.HK、600519.SH）会自动换算；指数、汇率、期货填 Yahoo 的写法：^VIX、^TNX、EURUSD=X、GC=F"
    fields = ()

    def __init__(self):
        super().__init__()
        self._session.headers["User-Agent"] = USER_AGENT

    def _chart(self, cfg: Config, code: str, params: dict) -> dict:
        resp = self.request(cfg, "GET", f"{self.base}/v8/finance/chart/{code}", params=params, accept=(404,))
        try:
            body = resp.json()
        except ValueError:
            raise self.upstream(f"Yahoo 回的不是 JSON（HTTP {resp.status_code}）") from None
        chart = body.get("chart") if isinstance(body, dict) else None
        err = (chart or {}).get("error")
        if resp.status_code == 404 or err:
            desc = (err or {}).get("description") if isinstance(err, dict) else None
            msg = f"Yahoo 没有 {code}" + (f"：{desc}" if desc else "")
            self.note_failure(msg)
            raise ProviderError(msg)
        result = ((chart or {}).get("result") or [None])[0]
        if not isinstance(result, dict):
            msg = f"Yahoo 没给 {code} 的数据"
            self.note_failure(msg)
            raise ProviderError(msg)
        return result

    @staticmethod
    def _rows(result: dict) -> list[list]:
        stamps = result.get("timestamp") or []
        q = ((result.get("indicators") or {}).get("quote") or [{}])[0] or {}
        cols = [q.get(k) or [] for k in ("open", "high", "low", "close", "volume")]
        rows = []
        for i, ts in enumerate(stamps):
            vals = [c[i] if i < len(c) else None for c in cols]
            if vals[3] is None:
                continue
            o, h, lo, c, v = vals
            rows.append([int(ts), _r(o if o is not None else c), _r(h if h is not None else c),
                         _r(lo if lo is not None else c), _r(c), v or 0])
        return rows

    def test(self, cfg: Config) -> dict:
        t0 = time.monotonic()
        result = self._chart(cfg, "AAPL", {"range": "5d", "interval": "1d"})
        meta = result.get("meta") or {}
        price = meta.get("regularMarketPrice")
        if price is None:
            raise ProviderError("Yahoo 回了 AAPL 的数据，但里面没有价格")
        ms = int((time.monotonic() - t0) * 1000)
        return {"ok": True, "message": f"能用，AAPL 最近价 {_r(price)} 美元，用了 {ms} 毫秒"}

    def quote(self, cfg: Config, symbols: list[str]) -> list[dict]:
        if len(symbols) > QUOTE_MAX:
            raise ProviderError(f"Yahoo 一次最多查 {QUOTE_MAX} 个（它没有一次查多只的接口，要一只一只地取）")
        out = []
        for text in symbols:
            code, _market = yahoo_code(text)
            try:
                result = self._chart(cfg, code, {"range": "1d", "interval": "1d"})
            except ProviderError as exc:
                out.append({"symbol": text, "code": code, "price": None, "error": str(exc)})
                continue
            meta = result.get("meta") or {}
            price = meta.get("regularMarketPrice")
            # range=1d 时 chartPreviousClose 就是上一个交易日的收盘价（Talyx 的报价也这样取）
            prev = meta.get("previousClose") if meta.get("previousClose") is not None else meta.get("chartPreviousClose")
            pct = round((price / prev - 1) * 100, 2) if price is not None and prev else None
            out.append(Quote(symbol=text, code=code, price=_r(price) if price is not None else None,
                             prev_close=_r(prev) if prev else None, change_pct=pct,
                             time=meta.get("regularMarketTime"), currency=str(meta.get("currency") or ""),
                             name=str(meta.get("shortName") or meta.get("longName") or ""),
                             extra={"delayed": True, "exchange_timezone": meta.get("exchangeTimezoneName")}).view())
        return out

    def bars(self, cfg: Config, symbol: str, interval: str, start: int, end: int) -> dict:
        code, market = yahoo_code(symbol)
        if interval == "1h" and market == "HK":
            raise ProviderError("Yahoo 的港股 1 小时 K 线下午从半点开始，和港股的时段对不上，没有提供：用 15 分钟或日 K")
        notes = []
        now = int(time.time())
        if interval == "1d":
            start, end = check_range(self, interval, start, end, {})
        else:
            start, end = check_range(self, interval, start, end, {interval: _SPAN_DAYS[interval]})
            earliest = now - _DEPTH_DAYS[interval] * 86400 + 3600
            if start < earliest:
                if end <= earliest:
                    raise ProviderError(f"Yahoo 的 {interval} K 线只能取最近 {_DEPTH_DAYS[interval]} 天")
                start = earliest
                notes.append(f"Yahoo 的 {interval} K 线只能取最近 {_DEPTH_DAYS[interval]} 天，更早的没有")
        result = self._chart(cfg, code, {"period1": start, "period2": max(end, start + 60),
                                         "interval": _INTERVAL[interval]})
        rows = [r for r in self._rows(result) if start <= r[0] < end or interval == "1d"]
        if interval != "1d" and rows and rows[-1][0] % 60:
            rows.pop()                     # 盘中最后一行是最新成交（带秒，比如 17:37:22），不是一根完整的 K 线
        notes.append("价格按之后的拆股调整过，分红没有调整")
        if interval == "1d":
            notes.append("日 K 的时间是那天开盘的时刻；今天的这根在收盘前还会变")
        else:
            notes.append("收盘竞价那一笔 Yahoo 单独给一行（美股 16:00、港股 16:08），原样保留")
        meta = result.get("meta") or {}
        out = make_bars(self, symbol, code, interval, rows, adjust="split", notes=notes)
        out["exchange_timezone"] = meta.get("exchangeTimezoneName")
        out["currency"] = meta.get("currency")
        return out


def _r(value) -> float:
    return round(float(value), 4)
