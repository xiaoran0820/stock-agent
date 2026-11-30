"""从"未复权价 + 数据源前复权价"推导涨跌幅复权因子。

为什么不直接用数据源的前复权价：腾讯、东方财富等的前复权是"加减法"口径
（历史价直接减去之后的累计分红）。对分红多的股票，越早的价格被压得越低，
日涨跌幅被放大，甚至出现负价（茅台 2015 年的前复权价是负数），拿来回测会严重失真。

做法：两次除权除息之间，数据源复权价 q 与未复权价 r 是同一条直线 q = a·r + b。
把整段历史切成若干"直线段"，段与段的交界就是除权除息日；由相邻两段的 (a, b)
算出该日的除权参考价，再得到乘法因子 g = 参考价 / 前收盘价。因子连乘后，
复权价 = 未复权价 × 因子，日收益率与交易所公布的涨跌幅一致（含分红再投资）。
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
        """[lo, hi] 这些天能否用同一条直线解释（误差在舍入容差内）。"""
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

    # 贪心二分不保证每一刀都切在真正的除权日上：把其实同属一条直线的相邻段并回去
    merged = [out[0]]
    for seg in out[1:]:
        ok, a, b = check(merged[-1][0], seg[1])
        if ok:
            merged[-1] = (merged[-1][0], seg[1], a, b)
        else:
            merged.append(seg)
    return merged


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
