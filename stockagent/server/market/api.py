"""行情模块的路由：/api/market/…（挂法见 server/registry.py 开头的说明）。

市场总览、事件日历、多个自选表、公式选股、分钟 K 线、加密货币、数据源，订单流（录制、按 K 线聚合、盘口）。
全部只读行情，没有任何交易能力。
"""

from __future__ import annotations

import threading
import time
from typing import Optional

from urllib.parse import quote

from fastapi import HTTPException, Query
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from ...data import crypto as crypto_src
from ...data import health
from ...data import service as ds
from ...data import futures, tencent
from ...data.http import DataError
from ...markets import MARKET_TZ, SymbolError, parse_symbol
from ..app import list_field, opt_list_field
from . import board_extras
from . import events as events_mod
from . import formula as formula_mod
from . import orderflow
from . import overview as ov
from . import providers as providers_mod
from . import sources as sources_mod
from . import watch_io
from .db import MAX_ITEMS, MarketDB
from .watchlists import NotFound, WatchlistError, Watchlists

HEALTH_KEY = "health"
CRYPTO_TTL = 30.0

_BAD_REQUEST = (ov.OverviewError, events_mod.EventsError, WatchlistError, formula_mod.FormulaError,
                sources_mod.SourceError, ValueError)


def guard(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except NotFound as exc:
        raise HTTPException(404, str(exc)) from None
    except SymbolError:
        raise
    except DataError:
        raise
    except _BAD_REQUEST as exc:
        raise HTTPException(400, str(exc)) from None


# ------------------------------------------------------------ 请求体 ----

class RecordBody(BaseModel):
    symbol: str = Field(..., max_length=20)
    book: bool = True                       # 加密货币：要不要每分钟存一次盘口
    name: str = Field("", max_length=40)



class NameBody(BaseModel):
    name: str = Field(max_length=60)


class ItemsBody(BaseModel):
    symbols: list[str] = list_field(MAX_ITEMS)
    group_id: Optional[int] = None


class ImportText(BaseModel):
    text: str = Field(max_length=watch_io.MAX_TEXT)


class ImportItem(BaseModel):
    symbol: str = Field(max_length=40)
    group: Optional[str] = Field(default=None, max_length=60)


class ImportBody(BaseModel):
    items: list[ImportItem] = list_field(MAX_ITEMS)
    group_id: Optional[int] = None


class GroupPatch(BaseModel):
    name: Optional[str] = Field(default=None, max_length=60)
    collapsed: Optional[bool] = None


class LayoutGroup(BaseModel):
    id: int
    symbols: list[str] = list_field(MAX_ITEMS)


class LayoutBody(BaseModel):
    groups: list[LayoutGroup] = list_field(60)
    ungrouped: list[str] = list_field(MAX_ITEMS)


class FormulaCheckBody(BaseModel):
    formula: str = Field(max_length=formula_mod.MAX_LEN + 50)
    universe: Optional[str] = Field(default=None, max_length=40)


class SortBody(BaseModel):
    field: str = Field(default="market_cap", max_length=40)
    direction: str = Field(default="desc", max_length=4)


class ProviderPatch(BaseModel):
    enabled: Optional[bool] = None
    settings: Optional[dict] = None            # 只认这一家声明过的设置（providers.Hub.update 里校验）
    secrets: Optional[dict] = None             # 空字符串 = 不改
    clear: Optional[list[str]] = opt_list_field(20)


class FormulaRunBody(BaseModel):
    universe: str = Field(max_length=40)
    formula: str = Field(max_length=formula_mod.MAX_LEN + 50)
    sort: Optional[SortBody] = None
    limit: int = formula_mod.DEFAULT_LIMIT
    exclude: Optional[list[str]] = opt_list_field(10)
    list_id: Optional[int] = None
    save: bool = True


# ------------------------------------------------------------ 认股票 ----

def lookup(texts: list[str], detail: bool = False) -> list[dict]:
    """代码或名称 -> 股票（名称要搜索，要联网）。名字取行情里的。
    detail=True（导入前的预览用）：另外说明是按代码还是按名称认的；按名称认的，带上名称是否完全对得上、搜到的别的候选。"""
    out = []
    for t in texts:
        try:
            sym = ds.resolve(t[:40])
            entry = {"input": t, "symbol": sym.canonical, "market": sym.market, "kind": sym.kind}
            if detail:
                entry.update(_how_matched(t[:40], sym.canonical))
            out.append(entry)
        except (SymbolError, DataError) as exc:
            out.append({"input": t, "error": str(exc)})
    found = [o for o in out if o.get("symbol")]
    if found:
        quotes = {q["symbol"]: q for q in ds.get_quotes([o["symbol"] for o in found])}
        for o in found:
            q = quotes.get(o["symbol"]) or {}
            if q.get("error") or not q.get("name"):
                o["error"] = "没有查到这只股票的行情，代码可能不对"
            else:
                o["name"] = q["name"]
    return out


def _how_matched(text: str, canonical: str) -> dict:
    try:
        parse_symbol(text)
        return {"match": "code"}
    except SymbolError:
        pass
    query = text.strip()
    try:
        results = ds.search(query, limit=6)          # ds.resolve 刚用同样的参数搜过，这里走缓存，不再联网
    except DataError:
        results = []
    exact = any(r["symbol"] == canonical and r["name"].lower() == query.lower() for r in results)
    options = [{k: r.get(k, "") for k in ("symbol", "name", "market", "kind")} for r in results if r["symbol"] != canonical]
    return {"match": "name", "exact": exact, "options": options[:5]}


# ------------------------------------------------------------ 加密货币 ----

_crypto_cache: dict = {}


def crypto_overview(limit: int = 50) -> dict:
    hit = _crypto_cache.get("tickers")
    if not hit or hit[0] < time.time():
        hit = (time.time() + CRYPTO_TTL, crypto_src.tickers(), time.time())
        _crypto_cache["tickers"] = hit
    rows = hit[1]
    majors = [r for base in crypto_src.MAJORS for r in rows if r["base"] == base]
    return {"items": rows[:limit], "majors": majors, "total": len(rows),
            "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(hit[2])),
            "source": "币安（data-api.binance.vision，公开行情，不要密钥）",
            "notes": ["只列对 USDT 的交易对，按最近 24 小时成交额从大到小；稳定币之间的交易对和杠杆代币不算。",
                      "价格是 USDT，不是美元；涨跌是最近 24 小时的（加密货币不休市，没有「昨收」）。",
                      "这个软件只看行情，不连交易所账户，也没有任何下单功能。"]}


def crypto_klines(symbol: str, interval: str, limit: int) -> dict:
    rows = crypto_src.klines(symbol, interval, limit)
    return {"symbol": crypto_src.check_symbol(symbol), "interval": interval,
            "columns": ["open_time", "open", "high", "low", "close", "volume", "close_time", "quote_volume"],
            "bars": rows, "last_closed": bool(rows) and rows[-1][6] < time.time() * 1000,
            "notes": ["时刻是 UTC 的毫秒数；最后一根还没走完时 last_closed 为 false。"]}


# ------------------------------------------------------------ 分钟 K 线 ----

def minute_bars_json(symbol: str, period: int, count: int | None, final_only: bool) -> dict:
    mb = ds.get_minute_bars(symbol, period, count, final_only)
    df = mb.df
    bars = [[s.strftime("%Y-%m-%d %H:%M"), e.strftime("%Y-%m-%d %H:%M"), int(ts), round(o, 4), round(h, 4),
             round(l, 4), round(c, 4), int(v)]
            for s, e, ts, o, h, l, c, v in zip(df["start"], df["end"], df["ts"], df["open"], df["high"], df["low"],
                                              df["close"], df["volume"])]
    return {"symbol": mb.symbol.canonical, "market": mb.symbol.market, "period": mb.period, "source": mb.source,
            "approx": mb.approx, "last_final": mb.last_final, "dropped": mb.dropped, "note": mb.note,
            "timezone": str(MARKET_TZ[mb.symbol.market]),
            "columns": ["start", "end", "ts", "open", "high", "low", "close", "volume"], "bars": bars}


# ------------------------------------------------------------ 工具（给助手） ----

DERIVS_TTL = 30.0
_derivs_cache: dict = {}
_derivs_lock = threading.Lock()


def _derivs_cached(kind: str, args: dict, load):
    """永续合约的三样：同样的参数 DERIVS_TTL 秒内用上次的结果（图表一张图要三样、助手也可能连着问）。取不到的
    （DataError，比如这个币没有永续合约）也记 DERIVS_TTL 秒，免得每次刷新都再去碰一次；参数不对的不发请求，不用记。"""
    key = (kind, tuple(sorted((k, str(v)) for k, v in args.items())))
    now = time.monotonic()
    with _derivs_lock:
        hit = _derivs_cache.get(key)
    if hit and now - hit[0] < DERIVS_TTL:
        if isinstance(hit[1], DataError):
            raise DataError(str(hit[1]))
        return hit[1]
    try:
        value = load()
    except DataError as exc:
        value = exc
    with _derivs_lock:
        if len(_derivs_cache) > 200:
            _derivs_cache.clear()
        _derivs_cache[key] = (now, value)
    if isinstance(value, DataError):
        raise value
    return value


def _tools(wl: Watchlists, recorder: "orderflow.Recorder | None" = None,
           hub: "providers_mod.Hub | None" = None) -> list[dict]:
    def t_overview(args: dict):
        board = str(args.get("board") or "cn")
        out = ov.board(board)
        if board in ("cn", "us"):
            try:
                b = ov.breadth(board.upper())
                out["breadth"] = {k: b[k] for k in ("universe", "up", "down", "flat", "suspended", "limit_up",
                                                    "limit_down", "median_change_pct", "buckets", "notes")}
            except DataError as exc:
                out["breadth_error"] = str(exc)
        return out

    def t_movers(args: dict):
        return ov.movers(str(args.get("market") or "CN"), str(args.get("kind") or "gainers"),
                         int(args.get("limit") or 10))

    def t_sectors(args: dict):
        hm = ov.heatmap("CN", str(args.get("kind") or "hy"), "market_cap")
        items = sorted(hm["items"], key=lambda i: -(i.get("change_pct") or 0))
        n = max(1, min(int(args.get("limit") or 5), 20))
        keep = ("name", "change_pct", "up_count", "member_count", "amount", "main_net_inflow")
        return {"title": hm["title"], "count": len(items), "top": [{k: i.get(k) for k in keep} for i in items[:n]],
                "bottom": [{k: i.get(k) for k in keep} for i in items[-n:]], "fetched_at": hm["fetched_at"],
                "notes": hm["notes"]}

    def t_events(args: dict):
        types = args.get("types") or None
        markets = args.get("markets") or None
        return events_mod.by_date(args.get("start"), int(args.get("days") or 7), types, markets,
                                  int(args.get("min_importance") or 2))

    def t_watch_events(args: dict):
        list_id = int(args.get("list_id") or 0)
        return events_mod.by_symbols(wl.symbols(list_id), int(args.get("back_days") or 7),
                                     int(args.get("ahead_days") or 60))

    def t_orderflow_bars(args: dict):
        # 和 GET /api/market/orderflow/bars 同样的参数、同样的返回（方案 8.7）。别的模块在后台要这份数时经
        # deps.registry.read("market_orderflow_bars", …) 调它（图表的警报），不自己再录一份。只读录到的，不会替人开始录。
        symbol = str(args.get("symbol") or "").strip()
        if not symbol or len(symbol) > 20:
            raise ValueError("symbol 要给，不超过 20 个字符")
        end, step = args.get("end"), args.get("step")
        return orderflow.bars(recorder, symbol, int(args.get("period") or 1), int(args.get("count") or 200),
                              None if end is None else int(end), None if step is None else float(step),
                              bool(args.get("levels")))

    # 永续合约的三样（data/futures.py）：图表的资金费率、未平仓合约量、期现基差经 deps.registry.read 调，参数和返回照
    # docs/tx-chart-notes.md 3.5 定的。参数不对抛 ValueError，取不到抛 DataError。同样的请求 30 秒内用上次的。
    def opt(args: dict, key: str, default):
        return default if args.get(key) is None else args[key]        # 给了 null 当没给

    def t_funding(args: dict):
        return _derivs_cached("funding", args, lambda: futures.funding_rates(
            str(args.get("symbol") or ""), opt(args, "count", 500), args.get("end")))

    def t_open_interest(args: dict):
        return _derivs_cached("oi", args, lambda: futures.open_interest(
            str(args.get("symbol") or ""), opt(args, "period", 60), opt(args, "count", 500), args.get("end")))

    def t_mark_index(args: dict):
        return _derivs_cached("mark", args, lambda: futures.mark_index(
            str(args.get("symbol") or ""), opt(args, "period", 60), opt(args, "count", 500), args.get("end")))

    def t_provider_bars(args: dict):
        source = str(args.get("source") or "").strip()
        if source in providers_mod.NO_ASSISTANT:
            raise ValueError(providers_mod.NO_ASSISTANT[source])
        symbol = str(args.get("symbol") or "").strip()
        if not symbol or len(symbol) > 40:
            raise ValueError("symbol 要给，不超过 40 个字符")
        return hub.bars(source, symbol, str(args.get("interval") or "1d"), None, None,
                        max(1, min(int(args.get("count") or 200), 1000)))

    def t_provider_quote(args: dict):
        source = str(args.get("source") or "").strip()
        if source in providers_mod.NO_ASSISTANT:
            raise ValueError(providers_mod.NO_ASSISTANT[source])
        symbols = [str(x) for x in (args.get("symbols") or [])][:20]
        return hub.quote(source, symbols)

    out = [
        {"name": "market_overview", "title": "看市场总览",
         "description": "某个市场此刻的主要指数，A 股和美股另带涨跌家数、涨跌幅分布（美股按标普500 成分股统计）。"
                        "board：cn（A 股）、hk（港股）、us（美股）、global（全球指数、汇率、商品、加密货币）。只读行情。",
         "effects": ["read"],
         "input_schema": {"type": "object", "properties": {"board": {"type": "string", "enum": ["cn", "hk", "us", "global"]}},
                          "required": ["board"]},
         "handler": t_overview},
        {"name": "market_movers", "title": "看涨跌榜",
         "description": "某个市场今天的涨幅榜、跌幅榜或成交额榜（A 股、港股用腾讯排行榜；美股在标普500 成分股里排）。"
                        "这是行情排序，不是推荐，也不预测之后的涨跌。",
         "effects": ["read"],
         "input_schema": {"type": "object", "properties": {
             "market": {"type": "string", "enum": ["CN", "HK", "US"]},
             "kind": {"type": "string", "enum": ["gainers", "losers", "active"]},
             "limit": {"type": "integer", "minimum": 1, "maximum": 50}}, "required": ["market", "kind"]},
         "handler": t_movers},
        {"name": "market_sectors", "title": "看板块涨跌",
         "description": "A 股各板块今天的涨跌（申万一级行业 hy、二级行业 hy2、概念 gn、地域 dy），给出涨得最多和跌得最多的几个。只读行情。",
         "effects": ["read"],
         "input_schema": {"type": "object", "properties": {
             "kind": {"type": "string", "enum": ["hy", "hy2", "gn", "dy"]},
             "limit": {"type": "integer", "minimum": 1, "maximum": 20}}},
         "handler": t_sectors},
        {"name": "market_events", "title": "查事件日历",
         "description": "一段日期里的事件：A 股财报预约披露、分红送转、限售解禁（东方财富），美股财报（纳斯达克，预计日期），"
                        "宏观数据公布和财经事件（华尔街见闻，importance 1~4）。start 写 YYYY-MM-DD，days 最多 31。",
         "effects": ["read"],
         "input_schema": {"type": "object", "properties": {
             "start": {"type": "string"}, "days": {"type": "integer", "minimum": 1, "maximum": 31},
             "types": {"type": "array", "items": {"type": "string", "enum": ["earnings", "dividend", "lockup", "macro"]}},
             "markets": {"type": "array", "items": {"type": "string", "enum": ["CN", "US", "MACRO"]}},
             "min_importance": {"type": "integer", "minimum": 1, "maximum": 3}}},
         "handler": t_events},
        {"name": "market_funding_rates", "title": "查永续合约的资金费率",
         "description": "加密货币 U 本位永续合约（币安）每次结算的资金费率，旧的在前：ts 是结算时刻（unix 秒，UTC），"
                        "rate 是小数（0.0001 就是 0.01%），mark 是结算时的标记价。symbol 写成 BTCUSDT 这样；count 1~1000；"
                        "end 是 unix 秒，不给就是到现在。只读行情。",
         "effects": ["read"],
         "input_schema": {"type": "object", "properties": {
             "symbol": {"type": "string", "maxLength": 20, "description": "交易对，如 BTCUSDT（指同名的 U 本位永续）"},
             "count": {"type": "integer", "minimum": 1, "maximum": futures.FUNDING_MAX},
             "end": {"type": "integer", "minimum": 0}}, "required": ["symbol"]},
         "handler": t_funding},
        {"name": "market_open_interest", "title": "查永续合约的未平仓合约量",
         "description": "加密货币 U 本位永续合约（币安）的未平仓合约量，旧的在前：ts 是这个点的时刻（unix 秒），oi 折成基础币，"
                        "value 折成 USDT。period 是分钟：5、15、30、60、240、1440；币安只给最近 30 天；count 1~500。只读行情。",
         "effects": ["read"],
         "input_schema": {"type": "object", "properties": {
             "symbol": {"type": "string", "maxLength": 20, "description": "交易对，如 BTCUSDT"},
             "period": {"type": "integer", "enum": sorted(futures.OI_PERIODS)},
             "count": {"type": "integer", "minimum": 1, "maximum": futures.OI_MAX},
             "end": {"type": "integer", "minimum": 0}}, "required": ["symbol"]},
         "handler": t_open_interest},
        {"name": "market_mark_index", "title": "查永续合约的标记价和指数价",
         "description": "加密货币 U 本位永续合约（币安）每根 K 线收盘时的标记价和指数价，旧的在前：open_time 是这根开始的毫秒（UTC），"
                        "期现基差 = (标记价 − 指数价) ÷ 指数价。period 是分钟：1、5、15、30、60、240、1440；count 1~1500；"
                        "last_final 说最后一根走完没有。只读行情。",
         "effects": ["read"],
         "input_schema": {"type": "object", "properties": {
             "symbol": {"type": "string", "maxLength": 20, "description": "交易对，如 BTCUSDT"},
             "period": {"type": "integer", "enum": sorted(futures.MARK_PERIODS)},
             "count": {"type": "integer", "minimum": 1, "maximum": futures.MARK_MAX},
             "end": {"type": "integer", "minimum": 0}}, "required": ["symbol"]},
         "handler": t_mark_index},
        {"name": "market_watchlist_events", "title": "查自选表的事件",
         "description": "某个自选表（list_id，0 是默认自选）里每只股票最近和接下来的事件：财报、分红送转、限售解禁、已发生的除权除息。",
         "effects": ["read"],
         "input_schema": {"type": "object", "properties": {
             "list_id": {"type": "integer", "minimum": 0}, "back_days": {"type": "integer", "minimum": 0, "maximum": 365},
             "ahead_days": {"type": "integer", "minimum": 0, "maximum": 365}}},
         "handler": t_watch_events},
    ]
    if hub is not None:
        ids = [pid for pid in hub.providers if pid not in providers_mod.NO_ASSISTANT]
        out += [
            {"name": "market_provider_bars", "title": "从登记的数据源取 K 线",
             "description": "从用户在看板「数据源」页打开了的数据源取 K 线（Yahoo Finance、贵金属现货等，source 是数据源的 id）。"
                            "没打开、缺密钥、这家没有这个周期的会报错并说明。interval：1m、5m、15m、1h、1d；"
                            "返回的 ts 是每根开始的 unix 秒（UTC），notes 里写着这家数据的口径（复权、时区、限制）。只读行情。",
             "effects": ["read"],
             "input_schema": {"type": "object", "properties": {
                 "source": {"type": "string", "enum": ids},
                 "symbol": {"type": "string", "maxLength": 40, "description": "代码：AAPL、00700.HK、600519.SH、^VIX、XAUUSD 等"},
                 "interval": {"type": "string", "enum": ["1m", "5m", "15m", "1h", "1d"]},
                 "count": {"type": "integer", "minimum": 1, "maximum": 1000}}, "required": ["source", "symbol"]},
             "handler": t_provider_bars},
            {"name": "market_provider_quote", "title": "从登记的数据源查报价",
             "description": "从用户在看板「数据源」页打开了的数据源查最新报价（一次最多 20 个代码）。只读行情。",
             "effects": ["read"],
             "input_schema": {"type": "object", "properties": {
                 "source": {"type": "string", "enum": ids},
                 "symbols": {"type": "array", "items": {"type": "string", "maxLength": 40}, "maxItems": 20}},
                 "required": ["source", "symbols"]},
             "handler": t_provider_quote},
        ]
    if recorder is not None:
        out.append(
            {"name": "market_orderflow_bars", "title": "看录到的订单流",
             "description": "读本机录下来的成交，按 K 线合起来（不联网，也不会替你开始录）：每根的主动买量、主动卖量、中性量、"
                            "Delta（买减卖）、笔数、这一根录全了没有（coverage：full 整根录到，partial 只录到一部分），levels 为真时带按价位的分布。"
                            "单位：A 股是股，加密货币是基础币（返回里的 unit）。A 股的主动买、主动卖就是腾讯分笔的外盘、内盘，另有中性；"
                            "每条分笔是 3 秒左右的合计，不是逐笔委托。只返回录到过的 K 线，一点没录到的根不返回；没录过这个代码时 bars 是空的，"
                            "notes 里有说明。要先在看板「数据源 → 订单流录制」里录；港股、美股、指数没有公开的分笔，录不了，会报错。"
                            "period 是分钟数：A 股 1、5、15、30、60、1440（日），加密货币另有 240；end 是最后一根的截止时间（unix 秒），"
                            "不给就是到最新；step 是价位步长。只读。",
             "effects": ["read"],
             "input_schema": {"type": "object", "properties": {
                 "symbol": {"type": "string", "maxLength": 20, "description": "代码，如 600519.SH、BTCUSDT"},
                 "period": {"type": "integer", "enum": [1, 5, 15, 30, 60, 240, 1440]},
                 "count": {"type": "integer", "minimum": 1, "maximum": orderflow.MAX_BARS},
                 "end": {"type": "integer", "minimum": 0}, "step": {"type": "number", "exclusiveMinimum": 0},
                 "levels": {"type": "boolean"}}, "required": ["symbol"]},
             "handler": t_orderflow_bars})
    return out


# ------------------------------------------------------------ 挂路由 ----

def register(deps):
    db = MarketDB(deps.settings.data_dir / "market.db")
    wl = Watchlists(db, deps.store, lookup)
    app = deps.app
    app.state.market = {"db": db, "watchlists": wl}      # 测试里拿得到；别的模块不要直接用（走 deps.events）
    health.load(db.get_kv(HEALTH_KEY) or {})

    def save_health(force: bool = False) -> None:
        if health.take_dirty() or force:
            db.set_kv(HEALTH_KEY, health.dump())

    deps.scheduler.every(60, save_health, "market.save_source_health")

    # ---------------------------------------------------------- 总览 ----
    @app.get("/api/market/meta")
    def meta():
        return {"boards": [{"id": k, "name": v["name"], "market": v["market"]} for k, v in ov.BOARDS.items()]
                + [{"id": "global", "name": "全球", "market": None}],
                "movers": {k: v[2] for k, v in ov.KINDS.items()}, "sector_kinds": tencent.SECTOR_KINDS,
                "event_types": events_mod.TYPES, "minute_periods": list(ds.MINUTE_PERIODS),
                "crypto_intervals": list(crypto_src.INTERVALS), "watchlist_max": MAX_ITEMS}

    @app.get("/api/market/board/{board_id}")
    def board(board_id: str):
        return guard(ov.board, board_id[:10])

    @app.get("/api/market/breadth")
    def breadth(market: str = Query("CN", max_length=4)):
        return guard(ov.breadth, market)

    @app.get("/api/market/movers")
    def movers(market: str = Query("CN", max_length=4), kind: str = Query("gainers", max_length=10),
               limit: int = Query(20, ge=1, le=ov.MOVERS_MAX)):
        return guard(ov.movers, market, kind, limit)

    @app.get("/api/market/heatmap")
    def heatmap(market: str = Query("CN", max_length=4), kind: str = Query("hy", max_length=6),
                size: str = Query("market_cap", max_length=12)):
        return guard(ov.heatmap, market, kind, size)

    @app.get("/api/market/heatmap/members")
    def heatmap_members(code: str = Query(..., max_length=16)):
        return guard(ov.sector_members, code)

    # ---------------------------------------------------------- 分钟 K 线 ----
    @app.get("/api/market/minute-bars")
    def minute_bars(symbol: str = Query(..., max_length=40), period: int = Query(5),
                    count: Optional[int] = Query(None, ge=1, le=2000), final_only: bool = False):
        return guard(minute_bars_json, symbol, period, count, final_only)

    # ---------------------------------------------------------- 事件 ----
    @app.get("/api/market/events")
    def events(start: Optional[str] = Query(None, max_length=10), days: int = Query(7, ge=1, le=events_mod.MAX_DAYS),
               types: Optional[str] = Query(None, max_length=60), markets: Optional[str] = Query(None, max_length=20),
               importance: int = Query(1, ge=1, le=3)):
        t = [x for x in (types or "").split(",") if x] or None
        m = [x for x in (markets or "").split(",") if x] or None
        return guard(events_mod.by_date, start, days, t, m, importance)

    @app.get("/api/market/events/watchlist")
    def events_watchlist(list_id: int = Query(0, ge=0), back: int = Query(30, ge=0, le=365),
                         ahead: int = Query(90, ge=0, le=365)):
        items = guard(wl.symbols, list_id)
        out = guard(events_mod.by_symbols, items, back, ahead)
        out["list"] = next((x for x in wl.lists() if x["id"] == list_id), None)
        return out

    # ---------------------------------------------------------- 自选表 ----
    @app.get("/api/market/watchlists")
    def lists():
        return {"lists": wl.lists(), "max_items": MAX_ITEMS}

    @app.post("/api/market/watchlists")
    def lists_create(body: NameBody):
        return guard(wl.create, body.name)

    @app.patch("/api/market/watchlists/{list_id}")
    def lists_rename(list_id: int, body: NameBody):
        return guard(wl.rename, list_id, body.name)

    @app.delete("/api/market/watchlists/{list_id}")
    def lists_delete(list_id: int):
        guard(wl.delete, list_id)
        return {"lists": wl.lists()}

    @app.get("/api/market/watchlists/{list_id}")
    def list_view(list_id: int, quotes: bool = False):
        view = guard(wl.view, list_id)
        if quotes:
            syms = [i["symbol"] for g in view["groups"] for i in g["items"]] + [i["symbol"] for i in view["ungrouped"]]
            try:
                view["quotes"] = {q["symbol"]: q for q in ds.get_quotes(syms)} if syms else {}
            except DataError as exc:                     # 表是本机存的，行情取不到也照样给表，页面上说一句
                view["quotes"] = {}
                view["quote_error"] = str(exc)
        return view

    @app.post("/api/market/watchlists/{list_id}/items")
    def list_add(list_id: int, body: ItemsBody):
        return guard(wl.add, list_id, body.symbols, body.group_id)

    @app.delete("/api/market/watchlists/{list_id}/items/{symbol}")
    def list_remove(list_id: int, symbol: str):
        return guard(wl.remove, list_id, symbol[:40])

    # 导入（先预览，确认后再加）、导出 CSV：watch_io.py
    @app.post("/api/market/watchlists/{list_id}/import/preview")
    def list_import_preview(list_id: int, body: ImportText):
        return guard(watch_io.preview, wl, list_id, body.text, lambda texts: lookup(texts, detail=True))

    @app.post("/api/market/watchlists/{list_id}/import")
    def list_import(list_id: int, body: ImportBody):
        return guard(watch_io.import_items, wl, list_id, [{"symbol": i.symbol, "group": i.group} for i in body.items],
                     body.group_id)

    @app.get("/api/market/watchlists/{list_id}/export.csv")
    def list_export(list_id: int):
        name, data = guard(watch_io.export_csv, wl, list_id)
        return Response(data, media_type="text/csv; charset=utf-8", headers={
            "Content-Disposition": f"attachment; filename=\"watchlist-{list_id}.csv\"; filename*=UTF-8''{quote(name)}",
            "Cache-Control": "no-store"})

    @app.post("/api/market/watchlists/{list_id}/groups")
    def group_add(list_id: int, body: NameBody):
        return guard(wl.add_group, list_id, body.name)

    @app.patch("/api/market/watchlists/{list_id}/groups/{group_id}")
    def group_update(list_id: int, group_id: int, body: GroupPatch):
        return guard(wl.update_group, list_id, group_id, body.name, body.collapsed)

    @app.delete("/api/market/watchlists/{list_id}/groups/{group_id}")
    def group_delete(list_id: int, group_id: int):
        return guard(wl.delete_group, list_id, group_id)

    @app.put("/api/market/watchlists/{list_id}/layout")
    def list_layout(list_id: int, body: LayoutBody):
        return guard(wl.set_layout, list_id, [{"id": g.id, "symbols": g.symbols} for g in body.groups], body.ungrouped)

    # ---------------------------------------------------------- 公式选股 ----
    @app.get("/api/market/formula/meta")
    def formula_meta():
        return formula_mod.meta()

    @app.post("/api/market/formula/check")
    def formula_check(body: FormulaCheckBody):
        return formula_mod.check(body.formula, body.universe)

    @app.post("/api/market/formula/run")
    def formula_run(body: FormulaRunBody):
        watch, info = None, None
        if body.universe == "watchlist":
            list_id = body.list_id or 0
            watch = guard(wl.symbols, list_id)
            info = next((x for x in wl.lists() if x["id"] == list_id), None)
        sort = {"field": body.sort.field, "direction": body.sort.direction} if body.sort else None
        try:
            result = formula_mod.run(body.universe, body.formula, sort, body.limit, body.exclude, watch, info)
        except formula_mod.FormulaError as exc:        # 带上出错的位置，页面据此标出来（应用的错误格式是 {"error": …}）
            return JSONResponse({"error": str(exc), "pos": exc.pos}, status_code=400)
        if body.save:
            key = formula_mod.run_key(result)
            db.save_run(key, result["title"], result)
            result["record_key"] = key
        return result

    @app.get("/api/market/formula/runs")
    def formula_runs(limit: int = Query(50, ge=1, le=200)):
        return {"runs": db.list_runs(limit)}

    @app.get("/api/market/formula/runs/{key}")
    def formula_run_view(key: str):
        res = db.get_run(key[:60])
        if res is None:
            raise HTTPException(404, "没有这条记录")
        return res

    # ---------------------------------------------------------- 加密货币 ----
    @app.get("/api/market/crypto")
    def crypto(limit: int = Query(50, ge=1, le=300)):
        return guard(crypto_overview, limit)

    @app.get("/api/market/crypto/klines")
    def crypto_k(symbol: str = Query("BTCUSDT", max_length=20), interval: str = Query("1d", max_length=4),
                 limit: int = Query(300, ge=1, le=1000)):
        return guard(crypto_klines, symbol, interval, limit)

    # ---------------------------------------------------------- 数据源 ----
    @app.get("/api/market/sources")
    def sources():
        return sources_mod.overview()

    @app.post("/api/market/sources/{source_id}/test")
    def sources_test(source_id: str):
        return guard(sources_mod.test, source_id[:40])

    # 可以登记的数据源（Yahoo、贵金属现货、CoinGecko、要密钥的几家、本机程序）：默认关着，打开以后才去取
    hub = providers_mod.Hub(deps.settings.data_dir)
    app.state.market["providers"] = hub

    @app.get("/api/market/providers")
    def providers_list():
        return hub.overview()

    @app.put("/api/market/providers/{pid}")
    def providers_update(pid: str, body: ProviderPatch):
        return guard(hub.update, pid[:40], body.enabled, body.settings, body.secrets, body.clear)

    @app.post("/api/market/providers/{pid}/test")
    def providers_test(pid: str):
        return guard(hub.test, pid[:40])

    @app.get("/api/market/providers/{pid}/quote")
    def providers_quote(pid: str, symbols: str = Query(..., max_length=400)):
        return guard(hub.quote, pid[:40], symbols.split(",")[:50])

    @app.get("/api/market/providers/{pid}/bars")
    def providers_bars(pid: str, symbol: str = Query(..., max_length=40), interval: str = Query("1d", max_length=4),
                       start: Optional[int] = Query(None, ge=0), end: Optional[int] = Query(None, ge=0),
                       count: int = Query(300, ge=1, le=2000)):
        return guard(hub.bars, pid[:40], symbol, interval, start, end, count)

    @app.get("/api/market/providers/coingecko/top")
    def providers_coingecko_top(limit: int = Query(100, ge=1, le=250)):
        return guard(hub.call, "coingecko", "top", limit)

    @app.get("/api/market/providers/coingecko/series")
    def providers_coingecko_series(symbol: str = Query(..., max_length=80), days: int = Query(90, ge=1, le=365)):
        return guard(hub.call, "coingecko", "series", symbol, days)

    # 看板里用上登记的数据源（board_extras.py）：全球看板的波动率、利率、贵金属现货；加密货币页的总市值、板块、市值列。
    # 没打开的那家只回"打开它能多看到什么"，一个请求都不发
    @app.get("/api/market/board/global/extras")
    def board_global_extras():
        return guard(board_extras.global_extras, hub)

    @app.get("/api/market/board/crypto/extras")
    def board_crypto_extras(part: str = Query("global", max_length=12)):
        return guard(board_extras.crypto_extras, hub, part)

    # ---------------------------------------------------------- 订单流 ----
    of_db = orderflow.OrderflowDB(deps.settings.data_dir / "orderflow.db")
    recorder = orderflow.Recorder(of_db)
    app.state.market["recorder"] = recorder
    if deps.live:                       # 录制自己开一个线程（要 1~3 秒一轮，和共用的定时线程分开，免得互相拖）
        recorder.start_thread()

    @app.get("/api/market/orderbook")
    def orderbook(symbol: str = Query(..., max_length=20), limit: int = Query(20)):
        return guard(orderflow.live_book, symbol, limit)

    @app.get("/api/market/orderflow/bars")
    def orderflow_bars(symbol: str = Query(..., max_length=20), period: int = Query(1),
                       count: int = Query(200, ge=1, le=orderflow.MAX_BARS), end: Optional[int] = Query(None, ge=0),
                       step: Optional[float] = Query(None, gt=0), levels: bool = False):
        return guard(orderflow.bars, recorder, symbol, period, count, end, step, levels)

    @app.get("/api/market/orderflow/books")
    def orderflow_books(symbol: str = Query(..., max_length=20), count: int = Query(60, ge=1, le=orderflow.MAX_BOOKS),
                        end: Optional[int] = Query(None, ge=0)):
        return guard(orderflow.books, recorder, symbol, count, end)

    @app.get("/api/market/recordings")
    def recordings():
        return recorder.status()

    @app.post("/api/market/recordings")
    def recordings_start(body: RecordBody):
        guard(recorder.start, body.symbol, body.book, body.name.strip())
        return recorder.status()

    @app.post("/api/market/recordings/{symbol}/stop")
    def recordings_stop(symbol: str):
        guard(recorder.stop, symbol[:20])
        return recorder.status()

    @app.delete("/api/market/recordings/{symbol}")
    def recordings_delete(symbol: str):
        return guard(recorder.delete, symbol[:20])

    def close() -> None:
        try:
            save_health(force=True)
        finally:
            try:
                recorder.close()
                of_db.close()
                hub.close()
            finally:
                db.close()

    return {"features": ["market"], "tools": _tools(wl, recorder, hub), "close": close}
