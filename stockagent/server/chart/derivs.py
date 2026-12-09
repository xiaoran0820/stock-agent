"""加密货币永续合约的三样数据：资金费率、未平仓合约量、标记价和指数价（Talyx 的 Funding Rate / Open Interest /
Derivatives Basis 三个内置指标要的）。

数据归行情模块（`stockagent/data/**`、`server/market/**`），经注册表的只读工具给，约定写在 docs/tx-chart-notes.md 3.5：
`market_funding_rates`、`market_open_interest`、`market_mark_index`，只用不要密钥的公开接口（币安 U 本位永续，
行情模块 12-09 登记，见 docs/tx-market-notes.md 第 13 节）。图表这边只取数、按 K 线对齐；工具调不了（行情模块没起来）、
取不到、一条都没有时，指标那一行写明原因，图照常画。

对齐（时间一律 UTC；加密货币的分钟线按结束的时刻记，日线按开始那天，周线、月线按这一段最后一天）：
- 资金费率：每根取结束时刻以前最近的一次结算，也就是从这次结算起一直用到下一次（Talyx 的画法）；
- 未平仓合约量：点放进各自所在的那根（开始 < 时刻 ≤ 结束），开盘接上一根的收盘，画蜡烛；一根里没有点（1 分钟线上
  5 分钟才一个点，盘中这根下一个点还没到）就照上一个点画一根平的；这根开始时离上一个点超过两个间隔（数据断了）就空着。
  点的间隔取盖得住默认那么多根 K 线的最细一档（一次最多 500 个点）：1 分钟、5 分钟线用 5 分钟，15、30、60 分钟线用
  同样长的，日线用 4 小时，周线、月线用 1 天；币安只给最近 30 天，更早的空着；
- 标记价、指数价：它们的 K 线按结束的时刻放进 K 线，同一根里有几根时取最后一根（周线、月线用日线）。

截止时刻给最后一根结束和现在里早的那个，取整到分钟；同样的请求 60 秒内只取一次（分钟图 30 秒刷新一次，三个指标各取
各的，同一分钟里的几次刷新是同一个请求）。给了截止时刻却一条都没有（没有这个永续合约、OI 早于最近 30 天）时，行情模块
回空列表加一句说明，指标那一行照它的说明写。
"""

from __future__ import annotations

import math
import threading
import time
from collections import OrderedDict
from datetime import timezone

import numpy as np
import pandas as pd

from ...data.http import DataError
from ..registry import ToolUnavailable
from . import bars as bars_mod
from .library import ChartError

TOOLS = {"funding": "market_funding_rates", "oi": "market_open_interest", "basis": "market_mark_index"}
NAMES = {"funding": "资金费率", "oi": "未平仓合约量", "basis": "标记价和指数价"}
NOT_CRYPTO = "只有加密货币有这项数据（同名的币安 U 本位永续合约）"
OI_PERIOD = {"1m": 5, "5m": 5, "15m": 15, "30m": 30, "60m": 60, "day": 240, "week": 1440, "month": 1440}
BASIS_PERIOD = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "60m": 60, "day": 1440, "week": 1440, "month": 1440}
LIMITS = {"funding": 1000, "oi": 500, "basis": 1500}        # 一次最多几条（约定 3.5）
FUNDING_EVERY = 3600          # 按最密的 1 小时结算一次估条数（币安多数 8 小时，也有 4 小时、1 小时的；多取的不碍事）
CACHE_SECONDS = 60
CACHE_SIZE = 64
_SPAN = {"week": 7 * 86400, "month": 31 * 86400}
_cache: OrderedDict = OrderedDict()
_lock = threading.Lock()


def bar_bounds(df: pd.DataFrame, period: str) -> tuple[np.ndarray, np.ndarray]:
    """每根 K 线的开始、结束（unix 秒）。日期列是不带时区的 UTC（加密货币）。"""
    t = ((pd.to_datetime(df["date"]) - pd.Timestamp("1970-01-01")) // pd.Timedelta(seconds=1)).to_numpy(dtype=float)
    if bars_mod.is_minute(period):
        return t - bars_mod.MINUTES[period] * 60, t
    ends = t + 86400
    if period == "day":
        return t, ends
    starts = np.r_[ends[:1] - _SPAN[period], ends[:-1]] if len(ends) else ends
    return starts, ends


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _points(items: list, t_key: str, *v_keys: str) -> list[tuple]:
    rows = [x for x in items if isinstance(x, dict) and _num(x.get(t_key)) and all(_num(x.get(k)) for k in v_keys)]
    return sorted((float(x[t_key]), *(float(x[k]) for k in v_keys)) for x in rows)


def _locate(ts: np.ndarray, starts: np.ndarray, ends: np.ndarray) -> np.ndarray:
    """每个时刻落在第几根（开始 < 时刻 ≤ 结束），不在任何一根里的是 -1。"""
    k = np.searchsorted(ends, ts, side="left")
    ok = k < len(ends)
    k = np.where(ok, k, 0)
    ok &= ts > starts[k]
    return np.where(ok, k, -1)


def align_funding(items: list, starts: np.ndarray, ends: np.ndarray) -> dict:
    """资金费率 × 100（单位 %）：每根取结束时刻以前最近的一次结算。"""
    out = np.full(len(ends), np.nan)
    pts = _points(items, "ts", "rate")
    if pts and len(ends):
        ts = np.array([p[0] for p in pts])
        rate = np.array([p[1] * 100 for p in pts])
        k = np.searchsorted(ts, ends, side="right") - 1
        out = np.where(k >= 0, rate[np.maximum(k, 0)], np.nan)
    return {"rate": out}


def align_oi(items: list, starts: np.ndarray, ends: np.ndarray, point_minutes: int) -> dict:
    """未平仓合约量的开高低收（见文件开头）。"""
    n = len(ends)
    o, h, l, c = (np.full(n, np.nan) for _ in range(4))
    pts = _points(items, "ts", "oi")
    gap = 2 * point_minutes * 60
    j, last_t, last_v = 0, -math.inf, math.nan
    for i in range(n):
        while j < len(pts) and pts[j][0] <= starts[i]:
            last_t, last_v = pts[j]
            j += 1
        prev = last_v if starts[i] - last_t <= gap else math.nan
        inside = []
        while j < len(pts) and pts[j][0] <= ends[i]:
            last_t, last_v = pts[j]
            inside.append(last_v)
            j += 1
        if inside:
            op = inside[0] if math.isnan(prev) else prev
            o[i], h[i], l[i], c[i] = op, max(op, *inside), min(op, *inside), inside[-1]
        elif not math.isnan(prev):
            o[i] = h[i] = l[i] = c[i] = prev
    return {"open": o, "high": h, "low": l, "close": c}


def align_basis(items: list, starts: np.ndarray, ends: np.ndarray, point_minutes: int) -> dict:
    """标记价、指数价和基差 100 × (标记价 − 指数价) ÷ 指数价。"""
    n = len(ends)
    mark, index = np.full(n, np.nan), np.full(n, np.nan)
    pts = _points(items, "open_time", "mark", "index")
    if pts and n:
        end_t = np.array([p[0] / 1000 + point_minutes * 60 for p in pts])        # 这根标记价 K 线结束的时刻
        for (_, m, x), i in zip(pts, _locate(end_t, starts, ends)):
            if i >= 0:                                    # 同一根里有几个：后面的盖掉前面的（取最后一个）
                mark[i], index[i] = m, x
    with np.errstate(divide="ignore", invalid="ignore"):
        basis = np.where(index > 0, 100 * (mark - index) / index, np.nan)
    return {"basis": basis, "mark": mark, "index": index}


def request(kind: str, symbol: str, period: str, starts: np.ndarray, ends: np.ndarray, now: float) -> dict:
    """要发给行情模块的参数：够这一段 K 线用的条数（不超过约定的上限），截到最后一根结束、不晚于现在，取整到分钟。"""
    span = float(ends[-1] - starts[0])
    end = int(min(float(ends[-1]), now))
    end -= end % 60
    if kind == "funding":
        count, args = math.ceil(span / FUNDING_EVERY) + 2, {"symbol": symbol}
    else:
        p = (OI_PERIOD if kind == "oi" else BASIS_PERIOD)[period]
        count, args = math.ceil(span / (p * 60)) + 1, {"symbol": symbol, "period": p}
    return {**args, "count": max(1, min(LIMITS[kind], count)), "end": end}


def _fetch(read, kind: str, args: dict) -> dict:
    tool = TOOLS[kind]
    key = (id(read), tool, tuple(sorted(args.items())))
    t = time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit and t - hit[0] < CACHE_SECONDS:
            return hit[1]
    try:
        got = read(tool, args)
    except ToolUnavailable:
        raise ChartError(f"行情模块没给{NAMES[kind]}的数据（它多半没起来，「看板」页上会写原因），这一项先空着") from None
    except (DataError, ValueError) as exc:
        raise ChartError(f"{NAMES[kind]}没取到：{exc}") from None
    except Exception as exc:                    # noqa: BLE001 别的模块出了错不该把整张图拖垮
        raise ChartError(f"{NAMES[kind]}没取到：行情模块出错（{type(exc).__name__}）") from None
    if not isinstance(got, dict) or not isinstance(got.get("items"), list):
        raise ChartError(f"行情模块给的{NAMES[kind]}格式不对")
    with _lock:
        _cache[key] = (t, got)
        _cache.move_to_end(key)
        while len(_cache) > CACHE_SIZE:
            _cache.popitem(last=False)
    return got


def load(kind: str, read, symbol: str, df: pd.DataFrame, period: str, now: float | None = None) -> dict:
    """经注册表取一样数据并按 K 线对齐。read(工具名, 参数) 是 deps.registry.read。"""
    starts, ends = bar_bounds(df, period)
    if not len(ends):
        return {}
    args = request(kind, symbol, period, starts, ends, time.time() if now is None else now)
    got = _fetch(read, kind, args)
    items = got["items"]
    if not items:                               # 没有这个永续合约、那时还没上市、OI 早于最近 30 天（行情模块给说明）
        notes = [x for x in got.get("notes") or [] if isinstance(x, str) and x.strip()]
        raise ChartError(f"{NAMES[kind]}一条都没有" + (f"：{notes[-1].strip()}" if notes else ""))
    if kind == "funding":
        return align_funding(items, starts, ends)
    if kind == "oi":
        return align_oi(items, starts, ends, OI_PERIOD[period])
    return align_basis(items, starts, ends, BASIS_PERIOD[period])


def _no_registry(tool, args):
    raise ToolUnavailable("这里接不到注册表")


def loader(sym, period: str, read, now=None):
    """给指标的 ctx["derivs"]：(kind, df) -> 对齐好的几列。不是加密货币时是 None（指标说只有加密货币有）。
    read 是 None（这条路没接上注册表）时照"行情模块没给"说。now：datetime（不带时区的当成 UTC），测试里用。"""
    if getattr(sym, "market", None) != "CRYPTO" or period not in OI_PERIOD:
        return None
    read = read or _no_registry
    ts = None if now is None else (now if now.tzinfo else now.replace(tzinfo=timezone.utc)).timestamp()
    return lambda kind, df: load(kind, read, sym.code, df, period, ts)
