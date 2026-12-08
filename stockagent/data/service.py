"""数据服务：对上层（回测、agent 工具、网页接口）提供统一入口，负责缓存和容错。"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from ..markets import (CN_TZ, MARKET_TZ, Symbol, SymbolError, day_bar_final, day_bar_pending, from_tencent,
                       market_status, parse_symbol, price_limit_pct, prices_moving, seconds_to_next_session)
from . import news as news_src
from . import tencent
from .adjust import derive_factors
from .http import DataError

__all__ = ["DataError", "History", "resolve", "search", "get_quotes", "get_quote", "get_history",
           "get_stock_news", "get_market_news", "get_announcements", "read_article",
           "get_overview", "get_minute", "resample", "complete_bars", "warm_up", "Board", "get_board",
           "Members", "get_index_members"]

OVERVIEW_INDEXES = {
    "CN": ["000001.SH", "399001.SZ", "399006.SZ", "000300.SH", "000688.SH", "899050.BJ"],
    "HK": ["HSI.HK", "HSTECH.HK"],
    "US": ["DJI.US", "IXIC.US", "INX.US"],
}


class _Cache:
    """带过期时间的内存缓存 + 按 key 加锁（同一份数据并发只取一次）。"""

    def __init__(self) -> None:
        self._data: dict = {}
        self._locks: dict = {}
        self._guard = threading.Lock()

    def get(self, key):
        item = self._data.get(key)
        if item and item[0] > time.time():
            return item[1]
        return None

    def peek(self, key) -> tuple[object, float]:
        """返回 (值, 已过期秒数)；没有缓存时值为 None。过期秒数 <= 0 表示还新鲜。"""
        item = self._data.get(key)
        if not item:
            return None, 0.0
        return item[1], time.time() - item[0]

    def set(self, key, value, ttl: float) -> None:
        self._data[key] = (time.time() + ttl, value)
        if len(self._data) > 600:
            now = time.time()
            for k in [k for k, v in list(self._data.items()) if v[0] < now]:
                self._data.pop(k, None)

    def lock(self, key) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(key, threading.Lock())

    def clear(self) -> None:
        self._data.clear()


_cache = _Cache()
_refreshing: set = set()


def _swr(key, ttl: float, max_stale: float, loader):
    """缓存新鲜就直接用；刚过期不久的先返回旧值、后台刷新；没有或太旧才同步去取。

    新闻类接口从国内外访问都可能要几秒，这样除了第一次，打开页面都是秒回。
    """
    value, expired_for = _cache.peek(key)
    if value is not None and expired_for <= max_stale:
        if expired_for > 0 and key not in _refreshing:
            _refreshing.add(key)

            def refresh() -> None:
                try:
                    _cache.set(key, loader(), ttl)
                except Exception:  # noqa: BLE001 - 后台刷新失败就继续用旧值，下次再试
                    pass
                finally:
                    _refreshing.discard(key)

            threading.Thread(target=refresh, name="swr-refresh", daemon=True).start()
        return value
    with _cache.lock(key):
        value, expired_for = _cache.peek(key)
        if value is None or expired_for > 0:
            value = loader()
            _cache.set(key, value, ttl)
        return value


def resolve(text: str | Symbol) -> Symbol:
    """代码或名称 -> Symbol。名称走搜索并取第一个结果。"""
    if isinstance(text, Symbol):
        return text
    try:
        return parse_symbol(text)
    except SymbolError:
        query = str(text).strip()
        results = search(query, limit=6)
        if results:
            # 名称完全一致的优先；否则优先个股/ETF（"腾讯"应是腾讯控股而不是某个同名指数）
            exact = [r for r in results if r["name"].lower() == query.lower()]
            tradable = [r for r in results if r["kind"] != "index"]
            return parse_symbol((exact or tradable or results)[0]["symbol"])
        raise SymbolError(f"没有找到「{query[:30]}」对应的股票，请换个名称或直接给代码") from None


def search(query: str, limit: int = 10) -> list[dict]:
    key = ("search", query.strip().lower(), limit)
    hit = _cache.get(key)
    if hit is not None:
        return hit
    result = tencent.search(query, limit)
    _cache.set(key, result, 600)
    return result


def get_quotes(symbols: list[str | Symbol]) -> list[dict]:
    """批量实时行情。保持入参顺序；查不到的代码返回带 error 的占位。"""
    syms: list[Symbol] = []
    errors: dict[int, str] = {}
    for i, s in enumerate(symbols):
        try:
            syms.append(resolve(s))
        except (SymbolError, DataError) as exc:
            errors[i] = str(exc)
            syms.append(None)  # type: ignore[arg-type]
    need = [s for s in syms if s is not None and _cache.get(("quote", s.canonical)) is None]
    if need:
        fresh = tencent.quotes(list({s.canonical: s for s in need}.values()))
        for canonical, q in fresh.items():
            ttl = 3 if market_status(q["market"])["is_open"] else 20
            _cache.set(("quote", canonical), q, ttl)
    out = []
    for i, s in enumerate(syms):
        if s is None:
            out.append({"symbol": str(symbols[i]), "error": errors[i]})
            continue
        q = _cache.get(("quote", s.canonical))
        out.append(dict(q) if q else {"symbol": s.canonical, "error": "没有查到该代码的行情"})
    return out


def get_quote(symbol: str | Symbol) -> dict:
    q = get_quotes([symbol])[0]
    if q.get("error"):
        raise DataError(q["error"])
    return q


# ------------------------------------------------------------------ K 线 ----

@dataclass
class History:
    symbol: Symbol
    df: pd.DataFrame            # date, open, high, low, close(复权), volume, raw_*, factor, 涨跌停标记
    quality: str                # total_return | vendor | raw
    note: str
    events: list[dict] = field(default_factory=list)   # 区间内的除权除息：date, ratio, text
    fetched_at: float = 0.0
    exhausted: bool = False     # 已取到上市首日
    degraded: bool = False      # 复权没做成（临时故障等），不要长时间缓存


def _round_half_up(x: np.ndarray, digits: int) -> np.ndarray:
    k = 10.0 ** digits
    return np.floor(x * k + 0.5 + 1e-9) / k


def _etf_limit_today(sym: Symbol) -> float | None:
    """ETF 今天的涨跌幅限制：行情里的涨停价 ÷ 昨收 − 1（ETF 是 10% 还是 20% 光看代码分不全，见 price_limit_pct）。
    行情没取到、没有涨停价（停牌等）时返回 None，退回按代码判断。"""
    try:
        q = get_quote(sym)
    except DataError:
        return None
    up, prev = q.get("limit_up"), q.get("prev_close")
    return up / prev - 1 if up and prev else None


def _build_history(sym: Symbol, start: date) -> History:
    bars = tencent.daily_bars(sym, start)
    dates = bars["dates"]
    raw = np.asarray(bars["raw"], dtype=float)
    vendor = None
    if bars["vendor"]:
        vendor = np.array([v if v else [np.nan] * 4 for v in bars["vendor"]], dtype=float)
    if sym.kind == "index":
        res_factor, quality, note, ev = np.ones(len(raw)), "raw", "", []
    else:
        res = derive_factors(raw, vendor, bars["vendor_decimals"])
        res_factor, quality, note, ev = res.factor, res.quality, res.note, res.events
    f = res_factor
    df = pd.DataFrame({
        "date": pd.to_datetime(dates),
        "open": raw[:, 0] * f, "high": raw[:, 1] * f, "low": raw[:, 2] * f, "close": raw[:, 3] * f,
        "volume": np.asarray(bars["volume"], dtype=float),
        "raw_open": raw[:, 0], "raw_high": raw[:, 1], "raw_low": raw[:, 2], "raw_close": raw[:, 3],
        "factor": f,
    })
    n = len(df)
    flags = {k: np.zeros(n, dtype=bool) for k in ("up_open", "dn_open", "up_close", "dn_close")}
    if sym.market == "CN" and sym.kind != "index" and n > 1:
        etf_pct = _etf_limit_today(sym) if sym.kind == "etf" else None
        limits = np.array([price_limit_pct(sym, date.fromisoformat(d), etf_pct) or 0.0 for d in dates])
        step = np.ones(n)
        step[1:] = f[:-1] / f[1:]                 # 除权日当天的折算比例，平时为 1
        prev_ref = np.empty(n)
        prev_ref[0] = np.nan
        prev_ref[1:] = raw[:-1, 3] * step[1:]     # 除权参考价（交易所据此计算涨跌停）
        digits = 3 if sym.kind == "etf" else 2
        lu = _round_half_up(prev_ref * (1 + limits), digits)
        ld = _round_half_up(prev_ref * (1 - limits), digits)
        with np.errstate(invalid="ignore"):
            flags["up_open"] = raw[:, 0] >= lu - 1e-6
            flags["dn_open"] = raw[:, 0] <= ld + 1e-6
            flags["up_close"] = raw[:, 3] >= lu - 1e-6
            flags["dn_close"] = raw[:, 3] <= ld + 1e-6
    for k, v in flags.items():
        df[k] = v
    events = [{"date": dates[e["index"]], "ratio": round(e["ratio"], 6),
               "text": bars["events"].get(dates[e["index"]], "")} for e in ev]
    exhausted = bool(bars.get("exhausted"))
    degraded = bool(bars.get("vendor_error")) or (quality != "total_return" and sym.kind != "index")
    if bars.get("vendor_error"):
        note = "复权数据暂时没取到，当前为未复权价格（稍后会自动重试）"
    return History(sym, df, quality, note, events, time.time(), exhausted, degraded)


def get_history(symbol: str | Symbol, start: date | None = None, end: date | None = None,
                warmup_days: int = 0) -> History:
    """日线历史（涨跌幅复权）。返回的 df 覆盖 [start - warmup, end]，可能更长。

    总是取到最新一个交易日再截取，这样复权因子始终以"今天"为基准。
    """
    sym = resolve(symbol)
    today = datetime.now(MARKET_TZ[sym.market]).date()
    start = start or (today - timedelta(days=365 * 3))
    need_from = start - timedelta(days=int(warmup_days * 1.6) + 10)
    key = ("hist", sym.canonical)
    with _cache.lock(key):
        hist: History | None = _cache.get(key)
        if hist is not None:
            first = hist.df["date"].iloc[0].date()
            if first > need_from and not hist.exhausted:
                hist = None
        if hist is None:
            # 多取半年余量：相近的请求（看图、算指标、短回测）就能共用同一份缓存
            hist = _build_history(sym, need_from - timedelta(days=180))
            _cache.set(key, hist, 45 if hist.degraded else _history_ttl(sym.market))
    df = hist.df
    if end is not None:
        df = df[df["date"] <= pd.Timestamp(end)]
    df = df[df["date"] >= pd.Timestamp(need_from)].reset_index(drop=True)
    lo = df["date"].iloc[0].strftime("%Y-%m-%d") if len(df) else "9999"
    events = [e for e in hist.events if e["date"] >= lo and (end is None or e["date"] <= end.isoformat())]
    return History(sym, df, hist.quality, hist.note, events, hist.fetched_at, hist.exhausted, hist.degraded)


def _history_ttl(market: str) -> float:
    """日 K 的缓存时间：数据还在变（交易时段、刚收盘还没定下来）时 90 秒；休市时缓存到下一段开盘（开盘前、午休），
    最多 3 小时。以前休市一律 3 小时：收盘后几分钟里取到的还会变的日 K、开盘前和午休取到的，会一直用到 3 小时以后。"""
    if prices_moving(market):
        return 90.0
    wait = seconds_to_next_session(market)
    return 3 * 3600.0 if wait is None else max(60.0, min(3 * 3600.0, wait))


def complete_bars(df: pd.DataFrame, market: str, now: datetime | None = None) -> tuple[pd.DataFrame, bool]:
    """去掉今天还没定下来的那根日 K，返回 (行情, 是否去掉了)。

    腾讯的日线在交易时段（以及午间休市、开盘前的集合竞价）会带上当天这根，拿它算信号，盘中会来回跳；
    收盘以后也要再过一段才定下来（港股的收市竞价、A 股的盘后固定价格交易、数据源更新，见 markets.DAY_BAR_FINAL）。
    不识别节假日：节假日没有当天这根，自然也不会去掉什么。
    """
    tz = MARKET_TZ[market]
    local = (now or datetime.now(tz)).astimezone(tz)
    if len(df) and df["date"].iloc[-1].date() >= local.date() and not day_bar_final(market, local):
        return df.iloc[:-1].reset_index(drop=True), True
    return df, False


def get_corporate_actions(symbol: str | Symbol, since: date) -> list[dict]:
    """since 以后的除权除息（分红、送转、拆股），见 tencent.corporate_actions。指数没有。"""
    sym = resolve(symbol)
    if sym.kind == "index":
        return []
    key = ("actions", sym.canonical, since.isoformat())
    with _cache.lock(key):
        hit = _cache.get(key)
        if hit is None:
            hit = tencent.corporate_actions(sym, since)
            _cache.set(key, hit, _history_ttl(sym.market))
        return hit


def resample(df: pd.DataFrame, period: str) -> pd.DataFrame:
    """日线合成周线 / 月线（日期取该周期最后一个交易日）。"""
    if period in ("day", "daily", "d"):
        return df
    if period in ("week", "w"):
        iso = df["date"].dt.isocalendar()
        key = iso["year"].astype(int) * 100 + iso["week"].astype(int)
    elif period in ("month", "m"):
        key = df["date"].dt.year * 100 + df["date"].dt.month
    else:
        raise ValueError(f"不支持的周期：{period}")
    g = df.groupby(key.values, sort=True)
    out = pd.DataFrame({
        "date": g["date"].last(), "open": g["open"].first(), "high": g["high"].max(),
        "low": g["low"].min(), "close": g["close"].last(), "volume": g["volume"].sum(),
        "raw_close": g["raw_close"].last(),
    }).reset_index(drop=True)
    return out


# ------------------------------------------------------------------ 新闻 ----

def get_stock_news(symbol: str | Symbol, limit: int = 15) -> dict:
    sym = resolve(symbol)
    return _swr(("news", sym.canonical, limit), 120, 1800, lambda: _load_stock_news(sym, limit))


def _load_stock_news(sym: Symbol, limit: int) -> dict:
    items: list[dict] = []
    errors: list[str] = []
    full = None
    if sym.market == "US":
        try:
            full = tencent._kline_code(sym)[2:]
        except DataError:
            full = None
    try:
        items = news_src.stock_news(sym, limit, full)
    except DataError as exc:
        errors.append(f"东方财富：{exc}")
    if len(items) < min(5, limit):
        try:
            seen = {i["title"] for i in items}
            items += [n for n in tencent.stock_news(sym, limit) if n["title"] not in seen]
        except DataError as exc:
            errors.append(f"腾讯：{exc}")
    items = sorted(items, key=lambda x: x.get("time") or "", reverse=True)[:limit]
    if not items and errors:
        raise DataError("新闻源暂时连不上：" + "；".join(errors))
    return {"symbol": sym.canonical, "items": items, "errors": errors}


def get_market_news(limit: int = 30, keyword: str | None = None, important_only: bool = False) -> dict:
    def load() -> dict:
        got, failed = news_src.market_flash(100)
        if not got:
            raise DataError("财经快讯的几个来源暂时都连不上，请稍后再试")
        return {"items": got, "failed": failed}

    cached = _swr(("flash",), 45, 600, load)
    items = cached["items"]
    if keyword:
        kws = [k for k in keyword.replace("，", ",").replace(" ", ",").split(",") if k]
        items = [i for i in items if any(k.lower() in (i["title"] + i["summary"]).lower() for k in kws)]
    if important_only:
        items = [i for i in items if i.get("important")]
    return {"items": items[:limit], "failed_sources": cached["failed"]}


def get_announcements(symbol: str | Symbol, limit: int = 15) -> dict:
    sym = resolve(symbol)
    if sym.market != "CN" or sym.kind != "stock":
        return {"symbol": sym.canonical, "items": [], "note": "公告查询目前只支持 A 股个股"}
    return _swr(("ann", sym.canonical, limit), 600, 6 * 3600,
                lambda: {"symbol": sym.canonical, "items": news_src.announcements(sym, limit)})


def read_article(url: str) -> dict:
    key = ("article", url)
    hit = _cache.get(key)
    if hit is None:
        hit = news_src.read_article(url)
        _cache.set(key, hit, 3600)
    return hit


# ------------------------------------------------------------------ 概览 ----

def get_overview(markets: list[str] | None = None) -> dict:
    markets = [m for m in (markets or ["CN", "HK", "US"]) if m in OVERVIEW_INDEXES]
    codes = [c for m in markets for c in OVERVIEW_INDEXES[m]]
    quotes = {q["symbol"]: q for q in get_quotes(codes) if not q.get("error")}
    now_cn = datetime.now(CN_TZ)
    return {
        "now": now_cn.strftime("%Y-%m-%d %H:%M:%S"),
        "weekday": "一二三四五六日"[now_cn.weekday()],
        "timezone": "北京时间",
        "markets": [{**market_status(m),
                     "indexes": [quotes[c] for c in OVERVIEW_INDEXES[m] if c in quotes]} for m in markets],
    }


def warm_up(symbols: list[str] | None = None) -> None:
    """服务启动时在后台预取首页要用的数据，第一次打开页面就不用等。失败无所谓。"""
    def work() -> None:
        for job in (get_overview, lambda: get_market_news(60), lambda: get_quotes(symbols or [])):
            try:
                job()
            except Exception:  # noqa: BLE001
                pass

    threading.Thread(target=work, name="warm-up", daemon=True).start()


def get_minute(symbol: str | Symbol) -> dict:
    sym = resolve(symbol)
    key = ("minute", sym.canonical)
    hit = _cache.get(key)
    if hit is None:
        hit = tencent.minute_series(sym)
        hit["symbol"] = sym.canonical
        _cache.set(key, hit, 15 if market_status(sym.market)["is_open"] else 300)
    return hit


# ---------------------------------------------------------------- 股票池 ----

RANK_WORKERS = 4                 # 翻页的并发数（对数据源克制一点）
MEMBERS_TTL = 12 * 3600          # 指数成分股一年只调两次，名单缓存半天
RANK_TOLERANCE = 0.005           # 翻页期间排名变动漏掉的只数，超过总数的这个比例就算没取全


@dataclass
class Board:
    """一个股票池的快照（排行榜整池取回来）。"""
    market: str
    board: str
    rows: list[dict]             # tencent.parse_rank_row 的结果
    total: int                   # 接口说的总只数
    fetched_at: float            # 取数时的时间戳
    intraday: bool               # 取数时今天的数还没定下来（开盘以后到 DAY_BAR_FINAL 之前，含午休），之后还会变
    missing: int = 0             # 翻页期间排名变动漏掉的只数


@dataclass
class Members:
    """一个指数的成分股名单。"""
    symbols: list[str]           # 统一代码
    missing: int = 0             # 翻页期间排名变动、名单里漏掉的只数（接口说的总只数 − 取到的）


def _rank_ttl(market: str) -> float:
    """数据还在变（交易时段、刚收盘还没定下来）时大约 1 分钟（港股一整池要翻 100 多页，放宽到 3 分钟）；
    休市时缓存到下一段开盘，最多半小时。"""
    if prices_moving(market):
        return 60.0 if market == "CN" else 180.0
    wait = seconds_to_next_session(market)
    return max(60.0, min(1800.0, wait)) if wait is not None else 1800.0


def _rank_page(market: str, board: str, offset: int, count: int, sort: str) -> tuple[list[dict], int]:
    """取一页，失败重试一次；仍然失败就报错，不拿残缺的池继续用。"""
    try:
        return tencent.rank_page(market, board, offset, count, sort)
    except DataError:
        time.sleep(0.5)
    try:
        return tencent.rank_page(market, board, offset, count, sort)
    except DataError as exc:
        raise DataError(f"取股票池时第 {offset // count + 1} 页失败（{exc}），没有用不完整的数据") from None


def _rank_all(market: str, board: str, sort: str) -> tuple[dict[str, dict], int]:
    """整池翻页取回，返回 ({腾讯代码: 原始行}, 总数)。第一页拿到总数后，其余各页小并发取。"""
    size = tencent.RANK_PAGE[market]
    first, total = _rank_page(market, board, 0, size, sort)
    rows = {str(r.get("code")): r for r in first}
    offsets = list(range(size, total, size))
    if offsets:
        with ThreadPoolExecutor(max_workers=RANK_WORKERS, thread_name_prefix="rank") as pool:
            for page, page_total in pool.map(lambda off: _rank_page(market, board, off, size, sort), offsets):
                if page_total != total:
                    raise DataError("取股票池时总数前后对不上，数据源可能正在更新，请稍后再试")
                rows.update({str(r.get("code")): r for r in page})
    return rows, total


def _load_board(market: str, board: str, sort: str, min_total: int) -> tuple[dict[str, dict], int, int]:
    """取整池；只数少于总数（翻页期间排名变了）就再取一遍合起来。返回 (行, 总数, 漏掉的只数)。

    min_total 是这个池起码该有的只数：接口改了分页规矩时（比如港股多要就只给 20 只、总数也变成 20），
    宁可报错也不拿一小部分当整池。
    """
    rows, total = _rank_all(market, board, sort)
    if total < min_total or not rows:
        raise DataError(f"股票池只取到 {total} 只，少于应有的 {min_total} 只，数据源可能改版了")
    if len(rows) < total:
        again, total2 = _rank_all(market, board, sort)
        rows = {**rows, **again}
        total = max(total, total2)
    missing = max(0, total - len(rows))
    if missing > max(2, total * RANK_TOLERANCE):
        raise DataError(f"股票池没有取全（{len(rows)}/{total} 只），请稍后再试")
    return rows, total, missing


def get_board(market: str, board: str, min_total: int = 1) -> Board:
    """股票池快照：A 股 board 用 aStock（全部 A 股），港股用 main（主板）。同一个池并发只取一次。"""
    sort = "marketValue"
    key = ("board", market, board)
    with _cache.lock(key):
        hit = _cache.get(key)
        if hit is not None:
            return hit
        intraday = day_bar_pending(market)        # 交易时段、午休，或者刚收盘、收盘价和成交量还在更新（缓存时间另算）
        raw, total, missing = _load_board(market, board, sort, min_total)
        rows = [r for r in (tencent.parse_rank_row(market, x) for x in raw.values()) if r]
        snap = Board(market, board, rows, total, time.time(), intraday, missing)
        _cache.set(key, snap, _rank_ttl(market))
        return snap


def get_index_members(board: str, min_total: int = 1) -> Members:
    """A 股指数的成分股名单。排行榜按指数取只有基本字段，所以只拿名单，数据从全部 A 股的快照里对。

    名单翻页时也可能漏一两只（容许范围和整池一样）：漏了的只数带在结果里，选股据此说明；这样的名单只留 10 分钟。"""
    key = ("members", board)
    with _cache.lock(key):
        hit = _cache.get(key)
        if hit is not None:
            return hit
        raw, total, missing = _load_board("CN", board, "price", min_total)
        symbols = []
        for code in raw:
            try:
                symbols.append(from_tencent(code).canonical)
            except SymbolError:
                continue
        members = Members(symbols, missing)
        _cache.set(key, members, MEMBERS_TTL if not missing else 600)
        return members


# ------------------------------------------------------------ 分钟 K 线 ----
# 2026-12-08 起（终端版：图表、价格行为要用）。三个市场的来源不一样（2026-12-08 实测，细节在 docs/tx-market-notes.md）：
# - A 股（含指数、ETF）：腾讯 kline/mkline，真实的分钟 K 线，一次最多 320 根；
# - 港股：腾讯的分钟 K 线接口不给港股，用五日分时（每分钟一个点：价格、累计量）按时段合成，开高低是由每分钟的价算的，
#   比真实的分钟 K 线窄一点（approx=True），只有最近 5 个交易日；
# - 美股：新浪 US_MinKService，真实的分钟 K 线，最近约 1000 根；不含指数。
# 时刻一律是这根 K 线的结束时刻、当地时间（A 股、港股北京时间，美股纽约时间），和三家来源的写法一样。

MINUTE_PERIODS = (1, 5, 15, 30, 60)
MINUTE_GRACE = 120               # 一根分钟 K 线结束后再等多久算定下来（秒）；当天最后一根等到 DAY_BAR_FINAL


@dataclass
class MinuteBars:
    """分钟 K 线。df 的列：start、end（这根 K 线的起止时刻，当地时间，不带时区）、ts（end 的 unix 秒）、
    open、high、low、close、volume（股）。旧的在前。不复权。"""
    symbol: Symbol
    period: int                  # 分钟
    df: pd.DataFrame
    source: str                  # tencent_mkline / tencent_5day / sina_us_mink
    approx: bool                 # 港股由分时合成：开高低是近似的
    last_final: bool             # 最后一根是不是已经走完、定下来了
    dropped: int                 # final_only=True 时去掉的还没定下来的根数
    note: str
    fetched_at: float = 0.0


def _session_of(market: str, t) -> tuple | None:
    """当地时刻 t（time）落在哪个连续交易时段 (开始, 结束]；开盘那一刻算进第一段。"""
    from ..markets import trading_sessions
    for a, b in trading_sessions(market):
        if a <= t <= b:
            return a, b
    return None


def _bucket(market: str, end: datetime, period: int) -> tuple[datetime, datetime] | None:
    """按时段网格算一根 K 线的 (开始, 结束)：从时段开始每 period 分钟一格，最后一格截到时段结束。"""
    sess = _session_of(market, end.time())
    if sess is None:
        return None
    a, b = sess
    start_dt = end.replace(hour=a.hour, minute=a.minute, second=0, microsecond=0)
    close_dt = end.replace(hour=b.hour, minute=b.minute, second=0, microsecond=0)
    minutes = max(1, int((end - start_dt).total_seconds() // 60))
    k = -(-minutes // period)
    bucket_end = min(start_dt + timedelta(minutes=k * period), close_dt)
    bucket_start = start_dt + timedelta(minutes=(k - 1) * period)
    return bucket_start, bucket_end


def _hk_bars_from_points(days: list[dict], period: int) -> list[list]:
    """港股五日分时 -> 分钟 K 线 [[结束时刻, 开, 高, 低, 收, 量]]。量由累计量相减得到。"""
    out: dict[datetime, list] = {}
    for day in days:
        base = datetime.strptime(day["date"], "%Y-%m-%d")
        prev_cum = 0.0
        for hhmm, price, cum_vol, _ in day["points"]:
            if not price or price <= 0:
                continue
            t = base.replace(hour=int(hhmm[:2]), minute=int(hhmm[2:]))
            vol = max(0.0, (cum_vol or 0.0) - prev_cum)
            prev_cum = max(prev_cum, cum_vol or 0.0)
            b = _bucket("HK", t, period)
            if b is None:
                continue
            bar = out.get(b[1])
            if bar is None:
                out[b[1]] = [b[1], price, price, price, price, vol]
            else:
                bar[2], bar[3], bar[4] = max(bar[2], price), min(bar[3], price), price
                bar[5] += vol
    return [out[k] for k in sorted(out)]


def _minute_ttl(market: str) -> float:
    if prices_moving(market):
        return 20.0
    wait = seconds_to_next_session(market)
    return 1800.0 if wait is None else max(20.0, min(1800.0, wait))


def _bar_final(market: str, end: datetime, now_local: datetime) -> bool:
    """这根 K 线定下来了没有：结束后再过 MINUTE_GRACE；当天最后一段的收盘那根要等到 DAY_BAR_FINAL。"""
    from ..markets import DAY_BAR_FINAL, trading_sessions
    if end.date() < now_local.date():
        return True
    if end.date() > now_local.date():
        return False
    last_close = trading_sessions(market)[-1][1]
    if end.time() >= last_close:
        return now_local.time() >= DAY_BAR_FINAL[market]
    return (now_local - end).total_seconds() >= MINUTE_GRACE


def _load_minute(sym: Symbol, period: int) -> tuple[list[list], str, bool, str]:
    """取一份分钟 K 线：([[结束时刻(datetime, 当地), 开, 高, 低, 收, 量]], 来源, 是否近似, 说明)。"""
    if sym.market == "CN":
        got = tencent.minute_kline(sym, period)
        rows = [[datetime.strptime(r[0], "%Y%m%d%H%M"), *r[1:]] for r in got["rows"]]
        return rows, "tencent_mkline", False, "腾讯的分钟 K 线（不复权），最近 320 根以内"
    if sym.market == "HK":
        if period == 1:
            raise DataError("港股没有 1 分钟 K 线（由分时合成，最小 5 分钟）")
        rows = _hk_bars_from_points(tencent.five_day_minutes(sym), period)
        return rows, "tencent_5day", True, "港股由最近 5 个交易日的分时合成：开高低按每分钟的价算，比真实的分钟 K 线窄一点"
    from . import sina
    if period == 1:
        raise DataError("美股没有 1 分钟 K 线（新浪只给 5、15、30、60 分钟）")
    got = sina.us_minute_kline(sym, period)
    rows = [[datetime.strptime(r[0], "%Y-%m-%d %H:%M:%S"), *r[1:]] for r in got]
    return rows, "sina_us_mink", False, "新浪的美股分钟 K 线（不复权），纽约时间"


def get_minute_bars(symbol: str | Symbol, period: int, count: int | None = None,
                    final_only: bool = False, now: datetime | None = None) -> MinuteBars:
    """分钟 K 线：period 取 1（只有 A 股）、5、15、30、60。count 只要最近几根；final_only=True 去掉还没走完的。"""
    sym = resolve(symbol)
    if period not in MINUTE_PERIODS:
        raise ValueError(f"分钟 K 线的周期只能是 {'、'.join(map(str, MINUTE_PERIODS))}")
    key = ("mbars", sym.canonical, period)
    with _cache.lock(key):
        hit = _cache.get(key)
        if hit is None:
            hit = (*_load_minute(sym, period), time.time())
            _cache.set(key, hit, _minute_ttl(sym.market))
    rows, source, approx, note, fetched_at = hit
    tz = MARKET_TZ[sym.market]
    now_local = (now or datetime.now(tz)).astimezone(tz).replace(tzinfo=None)
    table = []
    for end, o, h, l, c, v in rows:
        b = _bucket(sym.market, end, period)
        start = b[0] if b else end - timedelta(minutes=period)
        table.append((start, end, int(end.replace(tzinfo=tz).timestamp()), o, h, l, c, v))
    df = pd.DataFrame(table, columns=["start", "end", "ts", "open", "high", "low", "close", "volume"])
    last_final = bool(len(df)) and _bar_final(sym.market, df["end"].iloc[-1].to_pydatetime(), now_local)
    dropped = 0
    if final_only:
        while len(df) and not _bar_final(sym.market, df["end"].iloc[-1].to_pydatetime(), now_local):
            df = df.iloc[:-1]
            dropped += 1
        last_final = True
    if count is not None and count > 0:
        df = df.iloc[-int(count):]
    return MinuteBars(sym, period, df.reset_index(drop=True), source, approx, last_final, dropped, note, fetched_at)


__all__ += ["MinuteBars", "get_minute_bars", "MINUTE_PERIODS"]
