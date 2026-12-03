"""这个项目自己加的三个买卖策略的评估（离线研究工具，网页和助手不调用）。

评估规则在跑之前写进了 docs/strategy-plan.md 第 11 节开头（2026-12-03 提交），这里照着做：

- 候选：chandelier（突破 + 吊灯止损）、vol_target（动量 + 波动率定仓）、trend_vote（三个周期表决），全用默认参数
  （文献里的常用值，没有在这些股票上调过）；
- 股票：rl_tune 里现成的 38 只；截止 END 的 10 年日线；默认成本、默认成交方式、默认初始资金；
  每只股票只取一次行情，所有策略用同一段行情、同样的初始资金；
- 对照：买入持有（计费用）和其余 9 个内置策略的默认参数；
- 不加进去的唯一情况：和同类的现有策略比，年化收益更低的、最大回撤更深的都超过三分之二（SAME_FAMILY）。

    .venv/bin/python -m stockagent.backtest.strategy_eval --cache <临时目录>/eval_basket.pkl --out <临时目录>/strategy_eval.json

会访问行情接口：每只股票取一次 10 年多的日线（不复权 2 页、复权 4~5 页）和一次行情快照。腾讯的复权接口取得太密
会被封一个多小时，所以每只之间停几秒；--cache 存下取到的行情，再出一次报告不用重新取。评估只跑一次，别反复跑。
"""

from __future__ import annotations

import argparse
import json
import os
import pickle
import statistics
import time
from datetime import date, datetime

import numpy as np

from . import rl_tune, runner
from .strategies import StrategyError, describe, normalize_params, warmup_bars

END = date(2026, 12, 2)
YEARS = 10
SYMBOLS = rl_tune._FIRST_TUNE + rl_tune._FIRST_HOLDOUT + rl_tune._FRESH
CANDIDATES = ("chandelier", "vol_target", "trend_vote")
BUILTINS = ("buy_hold", "ma_cross", "ma_trend", "macd", "rsi", "kdj", "bollinger", "donchian", "momentum", "grid")
SAME_FAMILY = {"chandelier": "donchian", "vol_target": "momentum", "trend_vote": "momentum"}
METRICS = ("total_return_pct", "annual_return_pct", "sharpe", "max_drawdown_pct", "exposure_pct", "trades")
RETRY_WAIT = 60.0          # 复权没做成（多半是数据源临时故障）时，等这么久再试一次
MAX_FAILS_IN_A_ROW = 3     # 连着这么多只都没取成（多半是复权接口把我们封了），后面的就不取了，免得一直撞


def strategies() -> tuple[str, ...]:
    return BUILTINS + CANDIDATES


def start_of(end: date) -> date:
    try:
        return end.replace(year=end.year - YEARS)
    except ValueError:                     # 2 月 29 日
        return end.replace(year=end.year - YEARS, day=28)


def _warmup() -> int:
    return max(warmup_bars(n, normalize_params(n, {})) for n in strategies())


# ---------------------------------------------------------------- 取数 ----

def load(symbols, end: date = END, cache: str | None = None, pause: float = 3.0, log=print) -> dict:
    """每只股票取一次行情（和回测页一样走 runner._prepare）。返回 {代码: 准备好的行情，或者取不到的原因（字符串）}。

    复权没做成（degraded）的不拿来算：等一会儿再试一次，还不行就照实记下，不拿别的股票顶替。
    """
    data: dict = {}
    if cache and os.path.exists(cache):
        with open(cache, "rb") as fh:
            stored = pickle.load(fh)
        if stored.get("end") == end.isoformat():
            data = dict(stored["data"])
    warm = _warmup()
    fetched = fails = 0
    for s in symbols:
        if s in data and not isinstance(data[s], str):
            continue
        if fails >= MAX_FAILS_IN_A_ROW:
            data[s] = f"没取：前面连着 {fails} 只没取成，停下了（数据源可能在限流）"
            continue
        if fetched and pause:
            time.sleep(pause)
        fetched += 1
        spec = runner.BacktestSpec(symbol=s, strategy="buy_hold", start=start_of(end), end=end)
        for attempt in range(2):
            try:
                prep = runner._prepare(spec, warm)
            except runner.BacktestError as exc:
                data[s] = f"取不到行情：{exc}"
                break
            if not prep.hist.degraded:
                data[s] = prep
                break
            data[s] = f"复权没做成（{prep.hist.quality}）：{prep.hist.note or '数据源临时故障'}"
            if attempt == 0:
                log(f"{s} 复权没做成，等 {RETRY_WAIT:g} 秒再试一次")
                time.sleep(RETRY_WAIT)
        fails = fails + 1 if isinstance(data[s], str) else 0
        log(f"{s}：{data[s] if isinstance(data[s], str) else '取到了'}")
    if cache and fetched:
        with open(cache, "wb") as fh:
            pickle.dump({"end": end.isoformat(), "data": data}, fh)
    return {s: data[s] for s in symbols}


# ---------------------------------------------------------------- 计算 ----

def _row(prep, name: str) -> dict:
    res, m = runner._simulate(prep, name, normalize_params(name, {}))
    return {**{k: m.get(k) for k in METRICS}, "orders": len(res.fills),
            "avg_position_pct": round(float(np.mean(res.position)) * 100, 1), "fees": res.fees}


def _lt(a, b) -> bool:
    return a is not None and b is not None and a < b


def _stats(values) -> dict:
    vals = [float(v) for v in values if v is not None]
    if not vals:
        return {"mean": None, "median": None, "n": 0}
    return {"mean": round(statistics.fmean(vals), 2), "median": round(statistics.median(vals), 2), "n": len(vals)}


def summarize(per: dict) -> dict:
    """每个策略：各项指标在这些股票上的平均数和中位数，以及有几只比买入持有年化高、回撤浅。"""
    out = {}
    for name in strategies():
        rows = [d["results"] for d in per.values() if name in d["results"]]
        s = {k: _stats(r[name][k] for r in rows) for k in METRICS + ("avg_position_pct", "orders")}
        paired = [(r[name], r["buy_hold"]) for r in rows if "buy_hold" in r]
        s["stocks"] = len(rows)
        s["higher_annual_than_buy_hold"] = sum(1 for a, b in paired if _lt(b["annual_return_pct"], a["annual_return_pct"]))
        s["shallower_drawdown_than_buy_hold"] = sum(1 for a, b in paired if _lt(b["max_drawdown_pct"], a["max_drawdown_pct"]))
        out[name] = s
    return out


def same_family(per: dict) -> dict:
    """事先定下的判定：和同类的现有策略比，年化收益更低的、最大回撤更深的都超过三分之二，才算「明显不如」。"""
    out = {}
    for cand, fam in SAME_FAMILY.items():
        pairs = [(d["results"][cand], d["results"][fam]) for d in per.values()
                 if cand in d["results"] and fam in d["results"]]
        counts = {}
        for key, label in (("annual_return_pct", "lower_annual_return"), ("max_drawdown_pct", "deeper_drawdown")):
            usable = [(c[key], f[key]) for c, f in pairs if c[key] is not None and f[key] is not None]
            counts[label] = {"count": sum(1 for c, f in usable if c < f), "of": len(usable)}
        worse = all(v["of"] and v["count"] * 3 > v["of"] * 2 for v in counts.values())
        out[cand] = {"compared_with": fam, **counts, "clearly_worse": worse}
    return out


def evaluate(data: dict) -> dict:
    per, errors = {}, []
    for s, prep in data.items():
        if isinstance(prep, str):
            errors.append({"symbol": s, "error": prep})
            continue
        rows = {}
        for name in strategies():
            try:
                rows[name] = _row(prep, name)
            except (StrategyError, runner.BacktestError, ValueError) as exc:
                errors.append({"symbol": s, "strategy": name, "error": str(exc)})
        df = prep.hist.df
        per[s] = {"name": prep.name, "market": prep.sym.market,
                  "start": df["date"].iloc[prep.i0].strftime("%Y-%m-%d"),
                  "end": df["date"].iloc[prep.i1].strftime("%Y-%m-%d"), "bars": prep.i1 - prep.i0 + 1,
                  "capital": prep.cfg.initial_capital, "quality": prep.hist.quality, "notes": list(prep.notes),
                  "results": rows}
    return {"per_symbol": per, "errors": errors, "summary": summarize(per), "same_family": same_family(per)}


# ---------------------------------------------------------------- 报告 ----

def _fmt(x, digits=1) -> str:
    return "—" if x is None else f"{x:.{digits}f}"


def report(result: dict) -> str:
    n = len(result["per_symbol"])
    lines = [f"{n} 只股票（另有 {len({e['symbol'] for e in result['errors'] if 'strategy' not in e})} 只没取到），"
             f"{result.get('start')} ~ {result.get('end')}；中位数（平均数）",
             "策略 | 年化% | 最大回撤% | 夏普 | 持仓时间% | 平均仓位% | 交易次数 | 年化高于买入持有 | 回撤浅于买入持有"]
    for name, s in result["summary"].items():
        def mm(k, d=1):
            return f"{_fmt(s[k]['median'], d)}（{_fmt(s[k]['mean'], d)}）"
        lines.append(f"{name} | {mm('annual_return_pct')} | {mm('max_drawdown_pct')} | {mm('sharpe', 2)} | "
                     f"{mm('exposure_pct')} | {mm('avg_position_pct')} | {mm('trades')} | "
                     f"{s['higher_annual_than_buy_hold']}/{s['stocks']} | {s['shallower_drawdown_than_buy_hold']}/{s['stocks']}")
    for cand, v in result["same_family"].items():
        a, d = v["lower_annual_return"], v["deeper_drawdown"]
        lines.append(f"{cand} 比 {v['compared_with']}：年化更低 {a['count']}/{a['of']}，回撤更深 {d['count']}/{d['of']}"
                     f" → {'明显不如，不加' if v['clearly_worse'] else '不算明显不如'}")
    for e in result["errors"]:
        lines.append(f"出错：{e['symbol']} {e.get('strategy', '')} {e['error']}")
    return "\n".join(lines)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="评估这个项目自己加的三个买卖策略（规则见 docs/strategy-plan.md 第 11 节开头）")
    ap.add_argument("--end", default=END.isoformat(), help="区间的最后一天（默认 2026-12-02，往前 10 年）")
    ap.add_argument("--cache", help="行情缓存文件（pickle），有就读、没有就取完存下来")
    ap.add_argument("--out", default="strategy_eval.json", help="完整结果写到哪个 JSON 文件")
    ap.add_argument("--pause", type=float, default=3.0, help="每取一只股票之间停几秒（复权接口取得密了会被封）")
    a = ap.parse_args(argv)
    end = date.fromisoformat(a.end)
    result = evaluate(load(SYMBOLS, end, a.cache, a.pause))
    result.update({
        "rules": "docs/strategy-plan.md 第 11 节开头「第 5 步的评估规则」",
        "start": start_of(end).isoformat(), "end": end.isoformat(), "symbols": list(SYMBOLS),
        "candidates": list(CANDIDATES), "builtins": list(BUILTINS),
        "params": {n: {"params": normalize_params(n, {}), "description": describe(n, normalize_params(n, {}))}
                   for n in strategies()},
        "generated_at": datetime.now().isoformat(timespec="seconds"),
    })
    with open(a.out, "w", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False, indent=1)
    print(report(result))
    print(f"完整结果：{a.out}")


if __name__ == "__main__":
    main()
