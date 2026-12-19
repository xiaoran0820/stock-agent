"""数据源页：每个来源用在哪、最近一次成功和失败、有没有被限流，可以逐个测一下。2026-12-08 起。

状态来自 data/health.py（每次请求由 data/http.py 记一笔）；这里加上"测一下"：每个来源发一次最便宜的请求。
TalyxTerminal 的数据源页也是这样：出问题的排在最前、写明原因，有"全部测一遍"（页面逐个调这里的接口，一个一个来）。
同一个来源 COOLDOWN 秒内只测一次，免得点得快了去碰限流（腾讯的复权日 K 尤其容易被封）。
"""

from __future__ import annotations

import threading
import time
from datetime import date, datetime, timedelta

from ...data import crypto, eastmoney, futures, health, nasdaq, sina, tencent, wscn
from ...data import news as news_src
from ...data.http import DataError
from ...markets import CN_TZ, parse_symbol

COOLDOWN = 60.0


def _probe_fqkline():
    # 只取 5 根：照 CLAUDE.md 说的办法看复权接口是不是还通
    return tencent._kline_page("fqkline/get", "sh600036", None, 5, "qfq")


PROBES = {
    "tencent_quote": lambda: tencent.quotes([parse_symbol("000001.SH")]) or _empty("没有返回上证指数的行情"),
    "tencent_kline": lambda: tencent.corporate_actions(parse_symbol("600519.SH"), date.today() - timedelta(days=5)),
    "tencent_fqkline": _probe_fqkline,
    "tencent_mkline": lambda: tencent.minute_kline(parse_symbol("000001.SH"), 5, 5),
    "tencent_detail": lambda: tencent.detail_timeline(parse_symbol("600519.SH"))["day"] or _empty("没有返回分笔的目录"),
    "tencent_rank": lambda: tencent.rank_list("CN", "aStock", "priceRatio", "down", 0, 1),
    "tencent_search": lambda: tencent.search("600519", 1),
    "tencent_news": lambda: tencent.stock_news(parse_symbol("600519.SH"), 1),
    "eastmoney_news": lambda: news_src._flash_eastmoney(1),
    "eastmoney_notice": lambda: news_src.announcements(parse_symbol("600519.SH"), 1),
    "eastmoney_datacenter": lambda: eastmoney.lockups(_today(), _today()),
    "cls": lambda: news_src._flash_cls(1),
    "sina_flash": lambda: news_src._flash_sina(1),
    "sina_quote": lambda: sina.quotes(["DINIW"]) or _empty("没有返回美元指数"),
    "sina_us_mink": lambda: sina.us_minute_kline(parse_symbol("AAPL.US"), 60),
    "nasdaq": lambda: nasdaq.next_earnings("AAPL"),
    "wscn": lambda: wscn.macro_calendar(_today(), _today()),
    "binance": lambda: crypto.klines("BTCUSDT", "1d", 1),
    "binance_futures": lambda: futures.funding_rates("BTCUSDT", 1)["items"] or _empty("没有返回比特币永续的资金费率"),
}
NOT_TESTED = {
    "eastmoney_article": "要给一篇具体的文章才能测，打开快讯里的文章时会用到它",
    "sina_history": "只有离线的研究工具（backtest/rl_pool、signal_lab）用它，网页不用",
    # 盘面模块（server/pulse）的两台主机：取数的代码在那个模块里，这里不 import 别的模块；状态照样记、照样显示
    "eastmoney_pool": "打开「盘面」页的涨停梯队就会用到它，在那里看得到取没取到",
    "eastmoney_fflow": "在「盘面」页查一只股票的资金流向时用到它；这个接口取得密了会断开连接，所以不在这里另发请求",
}

_lock = threading.Lock()
_last_test: dict[str, float] = {}


def _today() -> date:
    return datetime.now(CN_TZ).date()


def _empty(message: str):
    raise DataError(message)


class SourceError(ValueError):
    pass


def overview() -> dict:
    rows = health.snapshot()
    for r in rows:
        r["testable"] = r["id"] in PROBES
        r["not_tested_reason"] = NOT_TESTED.get(r["id"], "")
    bad = [r for r in rows if r["state"] in ("failing", "limited")]
    return {"sources": rows, "problems": len(bad), "cooldown": COOLDOWN,
            "notes": ["状态是这次启动以来（和上次关掉之前存下的）每次请求的结果；"
                      "「被限流」是数据源回了 429、418，或者腾讯复权日 K 回了 501。",
                      "都是公开、不要密钥的接口，没有公开文档，可能改版或限流；软件里取数都有缓存，不会定时去刷。"]}


def test(source_id: str, now: float | None = None) -> dict:
    if source_id not in PROBES:
        if source_id in NOT_TESTED:
            raise SourceError(f"这个来源不在这里测：{NOT_TESTED[source_id]}")
        raise SourceError("没有这个数据源")
    now = time.time() if now is None else now
    with _lock:
        last = _last_test.get(source_id, 0.0)
        if now - last < COOLDOWN:
            wait = int(COOLDOWN - (now - last)) + 1
            raise SourceError(f"刚测过，{wait} 秒后再试（免得去碰数据源的限流）")
        _last_test[source_id] = now
    before = (health.get(source_id) or {}).get("last_fail_at")
    started = time.monotonic()
    try:
        PROBES[source_id]()
        ok, error = True, ""
    except (DataError, ValueError) as exc:
        ok, error = False, str(exc)
        if (health.get(source_id) or {}).get("last_fail_at") == before:
            health.report(source_id, ok=False, error=error)     # 内容不对、http 层没记到的，这里补一笔
    ms = int((time.monotonic() - started) * 1000)
    return {"id": source_id, "ok": ok, "error": error, "ms": ms, "source": health.get(source_id)}


def reset_cooldown() -> None:
    with _lock:
        _last_test.clear()
