"""加密货币永续合约的公开行情：币安 U 本位合约（fapi.binance.com）。2026-12-09 起，给图表的三个衍生品指标。

要什么、什么格式是图表会话定的（docs/tx-chart-notes.md 3.5，照 TalyxTerminal 的 Funding Rate、Open Interest、
Derivatives Basis 三个指标）：资金费率、未平仓合约量（OI）、标记价和指数价。只用不要密钥的公开行情接口，不碰账户。
2026-12-09 从这台电脑试，四个接口都通（样例在 tests/market2_samples/fapi_*.json）：
- 资金费率 /fapi/v1/fundingRate?symbol=&limit=&endTime=：[{symbol, fundingTime(毫秒), fundingRate, markPrice, rateType}]，
  旧的在前，一次最多 1000 条；和别的几个接口共用"每 5 分钟 500 次"的限额。
- 未平仓合约量 /futures/data/openInterestHist?symbol=&period=&limit=&endTime=：[{symbol, sumOpenInterest（基础币）,
  sumOpenInterestValue（USDT）, timestamp(毫秒)}]，period 是 5m 15m 30m 1h 2h 4h 6h 12h 1d，只有最近 30 天，一次最多 500 条。
- 标记价 K 线 /fapi/v1/markPriceKlines?symbol=&interval=&limit=&endTime=、指数价 K 线 /fapi/v1/indexPriceKlines?pair=…
  （指数价按 pair 取，U 本位永续的 pair 和交易对同名）：[[开始(毫秒), 开, 高, 低, 收, …, 结束(毫秒), …]]，一次最多 1500 根，
  最后一根可能还没走完。响应头 x-mbx-used-weight-1m 实测：标记价 1、指数价 2（limit 4 的时候）。
四个接口只给 endTime 时都是从这个时刻往前数 limit 条（2026-12-09 实测），图表要的"截到最后一根"就是这样用的。
交易对的写法和现货一样（BTCUSDT，data/crypto.check_symbol 的规矩），指同名的 U 本位永续。没有这个永续时，两个 K 线接口
回 HTTP 400（Invalid symbol / Invalid pair），资金费率和未平仓合约量却回空列表、HTTP 200（2026-12-09 实测）：要最新的
却一条都没有，就当取不到（DataError）说清楚；给了 end 的（要以前的）空着是可能的（那时还没上市），给空列表加一句说明。
时间一律 UTC。
"""

from __future__ import annotations

import time

from . import http
from .crypto import check_symbol
from .http import DataError

BASE = "https://fapi.binance.com"
SOURCE = "binance_futures"
FUNDING_MAX = 1000
OI_MAX = 500
MARK_MAX = 1500
OI_DAYS = 30
OI_PERIODS = {5: "5m", 15: "15m", 30: "30m", 60: "1h", 240: "4h", 1440: "1d"}
MARK_PERIODS = {1: "1m", 5: "5m", 15: "15m", 30: "30m", 60: "1h", 240: "4h", 1440: "1d"}
NOTE = "数据来自币安 U 本位永续合约的公开行情（fapi.binance.com），时间是 UTC。"


def _now() -> float:
    """现在的 unix 秒；测试里换掉它，不动 time 模块。"""
    return time.time()


def _error(message: str) -> DataError:
    from . import health
    health.report(SOURCE, ok=False, error=message)
    return DataError(message)


def _num(v) -> float | None:
    if isinstance(v, bool):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x and abs(x) != float("inf") else None


def _count(count, top: int) -> int:
    try:
        n = int(count)
    except (TypeError, ValueError):
        raise ValueError(f"count 要是 1~{top} 的整数") from None
    if not 1 <= n <= top:
        raise ValueError(f"count 要是 1~{top} 的整数")
    return n


def _end_ms(end) -> int | None:
    if end is None:
        return None
    try:
        sec = int(end)
    except (TypeError, ValueError):
        raise ValueError("end 是 unix 秒") from None
    if sec <= 0:
        raise ValueError("end 是 unix 秒")
    return min(sec, int(_now())) * 1000 + 999


def _get(path: str, params: dict):
    """发请求；币安说参数不对（多半是没有这个永续合约）时回 400 和 {code, msg}。"""
    try:
        return http.get_json(f"{BASE}{path}", params=params, timeout=10)
    except DataError as exc:
        if str(exc).endswith("HTTP 400"):                  # data/http.get 的说法：数据源 … 返回 HTTP 400
            raise DataError(f"币安合约没有 {params.get('symbol') or params.get('pair')} 这个永续合约（或者参数不对）") from exc
        raise


def _rows(data, what: str) -> list:
    if not isinstance(data, list):
        msg = data.get("msg") if isinstance(data, dict) else ""
        raise _error(f"币安合约的{what}返回错误：{str(msg)[:80] or '格式不对'}")
    return data


# ------------------------------------------------------------ 资金费率 ----

def parse_funding(data) -> list[dict]:
    """[{ts: 结算时刻 unix 秒, rate: 0.0001 这样的小数, mark: 结算时的标记价或 None}]，旧的在前。"""
    out = []
    for r in _rows(data, "资金费率"):
        if not isinstance(r, dict):
            continue
        ts, rate = _num(r.get("fundingTime")), _num(r.get("fundingRate"))
        if ts is None or rate is None:
            continue
        mark = _num(r.get("markPrice"))
        out.append({"ts": int(ts // 1000), "rate": rate, "mark": mark if mark else None})
    if data and not out:
        raise _error("币安合约的资金费率一条都解析不出来，字段可能变了")
    out.sort(key=lambda x: x["ts"])
    return out


def funding_rates(symbol: str, count: int = 500, end=None) -> dict:
    s = check_symbol(symbol)
    n = _count(count, FUNDING_MAX)
    params = {"symbol": s, "limit": n}
    end_ms = _end_ms(end)
    if end_ms is not None:
        params["endTime"] = end_ms
    items = parse_funding(_get("/fapi/v1/fundingRate", params))[-n:]
    notes = [NOTE, "资金费率是每次结算的费率（0.0001 就是 0.01%），多数交易对每 8 小时结算一次，也有 4 小时、1 小时的。"]
    if not items:
        if end_ms is None:
            raise DataError(f"币安合约没有 {s} 的资金费率：多半是没有这个永续合约，或者刚上市、还没结算过")
        notes.append("这个时刻以前没有资金费率（那时可能还没有这个永续合约）。")
    return {"symbol": s, "venue": "binance-usdm", "items": items, "source": SOURCE, "notes": notes}


# ------------------------------------------------------------ 未平仓合约量 ----

def parse_open_interest(data) -> list[dict]:
    """[{ts: unix 秒, oi: 基础币, value: USDT}]，旧的在前。"""
    out = []
    for r in _rows(data, "未平仓合约量"):
        if not isinstance(r, dict):
            continue
        ts, oi, value = _num(r.get("timestamp")), _num(r.get("sumOpenInterest")), _num(r.get("sumOpenInterestValue"))
        if ts is None or oi is None:
            continue
        out.append({"ts": int(ts // 1000), "oi": oi, "value": value})
    if data and not out:
        raise _error("币安合约的未平仓合约量一条都解析不出来，字段可能变了")
    out.sort(key=lambda x: x["ts"])
    return out


def open_interest(symbol: str, period: int = 60, count: int = 500, end=None) -> dict:
    s = check_symbol(symbol)
    try:
        code = OI_PERIODS[int(period)]
    except (TypeError, ValueError, KeyError):
        raise ValueError(f"period 只能是 {'、'.join(str(p) for p in OI_PERIODS)}（分钟）") from None
    n = _count(count, OI_MAX)
    params = {"symbol": s, "period": code, "limit": n}
    end_ms = _end_ms(end)
    notes = [NOTE, f"未平仓合约量币安只给最近 {OI_DAYS} 天，oi 是折成基础币的数量，value 是折成 USDT 的。"]
    if end_ms is not None:
        if end_ms < (_now() - OI_DAYS * 86400) * 1000:
            return {"symbol": s, "period": int(period), "unit": s[:-4], "items": [], "source": SOURCE,
                    "notes": notes + [f"要的时间早于最近 {OI_DAYS} 天，币安不给。"]}
        params["endTime"] = end_ms
    items = parse_open_interest(_get("/futures/data/openInterestHist", params))[-n:]
    if not items:
        if end_ms is None:
            raise DataError(f"币安合约没有 {s} 的未平仓合约量：多半是没有这个永续合约")
        notes.append("这一段没有未平仓合约量（那时可能还没有这个永续合约）。")
    return {"symbol": s, "period": int(period), "unit": s[:-4], "items": items, "source": SOURCE, "notes": notes}


# ------------------------------------------------------------ 标记价、指数价 ----

def parse_price_klines(data, what: str) -> list[tuple[int, float, int]]:
    """[(开始毫秒, 收盘价, 结束毫秒)]，旧的在前。"""
    out = []
    for r in _rows(data, what):
        try:
            row = (int(r[0]), float(r[4]), int(r[6]))
        except (TypeError, ValueError, IndexError):
            continue
        if row[1] > 0:
            out.append(row)
    if data and not out:
        raise _error(f"币安合约的{what}一根都解析不出来，字段可能变了")
    out.sort()
    return out


def mark_index(symbol: str, period: int = 60, count: int = 500, end=None) -> dict:
    s = check_symbol(symbol)
    try:
        code = MARK_PERIODS[int(period)]
    except (TypeError, ValueError, KeyError):
        raise ValueError(f"period 只能是 {'、'.join(str(p) for p in MARK_PERIODS)}（分钟）") from None
    n = _count(count, MARK_MAX)
    params = {"interval": code, "limit": n}
    end_ms = _end_ms(end)
    if end_ms is not None:
        params["endTime"] = end_ms
    marks = parse_price_klines(_get("/fapi/v1/markPriceKlines", {"symbol": s, **params}), "标记价 K 线")
    index = {t: c for t, c, _e in parse_price_klines(_get("/fapi/v1/indexPriceKlines", {"pair": s, **params}),
                                                     "指数价 K 线")}
    both = [(t, c, e) for t, c, e in marks if t in index][-n:]
    items = [{"open_time": t, "mark": c, "index": index[t]} for t, c, _e in both]
    last_final = bool(both and both[-1][2] < _now() * 1000)        # 最后一根的结束时刻（毫秒）已经过去了
    notes = [NOTE, "标记价、指数价都取每根的收盘价；两样都有的那几根才给。"]
    if marks and len(items) < min(len(marks), n):
        notes.append(f"有 {min(len(marks), n) - len(items)} 根只有标记价、没有指数价，没有给。")
    return {"symbol": s, "period": int(period), "items": items, "last_final": last_final, "source": SOURCE, "notes": notes}
