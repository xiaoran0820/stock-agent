"""复盘模块测试共用的替身（这个文件里没有测试）。

- 日 K：`install_history` 把 `data.service.get_history` 换成按代码给合成行情；默认每只都到 2026-12-18（周五）。
- 别的模块的工具：`FakeRegistry` 照 docs/qfin-plan.md 3.6 和各模块现在的返回造数；没登记的工具抛 ToolUnavailable，
  和 deps.registry.read 在那个模块没装上时一样。
- 策略信号：`install_signals` 把 `quant.signals.for_watchlist` / `for_symbol` 换成按给定状态出结果，不跑回测。
- 行情、财报、事件、新闻：`install_stock_data` 换掉体检用到的数据层函数。
NOW 是 2026-12-19（周六）上午：最近一个收完盘的交易日是 12-18，前一个是 12-17。
"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import numpy as np
import pandas as pd

from stockagent.data import eastmoney, nasdaq
from stockagent.data import service as ds
from stockagent.data.http import DataError
from stockagent.markets import CN_TZ
from stockagent.server.quant import signals as signals_mod
from stockagent.server.registry import ToolUnavailable
from stockagent.server.review import fundamentals

NOW = datetime(2026, 12, 19, 10, 0, tzinfo=CN_TZ)
DAY, PREV = "2026-12-18", "2026-12-17"


def at(y, mo, d, hh=0, mm=0) -> datetime:
    return datetime(y, mo, d, hh, mm, tzinfo=CN_TZ)


def ts(y, mo, d, hh=0, mm=0) -> float:
    return at(y, mo, d, hh, mm).timestamp()


def bars(end: str = DAY, n: int = 300, start: float = 10.0, step: float = 0.1, last_volume: float = 1000.0) -> pd.DataFrame:
    """以 end 结束的 n 个工作日，收盘 start、start+step…；高低 ±0.5；成交量 1000（最后一根 last_volume）。"""
    dates = pd.bdate_range(end=end, periods=n)
    c = start + step * np.arange(n)
    vol = np.full(n, 1000.0)
    vol[-1] = last_volume
    return pd.DataFrame({"date": dates, "open": c, "high": c + 0.5, "low": c - 0.5, "close": c, "volume": vol,
                         "raw_close": c})


def install_history(monkeypatch, frames: dict | None = None, degraded: set | None = None, fail: dict | None = None):
    """frames：{统一代码: df}，没给的用 bars()；degraded：复权没做成的代码；fail：{代码: 报错}。返回调用记录。"""
    calls = []

    def fake(symbol, start=None, end=None, warmup_days=0):
        sym = ds.resolve(symbol)
        calls.append(sym.canonical)
        if fail and sym.canonical in fail:
            raise DataError(fail[sym.canonical])
        df = (frames or {}).get(sym.canonical)
        bad = bool(degraded and sym.canonical in degraded)
        return SimpleNamespace(symbol=sym, df=bars() if df is None else df, degraded=bad,
                               note="复权数据暂时没取到，用的是不复权价" if bad else "前复权")

    monkeypatch.setattr(ds, "get_history", fake)
    return calls


# ---------------------------------------------------------------- 别的模块 ----

def overview(day: str = DAY, **breadth) -> dict:
    """行情模块的 market_overview（board=cn）。"""
    b = {"universe": "全部 A 股", "up": 3120, "down": 1890, "flat": 120, "suspended": 8, "limit_up": 61, "limit_down": 4,
         "median_change_pct": 0.42, "buckets": [{"label": "≥7%", "count": 70}, {"label": "0~3%", "count": 2300}], "notes": []}
    b.update(breadth)
    return {"indexes": [{"symbol": "000001.SH", "name": "上证指数", "time": f"{day}T15:00:02+08:00"},
                        {"symbol": "399001.SZ", "name": "深证成指", "time": f"{day}T15:00:03+08:00"}],
            "breadth": b}


def sectors(fetched: str = "2026-12-19T09:58:00+08:00") -> dict:
    row = lambda name, pct: {"name": name, "change_pct": pct, "up_count": 20, "member_count": 30, "amount": 1.2e10,  # noqa: E731
                             "main_net_inflow": 3e8}
    return {"title": "申万一级行业", "count": 31, "fetched_at": fetched, "notes": [],
            "top": [row("电子", 2.31), row("计算机", 1.8)], "bottom": [row("煤炭", -1.2), row("银行", -0.6)]}


def pulse_summary(day: str = DAY, pending: bool = False) -> dict:
    """盘面模块的 pulse_summary（3.6 的字段，加上它现在多给的几个）。"""
    return {"date": day, "pending": pending,
            "limit": {"up": 61, "down": 4, "broken": 19, "broken_rate": 0.2375, "max_boards": 5,
                      "ladder": [{"boards": 5, "count": 1, "names": ["天龙股份"], "symbols": ["603266.SH"]},
                                 {"boards": 1, "count": 48, "names": ["甲", "乙"], "symbols": ["000001.SZ", "000002.SZ"]}],
                      "yesterday": None},
            "billboard": {"count": 57, "top": [{"symbol": "000721.SZ", "name": "西安饮食", "net_buy": 1.23e8,
                                                "reason": "日涨幅偏离值达 7%", "multi_day": False}], "bottom": []},
            "flow": {"industry_top": [{"name": "电子", "net": 3.2e9}], "industry_bottom": [{"name": "银行", "net": -1.1e9}]},
            "notes": [], "reminder": "已经发生的事实"}


def alerts(*fires) -> dict:
    return {"alerts": [{"id": 1}], "recent_fires": list(fires)}


def fire(when: float, symbol="600519.SH", stock="贵州茅台", alert="价格上穿 1500", message="收盘 1501", price=1501.0) -> dict:
    return {"fired_at": when, "symbol": symbol, "stock": stock, "alert": alert, "message": message, "price": price}


def watch_events() -> dict:
    """行情模块的 market_watchlist_events：标题以股票名开头，类型里有已经发生的除权除息（action）。"""
    ev = lambda d, typ, label, title, detail="": {"date": d, "time": "", "type": typ, "type_label": label,  # noqa: E731
                                                  "market": "CN", "symbol": "600519.SH", "name": "贵州茅台",
                                                  "title": title, "detail": detail}
    return {"items": [{"symbol": "600519.SH", "name": "贵州茅台", "market": "CN", "events": [
        ev("2026-12-10", "action", "除权除息（已发生）", "贵州茅台 除权除息"),
        ev("2026-12-18", "dividend", "分红送转", "贵州茅台 除权除息", "10 派 238.82"),        # 复盘当天，不算「之后」
        ev("2026-12-22", "dividend", "分红送转", "贵州茅台 除权除息", "10 派 238.82"),
        ev("2026-12-25", "lockup", "限售解禁", "贵州茅台 限售股解禁", "首发原股东限售股份"),
        ev("2026-12-28", "earnings", "财报", "贵州茅台 年报（预约披露）")]}],                 # 超过 7 天
        "errors": [], "notes": []}


def price_action(symbol: str = "600519.SH") -> dict:
    """价格行为模块 analyze_price_action 的返回里体检用到的那几样。"""
    return {"symbol": symbol, "as_of": "2026-12-18", "stance": "balanced",
            "conclusion": {"action": "observe", "action_text": "观察", "direction": "long", "reason": "趋势向上，但离阻力不到 1 个 ATR"},
            "diagnosis": {"trend": "up", "cycle_position": "pullback", "confidence": 0.62, "risk_events": [],
                          "answers": {"q1_trend_structure": "上升：摆动高点 38.0 → 39.5，摆动低点 35.0 → 36.0",
                                      "q2_range_position": "区间上沿（88%，区间 36.0~41.0）"}},
            "gates": [{"gate": "g1_trend_alignment", "passed": True, "note": "同向通过"},
                      {"gate": "g2_rr_ratio", "passed": False, "note": "离阻力太近"}],
            "key_levels": [{"label": "前高", "price": 41.0, "role": "resistance", "distance_pct": 2.76, "distance_atr": 0.8},
                           {"label": "前低", "price": 36.0, "role": "support", "distance_pct": -9.8, "distance_atr": -2.5}],
            "checks_failed": [], "notes": ["日线按规则看"], "disclaimer": "按规则得出的状态，不是推荐。",
            "plan": {"entry": 1}, "next_bar": {"x": 1}}


def pulse_stock(symbol: str = "600519.SH", supported: bool = True) -> dict:
    if not supported:
        return {"symbol": symbol, "supported": False, "notes": ["盘面只有 A 股个股"]}
    return {"symbol": symbol, "name": "贵州茅台", "supported": True, "date": DAY,
            "limit": {"state": None, "boards": 0, "date": DAY, "pending": False},
            "billboard": {"times_1y": 2, "records_1y": 2, "last": "2026-08-01", "since": "2025-12-19", "recent": []},
            "flow": {"date": DAY, "pending": False, "today": -2.1e8, "d5": -6.5e8, "d10": None, "d20": None},
            "notes": []}


class FakeRegistry:
    """deps.registry.read 的替身：tools 是 {工具名: 返回值或 callable(args)}，值是异常时抛出它。"""

    def __init__(self, **tools):
        self.tools = tools
        self.calls: list[tuple[str, dict]] = []

    def read(self, name: str, args: dict):
        self.calls.append((name, dict(args)))
        if name not in self.tools:
            raise ToolUnavailable(f"没有叫 {name} 的工具（提供它的模块没装上或者没起来）")
        got = self.tools[name]
        if isinstance(got, Exception):
            raise got
        return got(args) if callable(got) else got


def full_registry(**override) -> FakeRegistry:
    tools = {"market_overview": overview(), "market_sectors": sectors(), "pulse_summary": pulse_summary(),
             "chart_list_alerts": alerts(fire(ts(2026, 12, 18, 10, 31)), fire(ts(2026, 12, 17, 14, 0)),
                                         fire(ts(2026, 12, 18, 15, 50), alert="收盘后的一条")),
             "market_watchlist_events": watch_events(),
             "analyze_price_action": lambda a: price_action(a["symbol"]),
             "pulse_stock": lambda a: pulse_stock(a["symbol"], a["symbol"].endswith((".SH", ".SZ")))}
    tools.update(override)
    return FakeRegistry(**{k: v for k, v in tools.items() if v is not None})


# ---------------------------------------------------------------- 信号 ----

STRATEGIES = {"ma_cross": "均线交叉", "chandelier": "吊灯止损"}


def install_signals(monkeypatch, states: dict, as_of: str = DAY, errors: dict | None = None):
    """states：{统一代码: {策略: (state, 最近一根变了没有)}}。没列的股票每个策略都是空仓、没变。"""
    text = {"hold": "持有", "flat": "空仓", "partial": "部分持有"}
    monkeypatch.setattr(signals_mod, "signal_strategies", lambda: list(STRATEGIES))

    def row(state, changed):
        return {"state": state, "state_text": text[state], "position_pct": {"hold": 100, "flat": 0, "partial": 50}[state],
                "since": as_of if changed else "2026-11-02", "since_known": True, "bars": 1 if changed else 33,
                "changed_on_last_bar": changed, "as_of": as_of,
                "last_change": {"date": as_of, "direction": "up", "direction_text": f"转为{text[state]}", "from_pct": 0,
                                "to_pct": 100, "bars_ago": 0} if changed else None}

    def for_watchlist(items, name, params=None):
        out, errs = [], []
        for it in items:
            sym = ds.resolve(it["symbol"]).canonical
            if errors and sym in errors:
                errs.append({"symbol": sym, "name": it.get("name") or sym, "error": errors[sym]})
                continue
            state, changed = states.get(sym, {}).get(name, ("flat", False))
            out.append({"symbol": sym, "name": it.get("name"), **row(state, changed)})
        return {"strategy": {"name": name, "title": STRATEGIES[name]}, "items": out, "errors": errs, "counts": {}, "notes": []}

    def for_symbol(symbol, strategy=None, params=None):
        sym = ds.resolve(symbol).canonical
        rows = []
        for name, title in STRATEGIES.items():
            state, changed = states.get(sym, {}).get(name, ("flat", False))
            bt = {"total_return_pct": 12.5, "max_drawdown_pct": -8.0, "trades": 4, "win_rate_pct": 50.0, "exposure_pct": 40.0,
                  "buy_hold": {"total_return_pct": 30.0, "max_drawdown_pct": -20.0}}
            rows.append({"name": name, "title": title, "description": f"{title}的规则", "params": {}, **row(state, changed),
                         "text": "", "backtest": bt, "notes": []})
        return {"name": "贵州茅台", "as_of": as_of, "period": {"start": "2023-12-18", "end": as_of}, "strategies": rows,
                "skipped": [{"name": "custom", "title": "自定义条件", "reason": signals_mod.NEEDS_PARAMS["custom"]},
                            {"name": "grid", "title": "网格交易", "reason": signals_mod.NO_SIGNAL["grid"]}],
                "errors": [], "notes": ["近 3 年回测"], "disclaimer": signals_mod.DISCLAIMER}

    monkeypatch.setattr(signals_mod, "for_watchlist", for_watchlist)
    monkeypatch.setattr(signals_mod, "for_symbol", for_symbol)


# ---------------------------------------------------------------- 体检用的数据层 ----

def install_stock_data(monkeypatch, quote: dict | None = None, financials: dict | Exception | None = None,
                       news: list | None = None, dividends: list | None = None, lockups: list | None = None,
                       next_earnings: dict | None = None):
    q = {"name": "贵州茅台", "price": 39.9, "change_pct": 0.25, "time": "2026-12-18T15:00:00+08:00", "pe_ttm": 21.3,
         "pb": 0.8, "market_cap": 1.9e12, "float_market_cap": 1.9e12, "turnover_pct": 0.3, "currency": "CNY"}
    if quote is not None:
        q.update(quote)
    monkeypatch.setattr(ds, "get_quote", lambda sym: dict(q))
    fin = financials if financials is not None else {
        "basis": "累计", "currency": "CNY", "notes": [],
        "periods": [{"period": "2026-09-30", "label": "2026 三季报", "notice_date": "2026-10-25", "revenue": 1.3e11,
                     "revenue_yoy_pct": 6.3, "profit": 6.5e10, "profit_yoy_pct": -1.2, "eps": 51.6, "bps": 200.1,
                     "roe_pct": 25.1, "gross_margin_pct": 91.2}]}

    def fetch(sym):
        if sym.kind != "stock":                                   # 和真的一样：基金、指数不发请求
            return {"basis": None, "currency": None, "periods": [], "notes": ["基金、指数没有财报。"]}
        if isinstance(fin, Exception):
            raise fin
        return fin
    monkeypatch.setattr(fundamentals, "fetch", fetch)
    items = news if news is not None else [
        {"title": "贵州茅台公告分红方案", "time": "2026-12-18 19:02", "source": "新浪", "url": "https://example.com/a"}]
    monkeypatch.setattr(ds, "get_stock_news", lambda sym, limit=15: {"symbol": ds.resolve(sym).canonical, "items": items,
                                                                     "errors": []})
    monkeypatch.setattr(eastmoney, "for_codes", lambda codes, start, end: {
        "dividends": dividends if dividends is not None else [], "appointments": [],
        "lockups": lockups if lockups is not None else []})
    monkeypatch.setattr(nasdaq, "next_earnings", lambda ticker: next_earnings)
