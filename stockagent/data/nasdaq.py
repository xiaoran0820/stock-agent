"""纳斯达克网站的接口：美股财报日历。2026-12-08 起（终端版的行情模块，事件日历用）。

2026-12-08 实测（样本在 tests/market2_samples/nasdaq_*.json）：
- 某一天的财报：GET https://api.nasdaq.com/api/calendar/earnings?date=YYYY-MM-DD
  → {"data": {"asOf", "headers", "rows": [{symbol, name, time, marketCap, fiscalQuarterEnding, epsForecast, noOfEsts,
  lastYearRptDt, lastYearEPS}]}}。time 是 time-pre-market（盘前）/ time-after-hours（盘后）/ time-not-supplied。
  数据来自 Zacks（接口里这么写的），是"预计"的日期，公司正式确认前可能变。
- 某只股票的下一次财报：GET https://api.nasdaq.com/api/analyst/{代码}/earnings-date
  → data.announcement 形如 "Earnings announcement* for AVGO: Dec 09, 2026"；没有日期时 reportText 说供应商没给。
- 要带浏览器那样的 Referer / Accept，不带容易被拒；这个模块自己按 1 秒 1 次。
"""

from __future__ import annotations

import re
import threading
import time
from datetime import date, datetime

from . import http
from .http import DataError

CALENDAR_URL = "https://api.nasdaq.com/api/calendar/earnings"
SYMBOL_URL = "https://api.nasdaq.com/api/analyst/{symbol}/earnings-date"
HEADERS = {"Referer": "https://www.nasdaq.com/", "Origin": "https://www.nasdaq.com",
           "Accept": "application/json, text/plain, */*"}
SOURCE = "nasdaq"
MIN_INTERVAL = 1.0
TIMES = {"time-pre-market": "盘前", "time-after-hours": "盘后", "time-not-supplied": ""}

_lock = threading.Lock()
_last = 0.0


def _pace() -> None:
    global _last
    with _lock:
        wait = _last + MIN_INTERVAL - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last = time.monotonic()


def _error(message: str) -> DataError:
    from . import health
    health.report(SOURCE, ok=False, error=message)
    return DataError(message)


def _money(text) -> float | None:
    """"$1,514,099,970,000" / "($0.12)" / "N/A" -> 数。"""
    s = str(text or "").strip()
    if not s or s.upper() in ("N/A", "--", "NA"):
        return None
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()").replace("$", "").replace(",", "").strip()
    try:
        x = float(s)
    except ValueError:
        return None
    return -x if neg else x


def _us_day(text) -> str | None:
    try:
        return datetime.strptime(str(text or "").strip(), "%m/%d/%Y").date().isoformat()
    except ValueError:
        return None


def parse_calendar(data, day: date) -> list[dict]:
    """某一天的财报日历 -> [{symbol, name, date, time, fiscal_quarter, eps_forecast, estimates, market_cap,
    last_year_date, last_year_eps}]。那天没有财报时 rows 是 null，返回空。"""
    if not isinstance(data, dict):
        raise _error("纳斯达克财报日历返回的格式不对")
    body = data.get("data")
    if body is None:
        status = data.get("status") if isinstance(data.get("status"), dict) else {}
        if status.get("rCode") in (200, "200"):
            return []
        raise _error(f"纳斯达克财报日历返回错误：{str(data.get('message') or status)[:80]}")
    if not isinstance(body, dict):
        raise _error("纳斯达克财报日历返回的格式不对")
    rows = body.get("rows")
    if rows is None:
        return []
    if not isinstance(rows, list):
        raise _error("纳斯达克财报日历返回的格式不对（rows）")
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        sym = str(r.get("symbol") or "").strip().upper()
        if not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", sym):
            continue
        est = str(r.get("noOfEsts") or "").strip()
        out.append({"symbol": f"{sym.replace('/', '.')}.US", "ticker": sym, "name": str(r.get("name") or "").strip(),
                    "date": day.isoformat(), "time": TIMES.get(str(r.get("time") or ""), ""),
                    "fiscal_quarter": str(r.get("fiscalQuarterEnding") or "").strip(),
                    "eps_forecast": _money(r.get("epsForecast")), "estimates": int(est) if est.isdigit() else None,
                    "market_cap": _money(r.get("marketCap")),
                    "last_year_date": _us_day(r.get("lastYearRptDt")), "last_year_eps": _money(r.get("lastYearEPS"))})
    return out


def earnings_on(day: date) -> list[dict]:
    _pace()
    data = http.get_json(CALENDAR_URL, params={"date": day.isoformat()}, headers=HEADERS, timeout=10)
    return parse_calendar(data, day)


_RE_ANNOUNCE = re.compile(r"([A-Z][a-z]{2})\s+(\d{1,2}),\s*(\d{4})")


def parse_symbol_date(data, ticker: str) -> dict | None:
    """单只股票的下一次财报 -> {date, time, text} 或 None（供应商没给日期）。"""
    if not isinstance(data, dict) or not isinstance(data.get("data"), dict):
        status = data.get("status") if isinstance(data, dict) and isinstance(data.get("status"), dict) else {}
        if isinstance(data, dict) and data.get("data") is None and status.get("rCode") in (200, "200"):
            return None
        raise _error("纳斯达克财报日期返回的格式不对")
    body = data["data"]
    m = _RE_ANNOUNCE.search(str(body.get("announcement") or ""))
    if not m:
        return None
    try:
        d = datetime.strptime(" ".join(m.groups()), "%b %d %Y").date()
    except ValueError:
        return None
    text = str(body.get("reportText") or "")
    when = "盘后" if "after market close" in text else "盘前" if "before market open" in text else ""
    return {"ticker": ticker, "date": d.isoformat(), "time": when, "expected": "expected" in text}


def next_earnings(ticker: str) -> dict | None:
    t = str(ticker or "").strip().upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", t):
        raise ValueError("美股代码不对")
    _pace()
    data = http.get_json(SYMBOL_URL.format(symbol=t.replace(".", "-")), headers=HEADERS, timeout=10)
    return parse_symbol_date(data, t)
