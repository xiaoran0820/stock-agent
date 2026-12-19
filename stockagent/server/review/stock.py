"""个股体检：一只股票的走势位置、各内置策略现在的信号、价格行为、估值和财务摘要、盘面、之后的事件、最近的新闻标题，
再加一张核对清单。不用模型、不打分、不给结论（docs/qpan-plan.md 3.3）。

数从哪来：
- 走势位置：原有的数据服务（前复权日 K，`ds.complete_bars` 去掉还没定下来的那根），算法在 trend.py；
- 策略信号：原有的 `quant.signals.for_symbol`（和回测同一套代码）；
- 价格行为：价格行为模块的 `analyze_price_action`（日线、默认倾向），经 registry.read；
- 估值：腾讯实时行情（`ds.get_quote`）；财务摘要：fundamentals.py（东方财富数据中心）；
- 盘面：盘面模块的 `pulse_stock`（字段照方案 3.6），经 registry.read；
- 之后的事件：原有数据层的 `data.eastmoney.for_codes`（A 股）、`data.nasdaq.next_earnings`（美股）。行情模块的
  `market_watchlist_events` 只按自选表查，查不了任意一只，所以这里直接用它底下那两个数据层函数；
- 新闻：原有的 `ds.get_stock_news`，只要标题。
每一段各自取，取不到的写明「没取到」和原因，其余照常出。同一只股票 2 分钟内重复打开用上次的结果。
"""

from __future__ import annotations

import threading
import time
from datetime import date, datetime, timedelta
from typing import Any, Callable

from ...data import eastmoney as em
from ...data import nasdaq
from ...data import service as ds
from ...data.http import DataError
from ...markets import CN_TZ, CURRENCY, MARKET_TZ, SymbolError, default_rules
from ..quant import signals as signals_mod
from . import fundamentals, texts, trend

CACHE_TTL = 120.0
EVENT_TTL = 1800.0
EVENT_DAYS = 60
NEWS_LIMIT = 8
TREND_DAYS = 420                 # 走势位置往前取多少天（够 250 日均线和 52 周）
NEAR_PCT = 10.0
BIG_MOVE_PCT = 15.0
VOLUME_X = 2.0
EVENT_SOON = 30
NEWS_RECENT = 3


class StockReviewError(ValueError):
    """整页出不来（代码不对、日 K 一根都没有），消息给人看。"""


def _err(exc: Exception) -> str:
    return str(exc).strip() or type(exc).__name__


def _missing(reason: str, **extra) -> dict:
    return {"status": "missing", "reason": str(reason)[:300], **extra}


# ---------------------------------------------------------------- 各段 ----

def _trend(sym, now: datetime) -> tuple[dict, Any]:
    hist = ds.get_history(sym, now.astimezone(MARKET_TZ[sym.market]).date() - timedelta(days=TREND_DAYS))
    df, dropped = ds.complete_bars(hist.df, sym.market, now)
    if len(df) < 2:
        raise StockReviewError(f"{sym.canonical} 定下来的日 K 不到两根，体检不了")
    out = {"status": "ok", **trend.summarize(df, default_rules(sym).periods_per_year),
           "alignment_text": None, "dropped_today": bool(dropped), "degraded": bool(hist.degraded),
           "notes": [n for n in [hist.note if hist.degraded else None] if n]}
    out["alignment_text"] = trend.ALIGNMENT_TEXT.get(out["alignment"])
    if not out["range52"]["full_year"]:
        out["notes"].append(f"上市（或者有数据）不到一年，52 周位置只按这 {out['range52']['bars']} 根算")
    return out, hist


def _signals(sym) -> dict:
    try:
        got = signals_mod.for_symbol(sym.canonical)
    except (signals_mod.SignalError, DataError, SymbolError) as exc:
        return _missing(f"策略信号没算出来：{_err(exc)}")
    rows = []
    for r in got["strategies"]:
        bt = r.get("backtest") or {}
        bh = bt.get("buy_hold") or {}
        ch = r.get("last_change") or None
        rows.append({"name": r["name"], "title": r["title"], "description": r.get("description"),
                     "state": r["state"], "state_text": r["state_text"], "position_pct": r["position_pct"],
                     "since": r["since"], "since_known": r.get("since_known"), "bars": r.get("bars"),
                     "changed_on_last_bar": bool(r.get("changed_on_last_bar")),
                     "last_change": {k: ch.get(k) for k in ("date", "direction", "direction_text", "from_pct", "to_pct")}
                     if ch else None,
                     "backtest": {"total_return_pct": bt.get("total_return_pct"), "max_drawdown_pct": bt.get("max_drawdown_pct"),
                                  "trades": bt.get("trades"), "win_rate_pct": bt.get("win_rate_pct"),
                                  "exposure_pct": bt.get("exposure_pct"),
                                  "buy_hold_return_pct": bh.get("total_return_pct"),
                                  "buy_hold_max_drawdown_pct": bh.get("max_drawdown_pct")} if bt else None})
    counts = {k: sum(1 for r in rows if r["state"] == k) for k in ("hold", "partial", "flat")}
    return {"status": "ok", "name": got.get("name"), "as_of": got["as_of"], "period": got["period"], "strategies": rows,
            "counts": counts,
            "changed": [r["title"] for r in rows if r["changed_on_last_bar"]],
            "skipped": [{"title": s["title"], "reason": texts.SKIP_REASON.get(s.get("name"), s["reason"])}
                        for s in got.get("skipped") or []],
            "errors": got.get("errors") or [], "notes": got.get("notes") or [], "disclaimer": got.get("disclaimer")}


def _price_action(read: Callable, sym) -> dict:
    try:
        got = read("analyze_price_action", {"symbol": sym.canonical, "timeframe": "1d"})
    except Exception as exc:                                          # noqa: BLE001 —— 取不到就写明，别的段照常
        return _missing(f"价格行为模块的 analyze_price_action 没调成：{_err(exc)}")
    if not isinstance(got, dict) or not isinstance(got.get("conclusion"), dict):
        return _missing("价格行为模块返回的格式不对")
    diag = got.get("diagnosis") or {}
    answers = diag.get("answers") or {}
    levels = []
    for lv in got.get("key_levels") or []:
        if not isinstance(lv, dict):
            continue
        levels.append({"label": lv.get("label"), "price": lv.get("price"), "role": lv.get("role"),
                       "role_text": texts.PA_ROLE.get(lv.get("role"), lv.get("role")),
                       "distance_pct": lv.get("distance_pct"), "distance_atr": lv.get("distance_atr")})
    c = got["conclusion"]
    return {
        "status": "ok", "as_of": got.get("as_of"), "stance": got.get("stance"),
        "conclusion": {"action": c.get("action"), "action_text": c.get("action_text"), "reason": c.get("reason")},
        "diagnosis": {"trend": diag.get("trend"), "trend_text": texts.PA_TREND.get(diag.get("trend"), diag.get("trend")),
                      "cycle_position": diag.get("cycle_position"),
                      "cycle_text": texts.PA_CYCLE.get(diag.get("cycle_position"), diag.get("cycle_position")),
                      "confidence": diag.get("confidence"),
                      "risk_events": list(diag.get("risk_events") or []),
                      "answers": [{"id": k, "question": texts.PA_QUESTIONS.get(k, k), "answer": v} for k, v in answers.items()]},
        "gates": [{"id": g.get("gate"), "title": texts.PA_GATES.get(g.get("gate"), g.get("gate")), "passed": g.get("passed"),
                   "note": g.get("note")} for g in got.get("gates") or [] if isinstance(g, dict)],
        "key_levels": levels,
        "checks_failed": list(got.get("checks_failed") or []),
        "notes": [str(n) for n in (got.get("notes") or [])][:6],
        "disclaimer": got.get("disclaimer"),
    }


def _valuation(sym) -> dict:
    notes, quote, fin, quote_error, fin_error = [], None, None, None, None
    try:
        quote = ds.get_quote(sym)
    except (DataError, SymbolError) as exc:
        quote_error = _err(exc)
        notes.append(f"实时行情没取到：{quote_error}")
    try:
        fin = fundamentals.fetch(sym)
    except DataError as exc:
        fin_error = _err(exc)
        notes.append(f"财务摘要没取到：{fin_error}")
    if quote is None and fin is None:
        # 「没取到」三个字由显示的地方加（页面、Markdown 都是「没取到：原因」），原因里不再写一遍
        return _missing(f"实时行情（{quote_error}）和财务摘要（{fin_error}）")
    q = quote or {}
    keep = ("name", "price", "change_pct", "time", "pe_ttm", "pb", "market_cap", "float_market_cap", "dividend_yield_pct",
            "turnover_pct", "currency")
    out = {"status": "ok", "quote": {k: q.get(k) for k in keep} if quote else None,
           "financials": fin, "financials_error": fin_error, "notes": notes}
    if fin:
        out["notes"] += [n for n in fin.get("notes") or []]
    return out


def _pulse(read: Callable, sym) -> dict:
    try:
        got = read("pulse_stock", {"symbol": sym.canonical})
    except Exception as exc:                                          # noqa: BLE001
        return _missing(f"盘面模块的 pulse_stock 没调成：{_err(exc)}")
    if not isinstance(got, dict):
        return _missing("盘面模块返回的格式不对")
    notes = [str(n) for n in got.get("notes") or []]
    if got.get("supported") is False:
        return {"status": "unsupported", "reason": "；".join(notes) or "盘面只有 A 股", "notes": notes}
    blocks = {k: got.get(k) if isinstance(got.get(k), dict) else None for k in ("limit", "billboard", "flow")}
    if not any(blocks.values()):
        return _missing("涨跌停、龙虎榜、资金流向三块都是空的" + (f"（{'；'.join(notes)}）" if notes else ""), notes=notes)
    return {"status": "ok", **blocks, "notes": notes}


_event_cache: dict[tuple, tuple[float, dict]] = {}
_event_lock = threading.Lock()


def _ev(day: str, typ: str, title: str, detail: str = "", when: str = "", source: str = "") -> dict:
    return {"date": day, "time": when, "type": typ, "type_label": texts.EVENT_TYPES[typ], "title": title,
            "detail": detail, "source": source}


def _load_events(sym, today: date) -> dict:
    end = today + timedelta(days=EVENT_DAYS)
    if sym.kind != "stock":
        return {"status": "unsupported", "na": True, "reason": "基金、指数没有财报、分红和解禁的日历。", "items": []}
    if sym.market == "HK":
        return {"status": "unsupported", "na": False, "reason": "港股没有财报日期的接口，分红送转、解禁也没接。", "items": []}
    items = []
    if sym.market == "CN":
        got = em.for_codes([sym.code], today, end)
        for d in got["dividends"]:
            detail = "；".join(x for x in [d.get("plan") or "方案见公告",
                                           f"股权登记日 {d['record_date']}" if d.get("record_date") else "",
                                           d.get("progress") or ""] if x)
            items.append(_ev(d["date"], "dividend", "除权除息", detail, source="东方财富数据中心"))
        for d in got["appointments"]:
            detail = "；".join(x for x in [f"首次预约 {d['first_date']}" if d.get("first_date") else "",
                                           f"改过 {d['changed']} 次日期" if d.get("changed") else "",
                                           f"已于 {d.get('actual_date') or d['date']} 披露" if d.get("published") else ""] if x)
            items.append(_ev(d["date"], "earnings", f"{d.get('report') or '定期报告'}（预约披露）", detail,
                             source="东方财富数据中心"))
        for d in got["lockups"]:
            parts = [d.get("kind") or "限售股"]
            if d.get("shares"):
                parts.append(f"{d['shares'] / 1e4:,.0f} 万股")
            if d.get("ratio_pct") is not None:
                parts.append(f"占总股本 {d['ratio_pct']:.2f}%")
            items.append(_ev(d["date"], "lockup", "限售股解禁", "；".join(parts), source="东方财富数据中心"))
    else:
        nx = nasdaq.next_earnings(sym.code)
        if nx and today.isoformat() <= nx["date"] <= end.isoformat():
            items.append(_ev(nx["date"], "earnings", "财报（预计）" if nx.get("expected") else "财报",
                             when=nx.get("time") or "", source="纳斯达克"))
    items.sort(key=lambda e: (e["date"], e["time"]))
    return {"status": "ok", "items": items, "window": [today.isoformat(), end.isoformat()]}


def _events(sym, now: datetime) -> dict:
    today = now.astimezone(MARKET_TZ[sym.market]).date()
    key = (sym.canonical, today.isoformat())
    hit = _event_cache.get(key)
    if hit and time.time() - hit[0] < EVENT_TTL:
        return hit[1]
    try:
        out = _load_events(sym, today)
    except (DataError, ValueError) as exc:
        return _missing(_err(exc))
    with _event_lock:
        if len(_event_cache) > 300:
            _event_cache.clear()
        _event_cache[key] = (time.time(), out)
    return out


def _news(sym) -> dict:
    try:
        got = ds.get_stock_news(sym, NEWS_LIMIT)
    except (DataError, SymbolError) as exc:
        return _missing(_err(exc))
    items = [{"title": n.get("title"), "time": str(n.get("time") or "")[:16], "source": n.get("source"), "url": n.get("url")}
             for n in got.get("items") or [] if n.get("title")]
    return {"status": "ok", "items": items, "notes": [f"没取到的来源：{e}" for e in got.get("errors") or []]}


# ---------------------------------------------------------------- 清单 ----

def _check(cid: str, result: str, basis: str) -> dict:
    group, condition = next((g, c) for i, g, c in texts.CHECKLIST if i == cid)
    return {"id": cid, "group": group, "condition": condition, "result": result,
            "result_text": texts.CHECK_RESULT[result], "basis": basis}


def _yn(v) -> str:
    return "unknown" if v is None else ("yes" if v else "no")


def _fmt(x, digits: int = 2, signed: bool = False) -> str:
    if x is None:
        return "—"
    return f"{x:+.{digits}f}" if signed else f"{x:.{digits}f}"


def checklist(sec: dict, now: datetime, kind: str = "stock", market: str = "CN") -> list[dict]:
    """kind：stock / etf / index。不适用的条目（基金指数的财报和事件，港股美股的盘面）结果写「不适用」；
    取不到、或者这个市场没接这类数据的写「没取到」，不当成「否」。"""
    out = []
    t = sec.get("trend") or {}
    ok_t = t.get("status") == "ok"
    for cid, p in (("above_ma20", 20), ("above_ma60", 60), ("above_ma250", 250)):
        ma = (t.get("ma") or {}).get(f"ma{p}") or {} if ok_t else {}
        if ma.get("value") is None:
            basis = f"日 K 不到 {p} 根，算不出 MA{p}" if ok_t else "走势位置没取到"
            out.append(_check(cid, "unknown", basis))
        else:
            out.append(_check(cid, _yn(ma["above"]),
                              f"收盘 {_fmt(t['close'])}，MA{p} {_fmt(ma['value'])}（{_fmt(ma['distance_pct'], signed=True)}%）"))
    if ok_t:
        ma = t["ma"]
        vals = " / ".join(f"MA{p} {_fmt(ma[f'ma{p}']['value'])}" for p in trend.ALIGN)
        out.append(_check("bull_alignment", "unknown" if t["alignment"] is None else _yn(t["alignment"] == "bull"),
                          f"{vals}：{t['alignment_text']}"))
        r52 = t["range52"]
        fh, fl = r52.get("from_high_pct"), r52.get("from_low_pct")
        out.append(_check("near_high", _yn(None if fh is None else fh > -NEAR_PCT),
                          f"52 周最高 {_fmt(r52['high'])}（{r52['high_date']}），现在离它 {_fmt(fh, signed=True)}%"))
        out.append(_check("near_low", _yn(None if fl is None else fl < NEAR_PCT),
                          f"52 周最低 {_fmt(r52['low'])}（{r52['low_date']}），现在比它高 {_fmt(fl)}%"))
        d20 = t["returns"].get("d20")
        out.append(_check("big_move_20d", _yn(None if d20 is None else abs(d20) > BIG_MOVE_PCT),
                          f"近 20 个交易日 {_fmt(d20, signed=True)}%"))
        v = t["volatility"]
        out.append(_check("volatility_up", _yn(None if v.get("d20") is None or v.get("d250") is None else v["d20"] > v["d250"]),
                          f"20 日 {_fmt(v.get('d20'))}%，250 日 {_fmt(v.get('d250'))}%"))
        vr = t["day"].get("volume_ratio")
        out.append(_check("volume_2x", _yn(None if vr is None else vr >= VOLUME_X), f"量比 {_fmt(vr)}"))
    else:
        for cid in ("bull_alignment", "near_high", "near_low", "big_move_20d", "volatility_up", "volume_2x"):
            out.append(_check(cid, "unknown", "走势位置没取到"))

    s = sec.get("signals") or {}
    if s.get("status") == "ok":
        out.append(_check("signal_changed", _yn(bool(s["changed"])),
                          ("变了的：" + "、".join(s["changed"])) if s["changed"]
                          else f"{len(s['strategies'])} 个策略在 {s['as_of']} 都没变"))
    else:
        out.append(_check("signal_changed", "unknown", s.get("reason") or "策略信号没取到"))

    pa = sec.get("price_action") or {}
    if pa.get("status") == "ok":
        c = pa["conclusion"]
        out.append(_check("pa_setup", _yn(c.get("action") == "trade"), f"结论：{c.get('action_text') or c.get('action')}"))
        dist = [abs(lv["distance_atr"]) for lv in pa["key_levels"] if isinstance(lv.get("distance_atr"), (int, float))]
        if dist:
            near = min(pa["key_levels"], key=lambda lv: abs(lv["distance_atr"])
                       if isinstance(lv.get("distance_atr"), (int, float)) else 1e9)
            out.append(_check("pa_near_level", _yn(min(dist) < 1),
                              f"最近的是{near.get('label')} {_fmt(near.get('price'))}，{_fmt(abs(near['distance_atr']))} 个 ATR"))
        else:
            out.append(_check("pa_near_level", "unknown", "价格行为模块没给关键位"))
    else:
        reason = pa.get("reason") or "价格行为没取到"
        out += [_check("pa_setup", "unknown", reason), _check("pa_near_level", "unknown", reason)]

    val = sec.get("valuation") or {}
    q = (val.get("quote") or {}) if val.get("status") == "ok" else {}
    pe, pb = q.get("pe_ttm"), q.get("pb")
    stock = kind == "stock"
    if pe is None and not stock:
        out.append(_check("pe_negative", "na", "基金、指数没有市盈率"))
    else:
        out.append(_check("pe_negative", _yn(None if pe is None else pe < 0),
                          f"市盈率（TTM）{_fmt(pe)}" if pe is not None else "行情里没有市盈率"))
    if pb is None and not stock:
        out.append(_check("pb_below_1", "na", "基金、指数没有市净率"))
    else:
        out.append(_check("pb_below_1", _yn(None if pb is None or pb <= 0 else pb < 1),
                          f"市净率 {_fmt(pb)}" if pb is not None else "行情里没有市净率"))
    fin = (val.get("financials") or {}) if val.get("status") == "ok" else {}
    latest = (fin.get("periods") or [None])[0]
    for cid, key, label in (("revenue_down", "revenue_yoy_pct", "营业收入"), ("profit_down", "profit_yoy_pct", "归母净利润")):
        yoy = latest.get(key) if latest else None
        if latest is None and not stock:
            out.append(_check(cid, "na", "基金、指数没有财报"))
        elif latest is None:
            out.append(_check(cid, "unknown", val.get("financials_error") or "；".join(fin.get("notes") or []) or "财务摘要没取到"))
        else:
            out.append(_check(cid, _yn(None if yoy is None else yoy < 0),
                              f"{latest['label']} {label}同比 {_fmt(yoy, signed=True)}%" if yoy is not None
                              else f"{latest['label']} 没有{label}同比"))

    pu = sec.get("pulse") or {}
    if pu.get("status") == "ok":
        lim = pu.get("limit") or None
        state = lim.get("state") if lim else None
        state_text = {"up": "涨停", "down": "跌停", "broken": "炸板"}.get(state)
        out.append(_check("limit_state", "unknown" if lim is None else _yn(state in ("up", "down", "broken")),
                          ("最近一个交易日" + (state_text or "没有涨停、跌停或炸板")
                           + (f"（{lim['boards']} 连板）" if lim and lim.get("boards") and state == "up" else ""))
                          if lim else "盘面模块没给涨跌停"))
        bb = pu.get("billboard") or None
        times = bb.get("times_1y") if bb else None
        out.append(_check("billboard_1y", _yn(None if times is None else times > 0),
                          f"近一年上榜 {times} 次" + (f"，最近一次 {bb['last']}" if bb and bb.get("last") else "")
                          if times is not None else "盘面模块没给龙虎榜"))
        fl = pu.get("flow") or None
        d5 = fl.get("d5") if fl else None
        out.append(_check("outflow_5d", _yn(None if d5 is None else d5 < 0),
                          f"近 5 天主力净额 {d5 / 1e4:+,.0f} 万元" if d5 is not None else "盘面模块没给资金流"))
    else:
        reason = pu.get("reason") or "盘面没取到"
        res = "na" if pu.get("status") == "unsupported" else "unknown"
        out += [_check(cid, res, reason) for cid in ("limit_state", "billboard_1y", "outflow_5d")]

    ev = sec.get("events") or {}
    if ev.get("status") == "ok":
        soon = (now.astimezone(CN_TZ).date() + timedelta(days=EVENT_SOON)).isoformat()
        within = [e for e in ev["items"] if e["date"] <= soon]
        only = "（美股只查了财报日期）" if market == "US" else ""
        out.append(_check("event_30d", _yn(bool(within)),
                          ("；".join(f"{e['date']} {e['type_label']}" for e in within[:4]) or f"到 {soon} 为止没有登记的事件") + only))
        lock = [e for e in within if e["type"] == "lockup"]
        if market == "US":
            out.append(_check("lockup_30d", "unknown", "美股没接解禁数据"))
        else:
            out.append(_check("lockup_30d", _yn(bool(lock)),
                              "；".join(f"{e['date']} {e['detail']}" for e in lock[:2]) or f"到 {soon} 为止没有登记的解禁"))
    else:
        reason = ev.get("reason") or "事件没取到"
        res = "na" if ev.get("na") else "unknown"
        out += [_check("event_30d", res, reason), _check("lockup_30d", res, reason)]

    nw = sec.get("news") or {}
    if nw.get("status") == "ok":
        since = (now.astimezone(CN_TZ).date() - timedelta(days=NEWS_RECENT)).isoformat()
        recent = [n for n in nw["items"] if (n.get("time") or "")[:10] >= since]
        out.append(_check("news_3d", _yn(bool(recent)),
                          f"{since} 以来 {len(recent)} 条" if recent else f"{since} 以来没有（最近一条 "
                          f"{(nw['items'][0]['time'] or '时间不明') if nw['items'] else '也没有'}）"))
    else:
        out.append(_check("news_3d", "unknown", nw.get("reason") or "新闻没取到"))

    out.append(_check("unadjusted", _yn(t.get("degraded")) if ok_t else "unknown",
                      "这次用的是不复权价，前后有除权除息时涨跌幅会偏" if ok_t and t.get("degraded")
                      else "前复权价取到了" if ok_t else "走势位置没取到"))
    order = {cid: i for i, (cid, _, _) in enumerate(texts.CHECKLIST)}
    return sorted(out, key=lambda c: order[c["id"]])


# ---------------------------------------------------------------- 一页 ----

def build(read: Callable, symbol: str, now: datetime | None = None) -> dict:
    started = time.time()
    try:
        sym = ds.resolve(str(symbol or "").strip())
    except (SymbolError, DataError) as exc:
        raise StockReviewError(_err(exc)) from None
    now = (now or datetime.now(CN_TZ)).astimezone(CN_TZ)
    sections: dict[str, dict] = {}
    sections["signals"] = _signals(sym)              # 先算信号：它按 3 年取日 K，后面算走势位置走同一份缓存
    try:
        sections["trend"], hist = _trend(sym, now)
    except (DataError, SymbolError) as exc:
        if sections["signals"].get("status") != "ok":
            raise StockReviewError(f"{sym.canonical} 的日 K 没取到：{_err(exc)}") from None
        sections["trend"], hist = _missing(f"日 K（{_err(exc)}）"), None
    sections["price_action"] = _price_action(read, sym)
    sections["valuation"] = _valuation(sym)
    sections["pulse"] = _pulse(read, sym)
    sections["events"] = _events(sym, now)
    sections["news"] = _news(sym)
    q = (sections["valuation"].get("quote") or {}) if sections["valuation"].get("status") == "ok" else {}
    name = q.get("name") or sections["signals"].get("name") or sym.canonical
    report = {
        "type": "review_stock", "version": 1,
        "symbol": sym.canonical, "name": name, "market": sym.market, "kind": sym.kind,
        "currency": CURRENCY[sym.market],
        "as_of": sections["trend"].get("as_of") or sections["signals"].get("as_of"),
        "generated_at": now.isoformat(timespec="seconds"),
        "sections": sections,
        "titles": texts.STOCK_SECTIONS,
        "elapsed_ms": 0,
    }
    report["checklist"] = checklist(sections, now, sym.kind, sym.market)
    order = [k for k in texts.STOCK_SECTIONS if k != "checklist"]
    report["missing"] = [{"key": k, "title": texts.STOCK_SECTIONS[k], "reason": sections[k]["reason"]}
                         for k in order if sections[k].get("status") == "missing"]
    keys = ["bars", "range52", "ma", "volatility", "signals", "price_action", "valuation", "pulse", "events", "news",
            "checklist"]
    report["notes"] = [texts.STOCK_NOTES[k] for k in keys] + [texts.BOUNDARY]
    report["note_keys"] = keys + ["boundary"]
    report["boundary"] = texts.BOUNDARY
    report["elapsed_ms"] = int((time.time() - started) * 1000)
    return report


class Stocks:
    """同一只股票 2 分钟内用上次的结果；同一只同时只算一次。"""

    def __init__(self, read: Callable) -> None:
        self.read = read
        self._cache: dict[str, tuple[float, dict]] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

    def get(self, symbol: str, refresh: bool = False, now: datetime | None = None) -> dict:
        try:
            canonical = ds.resolve(str(symbol or "").strip()).canonical
        except (SymbolError, DataError) as exc:
            raise StockReviewError(_err(exc)) from None
        with self._guard:
            lock = self._locks.setdefault(canonical, threading.Lock())
        with lock:
            hit = self._cache.get(canonical)
            if hit and not refresh and time.time() - hit[0] < CACHE_TTL:
                return hit[1]
            report = build(self.read, canonical, now)
            with self._guard:
                if len(self._cache) > 50:
                    self._cache.clear()
                self._cache[canonical] = (time.time(), report)
            return report
