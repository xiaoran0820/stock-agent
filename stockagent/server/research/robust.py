"""稳健性检查：一个组合策略的八项检查。及格线事先写死在这里（照 Talyx 的 `STRATEGY_CHECKS`，2026-12-08 读的它的源码），
页面上原样列出；结果只给"过 / 没过 / 没跑"和数值，不给"能用"之类的结论。

1. 留出期夏普：这组参数最近一次在留出期验证（单独的动作，每看一次都登记）的夏普 ≥ 留出期以前夏普的 50%。
2. 滚动验证：效率 ≥ 0.50（检验段夏普的平均 / 挑的时候那组的夏普的平均，检验段没交易的算 0；挑的时候平均夏普不大于 0 算没过）。
3. 邻近参数：扫描里这组周围一圈（含对角）的夏普平均 ≥ 这组的 80%；这组在扫描范围的边上时算没过。
4. 不在边上：这组参数不是扫描范围里最小或最大的那个值（在边上说明更好的可能在范围外面，也可能只是碰巧）。
   没给扫描范围时用以当前值为中心的默认范围，这一项没有意义，算"没跑"。
5. 成本翻倍：所有费率和滑点乘 2 以后的夏普 ≥ 原来的 50%。
6. 打乱交易顺序：把平仓交易的盈亏随机排 1000 次（种子 7），95% 的排法回撤不超过的那条线 ≤ 实际回撤的 2 倍。
   每笔盈亏换成占开仓前一天收盘时资金的比例，按复利累计——这里和 Talyx 不一样：它把金额直接加在起始资金上
   （`native/metrics.py` 的 `shuffled_drawdown`），资金涨了几倍的策略，后来的大额亏损被排到前面、本金还小的时候，
   回撤会被放大。2026-12-09 拿 20 只美股、十年、资金涨到 9.6 倍的一次回测核对：按金额算 5.2 倍（没过），按比例 1.3 倍。
7. 最好的五只：组合按股票合计盈亏（照 Talyx 对组合的算法），盈利最多的五只占净利润的比例 ≤ 50%。
8. 折算夏普（Bailey & López de Prado 的 Deflated Sharpe）：按这个策略一共试过几组参数、各组的夏普散得多开，
   扣掉"试这么多次碰巧最好"的部分以后，真实夏普大于 0 的概率 ≥ 95%。

除第 1 项读留出期验证的记录以外，都只用留出期以前的数据（`Research.sample` 截好的面板）。
检查自己跑的扫描、滚动验证的各组也记进"试过几组"（看过了就算试过，照 Talyx）；成本翻倍这种同一组的重跑不记。
"""

from __future__ import annotations

import itertools
import math
from statistics import NormalDist

import numpy as np

from . import factor as factor_mod
from . import specs, strategy
from . import sweep as sweep_mod
from .common import ResearchError, num

CHECKS = {
    "heldout": {"name": "留出期夏普", "op": ">=", "value": 0.5, "need": "≥ 留出期以前的 50%",
                "meaning": "留出期的夏普 / 留出期以前的夏普"},
    "walk": {"name": "滚动验证", "op": ">=", "value": 0.5, "need": "效率 ≥ 0.50",
             "meaning": "检验段夏普的平均 / 挑参数时那组的夏普的平均"},
    "neighbours": {"name": "邻近参数", "op": ">=", "value": 0.8, "need": "≥ 这组的 80%",
                   "meaning": "扫描里周围一圈（含对角）的夏普平均 / 这组的夏普；在边上算没过"},
    "edge": {"name": "不在边上", "op": "<=", "value": 0.0, "need": "在扫描范围里面",
             "meaning": "这组参数有几个是扫描范围里最小或最大的值"},
    "costs": {"name": "成本翻倍", "op": ">=", "value": 0.5, "need": "≥ 原来的 50%",
              "meaning": "所有费率和滑点乘 2 以后的夏普 / 原来的夏普"},
    "shuffle": {"name": "打乱交易顺序", "op": "<=", "value": 2.0, "need": "≤ 实际回撤的 2 倍",
                "meaning": "平仓交易随机排 1000 次（每笔按占开仓前资金的比例复利累计），95% 的排法回撤不超过的那条线 / 实际的回撤"},
    "top": {"name": "最好的五只", "op": "<=", "value": 0.5, "need": "≤ 净利润的 50%",
            "meaning": "按股票合计盈亏，盈利最多的五只占净利润的比例"},
    "tries": {"name": "折算夏普", "op": ">=", "value": 0.95, "need": "≥ 95%",
              "meaning": "按试过的组数折算以后，真实夏普大于 0 的概率"},
}
SHUFFLES = 1000
SHUFFLE_SEED = 7
MIN_TRADES = 5
EULER = 0.5772156649015329
_N = NormalDist()


def judge(check: str, value: float | None) -> str:
    if value is None or not math.isfinite(value):
        return "notrun"
    rule = CHECKS[check]
    ok = value >= rule["value"] if rule["op"] == ">=" else value <= rule["value"]
    return "pass" if ok else "fail"


# ---------------------------------------------------------------- 折算夏普 ----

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
    """真实的每期夏普大于 benchmark 的概率（Bailey & López de Prado 2012）。"""
    if per_period is None or skew is None or kurt is None or n is None or n < 3:
        return None
    var = 1 - skew * per_period + (kurt - 1) / 4 * per_period ** 2
    if var <= 0:
        return None
    return _N.cdf((per_period - benchmark) * math.sqrt(n - 1) / math.sqrt(var))


def expected_max_sharpe(tries: int, variance: float) -> float:
    """试 tries 次、各次每期夏普的方差是 variance 时，碰巧最好的那次的期望（Bailey & López de Prado 2014）。"""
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
    """各组（年化）夏普换成每期的，算样本方差；少于两组时没有。"""
    each = [s / math.sqrt(ppy) for s in sharpes if s is not None and math.isfinite(s)]
    return float(np.var(each, ddof=1)) if len(each) >= 2 else None


# ---------------------------------------------------------------- 交易 ----

def trade_fractions(trades: list[dict], dates: list[str], equity, capital: float) -> np.ndarray:
    """每笔的盈亏占开仓前一天收盘时资金的比例（开仓在第一天的，用起始资金）。dates、equity 是回测逐日的日期和资金。"""
    at = {d: k for k, d in enumerate(dates)}
    out = []
    for t in trades:
        k = at.get(t["entry_date"])
        base = float(equity[k - 1]) if k else float(capital)
        out.append(t["pnl"] / base if base > 0 else 0.0)
    return np.asarray(out, dtype=float)


def path_drawdown(fractions) -> float:
    """各笔按比例复利累计（从 1 起），从高点（含起点）跌下来最深的比例（负数，没有回撤是 0）。"""
    path = np.maximum(np.cumprod(1.0 + np.asarray(fractions, dtype=float)), 0.0)
    peaks = np.fmax.accumulate(np.r_[1.0, path])[1:]
    return float((path / peaks - 1).min(initial=0.0))


def shuffled_drawdown(fractions, shuffles: int = SHUFFLES, seed: int = SHUFFLE_SEED) -> dict:
    """实际顺序的回撤，和随机排 shuffles 次里 95% 的排法不超过的那条线（回撤的 5% 分位）。fractions 见 trade_fractions。"""
    fractions = np.asarray(fractions, dtype=float)
    rng = np.random.default_rng(seed)
    dds = np.array([path_drawdown(rng.permutation(fractions)) for _ in range(shuffles)])
    actual = path_drawdown(fractions)
    p95 = float(np.quantile(dds, 0.05))
    return {"actual": actual, "p95": p95, "times": p95 / actual if actual < 0 else None, "trades": len(fractions),
            "shuffles": shuffles, "seed": seed}


def top_share(pnls, k: int = 5) -> float | None:
    """盈利最多的 k 个占净利润的比例；没有净利润时没有。"""
    total = float(np.sum(pnls))
    if total <= 0:
        return None
    return float(np.sum(sorted(pnls, reverse=True)[:k])) / total


def by_name(trades: list[dict]) -> list[float]:
    """每只股票所有交易（含期末还拿着的，按最后收盘价估值）的盈亏合计。"""
    out: dict[str, float] = {}
    for t in trades:
        out[t["symbol"]] = out.get(t["symbol"], 0.0) + float(t["pnl"])
    return list(out.values())


# ---------------------------------------------------------------- 扫描格子 ----

def neighbours(sweep_out: dict, pos: list[int]) -> dict:
    """周围一圈（含对角）格子的夏普：扫描里有几格、几格跑出了数、平均。"""
    axes = sweep_out["axes"]
    by_pos = {tuple(c["pos"]): c for c in sweep_out["cells"]}
    steps = [[p + d for d in (-1, 0, 1) if 0 <= p + d < len(a["values"])] for a, p in zip(axes, pos)]
    vals, total = [], 0
    for around in itertools.product(*steps):
        if list(around) == list(pos):
            continue
        cell = by_pos.get(tuple(around))
        if cell is None:
            continue
        total += 1
        v = (cell["metrics"] or {}).get("sharpe")
        if v is not None and math.isfinite(v):
            vals.append(float(v))
    return {"total": total, "ran": len(vals), "mean": float(np.mean(vals)) if vals else None}


def edges(axes: list[dict], pos: list[int]) -> list[dict]:
    """这组参数在哪些轴上是扫描范围里最小或最大的值（只有一个值的轴没有边）。"""
    out = []
    for a, p in zip(axes, pos):
        if len(a["values"]) >= 2 and p in (0, len(a["values"]) - 1):
            out.append({"name": a["name"], "label": a["label"], "value": a["values"][p],
                        "end": "最小" if p == 0 else "最大", "low": a["values"][0], "high": a["values"][-1]})
    return out


def default_axes(spec: dict) -> list[dict]:
    """没给扫描范围时：持有只数和调仓间隔，当前值上下各一档（×2/3、×3/2），最多 3 × 3 = 9 组。
    Python 代码直接给目标仓位（weights）时这两项不起作用，改扫代码里头两个正数参数；一个都没有就不扫（邻近参数没跑）。"""
    def around(v: int, lo: int, hi: int) -> list[int]:
        return sorted({min(hi, max(lo, int(round(v * f)))) for f in (2 / 3, 1.0, 1.5)})
    sig = spec["signal"]
    if sig.get("entry") == "weights":
        out = []
        for k, v in sig.get("params", {}).items():
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0:
                continue
            vals = around(v, 1, 10 ** 9) if isinstance(v, int) else sorted({round(v * f, 10) for f in (2 / 3, 1.0, 1.5)})
            out.append({"name": f"params.{k}", "values": vals})
            if len(out) == 2:
                break
        return out
    return [{"name": "hold", "values": around(spec["hold"], 1, 200)},
            {"name": "rebalance", "values": around(spec["rebalance"], 1, 250)}]


def current_value(spec: dict, name: str):
    m = sweep_mod.PARAM_AXIS.match(name)
    if m:
        return spec["signal"]["params"].get(m.group(1))
    if name.startswith("signal."):
        return spec["signal"].get(name[len("signal."):])
    return spec.get(name)


def position_of(axes: list[dict], spec: dict) -> list[int] | None:
    """当前这组参数在扫描格子里的位置（有一个轴不在范围里就是 None）。"""
    pos = []
    for a in axes:
        v = current_value(spec, a["name"])
        if v is None or v not in a["values"]:
            return None
        pos.append(a["values"].index(v))
    return pos


# ---------------------------------------------------------------- 规格 ----

def robust_spec(body: dict) -> dict:
    """{"base": 回测规格, "axes": 扫描范围（可不给）, "train_days", "test_days"}：校验，并把扫描、滚动验证的规格备好。"""
    base = body.get("base")
    if not isinstance(base, dict):
        raise ResearchError("要给一个回测规格（base）")
    spec = specs.backtest_spec(base)
    given = bool(body.get("axes"))
    axes = sweep_mod.parse_axes(body["axes"] if given else default_axes(spec))
    cells = int(np.prod([len(a["values"]) for a in axes]))
    if cells > sweep_mod.MAX_WALK_CELLS:
        raise ResearchError(f"扫描范围太大（{cells} 组）：稳健性检查最多 {sweep_mod.MAX_WALK_CELLS} 组"
                            "（滚动验证每一段都要把每组跑一遍）")
    pos = position_of(axes, spec)
    if pos is None:
        raise ResearchError("扫描范围里要包含当前这组参数：" + "、".join(
            f"{a['label']} {current_value(spec, a['name'])}" for a in axes))
    longest = max([spec["rebalance"]] + [v for a in axes if a["name"] == "rebalance" for v in a["values"]])
    train = specs._int(body.get("train_days"), "训练段天数", 60, 3000, 500)
    test = specs._int(body.get("test_days"), "检验段天数", 20, 1000, max(120, 2 * int(longest)))
    raw_axes = [{"name": a["name"], "values": a["values"]} for a in axes]
    return {"base": base, "spec": spec, "axes": axes, "given_axes": given, "pos": pos,
            "train_days": train, "test_days": test,
            "sweep": sweep_mod.sweep_spec({"base": base, "axes": raw_axes}) if raw_axes else None,
            "walk": sweep_mod.sweep_spec({"base": base, "axes": raw_axes, "train_days": train, "test_days": test}, walk=True)}


# ---------------------------------------------------------------- 一起跑 ----

def row(check: str, value, state: str | None = None, shown=None, detail: str | None = None) -> dict:
    rule = CHECKS[check]
    return {"id": check, "name": rule["name"], "need": rule["need"], "meaning": rule["meaning"],
            "value": num(value, 4) if isinstance(value, (int, float)) else None,
            "shown": shown, "state": state or judge(check, value), "detail": detail}


def _f(v, digits: int = 2) -> str:
    return "—" if v is None else f"{v:.{digits}f}"


def run(panel, rs: dict, compute, *, tries_of, record, heldout: dict | None = None, job=None) -> dict:
    """rs 是 robust_spec 的结果。compute(打分规格) → (打分, first, 模型记录)；tries_of() → (组数, 各组夏普)；
    record(回测规格, 夏普) 记一组尝试；heldout 是这组参数最近一次在留出期验证的摘要（{"sharpe", "at", "number"}，没有就是 None）。"""
    spec = rs["spec"]
    ppy = factor_mod.periods_per_year(panel.market)
    scores = sweep_mod.Scores(compute)
    compute_cached = scores.get
    score, first, _ = compute_cached(spec["signal"])
    rows: list[dict] = []

    def step(k: int, stage: str) -> None:
        if job is not None:
            job.check()
            job.progress(k, 6, stage, stage)

    step(0, "原样回测")
    base = strategy.simulate(panel, score, first, spec)
    res = base["res"]
    base_m = sweep_mod.measure(base, ppy)
    sharpe = base_m["sharpe"]
    record(spec, sharpe)
    positive = sharpe is not None and sharpe > 0

    # 1 留出期
    seen = (heldout or {}).get("sharpe")
    if heldout is None:
        rows.append(row("heldout", None, "notrun", detail="这组参数还没在留出期验证过（要单独去做，每看一次都登记）"))
    elif seen is None:
        rows.append(row("heldout", None, "notrun", detail="留出期验证的那次没有夏普"))
    elif not positive:
        rows.append(row("heldout", None, "notrun", shown=_f(seen),
                        detail=f"留出期以前的夏普 {_f(sharpe)} 不大于 0，比例没有意义"))
    else:
        rows.append(row("heldout", seen / sharpe, shown=_f(seen),
                        detail=f"留出期夏普 {_f(seen)}，留出期以前 {_f(sharpe)}；用的是 {str(heldout.get('at', ''))[:10]} "
                               f"那次（这个股票池第 {heldout.get('number')} 次看留出期）"))

    # 3、4 邻近参数、不在边上
    step(1, "扫描邻近参数")
    sweep_out = sweep_mod.run_sweep(panel, rs["sweep"], compute_cached, None, record) if rs["sweep"] else None
    near = neighbours(sweep_out, rs["pos"]) if sweep_out else {"total": 0, "ran": 0, "mean": None}
    beyond = edges(rs["axes"], rs["pos"]) if rs["given_axes"] else []
    if sweep_out is None:
        rows.append(row("neighbours", None, "notrun",
                        detail="没有能扫的参数：weights() 直接给目标仓位，持有只数、调仓间隔不起作用，代码的参数里也没有正数"))
    elif not positive:
        rows.append(row("neighbours", None, "notrun", detail=f"这组的夏普 {_f(sharpe)} 不大于 0，比例没有意义"))
    elif near["mean"] is None:
        rows.append(row("neighbours", None, "notrun", detail="周围的格子都没跑出来"))
    else:
        rows.append(row("neighbours", near["mean"] / sharpe, "fail" if beyond else None, shown=_f(near["mean"]),
                        detail=f"周围 {near['total']} 格（含对角）有 {near['ran']} 格跑出了数，夏普平均 {_f(near['mean'])}，"
                               f"这组 {_f(sharpe)}" + ("；这组在扫描范围的边上，按规矩算没过" if beyond else "")))
    if rs["given_axes"]:
        rows.append(row("edge", float(len(beyond)), shown=f"{len(beyond)} 个在边上" if beyond else "在里面",
                        detail="；".join(f"{e['label']} {e['value']} 是扫描范围（{e['low']} ~ {e['high']}）里{e['end']}的，"
                                        "更好的可能在范围外面" for e in beyond) or None))
    else:
        rows.append(row("edge", None, "notrun",
                        detail="没给扫描范围：默认范围以当前值为中心（上下各一档），这一项要从自己的扫描结果里点一格来检查才有意义"))

    # 2 滚动验证
    step(2, "滚动验证")
    walk_out = None
    try:
        walk_out = sweep_mod.run_walk(panel, rs["walk"], compute_cached, None)
    except ResearchError as exc:                                   # 数据不够切两段等：照实写出原因
        rows.append(row("walk", None, "notrun", detail=str(exc)))
    if walk_out is not None:
        for c in rs["walk"]["combos"]:
            record(c["spec"], None)
        eff = walk_out["efficiency"]
        used = sum(1 for f in walk_out["folds"] if not f.get("skipped"))
        if eff is None and walk_out["picked_fail"]:
            rows.append(row("walk", None, "fail", shown=f"挑的时候夏普 {_f(walk_out['mean_picked'])}",
                            detail="每段挑出来的那组在训练段的平均夏普不大于 0：样本外没有能保住的东西"))
        elif eff is None:
            rows.append(row("walk", None, "notrun", detail="没有能比的段"))
        else:
            rows.append(row("walk", eff, shown=_f(eff),
                            detail=f"{used} 段，每段训练 {rs['train_days']} 天、检验 {rs['test_days']} 天，在 {len(rs['walk']['combos'])} 组里挑；"
                                   f"检验段平均夏普 {_f(walk_out['mean_oos'])}，挑的时候 {_f(walk_out['mean_picked'])}"))

    # 5 成本翻倍（同一组的重跑，不记成尝试）
    step(3, "成本翻倍")
    doubled = None
    if spec["cost_multiple"] == 0:
        rows.append(row("costs", None, "notrun", detail="成本倍数设成了 0，翻倍还是 0"))
    else:
        doubled = sweep_mod.measure(strategy.simulate(panel, score, first, spec, cost_multiple=spec["cost_multiple"] * 2,
                                                      prepared=(base["days"], base["decisions"], base["notes"])), ppy)
        if not positive:
            rows.append(row("costs", None, "notrun", shown=_f(doubled["sharpe"]),
                            detail=f"原来的夏普 {_f(sharpe)} 不大于 0，比例没有意义"))
        else:
            rows.append(row("costs", (doubled["sharpe"] or 0.0) / sharpe, shown=_f(doubled["sharpe"]),
                            detail=f"原来 {_f(sharpe)}，所有费率和滑点乘 2 以后 {_f(doubled['sharpe'])}"))

    # 6 打乱交易顺序（只用平仓了的交易，按平仓日排）
    step(4, "打乱交易顺序")
    closed = sorted((t for t in res.trades if not t["open"]), key=lambda t: (t["exit_date"], t["entry_date"], t["symbol"]))
    shuffle = None
    if len(closed) < MIN_TRADES:
        rows.append(row("shuffle", None, "notrun", detail=f"平仓的交易不到 {MIN_TRADES} 笔（{len(closed)} 笔）"))
    else:
        shuffle = shuffled_drawdown(trade_fractions(closed, res.dates, res.equity, spec["capital"]))
        if shuffle["times"] is None:
            rows.append(row("shuffle", None, "notrun", detail="按平仓先后累计盈亏，没有回撤"))
        else:
            rows.append(row("shuffle", shuffle["times"], shown=f"{shuffle['times']:.1f} 倍",
                            detail=f"{len(closed)} 笔平仓交易，每笔按占开仓前一天资金的比例复利累计：实际顺序的回撤 "
                                   f"{shuffle['actual']:.1%}；随机排 {SHUFFLES} 次，95% 的排法不超过 {shuffle['p95']:.1%}"))

    # 7 最好的五只
    names = by_name(res.trades)
    top = top_share(names) if names else None
    per_trade = top_share([t["pnl"] for t in res.trades]) if res.trades else None
    rows.append(row("top", top, None if top is not None else "notrun", shown=None if top is None else f"{top:.0%}",
                    detail=(f"按股票合计（{len(names)} 只，含期末还拿着的）；按单笔交易算是 "
                            f"{'—' if per_trade is None else format(per_trade, '.0%')}") if top is not None else "没有净利润"))

    # 8 折算夏普：放在最后，前面扫描、滚动验证记的尝试都算进去
    step(5, "折算夏普")
    count, sharpes = tries_of()
    mom = moments(base["returns"])
    var = tries_variance(sharpes, ppy)
    ds = deflated_sharpe(mom["per_period"], mom["observations"], mom["skew"], mom["kurtosis"], count, var)
    prob = ds["probability"]
    rows.append(row("tries", prob, None if prob is not None else "notrun", shown=None if prob is None else f"{prob:.0%}",
                    detail=f"这个策略一共试过 {count} 组参数（这次检查里扫描、滚动验证跑的各组也算）；"
                           + (f"各组夏普的方差按有夏普的 {len(sharpes)} 组算" if var is not None else "有夏普的不到两组，方差按 1/天数")))

    order = list(CHECKS)
    rows.sort(key=lambda r: order.index(r["id"]))
    tally = {s: sum(1 for r in rows if r["state"] == s) for s in ("pass", "fail", "notrun")}
    if job is not None:
        job.progress(6, 6, "完成", "检查完了")
    return {
        "checks": rows, "tally": tally, "base": base_m, "axes": rs["axes"], "pos": rs["pos"], "given_axes": rs["given_axes"],
        "costs": {"base": num(sharpe, 4), "doubled": num((doubled or {}).get("sharpe"), 4)},
        "shuffle": shuffle, "top": {"by_name": num(top, 4), "by_trade": num(per_trade, 4), "names": len(names)},
        "deflated": {"probability": num(prob, 4), "tries": count, "sharpes": len(sharpes), "variance": num(var, 8),
                     "expected_max": num(ds["expected_max"], 6), "observations": mom["observations"],
                     "per_period": num(mom["per_period"], 6), "skew": num(mom["skew"], 4), "kurtosis": num(mom["kurtosis"], 4)},
        "sweep": sweep_out, "walk": walk_out, "rules": CHECKS,
        "notes": ["及格线是事先定好的（照 Talyx），这里只给过没过和数值；都过了也只说明在这几项上没露出毛病，不说明以后能赚钱。",
                  "除留出期那一项读的是单独登记过的验证，其余都只用留出期以前的数据。"],
    }
