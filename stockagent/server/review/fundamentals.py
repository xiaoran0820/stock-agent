"""体检里的财务摘要：最近几期的营业收入、归母净利润、同比、每股收益、ROE、毛利率。东方财富数据中心的公开接口。

2026-12-19 联网各取了一次看字段（600519、AAPL、00700，样本裁剪后放在 tests/test_review_stock.py）：
- A 股：业绩报表 `RPT_LICO_FN_CPD`（按 SECURITY_CODE），累计口径，同比字段是百分数（YSTZ 营收同比、SJLTZ 净利润同比）。
- 港股：主要指标 `RPT_HKF10_FN_MAININDICATOR`（按 SECUCODE，如 00700.HK），累计口径，没有公告日，币种看 CURRENCY。
- 美股：主要指标 `RPT_USF10_FN_GMAININDICATOR`（按 SECUCODE，交易所后缀 .O / .N / .A 逐个试），有单季报、累计季报、年报，
  这里只取单季报。银行、保险的财报在另外两张表里（rl_pool 用过），这里没接，取不到时写明。
基金、指数没有财报，不发请求。两次请求至少隔 1 秒；同一只股票 6 小时内用上次的结果。取不到抛 DataError。
"""

from __future__ import annotations

import re
import threading
import time

from ...data import http
from ...data.http import DataError
from ...markets import Symbol

URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
MIN_INTERVAL = 1.0
CACHE_TTL = 6 * 3600
PERIODS = 4                      # 列几期

CN = ("RPT_LICO_FN_CPD", "REPORTDATE",
      "SECURITY_CODE,SECURITY_NAME_ABBR,REPORTDATE,NOTICE_DATE,DATATYPE,TOTAL_OPERATE_INCOME,YSTZ,PARENT_NETPROFIT,SJLTZ,"
      "BASIC_EPS,BPS,WEIGHTAVG_ROE,XSMLL")
HK = ("RPT_HKF10_FN_MAININDICATOR", "REPORT_DATE",
      "SECUCODE,SECURITY_NAME_ABBR,REPORT_DATE,REPORT_TYPE,CURRENCY,OPERATE_INCOME,OPERATE_INCOME_YOY,HOLDER_PROFIT,"
      "HOLDER_PROFIT_YOY,BASIC_EPS,BPS,ROE_AVG,GROSS_PROFIT_RATIO")
US = ("RPT_USF10_FN_GMAININDICATOR", "REPORT_DATE",
      "SECUCODE,SECURITY_NAME_ABBR,REPORT_DATE,NOTICE_DATE,DATE_TYPE,REPORT_TYPE,REPORT_DATA_TYPE,CURRENCY_ABBR,OPERATE_INCOME,"
      "OPERATE_INCOME_YOY,PARENT_HOLDER_NETPROFIT,PARENT_HOLDER_NETPROFIT_YOY,BASIC_EPS,ROE_AVG,GROSS_PROFIT_RATIO")
US_SUFFIXES = (".O", ".N", ".A")

_lock = threading.Lock()
_last = 0.0
_cache: dict[str, tuple[float, dict]] = {}


def _pace() -> None:
    global _last
    with _lock:
        wait = _last + MIN_INTERVAL - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last = time.monotonic()


def _rows(report: tuple[str, str, str], flt: str, size: int) -> list[dict]:
    name, sort, columns = report
    _pace()
    data = http.get_json(URL, params={"reportName": name, "columns": columns, "filter": flt, "pageNumber": 1,
                                      "pageSize": size, "sortColumns": sort, "sortTypes": -1,
                                      "source": "WEB", "client": "WEB"}, timeout=10)
    return parse(data)


def parse(data) -> list[dict]:
    """一页返回 -> 行。9201（没有数据）返回空；别的错误抛 DataError。"""
    if not isinstance(data, dict):
        raise DataError("东方财富数据中心返回的格式不对")
    code = data.get("code")
    if str(code) == "9201":
        return []
    if str(code) != "0" or data.get("success") is False:
        raise DataError(f"东方财富数据中心返回错误：{str(data.get('message') or code)[:80]}")
    result = data.get("result")
    if result is None:
        return []
    if not isinstance(result, dict) or not isinstance(result.get("data"), list):
        raise DataError("东方财富数据中心返回的格式不对（没有 data）")
    return [r for r in result["data"] if isinstance(r, dict)]


def _num(v, digits: int = 4):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return round(x, digits) if x == x and abs(x) != float("inf") else None


def _day(v) -> str | None:
    text = str(v or "")[:10]
    return text if len(text) == 10 and text[4] == "-" else None


def _row(period, label, notice, revenue, revenue_yoy, profit, profit_yoy, eps, roe, margin, bps=None) -> dict:
    return {"period": _day(period), "label": str(label or "").strip() or _day(period), "notice_date": _day(notice),
            "revenue": _num(revenue, 0), "revenue_yoy_pct": _num(revenue_yoy, 2),
            "profit": _num(profit, 0), "profit_yoy_pct": _num(profit_yoy, 2),
            "eps": _num(eps, 3), "bps": _num(bps, 3), "roe_pct": _num(roe, 2), "gross_margin_pct": _num(margin, 2)}


def parse_cn(rows: list[dict]) -> list[dict]:
    return [_row(r.get("REPORTDATE"), r.get("DATATYPE"), r.get("NOTICE_DATE"), r.get("TOTAL_OPERATE_INCOME"),
                 r.get("YSTZ"), r.get("PARENT_NETPROFIT"), r.get("SJLTZ"), r.get("BASIC_EPS"), r.get("WEIGHTAVG_ROE"),
                 r.get("XSMLL"), r.get("BPS")) for r in rows]


def parse_hk(rows: list[dict]) -> list[dict]:
    return [_row(r.get("REPORT_DATE"), r.get("REPORT_TYPE"), None, r.get("OPERATE_INCOME"), r.get("OPERATE_INCOME_YOY"),
                 r.get("HOLDER_PROFIT"), r.get("HOLDER_PROFIT_YOY"), r.get("BASIC_EPS"), r.get("ROE_AVG"),
                 r.get("GROSS_PROFIT_RATIO"), r.get("BPS")) for r in rows]


def _us_label(r: dict) -> str:
    """美股单季报的列名：「2026 Q4」。东方财富自己的名字前三季叫「第四季报」、一季度又叫「一季报」，不一致也太长；
    REPORT_TYPE（「2026/Q4」）认不出时才用它的。年份、季度是公司自己的财年（苹果的财年到 9 月底）"""
    m = re.fullmatch(r"(\d{4})/Q([1-4])", str(r.get("REPORT_TYPE") or "").strip())
    return f"{m.group(1)} Q{m.group(2)}" if m else str(r.get("REPORT_DATA_TYPE") or "")


def parse_us(rows: list[dict]) -> list[dict]:
    quarterly = [r for r in rows if r.get("DATE_TYPE") == "单季报"]
    return [_row(r.get("REPORT_DATE"), _us_label(r), r.get("NOTICE_DATE"), r.get("OPERATE_INCOME"),
                 r.get("OPERATE_INCOME_YOY"), r.get("PARENT_HOLDER_NETPROFIT"), r.get("PARENT_HOLDER_NETPROFIT_YOY"),
                 r.get("BASIC_EPS"), r.get("ROE_AVG"), r.get("GROSS_PROFIT_RATIO")) for r in quarterly]


def fetch(sym: Symbol) -> dict:
    """{"basis", "currency", "periods": [最近的在前], "notes"}。不支持的品种返回 periods 为空并写明原因。"""
    if sym.kind != "stock":
        return {"basis": None, "currency": None, "periods": [], "notes": ["基金、指数没有财报。"]}
    key = sym.canonical
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < CACHE_TTL:
        return hit[1]
    if sym.market == "CN":
        rows = _rows(CN, f'(SECURITY_CODE="{sym.code}")', PERIODS)
        out = {"basis": "累计", "currency": "CNY", "periods": parse_cn(rows)[:PERIODS], "notes": []}
    elif sym.market == "HK":
        code = sym.code.zfill(5)
        rows = _rows(HK, f'(SECUCODE="{code}.HK")', PERIODS)
        currency = next((str(r.get("CURRENCY")) for r in rows if r.get("CURRENCY")), None)
        out = {"basis": "累计", "currency": currency, "periods": parse_hk(rows)[:PERIODS], "notes": []}
    else:
        rows, tried = [], []
        code = sym.code.replace(".", "_")
        for suffix in US_SUFFIXES:
            tried.append(code + suffix)
            rows = _rows(US, f'(SECUCODE="{code}{suffix}")', PERIODS * 3)
            if rows:
                break
        currency = next((str(r.get("CURRENCY_ABBR")) for r in rows if r.get("CURRENCY_ABBR")), None)
        out = {"basis": "单季", "currency": currency, "periods": parse_us(rows)[:PERIODS], "notes": []}
        if out["periods"]:
            out["notes"].append("美股的季度按公司自己的财年算（比如苹果的财年到 9 月底，2026 Q4 是 2026 年 7~9 月）。")
        if not rows:
            out["notes"].append(f"东方财富的美股主要指标里没查到（试了 {'、'.join(tried)}）；银行、保险公司的财报在另外的表里，这里没接。")
    if not out["periods"] and not out["notes"]:
        out["notes"].append("数据源没有这只股票的财报数据。")
    with _lock:
        if len(_cache) > 300:
            _cache.clear()
        _cache[key] = (time.time(), out)
    return out
