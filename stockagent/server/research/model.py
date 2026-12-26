"""模型：把几个因子合成一个打分。岭回归、逻辑回归都是 numpy 自己写的，滚动或扩张窗口地反复训练。

口径
- 特征：每个因子公式先在当天的截面上排名，换成 -0.5~0.5（`cs_rank − 0.5`）。只在当天的截面里变换，
  不用整段数据的均值、标准差（那样会用到以后的数据）。当天有一个特征没有值的股票不进训练、也不打分。
- 目标：岭回归拟合之后 horizon 天收益在当天截面里的排名（-0.5~0.5）；逻辑回归预测它是不是排在当天的前一半
  （正好在中间的不算）。收益口径和因子评估一样（`factor.forward_returns`）。
- 只用以前的数据：第 t 天收盘后训练，只用标签那时已经知道的样本。样本日 s 的收益（次日开盘成交）要到
  s+1+horizon 天才知道，所以只用 s ≤ t − horizon − 1；按收盘成交时其实早一天就知道，这里同样空出这一天，口径统一。
  这次训练出的权重从第 t 天起打分，用到下一次训练为止，所以整条打分都是样本外的（滚动向前）。
- 窗口：rolling 只用最近 train_days 个样本日；expanding 用从头到现在的全部样本日（攒够 train_days 个才开始）。
  每 retrain_every 个交易日重新训练一次。
- 正则：岭回归最小化 (1/2n)Σ(y − b − x·w)² + (λ/2)|w|²，逻辑回归最小化 (1/n)Σ 对数损失 + (λ/2)|w|²，截距不罚。

测试里把某天以后的数据改掉，那天及以前的打分必须一模一样（`tests/test_research_model.py`）。
"""

from __future__ import annotations

import math

import numpy as np

from . import factor as factor_mod
from . import formula as formula_mod
from .common import ResearchError, day_str, num, only_members
from .formula import MIN_NAMES, cs_rank

KINDS = ("ridge", "logistic")
WINDOWS = ("rolling", "expanding")
MAX_FEATURES = 10
MAX_ITER = 100                 # 逻辑回归牛顿法最多几步
MAX_ROWS = 600_000             # 逻辑回归一次训练最多用几行（多了隔几天取一天）
MAX_CELLS = 20_000_000         # 日期 × 股票 × 特征的上限（内存：特征表一份约 160 MB）
CHUNK = 256                    # 岭回归按这么多天一段累加，省内存

KIND_NAMES = {"ridge": "岭回归（拟合收益排名）", "logistic": "逻辑回归（是否排在前一半）",
              "mlp": "多层感知机（深度学习模板，只在 Colab 上跑）"}        # mlp 的训练在 deep.py


# ---------------------------------------------------------------- 特征和目标 ----

def packing(panel) -> np.ndarray | None:
    """有名单的面板（按当时的成分股）：进过名单的股票都占一列，可每天真正参加的只有当天名单里的那些。
    训练前把每天的成分股挤到前面：返回 (日期, K) 的列号表，K 是一天里名单最多有几只，空位是 −1。别的面板返回 None。
    训练是把各天的格子放在一起算的，同一天里谁排第几列不影响结果；打分算完再按这张表放回原来的列（`unpack`）。"""
    member = getattr(panel, "member", None)
    if member is None:
        return None
    k = int(member.sum(axis=1).max(initial=0))
    order = np.argsort(~member, axis=1, kind="stable")[:, :k]       # 当天在名单里的排前面，原来的先后不变
    return np.where(np.take_along_axis(member, order, axis=1), order, -1)


def pack(table: np.ndarray, cols: np.ndarray | None) -> np.ndarray:
    """日期 × 股票的表按 `packing` 的列号表挤紧（没有列号表就原样返回）。"""
    if cols is None:
        return table
    return np.where(cols >= 0, np.take_along_axis(table, np.maximum(cols, 0), axis=1), np.nan)


def unpack(packed: np.ndarray, cols: np.ndarray | None, n: int) -> np.ndarray:
    """挤紧的表放回原来的列，别的格子是 NaN。"""
    if cols is None:
        return packed
    out = np.full((len(packed), n), np.nan)
    r, k = np.nonzero(cols >= 0)
    out[r, cols[r, k]] = packed[r, k]
    return out


def width(panel) -> int:
    """训练时一天占几列：有名单的面板是一天里名单最多有几只，别的是股票数。"""
    member = getattr(panel, "member", None)
    return panel.close.shape[1] if member is None else int(member.sum(axis=1).max(initial=0))


def features(panel, formulas: list[str], params: dict | None = None, cols: np.ndarray | None = None) -> np.ndarray:
    """日期 × 股票 × 特征：每个公式按天排名后减 0.5。cols 是 `packing` 的列号表：给了就按它挤紧了存。"""
    t, n = panel.close.shape
    if cols is not None:
        n = cols.shape[1]
    if t * n * len(formulas) > MAX_CELLS:
        raise ResearchError("数据太多：少用几个特征，或者换小一点的股票池")
    out = np.full((t, n, len(formulas)), np.nan)
    for j, f in enumerate(formulas):
        out[:, :, j] = pack(cs_rank(formula_mod.evaluate(panel, f, params)) - 0.5, cols)
        if not np.isfinite(out[:, :, j]).any():
            raise ResearchError(f"第 {j + 1} 个特征（{f}）一个值也没算出来：窗口太长，或者它在所有股票上都一样")
    return out


def targets(panel, horizon: int, execution: str, kind: str) -> np.ndarray:
    """训练的目标（日期 × 股票）：之后 horizon 天收益的截面排名减 0.5；逻辑回归换成 1（前一半）/ 0（后一半）。"""
    r = cs_rank(only_members(panel, factor_mod.forward_returns(panel, horizon, execution))) - 0.5
    if kind == "logistic":
        with np.errstate(invalid="ignore"):
            r = np.where(r > 0, 1.0, np.where(r < 0, 0.0, np.nan))
    return r


# ---------------------------------------------------------------- 两种回归 ----

def _penalty(k: int, l2: float) -> np.ndarray:
    pen = np.full(k + 1, float(l2))
    pen[0] = 0.0                                    # 截距不罚
    return pen


def ridge_from_moments(xx: np.ndarray, xy: np.ndarray, n: int, l2: float) -> np.ndarray:
    """由 Σx̃x̃ᵀ、Σx̃y（x̃ 带一列 1）解岭回归，返回 [截距, w1, …]。"""
    a = xx / n + np.diag(_penalty(len(xx) - 1, l2))
    b = xy / n
    try:
        return np.linalg.solve(a, b)
    except np.linalg.LinAlgError:                    # 不加正则、特征又完全共线时
        return np.linalg.lstsq(a, b, rcond=None)[0]


def fit_ridge(x: np.ndarray, y: np.ndarray, l2: float) -> np.ndarray:
    xa = np.column_stack([np.ones(len(x)), x])
    return ridge_from_moments(xa.T @ xa, xa.T @ y, len(x), l2)


def _logloss(xa: np.ndarray, y: np.ndarray, beta: np.ndarray, pen: np.ndarray) -> float:
    z = xa @ beta
    return float(np.mean(np.logaddexp(0.0, z) - y * z) + 0.5 * np.sum(pen * beta * beta))


def fit_logistic(x: np.ndarray, y: np.ndarray, l2: float, start: np.ndarray | None = None) -> tuple[np.ndarray, bool]:
    """牛顿法（步长减半保证损失下降），返回 ([截距, w1, …], 是否收敛)。start 是上一次的结果，接着算快。"""
    n, k = x.shape
    xa = np.column_stack([np.ones(n), x])
    pen = _penalty(k, l2)
    beta = np.zeros(k + 1) if start is None else np.array(start, dtype=float)
    cur = _logloss(xa, y, beta, pen)
    for _ in range(MAX_ITER):
        z = np.clip(xa @ beta, -35.0, 35.0)
        p = 1.0 / (1.0 + np.exp(-z))
        grad = xa.T @ (p - y) / n + pen * beta
        if np.max(np.abs(grad)) < 1e-10:
            return beta, True
        hess = (xa * (p * (1 - p))[:, None]).T @ xa / n + np.diag(pen) + 1e-12 * np.eye(k + 1)
        try:
            step = np.linalg.solve(hess, grad)
        except np.linalg.LinAlgError:
            step = np.linalg.lstsq(hess, grad, rcond=None)[0]
        size = 1.0
        while size > 1e-6:
            nxt = beta - size * step
            val = _logloss(xa, y, nxt, pen)
            if val <= cur - 1e-4 * size * float(grad @ step):
                break
            size /= 2
        else:
            return beta, bool(np.max(np.abs(grad)) < 1e-6)
        beta, cur = nxt, val
        if np.max(np.abs(size * step)) < 1e-10:
            return beta, True
    return beta, False


# ---------------------------------------------------------------- 滚动向前 ----

def walk_forward(x: np.ndarray, y: np.ndarray, *, kind: str = "ridge", window: str = "rolling", train_days: int = 500,
                 retrain_every: int = 20, l2: float = 0.01, lag: int = 6, rank_target: np.ndarray | None = None,
                 dates=None, job=None) -> dict:
    """x: 日期 × 股票 × 特征，y: 日期 × 股票（目标）。第 t 天训练只用第 t−lag 天及以前的样本。

    返回 {"score": 日期 × 股票的打分, "first": 第一天有打分的位置, "refits": 每次训练的记录, "notes": [...]}。
    rank_target 给了的话（收益排名），每次训练顺带算训练期内的 IC，和样本外的比。
    """
    if kind not in KINDS:
        raise ResearchError("模型只能是 " + " / ".join(KINDS))
    if window not in WINDOWS:
        raise ResearchError("窗口只能是 " + " / ".join(WINDOWS))
    t_len, n_sym, k = x.shape
    usable = np.isfinite(x).all(axis=2)
    ok = usable & np.isfinite(y)
    per_day = ok.sum(axis=1)
    started = np.flatnonzero(per_day >= MIN_NAMES)
    score = np.full((t_len, n_sym), np.nan)
    notes: list[str] = []
    if not len(started):
        raise ResearchError("没有能训练的样本：特征或收益都算不出来（数据太短，或者公式要的窗口太长）")
    d0 = int(started[0])
    first_fit = d0 + lag + train_days - 1
    if first_fit >= t_len:
        raise ResearchError(f"数据不够训练：要先攒 {train_days} 个样本日（再加 {lag} 天等收益揭晓），"
                            f"从 {day_str(dates[d0]) if dates is not None else d0} 起只有 {t_len - d0} 天")
    fits = list(range(first_fit, t_len, retrain_every))
    min_rows = max(50, 10 * (k + 1))

    if kind == "ridge":                                  # 每天的 Σx̃x̃ᵀ、Σx̃y（x̃ 带一列 1），累加以后任何窗口都是两次相减
        mom_xx = np.zeros((t_len + 1, k + 1, k + 1))
        mom_xy = np.zeros((t_len + 1, k + 1))
        for a in range(0, t_len, CHUNK):
            b = min(t_len, a + CHUNK)
            okc = ok[a:b]
            xa = np.concatenate([okc[:, :, None].astype(float), np.where(okc[:, :, None], x[a:b], 0.0)], axis=2)
            mom_xx[a + 1:b + 1] = np.matmul(xa.transpose(0, 2, 1), xa)
            mom_xy[a + 1:b + 1] = np.einsum("tni,tn->ti", xa, np.where(okc, y[a:b], 0.0))
        np.cumsum(mom_xx, axis=0, out=mom_xx)
        np.cumsum(mom_xy, axis=0, out=mom_xy)

    refits = []
    beta = None
    thinned = False
    for m, t in enumerate(fits):
        if job is not None:
            job.check()
            job.progress(m, len(fits), "训练", f"第 {m + 1} / {len(fits)} 次训练")
        end = t - lag
        s0 = d0 if window == "expanding" else max(d0, end - train_days + 1)
        rows = int(per_day[s0:end + 1].sum())
        converged = True
        if rows < min_rows:
            new = None
        elif kind == "ridge":
            new = ridge_from_moments(mom_xx[end + 1] - mom_xx[s0], mom_xy[end + 1] - mom_xy[s0], rows, l2)
        else:
            step = max(1, math.ceil(rows / MAX_ROWS))
            thinned = thinned or step > 1
            sl = slice(s0, end + 1, step)                    # 切片是视图，只复制选中的行
            new, converged = fit_logistic(x[sl][ok[sl]], y[sl][ok[sl]], l2, beta)
        if new is not None:
            beta = new
        stop = fits[m + 1] if m + 1 < len(fits) else t_len
        if beta is not None:
            score[t:stop] = np.where(usable[t:stop], beta[0] + x[t:stop] @ beta[1:], np.nan)
        rec = {"index": t, "date": day_str(dates[t]) if dates is not None else t, "rows": rows,
               "from": day_str(dates[s0]) if dates is not None else s0, "to": day_str(dates[end]) if dates is not None else end,
               "intercept": num(beta[0], 6) if beta is not None else None,
               "weights": [num(v, 6) for v in beta[1:]] if beta is not None else None,
               "converged": converged, "trained": new is not None, "train_ic": None}
        if rank_target is not None and beta is not None and new is not None:
            i0 = max(s0, end - train_days + 1)
            fitted = np.where(usable[i0:end + 1], beta[0] + x[i0:end + 1] @ beta[1:], np.nan)
            ic = factor_mod.rank_ic(fitted, rank_target[i0:end + 1])
            rec["train_ic"] = num(np.nanmean(ic)) if np.isfinite(ic).any() else None
        refits.append(rec)
    if job is not None:
        job.progress(len(fits), len(fits), "训练", "训练完了")
    if thinned:
        notes.append(f"逻辑回归一次训练的样本超过 {MAX_ROWS:,} 行时隔几天取一天。")
    if any(not r["converged"] for r in refits):
        notes.append("有几次逻辑回归没有收敛（多半是正则太小、特征几乎完全分开了两类），用的是最后一步的结果。")
    skipped = sum(1 for r in refits if not r["trained"])
    if skipped:
        notes.append(f"有 {skipped} 次训练样本不到 {min_rows} 行，沿用了上一次的权重。")
    return {"score": score, "first": first_fit, "refits": refits, "notes": notes}


# ---------------------------------------------------------------- 组装 ----

def run(panel, spec: dict, job=None) -> dict:
    """按规格在面板上训练、打分。返回 walk_forward 的结果，再加上 "lag"。"""
    if panel.close.shape[1] < MIN_NAMES:
        raise ResearchError(f"股票池里至少要有 {MIN_NAMES} 只股票")
    if job is not None:
        job.progress(stage="算特征", message=f"在算 {len(spec['features'])} 个特征")
    cols = packing(panel)
    x = features(panel, spec["features"], spec["params"], cols)
    rank = pack(targets(panel, spec["horizon"], spec["execution"], "ridge"), cols)
    y = rank if spec["model"] == "ridge" else pack(targets(panel, spec["horizon"], spec["execution"], "logistic"), cols)
    lag = spec["horizon"] + 1
    out = walk_forward(x, y, kind=spec["model"], window=spec["window"], train_days=spec["train_days"],
                       retrain_every=spec["retrain_every"], l2=spec["l2"], lag=lag, rank_target=rank,
                       dates=panel.dates, job=job)
    out["score"] = unpack(out["score"], cols, panel.close.shape[1])
    out["lag"] = lag
    return out


def describe(spec: dict, fit: dict, oos_ic: float | None) -> dict:
    """模型部分的结果：每次训练的权重、训练期内和样本外的 IC。"""
    trained = [r for r in fit["refits"] if r["train_ic"] is not None]
    train_ic = float(np.mean([r["train_ic"] for r in trained])) if trained else None
    window = (f"最近 {spec['train_days']} 个样本日" if spec["window"] == "rolling"
              else f"从头开始的全部样本日（攒够 {spec['train_days']} 个才开始）")
    return {
        "kind": spec["model"], "kind_name": KIND_NAMES[spec["model"]], "features": spec["features"],
        "refits": fit["refits"], "train_ic": num(train_ic), "oos_ic": num(oos_ic),
        "ic_drop": num(train_ic - oos_ic) if train_ic is not None and oos_ic is not None else None,
        "explain": [
            f"每 {spec['retrain_every']} 个交易日训练一次，每次用{window}；第 t 天训练只用第 t−{fit['lag']} 天及以前的样本"
            f"（那些样本之后 {spec['horizon']} 天的收益到第 t 天已经揭晓）。",
            "特征和目标都只在当天的截面里排名，不用整段数据的统计量；所以每一天的打分都只用到那天及以前的数据，"
            "下面的 IC、分层都是样本外的。",
            "训练期内的 IC 是拿训练用的样本算的（每次训练最近 train_days 个样本日），一般比样本外高，差多少说明学到了多少噪声。",
        ],
    }
