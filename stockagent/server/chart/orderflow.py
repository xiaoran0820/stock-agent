"""订单流：成交量足迹图、Delta / CVD、流动性热力图、实时盘口梯的数据整理。

照 Talyx（Apache-2.0）的做法，读的文件和取了什么写在 docs/tx-chart-notes.md「参考了 Talyx 的什么」：
- 足迹图：每根 K 线按价位分格，记主动买、主动卖的量（A 股叫外盘、内盘）；价位可以按步长合并；标出 POC（量最大的价位）、
  70% 价值区、失衡和连续失衡。失衡是斜着比的：这一格的主动买 ≥ 下一格主动卖的 N 倍（下一格没有主动卖也算），
  这一格的主动卖 ≥ 上一格主动买的 N 倍；连着几格都失衡叫连续失衡。合并、POC、价值区、失衡的算法照 Talyx 的
  `footprintAggregation.ts` 用 Python 重写（没有拷代码）。
- 港股没有逐笔，不出足迹图；周线、月线不出（Talyx 只到日线）；没有逐笔数据的品种和周期退回普通蜡烛。
  已经收盘的历史 K 线，录到的成交只盖住不到 35% 的价格范围、也不到 30% 的成交量时算"不完整"，那一根按蜡烛画。
- Delta = 主动买 − 主动卖。没有逐笔的 K 线（"自动"模式）用更小周期的 K 线推算：每根小 K 线收涨记 +成交量、
  收跌记 −成交量、平盘和上一根的收盘比；小周期也没有就用这根 K 线自己的涨跌。推算的在结果里标出来（est：
  0 逐笔、1 小周期推算、2 用这根自己估）。CVD 是 Delta 的累加。
- 流动性热力图要逐档的盘口快照：A 股、港股不出（和 Talyx 一样），别的品种要等录下来的数据。
- 盘口梯：A 股是行情快照里的五档。

数据：逐笔成交、按 K 线聚合、盘口快照由行情模块（tx-market）录和给，约定的接口见 docs/tx-chart-notes.md
「订单流的数据约定」（`ds.get_orderflow_bars`、`ds.get_book_snapshots`）。数据层还没有这两个函数时，可以用示例数据
（`sample=True`）看图的样子，结果里写明是示例、不是真实成交。
"""

from __future__ import annotations

import math
import zlib
from datetime import datetime

import numpy as np
import pandas as pd

from ...data import service as ds
from ...data.http import DataError
from ...markets import SymbolError
from . import bars as bars_mod
from .library import ChartError

FOOTPRINT_PERIODS = ("day", "1m", "5m", "15m", "30m", "60m")
MAX_FOOTPRINT_BARS = 600         # 和 Talyx 一样，一次最多给这么多根的足迹
MAX_LEVELS = 400                 # 一根里最多多少格（格子太细时报错，请把步长调大）
CLUSTERS = {"bid_ask": "买 × 卖", "delta": "Delta", "volume": "成交量分布", "delta_profile": "Delta 分布"}
RATIO_DEFAULT, RUN_DEFAULT = 3.0, 3
VALUE_AREA = 0.70
EST_REAL, EST_LOWER, EST_BAR = 0, 1, 2
# 推算 Delta 用的更小周期，按顺序哪个盖得住这根就用哪个（细的优先）。Talyx：日线及以下用 5 分钟、1 分钟，
# 日线以上用 1 小时、日线。这里的分钟 K 线只有最近几百根（A 股 1 分钟线约一天半），所以日线再往后退到 60 分钟。
LOWER = {"day": ("1m", "5m", "60m"), "week": ("day",), "month": ("day",), "60m": ("5m", "1m"), "30m": ("1m",),
         "15m": ("1m",), "5m": ("1m",), "1m": ()}
SAMPLE_NOTE = "示例数据：按每根 K 线的开高低收和成交量造出来的，不是真实成交，只用来看图的样子。"
NO_TRADES = "这只股票、这个周期还没有逐笔成交的数据（要行情模块录下来），按普通蜡烛画。"
HEATMAP_CN_HK = "A 股、港股不出流动性热力图：要逐档的盘口快照，公开的免费接口没有（Talyx 也不出这两个市场）。"


def sides(market: str) -> dict:
    """主动买、主动卖在这个市场叫什么。"""
    if market == "CN":
        return {"buy": "外盘", "sell": "内盘", "label": "内盘 × 外盘"}
    return {"buy": "主动买", "sell": "主动卖", "label": "主动卖 × 主动买"}


def footprint_support(sym, period: str) -> str | None:
    """不出足迹图的原因；能出时是 None。"""
    if sym.market == "HK":
        return "港股没有逐笔成交，不出足迹图（Talyx 也不出）。"
    if period not in FOOTPRINT_PERIODS:
        return "足迹图只有日线和分钟线（周线、月线一根里的成交太多，Talyx 也只到日线）。"
    return None


def heatmap_support(sym) -> str | None:
    if sym.market in ("CN", "HK"):
        return HEATMAP_CN_HK
    return None


# ------------------------------------------------------------------ 足迹：合并、POC、价值区、失衡 ----

def _decimals(step: float) -> int:
    return max(0, min(10, math.ceil(-math.log10(step)) + 2)) if step > 0 else 8


def bin_levels(levels, step: float) -> list[dict]:
    """把细的价位按 step 合并：第 k 格是 [k·step, (k+1)·step)。"""
    slots: dict[int, dict] = {}
    nd = _decimals(step)
    for price, buy, sell in levels:
        k = math.floor((float(price) + step * 1e-9) / step)
        s = slots.get(k)
        if s is None:
            s = slots[k] = {"k": k, "price": round(k * step, nd), "buy": 0.0, "sell": 0.0}
        s["buy"] += float(buy or 0)
        s["sell"] += float(sell or 0)
    return [slots[k] for k in sorted(slots)]


def find_poc(rows: list[dict]) -> float | None:
    """量最大的那格；一样大时取离这根中间最近的，再一样取价低的（Talyx 的取法）。"""
    if not rows:
        return None
    totals = [r["buy"] + r["sell"] for r in rows]
    top = max(totals)
    if top <= 0:
        return None
    mid = 0.5 * (rows[0]["price"] + rows[-1]["price"])
    best = None
    for r, t in zip(rows, totals):
        if abs(t - top) <= max(1e-12, top * 1e-9):
            key = (abs(r["price"] - mid), r["price"])
            if best is None or key < best[0]:
                best = (key, r["price"])
    return best[1]


def value_area(rows: list[dict], poc: float | None, frac: float = VALUE_AREA) -> tuple[float | None, float | None]:
    """从 POC 那格往两边扩，每次并进相邻两格里量大的那格（一样大先往上），到总量的 70% 为止。返回 (val, vah)。"""
    if not rows:
        return None, None
    vols = [max(0.0, r["buy"] + r["sell"]) for r in rows]
    if poc is None:
        at = int(np.argmax(vols))
    else:
        at = min(range(len(rows)), key=lambda i: abs(rows[i]["price"] - poc))
    total = sum(vols)
    if total <= 0:
        return rows[at]["price"], rows[at]["price"]
    lo = hi = at
    acc = vols[at]
    while acc < total * frac and (lo > 0 or hi < len(rows) - 1):
        down = vols[lo - 1] if lo > 0 else -1.0
        up = vols[hi + 1] if hi < len(rows) - 1 else -1.0
        if up >= down:
            hi += 1
            acc += vols[hi]
        else:
            lo -= 1
            acc += vols[lo]
    return rows[lo]["price"], rows[hi]["price"]


def _runs(flags: list[tuple[int, float, bool]], min_run: int) -> list[list]:
    """连着的格子（k 相邻）都失衡、至少 min_run 格的一段：[起价, 止价, 格数]。"""
    out, start, prev = [], -1, None

    def flush(end: int) -> None:
        if start >= 0 and end - start >= min_run:
            out.append([flags[start][1], flags[end - 1][1], end - start])

    for i, (k, _price, flag) in enumerate(flags):
        if flag:
            if start < 0 or prev is None or k != prev + 1:
                flush(i)
                start = i
            prev = k
        else:
            flush(i)
            start, prev = -1, None
    flush(len(flags))
    return out


def aggregate(levels, step: float, ratio: float = RATIO_DEFAULT, min_run: int = RUN_DEFAULT) -> dict:
    """一根 K 线的足迹按 step 合并，算 POC、价值区、失衡、连续失衡。levels：[[价, 主动买, 主动卖], ...]。"""
    rows = bin_levels(levels, step)
    if len(rows) > MAX_LEVELS:
        raise ChartError(f"一根 K 线里超过 {MAX_LEVELS} 格，把价位步长调大一点")
    ratio = max(1.01, float(ratio))
    by_k = {r["k"]: r for r in rows}
    buy_flags, sell_flags, out = [], [], []
    for r in rows:
        below, above = by_k.get(r["k"] - 1), by_k.get(r["k"] + 1)
        bi = r["buy"] > 0 and below is not None and (below["sell"] == 0 or r["buy"] >= ratio * below["sell"])
        si = r["sell"] > 0 and above is not None and (above["buy"] == 0 or r["sell"] >= ratio * above["buy"])
        buy_flags.append((r["k"], r["price"], bi))
        sell_flags.append((r["k"], r["price"], si))
        out.append([r["price"], r["buy"], r["sell"], (1 if bi else 0) | (2 if si else 0)])
    poc = find_poc(rows)
    val, vah = value_area(rows, poc)
    return {"step": step, "levels": out, "poc": poc, "val": val, "vah": vah,
            "buy_runs": _runs(buy_flags, max(1, int(min_run))), "sell_runs": _runs(sell_flags, max(1, int(min_run)))}


def is_partial(levels, ohlc: tuple, volume: float | None) -> bool:
    """收盘了的历史 K 线：录到的成交盖住的价格范围不到 35%、量也不到 30%，算不完整（按蜡烛画）。"""
    o, h, l, c = ohlc
    rng = h - l
    if not rng > 0:
        return False
    prices = [float(p) for p, _, _ in levels]
    covered = (max(prices) - min(prices)) if prices else 0.0
    got = sum(float(b or 0) + float(s or 0) for _, b, s in levels)
    if volume is not None and math.isfinite(volume) and volume > 0:
        thin = got < volume * 0.30
    else:
        thin = len(levels) <= 1
    return covered < rng * 0.35 and thin


def nice_step(base: float, want: float) -> float:
    """不小于 want 的"好看"的步长：base 的 2、3、4、5、6、8、10 倍，再大取 1、2、2.5、4、5 × 10 的幂（Talyx 的取法）。"""
    base = base if base > 0 else 0.01
    if want <= base * (1 + 1e-9):
        return base
    m = want / base
    if m <= 10:
        mult = next(x for x in (2, 3, 4, 5, 6, 8, 10) if m <= x)
    else:
        e = math.floor(math.log10(m))
        p = 10 ** e
        norm = m / p
        nice = next((x for x in (1, 2, 2.5, 4, 5) if norm <= x), 10)
        mult = max(1, round(nice * p))
        if mult < m:
            mult = math.ceil(m)
    return float(f"{mult * base:.10g}")


# ------------------------------------------------------------------ 数据：逐笔聚合（行情模块给）或示例 ----

def provider():
    return getattr(ds, "get_orderflow_bars", None)


def book_provider():
    return getattr(ds, "get_book_snapshots", None)


def _tick_of(sym, price: float) -> float:
    if sym.market == "CN":
        return 0.001 if sym.kind in ("etf", "fund") else 0.01
    return 0.01 if price >= 1 else 0.0001


def sample_trades(sym, period: str, df: pd.DataFrame) -> dict:
    """示例数据：每根 K 线的量按价位摊开（靠近开收盘中点的多），收涨的那根主动买多一些。同一根每次造出来都一样。"""
    keys = bars_mod.frame_dates(df, period)
    if not len(df):
        return {"step": 0.01, "side_kind": "bid_ask" if sym.market == "CN" else "aggressor", "source": "sample",
                "note": SAMPLE_NOTE, "sample": True, "bars": {}}
    rng_med = float(np.nanmedian((df["high"] - df["low"]).to_numpy(dtype=float))) or float(df["close"].iloc[-1]) * 0.01
    tick = _tick_of(sym, float(df["close"].iloc[-1]))
    base = nice_step(tick, rng_med / 24)
    lot = 100.0 if sym.market == "CN" else 1.0
    out = {}
    for key, o, h, l, c, v in zip(keys, df["open"], df["high"], df["low"], df["close"], df["volume"]):
        if not (v and math.isfinite(v) and v > 0 and math.isfinite(h) and math.isfinite(l)):
            continue
        rng = np.random.default_rng(zlib.crc32(f"{sym.canonical}|{key}".encode()))
        k0, k1 = math.floor(l / base + 1e-9), math.floor(h / base + 1e-9)
        prices = np.arange(k0, k1 + 1) * base
        mid = (o + c) / 2
        width = max((h - l) / 3, base)
        w = np.exp(-((prices - mid) / width) ** 2) * (0.6 + 0.8 * rng.random(len(prices)))
        w /= w.sum()
        vol = v * w
        up = 1.0 if c >= o else -1.0
        pos = (prices - mid) / max(h - l, base)
        frac = np.clip(0.5 + 0.12 * up + 0.3 * pos * up + rng.normal(0, 0.08, len(prices)), 0.05, 0.95)
        buy = np.round(vol * frac / lot) * lot
        sell = np.round(vol * (1 - frac) / lot) * lot
        nd = _decimals(base)
        levels = [[round(float(p), nd), float(b), float(s)] for p, b, s in zip(prices, buy, sell) if b + s > 0]
        out[key] = {"date": key, "buy": float(buy.sum()), "sell": float(sell.sum()), "levels": levels, "complete": True}
    return {"step": base, "side_kind": "bid_ask" if sym.market == "CN" else "aggressor", "source": "sample",
            "note": SAMPLE_NOTE, "sample": True, "bars": out}


def load_trades(sym, period: str, df: pd.DataFrame, sample: bool = False) -> dict | None:
    """按 K 线聚合好的逐笔成交：{"step", "side_kind", "source", "note", "sample", "bars": {日期键: 一根}}；没有就是 None。"""
    if sample:
        return sample_trades(sym, period, df)
    fn = provider()
    if fn is None or not len(df):
        return None
    keys = bars_mod.frame_dates(df, period)
    try:
        got = fn(sym, period, keys[0], keys[-1])
    except (DataError, SymbolError, ValueError) as exc:
        return {"error": str(exc), "bars": {}}
    if not got or not got.get("bars"):
        return None
    return {"step": float(got.get("step") or _tick_of(sym, float(df["close"].iloc[-1]))),
            "side_kind": got.get("side_kind") or ("bid_ask" if sym.market == "CN" else "aggressor"),
            "source": got.get("source") or "", "note": got.get("note") or "", "sample": False,
            "bars": {b["date"]: b for b in got["bars"] if b.get("date")}}


def footprint(sym, period: str, view: pd.DataFrame, opts: dict | None, forming: bool, data: dict | None = None) -> dict:
    """足迹图的数据（只给显示的那段，最多最后 600 根）。拿不出来时 available=False 并说明原因。"""
    opts = opts or {}
    why = footprint_support(sym, period)
    if why:
        return {"available": False, "reason": why}
    cluster = opts.get("cluster") or "bid_ask"
    if cluster not in CLUSTERS:
        raise ChartError("足迹图的显示方式只能是：" + "、".join(CLUSTERS.values()))
    try:
        ratio = float(opts.get("ratio") or RATIO_DEFAULT)
        run = int(opts.get("run") or RUN_DEFAULT)
    except (TypeError, ValueError):
        raise ChartError("失衡倍数、连续格数要是数字") from None
    if not 1.01 <= ratio <= 100 or not 1 <= run <= 20:
        raise ChartError("失衡倍数 1.01~100、连续格数 1~20")
    if data is None:
        data = load_trades(sym, period, view, bool(opts.get("sample")))
    if data is None:
        return {"available": False, "reason": NO_TRADES, "can_sample": True}
    if data.get("error"):
        return {"available": False, "reason": f"逐笔成交没取到：{data['error']}", "can_sample": True}
    base = data["step"]
    step = opts.get("step")
    try:
        step = float(step) if step else base
    except (TypeError, ValueError):
        raise ChartError("价位步长要是数字") from None
    if step < base:
        step = base
    step = float(f"{round(step / base) * base:.10g}") or base
    keys = bars_mod.frame_dates(view, period)
    n = len(view)
    first = max(0, n - MAX_FOOTPRINT_BARS)
    rows = []
    for i in range(first, n):
        bar = data["bars"].get(keys[i])
        if not bar or not bar.get("levels"):
            continue
        o, h, l, c, v = (float(view[k].iloc[i]) for k in ("open", "high", "low", "close", "volume"))
        last = i == n - 1
        agg = aggregate(bar["levels"], step, ratio, run)
        partial = (not last) and is_partial(bar["levels"], (o, h, l, c), v)
        buy, sell = float(bar.get("buy") or 0), float(bar.get("sell") or 0)
        rows.append({"i": i, "buy": buy, "sell": sell, "delta": buy - sell, "poc": agg["poc"], "val": agg["val"],
                     "vah": agg["vah"], "levels": agg["levels"], "buy_runs": agg["buy_runs"],
                     "sell_runs": agg["sell_runs"], "partial": partial})
    if not rows:
        return {"available": False, "reason": NO_TRADES, "can_sample": not data.get("sample")}
    names = sides(sym.market)
    out = {"available": True, "sample": bool(data.get("sample")), "source": data.get("source"),
           "note": data.get("note") or "", "side_kind": data["side_kind"], "sides": names,
           "cluster": cluster, "clusters": CLUSTERS, "base_step": base, "step": step, "ratio": ratio, "run": run,
           "bars": rows, "max_bars": MAX_FOOTPRINT_BARS}
    if first:
        out["note"] = (out["note"] + "；" if out["note"] else "") + f"只给最后 {MAX_FOOTPRINT_BARS} 根的足迹"
    return out


# ------------------------------------------------------------------ Delta、CVD ----

def polarity(o, c, v, prev_c) -> np.ndarray:
    """用一根 K 线自己的涨跌估 Delta：收涨 +量，收跌 −量，平盘和上一根收盘比（Talyx 的 _bar_polarity_delta）。"""
    o, c, v, pc = (np.asarray(x, dtype=float) for x in (o, c, v, prev_c))
    d = np.where(c > o, v, np.where(c < o, -v, 0.0))
    flat = c == o
    with np.errstate(invalid="ignore"):
        d = np.where(flat & (c > pc), v, d)
        d = np.where(flat & (c < pc), -v, d)
    d[np.isnan(v) | np.isnan(o) | np.isnan(c)] = np.nan
    return d


def _bar_polarity(df: pd.DataFrame) -> np.ndarray:
    c = df["close"].to_numpy(dtype=float)
    prev = np.concatenate([[np.nan], c[:-1]]) if len(c) else c
    return polarity(df["open"], c, df["volume"], prev)


def _sub_frame(sym, sub: str, adjust: str, now: datetime | None) -> pd.DataFrame | None:
    try:
        if sub == "day":
            return bars_mod.load(sym, "day", bars_mod.MAX_COUNT["day"], adjust, now=now, with_name=False).df
        if not bars_mod.minutes_ready():
            return None
        return bars_mod.load(sym, sub, bars_mod.MAX_COUNT[sub], "none", now=now, with_name=False).df
    except (ChartError, DataError, SymbolError, ValueError):
        return None


def infer(parent: pd.DataFrame, period: str, subs: dict[str, pd.DataFrame | None]) -> tuple[np.ndarray, np.ndarray]:
    """用更小周期的 K 线推算每根的 Delta。subs：{小周期: 表}。返回 (delta, 有没有推算出来)。
    小 K 线按结束时刻归到第一根结束时刻不早于它的大 K 线里（日线及以上按日期）；最早那根大 K 线可能只盖住一部分，不用。"""
    n = len(parent)
    delta = np.full(n, np.nan)
    if not n:
        return delta, np.zeros(0, dtype=bool)
    daily = not bars_mod.is_minute(period)
    pdates = parent["date"].to_numpy(dtype="datetime64[ns]")
    for sp in LOWER.get(period, ()):
        sub = subs.get(sp)
        if sub is None or not len(sub):
            continue
        sd = _bar_polarity(sub)
        keys = sub["date"].to_numpy(dtype="datetime64[ns]")
        if daily:
            keys = keys.astype("datetime64[D]").astype("datetime64[ns]")
        idx = np.searchsorted(pdates, keys, side="left")
        ok = (idx < n) & ~np.isnan(sd)
        if not ok.any():
            continue
        sums = np.bincount(idx[ok], weights=sd[ok], minlength=n)
        has = np.bincount(idx[ok], minlength=n) > 0
        has[int(idx[ok].min())] = False                 # 最早那根可能只盖住一部分
        fill = has & np.isnan(delta)
        delta[fill] = sums[fill]
    return delta, ~np.isnan(delta)


def delta_series(df: pd.DataFrame, sym, period: str, mode: str = "auto", trades: dict | None = None,
                 subs: dict | None = None, adjust: str = "qfq", now: datetime | None = None) -> tuple[np.ndarray, np.ndarray]:
    """每根的 Delta 和它的来历（est：0 逐笔、1 小周期推算、2 这根自己估；NaN 没有）。
    trades：load_trades 的结果；不给时按需要去取（有逐笔接口时）。subs：小周期的表，不给时按需要去取。"""
    n = len(df)
    delta = np.full(n, np.nan)
    est = np.full(n, np.nan)
    if trades is None and sym is not None and provider() is not None:
        trades = load_trades(sym, period, df)
    if trades and trades.get("bars"):
        keys = bars_mod.frame_dates(df, period)
        for i, k in enumerate(keys):
            b = trades["bars"].get(k)
            if b is not None and b.get("buy") is not None and b.get("sell") is not None:
                delta[i] = float(b["buy"]) - float(b["sell"])
                est[i] = EST_REAL
    if mode == "ticks" or not np.isnan(delta).any():
        return delta, est
    if sym is not None and LOWER.get(period):
        if subs is None:
            subs = {sp: _sub_frame(sym, sp, adjust, now) for sp in LOWER[period]}
        inf, got = infer(df, period, subs)
        fill = np.isnan(delta) & got
        delta[fill] = inf[fill]
        est[fill] = EST_LOWER
    still = np.isnan(delta)
    if still.any():
        bar = _bar_polarity(df)
        delta[still] = bar[still]
        est[still & ~np.isnan(bar)] = EST_BAR
    return delta, est


def cvd(delta: np.ndarray, df: pd.DataFrame, period: str, reset: str = "auto") -> np.ndarray:
    """Delta 的累加。reset：session 每个交易日从 0 起；none 不归零；auto 分钟线按天归零、日线及以上不归零。
    没有 Delta 的那根是 NaN，累计数照旧往下接（Talyx 的做法）。"""
    if reset == "auto":
        reset = "session" if bars_mod.is_minute(period) else "none"
    days = pd.to_datetime(df["date"]).dt.normalize().to_numpy() if len(df) else []
    out = np.full(len(delta), np.nan)
    total, last = 0.0, None
    for i, d in enumerate(delta):
        if reset == "session":
            if last is not None and days[i] != last:
                total = 0.0
            last = days[i]
        if not np.isnan(d):
            total += d
            out[i] = total
    return out


def stacked_series(df: pd.DataFrame, sym, period: str, side: str, ratio: float = RATIO_DEFAULT,
                   run: int = RUN_DEFAULT, trades: dict | None = None) -> np.ndarray:
    """每根足迹里连续失衡的段数（side：buy / sell），没有逐笔的那根是 NaN。警报用。"""
    if footprint_support(sym, period):
        raise ChartError(footprint_support(sym, period))
    if trades is None:
        trades = load_trades(sym, period, df)
    if not trades or not trades.get("bars"):
        raise ChartError("没有逐笔成交的数据，足迹图的连续失衡算不了（要行情模块录下来）")
    keys = bars_mod.frame_dates(df, period)
    out = np.full(len(df), np.nan)
    for i, k in enumerate(keys):
        b = trades["bars"].get(k)
        if b and b.get("levels"):
            step = float(trades.get("step") or 0.01)
            agg = aggregate(b["levels"], step, ratio, run)
            out[i] = float(len(agg["buy_runs" if side == "buy" else "sell_runs"]))
    return out


# ------------------------------------------------------------------ 热力图、盘口梯 ----

def sample_book(sym, period: str, df: pd.DataFrame) -> list[dict]:
    """示例的盘口快照：每根 K 线一张，收盘价上下各 20 档，离得越远挂单越多，偶尔有大单。"""
    keys = bars_mod.frame_dates(df, period)
    out = []
    if not len(df):
        return out
    tick = _tick_of(sym, float(df["close"].iloc[-1]))
    step = nice_step(tick, float(df["close"].iloc[-1]) * 0.002)
    nd = _decimals(step)
    for key, c in zip(keys, df["close"]):
        if not math.isfinite(c):
            continue
        rng = np.random.default_rng(zlib.crc32(f"book|{sym.canonical}|{key}".encode()))
        mid = round(c / step) * step
        bids, asks = [], []
        for j in range(1, 21):
            for side, sign in ((bids, -1), (asks, 1)):
                qty = (50 + 15 * j) * (0.5 + rng.random()) * (6 if rng.random() < 0.04 else 1)
                side.append([round(mid + sign * j * step, nd), round(float(qty), 2)])
        out.append({"time": key, "bids": bids, "asks": asks})
    return out


def heatmap(sym, period: str, view: pd.DataFrame, sample: bool = False) -> dict:
    why = heatmap_support(sym)
    if why:
        return {"available": False, "reason": why, "snapshots": []}
    if sample:
        return {"available": True, "sample": True, "note": SAMPLE_NOTE, "snapshots": sample_book(sym, period, view)}
    fn = book_provider()
    if fn is None or not len(view):
        return {"available": False, "reason": "还没有录下来的盘口快照（要行情模块录），热力图先空着。", "snapshots": [],
                "can_sample": True}
    keys = bars_mod.frame_dates(view, period)
    try:
        snaps = fn(sym, keys[0], keys[-1]) or []
    except (DataError, SymbolError, ValueError) as exc:
        return {"available": False, "reason": f"盘口快照没取到：{exc}", "snapshots": []}
    return {"available": bool(snaps), "sample": False, "snapshots": snaps[-2500:],
            **({} if snaps else {"reason": "这一段没有录下来的盘口快照"})}


def ladder(book: dict) -> dict:
    """五档盘口整理成盘口梯：从卖五到买五，每档带累计量，前端按量画条。"""
    asks = sorted(book.get("asks") or [], key=lambda x: x["price"])
    bids = sorted(book.get("bids") or [], key=lambda x: -x["price"])
    rows, cum = [], 0.0
    for a in asks:
        cum += a["volume"]
        rows.append({"price": a["price"], "ask": a["volume"], "ask_cum": cum})
    rows.reverse()
    cum = 0.0
    for b in bids:
        cum += b["volume"]
        rows.append({"price": b["price"], "bid": b["volume"], "bid_cum": cum})
    top = max([r.get("ask", 0) or r.get("bid", 0) for r in rows] or [0])
    return {"rows": rows, "max": top}
