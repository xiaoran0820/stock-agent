"""事件日历：按日期看、按自选表看。2026-12-08 起（终端版的行情模块；TalyxTerminal 的事件页有财报、宏观日历，这里照着做）。

事件从哪来（2026-12-08 实测，细节在 docs/tx-market-notes.md）：
- A 股：东方财富数据中心的财报预约披露日、分红送转（除权除息日）、限售解禁（data/eastmoney.py）；
- 美股：纳斯达克网站的财报日历（Zacks 的预计日期，data/nasdaq.py）；
- 宏观：华尔街见闻的财经日历（data/wscn.py）；
- 港股、美股已经发生的除权除息：腾讯不复权日 K 上的标注（原有的 ds.get_corporate_actions）。
港股的财报日期没找到不要密钥、能用的接口，没做。
一个来源出错不影响别的：出错的那一块整块不给，在 errors 里写明是哪个来源、什么原因（不拿半截数据凑）。
"""

from __future__ import annotations

import time
from datetime import date, datetime, timedelta

from ...data import eastmoney as em
from ...data import nasdaq, wscn
from ...data import service as ds
from ...data.http import DataError
from ...markets import CN_TZ, SymbolError, parse_symbol

TYPES = {"earnings": "财报", "dividend": "分红送转", "lockup": "限售解禁", "macro": "宏观和财经事件",
         "action": "除权除息（已发生）"}
MARKETS = ("CN", "US", "MACRO")
MAX_DAYS = 31
US_MAX_DAYS = 14                 # 美股财报日历一天一次请求（1 秒 1 次），一次最多看两周
WATCH_MAX_US = 40                # 按自选表看时，美股逐只查下一次财报，最多几只
WATCH_MAX_ACTIONS = 40           # 港股、美股逐只看除权除息（一只一次日 K），最多几只
CACHE_TTL = 1800.0

_cache: dict = {}


class EventsError(ValueError):
    """请求不合法（提示可以直接给用户看）。"""


def _cached(key, loader, ttl: float = CACHE_TTL):
    hit = _cache.get(key)
    if hit and hit[0] > time.time():
        return hit[1]
    with ds._cache.lock(("market2-events",) + tuple(key)):
        hit = _cache.get(key)
        if hit and hit[0] > time.time():
            return hit[1]
        value = loader()
        _cache[key] = (time.time() + ttl, value)
        return value


def clear_cache() -> None:
    _cache.clear()


def _money(x: float | None, unit: str = "元") -> str:
    if x is None:
        return "—"
    if abs(x) >= 1e8:
        return f"{x / 1e8:.2f} 亿{unit}"
    if abs(x) >= 1e4:
        return f"{x / 1e4:.0f} 万{unit}"
    return f"{x:.0f} {unit}"


# ------------------------------------------------------------ 统一成事件 ----

def _ev(day: str, typ: str, market: str | None, symbol: str | None, name: str, title: str, detail: str = "",
        when: str = "", importance: int | None = None, source: str = "", url: str = "") -> dict:
    return {"date": day, "time": when, "type": typ, "type_label": TYPES[typ], "market": market, "symbol": symbol,
            "name": name, "title": title, "detail": detail, "importance": importance, "source": source, "url": url}


def from_dividend(d: dict) -> dict:
    detail = [d["plan"] or "方案见公告"]
    if d.get("record_date"):
        detail.append(f"股权登记日 {d['record_date']}")
    if d.get("progress"):
        detail.append(d["progress"])
    return _ev(d["date"], "dividend", "CN", d["symbol"], d["name"], f"{d['name']} 除权除息", "；".join(detail),
               source="eastmoney_datacenter")


def from_appointment(d: dict) -> dict:
    detail = [f"首次预约 {d['first_date']}" if d.get("first_date") else ""]
    if d.get("changed"):
        detail.append(f"改过 {d['changed']} 次日期")
    if d.get("published"):
        detail.append(f"已于 {d.get('actual_date') or d['date']} 披露")
    return _ev(d["date"], "earnings", "CN", d["symbol"], d["name"], f"{d['name']} {d['report'] or '定期报告'}（预约披露）",
               "；".join(x for x in detail if x), source="eastmoney_datacenter")


def from_lockup(d: dict) -> dict:
    detail = [d["kind"] or "限售股"]
    if d.get("shares"):
        detail.append(f"{d['shares'] / 1e4:,.0f} 万股")
    if d.get("ratio_pct") is not None:
        detail.append(f"占总股本 {d['ratio_pct']:.2f}%")
    if d.get("value"):
        detail.append(f"按前一天收盘价约 {_money(d['value'])}")
    return _ev(d["date"], "lockup", "CN", d["symbol"], d["name"], f"{d['name']} 限售股解禁", "；".join(detail),
               source="eastmoney_datacenter")


def from_us_earnings(d: dict) -> dict:
    detail = []
    if d.get("fiscal_quarter"):
        detail.append(f"财季截至 {d['fiscal_quarter']}")
    if d.get("eps_forecast") is not None:
        n = f"（{d['estimates']} 家）" if d.get("estimates") else ""
        detail.append(f"分析师一致预期每股收益 {d['eps_forecast']:.2f} 美元{n}")
    if d.get("last_year_eps") is not None:
        detail.append(f"去年同期 {d['last_year_eps']:.2f} 美元")
    return _ev(d["date"], "earnings", "US", d["symbol"], d["name"], f"{d['name']} 财报（预计）", "；".join(detail),
               when=d.get("time") or "", source="nasdaq")


def from_macro(d: dict) -> dict:
    parts = []
    for label, key in (("公布", "actual"), ("预期", "forecast"), ("前值", "previous")):
        if d.get(key):
            parts.append(f"{label} {d[key]}")
    e = _ev(d["date"], "macro", "MACRO", None, d["country"], f"{d['country']} {d['title']}", "，".join(parts),
            when=d["time"], importance=d["importance"], source="wscn", url=d.get("url") or "")
    e["type_label"] = "财经事件" if d.get("kind") == "event" else "宏观数据"     # 筛选时是一类（macro），每条照它是数据还是事件写
    return e


def from_action(sym: str, name: str, market: str, d: dict) -> dict:
    return _ev(d["date"], "action", market, sym, name, f"{name} 除权除息", d["text"], source="tencent_kline")


# ------------------------------------------------------------ 按日期 ----

def _parse_day(text: str | None, default: date) -> date:
    if not text:
        return default
    try:
        return datetime.strptime(str(text)[:10], "%Y-%m-%d").date()
    except ValueError:
        raise EventsError("日期要写成 YYYY-MM-DD") from None


def by_date(start: str | None = None, days: int = 7, types: list[str] | None = None,
            markets: list[str] | None = None, min_importance: int = 1) -> dict:
    today = datetime.now(CN_TZ).date()
    d0 = _parse_day(start, today)
    if not 1 <= int(days) <= MAX_DAYS:
        raise EventsError(f"一次最多看 {MAX_DAYS} 天")
    d1 = d0 + timedelta(days=int(days) - 1)
    types_ = set(types or TYPES) - {"action"}
    bad = types_ - set(TYPES)
    if bad:
        raise EventsError(f"事件类型只有 {'、'.join(TYPES)}")
    markets_ = set(m.upper() for m in (markets or MARKETS))
    if markets_ - set(MARKETS):
        raise EventsError(f"市场只有 {'、'.join(MARKETS)}")
    events: list[dict] = []
    errors: list[dict] = []
    notes: list[str] = []

    def block(source: str, fn):
        try:
            events.extend(fn())
        except DataError as exc:
            errors.append({"source": source, "error": str(exc)})

    if "CN" in markets_:
        if "earnings" in types_:
            block("东方财富·财报预约", lambda: [from_appointment(x) for x in
                                         _cached(("em-appoint", d0, d1), lambda: em.appointments(d0, d1))])
        if "dividend" in types_:
            block("东方财富·分红送转", lambda: [from_dividend(x) for x in
                                         _cached(("em-div", d0, d1), lambda: em.dividends(d0, d1))])
        if "lockup" in types_:
            block("东方财富·限售解禁", lambda: [from_lockup(x) for x in
                                         _cached(("em-lift", d0, d1), lambda: em.lockups(d0, d1))])
    if "US" in markets_ and "earnings" in types_:
        us_days = [d0 + timedelta(days=i) for i in range(min(int(days), US_MAX_DAYS))]
        if int(days) > US_MAX_DAYS:
            notes.append(f"美股财报一天要查一次，只查了前 {US_MAX_DAYS} 天")
        for d in us_days:
            if d.weekday() >= 5:
                continue                                   # 周末没有财报（接口也回空），省一次请求
            block(f"纳斯达克·{d.isoformat()}", lambda d=d: [from_us_earnings(x) for x in
                                                           _cached(("nasdaq", d), lambda: nasdaq.earnings_on(d), 6 * 3600)])
    if "MACRO" in markets_ and "macro" in types_:
        block("华尔街见闻·财经日历", lambda: [from_macro(x) for x in
                                       _cached(("wscn", d0, d1), lambda: wscn.macro_calendar(d0, d1), 900)
                                       if x["importance"] >= min_importance])
    events.sort(key=lambda e: (e["date"], e["time"] or "99:99", -(e["importance"] or 0), e["name"]))
    counts: dict[str, int] = {}
    for e in events:
        counts[e["type"]] = counts.get(e["type"], 0) + 1
    notes += ["财报日期是公司预约或数据商预计的，公司可能改期；以公告为准。",
              "宏观数据和财经事件的时间是北京时间；写着「待定」的是数据源没给具体时刻的。"]
    return {"start": d0.isoformat(), "end": d1.isoformat(), "events": events, "counts": counts,
            "errors": errors, "notes": notes, "types": TYPES}


# ------------------------------------------------------------ 按自选表 ----

def by_symbols(items: list[dict], back_days: int = 30, ahead_days: int = 90, today: date | None = None) -> dict:
    """一组股票（{symbol, name, market, kind}）最近和接下来的事件，按股票分开。today 只给测试用。"""
    if not 0 <= int(back_days) <= 365 or not 0 <= int(ahead_days) <= 365:
        raise EventsError("往前、往后最多各看 365 天")
    today = today or datetime.now(CN_TZ).date()
    d0, d1 = today - timedelta(days=int(back_days)), today + timedelta(days=int(ahead_days))
    stocks = []
    for it in items:
        try:
            sym = parse_symbol(it["symbol"])
        except (SymbolError, KeyError):
            continue
        if sym.kind != "index":
            stocks.append((sym, it.get("name") or sym.canonical))
    per: dict[str, list] = {s.canonical: [] for s, _ in stocks}
    errors, notes = [], []
    cn = [s for s, _ in stocks if s.market == "CN"]
    us = [(s, n) for s, n in stocks if s.market == "US"]
    other = [(s, n) for s, n in stocks if s.market in ("HK", "US")]
    if cn:
        codes = sorted({s.code for s in cn})
        try:
            got = _cached(("em-codes", tuple(codes), d0, d1), lambda: em.for_codes(codes, d0, d1))
            for x in got["dividends"]:
                per.setdefault(x["symbol"], []).append(from_dividend(x))
            for x in got["appointments"]:
                per.setdefault(x["symbol"], []).append(from_appointment(x))
            for x in got["lockups"]:
                per.setdefault(x["symbol"], []).append(from_lockup(x))
        except DataError as exc:
            errors.append({"source": "东方财富数据中心", "error": str(exc)})
    if us:
        if len(us) > WATCH_MAX_US:
            notes.append(f"美股逐只查下一次财报，只查了前 {WATCH_MAX_US} 只")
        for s, n in us[:WATCH_MAX_US]:
            try:
                nx = _cached(("nasdaq-sym", s.code), lambda s=s: nasdaq.next_earnings(s.code), 12 * 3600)
            except (DataError, ValueError) as exc:
                errors.append({"source": f"纳斯达克·{s.code}", "error": str(exc)})
                continue
            if nx and d0.isoformat() <= nx["date"] <= d1.isoformat():
                per[s.canonical].append(_ev(nx["date"], "earnings", "US", s.canonical, n, f"{n} 财报（预计）",
                                            "", when=nx.get("time") or "", source="nasdaq"))
    if other:
        if len(other) > WATCH_MAX_ACTIONS:
            notes.append(f"港股、美股的除权除息逐只看日 K，只看了前 {WATCH_MAX_ACTIONS} 只")
        for s, n in other[:WATCH_MAX_ACTIONS]:
            try:
                acts = ds.get_corporate_actions(s, d0 - timedelta(days=1))
            except DataError as exc:
                errors.append({"source": f"腾讯日 K·{s.canonical}", "error": str(exc)})
                continue
            per[s.canonical] += [from_action(s.canonical, n, s.market, a) for a in acts if a["date"] <= d1.isoformat()]
    names = {s.canonical: n for s, n in stocks}
    markets = {s.canonical: s.market for s, _ in stocks}
    out = []
    for sym, evs in per.items():
        evs.sort(key=lambda e: (e["date"], e["time"] or ""))
        out.append({"symbol": sym, "name": names.get(sym, sym), "market": markets.get(sym),
                    "events": evs, "next": next((e for e in evs if e["date"] >= today.isoformat()), None)})
    out.sort(key=lambda x: (x["next"] is None, (x["next"] or {}).get("date", ""), x["symbol"]))
    notes += ["A 股：财报预约、分红送转、限售解禁（东方财富）；美股：下一次财报（纳斯达克）；港股、美股：已经发生的除权除息（腾讯日 K 的标注）。",
              "港股的财报日期没找到能用的接口，没有。"]
    return {"start": d0.isoformat(), "end": d1.isoformat(), "today": today.isoformat(), "items": out,
            "errors": errors, "notes": notes, "types": TYPES}
