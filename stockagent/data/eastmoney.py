"""东方财富数据中心（datacenter-web）：A 股的分红送转、财报披露预约、限售解禁。2026-12-08 起（终端版的行情模块，事件日历用）。

接口 https://datacenter-web.eastmoney.com/api/data/v1/get?reportName=…&columns=…&filter=…&pageSize=…&pageNumber=…
2026-12-08 实测（样本在 tests/market2_samples/em_*.json）：
- 有数据：{"success": true, "code": 0, "result": {"pages", "count", "data": [...]}}；
- 没有数据：{"success": false, "code": 9201, "message": "返回数据为空", "result": null}。这是"这段时间没有"，不是故障；
- 别的 code 一律当错误。
- 财报披露预约按 REPORT_DATE 查当期还没出来的时候（比如 12 月查 2026 年报）回 9201：预约要到 12 月底、1 月才陆续公布。
  所以按"预约披露日期"（APPOINT_PUBLISH_DATE）的区间查，不按报告期查。
- 限速：这个模块自己按 1 秒 1 次（TalyxTerminal 的说明里对这个主机也是 1 次/秒）。研究模块的 rl_pool 也用这个主机，
  各管各的；http.py 统一的 0.06 秒对它太快。
- 一次最多取 MAX_PAGES 页，超过就报错（让调用方缩小日期范围），不拿一部分当全部。
"""

from __future__ import annotations

import threading
import time
from datetime import date

from ..markets import SymbolError, parse_symbol
from . import http
from .http import DataError

URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
SOURCE = "eastmoney_datacenter"
MIN_INTERVAL = 1.0
PAGE_SIZE = 500
MAX_PAGES = 12
EMPTY_CODE = 9201

DIVIDENDS = ("RPT_SHAREBONUS_DET", "EX_DIVIDEND_DATE",
             "SECUCODE,SECURITY_CODE,SECURITY_NAME_ABBR,IMPL_PLAN_PROFILE,EX_DIVIDEND_DATE,EQUITY_RECORD_DATE,"
             "ASSIGN_PROGRESS,PRETAX_BONUS_RMB,BONUS_IT_RATIO,BONUS_RATIO,IT_RATIO,DIVIDENT_RATIO,PLAN_NOTICE_DATE,"
             "REPORT_DATE")
APPOINTMENTS = ("RPT_PUBLIC_BS_APPOIN", "APPOINT_PUBLISH_DATE",
                "SECUCODE,SECURITY_CODE,SECURITY_NAME_ABBR,REPORT_DATE,REPORT_TYPE_NAME,FIRST_APPOINT_DATE,"
                "FIRST_CHANGE_DATE,SECOND_CHANGE_DATE,THIRD_CHANGE_DATE,APPOINT_PUBLISH_DATE,ACTUAL_PUBLISH_DATE,"
                "IS_PUBLISH,TRADE_MARKET")
LOCKUPS = ("RPT_LIFT_STAGE", "FREE_DATE",
           "SECUCODE,SECURITY_CODE,SECURITY_NAME_ABBR,FREE_DATE,CURRENT_FREE_SHARES,ABLE_FREE_SHARES,LIFT_MARKET_CAP,"
           "FREE_SHARES_TYPE,TOTAL_RATIO,FREE_RATIO,BATCH_HOLDER_NUM")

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


def parse_page(data) -> tuple[list[dict], int, int]:
    """一页返回 -> (行, 总条数, 总页数)。9201（没有数据）返回空。"""
    if not isinstance(data, dict):
        raise _error("东方财富数据中心返回的格式不对")
    code = data.get("code")
    if code == EMPTY_CODE or str(code) == str(EMPTY_CODE):
        return [], 0, 0
    if code not in (0, "0") or not data.get("success", True):
        raise _error(f"东方财富数据中心返回错误：{str(data.get('message') or code)[:80]}")
    result = data.get("result")
    if not isinstance(result, dict) or not isinstance(result.get("data"), list):
        raise _error("东方财富数据中心返回的格式不对（没有 data）")
    try:
        count, pages = int(result.get("count") or 0), int(result.get("pages") or 0)
    except (TypeError, ValueError):
        raise _error("东方财富数据中心返回的总数不对") from None
    return [r for r in result["data"] if isinstance(r, dict)], count, pages


def query(report: tuple[str, str, str], flt: str, sort_desc: bool = False) -> list[dict]:
    """按条件取全部行（自动翻页）。条数对不上、页数超过 MAX_PAGES 都报错。"""
    name, sort_col, columns = report
    rows: list[dict] = []
    page, count, pages = 1, 0, 1
    while page <= pages:
        _pace()
        data = http.get_json(URL, params={"reportName": name, "columns": columns, "filter": flt,
                                          "sortColumns": f"{sort_col},SECURITY_CODE",
                                          "sortTypes": f"{'-1' if sort_desc else '1'},1",
                                          "pageSize": PAGE_SIZE, "pageNumber": page,
                                          "source": "WEB", "client": "WEB"}, timeout=10)
        got, count_now, pages_now = parse_page(data)
        if page == 1:
            count, pages = count_now, pages_now
            if pages > MAX_PAGES:
                raise DataError(f"这段时间的记录太多（{count} 条），请缩小日期范围")
        elif count_now != count:
            raise DataError("东方财富的记录在翻页期间变了，请稍后再试")
        rows.extend(got)
        page += 1
    if len(rows) < count:
        raise DataError(f"东方财富的记录没有取全（{len(rows)}/{count} 条），没有用不完整的数据")
    return rows


def _day(v) -> str | None:
    text = str(v or "")[:10]
    return text if len(text) == 10 and text[4] == "-" and text[7] == "-" else None


def _num(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x and abs(x) != float("inf") else None


def _pct(v) -> float | None:
    x = _num(v)
    return x * 100 if x is not None else None


def _symbol(row: dict) -> str | None:
    code = str(row.get("SECUCODE") or "")
    try:
        return parse_symbol(code).canonical
    except SymbolError:
        return None


def _range(col: str, start: date, end: date) -> str:
    return f"({col}>='{start.isoformat()}')({col}<='{end.isoformat()}')"


def _codes(col: str, codes: list[str]) -> str:
    plain = [c for c in dict.fromkeys(codes) if c.isdigit() and len(c) == 6]
    if not plain:
        raise ValueError("没有可查的 A 股代码")
    quoted = ",".join(f'"{c}"' for c in plain)
    return f"({col} in ({quoted}))"


def parse_dividend(row: dict) -> dict | None:
    sym, day = _symbol(row), _day(row.get("EX_DIVIDEND_DATE"))
    if not sym or not day:
        return None
    return {"symbol": sym, "name": str(row.get("SECURITY_NAME_ABBR") or "").strip(), "date": day,
            "record_date": _day(row.get("EQUITY_RECORD_DATE")), "plan": str(row.get("IMPL_PLAN_PROFILE") or "").strip(),
            "progress": str(row.get("ASSIGN_PROGRESS") or "").strip(),
            "cash_per_10": _num(row.get("PRETAX_BONUS_RMB")),            # 每 10 股派现（元，税前）
            "bonus_per_10": _num(row.get("BONUS_IT_RATIO")),             # 每 10 股送转合计
            "dividend_yield_pct": _pct(row.get("DIVIDENT_RATIO")),       # 股息率（按公告时的股价）
            "report_date": _day(row.get("REPORT_DATE"))}


def parse_appointment(row: dict) -> dict | None:
    sym, day = _symbol(row), _day(row.get("APPOINT_PUBLISH_DATE"))
    if not sym or not day:
        return None
    changes = [d for d in (_day(row.get(k)) for k in ("FIRST_CHANGE_DATE", "SECOND_CHANGE_DATE", "THIRD_CHANGE_DATE")) if d]
    published = str(row.get("IS_PUBLISH") or "") == "1"
    return {"symbol": sym, "name": str(row.get("SECURITY_NAME_ABBR") or "").strip(), "date": day,
            "report": str(row.get("REPORT_TYPE_NAME") or "").strip(), "report_date": _day(row.get("REPORT_DATE")),
            "first_date": _day(row.get("FIRST_APPOINT_DATE")), "changed": len(changes),
            "published": published, "actual_date": _day(row.get("ACTUAL_PUBLISH_DATE")) if published else None,
            "board": str(row.get("TRADE_MARKET") or "").strip()}


def parse_lockup(row: dict) -> dict | None:
    sym, day = _symbol(row), _day(row.get("FREE_DATE"))
    if not sym or not day:
        return None
    shares = _num(row.get("CURRENT_FREE_SHARES"))
    value = _num(row.get("LIFT_MARKET_CAP"))
    return {"symbol": sym, "name": str(row.get("SECURITY_NAME_ABBR") or "").strip(), "date": day,
            "shares": shares * 1e4 if shares is not None else None,           # 万股 -> 股
            "value": value * 1e4 if value is not None else None,              # 万元 -> 元（按解禁前一天的收盘价估的）
            "ratio_pct": _pct(row.get("TOTAL_RATIO")),                        # 占总股本
            "kind": str(row.get("FREE_SHARES_TYPE") or "").strip(), "holders": _num(row.get("BATCH_HOLDER_NUM"))}


def _rows(report, flt, parser) -> list[dict]:
    return [x for x in (parser(r) for r in query(report, flt)) if x]


def dividends(start: date, end: date) -> list[dict]:
    """除权除息日在 [start, end] 的分红送转。"""
    return _rows(DIVIDENDS, _range("EX_DIVIDEND_DATE", start, end), parse_dividend)


def appointments(start: date, end: date) -> list[dict]:
    """预约披露日在 [start, end] 的定期报告。"""
    return _rows(APPOINTMENTS, _range("APPOINT_PUBLISH_DATE", start, end), parse_appointment)


def lockups(start: date, end: date) -> list[dict]:
    """解禁日在 [start, end] 的限售股。"""
    return _rows(LOCKUPS, _range("FREE_DATE", start, end), parse_lockup)


def for_codes(codes: list[str], start: date, end: date) -> dict[str, list[dict]]:
    """几只 A 股（6 位代码）在 [start, end] 里的三类事件：{"dividends", "appointments", "lockups"}。"""
    out = {}
    for key, report, parser in (("dividends", DIVIDENDS, parse_dividend), ("appointments", APPOINTMENTS, parse_appointment),
                                ("lockups", LOCKUPS, parse_lockup)):
        flt = _codes("SECURITY_CODE", codes) + _range(report[1], start, end)
        out[key] = _rows(report, flt, parser)
    return out
