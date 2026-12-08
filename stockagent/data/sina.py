"""新浪财经数据源：全球指数、汇率、黄金原油等期货的报价，美股分钟 K 线。2026-12-08 起（终端版的行情模块）。

都没有公开文档，下面的格式是 2026-12-08 拿真实返回逐项核对的（样本在 tests/market2_samples/）：

- 报价 hq.sinajs.cn/list=代码,代码…（GBK 编码，要带 Referer: https://finance.sina.com.cn/，不带会被拒）。
  一行一个 `var hq_str_<代码>="逗号分隔";`，不同前缀的字段顺序不一样：
  · 指数 b_XXX：名称,现价,涨跌,涨跌幅%,…,…,日期,时间,开盘,昨收,最高,最低,…
    （日经 60012.11 − 388.75 = 59623.36 正好是第 9 项；时间是北京时间）。b_TWSE 这类只给 6 项的是停更的旧格式，不用。
  · 外汇 fx_sXXXYYY：时间,买价,卖价,昨收,…,开盘,最高,最低,现价,名称,涨跌幅%,涨跌,振幅,…,日期（最后一项）。
    人民币是"新浪财经计算得出"的价，不是交易所的。
  · 美元指数 DINIW：时间,现价,…,昨收,…,开盘,最高,最低,现价,名称,日期。
  · 外盘期货 hf_XX：现价,（空）,买价,卖价,最高,最低,时间,昨收(结算),开盘,…,…,…,日期,名称。主力连续合约，不是现货。
- 美股分钟 K 线 US_MinKService.getMinK?symbol=aapl&type=5|15|30|60：JSONP，[{d: 结束时刻(纽约时间), o, h, l, c, v, a}]，
  最近约 1000 根（5 分钟约 3 周、60 分钟约 7 个月）。
"""

from __future__ import annotations

import json
import re
from datetime import datetime

from ..markets import CN_TZ, Symbol
from . import http
from .http import DataError

HQ_URL = "https://hq.sinajs.cn/list="
HQ_HEADERS = {"Referer": "https://finance.sina.com.cn/"}
US_MINK_URL = "https://stock.finance.sina.com.cn/usstock/api/jsonp.php/var%20_x=/US_MinKService.getMinK"
US_MINK_PERIODS = (5, 15, 30, 60)

_RE_LINE = re.compile(r'var hq_str_([A-Za-z0-9_]+)="([^"]*)"')


def _num(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x and abs(x) != float("inf") else None


def _when(date_text: str, time_text: str) -> str | None:
    """北京时间的日期 + 时间 -> 带时区的 ISO 字符串。"""
    try:
        dt = datetime.strptime(f"{date_text.strip()} {time_text.strip()}", "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return dt.replace(tzinfo=CN_TZ).isoformat(timespec="seconds")


def _quote(price, prev, open_, high, low, name, when) -> dict | None:
    if price is None or price <= 0:
        return None
    change = price - prev if prev else None
    return {"name": name, "price": price, "prev_close": prev, "open": open_, "high": high, "low": low,
            "change": change, "change_pct": (price / prev - 1) * 100 if prev else None, "time": when}


def parse_line(code: str, body: str) -> dict | None:
    """一行报价 -> {name, price, prev_close, open, high, low, change, change_pct, time}；认不出、没有价的返回 None。"""
    f = body.split(",")
    try:
        if code.startswith("b_"):
            if len(f) < 12:
                return None                      # 停更的旧格式（b_TWSE 这类只有 6 项）
            return _quote(_num(f[1]), _num(f[9]), _num(f[8]), _num(f[10]), _num(f[11]), f[0], _when(f[6], f[7]))
        if code.startswith("fx_s"):
            if len(f) < 12:
                return None
            return _quote(_num(f[8]), _num(f[3]), _num(f[5]), _num(f[6]), _num(f[7]), f[9], _when(f[-1], f[0]))
        if code == "DINIW":
            if len(f) < 11:
                return None
            return _quote(_num(f[1]), _num(f[3]), _num(f[5]), _num(f[6]), _num(f[7]), f[9], _when(f[10], f[0]))
        if code.startswith("hf_"):
            if len(f) < 14:
                return None
            return _quote(_num(f[0]), _num(f[7]), _num(f[8]), _num(f[4]), _num(f[5]), f[13], _when(f[12], f[6]))
    except IndexError:
        return None
    return None


def quotes(codes: list[str]) -> dict[str, dict]:
    """批量报价，返回 {新浪代码: 报价}。接口回了内容、却一个都解析不出来时报错（多半是改版了）。"""
    codes = [c for c in dict.fromkeys(codes) if re.fullmatch(r"[A-Za-z0-9_]{2,20}", c)]
    if not codes:
        return {}
    resp = http.get(HQ_URL + ",".join(codes), headers=HQ_HEADERS, encoding="gbk", timeout=8)
    out, seen = {}, 0
    for code, body in _RE_LINE.findall(resp.text):
        seen += 1
        q = parse_line(code, body)
        if q:
            out[code] = q
    if not seen:
        from . import health
        health.report("sina_quote", ok=False, error="新浪行情返回的内容里没有一行报价（可能是没带 Referer 被拒，或者改版了）")
        raise DataError("新浪行情返回的内容认不出来")
    return out


def us_minute_kline(sym: Symbol, period: int) -> list[list]:
    """美股分钟 K 线：[[结束时刻 "YYYY-MM-DD HH:MM:SS"（纽约时间）, 开, 高, 低, 收, 量(股)]]，旧的在前。"""
    if sym.market != "US":
        raise DataError("新浪的这个分钟 K 线接口只有美股")
    if sym.kind == "index":
        raise DataError("新浪的美股分钟 K 线不含指数")
    if period not in US_MINK_PERIODS:
        raise ValueError(f"美股分钟 K 线的周期只能是 {'、'.join(map(str, US_MINK_PERIODS))}")
    resp = http.get(US_MINK_URL, params={"symbol": sym.code.lower(), "type": str(period)}, headers=HQ_HEADERS,
                    timeout=10)
    m = re.search(r"\((\[.*\]|\{.*\})\)\s*;?\s*$", resp.text.strip(), re.S)
    if not m:
        from . import health
        health.report("sina_us_mink", ok=False, error="新浪美股分钟 K 线返回的格式认不出来")
        raise DataError("新浪美股分钟 K 线返回的格式认不出来")
    try:
        payload = json.loads(m.group(1))
    except ValueError:
        raise DataError("新浪美股分钟 K 线返回的不是 JSON") from None
    if isinstance(payload, dict):                 # {"__ERROR": 3, "__ERRORMSG": "Service not valid"} 这种
        msg = str(payload.get("__ERRORMSG") or payload)[:80]
        from . import health
        health.report("sina_us_mink", ok=False, error=f"新浪美股分钟 K 线返回错误：{msg}")
        raise DataError(f"新浪美股分钟 K 线返回错误：{msg}")
    rows, bad = [], 0
    for r in payload:
        try:
            stamp = str(r["d"])
            datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S")
            o, h, l, c, v = (float(r[k]) for k in ("o", "h", "l", "c", "v"))
        except (KeyError, TypeError, ValueError):
            bad += 1
            continue
        if min(o, h, l, c) <= 0:
            bad += 1
            continue
        rows.append([stamp, o, h, l, c, v])
    if payload and not rows:
        raise DataError("新浪美股分钟 K 线的字段变了，一根都解析不出来")
    rows.sort(key=lambda x: x[0])
    return rows
