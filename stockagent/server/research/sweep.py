"""参数扫描（热力图）和滚动验证（walk-forward）。

扫描：在一个回测规格上挑一两个数（持有只数、调仓间隔、公式里的 {n}……），各给几个值，每一组都完整回测一遍，
按一个指标（默认夏普）排成热力图。每一组都记进"这个策略试过几组"（折算夏普用）：扫得越多，最好那格越要打折扣。

滚动验证：按时间切段。在"训练段"上把所有组合都跑一遍、按指标挑出最好的一组，拿到紧接着的"检验段"上跑；
然后整段往后挪一个检验段的长度（anchored 时训练段的起点不动、只往后长），重复。
效率 = 检验段夏普的平均 / 挑的时候那组在训练段的夏普的平均（Talyx 的算法：检验段一笔都没交易的算 0；
挑的时候平均夏普不大于 0 就没法除，算没过）。挑只看训练段，所以检验段的结果都是样本外的。
每一段都从现金开始；打分（公式、模型）本身只用当天及以前的数据，所以整段算一次、按段取用。
"""

from __future__ import annotations

import copy
import itertools
import re

import numpy as np

from . import factor as factor_mod
from . import portfolio, report, specs, strategy
from .allocation import daily_returns
from .common import ResearchError, day_str, digest, num, nums
from .formula import MIN_NAMES

METRICS = {"sharpe": "夏普", "annual_return": "年化收益", "total_return": "总收益",
           "max_drawdown": "最大回撤（越接近 0 越好）", "calmar": "卡玛比率", "sortino": "索提诺比率"}
AXES = {
    "hold": "持有只数", "keep": "留下的名次", "rebalance": "调仓间隔（交易日）", "lookback": "回看天数",
    "max_weight": "单只上限", "risk_aversion": "风险厌恶系数",
    "signal.train_days": "模型训练天数", "signal.retrain_every": "模型多久重新训练", "signal.l2": "模型正则强度",
    "signal.horizon": "模型预测之后几天",
}
PARAM_AXIS = re.compile(r"^params\.([A-Za-z_][A-Za-z0-9_]{0,30})$")
UNUSED_BY_WEIGHTS = {"hold", "keep", "rebalance", "lookback", "max_weight", "risk_aversion"}   # weights() 给仓位时这些不用
MAX_VALUES = 15
MAX_CELLS = 100
MAX_WALK_CELLS = 49


# ---------------------------------------------------------------- 规格 ----

def axis_label(name: str) -> str:
    m = PARAM_AXIS.match(name)
    return f"公式里的 {{{m.group(1)}}}" if m else AXES.get(name, name)


def parse_axes(raw) -> list[dict]:
    if raw is None or raw == []:
        return []
    if not isinstance(raw, list) or len(raw) > 2:
        raise ResearchError("扫描最多两个参数（横轴、纵轴）")
    out = []
    for k, ax in enumerate(raw):
        if not isinstance(ax, dict):
            raise ResearchError("每个参数要写成 {name, values}")
        name = ax.get("name")
        if not isinstance(name, str) or not (name in AXES or PARAM_AXIS.match(name)):
            raise ResearchError("能扫的参数：" + "、".join(AXES) + "，或者 params.名字（公式里的 {名字}，或者代码里的 params[\"名字\"]）")
        vals = ax.get("values")
        if not isinstance(vals, list) or not 1 <= len(vals) <= MAX_VALUES:
            raise ResearchError(f"{axis_label(name)}要给 1 到 {MAX_VALUES} 个值")
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in vals):
            raise ResearchError(f"{axis_label(name)}的值要是数")
        vals = sorted({int(v) if float(v).is_integer() else float(v) for v in vals})
        out.append({"name": name, "label": axis_label(name), "values": vals})
    if len(out) == 2 and out[0]["name"] == out[1]["name"]:
        raise ResearchError("两个轴不能是同一个参数")
    return out


def with_value(body: dict, name: str, value) -> dict:
    """在回测规格（还没校验的原样）上把一个参数换成 value。"""
    b = copy.deepcopy(body)
    m = PARAM_AXIS.match(name)
    if m:
        sig = b.setdefault("signal", {})
        sig["params"] = dict(sig.get("params") or {}, **{m.group(1): value})
    elif name.startswith("signal."):
        b.setdefault("signal", {})[name[len("signal."):]] = value
    else:
        b[name] = value
        if name == "hold" and isinstance(b.get("keep"), (int, float)) and b["keep"] < value:
            b["keep"] = value                      # 留下的名次不能比持有只数少
    return b


def combos(base: dict, axes: list[dict]) -> list[dict]:
    """所有组合：[{"pos": (x 位置, y 位置), "values": {参数: 值}, "spec": 校验过的回测规格}]，先横轴后纵轴。"""
    out = []
    ranges = [range(len(a["values"])) for a in axes]
    for pos in itertools.product(*reversed(ranges)) if axes else [()]:
        pos = tuple(reversed(pos))
        body, values = base, {}
        for a, p in zip(axes, pos):
            body = with_value(body, a["name"], a["values"][p])
            values[a["name"]] = a["values"][p]
        try:
            spec = specs.backtest_spec(body)
        except ResearchError as exc:
            where = "、".join(f"{axis_label(k)}={v}" for k, v in values.items())
            raise ResearchError(f"{where} 这一组不行：{exc}") from None
        out.append({"pos": pos, "values": values, "spec": spec})
    return out


def sweep_spec(body: dict, walk: bool = False) -> dict:
    base = body.get("base")
    if not isinstance(base, dict):
        raise ResearchError("要给一个回测规格当底（base）")
    sig = specs.backtest_spec(base)["signal"]                  # 底本身要合法
    axes = parse_axes(body.get("axes"))
    if specs.is_code(sig):
        for a in axes:
            m = PARAM_AXIS.match(a["name"])
            if m:
                if m.group(1) not in sig["params"]:              # 代码不认的名字：每一格都一样，扫了白扫
                    raise ResearchError(f"代码的参数里没有 {m.group(1)}：先在参数里给它一个值（代码里用 params[\"{m.group(1)}\"] 读）")
                a["label"] = f"参数 {m.group(1)}"
        unused = [a["label"] for a in axes if a["name"] in UNUSED_BY_WEIGHTS]
        if sig.get("entry") == "weights" and unused:
            raise ResearchError("weights() 直接给目标仓位，" + "、".join(unused) + " 不起作用，扫它没有意义；扫代码的参数（params.名字）")
    if not walk and not axes:
        raise ResearchError("扫描至少要有一个参数")
    cells = int(np.prod([len(a["values"]) for a in axes])) if axes else 1
    limit = MAX_WALK_CELLS if walk else MAX_CELLS
    if cells > limit:
        raise ResearchError(f"组合太多（{cells} 组），{'滚动验证' if walk else '扫描'}最多 {limit} 组")
    metric = body.get("metric") or "sharpe"
    if metric not in METRICS:
        raise ResearchError("指标只能是 " + " / ".join(METRICS))
    spec = {"kind": "walk" if walk else "sweep", "base": base, "axes": axes, "metric": metric}
    if walk:
        spec["train_days"] = specs._int(body.get("train_days"), "训练段天数", 60, 3000, 500)
        spec["test_days"] = specs._int(body.get("test_days"), "检验段天数", 20, 1000, 120)
        spec["anchored"] = bool(body.get("anchored", False))
    spec["combos"] = combos(base, axes)
    return spec


def sweep_key(spec: dict) -> str:
    keep = {k: v for k, v in spec.items() if k != "combos"}
    keep["base"] = specs.spec_key(specs.backtest_spec(spec["base"]))
    return digest(keep)


# ---------------------------------------------------------------- 跑 ----

class Scores:
    """同一个打分只算一次（只有公式参数、模型设置变了才重算）。compute(打分规格) → (打分表, 第一天有打分的位置, 模型记录)。"""

    def __init__(self, compute) -> None:
        self.compute = compute
        self.cache: dict[str, tuple] = {}

    def get(self, signal: dict) -> tuple:
        key = digest(signal)
        if key not in self.cache:
            self.cache[key] = self.compute(signal)
        return self.cache[key]


def measure(sim: dict, ppy: int) -> dict:
    """一次撮合的指标。一笔都没成交的，夏普算 0（Talyx 的口径）。"""
    res = sim["res"]
    st = report.curve_stats(res.equity, res.dates, ppy)
    traded = len(res.orders) > 0
    out = {k: st.get(k) for k in ("sharpe", "annual_return", "total_return", "max_drawdown", "calmar", "sortino")}
    if not traded:
        out["sharpe"] = 0.0
    out.update({"orders": len(res.orders), "trades": len(res.trades)})
    return out


def run_sweep(panel, spec: dict, compute, job=None, record=None) -> dict:
    ppy = factor_mod.periods_per_year(panel.market)
    scores = Scores(compute)
    rets = daily_returns(panel) if any(c["spec"]["weighting"] != "equal" for c in spec["combos"]) else None
    cells = []
    total = len(spec["combos"])
    for k, c in enumerate(spec["combos"]):
        if job is not None:
            job.check()
            job.progress(k, total, "扫描", f"第 {k + 1} / {total} 组：" + _where(c["values"]))
        score, first, _ = scores.get(c["spec"]["signal"])
        cell = {"pos": list(c["pos"]), "values": c["values"], "metrics": None, "error": None}
        try:
            cell["metrics"] = measure(strategy.simulate(panel, score, first, c["spec"], returns=rets), ppy)
        except ResearchError as exc:
            cell["error"] = str(exc)
        if record is not None and cell["metrics"] is not None:
            record(c["spec"], cell["metrics"].get("sharpe"))
        cells.append(cell)
    if job is not None:
        job.progress(total, total, "扫描", "扫完了")
    axes = spec["axes"]
    shape = [len(a["values"]) for a in axes]
    grid = np.full(shape[::-1] if len(shape) == 2 else shape, np.nan)
    for cell in cells:
        v = (cell["metrics"] or {}).get(spec["metric"])
        if v is not None:
            grid[tuple(cell["pos"][::-1])] = v
    best = None
    if np.isfinite(grid).any():
        at = np.unravel_index(int(np.nanargmax(grid)), grid.shape)
        best_cell = next(c for c in cells if tuple(c["pos"][::-1]) == tuple(int(i) for i in at))
        best = {"pos": best_cell["pos"], "values": best_cell["values"], "value": num(grid[at], 4)}
    notes = [f"{total} 组，每组都用完整的回测（同样的成本、规矩、区间）；指标是{METRICS[spec['metric']]}。",
             f"每一组都记进了这个策略试过的组数（折算夏普用）。最好的那格是在同一段数据上挑出来的，"
             "要知道它在没挑过的数据上怎样，看滚动验证或者留出期。"]
    if len(scores.cache) > 1:
        notes.append(f"打分重算了 {len(scores.cache)} 次（公式参数或模型设置不同）。")
    return {"axes": axes, "metric": spec["metric"], "metric_name": METRICS[spec["metric"]],
            "grid": [nums(r) for r in np.atleast_2d(grid)] if len(shape) == 2 else [nums(grid)],
            "cells": cells, "best": best, "notes": notes}


def _where(values: dict) -> str:
    return "、".join(f"{axis_label(k)} {v}" for k, v in values.items()) or "当前设置"


def run_walk(panel, spec: dict, compute, job=None) -> dict:
    ppy = factor_mod.periods_per_year(panel.market)
    scores = Scores(compute)
    rets = daily_returns(panel) if any(c["spec"]["weighting"] != "equal" for c in spec["combos"]) else None
    prepared = [(c, *scores.get(c["spec"]["signal"])[:2]) for c in spec["combos"]]
    t_len = len(panel.dates)
    base = spec["combos"][0]["spec"]
    start = panel.first_on_or_after(base["start"]) if base["start"] else 0
    ok_rows = [np.flatnonzero(np.isfinite(score).sum(axis=1) >= MIN_NAMES) for _, score, _ in prepared]
    s0 = max([start] + [max(first, int(rows[0]) if len(rows) else t_len) for (_, _, first), rows in zip(prepared, ok_rows)])
    train, test = spec["train_days"], spec["test_days"]
    longest = max(c["spec"]["rebalance"] for c in spec["combos"])
    if test < 2 * longest:
        raise ResearchError(f"检验段 {test} 天太短：至少要能调两次仓（调仓间隔最长 {longest} 天）")
    folds = []
    k = 0
    while True:
        a = s0 if spec["anchored"] else s0 + k * test
        b = s0 + train + k * test - 1
        c = b + test
        if c > t_len - 1:
            break
        folds.append((a, b, c))
        k += 1
    if len(folds) < 2:
        raise ResearchError(f"数据不够切出两段（训练 {train} 天 + 检验 {test} 天 × 2，从 {day_str(panel.dates[s0])} 起只有 {t_len - s0} 天）")
    out_folds, stitched, bench = [], [], []
    oos_dates: list[str] = []
    total = len(folds) * (len(prepared) + 1)
    step = 0
    for n, (a, b, c) in enumerate(folds):
        tried = []
        for comb, score, first in prepared:
            step += 1
            if job is not None:
                job.check()
                job.progress(step, total, "滚动验证", f"第 {n + 1} / {len(folds)} 段，训练段：{_where(comb['values'])}")
            try:
                m = measure(strategy.simulate(panel, score, first, comb["spec"], i_from=a, i_to=b - 1, end=b, returns=rets), ppy)
            except ResearchError:
                m = None
            tried.append(m)
        vals = [(m or {}).get(spec["metric"]) for m in tried]
        if all(v is None for v in vals):
            out_folds.append({"train": [day_str(panel.dates[a]), day_str(panel.dates[b])],
                              "test": [day_str(panel.dates[b]), day_str(panel.dates[c])], "skipped": True})
            continue
        pick = int(np.nanargmax([np.nan if v is None else v for v in vals]))
        comb, score, first = prepared[pick]
        step += 1
        if job is not None:
            job.progress(step, total, "滚动验证", f"第 {n + 1} / {len(folds)} 段，检验段")
        try:
            sim = strategy.simulate(panel, score, first, comb["spec"], i_from=b, i_to=c - 1, end=c, returns=rets)
            oos = measure(sim, ppy)
            r = sim["returns"]
        except ResearchError:
            oos, r = None, np.zeros(c - b)
        exec_days = list(range(b + 1 if comb["spec"]["execution"] == "next_open" else b, c + 1))
        ew = portfolio.frictionless(panel, exec_days[:1], b, c, comb["spec"]["execution"], rebalance=False)
        stitched.extend(np.nan_to_num(r).tolist())
        bench.extend(report.daily(ew).tolist())
        oos_dates.extend(day_str(d) for d in panel.dates[b + 1:c + 1])
        out_folds.append({
            "train": [day_str(panel.dates[a]), day_str(panel.dates[b])], "test": [day_str(panel.dates[b]), day_str(panel.dates[c])],
            "picked": comb["values"], "picked_metric": num(vals[pick], 4), "sharpe_picked": num(tried[pick]["sharpe"], 4),
            "sharpe_oos": num((oos or {}).get("sharpe", 0.0), 4), "return_oos": num((oos or {}).get("total_return"), 4),
            "trades_oos": (oos or {}).get("orders", 0), "bench_oos": num(ew[-1] / ew[0] - 1, 4),
            "ratio": num((oos or {}).get("sharpe", 0.0) / tried[pick]["sharpe"], 3)
            if tried[pick]["sharpe"] and tried[pick]["sharpe"] > 0 else None})
    used = [f for f in out_folds if not f.get("skipped")]
    picked = [f["sharpe_picked"] for f in used if f["sharpe_picked"] is not None]
    oos = [f["sharpe_oos"] if f["sharpe_oos"] is not None else 0.0 for f in used]
    mean_p = float(np.mean(picked)) if picked else None
    mean_o = float(np.mean(oos)) if oos else None
    eff = mean_o / mean_p if picked and oos and sum(picked) > 0 else None
    eq = np.concatenate([[1.0], np.cumprod(1 + np.array(stitched))]) if stitched else np.array([1.0])
    bq = np.concatenate([[1.0], np.cumprod(1 + np.nan_to_num(np.array(bench)))]) if bench else np.array([1.0])
    dates = ([day_str(panel.dates[folds[0][1]])] + oos_dates) if oos_dates else []
    stats = report.curve_stats(eq, dates, ppy) if len(dates) > 2 else {}
    bstats = report.curve_stats(bq, dates, ppy) if len(dates) > 2 else {}
    notes = [f"{len(folds)} 段，每段训练 {train} 天、检验 {test} 天，{'训练段起点不动（越来越长）' if spec['anchored'] else '整段往后挪'}；"
             f"每段在 {len(prepared)} 组里按{METRICS[spec['metric']]}挑。",
             "效率 = 检验段夏普的平均 / 挑的时候那组在训练段的夏普的平均；检验段一笔没交易的夏普算 0。",
             "下面接起来的净值只由检验段组成（都是样本外）；每段从现金开始，基准是每段开头等权买入、段内不动，都不算成本。"]
    return {"folds": out_folds, "efficiency": num(eff, 3), "mean_picked": num(mean_p, 4), "mean_oos": num(mean_o, 4),
            "picked_fail": mean_p is not None and mean_p <= 0,
            "oos": {"dates": dates, "strategy": nums(eq), "buy_hold": nums(bq)}, "oos_summary": stats, "bench_summary": bstats,
            "axes": spec["axes"], "metric": spec["metric"], "notes": notes}
