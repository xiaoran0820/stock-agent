"""盘面模块的路由：/api/pulse/…（挂法见 server/registry.py 开头的说明；方案在 docs/qfin-plan.md 3.2、3.6）。

A 股的涨停梯队、龙虎榜、资金流向。只摆已经发生的事实，没有任何交易能力；给助手的工具都是只读的。
register 里不联网：第一次有人打开页面或调用工具时才去取数。
"""

from __future__ import annotations

from datetime import date as Date
from typing import Optional

from fastapi import HTTPException, Query

from ...data.http import DataError
from . import source as src
from . import texts
from .service import FLOW_MAX_DAYS, Pulse

TOOL_TOP = 10                   # 工具返回的龙虎榜、板块排行前后各几个
TOOL_FLOW_DAYS = 20


def guard(fn, *args, **kwargs):
    """请求不对（PulseError，以及 source 里板块种类、代码不对的 ValueError）回 400；数据源的问题（DataError）
    交给应用统一回 502，页面显示原因和"重试"。"""
    try:
        return fn(*args, **kwargs)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


# ------------------------------------------------------------ 给助手的精简版 ----
def _limit_brief(got: dict) -> dict:
    """涨停梯队给模型的版本：名单只留认得出的几个字段，免得太长。"""
    def stock(r: dict, keys: tuple) -> dict:
        return {k: r.get(k) for k in ("symbol", "name") + keys}
    y = got.get("yesterday")
    return {
        "date": got["date"], "pending": got["pending"], "available": got["available"], "summary": got["summary"],
        "ladder": [{"boards": g["boards"], "count": g["count"],
                    "stocks": [stock(r, ("change_pct", "first_seal", "opened", "seal_fund", "industry")) for r in g["items"]]}
                   for g in got["ladder"]],
        "broken": [stock(r, ("change_pct", "first_seal", "opened")) for r in got["broken"]],
        "down": [stock(r, ("change_pct", "days", "seal_fund")) for r in got["down"]],
        "yesterday_by_boards": y["by_boards"] if y else None,
        "notes": got["notes"], "reminder": texts.FACTS_ONLY,
    }


def _billboard_brief(got: dict) -> dict:
    keep = ("symbol", "name", "change_pct", "net_buy", "buy", "sell", "amount", "reasons", "multi_day")
    items = got["items"]
    top = [{k: x.get(k) for k in keep} for x in items[:TOOL_TOP]]
    bottom = [{k: x.get(k) for k in keep} for x in reversed(items[-TOOL_TOP:]) if (x.get("net_buy") or 0) < 0]
    notes = list(got["notes"])
    if got["skipped"]:
        notes.append(f"另有 {len(got['skipped'])} 条不是 A 股股票（{'、'.join(got['skipped'][:5])}），没列")
    return {"date": got["date"], "count": got["count"], "partial": got["partial"], "top_net_buy": top,
            "bottom_net_buy": bottom, "notes": notes, "reminder": texts.FACTS_ONLY}


def _sector_brief(got: dict) -> dict:
    keep = ("name", "main", "main_pct", "main_5d", "change_pct", "amount")
    return {"kind": got["kind"], "kind_name": got["kind_name"], "date": got["date"], "pending": got["pending"],
            "total": got["total"], "fetched_at": got["fetched_at"],
            "top": [{k: r.get(k) for k in keep} for r in got["items"]],
            "bottom": [{k: r.get(k) for k in keep} for r in got["bottom"]],
            "notes": got["notes"], "reminder": texts.FACTS_ONLY}


TOOL_SPECS = [
    {"name": "pulse_summary", "title": "看 A 股盘面汇总",
     "description": "A 股某个交易日的盘面汇总：涨停数、跌停数、炸板数、炸板率（0~1）、最高连板和连板梯队的名单，"
                    "龙虎榜上榜只数和净买额最多的 5 只，申万一级行业主力净流入最多、最少的各 5 个（板块的数只有最近一个交易日的）。"
                    "date 写成 2026-12-18，不给就是最近一个交易日；哪一块没取到就是 null，原因在 notes。"
                    "「主力资金」是数据方按成交金额大小分档估的，不知道到底是谁在买。"
                    "这些都是已经发生的事实，不代表后面会怎样，不是推荐。只读。",
     "effects": ["read"],
     "input_schema": {"type": "object", "properties": {
         "date": {"type": "string", "maxLength": 10, "description": "交易日，如 2026-12-18；不给就是最近一个交易日"}}}},
    {"name": "pulse_stock", "title": "看一只 A 股的盘面情况",
     "description": "一只 A 股个股最近一个交易日的盘面情况：涨停、炸板还是跌停（limit.state 是 up / broken / down / null）和连板数，"
                    "近一年上龙虎榜几次（按交易日算）、最近一次是哪天，当天和近 5 日的主力净流入（元；「主力」是数据方按成交金额大小分档估的，不知道到底是谁在买）。"
                    "港股、美股、指数、ETF 返回 supported=false。这些都是已经发生的事实，不代表后面会怎样，不是推荐。只读。",
     "effects": ["read"],
     "input_schema": {"type": "object", "properties": {
         "symbol": {"type": "string", "maxLength": 20, "description": "代码或名称，如 600519、600519.SH、贵州茅台"}},
         "required": ["symbol"]}},
    {"name": "pulse_limit", "title": "看 A 股涨停梯队",
     "description": "A 股某个交易日的涨停梯队：按连板数分组的涨停股（含首板，带首次封板时间、开板次数、封板资金），"
                    "炸板的（碰过涨停没封住）、跌停的，以及上一个交易日涨停的股票这一天接着涨停的比例（按连板数分组）。"
                    "东方财富只给最近两三周的。date 不给就是最近一个交易日。"
                    "这些都是已经发生的事实，不代表后面会怎样，不是推荐。只读。",
     "effects": ["read"],
     "input_schema": {"type": "object", "properties": {
         "date": {"type": "string", "maxLength": 10, "description": "交易日，如 2026-12-18"}}}},
    {"name": "pulse_billboard", "title": "看 A 股龙虎榜",
     "description": "A 股某个交易日的龙虎榜：不给 symbol 时是当天上榜的股票，按榜上席位的净买额排的前后各 10 只，带上榜原因；"
                    "给了 symbol 是那只股票那天买入、卖出前五的席位（营业部或机构专用等，原样照抄，不贴「游资」之类的标签）。"
                    "净买额只是榜上那几个席位的，不是全部买卖。date 不给就是最近一个交易日（还没出时退到前一个交易日并写明）。"
                    "这些都是已经发生的事实，不代表后面会怎样，不是推荐。只读。",
     "effects": ["read"],
     "input_schema": {"type": "object", "properties": {
         "date": {"type": "string", "maxLength": 10, "description": "交易日，如 2026-12-18"},
         "symbol": {"type": "string", "maxLength": 20, "description": "要看席位时给股票代码或名称"}}}},
    {"name": "pulse_sector_flow", "title": "看 A 股板块资金流向",
     "description": "A 股板块此刻（收盘后是最近一个交易日）的主力净流入排行：kind 是 hy（申万一级行业）、hy2（申万二级行业）、"
                    "gn（概念板块），返回最多、最少的各 limit 个（默认 10），金额是元。只有最近一个交易日的，查不了以前的。"
                    "「主力资金」是数据方按成交金额大小分档估的，不知道到底是谁在买；所有档加起来约等于 0。"
                    "这些都是已经发生的事实，不代表后面会怎样，不是推荐。只读。",
     "effects": ["read"],
     "input_schema": {"type": "object", "properties": {
         "kind": {"type": "string", "enum": list(src.SECTOR_KINDS)},
         "limit": {"type": "integer", "minimum": 1, "maximum": 30}}}},
    {"name": "pulse_stock_flow", "title": "看一只 A 股的资金流向",
     "description": "一只 A 股个股按日的资金流向：每天的主力、超大单、大单、中单、小单净流入（元）和主力净占比（%），"
                    "以及近 1、5、10、20、60 日的合计。days 是返回最近多少天的明细（默认 20，最多 120）。"
                    "分档是数据方按成交金额估的，不知道到底是谁在买；四档加起来约等于 0。"
                    "这些都是已经发生的事实，不代表后面会怎样，不是推荐。只读。",
     "effects": ["read"],
     "input_schema": {"type": "object", "properties": {
         "symbol": {"type": "string", "maxLength": 20, "description": "代码或名称，如 000721、西安饮食"},
         "days": {"type": "integer", "minimum": 1, "maximum": FLOW_MAX_DAYS}}, "required": ["symbol"]}},
]


def _tools(pulse: Pulse) -> list[dict]:
    def text(args: dict, key: str, cap: int = 20) -> Optional[str]:
        v = args.get(key)
        if v is None:
            return None
        v = str(v).strip()
        if len(v) > cap:
            raise ValueError(f"{key} 太长了")
        return v or None

    def clamp(args: dict, key: str, default: int, lo: int, hi: int) -> int:
        try:
            n = int(args.get(key) if args.get(key) is not None else default)
        except (TypeError, ValueError):
            raise ValueError(f"{key} 要是整数") from None
        return max(lo, min(n, hi))

    def t_summary(args):
        return pulse.summary(text(args, "date", 10))

    def t_stock(args):
        return pulse.stock(text(args, "symbol") or "")

    def t_limit(args):
        return _limit_brief(pulse.limit(pulse.resolve_day(text(args, "date", 10))))

    def t_billboard(args):
        symbol = text(args, "symbol")
        if symbol:
            return {**pulse.seats(text(args, "date", 10), symbol), "reminder": texts.FACTS_ONLY}
        return _billboard_brief(pulse.billboard(text(args, "date", 10)))

    def t_sector(args):
        kind = text(args, "kind", 4) or "hy"
        return _sector_brief(pulse.sector_flow(kind, clamp(args, "limit", TOOL_TOP, 1, 30)))

    def t_stock_flow(args):
        sym = pulse.stock_symbol(text(args, "symbol") or "")
        got = pulse.stock_flow(sym, clamp(args, "days", TOOL_FLOW_DAYS, 1, FLOW_MAX_DAYS))
        return {**got, "reminder": texts.FACTS_ONLY}

    handlers = {"pulse_summary": t_summary, "pulse_stock": t_stock, "pulse_limit": t_limit,
                "pulse_billboard": t_billboard, "pulse_sector_flow": t_sector, "pulse_stock_flow": t_stock_flow}

    def wrap(fn):
        def run(args):
            try:
                return fn(args if isinstance(args, dict) else {})
            except DataError as exc:                    # 数据源没给：原因原样告诉模型
                raise ValueError(str(exc)) from None
        return run

    return [{**spec, "handler": wrap(handlers[spec["name"]])} for spec in TOOL_SPECS]


# ------------------------------------------------------------ 挂路由 ----
def register(deps):
    pulse = Pulse()
    app = deps.app
    app.state.pulse = pulse                             # 测试里拿得到；别的模块不要直接用（走 deps.registry.read）

    @app.get("/api/pulse/meta")
    def meta():
        days = pulse.trading_days()
        latest = days["latest"]
        d = Date.fromisoformat(latest)
        return {"days": days["days"], "latest": latest, "estimated": days["estimated"],
                "notes": [days["note"]] if days["note"] else [],
                "pending": pulse.pools_pending(d), "flow_pending": pulse.flow_pending(d),
                "tabs": {k: {"title": v["title"], "notes": texts.tab_notes(k)} for k, v in texts.TABS.items()},
                "sector_kinds": src.SECTOR_KINDS, "terms": texts.TERMS, "facts": texts.FACTS_ONLY,
                "flow_max_days": FLOW_MAX_DAYS}

    @app.get("/api/pulse/limit")
    def limit(date: Optional[str] = Query(None, max_length=10)):
        return guard(lambda: pulse.limit(pulse.resolve_day(date)))

    @app.get("/api/pulse/billboard")
    def billboard(date: Optional[str] = Query(None, max_length=10)):
        return guard(pulse.billboard, date)

    @app.get("/api/pulse/billboard/seats")
    def billboard_seats(symbol: str = Query(..., max_length=20), date: Optional[str] = Query(None, max_length=10)):
        return guard(pulse.seats, date, symbol)

    @app.get("/api/pulse/billboard/stock")
    def billboard_stock(symbol: str = Query(..., max_length=20)):
        return guard(lambda: pulse.stock_billboard(pulse.stock_symbol(symbol)))

    @app.get("/api/pulse/flow/sectors")
    def flow_sectors(kind: str = Query("hy", max_length=4), limit: int = Query(0, ge=0, le=1000)):
        return guard(pulse.sector_flow, kind, limit)

    @app.get("/api/pulse/flow/stock")
    def flow_stock(symbol: str = Query(..., max_length=20), days: int = Query(TOOL_FLOW_DAYS, ge=1, le=FLOW_MAX_DAYS)):
        return guard(lambda: pulse.stock_flow(pulse.stock_symbol(symbol), days))

    @app.get("/api/pulse/summary")
    def summary(date: Optional[str] = Query(None, max_length=10)):
        return guard(pulse.summary, date)

    @app.get("/api/pulse/stock")
    def stock(symbol: str = Query(..., max_length=20)):
        return guard(pulse.stock, symbol)

    return {"features": ["pulse"], "tools": _tools(pulse)}
