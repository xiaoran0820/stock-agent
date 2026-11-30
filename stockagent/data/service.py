"""数据服务：对上层（回测、agent 工具、网页接口）提供统一入口，负责缓存和容错。"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from ..markets import (CN_TZ, MARKET_TZ, Symbol, SymbolError, market_status, parse_symbol,
                       price_limit_pct)
from . import news as news_src
from . import tencent
from .adjust import derive_factors
from .http import DataError

__all__ = ["DataError", "History", "resolve", "search", "get_quotes", "get_quote", "get_history",
           "get_stock_news", "get_market_news", "get_announcements", "read_article",
           "get_overview", "get_minute", "resample", "warm_up"]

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
        limits = np.array([price_limit_pct(sym, date.fromisoformat(d)) or 0.0 for d in dates])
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
            ttl = 90 if market_status(sym.market)["is_open"] else 3 * 3600
            _cache.set(key, hist, 45 if hist.degraded else ttl)
    df = hist.df
    if end is not None:
        df = df[df["date"] <= pd.Timestamp(end)]
    df = df[df["date"] >= pd.Timestamp(need_from)].reset_index(drop=True)
    lo = df["date"].iloc[0].strftime("%Y-%m-%d") if len(df) else "9999"
    events = [e for e in hist.events if e["date"] >= lo and (end is None or e["date"] <= end.isoformat())]
    return History(sym, df, hist.quality, hist.note, events, hist.fetched_at, hist.exhausted, hist.degraded)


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
