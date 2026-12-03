"""策略信号：按内置买卖策略的规则，一只股票（或自选股）现在处在什么状态。

和回测走同一条代码路径：`runner._prepare` 取数、定区间和成本，`strategies.compute_target` 算目标仓位，
回测摘要用 `runner._simulate`。所以这里说的"现在的状态"，就是回测页上同一只股票、同一组参数、
截止到同一天的目标仓位序列的最后一个值（`tests/test_signals.py` 逐位核对）。

要知道的几件事：

- **只用完整的日 K**。腾讯的日线在交易时段（以及午休、开盘前的集合竞价）会带上今天还没走完的那根，
  拿它算，盘中会来回跳。所以这时去掉今天这根（`ds.complete_bars`），状态截至上一个交易日收盘，结果里
  `intraday` 为真。收盘以后还要再过一段（港股的收市竞价、A 股的盘后固定价格交易、数据源更新，
  见 `markets.DAY_BAR_FINAL`），今天这根才算数。
- **状态是"收盘后按规则应有的仓位"，不是成交**。回测默认在下一个交易日开盘成交，所以"转为持有"的日期是
  出信号的那天，不是买入的那天，文字里也不写"某日买入"。
- **区间和回测页的默认一样**：最近一根完整日 K 往前 3 年，默认成本和成交方式。"从哪天开始"只在这个区间里找，
  区间里一直没变过，就说"至少从区间开头起"。
- **预热**：取数时按 `warmup_bars` 留够历史。上市太晚、K 线不够预热的，不出信号——开头那段的状态是指标还没算出来
  造成的，不是规则的结果。
- **不出信号的策略**：网格（`grid`）的仓位取决于从哪天的价格算起，没有唯一的"现在的状态"；买入持有一直是持有；
  自定义条件（`custom`）要带上买卖条件才能算，看全部策略时跳过。
- 自选股总览逐只顺序取 K 线（走现有缓存），个别股票失败放进 `errors`，不让整个接口失败。
"""

from __future__ import annotations

import json
import math
import time
from datetime import date, datetime, timedelta

import numpy as np

from ..data import service as ds
from ..data.http import DataError
from ..markets import CURRENCY, MARKET_TZ, Symbol, SymbolError, market_status
from . import runner
from .strategies import STRATEGIES, StrategyError, compute_target, describe, normalize_params, warmup_bars

YEARS = 3                  # 回测区间：最近一根完整日 K 往前 3 年（和回测页的默认一样）
MAX_PARAMS_LEN = 2000      # 查询参数里 params（JSON）的长度上限
WATCHLIST_MAX = 60         # 自选股总览最多算几只（逐只顺序取 K 线）

NO_SIGNAL = {
    "buy_hold": "买入持有一直是持有，不用看信号；每个策略的历史回测里都附了同一段行情的买入持有作对照。",
    "grid": "网格交易的仓位取决于从哪天的价格算起（基准价），没有唯一的「现在的状态」，所以不出信号；要看它请用回测。",
}
NEEDS_PARAMS = {
    "custom": "自定义条件要写明买入和卖出条件才能算；单独查这个策略时带上 params（buy_when、sell_when）。",
}

DISCLAIMER = ("信号是按写明的规则、用已经收盘的日 K 机械地算出来的状态，不是投资建议，也不预测涨跌；"
              "「持有」「空仓」说的是这条规则在回测里应有的仓位，不是操作建议。策略是纪律，不是预测："
              "这个项目自己做过的研究里（35 种强化学习练法、38 个找规律的检验），没有一种办法稳定地跑赢一直拿着（买入持有），"
              "所以每个策略都附上了同一段行情里买入持有的结果。")
SIGNAL_DAY_NOTE = ("「转为持有」「转为空仓」的日期是收盘后按规则得出信号的那一天；"
                   "回测里按下一个交易日的开盘价成交，所以它不是买卖的日子。")
SMALL_SAMPLE = "历史回测只是这一只股票、这一段行情（近 3 年）上的结果；交易次数少的时候，跑赢还是跑输都说明不了什么。"

_EPS = 1e-6


class SignalError(ValueError):
    """请求或数据不够算信号（提示可以直接给用户看）。"""


# ---------------------------------------------------------------- 参数 ----

def parse_params(text: str | None) -> dict | None:
    """查询参数里的 params：JSON 对象，比如 {"fast": 5, "slow": 20}。"""
    if text is None or not str(text).strip():
        return None
    if len(text) > MAX_PARAMS_LEN:
        raise SignalError(f"params 太长（最多 {MAX_PARAMS_LEN} 个字符）")
    try:
        value = json.loads(text)
    except ValueError:
        value = None
    if not isinstance(value, dict):
        raise SignalError('params 应为 JSON 对象，例如 {"fast": 5, "slow": 20}')
    return value


def signal_strategies() -> list[str]:
    """看"全部策略"时出信号的那些（不含买入持有、网格、自定义条件）。"""
    return [n for n in STRATEGIES if n not in NO_SIGNAL and n not in NEEDS_PARAMS]


def _check_strategy(name) -> str:
    name = str(name or "").strip()
    if name not in STRATEGIES:
        raise SignalError(f"没有名为 {name!r} 的策略，可以看信号的有：{'、'.join(signal_strategies() + list(NEEDS_PARAMS))}")
    if name in NO_SIGNAL:
        raise SignalError(NO_SIGNAL[name])
    return name


def _normalize(name: str, params: dict | None) -> dict:
    try:
        return normalize_params(name, params)
    except StrategyError as exc:
        raise SignalError(str(exc)) from None
    except OverflowError:                      # int(float("inf")) 这类，normalize_params 没接住
        raise SignalError("参数里有不是有效数字的值") from None


# ---------------------------------------------------------------- 计算 ----

def _last_complete(sym: Symbol, warmup: int) -> tuple[date, bool]:
    """取一次日 K（之后各策略都走缓存），返回最近一根完整日 K 的日期，以及是否去掉了今天没走完的那根。"""
    today = datetime.now(MARKET_TZ[sym.market]).date()
    hist = ds.get_history(sym, today - timedelta(days=365 * YEARS + 30), warmup_days=warmup)
    df, dropped = ds.complete_bars(hist.df, sym.market)
    if not len(df):
        raise SignalError(f"{sym.canonical} 还没有一根完整的日 K")
    return df["date"].iloc[-1].date(), dropped


def _kind(pos: float) -> str:
    return "flat" if pos < _EPS else "hold" if pos > 1 - _EPS else "partial"


_STATE_TEXT = {"flat": "空仓", "hold": "持有", "partial": "部分持有"}


def _direction(before: float, after: float) -> tuple[str, str]:
    if before < _EPS:
        return "enter", "转为持有"
    if after < _EPS:
        return "exit", "转为空仓"
    return ("increase", "加仓") if after > before else ("decrease", "减仓")


def read_state(target: np.ndarray, dates: list[str], lo: int) -> dict:
    """从目标仓位序列读出现在的状态。只看下标 lo 及以后（lo 之前是预热、或者在回测区间之外）。"""
    t = np.round(np.asarray(target, dtype=float), 6)
    last = len(t) - 1
    lo = min(max(lo, 0), last)
    cur = float(t[last])
    kind = _kind(cur)
    window = t[lo:]
    moves = np.flatnonzero(np.abs(np.diff(window)) > _EPS)
    kinds = np.array([_kind(x) for x in window])
    flips = np.flatnonzero(kinds[1:] != kinds[:-1])
    since_at = lo + int(flips[-1]) + 1 if len(flips) else lo
    out = {
        "state": kind,
        "state_text": _STATE_TEXT[kind],
        "position_pct": round(cur * 100, 1),
        "since": dates[since_at],
        "since_known": bool(len(flips)),
        "bars": last - since_at,              # 从那天收盘到最近一根完整日 K，过了几个交易日（0 = 就是最近这根）
        "last_change": None,
        "changed_on_last_bar": False,
    }
    if len(moves):
        j = lo + int(moves[-1]) + 1
        code, text = _direction(float(t[j - 1]), float(t[j]))
        out["last_change"] = {"date": dates[j], "direction": code, "direction_text": text,
                              "from_pct": round(float(t[j - 1]) * 100, 1), "to_pct": round(float(t[j]) * 100, 1),
                              "bars_ago": last - j}
        out["changed_on_last_bar"] = j == last
    return out


def _sentence(label: str, st: dict, as_of: str) -> str:
    rule = f"按「{label}」"
    if st["state"] == "partial":
        now = f"现在是部分持有（{st['position_pct']:g}% 仓位）"
    else:
        now = f"现在是{st['state_text']}"
    if not st["since_known"]:
        text = f"{rule}，{now}，至少从 {st['since']}（回测区间的开头）起一直是{st['state_text']}"
    elif st["bars"] == 0:
        text = f"{rule}，{st['since']}（最近一根完整日 K）收盘后转为{st['state_text']}"
    else:
        text = f"{rule}，{now}：{st['since']} 收盘后转为{st['state_text']}，到 {as_of} 已经 {st['bars']} 个交易日"
    ch = st["last_change"]
    if st["state"] == "partial" and ch and ch["date"] != st["since"]:
        text += f"；最近一次变化是 {ch['date']} {ch['direction_text']}（{ch['from_pct']:g}% → {ch['to_pct']:g}%）"
    return text + "。"


def _backtest(m: dict) -> dict:
    b = m["benchmark"]
    return {
        "total_return_pct": m["total_return_pct"], "annual_return_pct": m["annual_return_pct"],
        "max_drawdown_pct": m["max_drawdown_pct"], "sharpe": m["sharpe"],
        "trades": m["trades"], "closed_trades": m["closed_trades"], "win_rate_pct": m["win_rate_pct"],
        "exposure_pct": m["exposure_pct"], "excess_return_pct": m.get("excess_return_pct"),
        "buy_hold": {"total_return_pct": b["total_return_pct"], "annual_return_pct": b["annual_return_pct"],
                     "max_drawdown_pct": b["max_drawdown_pct"], "sharpe": b["sharpe"]},
    }


def _evaluate(sym: Symbol, name: str, params: dict, as_of: date, with_backtest: bool) -> tuple[dict, runner._Prepared]:
    """一只股票、一个策略：和回测页同样的取数和区间，算出状态（和回测摘要）。"""
    warm = warmup_bars(name, params)
    spec = runner.BacktestSpec(symbol=sym.canonical, strategy=name, params=params,
                               start=as_of - timedelta(days=365 * YEARS), end=as_of)
    try:
        prep = runner._prepare(spec, warm)
        df = prep.hist.df
        if len(df) <= warm:
            raise SignalError(f"只有 {len(df)} 根完整的日 K，不够这个策略预热（按回测的规矩要 {warm} 根以上），没有给出信号")
        target = compute_target(name, params, df, prep.i0)
        sim = runner._simulate(prep, name, params, risk_free=spec.risk_free_pct / 100.0) if with_backtest else None
    except (StrategyError, runner.BacktestError) as exc:
        raise SignalError(str(exc)) from None
    dates = df["date"].dt.strftime("%Y-%m-%d").tolist()
    label = describe(name, params)
    st = read_state(target, dates, max(prep.i0, warm))
    out = {"name": name, "title": STRATEGIES[name].title, "description": label, "params": params, **st,
           "text": _sentence(label, st, dates[-1])}
    if sim is not None:
        res, m = sim
        out["backtest"] = _backtest(m)
        own = runner._run_notes(prep, res, m)[len(prep.notes):]
        out["notes"] = [n for n in own if not n.startswith("未指定初始资金")]
    return out, prep


def _top_notes(prep: runner._Prepared, intraday: bool, as_of: str) -> list[str]:
    notes = []
    if intraday:
        notes.append(f"今天的日 K 还没定下来（交易时段，或者刚收盘、收盘价和成交量还在更新），不算；"
                     f"下面的状态截至 {as_of} 收盘，今天这根定下来以后才会更新。")
    notes += prep.notes
    if prep.hist.note:
        notes.append(prep.hist.note)
    return notes


def for_symbol(symbol: str, strategy: str | None = None, params: dict | None = None) -> dict:
    """一只股票：全部能出信号的内置策略（或者指定的一个）现在的状态，加上近 3 年的历史回测摘要。"""
    started = time.time()
    if strategy:
        names = [_check_strategy(strategy)]
        chosen = {names[0]: _normalize(names[0], params)}
        skipped = []
    else:
        if params:
            raise SignalError("params 要和 strategy 一起给")
        names = signal_strategies()
        chosen = {n: _normalize(n, None) for n in names}
        skipped = [{"name": n, "title": STRATEGIES[n].title, "reason": why}
                   for n, why in {**NO_SIGNAL, **NEEDS_PARAMS}.items()]
    sym = ds.resolve(symbol)
    as_of, intraday = _last_complete(sym, max(warmup_bars(n, p) for n, p in chosen.items()))
    rows, errors, prep = [], [], None
    for n, p in chosen.items():
        try:
            row, prep_n = _evaluate(sym, n, p, as_of, with_backtest=True)
        except SignalError as exc:
            if strategy:                       # 只查一个策略时，出错就是整个请求出错
                raise
            errors.append({"name": n, "title": STRATEGIES[n].title, "error": str(exc)})
            continue
        prep = prep or prep_n
        rows.append(row)
    if prep is None:
        raise SignalError(errors[0]["error"] if errors else "没有算出任何信号")
    df = prep.hist.df
    i0, i1 = prep.i0, len(df) - 1
    return {
        "type": "signals",
        "symbol": sym.canonical, "name": prep.name, "market": sym.market, "kind": sym.kind,
        "currency": CURRENCY[sym.market], "tradable": sym.kind != "index",
        "as_of": as_of.isoformat(),
        "close": _num(df["raw_close"].iloc[-1]),
        "intraday": intraday,
        "market_status": market_status(sym.market),
        "period": {"start": df["date"].iloc[i0].strftime("%Y-%m-%d"), "end": as_of.isoformat(), "bars": i1 - i0 + 1},
        "settings": runner._settings(prep, runner.BacktestSpec(symbol=sym.canonical)),
        "strategies": rows,
        "skipped": skipped,
        "errors": errors,
        "notes": _top_notes(prep, intraday, as_of.isoformat()) + [SIGNAL_DAY_NOTE, SMALL_SAMPLE],
        "disclaimer": DISCLAIMER,
        "elapsed_ms": int((time.time() - started) * 1000),
    }


def for_watchlist(watchlist: list[dict], strategy: str, params: dict | None = None) -> dict:
    """自选股总览：一个策略下每只现在的状态、从哪天开始、最近一根日 K 有没有变化，附上行情。"""
    started = time.time()
    name = _check_strategy(strategy)
    params = _normalize(name, params)
    items_in = list(watchlist or [])
    notes = []
    if len(items_in) > WATCHLIST_MAX:
        notes.append(f"自选股有 {len(items_in)} 只，只算了前 {WATCHLIST_MAX} 只")
        items_in = items_in[:WATCHLIST_MAX]
    try:
        quotes = {q["symbol"]: q for q in ds.get_quotes([w["symbol"] for w in items_in])} if items_in else {}
    except DataError:
        quotes = {}
        notes.append("行情没有取到，下面只有信号")
    warm = warmup_bars(name, params)
    items, errors, intraday_any = [], [], False
    for w in items_in:
        try:
            sym = ds.resolve(w["symbol"])
            as_of, intraday = _last_complete(sym, warm)
            row, _ = _evaluate(sym, name, params, as_of, with_backtest=False)
        except (SignalError, SymbolError, DataError) as exc:
            errors.append({"symbol": w["symbol"], "name": w.get("name") or w["symbol"], "error": str(exc)})
            continue
        intraday_any |= intraday
        q = quotes.get(sym.canonical) or {}
        if q.get("error"):
            q = {}
        items.append({
            "symbol": sym.canonical, "name": q.get("name") or w.get("name") or sym.canonical,
            "market": sym.market, "kind": sym.kind, "tradable": sym.kind != "index",
            "currency": CURRENCY[sym.market], "price": q.get("price"), "change_pct": q.get("change_pct"),
            "quote_time": q.get("time"),
            "as_of": as_of.isoformat(), "intraday": intraday,
            **{k: row[k] for k in ("state", "state_text", "position_pct", "since", "since_known", "bars",
                                   "last_change", "changed_on_last_bar", "text")},
        })
    if intraday_any:
        notes.insert(0, "今天的日 K 还没定下来（交易时段，或者刚收盘、数据还在更新），不算；状态截至各自上一个交易日收盘。")
    if any(not i["tradable"] for i in items):
        notes.append("指数不能直接交易，它的信号只作走势参考。")
    counts = {k: sum(1 for i in items if i["state"] == k) for k in ("hold", "partial", "flat")}
    counts.update(total=len(items_in), changed_on_last_bar=sum(1 for i in items if i["changed_on_last_bar"]),
                  errors=len(errors))
    return {
        "type": "signal_overview",
        "strategy": {"name": name, "title": STRATEGIES[name].title, "description": describe(name, params),
                     "params": params},
        "items": items,
        "errors": errors,
        "counts": counts,
        "notes": notes + [SIGNAL_DAY_NOTE],
        "disclaimer": DISCLAIMER,
        "elapsed_ms": int((time.time() - started) * 1000),
    }


def _num(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return round(x, 4) if math.isfinite(x) else None
