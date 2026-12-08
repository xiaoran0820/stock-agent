"""图表类型：按时间的几种由前端直接画；平均 K 线和五种"不按时间"的图由这里从 K 线换算。

不按时间的图（砖形、卡吉、点数、新价线、范围线）的规矩照 TradingView 的做法，Talyx 的说明
（`modules/chart/README.md`）和写法（`modules/chart/backend/projection.py`，Apache-2.0）是参考，代码是这里自己写的：

- 格子大小（砖形、点数、范围线）没填时，取窗口里最后一根的 ATR(14)（Wilder 平滑，第一根的真实波幅取高 − 低），
  取整到最小变动价位，至少一个；卡吉的转向幅度没填时也取这个数。回放时前端把开图时定下的大小带回来，
  不让它跟着截断的数据变。
- 砖形图、点数图从窗口里第一根的第一个价格起算（只用收盘时是收盘价，用高低价时是开盘价），不对齐到格子的整数倍。
- 只用收盘价，或者按"开 → 低 → 高 → 收"（阳线）/"开 → 高 → 低 → 收"（阴线）的顺序走一遍高低价
  （日 K 不知道当天先到高还是先到低，这是约定，不是事实）。
- 砖形：同方向每满一格出一块；反方向要走满两格才出一块，新砖从上一块收盘再往回一格的地方开始。
- 卡吉：同方向的新高（新低）把当前这一笔延长；反方向走够转向幅度才转折出新的一笔。粗细（阳线 / 阴线）
  看是否越过前一个肩（上一笔向上线的顶）或腰（上一笔向下线的底），在越过的那个价位变粗或变细。
- 点数：X 列向上、O 列向下，每格一个记号；反方向走够"转向格数"才换列，新列从上一列末端往回一格开始。
- 新价线（N 线）：收盘高过最近 N 根线的最高就画一根向上的线（从上一根线的顶开始），低过最低就画向下的线。
- 范围线：每根正好一个"范围"高；向上走满时收在 低 + 范围，向下走满时收在 高 − 范围，先往反方向走的那一段留作影线。

平均 K 线（Heikin Ashi）按时间：收 = (开+高+低+收)/4，开 = (上一根的开 + 上一根的收)/2（第一根取 (开+收)/2），
高、低再和这两个值比一下。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .library import ChartError, rma, true_range

TIME_TYPES = ("candles", "hollow", "bars", "line", "line_markers", "step", "area", "baseline", "columns", "heikin_ashi",
              "footprint")
BRICK_TYPES = ("renko", "kagi", "point_figure", "line_break", "range")

TYPES = (
    ("candles", "蜡烛图", "按时间"), ("hollow", "空心蜡烛", "按时间"), ("bars", "美国线", "按时间"),
    ("line", "折线", "按时间"), ("line_markers", "带点折线", "按时间"), ("step", "阶梯线", "按时间"),
    ("area", "面积图", "按时间"), ("baseline", "基准线", "按时间"), ("columns", "柱状图", "按时间"),
    ("heikin_ashi", "平均 K 线", "按时间"),
    ("renko", "砖形图", "不按时间"), ("kagi", "卡吉图", "不按时间"), ("point_figure", "点数图", "不按时间"),
    ("line_break", "新价线", "不按时间"), ("range", "范围线", "不按时间"),
    ("footprint", "成交量足迹图", "订单流"),
)

MAX_BRICKS = 20000          # 换算出来最多多少根
MAX_STEPS = 4096            # 一根 K 线最多跨多少格（格子太小时报错，不让一根 K 线出几万块砖）


@dataclass
class Options:
    source: str = "close"            # close | ohlc
    box: float | None = None         # 砖形、点数、范围线的格子；卡吉的转向幅度
    reversal: int = 3                # 点数图换列要走几格
    lines: int = 3                   # 新价线看最近几根


@dataclass
class Projection:
    kind: str
    rows: list[tuple] = field(default_factory=list)     # (源 K 线下标, 开, 高, 低, 收, 方向, 格数)
    box: float | None = None
    box_basis: str = ""
    kagi: list[dict] | None = None    # 卡吉图每一笔的粗细：{"yang": 起点是不是粗线, "switch": 在哪个价位变粗/变细或 None}


def min_tick(kind: str, price: float) -> float:
    """最小变动价位（取格子大小时取整、页面定小数位数用）：ETF 和 1 块钱以下的按 0.001，其余 0.01。
    加密货币各个交易对的价位差得很远（BTC 几万、SHIB 十万分之一），按价格留 5 位有效数字，最粗 0.01、最细 1e-8：
    BTC、ETH、SOL 是 0.01，XRP（2 USDT 上下）是 0.0001，SHIB 是 1e-8，和币安这几个交易对的最小变动价位一样。"""
    if kind == "crypto":
        if not price or not math.isfinite(price) or price <= 0:
            return 0.01
        return float(min(0.01, max(1e-8, 10.0 ** (math.floor(math.log10(abs(price))) - 4))))
    return 0.001 if kind == "etf" or (price and abs(price) < 1) else 0.01


def default_box(df: pd.DataFrame, tick: float, length: int = 14) -> float:
    """窗口里最后一根的 ATR(length)，取整到最小变动价位（至少一个）。"""
    h, l, c = (df[k].to_numpy(dtype=float) for k in ("high", "low", "close"))
    if not len(c):
        raise ChartError("没有 K 线，定不了格子大小")
    tr = true_range(h, l, c)
    if len(tr) >= length:
        atr = float(rma(tr, length)[-1])
    else:
        atr = float(np.mean(tr))
    if not math.isfinite(atr) or atr <= 0:
        atr = tick
    return max(1, round(atr / tick)) * tick


def _path(o: float, h: float, l: float, c: float) -> tuple:
    return (o, l, h, c) if c >= o else (o, h, l, c)


def _prices(df: pd.DataFrame, source: str):
    o, h, l, c = (df[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close"))
    for i in range(len(c)):
        yield i, (_path(o[i], h[i], l[i], c[i]) if source == "ohlc" else (c[i],))


def _too_far(prices: tuple, anchor: float, unit: float) -> bool:
    steps = 0.0
    for p in prices:
        steps += abs(p - anchor) / unit
        anchor = p
    return steps > MAX_STEPS


def _guard(rows: list) -> None:
    if len(rows) > MAX_BRICKS:
        raise ChartError(f"换算出来超过 {MAX_BRICKS} 根，格子太小了，请调大")


def heikin_ashi(df: pd.DataFrame) -> pd.DataFrame:
    o, h, l, c = (df[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close"))
    n = len(c)
    ha_c = (o + h + l + c) / 4
    ha_o = np.empty(n)
    if n:
        ha_o[0] = (o[0] + c[0]) / 2
        for i in range(1, n):
            ha_o[i] = (ha_o[i - 1] + ha_c[i - 1]) / 2
    out = df.copy()
    out["open"], out["close"] = ha_o, ha_c
    out["high"] = np.maximum(h, np.maximum(ha_o, ha_c))
    out["low"] = np.minimum(l, np.minimum(ha_o, ha_c))
    return out


def renko(df: pd.DataFrame, box: float, source: str = "close") -> list[tuple]:
    rows: list[tuple] = []
    last: float | None = None
    d = 0
    for i, prices in _prices(df, source):
        if last is None:
            last = prices[0]
        if _too_far(prices, last, box):
            raise ChartError(f"一根 K 线跨了 {MAX_STEPS} 格以上，格子太小了，请调大")
        for p in prices:
            while True:
                if d >= 0 and p >= last + box - 1e-12 * box:
                    rows.append((i, last, last + box, last, last + box, 1, 1))
                    last, d = last + box, 1
                elif d <= 0 and p <= last - box + 1e-12 * box:
                    rows.append((i, last, last, last - box, last - box, -1, 1))
                    last, d = last - box, -1
                elif d == 1 and p <= last - 2 * box + 1e-12 * box:
                    rows.append((i, last - box, last - box, last - 2 * box, last - 2 * box, -1, 1))
                    last, d = last - 2 * box, -1
                elif d == -1 and p >= last + 2 * box - 1e-12 * box:
                    rows.append((i, last + box, last + 2 * box, last + box, last + 2 * box, 1, 1))
                    last, d = last + 2 * box, 1
                else:
                    break
            _guard(rows)
    return rows


def kagi(df: pd.DataFrame, reversal: float, source: str = "close") -> tuple[list[tuple], list[dict]]:
    rows: list[list] = []
    end: float | None = None
    d = 0
    for i, prices in _prices(df, source):
        if end is None:
            end = prices[0]
        for p in prices:
            if (d == 1 and p > end) or (d == -1 and p < end):          # 同方向：这一笔延长
                r = rows[-1]
                r[2], r[3], r[4] = max(r[2], p), min(r[3], p), p           # 日期仍记这一笔开始的那根
            elif d == 0 and p != end:
                d = 1 if p > end else -1
                rows.append([i, end, max(end, p), min(end, p), p, d, None])
            elif d == 1 and p <= end - reversal:
                d = -1
                rows.append([i, end, end, p, p, -1, None])
            elif d == -1 and p >= end + reversal:
                d = 1
                rows.append([i, end, p, end, p, 1, None])
            else:
                continue
            end = p
        _guard(rows)
    # 粗细：越过前一个肩（上一笔向上线的顶）变粗，跌破前一个腰（上一笔向下线的底）变细
    styles: list[dict] = []
    yang = bool(rows and rows[0][5] == 1)
    shoulder = waist = None
    for r in rows:
        start, switch = yang, None
        if r[5] == 1:
            if not yang and shoulder is not None and r[4] > shoulder:
                yang, switch = True, shoulder
            shoulder = r[4]
        else:
            if yang and waist is not None and r[4] < waist:
                yang, switch = False, waist
            waist = r[4]
        styles.append({"yang": start, "switch": switch, "yang_end": yang})
    return [tuple(r) for r in rows], styles


def point_figure(df: pd.DataFrame, box: float, reversal: int = 3, source: str = "close") -> list[tuple]:
    rows: list[list] = []
    end: float | None = None
    d = 0
    eps = 1e-9
    for i, prices in _prices(df, source):
        if end is None:
            end = prices[0]
        if _too_far(prices, end, box):
            raise ChartError(f"一根 K 线跨了 {MAX_STEPS} 格以上，格子太小了，请调大")
        for p in prices:
            if (d == 1 and p >= end + box - eps * box) or (d == -1 and p <= end - box + eps * box):    # 本列加格
                k = math.floor(abs(p - end) / box + eps)
                end = end + d * k * box
                r = rows[-1]
                r[2], r[3], r[4], r[6] = max(r[2], end), min(r[3], end), end, r[6] + k
                continue
            if d == 0:
                k = math.floor(abs(p - end) / box + eps)
                if not k:
                    continue
                d, origin = (1 if p > end else -1), end
                end = origin + d * k * box
            elif d == 1 and p <= end - reversal * box + eps * box:
                d, origin = -1, end - box
                k = math.floor((origin - p) / box + eps) + 1
                end = origin - (k - 1) * box
            elif d == -1 and p >= end + reversal * box - eps * box:
                d, origin = 1, end + box
                k = math.floor((p - origin) / box + eps) + 1
                end = origin + (k - 1) * box
            else:
                continue
            rows.append([i, origin, max(origin, end), min(origin, end), end, d, k])
        _guard(rows)
    return [tuple(r) for r in rows]


def line_break(df: pd.DataFrame, lines: int = 3) -> list[tuple]:
    c = df["close"].to_numpy(dtype=float)
    rows: list[tuple] = []
    start = None
    for i in range(len(c)):
        if not rows:
            if start is None:
                start = c[i]
            elif c[i] != start:
                rows.append((i, start, max(start, c[i]), min(start, c[i]), c[i], 1 if c[i] > start else -1, None))
            continue
        window = rows[-lines:]
        top, bottom = max(r[2] for r in window), min(r[3] for r in window)
        last = rows[-1]
        if c[i] > top:
            rows.append((i, last[2], c[i], last[2], c[i], 1, None))
        elif c[i] < bottom:
            rows.append((i, last[3], last[3], c[i], c[i], -1, None))
        _guard(rows)
    return rows


def range_bars(df: pd.DataFrame, size: float, source: str = "close") -> list[tuple]:
    rows: list[tuple] = []
    origin = high = low = None
    for i, prices in _prices(df, "ohlc" if source == "ohlc" else "close"):
        if origin is not None and _too_far(prices, origin, size):
            raise ChartError(f"一根 K 线跨了 {MAX_STEPS} 格以上，范围太小了，请调大")
        for p in prices:
            if origin is None:
                origin = high = low = p
            if p > high:
                high = p
            elif p < low:
                low = p
            else:
                continue
            while high - low >= size - 1e-12 * size:
                if p == high:
                    bottom, low = low, low + size
                    close, d, top = low, 1, low
                else:
                    top, high = high, high - size
                    close, d, bottom = high, -1, high
                rows.append((i, origin, top, bottom, close, d, None))
                origin = close
                _guard(rows)
    return rows


def parse_options(kind: str, raw: dict | None) -> Options:
    raw = dict(raw or {})
    opt = Options()
    source = raw.get("source", "close")
    if source not in ("close", "ohlc"):
        raise ChartError("价格来源只能是 close（收盘价）或 ohlc（高低价）")
    opt.source = source
    box = raw.get("box")
    if box is not None:
        if isinstance(box, bool) or not isinstance(box, (int, float)) or not math.isfinite(box) or box <= 0:
            raise ChartError("格子大小要是正数")
        opt.box = float(box)
    for key, lo, hi in (("reversal", 1, 20), ("lines", 1, 10)):
        v = raw.get(key, getattr(opt, key))
        if isinstance(v, bool) or not isinstance(v, (int, float)) or int(v) != v or not lo <= v <= hi:
            raise ChartError(f"{'转向格数' if key == 'reversal' else '新价线根数'}要是 {lo} 到 {hi} 的整数")
        setattr(opt, key, int(v))
    return opt


def project(df: pd.DataFrame, kind: str, opt: Options, tick: float) -> Projection:
    """把 K 线换算成不按时间的图。df 要有 open/high/low/close。"""
    if kind not in BRICK_TYPES:
        raise ChartError(f"{kind} 不是不按时间的图")
    out = Projection(kind)
    if kind in ("renko", "point_figure", "range", "kagi"):
        if opt.box is None:
            out.box = default_box(df, tick)
            out.box_basis = f"没填，取窗口里最后一根的 ATR(14) = {out.box:g}（取整到最小变动价位 {tick:g}）"
        else:
            out.box = opt.box
            out.box_basis = "自己填的"
        if kind == "kagi":
            out.box_basis = out.box_basis.replace("ATR(14)", "ATR(14) 作为转向幅度")
    if kind == "renko":
        out.rows = renko(df, out.box, opt.source)
    elif kind == "kagi":
        out.rows, out.kagi = kagi(df, out.box, opt.source)
    elif kind == "point_figure":
        out.rows = point_figure(df, out.box, opt.reversal, opt.source)
    elif kind == "line_break":
        out.rows = line_break(df, opt.lines)
    else:
        out.rows = range_bars(df, out.box, opt.source)
    return out


def to_frame(df: pd.DataFrame, proj: Projection) -> pd.DataFrame:
    """换算结果变成和 K 线一样的表（date 是产生这一根的那根 K 线的日期，成交量为空），好让指标照常算。"""
    idx = [r[0] for r in proj.rows]
    dates = df["date"].to_numpy()[idx] if idx else df["date"].to_numpy()[:0]
    return pd.DataFrame({
        "date": pd.to_datetime(dates),
        "open": [r[1] for r in proj.rows], "high": [r[2] for r in proj.rows],
        "low": [r[3] for r in proj.rows], "close": [r[4] for r in proj.rows],
        "volume": np.full(len(proj.rows), np.nan),
        "direction": [r[5] for r in proj.rows], "boxes": [r[6] if r[6] is not None else np.nan for r in proj.rows],
    })
