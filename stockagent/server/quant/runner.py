"""回测入口：单次回测、多策略/多标的对比、参数寻优（含样本外检验）。"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta

import numpy as np

from ...data import service as ds
from ...data.http import DataError
from ...markets import CURRENCY, MARKET_NAMES, MARKET_TZ, Symbol, default_rules
from . import engine, metrics, records
from .strategies import (STRATEGIES, StrategyError, compute_target, describe, normalize_params,
                         warmup_bars)

MAX_VARIANTS = 12
MAX_GRID = 240


class BacktestError(ValueError):
    """回测参数或数据有问题（提示信息可直接给用户看）。"""


@dataclass
class BacktestSpec:
    symbol: str
    strategy: str = "ma_cross"
    params: dict = field(default_factory=dict)
    start: date | None = None
    end: date | None = None
    initial_capital: float | None = None      # 不填则按"约 10 手"自动取整
    execution: str = "next_open"
    stop_loss_pct: float | None = None
    take_profit_pct: float | None = None
    trailing_stop_pct: float | None = None
    slippage_pct: float = 0.05
    commission_rate_pct: float | None = None  # 覆盖默认佣金比例（百分数，0.025 表示万 2.5）
    lot_size: int | None = None
    risk_free_pct: float = 2.0
    label: str | None = None


def _as_date(v) -> date | None:
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        raise BacktestError(f"日期格式应为 YYYY-MM-DD，收到 {v!r}") from None


def _pct_arg(v, name: str, lo: float, hi: float) -> float | None:
    if v is None or v == "":
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise BacktestError(f"{name} 应为数字") from None
    if x == 0:
        return None
    if not lo <= x <= hi:
        raise BacktestError(f"{name} 应在 {lo:g}% ~ {hi:g}% 之间")
    return x / 100.0


def _nice_capital(x: float) -> float:
    if x <= 0:
        return 100_000.0
    k = 10 ** (math.floor(math.log10(x)) - 1)
    return float(math.ceil(x / k) * k)


@dataclass
class _Prepared:
    sym: Symbol
    name: str
    hist: ds.History
    i0: int
    i1: int
    cfg: engine.EngineConfig
    capital_auto: bool
    notes: list[str]


def _prepare(spec: BacktestSpec, warmup: int) -> _Prepared:
    try:
        sym = ds.resolve(spec.symbol)
    except (ValueError, DataError) as exc:
        raise BacktestError(str(exc)) from None
    today = datetime.now(MARKET_TZ[sym.market]).date()
    end = _as_date(spec.end) or today
    start = _as_date(spec.start) or (end - timedelta(days=365 * 3))
    if start >= end:
        raise BacktestError("开始日期必须早于结束日期")
    if spec.execution not in ("next_open", "close"):
        raise BacktestError("execution 只能是 next_open（次日开盘成交）或 close（当日收盘成交）")
    try:
        hist = ds.get_history(sym, start, end, warmup_days=warmup)
    except DataError as exc:
        raise BacktestError(str(exc)) from None
    # 只用定下来的日 K，和策略信号、选股的技术条件一个规矩（ds.complete_bars）：今天这根还没定下来
    # （交易时段、午休，或者刚收盘、收盘价和成交量还在更新）就不算，回测截至上一个交易日收盘。
    # 以前盘中跑回测会把这一根算进去：终点按现价算，收盘前再跑数就变了；和信号页同一时刻说的状态对不上；
    # 按收盘价成交时，还可能多出一笔到收盘就不成立的成交。
    kept, dropped = ds.complete_bars(hist.df, sym.market)
    last_final = kept["date"].iloc[-1].date() if dropped and len(kept) else None
    if last_final is not None:                      # 除权除息也截到这一天，和 get_history 按 end 截的结果一样
        hist = replace(hist, df=kept, events=[e for e in hist.events if e["date"] <= last_final.isoformat()])
    df = hist.df
    idx = np.flatnonzero((df["date"] >= np.datetime64(start)).to_numpy())
    if len(idx) == 0:
        raise BacktestError(f"{sym.canonical} 在 {start} 之后没有行情数据")
    i0, i1 = int(idx[0]), len(df) - 1
    if i1 - i0 + 1 < 20:
        raise BacktestError(f"回测区间内只有 {i1 - i0 + 1} 个交易日，至少需要 20 个")

    name, lot = sym.canonical, spec.lot_size
    try:
        q = ds.get_quote(sym)
        name = q.get("name") or name
        lot = lot or q.get("lot_size")
    except DataError:
        pass
    if sym.kind == "index":
        lot = spec.lot_size or 1
    rules = default_rules(sym, int(lot) if lot else None)
    if spec.commission_rate_pct is not None:
        rate = float(spec.commission_rate_pct) / 100.0
        if not 0 <= rate <= 0.01:
            raise BacktestError("佣金比例应在 0% ~ 1% 之间（0.025 表示万分之 2.5）")
        rules = replace(rules, commission_rate=rate)
    if sym.kind == "index":
        rules = replace(rules, has_price_limit=False)

    notes: list[str] = []
    if last_final is not None:
        notes.append(f"今天的日 K 还没定下来（交易时段，或者刚收盘、收盘价和成交量还在更新），不算；"
                     f"回测截至 {last_final} 收盘，今天这根定下来以后再跑才会算进去。")
    capital_auto = spec.initial_capital is None
    if capital_auto:
        one_lot = float(df["raw_close"].iloc[i0:i1 + 1].max()) * rules.lot_size
        capital = max(100_000.0, _nice_capital(one_lot * 10))
    else:
        try:
            capital = float(spec.initial_capital)
        except (TypeError, ValueError):
            raise BacktestError("初始资金应为数字") from None
        if not 1_000 <= capital <= 1e11:
            raise BacktestError("初始资金应在 1 千 到 1000 亿之间")
    slip = float(spec.slippage_pct or 0) / 100.0
    if not 0 <= slip <= 0.05:
        raise BacktestError("滑点应在 0% ~ 5% 之间")
    cfg = engine.EngineConfig(
        rules=rules, initial_capital=capital, execution=spec.execution, slippage=slip,
        stop_loss=_pct_arg(spec.stop_loss_pct, "止损比例", 0.1, 90),
        take_profit=_pct_arg(spec.take_profit_pct, "止盈比例", 0.1, 1000),
        trailing_stop=_pct_arg(spec.trailing_stop_pct, "移动止损比例", 0.1, 90),
    )
    first = df["date"].iloc[i0].date()
    if (first - start).days > 10:
        notes.append(f"该标的最早的行情从 {first} 开始，回测区间已相应缩短")
    if hist.quality == "vendor":
        notes.append("复权因子推导不稳定，本次使用数据源的前复权价，早期收益可能有偏差")
    elif hist.quality == "raw" and sym.kind != "index":
        notes.append("未取到复权数据，使用未复权价格；区间内若有分红/拆股，结果会失真")
    if sym.kind == "index":
        notes.append("指数不能直接交易，结果仅作为走势参考")
    return _Prepared(sym, name, hist, i0, i1, cfg, capital_auto, notes)


def _simulate(prep: _Prepared, strategy: str, params: dict, i0: int | None = None, i1: int | None = None,
              risk_free: float = 0.02):
    i0 = prep.i0 if i0 is None else i0
    i1 = prep.i1 if i1 is None else i1
    target = compute_target(strategy, params, prep.hist.df, i0)
    res = engine.run(prep.hist.df, target, prep.cfg, i0, i1)
    m = metrics.compute(res.dates, res.equity, res.benchmark, res.position, res.trades,
                        prep.cfg.initial_capital, prep.cfg.rules.periods_per_year, risk_free)
    m["orders"] = len(res.fills)          # 成交笔数（网格这类一直有仓位的策略，"交易"只算 1 笔）
    return res, m


def _settings(prep: _Prepared, spec: BacktestSpec) -> dict:
    cfg = prep.cfg
    return {
        "initial_capital": cfg.initial_capital,
        "capital_auto": prep.capital_auto,
        "currency": CURRENCY[prep.sym.market],
        "execution": cfg.execution,
        "execution_text": "信号次日开盘价成交" if cfg.execution == "next_open" else "信号当日收盘价成交",
        "slippage_pct": round(cfg.slippage * 100, 4),
        "stop_loss_pct": round(cfg.stop_loss * 100, 2) if cfg.stop_loss else None,
        "take_profit_pct": round(cfg.take_profit * 100, 2) if cfg.take_profit else None,
        "trailing_stop_pct": round(cfg.trailing_stop * 100, 2) if cfg.trailing_stop else None,
        "risk_free_pct": spec.risk_free_pct,
        "rules": cfg.rules.describe(),
    }


def _run_notes(prep: _Prepared, res: engine.EngineResult, m: dict) -> list[str]:
    notes = list(prep.notes)
    cur = CURRENCY[prep.sym.market]
    if not res.fills and res.unaffordable:
        notes.append(f"初始资金 {prep.cfg.initial_capital:,.0f} {cur} 不够买入一手（{prep.cfg.rules.lot_size} 股），"
                     "整个区间没有成交，请调高初始资金")
    elif not res.fills:
        notes.append("回测区间内策略没有发出过买入信号")
    if res.blocked_buys:
        notes.append(f"有 {res.blocked_buys} 次因涨停无法买入，已顺延")
    if res.blocked_sells:
        notes.append(f"有 {res.blocked_sells} 次因跌停无法卖出，已顺延")
    if m.get("closed_trades", 0) and m["closed_trades"] < 5:
        notes.append(f"只完成了 {m['closed_trades']} 笔交易，样本太少，胜率等统计不具代表性")
    if prep.capital_auto and prep.cfg.initial_capital > 100_000:
        notes.append(f"未指定初始资金，按约 10 手的规模取 {prep.cfg.initial_capital:,.0f} {cur}")
    return notes


def _package(prep: _Prepared, spec: BacktestSpec, res: engine.EngineResult, m: dict, strategy: dict,
             label: str, events: list[dict] | None = None) -> dict:
    """把一次撮合的结果整理成网页和工具共用的形状（含逐日净值，供画图）。"""
    dd = metrics.drawdown_series(res.equity, prep.cfg.initial_capital)
    return {
        "type": "backtest",
        "symbol": prep.sym.canonical, "name": prep.name,
        "market": prep.sym.market, "market_name": MARKET_NAMES[prep.sym.market], "kind": prep.sym.kind,
        "label": label,
        "strategy": strategy,
        "period": {"start": res.dates[0], "end": res.dates[-1], "bars": len(res.dates)},
        "settings": _settings(prep, spec),
        "metrics": m,
        "yearly": metrics.yearly_returns(res.dates, res.equity, res.benchmark, prep.cfg.initial_capital),
        "trades": res.trades,
        "fills": res.fills,
        "fees": res.fees,
        "events": prep.hist.events if events is None else events,
        "notes": _run_notes(prep, res, m),
        "series": {
            "dates": res.dates,
            "equity": np.round(res.equity, 2).tolist(),
            "benchmark": np.round(res.benchmark, 2).tolist(),
            "drawdown_pct": np.round(dd * 100, 2).tolist(),
            "position_pct": np.round(res.position * 100, 1).tolist(),
            "close": np.round(res.close, 4).tolist(),
        },
    }


def _trial(prep: _Prepared, spec: BacktestSpec, strategy: str, params: dict, sharpe, part: str | None = None,
           ratio: float | None = None) -> dict:
    """算过的一组（records.trial）：自定义条件的表达式算策略本身，别的参数是可调的数。"""
    strat = STRATEGIES[strategy]
    texts = {p.name: params.get(p.name) for p in strat.params if p.type == "expr"}
    return records.trial(prep.sym.canonical, prep.name, strategy, strat.title, texts, params, records.settings_key(spec),
                         sharpe, part, ratio)


def run_backtest(spec: BacktestSpec) -> dict:
    """单次回测，返回完整结果（含逐日净值，供画图）。provenance 里的 trials、targets 由 records.attach 记账时换掉。"""
    try:
        params = normalize_params(spec.strategy, spec.params)
        prep = _prepare(spec, warmup_bars(spec.strategy, params))
        res, m = _simulate(prep, spec.strategy, params, risk_free=spec.risk_free_pct / 100.0)
    except StrategyError as exc:
        raise BacktestError(str(exc)) from None
    strat = STRATEGIES[spec.strategy]
    out = _package(prep, spec, res, m,
                   {"name": strat.name, "title": strat.title, "params": params,
                    "description": describe(spec.strategy, params)},
                   spec.label or describe(spec.strategy, params))
    t = _trial(prep, spec, spec.strategy, params, m.get("sharpe"))
    out["provenance"] = {"data": [records.fingerprint(prep)], "trials": [t],
                         "targets": [records.target(t, "", res.equity, prep.cfg.initial_capital,
                                                    prep.cfg.rules.periods_per_year, spec.risk_free_pct / 100.0)]}
    return out


_KEY_METRICS = ("total_return_pct", "annual_return_pct", "max_drawdown_pct", "sharpe", "annual_volatility_pct",
                "trades", "orders", "win_rate_pct", "exposure_pct", "excess_return_pct")


def summarize(result: dict, max_trades: int = 6) -> dict:
    """给大模型看的精简版：去掉逐日序列，只保留指标和少量交易明细。"""
    trades = result["trades"]
    shown = trades if len(trades) <= max_trades else trades[:max_trades // 2] + trades[-(max_trades // 2):]
    out = {k: result[k] for k in ("symbol", "name", "market_name", "label", "period", "settings",
                                  "metrics", "yearly", "fees", "notes")}
    out["strategy"] = {k: result["strategy"][k] for k in ("name", "params", "description")}
    out["trades_sample"] = [{k: t[k] for k in ("entry_date", "exit_date", "return_pct", "bars", "exit_reason")}
                            for t in shown]
    if len(trades) > len(shown):
        out["trades_omitted"] = len(trades) - len(shown)
    if result.get("events"):
        out["corporate_actions_adjusted"] = len(result["events"])
    return out


def compare(symbols: list[str], variants: list[dict], common: dict | None = None) -> dict:
    """多策略 × 多标的对比。variants: [{strategy, params?, label?, stop_loss_pct?...}]"""
    symbols = [s for s in (symbols or []) if s]
    variants = variants or []
    if not symbols:
        raise BacktestError("至少需要一个股票代码")
    if not variants:
        raise BacktestError("至少需要一个策略方案")
    if len(symbols) * len(variants) > MAX_VARIANTS:
        raise BacktestError(f"一次最多对比 {MAX_VARIANTS} 个组合（股票数 × 策略数）")
    common = dict(common or {})
    # 方案里已经有"买入持有"时，它本身就是参照线，不再另画一条不计费用的基准
    has_buy_hold = any(v.get("strategy") == "buy_hold" for v in variants)
    rows, curves, errors = [], [], []
    data, trials, targets = [], [], []
    dates: list[str] | None = None
    for s in symbols:
        capital = common.get("initial_capital")
        for v in variants:
            fields = {**common, **{k: v[k] for k in v if k not in ("strategy", "params", "label")}}
            if fields.get("initial_capital") is None:
                fields["initial_capital"] = capital
            try:
                spec = BacktestSpec(symbol=s, strategy=v.get("strategy", ""), params=v.get("params") or {},
                                    label=v.get("label"), **fields)
                r = run_backtest(spec)
            except (BacktestError, TypeError) as exc:
                errors.append({"symbol": s, "strategy": v.get("strategy"), "error": str(exc)})
                continue
            capital = capital or r["settings"]["initial_capital"]   # 同一标的各方案用同样的资金
            prov = r["provenance"]
            data += [d for d in prov["data"] if d not in data]      # 每只一份（同一只各方案的区间一样，摘要也一样）
            trials += prov["trials"]
            targets += [dict(tg, label=r["label"], name=r["name"]) for tg in prov["targets"]]
            m = r["metrics"]
            rows.append({"symbol": r["symbol"], "name": r["name"], "label": r["label"],
                         "strategy": r["strategy"]["name"], "params": r["strategy"]["params"],
                         **{k: m.get(k) for k in _KEY_METRICS},
                         "benchmark_return_pct": m["benchmark"]["total_return_pct"],
                         "notes": r["notes"]})
            if len(symbols) == 1:
                init = r["settings"]["initial_capital"]
                if dates is None:
                    dates = r["series"]["dates"]
                    if not has_buy_hold:
                        curves.append({"label": "买入持有（不计费用）", "benchmark": True,
                                       "values": [round(x / init, 4) for x in r["series"]["benchmark"]]})
                if r["series"]["dates"] == dates:
                    curve = {"label": r["label"], "values": [round(x / init, 4) for x in r["series"]["equity"]]}
                    if r["strategy"]["name"] == "buy_hold":
                        curve["benchmark"] = True
                    curves.append(curve)
    if not rows:
        raise BacktestError("所有组合都运行失败：" + "；".join(e["error"] for e in errors[:3]))
    many = len({r["symbol"] for r in rows}) > 1
    for tg in targets:                                  # 几只股票一起比时，折算夏普那句带上股票名
        name = tg.pop("name")
        if many:
            tg["label"] = f"{name} {tg['label']}"
    return {"type": "compare", "rows": rows, "errors": errors,
            "series": {"dates": dates, "curves": curves} if dates else None,
            "period": {"start": dates[0], "end": dates[-1]} if dates else None,
            "provenance": {"data": data, "trials": trials, "targets": targets}}


def optimize(symbol: str, strategy: str, grid: dict[str, list], fixed_params: dict | None = None,
             objective: str = "sharpe", train_ratio: float = 0.7, top_n: int = 5,
             common: dict | None = None) -> dict:
    """网格寻优：在前一段（样本内）选参数，在后一段（样本外）检验，提示过拟合风险。"""
    objectives = {"sharpe": "sharpe", "return": "total_return_pct", "calmar": "calmar"}
    if objective not in objectives:
        raise BacktestError(f"objective 只能是 {list(objectives)}")
    if not 0.4 <= train_ratio <= 0.9:
        raise BacktestError("train_ratio 应在 0.4 ~ 0.9 之间")
    if not grid:
        raise BacktestError("请给出要搜索的参数及候选值，例如 {\"fast\": [5, 10], \"slow\": [20, 30, 60]}")
    names = list(grid)
    for k in names:
        if not isinstance(grid[k], (list, tuple)) or not grid[k]:
            raise BacktestError(f"参数 {k} 的候选值应为非空列表")
    combos = list(itertools.product(*[grid[k] for k in names]))
    if len(combos) > MAX_GRID:
        raise BacktestError(f"参数组合有 {len(combos)} 个，超过上限 {MAX_GRID}，请缩小搜索范围")
    fixed = dict(fixed_params or {})
    candidates, skipped = [], 0
    for combo in combos:
        try:
            candidates.append(normalize_params(strategy, {**fixed, **dict(zip(names, combo))}))
        except StrategyError as exc:
            if strategy not in STRATEGIES or len(combos) == 1:
                raise BacktestError(str(exc)) from None
            skipped += 1
    if not candidates:
        raise BacktestError("没有合法的参数组合，请检查候选值")
    spec = BacktestSpec(symbol=symbol, strategy=strategy, **(common or {}))
    try:
        prep = _prepare(spec, max(warmup_bars(strategy, p) for p in candidates))
    except StrategyError as exc:
        raise BacktestError(str(exc)) from None
    n = prep.i1 - prep.i0 + 1
    split = prep.i0 + int(n * train_ratio)
    if split - prep.i0 < 60 or prep.i1 - split + 1 < 20:
        raise BacktestError("区间太短，无法切分出足够长的样本内/样本外，请拉长回测区间")
    rf = spec.risk_free_pct / 100.0
    key = objectives[objective]
    scored, trials = [], []
    for p in candidates:
        try:
            res, m = _simulate(prep, strategy, p, prep.i0, split - 1, rf)
        except StrategyError:
            skipped += 1
            continue
        t = _trial(prep, spec, strategy, p, m.get("sharpe"), "in", train_ratio)
        trials.append(t)                                      # 算过就算试过一组（没成交、没排上的也算）
        score = m.get(key)
        if score is None or not res.fills:
            continue
        scored.append((score, p, m, res, t))
    if not scored:
        raise BacktestError("所有参数组合在样本内都没有产生交易，无法寻优")
    scored.sort(key=lambda x: x[0], reverse=True)
    dates = prep.hist.df["date"].dt.strftime("%Y-%m-%d").tolist()
    # 排序用的指标（卡玛不在 _KEY_METRICS 里）也放进结果行：页面看得到排序依据，下面的过拟合提醒也要用它
    shown = _KEY_METRICS if key in _KEY_METRICS else _KEY_METRICS + (key,)
    rows = []
    for score, p, m_in, _, _ in scored[:max(1, min(top_n, 10))]:
        _, m_out = _simulate(prep, strategy, p, split, prep.i1, rf)
        trials.append(_trial(prep, spec, strategy, p, m_out.get("sharpe"), "out", train_ratio))
        rows.append({
            "params": {k: p[k] for k in names},
            "label": describe(strategy, p),
            "in_sample": {k: m_in.get(k) for k in shown},
            "out_of_sample": {k: m_out.get(k) for k in shown},
        })
    _, m_bh_in = _simulate(prep, "buy_hold", {}, prep.i0, split - 1, rf)
    _, m_bh_out = _simulate(prep, "buy_hold", {}, split, prep.i1, rf)
    best = rows[0]
    oos = best["out_of_sample"].get(key)
    best_target = records.target(scored[0][4], "样本内排第一的那组", scored[0][3].equity, prep.cfg.initial_capital,
                                 prep.cfg.rules.periods_per_year, rf)
    return {
        "type": "optimize",
        "symbol": prep.sym.canonical, "name": prep.name, "strategy": strategy, "objective": objective,
        "in_sample_period": {"start": dates[prep.i0], "end": dates[split - 1]},
        "out_of_sample_period": {"start": dates[split], "end": dates[prep.i1]},
        "tested": len(scored), "skipped_invalid": skipped,
        "top": rows,
        "buy_hold": {"in_sample_return_pct": m_bh_in["benchmark"]["total_return_pct"],
                     "out_of_sample_return_pct": m_bh_out["benchmark"]["total_return_pct"]},
        "settings": _settings(prep, spec),
        "notes": prep.notes + [
            f"共测试 {len(scored)} 组参数，按样本内{ {'sharpe': '夏普比率', 'return': '总收益', 'calmar': '卡玛比率'}[objective] }排序。",
            "样本内最优往往带有过拟合成分，请以样本外表现为准；"
            + ("本次最优参数在样本外明显变差，过拟合迹象较强。" if oos is not None and score_drop(best, key) else
               "即使样本外表现尚可，也只代表历史，不代表未来。"),
        ],
        "provenance": {"data": [records.fingerprint(prep)], "trials": trials, "targets": [best_target]},
    }


def score_drop(row: dict, key: str) -> bool:
    a, b = row["in_sample"].get(key), row["out_of_sample"].get(key)
    if a is None or b is None:
        return False
    return b < a * 0.5 if a > 0 else b < a
