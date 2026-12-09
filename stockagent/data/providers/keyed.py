"""要自己密钥的四家：Tushare Pro、Alpaca、Sharadar（Nasdaq Data Link）、Databento。

接口照各家的官方文档和官方客户端，以及 TalyxTerminal（Apache-2.0）对应数据源开头写的实测结论（2026-12-09 查），代码是自己写的。
这台电脑上没有任何一家的真实密钥（也不该替用户注册、填写），所以四家都只用本机的模拟服务验证过；页面上照实写。

密钥放哪：Tushare 在请求体（官方的做法：POST 一个 JSON，里面带 token）；Alpaca 在两个请求头
（APCA-API-KEY-ID、APCA-API-SECRET-KEY）；Nasdaq Data Link 在请求头 x-api-token（官方 Python 客户端就这样发；Talyx 放在
网址参数 api_key 里，这里不这样做，免得密钥出现在网址里）；Databento 用 HTTP Basic 认证（密钥当用户名，密码空着）。
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone

from .base import (Config, Field, NotConfigured, Provider, ProviderError, check_range, make_bars, parse_canonical,
                   raw_code, sp)

_BJ = timezone(timedelta(hours=8))


def rpm_field(default: int, help_text: str) -> Field:
    return Field("rpm", "每分钟最多请求几次", kind="number", default=default, min=1, max=10000, help=help_text)


def _us_ticker(text: str) -> str:
    """美股代码：AAPL、AAPL.US、BRK.B.US 都认，返回 AAPL / BRK.B。"""
    sym = parse_canonical(text)
    if sym is not None:
        if sym.market != "US" or sym.kind == "index":
            raise ProviderError("这一家只有美股个股和 ETF")
        return sym.code
    code = raw_code(text).upper()
    if not code.replace(".", "").replace("-", "").isalnum():
        raise ProviderError(f"「{text[:20]}」不像美股代码")
    return code


def _clipped(asked: int, start: int, notes: list[str], max_days: dict[str, int], interval: str) -> None:
    """check_range 把太长的时间段截短了，就在结果里说一声。"""
    if asked and start > asked:
        notes.append(f"一次最多取 {max_days[interval]} 天，从 {datetime.fromtimestamp(start, timezone.utc):%Y-%m-%d} 起")


def _iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_time(text) -> int:
    """'2026-12-08T14:30:00Z' / '2026-12-08T14:30:00.000000000Z' / 纳秒整数 → unix 秒。"""
    if isinstance(text, (int, float)) or str(text).isdigit():
        n = int(text)
        return n // 1_000_000_000 if n > 10 ** 12 else n
    whole = str(text).replace("Z", "").split(".")[0]
    return int(datetime.fromisoformat(whole).replace(tzinfo=timezone.utc).timestamp())


# ====================================================================== Tushare Pro ====

class Tushare(Provider):
    """官方文档（tushare.pro/document/1?doc_id=130 的 HTTP 接口说明、document/2?doc_id=27 的 daily，2026-12-09 查）：
    每次调用是 POST https://api.tushare.pro，JSON 里带 api_name、token、params、fields；回 {code, msg, data: {fields, items}}，
    code 为 0 才算成功，2002 是权限问题。daily 是 A 股不复权日线（"本接口是未复权行情"），vol 的单位是手、amount 是千元，
    一次最多 6000 行；最低 120 积分可以免费用，每分钟 50 次。Talyx 实测：积分不够回 40203，token 不对回 40101；
    被限流时 msg 里写着"每分钟/每小时/每天最多访问…次"。"""

    id = "tushare"
    name = "Tushare Pro"
    vendor = "Tushare"
    kind = "key"
    markets = ("CN",)
    provides = ("A 股个股的不复权日线（daily 接口；免费的 120 积分就能取）",)
    intervals = ("1d",)
    quotes = False
    base = "https://api.tushare.pro"
    hosts = ("api.tushare.pro",)
    docs = "https://tushare.pro/document/2?doc_id=27"
    verified = "没有真实的 token，只用本机的模拟服务验证过请求的格式和错误码的处理"
    uses = ("数据源页「试一下」取日 K", "助手的「从登记的数据源取 K 线」工具")
    limits = ("只取个股日线：指数、ETF、复权因子要别的接口和更多积分，没有做；免费账号默认每分钟 50 次；"
              "成交量按 1 手 = 100 股换成股")
    min_interval = 0.2
    code_help = "A 股代码：600519.SH、000001.SZ（也可以只写 6 位数字）"
    fields = (Field("token", "Tushare token", kind="secret", required=True, max_length=100,
                    help="在 tushare.pro 个人主页「接口 TOKEN」里复制"),
              rpm_field(50, "免费账号 50；积分多的账号可以调高"))

    _MAX_DAYS = {"1d": 20 * 365}                             # daily 一次最多 6000 行，20 年的交易日不到 5000 天

    def _call(self, cfg: Config, api: str, params: dict, fields: str = "") -> tuple[list[str], list[list]]:
        body = {"api_name": api, "token": cfg.secret("token"), "params": params, "fields": fields}
        resp = self.request(cfg, "POST", self.base, json=body, timeout=30)
        try:
            data = resp.json()
        except ValueError:
            raise self.upstream("Tushare 回的不是 JSON") from None
        code = data.get("code") if isinstance(data, dict) else None
        if str(code) != "0":
            msg = str((data or {}).get("msg") or "")[:200]
            if str(code) in ("40101", "-2001") or "token" in msg.lower():
                self.note_failure(f"Tushare 说 token 不对（{code}）")
                raise NotConfigured(f"Tushare 说 token 不对（{code}：{msg}）：在数据源页重新填")
            if any(w in msg for w in ("每分钟", "每小时", "每天")):    # 限流也回 40203，先按文字认（Talyx 也是这样）
                raise self.upstream(f"Tushare 说访问太频繁：{msg}")
            if str(code) in ("40203", "2002"):                   # 文档：2002 是权限问题；Talyx 实测积分不够回 40203
                self.note_failure(f"Tushare 说积分不够（{code}）")
                raise ProviderError(f"Tushare 说这个账号的积分不够用 {api} 接口（{code}：{msg}）")
            raise self.upstream(f"Tushare 回了错误 {code}：{msg}")
        d = data.get("data") or {}
        return list(d.get("fields") or []), list(d.get("items") or [])

    @staticmethod
    def code(text: str) -> str:
        sym = parse_canonical(text)
        if sym is None:
            t = (text or "").strip()
            if t.isdigit() and len(t) == 6:
                from ...markets import parse_symbol
                sym = parse_symbol(t)
        if sym is None or sym.market != "CN":
            raise ProviderError("Tushare 这里只取 A 股：写 600519.SH 或 6 位代码")
        if sym.kind != "stock":
            raise ProviderError("Tushare 这里只取个股日线（daily 接口）；指数、ETF 要别的接口和积分，没有做")
        return sym.canonical

    def bars(self, cfg: Config, symbol: str, interval: str, start: int, end: int) -> dict:
        code = self.code(symbol)
        asked, notes = start, ["不复权；日 K 的时间是那天北京时间 0 点", "成交量按 1 手 = 100 股换成了股"]
        start, end = check_range(self, interval, start, end, self._MAX_DAYS)
        _clipped(asked, start, notes, self._MAX_DAYS, interval)
        day = lambda ts: datetime.fromtimestamp(ts, _BJ).strftime("%Y%m%d")  # noqa: E731
        fields, items = self._call(cfg, "daily", {"ts_code": code, "start_date": day(start), "end_date": day(end - 1)})
        try:
            ix = {k: fields.index(k) for k in ("trade_date", "open", "high", "low", "close", "vol")}
        except ValueError:
            raise self.upstream("Tushare 的日线少了字段") from None
        rows = []
        for it in items:
            d = datetime.strptime(str(it[ix["trade_date"]]), "%Y%m%d").replace(tzinfo=_BJ)
            vol = it[ix["vol"]]
            rows.append([int(d.timestamp()), it[ix["open"]], it[ix["high"]], it[ix["low"]], it[ix["close"]],
                         round(float(vol) * 100) if vol is not None else 0])
        return make_bars(self, code, code, interval, rows, adjust="none", notes=notes)

    def test(self, cfg: Config) -> dict:
        t0 = time.monotonic()
        now = int(time.time())
        out = self.bars(cfg, "000001.SZ", "1d", now - 20 * 86400, now)
        if not out["bars"]:
            raise ProviderError("Tushare 回了，但最近 20 天没有平安银行的日线")
        last = out["bars"][-1]
        when = datetime.fromtimestamp(last[0], _BJ).strftime("%Y-%m-%d")
        return {"ok": True, "message": f"能用，000001.SZ {when} 收盘 {last[4]}，用了 {int((time.monotonic() - t0) * 1000)} 毫秒"}


# ====================================================================== Alpaca ====

class Alpaca(Provider):
    """官方文档 docs.alpaca.markets/reference/stockbars（2026-12-09 查）：GET data.alpaca.markets/v2/stocks/bars，请求头带
    APCA-API-KEY-ID 和 APCA-API-SECRET-KEY；参数 symbols、timeframe（1Min/5Min/15Min/1Day…）、start、end（RFC 3339）、
    limit（最多 10000，按全部代码合计）、adjustment（raw 默认 / split / dividend / spin-off / all）、feed（sip 默认 / iex …）、
    page_token；回 {bars: {代码: [{t,o,h,l,c,v}]}, next_page_token}；套餐不含的数据回 403。Talyx 用免费密钥实测过：
    免费账号能取 2016 年起的 SIP 历史，最近 15 分钟取不到；分钟 K 线含盘前盘后；1 小时 K 线按整点（UTC）对齐、
    不按开盘时间，所以这里不给 1 小时。"""

    id = "alpaca"
    name = "Alpaca"
    vendor = "Alpaca Markets"
    kind = "key"
    markets = ("US",)
    provides = ("美股个股和 ETF 的 K 线：1、5、15 分钟和日线，2016 年起",)
    intervals = ("1m", "5m", "15m", "1d")
    quotes = False
    base = "https://data.alpaca.markets"
    hosts = ("data.alpaca.markets",)
    docs = "https://docs.alpaca.markets/reference/stockbars"
    verified = "没有真实的密钥，只用本机的模拟服务验证过请求头、翻页和解析"
    uses = ("数据源页「试一下」取 K 线", "助手的「从登记的数据源取 K 线」工具")
    limits = ("免费账号最近 15 分钟的取不到（SIP 数据）；分钟 K 线含盘前盘后；不给 1 小时 K 线（整点对齐，不按开盘时间）；"
              "分钟级一次最多 7~90 天；免费账号每分钟 200 次")
    min_interval = 0.3
    code_help = "美股代码：AAPL、MSFT、SPY（也可以写 AAPL.US）"
    fields = (Field("key_id", "API Key ID", kind="secret", required=True, max_length=100,
                    help="Alpaca 账户页面「API Keys」里生成，两段都要填"),
              Field("secret_key", "Secret Key", kind="secret", required=True, max_length=200),
              Field("feed", "数据来源", kind="select", default="sip",
                    options=(("sip", "SIP（全市场汇总）"), ("iex", "IEX（只有 IEX 一家交易所）"))),
              Field("adjustment", "复权", kind="select", default="split",
                    options=(("raw", "不复权"), ("split", "按拆股调整"), ("all", "拆股和分红都调整"))),
              rpm_field(200, "免费账号 200"))

    _TIMEFRAME = {"1m": "1Min", "5m": "5Min", "15m": "15Min", "1d": "1Day"}
    _MAX_DAYS = {"1m": 7, "5m": 30, "15m": 90, "1d": 40 * 365}
    _FIRST = int(datetime(2016, 1, 4, tzinfo=timezone.utc).timestamp())
    _PAGES = 10

    def _headers(self, cfg: Config) -> dict:
        return {"APCA-API-KEY-ID": cfg.secret("key_id"), "APCA-API-SECRET-KEY": cfg.secret("secret_key")}

    def http_error(self, resp) -> str:
        msg = super().http_error(resp)
        try:
            detail = resp.json().get("message")
        except (ValueError, AttributeError):
            detail = None
        return f"{msg}：{str(detail)[:120]}" if detail else msg

    def bars(self, cfg: Config, symbol: str, interval: str, start: int, end: int) -> dict:
        code = _us_ticker(symbol)
        asked, notes = start, []
        start, end = check_range(self, interval, start, end, self._MAX_DAYS)
        _clipped(asked, start, notes, self._MAX_DAYS, interval)
        feed = cfg.get("feed") or "sip"
        if feed == "sip":
            latest = int(time.time()) - 15 * 60
            if end > latest:
                end = latest
                notes.append("免费账号最近 15 分钟的 SIP 数据取不到，截到 15 分钟前")
        if start < self._FIRST:
            start = self._FIRST
        if start >= end:
            raise ProviderError("这段时间 Alpaca 没有数据（免费账号从 2016-01-04 起，最近 15 分钟取不到）")
        params = {"symbols": code, "timeframe": self._TIMEFRAME[interval], "start": _iso(start), "end": _iso(end),
                  "limit": 10000, "adjustment": cfg.get("adjustment") or "split", "feed": feed}
        rows: list[list] = []
        token = None
        for _ in range(self._PAGES):
            if token:
                params["page_token"] = token
            resp = self.request(cfg, "GET", f"{self.base}/v2/stocks/bars", params=params, headers=self._headers(cfg),
                                timeout=30)
            try:
                data = resp.json()
            except ValueError:
                raise self.upstream("Alpaca 回的不是 JSON") from None
            for b in ((data.get("bars") or {}).get(code) or []):
                rows.append([_parse_time(b["t"]), b.get("o"), b.get("h"), b.get("l"), b.get("c"), b.get("v")])
            token = data.get("next_page_token")
            if not token:
                break
        else:
            notes.append(f"数据太多，只取了前 {self._PAGES} 页")
        adjust = {"raw": "none", "split": "split", "all": "all"}.get(cfg.get("adjustment") or "split", "split")
        notes.append({"none": "不复权", "split": "按拆股调整，分红没有调整", "all": "拆股和分红都调整过"}[adjust])
        notes.append("日 K 的时间是纽约 0 点" if interval == "1d" else "分钟 K 线含盘前盘后；时间是每根开始的时刻")
        return make_bars(self, code, code, interval, rows, adjust=adjust, notes=notes)

    def test(self, cfg: Config) -> dict:
        t0 = time.monotonic()
        now = int(time.time())
        out = self.bars(cfg, "AAPL", "1d", now - 15 * 86400, now)
        if not out["bars"]:
            raise ProviderError("Alpaca 回了，但最近 15 天没有 AAPL 的日线")
        last = out["bars"][-1]
        return {"ok": True, "message": f"能用，AAPL 最近一根日线收盘 {last[4]}，用了 {int((time.monotonic() - t0) * 1000)} 毫秒"}


# ====================================================================== Sharadar ====

class Sharadar(Provider):
    """Nasdaq Data Link 的 Sharadar 美股日线（SHARADAR/SEP 表）：GET data.nasdaq.com/api/v3/datatables/SHARADAR/SEP.json，
    参数 ticker、date.gte、date.lte、qopts.cursor_id（翻页），请求头 x-api-token（官方 Python 客户端 nasdaq-data-link 的做法）；
    回 {datatable: {data, columns}, meta: {next_cursor_id}}，一页最多 10000 行。价格和成交量按拆股调整过（分红没有），
    closeunadj 是当时的收盘价。含已退市的股票。免费的 Nasdaq Data Link 账号只能看 2018 年几个月的样例（Talyx 实测 AAPL
    2018-09-04 ~ 2018-12-21），要正式用得买 Sharadar 的订阅。"""

    id = "sharadar"
    name = "Sharadar（Nasdaq Data Link）"
    vendor = "Nasdaq Data Link"
    kind = "key"
    markets = ("US",)
    provides = ("美股日线，1998 年起，含已退市的股票（SHARADAR/SEP 表）",)
    intervals = ("1d",)
    quotes = False
    base = "https://data.nasdaq.com/api/v3/datatables/SHARADAR"
    hosts = ("data.nasdaq.com",)
    docs = "https://data.nasdaq.com/databases/SFA"
    verified = "没有真实的密钥，只用本机的模拟服务验证过请求头、翻页和解析"
    uses = ("数据源页「试一下」取日 K", "助手的「从登记的数据源取 K 线」工具")
    limits = ("要买 Sharadar 的订阅；免费账号只有 2018 年几个月的样例（测试就取那一段）；只有日线；"
              "价格按拆股调整过，分红没有调整；每 10 分钟 2000 次")
    min_interval = 0.3
    code_help = "美股代码：AAPL、MSFT（也可以写 AAPL.US）；退市的用它当时的代码"
    fields = (Field("api_key", "Nasdaq Data Link API key", kind="secret", required=True, max_length=100,
                    help="data.nasdaq.com 账户设置里的 API Key"),
              rpm_field(200, "Nasdaq Data Link 每 10 分钟 2000 次，按每分钟 200 次算"))

    _PAGES = 5

    def http_error(self, resp) -> str:
        msg = super().http_error(resp)
        try:
            body = resp.json()
            err = body.get("quandl_error") or body.get("error") or {}
            detail = err.get("message") if isinstance(err, dict) else str(err)
        except (ValueError, AttributeError):
            detail = None
        return f"{msg}：{str(detail)[:120]}" if detail else msg

    def _table(self, cfg: Config, params: dict) -> tuple[list[str], list[list]]:
        headers = {"x-api-token": cfg.secret("api_key"), "accept": "application/json"}
        cols: list[str] = []
        rows: list[list] = []
        cursor = None
        for _ in range(self._PAGES):
            q = dict(params)
            if cursor:
                q["qopts.cursor_id"] = cursor
            resp = self.request(cfg, "GET", f"{self.base}/SEP.json", params=q, headers=headers, timeout=60)
            try:
                data = resp.json()
                table = data["datatable"]
                cols = [c["name"] for c in table["columns"]]
                rows += table["data"]
                cursor = (data.get("meta") or {}).get("next_cursor_id")
            except (ValueError, KeyError, TypeError):
                raise self.upstream("Nasdaq Data Link 回的格式不对") from None
            if not cursor:
                break
        return cols, rows

    def bars(self, cfg: Config, symbol: str, interval: str, start: int, end: int) -> dict:
        code = _us_ticker(symbol)
        start, end = check_range(self, interval, start, end, {})
        day = lambda ts: datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")  # noqa: E731
        cols, data = self._table(cfg, {"ticker": code, "date.gte": day(start), "date.lte": day(end - 1)})
        try:
            ix = {k: cols.index(k) for k in ("date", "open", "high", "low", "close", "volume")}
        except ValueError:
            raise self.upstream("Nasdaq Data Link 的 SEP 表少了字段") from None
        rows = []
        for r in data:
            d = datetime.strptime(str(r[ix["date"]])[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
            rows.append([int(d.timestamp()), r[ix["open"]], r[ix["high"]], r[ix["low"]], r[ix["close"]], r[ix["volume"]]])
        return make_bars(self, code, code, interval, rows, adjust="split",
                         notes=["价格和成交量按拆股调整过，分红没有调整", "日 K 的时间是那天 UTC 0 点"])

    def test(self, cfg: Config) -> dict:
        t0 = time.monotonic()
        # 2018-12 在免费样例的范围里：有订阅的账号、只有样例的账号都取得到
        start = int(datetime(2018, 12, 10, tzinfo=timezone.utc).timestamp())
        out = self.bars(cfg, "AAPL", "1d", start, start + 12 * 86400)
        if not out["bars"]:
            raise ProviderError("Nasdaq Data Link 回了，但没有 AAPL 2018-12 的日线：这个账号可能没有 Sharadar 的权限")
        last = out["bars"][-1]
        when = datetime.fromtimestamp(last[0], timezone.utc).strftime("%Y-%m-%d")
        return {"ok": True, "message": f"能用，AAPL {when} 收盘 {last[4]}（取的是免费样例里的日子），"
                                       f"用了 {int((time.monotonic() - t0) * 1000)} 毫秒"}


# ====================================================================== Databento ====

class Databento(Provider):
    """官方文档 databento.com/docs 和官方客户端 databento-python 的源码（2026-12-09 查）：HTTP Basic 认证，密钥当用户名、
    密码空着；get_range、get_cost 都是 POST 表单（官方客户端 _post(…, basic_auth=True)）；地址 hist.databento.com/v0/ 照 Talyx。timeseries.get_range 用 POST 表单（dataset、symbols、schema、stype_in、start、end、encoding…），
    encoding=json 时一行一条；pretty_px、pretty_ts 让价格和时间写成文字。metadata.get_cost 用同样的参数估计这次要花多少美元
    （不收费），metadata.list_datasets 列出账号能用的数据集（不收费）。按量计费，所以每次取之前先问价，超过设置里的上限就不取；
    测试只调不收费的 list_datasets。数据集照 Talyx 写明的三个：XNAS.ITCH（2018-05-01 起）、EQUS.MINI（2023-03-28 起）、
    EQUS.SUMMARY（2024-07-01 起，只有日线）。"""

    id = "databento"
    name = "Databento"
    vendor = "Databento"
    kind = "key"
    markets = ("US",)
    provides = ("美股 K 线：1 分钟和日线，来自交易所自己的行情（按量计费）",)
    intervals = ("1m", "1d")
    quotes = False
    base = "https://hist.databento.com/v0"
    hosts = ("hist.databento.com",)
    docs = "https://databento.com/docs"
    verified = "没有真实的密钥，只用本机的模拟服务验证过问价、取数和解析"
    uses = ("数据源页「试一下」取 K 线（每次先问价，超过上限不取）",)
    limits = ("按量计费：每次取之前先问价（问价不收费），超过「每次最多花多少美元」就不取；助手不替你取；"
              "1 分钟 K 线一次最多 5 天，日线一次最多 3 年；分钟 K 线含盘前盘后")
    min_interval = 0.5
    code_help = "美股代码：AAPL、MSFT（交易所里的原始代码）"
    fields = (Field("api_key", "Databento API key", kind="secret", required=True, max_length=100,
                    help="Databento 网站「API keys」页面里的密钥（db- 开头）"),
              Field("dataset", "数据集", kind="select", default="XNAS.ITCH",
                    options=(("XNAS.ITCH", "XNAS.ITCH（纳斯达克，2018-05 起）"),
                             ("EQUS.MINI", "EQUS.MINI（美股汇总，2023-03 起）"),
                             ("EQUS.SUMMARY", "EQUS.SUMMARY（只有日线，2024-07 起）"))),
              Field("max_cost", "每次最多花多少美元", kind="number", default=0.5, min=0, max=100,
                    help="每次取数前先问价，估价超过这个数就不取"),
              rpm_field(60, "按量计费的接口，没必要调高"))

    _SCHEMA = {"1m": "ohlcv-1m", "1d": "ohlcv-1d"}
    _MAX_DAYS = {"1m": 5, "1d": 3 * 366}

    def _auth(self, cfg: Config) -> tuple[str, str]:
        return (cfg.secret("api_key"), "")

    def http_error(self, resp) -> str:
        msg = super().http_error(resp)
        try:
            detail = resp.json().get("detail")
        except (ValueError, AttributeError):
            detail = None
        if isinstance(detail, dict):
            detail = detail.get("message")
        return f"{msg}：{str(detail)[:160]}" if detail else msg

    def _params(self, cfg: Config, code: str, interval: str, start: int, end: int) -> dict:
        dataset = cfg.get("dataset") or "XNAS.ITCH"
        if dataset == "EQUS.SUMMARY" and interval != "1d":
            raise ProviderError("EQUS.SUMMARY 只有日线：换个数据集，或者取日 K")
        if interval == "1d":
            start -= start % 86400                          # 日线按 UTC 日，从那天 0 点起
        return {"dataset": dataset, "symbols": code, "schema": self._SCHEMA[interval], "stype_in": "raw_symbol",
                "start": _iso(start), "end": _iso(end)}

    def cost(self, cfg: Config, params: dict) -> float:
        resp = self.request(cfg, "POST", f"{self.base}/metadata.get_cost", data=params, auth=self._auth(cfg), timeout=20)
        try:
            value = json.loads(resp.text.strip() or "0")
            return float(value if isinstance(value, (int, float)) else value.get("cost", 0.0))
        except (ValueError, TypeError, AttributeError):
            raise self.upstream("Databento 的问价回答看不懂") from None

    def bars(self, cfg: Config, symbol: str, interval: str, start: int, end: int) -> dict:
        code = _us_ticker(symbol)
        asked, clip = start, []
        start, end = check_range(self, interval, start, end, self._MAX_DAYS)
        _clipped(asked, start, clip, self._MAX_DAYS, interval)
        end = min(end, int(time.time()))
        params = self._params(cfg, code, interval, start, end)
        price = self.cost(cfg, params)
        cap = float(cfg.get("max_cost") or 0)
        if price > cap:
            raise ProviderError(f"Databento 估计这次要花 {price:.4f} 美元，超过了设置里的上限 {cap:g} 美元，没有取："
                                f"缩短时间段，或者在数据源页调高上限")
        resp = self.request(cfg, "POST", f"{self.base}/timeseries.get_range",
                            data={**params, "encoding": "json", "pretty_px": "true", "pretty_ts": "true"},
                            auth=self._auth(cfg), timeout=120)
        rows = []
        try:
            for line in resp.text.splitlines():
                if not line.strip():
                    continue
                it = json.loads(line)
                rows.append([_parse_time(it["hd"]["ts_event"]), float(it["open"]), float(it["high"]), float(it["low"]),
                             float(it["close"]), float(it["volume"])])
        except (ValueError, KeyError, TypeError):
            raise self.upstream("Databento 回的数据看不懂") from None
        notes = [f"Databento 估计这次花了 {price:.4f} 美元（按量计费）", f"数据集 {params['dataset']}；不复权",
                 "日 K 按 UTC 日" if interval == "1d" else "分钟 K 线含盘前盘后；时间是每根开始的时刻", *clip]
        out = make_bars(self, code, code, interval, rows, adjust="none", notes=notes)
        out["cost_usd"] = price
        return out

    def test(self, cfg: Config) -> dict:
        t0 = time.monotonic()
        resp = self.request(cfg, "GET", f"{self.base}/metadata.list_datasets", auth=self._auth(cfg), timeout=15)
        try:
            names = resp.json()
        except ValueError:
            names = None
        if not isinstance(names, list):
            raise self.upstream("Databento 的数据集列表格式不对")
        dataset = cfg.get("dataset") or "XNAS.ITCH"
        ms = int((time.monotonic() - t0) * 1000)
        if dataset not in names:
            return {"ok": False, "message": f"密钥能用，但 Databento 列出的 {len(names)} 个数据集里没有设置里选的 {dataset}，"
                                            f"用了 {ms} 毫秒"}
        return {"ok": True, "message": f"能用，Databento 列出了 {len(names)} 个数据集，包括设置里选的 {dataset}；"
                                       f"测试只调了不收费的接口，用了 {ms} 毫秒"}


KEYED = (Tushare, Alpaca, Sharadar, Databento)
__all__ = ["KEYED", "Tushare", "Alpaca", "Sharadar", "Databento", "sp"]
