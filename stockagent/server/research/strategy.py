"""组合策略：打分 → 每个调仓日挑股票、分权重 → 撮合（portfolio.py）→ 报告（report.py）。

扫描参数、滚动验证、稳健性检查都要反复跑同一个策略，所以分两层：
- `simulate` 只跑撮合，返回净值、每天的收益、交易（够算夏普、回撤、前五笔交易的占比）；
- `run` 在它上面加完整的报告和两个基准。
"""

from __future__ import annotations

import numpy as np

from . import factor as factor_mod
from . import model as model_mod
from . import portfolio, pycode, report, specs
from .common import CONCLUSION, DISCLAIMER, ResearchError, day_str, listed_count, num, nums, only_members
from .formula import MIN_NAMES

BENCH_NAMES = {"strategy": "策略", "buy_hold": "买入持有（等权买入后不动）", "equal_weight": "等权（每次调仓重新分平）"}
EXECUTION_TEXT = {"next_open": "收盘后定目标，第二天开盘价成交", "close": "收盘价定目标、收盘价成交（理想化）"}


def config(spec: dict, cost_multiple: float | None = None) -> portfolio.Config:
    return portfolio.Config(capital=spec["capital"], execution=spec["execution"], slippage=spec["slippage_bps"] / 1e4,
                            cost_multiple=spec["cost_multiple"] if cost_multiple is None else cost_multiple,
                            min_trade=spec["min_trade"])


def plan(panel, score: np.ndarray, first: int, spec: dict, i_from: int | None = None, i_to: int | None = None,
         job=None, returns: np.ndarray | None = None) -> tuple[list[int], dict, list[str]]:
    """调仓日和每个调仓日的目标权重。i_from / i_to 限定决定日的范围（滚动验证分段用）。"""
    t_len = len(panel.dates)
    if spec["signal"].get("entry") != "weights":          # 有名单的池：选股只在当天的成分股里（目标仓位对齐时已经筛过）
        score = only_members(panel, score)
    start = panel.first_on_or_after(spec["start"]) if spec["start"] else 0
    lo = max(first, start, i_from or 0)
    hi = t_len - 2 if spec["execution"] == "next_open" else t_len - 1
    if i_to is not None:
        hi = min(hi, i_to)
    if spec["signal"].get("entry") == "weights":          # Python 代码直接给了目标仓位：有值的行就是调仓日
        days, decisions = pycode.target_weights(panel, score, lo, hi)
        if len(days) < 2:
            raise ResearchError("weights() 给的调仓日（有值的行）在区间里不到 2 个")
        return days, decisions, ["目标仓位是 Python 代码的 weights() 直接给的：持有只数、留下的名次、调仓间隔、权重办法这几项不用。"]
    days = portfolio.schedule(score, lo, hi, spec["rebalance"], MIN_NAMES)
    if len(days) < 2:
        raise ResearchError("能调仓的日子不到 2 次：区间太短，或者打分要的数据太长")
    decisions, notes = portfolio.decide(panel, score, spec, days, returns=returns, job=job)
    return days, decisions, notes


def simulate(panel, score: np.ndarray, first: int, spec: dict, *, cost_multiple: float | None = None,
             i_from: int | None = None, i_to: int | None = None, end: int | None = None, prepared=None,
             job=None, returns: np.ndarray | None = None) -> dict:
    """只撮合：{"res", "days", "i0", "i1", "returns", "sharpe", "notes"}。prepared 是 plan 的结果（扫描时可以复用）；
    returns 是各只股票的日收益（权重不是等权时要用，反复跑时先算好传进来）。"""
    days, decisions, notes = prepared or plan(panel, score, first, spec, i_from, i_to, job, returns)
    i0 = days[0]
    i1 = len(panel.dates) - 1 if end is None else end
    res = portfolio.run(panel, decisions, config(spec, cost_multiple), i0, i1)
    r = report.daily(res.equity)
    ppy = factor_mod.periods_per_year(panel.market)
    return {"res": res, "days": days, "i0": i0, "i1": i1, "returns": r, "sharpe": report.sharpe(r, ppy),
            "notes": notes, "decisions": decisions}


def run(panel, score: np.ndarray, first: int, spec: dict, fit: dict | None = None, job=None) -> dict:
    """完整的回测报告。"""
    if job is not None:
        job.progress(stage="选股", message="在定每个调仓日的目标")
    sim = simulate(panel, score, first, spec, job=job)
    if job is not None:
        job.check()
        job.progress(stage="报告", message="在算基准和报告")
    res, days, i0, i1 = sim["res"], sim["days"], sim["i0"], sim["i1"]
    ppy = factor_mod.periods_per_year(panel.market)
    exec_days = [t + 1 for t in days] if spec["execution"] == "next_open" else list(days)
    curves = {
        "strategy": res.equity / spec["capital"],
        "buy_hold": portfolio.frictionless(panel, exec_days, i0, i1, spec["execution"], rebalance=False),
        "equal_weight": portfolio.frictionless(panel, exec_days, i0, i1, spec["execution"], rebalance=True),
    }
    dates = res.dates
    stats = {k: report.curve_stats(v, dates, ppy) for k, v in curves.items()}
    avg_eq = float(np.mean(res.equity))
    trades = report.trades_section(res.trades)
    costs = report.costs_section(res, spec["capital"], ppy)
    stats["strategy"].update({
        "final_equity": num(res.equity[-1], 2), "rebalances": len(days), "orders": len(res.orders),
        "trades": trades["stats"]["count"], "avg_holdings": num(float(np.mean(res.holdings[1:])) if len(res.holdings) > 1 else 0, 1),
        "avg_invested": num(float(np.mean(res.invested / res.equity))), "turnover_annual": costs["turnover_annual"],
        "cost_total": costs["total"], "cost_drag_annual": costs["drag_annual"],
    })
    last = res.weights[-1]
    order = np.argsort(-last)
    latest = [{"symbol": panel.symbols[j], "name": panel.names[j], "weight": num(last[j])} for j in order if last[j] > 0]
    out = {
        "summary": stats,
        "names": BENCH_NAMES,
        "equity": {"dates": dates, **{k: nums(v) for k, v in curves.items()},
                   "drawdown": {k: nums(report.drawdown(v)) for k, v in curves.items()}},
        "periods": report.periods(dates, curves),
        "rolling": report.rolling(dates, curves["strategy"], curves["equal_weight"], ppy),
        "exposure": {"invested": nums(res.invested / res.equity), "holdings": res.holdings.tolist(),         # 日期同 equity
                     "cash": nums(res.cash / res.equity), "latest": latest, "latest_date": dates[-1]},
        "trades": trades,
        "orders": report.orders_section(res.orders, res.blocked, res.blocked_events),
        "instruments": report.instruments_section(panel, res, avg_eq),
        "costs": costs,
        "crisis": report.crisis_section(panel.market, dates, curves, BENCH_NAMES),
    }
    out["_full"] = {"orders": out["orders"].pop("all_rows"), "trades": out["trades"].pop("all_rows")}
    fees = portfolio.fees_for(panel, spec["cost_multiple"])
    out["settings"] = settings(panel, spec, days, fees)
    notes = [f"区间 {dates[0]} ~ {dates[-1]}（第一个调仓日到数据的最后一天），{len(days)} 次调仓；"
             f"{EXECUTION_TEXT[spec['execution']]}。"]
    if fit is not None:
        oos = factor_mod.rank_ic(score[i0:], factor_mod.forward_returns(panel.slice(i0, i1), spec["signal"]["horizon"],
                                                                        spec["signal"]["execution"]))
        out["model"] = model_mod.describe(spec["signal"], fit, float(np.nanmean(oos)) if np.isfinite(oos).any() else None)
        notes += fit["notes"]
    blocked = res.blocked
    if sum(blocked.values()):
        notes.append(f"没成交的委托：涨停买不进 {blocked['limit_up']} 次、跌停卖不出 {blocked['limit_down']} 次、"
                     f"停牌 {blocked['suspended']} 次、钱不够一手 {blocked['unaffordable']} 次；涨跌停、停牌的之后每天再试。")
    if res.settled:
        names = "、".join(f"{x['symbol']}（最后一根 {x['last_bar']}）" for x in res.settled[:5])
        notes.append(f"有 {len(res.settled)} 只持仓已经不在当天的名单里、又连着 {portfolio.GONE_AFTER} 个交易日没有行情"
                     f"（多半是退市、被合并，或者换了代码），按最后一个收盘价了结、没算费用：{names}{'…' if len(res.settled) > 5 else ''}。"
                     "真退市的实际拿到的可能不是这个价；也可能是暂停上市几年以后又恢复的，那以后的涨跌没算。"
                     "了结以前那段时间里每天补单都记了一次「停牌」。")
    if res.idle_end:
        names = "、".join(f"{x['symbol']}（最后一根 {x['last_bar']}）" for x in res.idle_end[:5])
        share = sum(x["amount"] for x in res.idle_end) / res.equity[-1] if res.equity[-1] > 0 else 0.0
        notes.append(f"到回测结束，有 {len(res.idle_end)} 只持仓已经连着 {portfolio.GONE_AFTER} 个交易日以上没有行情"
                     f"（长期停牌，也可能是退市、换了代码）：没有了结，一直按最后一个收盘价算在净值里，"
                     f"合计占期末资金的 {share:.1%}：{names}{'…' if len(res.idle_end) > 5 else ''}。")
    notes += sim["notes"] + list(panel.notes) + [
        "两个基准都不算成本；策略算了佣金、印花税、规费和滑点。", DISCLAIMER, CONCLUSION]
    out["notes"] = notes
    return out


def settings(panel, spec: dict, days: list[int], fees) -> dict:
    sig = spec["signal"]
    if sig.get("code"):
        signal = {"kind": "code", "text": specs.signal_text(sig), "params": sig["params"], "code": sig["code"],
                  "entry": sig.get("entry")}
    elif sig["kind"] == "factor":
        signal = {"kind": "factor", "text": sig["formula"], "params": sig["params"]}
    else:
        signal = {"kind": "model", "text": f"{model_mod.KIND_NAMES[sig['model']]}：" + "；".join(sig["features"]),
                  "params": sig["params"]}
    return {
        "pool": spec["pool"], "symbols": len(panel.symbols), "signal": signal,
        **({} if listed_count(panel) is None else {"listed": listed_count(panel)}),
        "hold": spec["hold"], "keep": spec["keep"], "rebalance": spec["rebalance"], "weighting": spec["weighting"],
        "lookback": spec["lookback"], "max_weight": spec["max_weight"], "risk_aversion": spec["risk_aversion"],
        "execution": EXECUTION_TEXT[spec["execution"]], "capital": spec["capital"], "slippage_bps": spec["slippage_bps"],
        "cost_multiple": spec["cost_multiple"], "min_trade": spec["min_trade"], "rules": fees.describe,
        "first_decision": day_str(panel.dates[days[0]]), "last_decision": day_str(panel.dates[days[-1]]),
        "price_limits": fees.limit,
    }
