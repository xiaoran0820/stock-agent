"""每日复盘：不用模型，按写明的规则把 A 股最近一个收完盘的交易日汇总成一份（docs/qfin-plan.md 3.3）。

一份里有七段：指数、涨跌家数、盘面、行业涨跌、自选股（当天表现和策略信号有没有变）、触发过的警报、之后 7 天的事件。
每一段自己取数，取不到的那一段写明「没取到」和原因（`status: "missing"`），其余照常出。

数从哪来：
- 日期、指数、自选股的涨跌：原有的数据服务（`ds.get_history` + `ds.complete_bars`），只用已经定下来的日 K；
- 策略信号：原有的 `quant.signals.for_watchlist`，和回测走同一套代码；
- 涨跌家数、行业涨跌：行情模块的 `market_overview`、`market_sectors`；
- 盘面：盘面模块的 `pulse_summary`（字段照 docs/qfin-plan.md 3.6）；
- 警报：图表模块的 `chart_list_alerts`；事件：行情模块的 `market_watchlist_events`。
别的模块的数一律经 `deps.registry.read`（这里的 `Sources.read`）取，不 import 它们。

涨跌家数、行业涨跌只有「当时」的快照，判断它是不是复盘那天收盘时的：看同一次取到的指数行情的时间戳是不是那一天
（交易时段里是今天的，开盘前、周末、节假日是上一个交易日的），对不上就写没取到。重新生成同一天时，这次没取到、
上一次存下来的那份里有的段，沿用上一次的并写明是哪次取的。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Callable

from ...data import service as ds
from ...data.http import DataError
from ...markets import CN_TZ, DAY_BAR_FINAL, SymbolError
from ..quant import signals as signals_mod
from . import texts, trend

INDEXES_CN = [("000001.SH", "上证指数"), ("399001.SZ", "深证成指"), ("399006.SZ", "创业板指"), ("000300.SH", "沪深300"),
              ("000688.SH", "科创50")]
INDEXES_OTHER = [("HSI.HK", "恒生指数"), ("HSTECH.HK", "恒生科技指数"), ("DJI.US", "道琼斯工业指数"),
                 ("IXIC.US", "纳斯达克综合指数"), ("INX.US", "标普500")]
DATE_INDEX = "000001.SH"
HISTORY_DAYS = 60                # 指数、自选股的日 K 往前取多少天（够算 5 日涨跌、量比）
WATCH_MAX = signals_mod.WATCHLIST_MAX
EVENT_DAYS = 7
ALERT_PAGE = 20                  # chart_list_alerts 一次给的触发记录条数
SECTOR_LIMIT = 5
THEIR_BREADTH_NOTE = "涨停、跌停是按昨收和涨跌幅限制算出"     # 行情模块那条固定说明的开头（见 _market）
WEEKDAYS = "一二三四五六日"

SECTION_ORDER = ("indexes", "breadth", "sectors", "pulse", "watchlist", "alerts", "events")


class ReviewError(ValueError):
    """整份复盘出不来（定不出日期这类），消息给人看。"""


@dataclass
class Sources:
    read: Callable[[str, dict], Any]                 # deps.registry.read：别的模块的只读工具
    watchlist: Callable[[], list[dict]]              # 默认自选（原有的 store.watchlist）


def _missing(reason: str, **extra) -> dict:
    return {"status": "missing", "reason": str(reason)[:300], **extra}


def _err(exc: Exception) -> str:
    text = str(exc).strip()
    return text or type(exc).__name__


def _close_ts(day: date) -> float:
    """那一天 A 股日 K 定下来的时刻（北京时间 15:35）。"""
    t = DAY_BAR_FINAL["CN"]
    return datetime(day.year, day.month, day.day, t.hour, t.minute, tzinfo=CN_TZ).timestamp()


# ---------------------------------------------------------------- 日期 ----

def review_dates(now: datetime) -> tuple[date, date]:
    """(最近一个收完盘的交易日, 它的前一个交易日)，按上证指数已经定下来的日 K。"""
    try:
        hist = ds.get_history(DATE_INDEX, now.astimezone(CN_TZ).date() - timedelta(days=HISTORY_DAYS))
    except (DataError, SymbolError) as exc:
        raise ReviewError(f"上证指数的日 K 没取到，定不出最近一个收完盘的交易日：{_err(exc)}") from None
    df, _ = ds.complete_bars(hist.df, "CN", now)
    if len(df) < 2:
        raise ReviewError("上证指数定下来的日 K 不到两根，定不出最近一个收完盘的交易日")
    return df["date"].iloc[-1].date(), df["date"].iloc[-2].date()


# ---------------------------------------------------------------- 各段 ----

def _indexes(now: datetime, day: date) -> dict:
    items, errors = [], []
    for code, name in INDEXES_CN + INDEXES_OTHER:
        try:
            sym = ds.resolve(code)
            hist = ds.get_history(sym, now.astimezone(CN_TZ).date() - timedelta(days=HISTORY_DAYS))
            df, _ = ds.complete_bars(hist.df, sym.market, now)
            if sym.market == "CN":
                df = df[df["date"] <= str(day)].reset_index(drop=True)
            if len(df) < 2:
                raise ValueError("定下来的日 K 不到两根")
            dc = trend.day_change(df)
            items.append({"symbol": sym.canonical, "name": name, "market": sym.market, "date": dc["date"],
                          "close": dc["close"], "change_pct": dc["change_pct"], "change_5d_pct": dc["change_5d_pct"]})
        except (DataError, SymbolError, ValueError) as exc:
            errors.append({"symbol": code, "name": name, "error": _err(exc)})
    if not items:
        return _missing("指数的日 K 一个都没取到：" + "；".join(f"{e['name']} {e['error']}" for e in errors[:3]),
                        errors=errors)
    notes = [f"{e['name']}没取到：{e['error']}" for e in errors]
    late = [i for i in items if i["market"] == "CN" and i["date"] != str(day)]
    notes += [f"{i['name']}最近一根定下来的日 K 是 {i['date']}，不是 {day}" for i in late]
    return {"status": "ok", "items": items, "errors": errors, "notes": notes}


def _snapshot_day(overview: dict) -> str | None:
    times = [i.get("time") for i in (overview.get("indexes") or []) if isinstance(i, dict) and i.get("time")]
    return str(max(times))[:10] if times else None


def _snapshot_reason(snap_day: str | None, day: date) -> str | None:
    """快照不是复盘那天收盘时的：返回原因；是的话返回 None。"""
    if snap_day is None:
        return "快照里的指数行情没有带时间，判断不了是哪天的"
    if snap_day == str(day):
        return None
    if snap_day > str(day):
        return (f"快照是 {snap_day} 的（今天的数还没定下来，或者正在交易），不是 {day} 收盘时的；"
                f"涨跌家数和行业涨跌取不到以前某一天的，要在 {day} 收盘以后、下一个交易日开盘以前生成才有")
    return f"快照停在 {snap_day}，数据源还没更新到 {day}"


def _breadth_and_sectors(src: Sources, day: date) -> tuple[dict, dict]:
    try:
        ov = src.read("market_overview", {"board": "cn"})
    except Exception as exc:                                          # noqa: BLE001 —— 取不到就写明，别的段照常
        reason = f"行情模块的 market_overview 没调成：{_err(exc)}"
        return _missing(reason), _missing(reason)
    snap_day = _snapshot_day(ov if isinstance(ov, dict) else {})
    stale = _snapshot_reason(snap_day, day)

    if stale:
        breadth = _missing(stale)
    elif ov.get("breadth_error"):
        breadth = _missing(f"涨跌家数没取到：{ov['breadth_error']}")
    elif not isinstance(ov.get("breadth"), dict):
        breadth = _missing("行情模块没给涨跌家数")
    else:
        b = ov["breadth"]
        notes = [str(n) for n in b.get("notes") or []]
        if any("还没定下来" in n for n in notes):
            breadth = _missing(f"涨跌家数的快照是 {day} 收盘以前取的（之后还会变），这次没用")
        else:
            keep = ("universe", "traded", "up", "down", "flat", "suspended", "limit_up", "limit_down",
                    "median_change_pct", "amount", "buckets")
            # 行情模块写给它自己那一页的固定说明（涨跌停怎么算）和这一页的注 4 是一回事，不照搬；漏了几只这类照留
            notes = [n for n in notes if not n.startswith(THEIR_BREADTH_NOTE)]
            breadth = {"status": "ok", "data": {k: b.get(k) for k in keep}, "notes": notes, "snapshot_date": snap_day}

    if stale:
        sectors = _missing(stale)
    else:
        try:
            got = src.read("market_sectors", {"kind": "hy", "limit": SECTOR_LIMIT})
        except Exception as exc:                                      # noqa: BLE001
            sectors = _missing(f"行情模块的 market_sectors 没调成：{_err(exc)}")
        else:
            fetched = str(got.get("fetched_at") or "")
            closed = datetime(day.year, day.month, day.day, 15, 0, tzinfo=CN_TZ).isoformat(timespec="seconds")
            if fetched and fetched[:19] < closed[:19] and fetched[:10] == str(day):
                sectors = _missing(f"板块排行是 {fetched[11:16]} 取的（{day} 收盘以前），这次没用")
            else:
                keep = ("name", "change_pct", "up_count", "member_count", "amount", "main_net_inflow")
                sectors = {"status": "ok", "title": got.get("title") or "申万一级行业", "count": got.get("count"),
                           "top": [{k: i.get(k) for k in keep} for i in got.get("top") or []],
                           "bottom": [{k: i.get(k) for k in keep} for i in got.get("bottom") or []],
                           # 它的 notes 是热力图那一页的固定说明（「点一个板块看成分股」，这一页点不了）；来源写在注 5 里
                           "notes": []}
    return breadth, sectors


def _pulse(src: Sources, day: date) -> dict:
    try:
        got = src.read("pulse_summary", {"date": str(day)})
    except Exception as exc:                                          # noqa: BLE001
        return _missing(f"盘面模块的 pulse_summary 没调成：{_err(exc)}")
    if not isinstance(got, dict):
        return _missing("盘面模块返回的格式不对")
    notes = [str(n) for n in got.get("notes") or []]
    if str(got.get("date") or "") != str(day):
        return _missing(f"盘面模块给的是 {got.get('date') or '不知道哪天'} 的数据，不是 {day} 的", notes=notes)
    blocks = {k: got.get(k) if isinstance(got.get(k), dict) else None for k in ("limit", "billboard", "flow")}
    if not any(blocks.values()):
        return _missing("盘面模块三块都没取到" + (f"：{'；'.join(notes)}" if notes else ""), notes=notes)
    if got.get("pending"):
        notes.insert(0, f"盘面模块说 {day} 的涨停池还没定下来，之后还会变")
    return {"status": "ok", **blocks, "notes": notes}


def _signals(items: list[dict]) -> tuple[dict, list[str]]:
    """每只股票在每个内置策略下的状态：{symbol: {name: row}}，以及出错的说明。"""
    per: dict[str, dict] = {}
    errors: dict[str, str] = {}
    titles = {}
    for name in signals_mod.signal_strategies():
        try:
            res = signals_mod.for_watchlist(items, name)
        except (signals_mod.SignalError, DataError) as exc:
            errors.setdefault("*", f"{name}：{_err(exc)}")
            continue
        titles[name] = res["strategy"]["title"]
        for it in res["items"]:
            per.setdefault(it["symbol"], {})[name] = {
                "title": res["strategy"]["title"], "state": it["state"], "state_text": it["state_text"],
                "position_pct": it["position_pct"], "as_of": it["as_of"], "changed": bool(it["changed_on_last_bar"]),
                "last_change": it["last_change"]}
        for e in res["errors"]:
            errors.setdefault(e["symbol"], e["error"])
    return per, [f"{k}：{v}" if k != "*" else v for k, v in errors.items()]


def _watchlist(src: Sources, now: datetime, day: date) -> dict:
    try:
        wl = list(src.watchlist() or [])
    except Exception as exc:                                          # noqa: BLE001
        return _missing(f"自选股没读出来：{_err(exc)}")
    if not wl:
        return {"status": "empty", "items": [], "errors": [], "notes": [], "text": "默认自选里还没有股票。"}
    notes = []
    if len(wl) > WATCH_MAX:
        notes.append(f"默认自选有 {len(wl)} 只，只看了前 {WATCH_MAX} 只")
        wl = wl[:WATCH_MAX]
    per, sig_errors = _signals(wl)                 # 先算信号：它按 3 年取日 K，后面算涨跌时走同一份缓存
    items, errors = [], []
    for w in wl:
        try:
            sym = ds.resolve(w["symbol"])
            hist = ds.get_history(sym, now.astimezone(CN_TZ).date() - timedelta(days=HISTORY_DAYS))
            df, _ = ds.complete_bars(hist.df, sym.market, now)
            if len(df) < 2:
                raise ValueError("定下来的日 K 不到两根")
        except (DataError, SymbolError, ValueError, KeyError) as exc:
            errors.append({"symbol": str(w.get("symbol")), "name": w.get("name") or str(w.get("symbol")), "error": _err(exc)})
            continue
        dc = trend.day_change(df)
        states = per.get(sym.canonical, {})
        degraded = bool(getattr(hist, "degraded", False))
        changed = [{"name": n, "title": s["title"], "to": s["state_text"],
                    "text": (s["last_change"] or {}).get("direction_text") or f"变为{s['state_text']}"}
                   for n, s in states.items() if s["changed"]]
        counts = {k: sum(1 for s in states.values() if s["state"] == k) for k in ("hold", "partial", "flat")}
        item = {"symbol": sym.canonical, "name": w.get("name") or sym.canonical, "market": sym.market,
                "kind": sym.kind, "as_of": dc["date"], "close": dc["close"], "change_pct": dc["change_pct"],
                "change_5d_pct": dc["change_5d_pct"], "volume_ratio": dc["volume_ratio"], "limit": dc["limit"],
                "signals": {"total": len(states), **counts, "changed": changed}}
        if sym.market == "CN" and dc["date"] != str(day):
            item["note"] = f"没有 {day} 的日 K（停牌，或者数据源还没更新），这里是 {dc['date']} 的"
        if degraded:
            item["note"] = ((item.get("note") or "") + "；" if item.get("note") else "") + "复权数据暂时没取到，用的是不复权价"
        items.append(item)
    items.sort(key=lambda i: (i["change_pct"] is None, -(i["change_pct"] or 0)))
    if not items:
        return _missing("自选股的日 K 一只都没取到：" + "；".join(f"{e['name']} {e['error']}" for e in errors[:3]),
                        errors=errors)
    notes += [f"信号没算出来的：{e}" for e in sig_errors[:10]]
    if any(i["market"] != "CN" for i in items):
        notes.append("港股、美股按它们自己最近一个收完盘的交易日，日期写在「截至」那一列。")
    return {"status": "ok", "items": items, "errors": errors, "notes": notes,
            "changed": sum(len(i["signals"]["changed"]) for i in items)}


def _alerts(src: Sources, day: date, prev: date) -> dict:
    try:
        got = src.read("chart_list_alerts", {})
    except Exception as exc:                                          # noqa: BLE001
        return _missing(f"图表模块的 chart_list_alerts 没调成：{_err(exc)}")
    fires = [f for f in got.get("recent_fires") or [] if isinstance(f, dict)]
    lo, hi = _close_ts(prev), _close_ts(day)
    picked = []
    for f in fires:
        try:
            at = float(f.get("fired_at"))
        except (TypeError, ValueError):
            continue
        if lo < at <= hi:
            picked.append({"fired_at": at, "time": datetime.fromtimestamp(at, CN_TZ).strftime("%m-%d %H:%M"),
                           "symbol": f.get("symbol"), "stock": f.get("stock") or f.get("symbol"),
                           "alert": f.get("alert") or "", "message": f.get("message") or "", "price": f.get("price"),
                           "period": f.get("period")})
    picked.sort(key=lambda f: f["fired_at"])
    notes = []
    times = [float(f["fired_at"]) for f in fires if isinstance(f.get("fired_at"), (int, float))]
    if len(fires) >= ALERT_PAGE and times and min(times) > lo:
        notes.append(f"图表模块只给了最近 {ALERT_PAGE} 条触发记录，这段时间可能还有更早的没列出来")
    out = {"status": "ok", "items": picked, "notes": notes, "alerts_set": len(got.get("alerts") or []),
           "window": [datetime.fromtimestamp(lo, CN_TZ).isoformat(timespec="minutes"),
                      datetime.fromtimestamp(hi, CN_TZ).isoformat(timespec="minutes")]}
    if not picked:
        out["text"] = ("图表里还没有设警报。" if not out["alerts_set"]
                       else f"{prev} 15:35 到 {day} 15:35 之间没有警报触发。")
    return out


def _events(src: Sources, now: datetime, day: date) -> dict:
    today = now.astimezone(CN_TZ).date()
    end = day + timedelta(days=EVENT_DAYS)
    ahead = (end - today).days
    try:
        # back_days、ahead_days 给 0 时行情模块会换成它的默认值（7、60），所以至少给 1；多取的下面按日期筛掉
        got = src.read("market_watchlist_events", {"list_id": 0, "back_days": 1, "ahead_days": max(1, ahead)})
    except Exception as exc:                                          # noqa: BLE001
        return _missing(f"行情模块的 market_watchlist_events 没调成：{_err(exc)}")
    items = []
    for stock in got.get("items") or []:
        for e in stock.get("events") or []:
            d = str(e.get("date") or "")
            if str(day) < d <= str(end) and e.get("type") != "action":
                name = e.get("name") or stock.get("name") or ""
                title = str(e.get("title") or "")
                if name and title.startswith(name + " "):            # 行情模块的标题以股票名开头，这里名字另有一列
                    title = title[len(name) + 1:]
                items.append({"date": d, "time": e.get("time") or "", "type": e.get("type"),
                              "type_label": e.get("type_label") or e.get("type"), "symbol": e.get("symbol") or stock.get("symbol"),
                              "name": name, "title": title, "detail": e.get("detail") or ""})
    items.sort(key=lambda e: (e["date"], e["time"], e["symbol"] or ""))
    notes = [f"{x.get('source')}：{x.get('error')}" for x in got.get("errors") or [] if isinstance(x, dict)]
    out = {"status": "ok", "items": items, "notes": notes, "window": [str(day + timedelta(days=1)), str(end)]}
    if not items:
        out["text"] = f"{day + timedelta(days=1)} 到 {end} 之间，默认自选里的股票没有登记的事件。"
    return out


# ---------------------------------------------------------------- 一份 ----

def _headline(sections: dict) -> str:
    parts = []
    idx = sections["indexes"]
    if idx.get("status") == "ok":
        first = next((i for i in idx["items"] if i["symbol"] == DATE_INDEX), None)
        if first and first.get("change_pct") is not None:
            parts.append(f"上证 {first['change_pct']:+.2f}%")
    b = sections["breadth"]
    if b.get("status") == "ok":
        parts.append(f"上涨 {b['data'].get('up')} / 下跌 {b['data'].get('down')}")
    w = sections["watchlist"]
    if w.get("status") == "ok":
        parts.append(f"自选 {len(w['items'])} 只，信号变了 {w.get('changed', 0)} 个")
    a = sections["alerts"]
    if a.get("status") == "ok" and a["items"]:
        parts.append(f"警报 {len(a['items'])} 次")
    return " · ".join(parts)


NOTE_KEYS = ("date", "indexes", "snapshot", "breadth", "sectors", "pulse", "watchlist", "signals", "signal_day", "alerts",
             "events", "boundary")


def notes_for() -> tuple[list[str], list[str]]:
    """口径和局限（页面上做成脚注）：(文字, 键)。页面按键把各段和它的那几条注连起来。"""
    n = {**texts.DAILY_NOTES, "signal_day": signals_mod.SIGNAL_DAY_NOTE, "boundary": texts.BOUNDARY}
    return [n[k] for k in NOTE_KEYS], list(NOTE_KEYS)


def build(src: Sources, now: datetime | None = None, previous: dict | None = None) -> dict:
    """生成一份。previous：同一天上一次存下来的那份（这次没取到、它里面有的段沿用它的）。"""
    started = time.time()
    now = (now or datetime.now(CN_TZ)).astimezone(CN_TZ)
    day, prev = review_dates(now)
    breadth, sectors = _breadth_and_sectors(src, day)
    sections = {
        "indexes": _indexes(now, day),
        "breadth": breadth,
        "sectors": sectors,
        "pulse": _pulse(src, day),
        "watchlist": _watchlist(src, now, day),
        "alerts": _alerts(src, day, prev),
        "events": _events(src, now, day),
    }
    if previous and previous.get("date") == str(day):
        for key, sec in sections.items():
            old = (previous.get("sections") or {}).get(key) or {}
            if sec.get("status") == "missing" and old.get("status") == "ok":
                sections[key] = {**old, "reused_from": old.get("reused_from") or previous.get("generated_at"),
                                 "reuse_reason": sec.get("reason")}
    report = {
        "version": 1,
        "date": str(day), "weekday": WEEKDAYS[day.weekday()], "prev_date": str(prev),
        "generated_at": now.isoformat(timespec="seconds"), "generated_ts": now.timestamp(),
        "sections": sections,
        "titles": texts.DAILY_SECTIONS,
        "missing": [{"key": k, "title": texts.DAILY_SECTIONS[k], "reason": sections[k]["reason"]}
                    for k in SECTION_ORDER if sections[k].get("status") == "missing"],
        "elapsed_ms": int((time.time() - started) * 1000),
    }
    report["headline"] = _headline(sections)
    report["notes"], report["note_keys"] = notes_for()
    report["boundary"] = texts.BOUNDARY
    return report


class Daily:
    """生成、存、取。同一时刻只生成一份（页面和定时任务同时要时，后来的等前一个做完再看存下来的）。"""

    def __init__(self, db, src: Sources) -> None:
        self.db = db
        self.src = src
        self._lock = threading.Lock()

    def latest(self, refresh: bool = False, now: datetime | None = None) -> tuple[dict, bool]:
        """最近一个收完盘的交易日的复盘：存过的直接给，没有（或者 refresh）就生成并存下。返回 (复盘, 是不是这次生成的)。"""
        with self._lock:
            now = (now or datetime.now(CN_TZ)).astimezone(CN_TZ)
            day, _ = review_dates(now)
            stored = self.db.get(str(day))
            if stored and not refresh:
                return stored, False
            report = build(self.src, now, previous=stored)
            self.db.save(report)
            return report, True
