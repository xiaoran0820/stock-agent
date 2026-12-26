"""资产配置：给一组股票分权重。五种办法：等权、波动率倒数、风险平价、最小方差、带约束的均值方差。

口径
- 收益：每只股票自己交易日上的日收益（复权收盘价）。回看窗口里有行情的日子不到 90% 的股票这一次不参加；
  参加的股票停牌那几天的收益当 0（停牌期间价格不动，复牌那天的涨跌算在复牌那天）。
- 协方差：样本协方差按 Ledoit–Wolf（2004）往"平均方差 × 单位阵"收缩（股票多、天数少的时候样本协方差是奇异的）；
  也可以不收缩。
- 都只做多、权重加起来是 1；单只上限 max_weight（上限 × 只数不到 1 时放宽到 1/只数，结果里写明）。
  等权、波动率倒数、风险平价先按各自的办法算，超过上限的部分按比例分给没到上限的（风险平价截过以后各只的
  风险贡献就不再相等）。最小方差、均值方差在约束里直接解（加速投影梯度法）。
- 均值方差最大化 μᵀw − (γ/2)·wᵀΣw，μ 是回看窗口里的平均日收益（γ 不受用日收益还是年化收益的影响）。
  过去的平均收益误差很大，结果对它很敏感，这是这个办法出名的毛病。
- 历史模拟：每 rebalance 个交易日按当天收盘以前的数据重新分一次，第二天起按日收益漂移；不算成本、不按 A 股规矩撮合
  （那些在组合回测里算），只用来比几种分法本身的波动、回撤和换手。
- 有名单的池（按当时的成分股）：每次调整只在当天名单里的股票之间分，调出名单的下一次调整就不拿了。
"""

from __future__ import annotations

import math

import numpy as np

from . import factor as factor_mod
from .common import CONCLUSION, DISCLAIMER, ResearchError, day_str, num, nums
from .formula import ts_apply

METHODS = {
    "equal": {"name": "等权", "explain": "每只一样多。"},
    "inverse_vol": {"name": "波动率倒数", "explain": "权重和自己的波动率成反比，波动大的少拿；不看股票之间的相关性。"},
    "risk_parity": {"name": "风险平价", "explain": "让每只对组合波动的贡献一样大（考虑相关性）。"},
    "min_variance": {"name": "最小方差", "explain": "在只做多、单只上限的约束下，让组合的波动最小。"},
    "mean_variance": {"name": "均值方差（带约束）",
                      "explain": "在同样的约束下，最大化 期望收益 − γ/2 × 方差；期望收益用回看窗口里的平均收益，"
                                 "误差很大，不设上限时常常压在过去涨得最好的一两只上。"},
}
SHRINK = ("ledoit_wolf", "none")
MIN_COVERAGE = 0.9               # 回看窗口里至少这么多天有行情才参加
MAX_ASSETS = 100
MAX_ITER = 5000


# ---------------------------------------------------------------- 协方差 ----

def sample_cov(x: np.ndarray) -> np.ndarray:
    """x: 天 × 股票（已经没有空值）。除以天数（不是天数 − 1），和 Ledoit–Wolf 的口径一致。"""
    d = x - x.mean(axis=0)
    return d.T @ d / len(x)


def ledoit_wolf(x: np.ndarray) -> tuple[np.ndarray, float]:
    """Ledoit & Wolf (2004) 往 m·I 收缩（m 是平均方差），返回 (协方差, 收缩比例)。
    范数用 ‖A‖² = tr(AAᵀ)/p：d² = ‖S − mI‖²，b̄² = Σₖ‖xₖxₖᵀ − S‖² / n²，b² = min(b̄², d²)，比例 = b²/d²。"""
    n, p = x.shape
    d = x - x.mean(axis=0)
    s = d.T @ d / n
    m = float(np.trace(s)) / p
    d2 = float(np.sum((s - m * np.eye(p)) ** 2)) / p
    if d2 <= 0:
        return s, 0.0
    # Σₖ‖xₖxₖᵀ − S‖² = Σₖ‖xₖ‖⁴ − n‖S‖²（展开以后交叉项是 −2n‖S‖²，再加 n‖S‖²）
    b2_bar = (float(np.sum(np.sum(d * d, axis=1) ** 2)) - n * float(np.sum(s * s))) / p / n ** 2
    b2 = min(b2_bar, d2)
    rho = b2 / d2
    return rho * m * np.eye(p) + (1 - rho) * s, rho


# ---------------------------------------------------------------- 权重 ----

def cap_weights(w: np.ndarray, cap: float) -> np.ndarray:
    """超过上限的截到上限，多出来的按比例分给还没到上限的，直到都不超。"""
    w = np.asarray(w, dtype=float) / float(np.sum(w))
    for _ in range(len(w)):
        over = w > cap + 1e-12
        if not over.any():
            break
        excess = float(np.sum(w[over] - cap))
        w[over] = cap
        free = w < cap - 1e-12
        if not free.any():
            break
        w[free] += excess * w[free] / w[free].sum()
    return w


def project_capped_simplex(v: np.ndarray, cap: float) -> np.ndarray:
    """投影到 {w : Σw = 1, 0 ≤ w ≤ cap}：找 τ 让 Σ clip(v − τ, 0, cap) = 1（二分）。要求 cap × 只数 ≥ 1。"""
    lo, hi = float(v.min()) - cap, float(v.max())
    for _ in range(200):
        tau = (lo + hi) / 2
        if np.clip(v - tau, 0.0, cap).sum() > 1:
            lo = tau
        else:
            hi = tau
        if hi - lo < 1e-15:
            break
    w = np.clip(v - (lo + hi) / 2, 0.0, cap)
    return w / w.sum()


def _quadratic(cov: np.ndarray, lin: np.ndarray, scale: float, cap: float, start: np.ndarray | None = None) -> np.ndarray:
    """min (scale/2)·wᵀΣw − linᵀw，约束同上。加速投影梯度（FISTA，动量走偏就重来），步长 1/(scale × Σ 的最大特征值)。
    start 是上一次的权重（历史模拟里每次只差一点，从那儿接着算快得多）。"""
    n = len(cov)
    big = float(np.linalg.eigvalsh(cov)[-1]) * scale
    if big <= 0:
        return np.full(n, 1.0 / n)
    step = 1.0 / big
    w = project_capped_simplex(np.full(n, 1.0 / n) if start is None or start.sum() <= 0 else start, cap)
    y, t = w.copy(), 1.0
    for _ in range(MAX_ITER):
        nxt = project_capped_simplex(y - step * (scale * (cov @ y) - lin), cap)
        if np.max(np.abs(nxt - w)) < 1e-10:
            return nxt
        if float((y - nxt) @ (nxt - w)) > 0:            # O'Donoghue & Candès 的梯度重启
            y, t = nxt.copy(), 1.0
        else:
            t_next = (1 + math.sqrt(1 + 4 * t * t)) / 2
            y = nxt + (t - 1) / t_next * (nxt - w)
            t = t_next
        w = nxt
    return w


def risk_parity(cov: np.ndarray) -> np.ndarray:
    """每只的风险贡献 wᵢ(Σw)ᵢ 一样大。Spinu (2013)：min ½yᵀΣy − Σlog yᵢ 的解归一化就是；带阻尼的牛顿法。"""
    n = len(cov)
    vol = np.sqrt(np.diag(cov))
    y = (1 / vol) / math.sqrt(float((1 / vol) @ cov @ (1 / vol)) / n)
    for _ in range(200):
        g = cov @ y - 1 / y
        h = cov + np.diag(1 / y ** 2)
        d = np.linalg.solve(h, g)
        lam = math.sqrt(max(float(g @ d), 0.0))
        y = y - d / (1 + lam) if lam > 0.25 else y - d
        if lam < 1e-12:
            break
    return y / y.sum()


def weights(method: str, cov: np.ndarray, mu: np.ndarray | None = None, cap: float = 1.0,
            gamma: float = 5.0, start: np.ndarray | None = None) -> np.ndarray:
    n = len(cov)
    cap = max(cap, 1.0 / n)
    if method == "equal":
        return np.full(n, 1.0 / n)
    if method == "inverse_vol":
        return cap_weights(1 / np.sqrt(np.diag(cov)), cap)
    if method == "risk_parity":
        return cap_weights(risk_parity(cov), cap)
    if method == "min_variance":
        return _quadratic(cov, np.zeros(n), 1.0, cap, start)
    if method == "mean_variance":
        if mu is None:
            raise ResearchError("均值方差要有期望收益")
        return _quadratic(cov, np.asarray(mu, dtype=float), gamma, cap, start)
    raise ResearchError("配置办法只能是 " + " / ".join(METHODS))


def risk_shares(w: np.ndarray, cov: np.ndarray) -> np.ndarray:
    """每只对组合方差的贡献占比（加起来是 1）。"""
    total = float(w @ cov @ w)
    return w * (cov @ w) / total if total > 0 else np.full(len(w), np.nan)


# ---------------------------------------------------------------- 历史模拟 ----

def daily_returns(panel) -> np.ndarray:
    """每只股票自己交易日上的日收益（停牌、没上市的那天是 NaN）。"""
    return ts_apply(panel.valid, lambda c: c / c.shift(1) - 1, panel.close)


def estimate(window: np.ndarray, shrink: str) -> tuple[np.ndarray, np.ndarray, np.ndarray, float]:
    """回看窗口（天 × 股票，可能有 NaN）→ (参加的列, 协方差, 平均收益, 收缩比例)。"""
    cover = np.isfinite(window).mean(axis=0)
    cols = np.flatnonzero(cover >= MIN_COVERAGE)
    x = np.nan_to_num(window[:, cols])
    if len(cols) < 2:
        return cols, np.zeros((0, 0)), np.zeros(0), 0.0
    if shrink == "ledoit_wolf":
        cov, rho = ledoit_wolf(x)
    else:
        cov, rho = sample_cov(x), 0.0
    # 收益完全不动的股票（长期停牌）方差是 0，放进来会让最小方差全压在它上面：去掉
    keep = np.diag(cov) > 1e-12
    return cols[keep], cov[np.ix_(keep, keep)], x.mean(axis=0)[keep], rho


def _stats(rets: np.ndarray, ppy: int) -> dict:
    r = rets[np.isfinite(rets)]
    if len(r) < 2:
        return {}
    eq = np.cumprod(1 + r)
    years = len(r) / ppy
    sd = float(r.std(ddof=1))
    peak = np.maximum.accumulate(np.concatenate([[1.0], eq]))[1:]
    return {"annual_return": num(eq[-1] ** (1 / years) - 1 if eq[-1] > 0 else -1.0),
            "annual_vol": num(sd * math.sqrt(ppy)),
            "sharpe": num(float(r.mean()) / sd * math.sqrt(ppy) if sd > 0 else None, 2),
            "max_drawdown": num(float(np.min(eq / peak - 1))), "total_return": num(eq[-1] - 1)}


def simulate(panel, spec: dict, job=None) -> dict:
    cols = pick(panel, spec["symbols"])
    names = [panel.symbols[j] for j in cols]
    ret = daily_returns(panel)[:, cols]
    member = getattr(panel, "member", None)
    mem = None if member is None else member[:, cols]
    t_len, n = ret.shape
    lb, every = spec["lookback"], spec["rebalance"]
    start = panel.first_on_or_after(spec["start"]) if spec["start"] else 0
    first = max(lb, start)
    if first >= t_len - 20:
        raise ResearchError(f"数据不够：要先有 {lb} 天回看，之后至少还要 20 天")
    methods = spec["methods"]
    ppy = factor_mod.periods_per_year(panel.market)
    schedule = list(range(first, t_len - 1, every))
    hold = {m: np.zeros(n) for m in methods}
    daily = {m: np.full(t_len, np.nan) for m in methods}
    turnover = {m: [] for m in methods}
    eff_n = {m: [] for m in methods}
    top = {m: [] for m in methods}
    rhos, skipped, narrowed = [], 0, False
    nxt = 0
    for t in range(first, t_len):
        if t > first:                                     # 先按昨天收盘的持仓吃今天的收益
            r = np.nan_to_num(ret[t])
            for m in methods:
                h = hold[m]
                if h.sum() > 0:
                    pr = float(h @ r)
                    daily[m][t] = pr
                    hold[m] = h * (1 + r) / (1 + pr) if 1 + pr > 0 else h
        if nxt < len(schedule) and t == schedule[nxt]:
            nxt += 1
            if job is not None:
                job.check()
                job.progress(nxt, len(schedule), "配置", f"第 {nxt} / {len(schedule)} 次调整")
            use, cov, mu, rho = estimate(_listed(ret[t - lb + 1:t + 1], mem, t), spec["shrink"])
            if len(use) < 2:
                skipped += 1
                continue
            rhos.append(rho)
            narrowed = narrowed or spec["max_weight"] * len(use) < 1
            for m in methods:
                w = np.zeros(n)
                w[use] = weights(m, cov, mu, spec["max_weight"], spec["risk_aversion"], start=hold[m][use])
                turnover[m].append(float(np.abs(w - hold[m]).sum()) / 2)
                eff_n[m].append(1 / float(np.sum(w ** 2)))
                top[m].append(float(w.max()))
                hold[m] = w
    dates = panel.dates[first:]
    out_methods = []
    for m in methods:
        r = daily[m][first + 1:]
        st = _stats(r, ppy)
        trn = np.array(turnover[m][1:]) if len(turnover[m]) > 1 else np.array([])
        st.update({"turnover": num(trn.mean()) if len(trn) else None,
                   "annual_turnover": num(trn.mean() * ppy / every) if len(trn) else None,
                   "effective_n": num(np.mean(eff_n[m]), 1) if eff_n[m] else None,
                   "max_weight": num(np.mean(top[m])) if top[m] else None})
        eq = np.concatenate([[1.0], np.cumprod(1 + np.nan_to_num(r))])
        peak = np.maximum.accumulate(eq)
        out_methods.append({"id": m, "name": METHODS[m]["name"], "explain": METHODS[m]["explain"], "summary": st,
                            "equity": nums(eq), "drawdown": nums(eq / peak - 1)})
    latest = _latest(panel, ret, cols, spec, methods, mem)
    listed = None                                  # 有名单的池：每次调整只分给当天名单里的，说只数时两个数都给
    if mem is not None:
        per_day = mem[first:].sum(axis=1)
        listed = int(np.median(per_day[per_day > 0])) if (per_day > 0).any() else 0
    size = f"{n} 只" if listed is None else f"进过名单的 {n} 只（每次调整只分给当天名单里的，约 {listed} 只）"
    notes = [f"区间 {day_str(dates[0])} ~ {day_str(dates[-1])}，{size}，回看 {lb} 天，每 {every} 个交易日调整一次，"
             f"共 {len(schedule)} 次。按当天收盘价调整，不算成本，也没按 A 股涨跌停、整手的规矩（组合回测里算）。"]
    if spec["shrink"] == "ledoit_wolf" and rhos:
        notes.append(f"协方差按 Ledoit–Wolf 收缩，收缩比例平均 {np.mean(rhos):.2f}（0 是不收缩，1 是只看平均方差）。")
    if narrowed:
        notes.append(f"有时参加的股票太少，单只上限 {spec['max_weight']:.0%} 乘只数不到 1，放宽成 1/只数。")
    if skipped:
        notes.append(f"有 {skipped} 次参加的股票不到 2 只（回看窗口里有行情的日子要到 {MIN_COVERAGE:.0%}），沿用了上一次的权重。")
    notes += list(panel.notes) + [DISCLAIMER, CONCLUSION]
    return {"symbols": names, "names": [panel.names[j] for j in cols], "dates": [day_str(d) for d in dates],
            "methods": out_methods, "latest": latest,
            "settings": dict({k: spec[k] for k in ("lookback", "rebalance", "max_weight", "risk_aversion", "shrink")},
                             start=day_str(dates[0]), end=day_str(dates[-1]), assets=n,
                             **({} if listed is None else {"listed": listed})),
            "notes": notes}


def _listed(window: np.ndarray, mem: np.ndarray | None, t: int) -> np.ndarray:
    """回看窗口里，第 t 天不在名单里的股票整列换成 NaN（这一次不参加）；没有名单的池原样返回。"""
    return window if mem is None else np.where(mem[t], window, np.nan)


def pick(panel, symbols: list[str] | None) -> list[int]:
    if not symbols:
        member = getattr(panel, "member", None)       # 有名单的池：看每天名单里最多几只（列数是进过名单的全部股票）
        size = len(panel.symbols) if member is None else int(member.sum(axis=1).max(initial=0))
        if size > MAX_ASSETS:
            raise ResearchError(f"这个股票池有 {size} 只，配置一次最多 {MAX_ASSETS} 只：挑出要配置的股票")
        return list(range(len(panel.symbols)))
    where = {s: j for j, s in enumerate(panel.symbols)}
    missing = [s for s in symbols if s not in where]
    if missing:
        raise ResearchError("这些股票不在股票池里：" + "、".join(missing[:5]))
    return [where[s] for s in symbols]


def _latest(panel, ret: np.ndarray, cols: list[int], spec: dict, methods: list[str], mem: np.ndarray | None = None) -> dict:
    """用最后一天以前的回看窗口分一次：各只的权重、风险贡献、波动率，组合的预期波动。"""
    t = len(ret) - 1
    use, cov, mu, _ = estimate(_listed(ret[t - spec["lookback"] + 1:t + 1], mem, t), spec["shrink"])
    ppy = factor_mod.periods_per_year(panel.market)
    if len(use) < 2:
        return {"date": day_str(panel.dates[t]), "rows": [], "methods": []}
    vol = np.sqrt(np.diag(cov) * ppy)
    rows = [{"symbol": panel.symbols[cols[j]], "name": panel.names[cols[j]], "vol": num(vol[k]),
             "mean_return": num(mu[k] * ppy)} for k, j in enumerate(use)]
    per = []
    for m in methods:
        w = weights(m, cov, mu, spec["max_weight"], spec["risk_aversion"])
        rs = risk_shares(w, cov)
        for k, row in enumerate(rows):
            row[m] = {"weight": num(w[k]), "risk": num(rs[k])}
        per.append({"id": m, "name": METHODS[m]["name"], "vol": num(math.sqrt(float(w @ cov @ w) * ppy)),
                    "effective_n": num(1 / float(np.sum(w ** 2)), 1)})
    out = {"date": day_str(panel.dates[t]), "rows": rows, "methods": per}
    if len(use) <= 30:
        sd = np.sqrt(np.diag(cov))
        out["correlation"] = [nums(r, 3) for r in cov / np.outer(sd, sd)]
    return out
