"""K 线的程序特征（终端版方案 5.2）：每根 K 线的几何、摆动高低点、六个诊断问题的答案、关键位、周期位置、把握度。

**只看当时以前的数据**：第 t 根的结果只用第 0..t 根。逐根的数组（均线、ATR、均量、20 根区间）都是往回看的；
摆动高低点要等右边 3 根收完才算确认，第 t 根只用 i + 3 ≤ t 的那些。`tests/test_pa_features.py` 把第 t 根以后的
数据整段改掉，第 t 根的结果必须一模一样。

阈值都是这个领域常用的取法，依据写在各自旁边；改阈值要同时改 `pa/texts.py` 里给人看的解释和
`docs/terminal-server-notes.md` 的阈值表。
"""

from __future__ import annotations

import math
from bisect import bisect_right
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

# ---- 阈值 ----------------------------------------------------------------
SWING_K = 3             # 摆动高低点左右各看 3 根：比 2 根少一些噪声，又不至于像 5 根那样确认得太晚（日线上晚一周）
RANGE_BARS = 20         # 第 2 问的区间、第 4 问的均量都看 20 根（日线约一个月）
UPPER, LOWER = 2 / 3, 1 / 3     # 区间的上部、下部：三等分
VOL_EXPAND, VOL_SHRINK = 1.5, 0.7   # 量比 ≥ 1.5 算放量、≤ 0.7 算缩量（常用的"放量一半以上 / 缩三成"）
ATR_N = 14              # 关键位距离、止损余量用的 ATR 周期（Wilder 的原始取法）
ATR_FAST, ATR_SLOW = 5, 20      # 第 6 问：近 5 根平均波幅比近 20 根
VOLA_EXPAND, VOLA_CONTRACT = 1.2, 0.8   # 比值 ≥ 1.2 算波动扩张、≤ 0.8 算收缩（上下各留两成的中间地带）
MA_WINDOWS = (20, 60, 120, 250)  # 重要均线：月、季、半年、年
LEVEL_LOOKBACK = 250    # 前高前低只看最近 250 根（日线约一年）
SWING_LEVELS = 3        # 关键位里放最近 3 个前高、3 个前低
NEAR_ATR = 1.0          # 第 5 问：最近的关键位离收盘不到 1 个 ATR 算"近"
EQUAL_ATR = 0.1         # 两个摆动点相差不到 0.1 个 ATR 算一样高（第 1 问）
BODY_HALF = 0.5         # 第 3 问：实体超过全幅一半
EXTREME = 1 / 3         # 第 3 问：收在最高或最低的三分之一里
DOJI_BODY = 0.1         # 实体不到全幅一成算十字星
TAIL_X = 2.0            # 锤头、射击之星：影线至少是实体的 2 倍，且占全幅一半以上


@dataclass(frozen=True)
class Level:
    price: float
    kind: str               # prev_high / prev_low / round / ma（和 Diagnosis 的 key_levels 同一套）
    label: str
    role: str               # support / resistance：在收盘价以下的算支撑，以上的算阻力
    distance_pct: float     # (价位 − 收盘) ÷ 收盘 × 100，带正负号
    distance_atr: float     # (价位 − 收盘) ÷ ATR(14)，带正负号
    index: int | None = None    # 前高前低是第几根（关键位出自哪根 K 线）

    def to_dict(self) -> dict:
        return {"price": self.price, "kind": self.kind, "label": self.label, "role": self.role,
                "distance_pct": self.distance_pct, "distance_atr": self.distance_atr}


@dataclass(frozen=True)
class BarShape:
    body_ratio: float       # 实体 ÷ 全幅
    close_pos: float        # 收盘在全幅里的位置，0 = 最低，1 = 最高
    direction: str          # bull / bear / doji
    quality: str            # strong / medium / weak（第 3 问）
    bias: str               # bull / bear / neutral：这根偏多还是偏空
    pattern: str            # 形态名（给人看的，中文）


@dataclass
class Snapshot:
    """第 t 根收盘时的全部特征。"""
    t: int
    date: str
    open: float
    high: float
    low: float
    close: float
    atr: float
    bar: BarShape
    trend: str                      # up / down / range（第 1 问）
    swing_highs: list[tuple[int, float]]    # 最近两个确认过的摆动高点 (第几根, 价)
    swing_lows: list[tuple[int, float]]
    range_pos: float | None         # 第 2 问：在 20 根区间里的位置
    range_answer: str               # upper / middle / lower
    range_high: float
    range_low: float
    vol_ratio: float | None         # 第 4 问：量比
    volume_state: str               # expanding / normal / shrinking
    vola_ratio: float | None        # 第 6 问：ATR(5) ÷ ATR(20)
    volatility_state: str           # expanding / normal / contracting
    levels: list[Level]
    near: bool                      # 第 5 问
    cycle_position: str             # impulse / pullback / consolidation / reversal_watch
    confidence: float
    agreement: list[tuple[str, bool]]   # 算把握度用的几项核对：(名字, 是否和诊断一致)
    mas: dict[int, float] = field(default_factory=dict)
    new_high: bool = False          # 今天的最高价创了 20 根新高
    new_low: bool = False

    @property
    def nearest(self) -> Level | None:
        return self.levels[0] if self.levels else None

    def answers(self) -> dict:
        """六个诊断问题的答案（枚举值）。"""
        return {
            "q1_trend_structure": self.trend,
            "q2_range_position": self.range_answer,
            "q3_last_bar_strength": self.bar.quality,
            "q4_volume_state": self.volume_state,
            "q5_near_key_level": "near" if self.near else "far",
            "q6_volatility_state": self.volatility_state,
        }

    def levels_below(self, price: float, kinds: tuple[str, ...] | None = None) -> list[Level]:
        out = [lv for lv in self.levels if lv.price < price and (kinds is None or lv.kind in kinds)]
        return sorted(out, key=lambda lv: -lv.price)

    def levels_above(self, price: float, kinds: tuple[str, ...] | None = None) -> list[Level]:
        out = [lv for lv in self.levels if lv.price > price and (kinds is None or lv.kind in kinds)]
        return sorted(out, key=lambda lv: lv.price)


def _sma(x: np.ndarray, n: int) -> np.ndarray:
    """往回看的简单平均：out[t] = mean(x[t-n+1..t])，不够 n 根是 NaN。"""
    out = np.full(len(x), np.nan)
    if n <= 0 or len(x) < n:
        return out
    c = np.cumsum(np.insert(x.astype(float), 0, 0.0))
    out[n - 1:] = (c[n:] - c[:-n]) / n
    return out


def _sig(x: float) -> float:
    """价位留 6 位有效数字，免得出现 1499.9999999 这种数。"""
    return float(f"{x:.6g}") if math.isfinite(x) else x


def round_step(price: float) -> float:
    """整数关口的间隔：价格所在数量级的一半（12.3 → 5，168 → 50，1680 → 500，3.45 → 0.5）。"""
    if price <= 0:
        return 0.0
    return 10 ** math.floor(math.log10(price)) / 2


def bar_labels(dates) -> tuple[list[str], bool]:
    """K 线的时刻标签和是不是分钟线：日线及以上只写日期（2026-12-09），分钟线写到分钟（2026-12-09 10:35，这根走完的时刻）。
    有一根不在零点就算分钟线。分析结果的 as_of、关键位的名字、事后跟踪、预测对答案都用这一套，所以要一致。"""
    ts = pd.to_datetime(pd.Series(dates))
    intraday = bool(len(ts)) and bool((ts != ts.dt.normalize()).any())
    fmt_ = "%Y-%m-%d %H:%M" if intraday else "%Y-%m-%d"
    return [d.strftime(fmt_) for d in ts], intraday


class KlineFeatures:
    """一次算好整段的逐根数组，`snapshot(t)` 取第 t 根收盘时的特征。

    df 至少要有 date、open、high、low、close、volume 几列（复权价；分钟线是不复权价，date 是这根走完的时刻）。
    unit 是周期的中文单位（日 / 周 / 月 / 5 分钟……），只用在关键位的名字里。
    """

    def __init__(self, df: pd.DataFrame, unit: str = "日") -> None:
        if len(df) == 0:
            raise ValueError("没有 K 线")
        self.df = df.reset_index(drop=True)
        self.unit = unit
        self.dates, self.intraday = bar_labels(self.df["date"])
        self.days = [d[:10] for d in self.dates]                       # 每根属于哪个交易日（A 股分钟线的 T+1 按它算）
        self.day_index = np.unique(np.array(self.days), return_inverse=True)[1]
        o = self.df["open"].to_numpy(dtype=float)
        h = self.df["high"].to_numpy(dtype=float)
        lo = self.df["low"].to_numpy(dtype=float)
        c = self.df["close"].to_numpy(dtype=float)
        v = self.df["volume"].to_numpy(dtype=float) if "volume" in self.df else np.zeros(len(c))
        v = np.where(np.isfinite(v), v, 0.0)
        self.o, self.h, self.l, self.c, self.v = o, h, lo, c, v
        n = len(c)
        self.n = n

        prev_c = np.concatenate([[c[0]], c[:-1]])
        tr = np.maximum(h - lo, np.maximum(np.abs(h - prev_c), np.abs(lo - prev_c)))
        tr[0] = h[0] - lo[0]
        self.tr = tr
        self.atr = _sma(tr, ATR_N)
        self.atr_fast = _sma(tr, ATR_FAST)
        self.atr_slow = _sma(tr, ATR_SLOW)
        self.ma = {w: _sma(c, w) for w in MA_WINDOWS}

        # 量比：今天的量 ÷ 之前 20 根的平均量（不含今天）
        vol_mean_prev = np.full(n, np.nan)
        vm = _sma(v, RANGE_BARS)
        vol_mean_prev[1:] = vm[:-1]
        with np.errstate(divide="ignore", invalid="ignore"):
            self.vol_ratio = np.where(vol_mean_prev > 0, v / vol_mean_prev, np.nan)

        hs, ls = pd.Series(h), pd.Series(lo)
        self.hi_n = hs.rolling(RANGE_BARS, min_periods=1).max().to_numpy()
        self.lo_n = ls.rolling(RANGE_BARS, min_periods=1).min().to_numpy()
        self.hi_prev = np.concatenate([[np.nan], self.hi_n[:-1]])     # 之前 20 根的最高（不含今天）
        self.lo_prev = np.concatenate([[np.nan], self.lo_n[:-1]])
        self.hi_year = hs.rolling(LEVEL_LOOKBACK, min_periods=1).max().to_numpy()
        self.lo_year = ls.rolling(LEVEL_LOOKBACK, min_periods=1).min().to_numpy()

        self.swing_high_idx, self.swing_low_idx = self._swings()
        self._cache: dict[int, Snapshot] = {}

    # ---- 摆动高低点 --------------------------------------------------------
    def _swings(self) -> tuple[list[int], list[int]]:
        """第 i 根比左边 3 根都高、不低于右边 3 根，算摆动高点；低点对称。

        左边用严格大于、右边用不低于：平顶（两根一样高）只记前一根，不重复记。
        要等第 i + 3 根收完才知道，所以 snapshot(t) 只用 i + 3 ≤ t 的。
        """
        h, lo, k, n = self.h, self.l, SWING_K, self.n
        highs, lows = [], []
        for i in range(k, n - k):
            if h[i] > h[i - k:i].max() and h[i] >= h[i + 1:i + k + 1].max():
                highs.append(i)
            if lo[i] < lo[i - k:i].min() and lo[i] <= lo[i + 1:i + k + 1].min():
                lows.append(i)
        return highs, lows

    def confirmed(self, t: int, highs: bool, count: int, lookback: int | None = None) -> list[int]:
        """到第 t 根为止确认了的最近 count 个摆动点（按时间先后）。"""
        idx = self.swing_high_idx if highs else self.swing_low_idx
        pos = bisect_right(idx, t - SWING_K)
        out = idx[max(0, pos - count):pos]
        if lookback is not None:
            out = [i for i in out if i > t - lookback]
        return out

    # ---- 单根的形态 --------------------------------------------------------
    def bar_shape(self, t: int) -> BarShape:
        o, h, lo, c = self.o[t], self.h[t], self.l[t], self.c[t]
        rng = h - lo
        body = abs(c - o)
        if rng <= 0:
            return BarShape(0.0, 0.5, "doji", "weak", "neutral", "一字线")
        br = body / rng
        cp = (c - lo) / rng
        direction = "bull" if c > o else "bear" if c < o else "doji"
        big_body = br > BODY_HALF
        # 收在"顺着实体方向"的极端三分之一里：阳线收在上三分之一、阴线收在下三分之一；十字星看收在哪头
        if direction == "bull":
            extreme = cp >= 1 - EXTREME
        elif direction == "bear":
            extreme = cp <= EXTREME
        else:
            extreme = cp >= 1 - EXTREME or cp <= EXTREME
        quality = "strong" if big_body and extreme else "medium" if big_body or extreme else "weak"
        if cp >= 1 - EXTREME or (direction == "bull" and big_body):
            bias = "bull"
        elif cp <= EXTREME or (direction == "bear" and big_body):
            bias = "bear"
        else:
            bias = "neutral"
        upper_tail = h - max(o, c)
        lower_tail = min(o, c) - lo
        prev_ok = t > 0
        if prev_ok and h > self.h[t - 1] and lo < self.l[t - 1]:
            pattern = "外包阳线" if c > o else "外包阴线" if c < o else "外包十字"
        elif prev_ok and h <= self.h[t - 1] and lo >= self.l[t - 1]:
            pattern = "内包线"
        elif lower_tail >= TAIL_X * body and lower_tail >= 0.5 * rng and cp >= 0.6:
            pattern = "锤头线"
        elif upper_tail >= TAIL_X * body and upper_tail >= 0.5 * rng and cp <= 0.4:
            pattern = "射击之星"
        elif br < DOJI_BODY:
            pattern = "十字星"
        elif big_body:
            pattern = "趋势阳线" if direction == "bull" else "趋势阴线"
        else:
            pattern = "阳线" if direction == "bull" else "阴线" if direction == "bear" else "十字星"
        return BarShape(round(br, 4), round(cp, 4), direction, quality, bias, pattern)

    # ---- 第 t 根的全部特征 --------------------------------------------------
    def snapshot(self, t: int) -> Snapshot:
        if t < 0:
            t += self.n
        if not 0 <= t < self.n:
            raise IndexError(t)
        hit = self._cache.get(t)
        if hit is not None:
            return hit
        snap = self._snapshot(t)
        self._cache[t] = snap
        return snap

    def _snapshot(self, t: int) -> Snapshot:
        c = float(self.c[t])
        atr = float(self.atr[t])
        if not math.isfinite(atr) or atr <= 0:
            # 不够 14 根时用已有的真实波幅平均（只在很短的历史上出现）
            atr = float(np.mean(self.tr[:t + 1])) or max(c * 0.01, 1e-9)
        bar = self.bar_shape(t)

        # 第 1 问：最近两个摆动高点、两个摆动低点
        sh = [(i, float(self.h[i])) for i in self.confirmed(t, True, 2)]
        sl = [(i, float(self.l[i])) for i in self.confirmed(t, False, 2)]
        tol = EQUAL_ATR * atr
        trend = "range"
        if len(sh) == 2 and len(sl) == 2:
            dh, dl = sh[1][1] - sh[0][1], sl[1][1] - sl[0][1]
            if dh > tol and dl > tol:
                trend = "up"
            elif dh < -tol and dl < -tol:
                trend = "down"

        # 第 2 问：20 根区间里的位置
        hi, lo = float(self.hi_n[t]), float(self.lo_n[t])
        if hi > lo:
            rp = (c - lo) / (hi - lo)
            range_answer = "upper" if rp >= UPPER else "lower" if rp <= LOWER else "middle"
        else:
            rp, range_answer = None, "middle"

        # 第 4 问：量比
        vr = self.vol_ratio[t]
        vr = float(vr) if math.isfinite(vr) else None
        volume_state = "normal" if vr is None else "expanding" if vr >= VOL_EXPAND else "shrinking" if vr <= VOL_SHRINK else "normal"

        # 第 6 问：波动
        af, asl = self.atr_fast[t], self.atr_slow[t]
        vola = float(af / asl) if math.isfinite(af) and math.isfinite(asl) and asl > 0 else None
        vola_state = ("normal" if vola is None else "expanding" if vola >= VOLA_EXPAND
                      else "contracting" if vola <= VOLA_CONTRACT else "normal")

        mas = {w: float(self.ma[w][t]) for w in MA_WINDOWS if math.isfinite(self.ma[w][t])}
        levels = self._levels(t, c, atr, mas)
        near = bool(levels) and bool(abs(levels[0].distance_atr) < NEAR_ATR)

        new_high = t >= 1 and math.isfinite(self.hi_prev[t]) and self.h[t] >= self.hi_prev[t]
        new_low = t >= 1 and math.isfinite(self.lo_prev[t]) and self.l[t] <= self.lo_prev[t]

        # 周期位置（依次判断，先中先算）
        last_sh = sh[-1][1] if sh else None
        last_sl = sl[-1][1] if sl else None
        if trend == "up" and last_sl is not None and c < last_sl:
            cycle = "reversal_watch"            # 收盘跌破了最近的摆动低点：上升结构被破坏，等着看是不是反转
        elif trend == "down" and last_sh is not None and c > last_sh:
            cycle = "reversal_watch"
        elif trend == "range":
            cycle = "consolidation"
        elif trend == "up" and range_answer == "upper" and bar.bias != "bear" and (
                (bar.bias == "bull" and bar.quality in ("strong", "medium")) or new_high):
            cycle = "impulse"                   # 顺着趋势在区间上部、这根有力或者创了新高：推动段
            # 创了新高却收在低处（偏空）的那根不算：冲高被打回来，是往回走的开始，归到回调段
        elif trend == "down" and range_answer == "lower" and bar.bias != "bull" and (
                (bar.bias == "bear" and bar.quality in ("strong", "medium")) or new_low):
            cycle = "impulse"
        else:
            cycle = "pullback"                  # 趋势还在、这几根在往回走：回调段

        agreement = self._agreement(t, trend, c, last_sh, last_sl, range_answer, vola_state)
        conf = 0.1 + 0.8 * (sum(ok for _, ok in agreement) / len(agreement)) if agreement else 0.1
        return Snapshot(
            t=t, date=self.dates[t], open=float(self.o[t]), high=float(self.h[t]), low=float(self.l[t]), close=float(c),
            atr=float(atr), bar=bar, trend=trend, swing_highs=sh, swing_lows=sl,
            range_pos=None if rp is None else round(float(rp), 4), range_answer=range_answer,
            range_high=hi, range_low=lo, vol_ratio=None if vr is None else round(vr, 3), volume_state=volume_state,
            vola_ratio=None if vola is None else round(vola, 3), volatility_state=vola_state,
            levels=levels, near=near, cycle_position=cycle, confidence=round(conf, 2), agreement=agreement,
            mas=mas, new_high=bool(new_high), new_low=bool(new_low),
        )

    def _agreement(self, t, trend, c, last_sh, last_sl, range_answer, vola_state) -> list[tuple[str, bool]]:
        """把握度 = 0.1 + 0.8 × (和诊断一致的项数 ÷ 能算的项数)。缺数据的项不算。"""
        ma20, ma60 = self.ma[20][t], self.ma[60][t]
        ma20_5 = self.ma[20][t - 5] if t >= 5 else np.nan
        out: list[tuple[str, bool]] = []

        def add(name: str, *vals_and_ok):
            *vals, ok = vals_and_ok
            if all(v is not None and math.isfinite(v) for v in vals):
                out.append((name, bool(ok)))

        if trend == "up":
            add("close_vs_ma20", ma20, c > ma20)
            add("ma20_vs_ma60", ma20, ma60, ma20 > ma60)
            add("above_last_swing_low", None if last_sl is None else last_sl, last_sl is not None and c > last_sl)
            add("ma20_rising", ma20, ma20_5, ma20 > ma20_5)
            out.append(("range_not_lower", bool(range_answer != "lower")))
        elif trend == "down":
            add("close_vs_ma20", ma20, c < ma20)
            add("ma20_vs_ma60", ma20, ma60, ma20 < ma60)
            add("below_last_swing_high", None if last_sh is None else last_sh, last_sh is not None and c < last_sh)
            add("ma20_falling", ma20, ma20_5, ma20 < ma20_5)
            out.append(("range_not_upper", range_answer != "upper"))
        else:
            add("ma20_near_ma60", ma20, ma60, abs(ma20 / ma60 - 1) < 0.03 if ma60 else False)
            add("ma20_flat", ma20, ma20_5, abs(ma20 / ma20_5 - 1) < 0.01 if ma20_5 else False)
            if last_sh is not None and last_sl is not None:
                out.append(("inside_swings", bool(last_sl <= c <= last_sh)))
            out.append(("volatility_not_expanding", vola_state != "expanding"))
            out.append(("range_middle", range_answer == "middle"))
        return out

    def _levels(self, t: int, c: float, atr: float, mas: dict[int, float]) -> list[Level]:
        raw: list[tuple[float, str, str, int | None]] = []
        for i in self.confirmed(t, True, SWING_LEVELS, LEVEL_LOOKBACK):
            raw.append((float(self.h[i]), "prev_high", f"前高（{self.dates[i]}）", i))
        for i in self.confirmed(t, False, SWING_LEVELS, LEVEL_LOOKBACK):
            raw.append((float(self.l[i]), "prev_low", f"前低（{self.dates[i]}）", i))
        lb = min(LEVEL_LOOKBACK, t + 1)
        yh, yl = float(self.hi_year[t]), float(self.lo_year[t])
        if all(abs(p - yh) > 1e-9 for p, k, _, _ in raw if k == "prev_high"):
            i = t - lb + 1 + int(np.argmax(self.h[t - lb + 1:t + 1]))
            raw.append((yh, "prev_high", f"{lb} 根内最高（{self.dates[i]}）", i))
        if all(abs(p - yl) > 1e-9 for p, k, _, _ in raw if k == "prev_low"):
            i = t - lb + 1 + int(np.argmin(self.l[t - lb + 1:t + 1]))
            raw.append((yl, "prev_low", f"{lb} 根内最低（{self.dates[i]}）", i))
        step = round_step(c)
        if step > 0:
            below = math.floor(c / step + 1e-9) * step
            for p in (below, below + step):
                p = _sig(p)
                if p > 0:
                    raw.append((p, "round", "整数关口", None))
        for w, val in mas.items():
            raw.append((val, "ma", f"{self.unit}级别 {w} 均线" if self.intraday else f"{w} {self.unit}均线", None))

        seen: set[tuple[str, float]] = set()
        levels: list[Level] = []
        for price, kind, label, idx in raw:
            key = (kind, round(price, 6))
            if key in seen or not math.isfinite(price) or price <= 0:
                continue
            seen.add(key)
            d = price - c
            levels.append(Level(price=_sig(price), kind=kind, label=label,
                                role="support" if price <= c else "resistance",
                                distance_pct=round(d / c * 100, 2), distance_atr=round(d / atr, 2), index=idx))
        levels.sort(key=lambda lv: (abs(lv.distance_atr), lv.kind))
        return levels


def snapshot_dict(s: Snapshot) -> dict:
    """给接口和记录用的特征摘要（数值，不含给人看的长句子）。"""
    return {
        "date": s.date, "close": s.close, "atr": round(s.atr, 6),
        "bar": {"body_ratio": s.bar.body_ratio, "close_pos": s.bar.close_pos, "direction": s.bar.direction,
                "quality": s.bar.quality, "bias": s.bar.bias, "pattern": s.bar.pattern},
        "swing_highs": [{"index": i, "price": p} for i, p in s.swing_highs],
        "swing_lows": [{"index": i, "price": p} for i, p in s.swing_lows],
        "range": {"high": s.range_high, "low": s.range_low, "position": s.range_pos},
        "vol_ratio": s.vol_ratio, "vola_ratio": s.vola_ratio,
        "mas": {str(k): round(v, 6) for k, v in s.mas.items()},
        "agreement": [{"id": name, "ok": ok} for name, ok in s.agreement],
        "new_high": s.new_high, "new_low": s.new_low,
    }
