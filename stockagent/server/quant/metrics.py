"""绩效指标。百分比类指标统一以"百分数"表示（12.3 表示 12.3%）。"""

from __future__ import annotations

from datetime import date

import numpy as np


def _pct(x: float | None, digits: int = 2) -> float | None:
    if x is None or not np.isfinite(x):
        return None
    return round(float(x) * 100, digits)


def _num(x: float | None, digits: int = 2) -> float | None:
    if x is None or not np.isfinite(x):
        return None
    return round(float(x), digits)


def drawdown_series(equity: np.ndarray, initial: float) -> np.ndarray:
    """逐日回撤（小数，<=0）。以初始资金为第一个高点。"""
    peak = np.maximum.accumulate(np.concatenate([[initial], equity]))[1:]
    return equity / peak - 1.0


def curve_stats(dates: list[str], equity: np.ndarray, initial: float, periods_per_year: int,
                risk_free: float = 0.02) -> dict:
    """一条净值曲线的收益/风险指标。"""
    n = len(equity)
    full = np.concatenate([[initial], equity])
    rets = full[1:] / full[:-1] - 1.0
    total = equity[-1] / initial - 1.0
    days = max((date.fromisoformat(dates[-1]) - date.fromisoformat(dates[0])).days, 1)
    years = days / 365.25
    cagr = (equity[-1] / initial) ** (1 / years) - 1 if n >= 20 and equity[-1] > 0 else None
    sd = float(rets.std(ddof=1)) if n > 2 else 0.0
    vol = sd * np.sqrt(periods_per_year)
    rf_daily = risk_free / periods_per_year
    sharpe = (float(rets.mean()) - rf_daily) / sd * np.sqrt(periods_per_year) if sd > 1e-12 and n >= 20 else None
    downside = np.minimum(rets - rf_daily, 0.0)
    dd_dev = float(np.sqrt((downside ** 2).mean())) if n > 2 else 0.0
    sortino = (float(rets.mean()) - rf_daily) / dd_dev * np.sqrt(periods_per_year) if dd_dev > 1e-12 and n >= 20 else None

    dd = drawdown_series(equity, initial)
    trough = int(np.argmin(dd))
    mdd = float(dd[trough])
    peak_idx = int(np.argmax(full[:trough + 2])) - 1          # -1 表示起点（初始资金）
    recover = None
    if mdd < 0:
        peak_val = full[peak_idx + 1]
        after = np.flatnonzero(equity[trough:] >= peak_val - 1e-9)
        recover = dates[trough + int(after[0])] if len(after) else None
    calmar = cagr / abs(mdd) if cagr is not None and mdd < -1e-9 else None
    return {
        "total_return_pct": _pct(total),
        "annual_return_pct": _pct(cagr),
        "annual_volatility_pct": _pct(vol),
        "sharpe": _num(sharpe),
        "sortino": _num(sortino),
        "max_drawdown_pct": _pct(mdd),
        "max_drawdown_peak": dates[peak_idx] if peak_idx >= 0 else dates[0],
        "max_drawdown_trough": dates[trough],
        "max_drawdown_recovered": recover,
        "calmar": _num(calmar),
        "final_equity": _num(equity[-1]),
    }


def trade_stats(trades: list[dict]) -> dict:
    closed = [t for t in trades if not t.get("open")]
    wins = [t for t in closed if t["pnl"] > 0]
    losses = [t for t in closed if t["pnl"] <= 0]
    gross_win = sum(t["pnl"] for t in wins)
    gross_loss = -sum(t["pnl"] for t in losses)
    avg_win = float(np.mean([t["return_pct"] for t in wins])) if wins else None
    avg_loss = float(np.mean([t["return_pct"] for t in losses])) if losses else None
    streak = worst_streak = 0
    for t in closed:
        streak = streak + 1 if t["pnl"] <= 0 else 0
        worst_streak = max(worst_streak, streak)
    return {
        "trades": len(trades),
        "closed_trades": len(closed),
        "open_position": any(t.get("open") for t in trades),
        "win_rate_pct": round(len(wins) / len(closed) * 100, 1) if closed else None,
        "avg_win_pct": _num(avg_win),
        "avg_loss_pct": _num(avg_loss),
        "payoff_ratio": _num(avg_win / abs(avg_loss)) if avg_win and avg_loss else None,
        "profit_factor": _num(gross_win / gross_loss) if gross_loss > 1e-9 else None,
        "avg_bars_held": _num(float(np.mean([t["bars"] for t in closed])), 1) if closed else None,
        "best_trade_pct": _num(max((t["return_pct"] for t in closed), default=None)) if closed else None,
        "worst_trade_pct": _num(min((t["return_pct"] for t in closed), default=None)) if closed else None,
        "max_consecutive_losses": worst_streak,
    }


def yearly_returns(dates: list[str], equity: np.ndarray, benchmark: np.ndarray, initial: float) -> list[dict]:
    out = []
    prev_e, prev_b = initial, initial
    year = dates[0][:4]
    for i, d in enumerate(dates):
        last = i == len(dates) - 1
        if last or dates[i + 1][:4] != year:
            out.append({"year": year, "strategy_pct": _pct(equity[i] / prev_e - 1),
                        "benchmark_pct": _pct(benchmark[i] / prev_b - 1)})
            prev_e, prev_b = equity[i], benchmark[i]
            if not last:
                year = dates[i + 1][:4]
    return out


def compute(dates: list[str], equity: np.ndarray, benchmark: np.ndarray, position: np.ndarray,
            trades: list[dict], initial: float, periods_per_year: int, risk_free: float = 0.02) -> dict:
    strat = curve_stats(dates, equity, initial, periods_per_year, risk_free)
    bench = curve_stats(dates, benchmark, initial, periods_per_year, risk_free)
    out = dict(strat)
    out.update(trade_stats(trades))
    out["exposure_pct"] = round(float((position > 0.01).mean()) * 100, 1)
    out["benchmark"] = {k: bench[k] for k in ("total_return_pct", "annual_return_pct", "annual_volatility_pct",
                                              "sharpe", "max_drawdown_pct")}
    if strat["total_return_pct"] is not None and bench["total_return_pct"] is not None:
        out["excess_return_pct"] = round(strat["total_return_pct"] - bench["total_return_pct"], 2)
    return out
