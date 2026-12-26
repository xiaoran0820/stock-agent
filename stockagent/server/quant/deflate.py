"""折算夏普（Bailey & López de Prado 的 Deflated Sharpe）：回测页用，和研究页稳健性检查的第 8 项同一个算法。

研究页的那份在 server/research/robust.py（归研究模块）；回测页的核心代码不 import 研究模块，所以这里照抄了那几个函数，
写法和数都一样，tests/test_backtest_records.py 拿同样的输入核对两边一致。iPhone 版在 Swift 里另写一份（Deflate.swift），
用 ios/fixtures.py 的对照素材核对。

- moments：每期夏普（均值 / 样本标准差）、偏度、峰度（不减 3）；
- probabilistic_sharpe：真实的每期夏普大于 benchmark 的概率（2012）；
- expected_max_sharpe：试 tries 次、各次每期夏普的方差是 variance 时，碰巧最好的那次的期望（2014）；
- deflated_sharpe：把 benchmark 换成上面那个期望（只试过 1 次时就是 0）；
- tries_variance：各组的（年化）夏普换成每期的，算样本方差；少于两组时没有，用 1/天数。
"""

from __future__ import annotations

import math
from statistics import NormalDist

import numpy as np

EULER = 0.5772156649015329
_N = NormalDist()


def moments(r) -> dict:
    """每期夏普（均值 / 样本标准差）、偏度、峰度（不减 3）：三阶、四阶中心矩（除以 n）除以样本标准差的三次、四次方。"""
    r = np.asarray(r, dtype=float)
    r = r[np.isfinite(r)]
    if len(r) < 3 or r.std(ddof=1) == 0:
        return {"observations": len(r), "per_period": None, "skew": None, "kurtosis": None}
    sd = r.std(ddof=1)
    c = r - r.mean()
    return {"observations": len(r), "per_period": float(r.mean() / sd), "skew": float((c ** 3).mean() / sd ** 3),
            "kurtosis": float((c ** 4).mean() / sd ** 4)}


def probabilistic_sharpe(per_period, n, skew, kurt, benchmark: float = 0.0) -> float | None:
    if per_period is None or skew is None or kurt is None or n is None or n < 3:
        return None
    var = 1 - skew * per_period + (kurt - 1) / 4 * per_period ** 2
    if var <= 0:
        return None
    return _N.cdf((per_period - benchmark) * math.sqrt(n - 1) / math.sqrt(var))


def expected_max_sharpe(tries: int, variance: float) -> float:
    return math.sqrt(variance) * ((1 - EULER) * _N.inv_cdf(1 - 1 / tries) + EULER * _N.inv_cdf(1 - 1 / (tries * math.e)))


def deflated_sharpe(per_period, n, skew, kurt, tries: int, variance: float | None = None) -> dict:
    """{"probability", "expected_max"}。variance 是各组每期夏普的方差；没有时用一次估计自己的方差 1/n。"""
    tries = max(int(tries or 1), 1)
    if per_period is None or n is None or n < 3:
        return {"probability": None, "expected_max": None}
    if tries == 1:
        return {"probability": probabilistic_sharpe(per_period, n, skew, kurt), "expected_max": 0.0}
    bar = expected_max_sharpe(tries, variance if variance else 1 / n)
    return {"probability": probabilistic_sharpe(per_period, n, skew, kurt, bar), "expected_max": bar}


def tries_variance(sharpes: list[float], ppy: int) -> float | None:
    each = [s / math.sqrt(ppy) for s in sharpes if s is not None and math.isfinite(s)]
    return float(np.var(each, ddof=1)) if len(each) >= 2 else None
