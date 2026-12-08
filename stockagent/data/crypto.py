"""加密货币行情：币安的公开行情接口（data-api.binance.vision）。2026-12-08 起（终端版的行情模块）。

为什么选它（2026-12-08 在这台机器上逐个试过，细节在 docs/tx-market-notes.md）：OKX、币安、Gate、Bybit、Coinbase、
Kraken、火币都连得上；币安现货的成交额最大、交易对最全；data-api.binance.vision 是它专给"只看行情"的域名，
不要密钥、不碰账户，只有公开行情（这个软件本来就不下单）。限额是每分钟 6000 权重，全市场 24 小时行情一次 80。

- 24 小时行情 /api/v3/ticker/24hr?type=MINI：[{symbol, openPrice, highPrice, lowPrice, lastPrice, volume, quoteVolume,
  openTime, closeTime, count}]，openPrice 是 24 小时前的价，涨跌幅自己算。
- K 线 /api/v3/klines?symbol=&interval=&limit=：[[开盘时刻(毫秒), 开, 高, 低, 收, 量, 收盘时刻, 成交额, 笔数, …]]，
  最后一根是还没走完的。
只看对 USDT 的交易对；稳定币之间、杠杆代币（UP / DOWN / BULL / BEAR）不算。价格是 USDT，不是美元。
"""

from __future__ import annotations

import re

from . import http
from .http import DataError

BASE = "https://data-api.binance.vision/api/v3"
SOURCE = "binance"
QUOTE = "USDT"
INTERVALS = ("1m", "5m", "15m", "30m", "1h", "4h", "1d", "1w")
STABLE = {"USDC", "FDUSD", "TUSD", "USDP", "DAI", "BUSD", "AEUR", "EUR", "EURI", "USDE", "PYUSD", "XUSD", "USD1",
          "BFUSD", "RLUSD", "USDS", "GBP", "TRY", "BRL", "ARS", "UST", "USTC", "PAXG"}
# 币安以前的杠杆代币（BTCUP、ETHDOWN……，2022 年起陆续下架）。只认"主流币 + UP/DOWN"这种写法，
# 不按后缀一刀切：JUP、SYRUP 这些是真币。
_LEVERAGED = re.compile(r"(BTC|ETH|BNB|XRP|ADA|DOT|LINK|TRX|XLM|LTC|EOS|XTZ|FIL|SXP|UNI|AAVE|SUSHI|YFI|BCH|1INCH)"
                        r"(UP|DOWN|BULL|BEAR)")
MAJORS = ("BTC", "ETH", "BNB", "SOL", "XRP", "DOGE", "ADA", "TRX", "LINK", "AVAX", "SUI", "TON")


def _error(message: str) -> DataError:
    from . import health
    health.report(SOURCE, ok=False, error=message)
    return DataError(message)


def _num(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x and abs(x) != float("inf") else None


def base_asset(symbol: str) -> str | None:
    """BTCUSDT -> BTC；不是对 USDT 的、稳定币、杠杆代币返回 None。"""
    s = str(symbol or "").upper()
    if not s.endswith(QUOTE) or len(s) <= len(QUOTE):
        return None
    base = s[: -len(QUOTE)]
    if base in STABLE or _LEVERAGED.fullmatch(base):
        return None
    return base


def parse_tickers(data) -> list[dict]:
    """24 小时行情 -> [{symbol, base, price, open, high, low, change_pct, volume, quote_volume, trades, close_time}]，
    按成交额从大到小。"""
    if not isinstance(data, list):
        raise _error("币安的 24 小时行情返回的格式不对")
    out = []
    for t in data:
        if not isinstance(t, dict):
            continue
        base = base_asset(t.get("symbol"))
        price, open_ = _num(t.get("lastPrice")), _num(t.get("openPrice"))
        if not base or not price or price <= 0:
            continue
        qv = _num(t.get("quoteVolume")) or 0.0
        if qv <= 0:
            continue                                           # 24 小时没成交：停了的交易对
        out.append({"symbol": str(t["symbol"]).upper(), "base": base, "price": price, "open": open_,
                    "high": _num(t.get("highPrice")), "low": _num(t.get("lowPrice")),
                    "change_pct": (price / open_ - 1) * 100 if open_ else None,
                    "volume": _num(t.get("volume")), "quote_volume": qv,
                    "trades": t.get("count"), "close_time": t.get("closeTime")})
    if data and not out:
        raise _error("币安的 24 小时行情一个交易对都解析不出来，字段可能变了")
    out.sort(key=lambda x: -x["quote_volume"])
    return out


def tickers() -> list[dict]:
    return parse_tickers(http.get_json(f"{BASE}/ticker/24hr", params={"type": "MINI"}, timeout=10))


def check_symbol(symbol: str) -> str:
    s = str(symbol or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{2,15}USDT", s) or not base_asset(s):
        raise ValueError("只支持对 USDT 的交易对，比如 BTCUSDT")
    return s


def parse_klines(data) -> list[list]:
    """K 线 -> [[开盘时刻(毫秒), 开, 高, 低, 收, 量, 收盘时刻(毫秒), 成交额(USDT)]]。"""
    if not isinstance(data, list):
        msg = data.get("msg") if isinstance(data, dict) else ""
        raise _error(f"币安 K 线返回错误：{str(msg)[:80] or '格式不对'}")
    out = []
    for r in data:
        try:
            row = [int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5]), int(r[6]), float(r[7])]
        except (TypeError, ValueError, IndexError):
            continue
        if min(row[1:5]) > 0:
            out.append(row)
    if data and not out:
        raise _error("币安 K 线一根都解析不出来，字段可能变了")
    return out


def klines(symbol: str, interval: str = "1d", limit: int = 300) -> list[list]:
    s = check_symbol(symbol)
    if interval not in INTERVALS:
        raise ValueError(f"周期只能是 {'、'.join(INTERVALS)}")
    limit = max(1, min(int(limit), 1000))
    return parse_klines(http.get_json(f"{BASE}/klines", params={"symbol": s, "interval": interval, "limit": limit},
                                      timeout=10))


# ------------------------------------------------------------ 成交、深度（2026-12-08 晚，订单流用）----
# 2026-12-08 实测（看响应头 x-mbx-used-weight-1m）：aggTrades 每次 4（不管 limit），depth limit ≤ 100 每次 5，
# 单个交易对的 exchangeInfo 20。aggTrades 按编号连续（a），给 fromId 就从那一笔接着往后，一次最多 1000 笔；
# 比特币那时每秒约 22 笔（1000 笔约 45 秒）。m = true 表示买方是挂单方，也就是这笔是主动卖。
AGG_MAX = 1000
DEPTH_LIMITS = (5, 10, 20, 50, 100)


def parse_agg_trades(data) -> list[dict]:
    """归集成交 -> [{id, price, qty, time（毫秒）, side: buy 主动买 / sell 主动卖}]，按编号从小到大。"""
    if not isinstance(data, list):
        msg = data.get("msg") if isinstance(data, dict) else ""
        raise _error(f"币安成交返回错误：{str(msg)[:80] or '格式不对'}")
    out = []
    for r in data:
        try:
            out.append({"id": int(r["a"]), "price": float(r["p"]), "qty": float(r["q"]), "time": int(r["T"]),
                        "side": "sell" if r["m"] else "buy"})
        except (KeyError, TypeError, ValueError):
            continue
    if data and not out:
        raise _error("币安成交一笔都解析不出来，字段可能变了")
    out.sort(key=lambda t: t["id"])
    return out


def agg_trades(symbol: str, from_id: int | None = None, limit: int = AGG_MAX) -> list[dict]:
    s = check_symbol(symbol)
    params = {"symbol": s, "limit": max(1, min(int(limit), AGG_MAX))}
    if from_id is not None:
        params["fromId"] = int(from_id)
    return parse_agg_trades(http.get_json(f"{BASE}/aggTrades", params=params, timeout=10))


def parse_depth(data) -> dict:
    """深度 -> {last_update_id, bids: [[价, 量]]（从高到低）, asks: [[价, 量]]（从低到高）}。"""
    if not isinstance(data, dict) or "bids" not in data or "asks" not in data:
        msg = data.get("msg") if isinstance(data, dict) else ""
        raise _error(f"币安深度返回错误：{str(msg)[:80] or '格式不对'}")

    def side(rows):
        out = []
        for r in rows:
            try:
                p, q = float(r[0]), float(r[1])
            except (TypeError, ValueError, IndexError):
                continue
            if p > 0 and q >= 0:
                out.append([p, q])
        return out
    return {"last_update_id": data.get("lastUpdateId"), "bids": side(data["bids"]), "asks": side(data["asks"])}


def depth(symbol: str, limit: int = 20) -> dict:
    s = check_symbol(symbol)
    if limit not in DEPTH_LIMITS:
        raise ValueError(f"深度只能取 {'、'.join(map(str, DEPTH_LIMITS))} 档")
    return parse_depth(http.get_json(f"{BASE}/depth", params={"symbol": s, "limit": limit}, timeout=10))
