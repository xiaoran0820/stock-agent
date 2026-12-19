"""复盘模块的路由（/api/review/…）和给助手的两个只读工具（review_daily、review_stock）。挂法见 server/registry.py 开头。

两样东西都不用模型、不打分、不下结论：每日复盘按规则汇总一个交易日（daily.py），个股体检汇齐一只股票的事实和一张
核对清单（stock.py）。别的模块的数一律经 `deps.registry.read` 取；那个模块没装上、没起来时，对应的段写「没取到」。

工具在 register() 里现建（和行情模块一样），不放成模块级的 TOOLS：tools.module_tool_definitions() 会把模块级的 TOOLS
导出给 Managed Agents，加进去就要重新 `setup export`，那由 leader 定。
"""

from __future__ import annotations

import copy
import json
from typing import Optional

from fastapi import HTTPException, Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from ...data.http import DataError
from ...markets import SymbolError
from . import daily as daily_mod
from . import render, stock as stock_mod, texts
from .db import MAX_DAYS, ReviewDB

FEATURE = "review"
TOOL_CHARS = 19_000              # 给模型的结果超过这么长就换紧凑的写法（助手那边的上限是 20000）


class DailyBody(BaseModel):
    refresh: bool = False


def _guard(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except (daily_mod.ReviewError, stock_mod.StockReviewError) as exc:
        raise HTTPException(400, str(exc)) from None
    except (SymbolError, DataError):
        raise


def _with_text(report: dict, generated: bool | None = None, latest: bool = True) -> dict:
    out = {"report": report, "markdown": render.markdown(report), "notify_text": render.notify_text(report, latest=latest)}
    if generated is not None:
        out["generated"] = generated
    return out


def daily_for_model(report: dict, latest: bool = True) -> dict:
    """给模型的每日复盘：Markdown 一份，太长就换紧凑的。latest：是不是最近一个收完盘的交易日的那份。"""
    out = {"date": report["date"], "weekday": report.get("weekday"), "generated_at": report.get("generated_at"),
           "headline": report.get("headline"), "missing": report.get("missing") or [],
           "markdown": render.markdown(report), "notify_text": render.notify_text(report, latest=latest),
           "reminder": "这是按规则汇总的事实，不是推荐，也不预测涨跌；引用时写明截至哪天、哪些段没取到。"}
    if len(json.dumps(out, ensure_ascii=False, separators=(",", ":"))) > TOOL_CHARS:
        out["markdown"] = render.markdown(report, compact=True)
        out["compact"] = True
    return out


def stock_for_model(report: dict) -> dict:
    """给模型的个股体检：去掉页面才用的字段；太长再去掉回测和原话。"""
    out = copy.deepcopy(report)
    out.pop("titles", None)
    out.pop("note_keys", None)
    s = out["sections"]
    if s.get("signals", {}).get("status") == "ok":
        for r in s["signals"]["strategies"]:
            for k in ("since_known", "description"):
                r.pop(k, None)
    if s.get("news", {}).get("status") == "ok":
        for n in s["news"]["items"]:
            n.pop("url", None)
    if s.get("trend", {}).get("status") == "ok":
        s["trend"]["ma"] = {k: v["value"] for k, v in s["trend"]["ma"].items()}
    out["reminder"] = ("这是按规则汇总的事实和一张核对清单，不打分、不下结论，不是推荐；"
                       "引用时写明截至哪天、出处，哪些段没取到。")

    def size() -> int:
        return len(json.dumps(out, ensure_ascii=False, separators=(",", ":"), default=str))

    if size() > TOOL_CHARS and s.get("signals", {}).get("status") == "ok":
        for r in s["signals"]["strategies"]:
            r.pop("backtest", None)
        s["signals"]["notes"] = s["signals"]["notes"][:2]
    if size() > TOOL_CHARS:
        out["notes"] = out["notes"][:3]
        for key in ("price_action",):
            if s.get(key, {}).get("status") == "ok":
                s[key]["notes"] = []
    return out


def register(deps):
    db = ReviewDB(deps.settings.data_dir / "review.db")

    def read(name: str, args: dict):
        if deps.registry is None:
            from ..registry import ToolUnavailable
            raise ToolUnavailable("模块注册表还没装好")
        return deps.registry.read(name, args)

    src = daily_mod.Sources(read=read, watchlist=deps.store.watchlist)
    daily = daily_mod.Daily(db, src)
    stocks = stock_mod.Stocks(read)
    app = deps.app

    # ---------------------------------------------------------- 每日复盘 ----
    @app.get("/api/review/meta")
    def meta():
        return {"daily_sections": texts.DAILY_SECTIONS, "stock_sections": texts.STOCK_SECTIONS,
                "checklist": [{"id": i, "group": g, "condition": c} for i, g, c in texts.CHECKLIST],
                "results": texts.CHECK_RESULT, "boundary": texts.BOUNDARY, "stored": db.count(), "max_days": MAX_DAYS}

    @app.post("/api/review/daily")
    def latest(body: Optional[DailyBody] = None):
        report, generated = _guard(daily.latest, refresh=bool(body and body.refresh))
        return _with_text(report, generated)

    @app.get("/api/review/daily/list")
    def history(limit: int = Query(60, ge=1, le=MAX_DAYS), before: Optional[str] = Query(None, max_length=10)):
        if before is not None and not render.is_date(before):
            raise HTTPException(400, "before 要写成 YYYY-MM-DD")
        return {"items": db.list(limit, before), "total": db.count()}

    @app.get("/api/review/daily/{day}")
    def one(day: str):
        if not render.is_date(day):
            raise HTTPException(400, "日期要写成 YYYY-MM-DD")
        report = db.get(day)
        if report is None:
            raise HTTPException(404, f"没有 {day} 的复盘（只存生成过的那几天）")
        return _with_text(report, latest=False)

    @app.get("/api/review/daily/{day}/markdown")
    def as_markdown(day: str, download: bool = False):
        if not render.is_date(day):
            raise HTTPException(400, "日期要写成 YYYY-MM-DD")
        report = db.get(day)
        if report is None:
            raise HTTPException(404, f"没有 {day} 的复盘")
        headers = {"Content-Disposition": f'attachment; filename="{render.filename(report)}"'} if download else {}
        return PlainTextResponse(render.markdown(report), media_type="text/markdown; charset=utf-8", headers=headers)

    # ---------------------------------------------------------- 个股体检 ----
    @app.get("/api/review/stock/{symbol}")
    def checkup(symbol: str, refresh: bool = False):
        return _guard(stocks.get, symbol[:40], refresh=refresh)

    # ---------------------------------------------------------- 工具 ----
    def t_daily(args: dict) -> dict:
        day = str(args.get("date") or "").strip()
        if day:
            if not render.is_date(day):
                raise ValueError("date 要写成 YYYY-MM-DD")
            report = db.get(day)
            if report is None:
                have = [x["date"] for x in db.list(5)]
                raise ValueError(f"没有 {day} 的复盘：只存生成过的那几天" + (f"，最近的是 {'、'.join(have)}" if have else "，现在一份也没有"))
            return daily_for_model(report, latest=False)
        try:
            report, _ = daily.latest()
        except daily_mod.ReviewError as exc:
            raise ValueError(str(exc)) from None
        return daily_for_model(report)

    def t_stock(args: dict) -> dict:
        symbol = str(args.get("symbol") or "").strip()
        if not symbol:
            raise ValueError("缺少参数 symbol")
        try:
            return stock_for_model(stocks.get(symbol[:40]))
        except (stock_mod.StockReviewError, SymbolError) as exc:
            raise ValueError(str(exc)) from None

    tools = [
        {
            "name": "review_daily",
            "title": "每日复盘",
            "description": (
                "A 股最近一个收完盘的交易日的复盘（不用模型、按规则汇总）：主要指数、涨跌家数、盘面（涨停梯队、龙虎榜、行业资金）、"
                "申万一级行业涨跌、默认自选股当天的表现和 11 个内置策略的信号有没有变、那天触发过的图表警报、之后 7 天自选股的事件。"
                "不给 date 时取最近一个收完盘的交易日（存过就用存下来的，没有就现生成一份，第一次要几十秒）；给 date（YYYY-MM-DD）"
                "只查存下来的。取不到的段会写明「没取到」和原因。返回 Markdown 和一段适合发通知的短文字。只是已经发生的事实的汇总，"
                "不预测涨跌，不是推荐。"),
            "effects": ["read"],
            "input_schema": {"type": "object", "properties": {
                "date": {"type": "string", "description": "要看哪一天（YYYY-MM-DD，只查存下来的）；不给就是最近一个收完盘的交易日"}}},
            "handler": t_daily,
        },
        {
            "name": "review_stock",
            "title": "个股体检",
            "description": (
                "一只股票的体检（不用模型）：走势位置（52 周高低、均线、涨跌幅、波动、量比）、全部内置策略现在的信号和近 3 年回测摘要、"
                "价格行为的诊断和关键位、估值（市盈率、市净率、市值）和最近几期财务摘要、盘面（涨跌停、龙虎榜、主力资金，只有 A 股）、"
                "之后 60 天的财报分红解禁、最近的新闻标题，加一张核对清单（每条是写明的条件和取到的数，是 / 否 / 没取到 / 不适用）。"
                "不打分、不下结论，不是推荐。同一只 2 分钟内重复查用上次的结果。"),
            "effects": ["read"],
            "input_schema": {"type": "object", "required": ["symbol"], "properties": {
                "symbol": {"type": "string", "description": "股票代码，如 600519、00700.HK、AAPL；指数、基金也行（没有财报和盘面）"}}},
            "handler": t_stock,
        },
    ]

    def close() -> None:
        db.close()

    app.state.review = {"db": db, "daily": daily, "stocks": stocks}      # 测试里拿得到；别的模块不要直接用
    return {"features": [FEATURE], "tools": tools, "close": close}
