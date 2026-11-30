"""从"未复权价 + 数据源前复权价"推导涨跌幅复权因子。

为什么不直接用数据源的前复权价：腾讯、东方财富等的前复权是"加减法"口径
（历史价直接减去之后的累计分红）。对分红多的股票，越早的价格被压得越低，
日涨跌幅被放大，甚至出现负价（茅台 2015 年的前复权价是负数），拿来回测会严重失真。

做法：两次除权除息之间，数据源复权价 q 与未复权价 r 是同一条直线 q = a·r + b。
把整段历史切成若干"直线段"，段与段的交界就是除权除息日；由相邻两段的 (a, b)
算出该日的除权参考价，再得到乘法因子 g = 参考价 / 前收盘价。因子连乘后，
复权价 = 未复权价 × 因子，日收益率与交易所公布的涨跌幅一致（含分红再投资）。

数据源复权价里有坏点：腾讯的前复权价偶尔有几天的个别价位算错（2009 年 5~6 月、2011 年 12 月中旬
尤其多，差 0.01~0.2 元）。逐段要求"所有点都在直线上"时，这些天会被切成单独的小段，每段只有 4 个点，
拟合出的直线很离谱，凭空多出成对的"除权"（单日可达 2%，前后还不一定抵消）。真正的除权会让之前的
每一天整体换一条直线（4 个价位都偏），坏点只是个别价位，所以合并相邻段时放宽到"每天至少 MIN_GOOD 个
价位在线上"，直线只用对得上的点拟合；整天都对不上的，前后两段若是同一条直线，就把中间这几天当坏点跳过。
和新浪的除权日对照（20 只 A 股）：推出的除权从 876 次降到 398 次，多出来的只剩停牌期间日期记法不同的 8 次。
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np


@dataclass
class AdjustResult:
    factor: np.ndarray                      # 每根 K 线的乘法因子，最新一根为 1
    events: list[dict] = field(default_factory=list)   # [{"index": i, "ratio": g}]，i 为除权日下标
    quality: str = "total_return"           # total_return | vendor | raw
    note: str = ""


def _fit(r: np.ndarray, q: np.ndarray) -> tuple[float | None, float]:
    """最小二乘拟合 q = a·r + b；价格没有波动时 a 不可辨识，返回 (None, 均值差)。"""
    rm, qm = r.mean(), q.mean()
    var = float(((r - rm) ** 2).sum())
    if var < 1e-12 * max(1.0, rm * rm) * len(r):
        return None, float(qm - rm)
    a = float(((r - rm) * (q - qm)).sum() / var)
    return a, float(qm - a * rm)


def _tolerance(r: np.ndarray, decimals: int) -> np.ndarray:
    # 四舍五入误差 + 相对容差；小于万分之二的差异对回测没有意义
    return 1.2 * 10.0 ** (-decimals) + 2e-4 * np.abs(r)


MIN_GOOD = 2        # 一天的开高低收里至少这么多个在直线上，就算这天属于这条直线（坏点日实测都至少有 2 个是对的）
GLITCH_DAYS = 20    # 整天都对不上的坏点：前后两段是同一条直线时，中间最多跳过这么多天


def _robust_line(r: np.ndarray, q: np.ndarray, decimals: int) -> tuple[bool, float | None, float]:
    """r, q 形状 (天, 4)。允许个别价位对不上：每天至少 MIN_GOOD 个价位在直线上；直线只用对得上的点拟合。"""
    rf, qf = r.ravel(), q.ravel()
    tol = _tolerance(rf, decimals)
    a, b = _fit(rf, qf)
    good = np.abs(qf - ((a if a is not None else 1.0) * rf + b)) <= tol
    if good.all() or len(r) < 2:
        return bool(good.all()), a, b
    # 坏点会把最小二乘拉偏，初值用不怕坏点的估计：抽样两两连线斜率的中位数，截距取中位数
    rs, qs = rf[::max(1, len(rf) // 120)], qf[::max(1, len(rf) // 120)]
    i, j = np.triu_indices(len(rs), 1)
    dr = rs[j] - rs[i]
    use = np.abs(dr) > 1e-9
    a0 = float(np.median((qs[j] - qs[i])[use] / dr[use])) if use.sum() >= 3 else None
    b = float(np.median(qf - (a0 if a0 is not None else 1.0) * rf))
    a = a0
    good = np.abs(qf - ((a if a is not None else 1.0) * rf + b)) <= tol
    for _ in range(3):
        if good.sum() < 2:
            break
        a, b = _fit(rf[good], qf[good])
        if a is None:
            a = a0
        new = np.abs(qf - ((a if a is not None else 1.0) * rf + b)) <= tol
        if (new == good).all():
            break
        good = new
    return bool(good.reshape(-1, 4).sum(axis=1).min() >= MIN_GOOD), a, b


def _segments(raw: np.ndarray, ven: np.ndarray, decimals: int) -> list[tuple[int, int, float | None, float]]:
    """递归切分：返回按时间升序的 (起, 止, a, b)，起止为含端点的 K 线下标。"""
    n = len(raw)
    # 以"天"为单位的前缀和，每天 4 个点（开高低收）
    sr = np.concatenate([[0.0], np.cumsum(raw.sum(axis=1))])
    sq = np.concatenate([[0.0], np.cumsum(ven.sum(axis=1))])
    srr = np.concatenate([[0.0], np.cumsum((raw * raw).sum(axis=1))])
    sqq = np.concatenate([[0.0], np.cumsum((ven * ven).sum(axis=1))])
    srq = np.concatenate([[0.0], np.cumsum((raw * ven).sum(axis=1))])

    def sse(lo: np.ndarray | int, hi: np.ndarray | int) -> np.ndarray:
        """区间 [lo, hi)（按天）的直线拟合残差平方和，向量化。"""
        cnt = (np.asarray(hi) - np.asarray(lo)) * 4.0
        cnt = np.where(cnt <= 0, 1.0, cnt)
        r1, q1 = sr[hi] - sr[lo], sq[hi] - sq[lo]
        crr = (srr[hi] - srr[lo]) - r1 * r1 / cnt
        cqq = (sqq[hi] - sqq[lo]) - q1 * q1 / cnt
        crq = (srq[hi] - srq[lo]) - r1 * q1 / cnt
        with np.errstate(divide="ignore", invalid="ignore"):
            res = cqq - np.where(crr > 1e-9, crq * crq / crr, 0.0)
        return np.maximum(res, 0.0)

    def check(lo: int, hi: int) -> tuple[bool, float | None, float]:
        """[lo, hi] 这些天能否用同一条直线解释（每个点的误差都在舍入容差内）。"""
        r = raw[lo:hi + 1].ravel()
        q = ven[lo:hi + 1].ravel()
        a, b = _fit(r, q)
        pred = (a if a is not None else 1.0) * r + b
        return bool(np.all(np.abs(q - pred) <= _tolerance(r, decimals))), a, b

    out: list[tuple[int, int, float | None, float]] = []
    stack = [(0, n - 1)]
    while stack:
        lo, hi = stack.pop()
        ok, a, b = check(lo, hi)
        if ok or lo == hi:
            out.append((lo, hi, a, b))
            continue
        ks = np.arange(lo + 1, hi + 1)          # 新段从第 k 天开始
        cost = sse(lo, ks) + sse(ks, hi + 1)
        k = int(ks[int(np.argmin(cost))])
        stack.append((lo, k - 1))
        stack.append((k, hi))
    out.sort(key=lambda s: s[0])

    # 贪心二分不保证每一刀都切在真正的除权日上，坏点也会被切成小段：把其实同属一条直线的相邻段并回去。
    # 切分用严格的 check（切出来的段不会跨过真正的除权日），合并时容忍个别价位对不上。
    # 反复合并到不再变化：两三天的小段放在一起时坏点占比太高、拟合不准，先被剩下的小段
    # 等邻居并成长段后再试，就能并进它真正所属的那一边
    merged = list(out)
    changed = True
    while changed:
        changed = False
        i = 0
        while i < len(merged) - 1:
            lo, hi = merged[i][0], merged[i + 1][1]
            ok, a, b = _robust_line(raw[lo:hi + 1], ven[lo:hi + 1], decimals)
            if ok:
                merged[i:i + 2] = [(lo, hi, a, b)]
                changed = True
            else:
                i += 1
    return _skip_glitch_days(merged, raw, ven, decimals)


def _skip_glitch_days(segs: list, raw: np.ndarray, ven: np.ndarray, decimals: int) -> list:
    """整天都对不上的坏点：夹在两段之间、合计不超过 GLITCH_DAYS 天的几小段，如果去掉它们后前后两段能用
    同一条直线解释（真正的除权会让前后两段换线，不可能做到），就并成一段，这几天的复权价不参与拟合。"""
    segs = list(segs)
    skipped = np.zeros(len(raw), dtype=bool)
    i = 1
    while i < len(segs) - 1:
        merged = False
        for j in range(i, len(segs) - 1):
            if segs[j][1] - segs[i][0] + 1 > GLITCH_DAYS:
                break
            left, right = segs[i - 1], segs[j + 1]
            days = np.r_[np.arange(left[0], left[1] + 1), np.arange(right[0], right[1] + 1)]
            days = days[~skipped[days]]
            ok, a, b = _robust_line(raw[days], ven[days], decimals)
            if ok:
                skipped[segs[i][0]:segs[j][1] + 1] = True
                segs[i - 1:j + 2] = [(left[0], right[1], a, b)]
                merged = True
                break
        if not merged:
            i += 1
    return segs


def derive_factors(raw: np.ndarray, vendor: np.ndarray | None, decimals: int = 3) -> AdjustResult:
    """raw / vendor: 形状 (N, 4) 的开高低收；vendor 中缺失的行用 NaN。"""
    n = len(raw)
    factor = np.ones(n)
    if vendor is None or n == 0:
        return AdjustResult(factor, quality="raw", note="数据源没有提供复权价，使用未复权价格")
    vendor = np.asarray(vendor, dtype=float)
    valid = ~np.isnan(vendor).any(axis=1)
    if valid.sum() < max(2, int(0.9 * n)):
        return AdjustResult(factor, quality="raw", note="复权价缺失较多，使用未复权价格")
    idx = np.flatnonzero(valid)
    r, q = raw[idx], vendor[idx]

    segs = _segments(r, q, decimals)
    if len(segs) > max(8, len(idx) // 12):
        # 切得过碎说明数据源复权价不是分段线性的（或精度太低），不强行推导
        if (q > 0).all():
            f = q[:, 3] / r[:, 3]
            factor[idx] = f / f[-1]
            factor = _fill(factor, valid)
            return AdjustResult(factor, quality="vendor", note="复权因子推导不稳定，退回数据源前复权价")
        return AdjustResult(np.ones(n), quality="raw", note="复权因子推导失败，使用未复权价格")

    # 从最新一段往回连乘
    events: list[dict] = []
    seg_factor = np.ones(len(segs))
    a_new, b_new = segs[-1][2], segs[-1][3]
    if a_new is None:
        a_new, b_new = 1.0, float(q[segs[-1][0]:].mean() - r[segs[-1][0]:].mean())
    for i in range(len(segs) - 2, -1, -1):
        lo, hi, a_old, b_old = segs[i]
        if a_old is None:  # 没有价格波动的小段：假定只有现金分红（斜率不变）
            a_old = a_new
            b_old = float(q[lo:hi + 1].mean() - a_old * r[lo:hi + 1].mean())
        p = float(r[hi, 3])                       # 除权日前一交易日的未复权收盘价
        g = (a_old * p + b_old - b_new) / (a_new * p) if a_new and p else 1.0
        if not np.isfinite(g) or g <= 1e-4 or g > 1e4:
            return AdjustResult(np.ones(n), quality="raw",
                                note="复权因子出现异常值，使用未复权价格")
        if abs(g - 1.0) < 1e-6:
            g = 1.0
        seg_factor[i] = seg_factor[i + 1] * g
        if g != 1.0:
            events.append({"index": int(idx[segs[i + 1][0]]), "ratio": float(g)})
        a_new, b_new = a_old, b_old
    for i, (lo, hi, _, _) in enumerate(segs):
        factor[idx[lo]:idx[hi] + 1] = seg_factor[i]
    factor = _fill(factor, valid)
    events.sort(key=lambda e: e["index"])
    return AdjustResult(factor, events=events, quality="total_return")


def _fill(factor: np.ndarray, valid: np.ndarray) -> np.ndarray:
    """复权价缺失的日子沿用下一个有效交易日的因子。"""
    if valid.all():
        return factor
    out = factor.copy()
    nxt = None
    for i in range(len(out) - 1, -1, -1):
        if valid[i]:
            nxt = out[i]
        elif nxt is not None:
            out[i] = nxt
    return out
