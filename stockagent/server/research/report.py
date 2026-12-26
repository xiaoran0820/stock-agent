"""组合回测的报告：一份结果分成这些部分（顺序照 Talyx 回测报告左边的目录）：
概要、净值和回撤、分期收益、滚动指标、仓位、交易、委托、各只股票、成本和容量、危机时段、设置。

口径
- 收益率都按每天收盘的总资产算；夏普、索提诺不减无风险利率；年化按市场的年交易日数（A 股 244、港股 246、美股 252）。
- 基准两条，都不算成本：买入持有（第一个成交日把钱平均分给当天能买的股票，之后不动）和等权（每次调仓都重新分平）。
- 危机时段：美股用 Talyx 列的几段（名字、起止日期照它的）；所有市场都另列买入持有基准自己最深的 5 次回撤。
- 容量是粗算：每笔委托占当天成交量的比例，按 95% 分位线性放大到 5% / 10%，不算冲击成本。
"""

from __future__ import annotations

import math

import numpy as np

from .common import day_str, num, nums

# Talyx 的危机时段（美股），2026-12-08 读的它的源码，名字译成中文
US_CRISES = (
    ("2018 年四季度下跌", "2018-10-03", "2018-12-24"),
    ("新冠暴跌", "2020-02-19", "2020-03-23"),
    ("2022 年加息", "2022-01-03", "2022-10-12"),
    ("2023 年地区银行危机", "2023-03-08", "2023-03-17"),
    ("2024 年 8 月日元套息交易平仓", "2024-07-16", "2024-08-05"),
    ("2025 年关税冲击", "2025-02-19", "2025-04-08"),
)
ROLLING_MIN = 60


# ---------------------------------------------------------------- 指标 ----

def daily(eq: np.ndarray) -> np.ndarray:
    eq = np.asarray(eq, dtype=float)
    with np.errstate(invalid="ignore", divide="ignore"):
        return eq[1:] / eq[:-1] - 1


def drawdown(eq: np.ndarray) -> np.ndarray:
    eq = np.asarray(eq, dtype=float)
    return eq / np.maximum.accumulate(eq) - 1


def sharpe(r: np.ndarray, ppy: int) -> float | None:
    r = r[np.isfinite(r)]
    if len(r) < 3:
        return None
    sd = float(r.std(ddof=1))
    return float(r.mean()) / sd * math.sqrt(ppy) if sd > 0 else None


def curve_stats(eq: np.ndarray, dates: list[str], ppy: int) -> dict:
    """一条净值的常用指标。eq 第一个值是起点。"""
    eq = np.asarray(eq, dtype=float)
    r = daily(eq)
    n = len(r)
    out = {"total_return": num(eq[-1] / eq[0] - 1), "days": n}
    years = n / ppy
    out["annual_return"] = num((eq[-1] / eq[0]) ** (1 / years) - 1) if years >= 0.25 and eq[-1] > 0 else None
    sd = float(r.std(ddof=1)) if n > 2 else 0.0
    out["annual_vol"] = num(sd * math.sqrt(ppy)) if n > 2 else None
    out["sharpe"] = num(sharpe(r, ppy), 3)
    down = np.sqrt(np.mean(np.minimum(r, 0.0) ** 2)) if n else 0.0
    out["sortino"] = num(float(r.mean()) / down * math.sqrt(ppy), 3) if n > 2 and down > 0 else None
    dd = drawdown(eq)
    trough = int(np.argmin(dd))
    peak = int(np.argmax(eq[:trough + 1])) if trough > 0 else 0
    rec = np.flatnonzero(eq[trough:] >= eq[peak])
    out["max_drawdown"] = num(dd[trough])
    out["max_drawdown_peak"] = dates[peak]
    out["max_drawdown_trough"] = dates[trough]
    out["max_drawdown_recovered"] = dates[trough + int(rec[0])] if len(rec) else None
    out["calmar"] = num(out["annual_return"] / abs(dd[trough]), 3) if out["annual_return"] is not None and dd[trough] < 0 else None
    out["longest_underwater_days"] = _longest_underwater(dd)
    out["positive_days"] = num(float((r > 0).mean()), 3) if n else None
    return out


def _longest_underwater(dd: np.ndarray) -> int:
    best = cur = 0
    for x in dd:
        cur = cur + 1 if x < -1e-12 else 0
        best = max(best, cur)
    return best


def worst_drawdowns(eq: np.ndarray, k: int = 5) -> list[tuple[int, int, int | None, float]]:
    """不重叠的最深几次回撤：(高点位置, 低点位置, 回到高点的位置或 None, 深度)。"""
    eq = np.asarray(eq, dtype=float)
    dd = drawdown(eq)
    out = []
    i, n = 0, len(eq)
    while i < n:
        if dd[i] >= -1e-12:
            i += 1
            continue
        start = i - 1
        j = i
        while j < n and dd[j] < -1e-12:
            j += 1
        seg = dd[i:j]
        trough = i + int(np.argmin(seg))
        out.append((start, trough, j if j < n else None, float(dd[trough])))
        i = j
    out.sort(key=lambda x: x[3])
    return out[:k]


# ---------------------------------------------------------------- 各部分 ----

def periods(dates: list[str], curves: dict[str, np.ndarray]) -> dict:
    """每年、每月的收益。curves 的第一条是策略。"""
    months = np.array([d[:7] for d in dates])
    years = np.array([d[:4] for d in dates])
    strat = next(iter(curves.values()))
    monthly = []
    for y in sorted(set(years.tolist())):
        row = {"year": int(y), "months": [None] * 12}
        for m in range(1, 13):
            key = f"{y}-{m:02d}"
            idx = np.flatnonzero(months == key)
            if not len(idx):
                continue
            base = strat[idx[0] - 1] if idx[0] > 0 else strat[0]
            row["months"][m - 1] = num(strat[idx[-1]] / base - 1)
        monthly.append(row)
    yearly = []
    for y in sorted(set(years.tolist())):
        idx = np.flatnonzero(years == y)
        rec = {"year": int(y), "partial": bool(idx[0] == 0 or idx[-1] == len(dates) - 1)}
        for key, eq in curves.items():
            base = eq[idx[0] - 1] if idx[0] > 0 else eq[0]
            rec[key] = num(eq[idx[-1]] / base - 1)
        yearly.append(rec)
    for row, rec in zip(monthly, yearly):
        row["year_return"] = rec["strategy"]
    return {"monthly": monthly, "yearly": yearly}


def rolling(dates: list[str], eq: np.ndarray, bench: np.ndarray, ppy: int) -> dict:
    """滚动一年（数据不够一年半时用半年）的收益、波动、夏普，以及相对等权基准的超额收益。
    各列从第 window 天起，和净值的日期对齐（dates[window:]）。"""
    n = len(eq)
    w = ppy if n >= ppy * 1.5 else max(ROLLING_MIN, ppy // 2)
    if n <= w + 5:
        return {"window": w, "return": [], "vol": [], "sharpe": [], "excess": []}
    r = daily(eq)
    idx = range(w, n)
    ret, vol, shp, exc = [], [], [], []
    for i in idx:
        seg = r[i - w:i]
        ret.append(eq[i] / eq[i - w] - 1)
        sd = seg.std(ddof=1)
        vol.append(sd * math.sqrt(ppy))
        shp.append(seg.mean() / sd * math.sqrt(ppy) if sd > 0 else np.nan)
        exc.append(eq[i] / eq[i - w] - bench[i] / bench[i - w])
    return {"window": w, "return": nums(ret), "vol": nums(vol), "sharpe": nums(shp, 3),
            "excess": nums(exc)}


SHOW_ROWS = 1000          # 委托、交易的明细在结果里只放最近这么多行，全部的用导出


def _rows(cols: dict) -> dict:
    """列表的字典，只留最后 SHOW_ROWS 行。"""
    return {k: v[-SHOW_ROWS:] for k, v in cols.items()}


def trades_section(trades: list[dict]) -> dict:
    closed = [t for t in trades if not t["open"]]
    wins = [t for t in closed if t["pnl"] > 0]
    losses = [t for t in closed if t["pnl"] <= 0]
    total = sum(t["pnl"] for t in trades)
    top5 = sorted((t["pnl"] for t in trades), reverse=True)[:5]
    stats = {
        "count": len(trades), "closed": len(closed), "open": len(trades) - len(closed),
        "win_rate": num(len(wins) / len(closed), 3) if closed else None,
        "avg_win": num(np.mean([t["return"] for t in wins])) if wins else None,
        "avg_loss": num(np.mean([t["return"] for t in losses])) if losses else None,
        "profit_factor": num(sum(t["pnl"] for t in wins) / abs(sum(t["pnl"] for t in losses)), 3)
        if losses and sum(t["pnl"] for t in losses) < 0 else None,
        "avg_days": num(np.mean([t["days"] for t in trades]), 1) if trades else None,
        "best": num(max((t["return"] for t in trades), default=None)),
        "worst": num(min((t["return"] for t in trades), default=None)),
        "total_pnl": num(total, 2),
        "top5_share": num(sum(top5) / total, 3) if total > 0 else None,
    }
    cols = ("symbol", "entry_date", "exit_date", "days", "shares", "entry_price", "exit_price", "cost", "pnl", "return",
            "reason")
    rows = {c: [] for c in cols}
    for t in trades:
        for c in cols:
            v = t[c]
            rows[c].append(num(v, 4 if c in ("entry_price", "exit_price", "return") else 2) if isinstance(v, float) else v)
    return {"stats": stats, "rows": _rows(rows), "rows_total": len(trades), "all_rows": rows}


def orders_section(orders: list[dict], blocked: dict, events: list[dict]) -> dict:
    cols = ("date", "symbol", "side", "raw_price", "shares", "amount", "fee", "reason", "volume_share")
    rows = {c: [] for c in cols}
    for o in orders:
        for c in cols:
            v = o[c]
            if c == "volume_share":
                v = num(v, 6)
            elif isinstance(v, float):
                v = num(v, 4 if c == "raw_price" else 2)
            rows[c].append(v)
    return {"count": len(orders), "buys": sum(1 for o in orders if o["side"] == "buy"),
            "sells": sum(1 for o in orders if o["side"] == "sell"),
            "retries": sum(1 for o in orders if o["reason"] == "补单"),
            "settled": sum(1 for o in orders if o["reason"] not in ("调仓", "补单")),      # 了结的（不是真的卖出）
            "blocked": dict(blocked),
            "blocked_events": events, "rows": _rows(rows), "rows_total": len(orders), "all_rows": rows}


def instruments_section(panel, res, avg_equity: float) -> list[dict]:
    per: dict[str, dict] = {}
    for t in res.trades:
        rec = per.setdefault(t["symbol"], {"trades": 0, "days": 0})
        rec["trades"] += 1
        rec["days"] += t["days"]
    fees: dict[str, float] = {}
    for o in res.orders:
        fees[o["symbol"]] = fees.get(o["symbol"], 0.0) + o["fee"]
    total = float(np.sum(res.pnl))
    out = []
    for j, s in enumerate(panel.symbols):
        if s not in per:
            continue
        held = res.weights[:, j]
        out.append({"symbol": s, "name": panel.names[j], "pnl": num(res.pnl[j], 2),
                    "share": num(res.pnl[j] / total, 3) if total else None,
                    "contribution": num(res.pnl[j] / avg_equity) if avg_equity else None,
                    "trades": per[s]["trades"], "days": per[s]["days"], "fees": num(fees.get(s, 0.0), 2),
                    "avg_weight": num(float(held[held > 0].mean()) if (held > 0).any() else 0.0)})
    out.sort(key=lambda x: -(x["pnl"] or 0))
    return out


def costs_section(res, capital: float, ppy: int) -> dict:
    eq = res.equity
    avg = float(np.mean(eq))
    years = max(len(eq) - 1, 1) / ppy
    c = res.costs
    total = c["commission"] + c["duty"] + c["other"] + c["slippage"]
    traded = sum(o["amount"] for o in res.orders if o["reason"] in ("调仓", "补单"))      # 了结的那一笔不是成交，不算换手
    shares = np.array([o["volume_share"] for o in res.orders if o["volume_share"] is not None], dtype=float)
    cap = {"orders": len(shares)}
    if len(shares):
        p95 = float(np.percentile(shares, 95))
        cap.update({"median": num(float(np.median(shares)), 6), "p95": num(p95, 6), "max": num(float(shares.max()), 6),
                    "capital_at_5pct": num(capital * 0.05 / p95, 0) if p95 > 0 else None,
                    "capital_at_10pct": num(capital * 0.10 / p95, 0) if p95 > 0 else None})
    return {"commission": num(c["commission"], 2), "duty": num(c["duty"], 2), "other": num(c["other"], 2),
            "slippage": num(c["slippage"], 2), "total": num(total, 2),
            "per_year": num(total / years, 2), "drag_annual": num(total / avg / years) if avg > 0 else None,
            "turnover_annual": num(traded / 2 / avg / years, 3) if avg > 0 else None, "capacity": cap}


def crisis_section(market: str, dates: list[str], curves: dict[str, np.ndarray], names: dict[str, str]) -> list[dict]:
    d = np.array(dates)
    strat = curves["strategy"]
    out = []

    def window(name: str, i0: int, i1: int, kind: str) -> None:
        base = i0 - 1 if i0 > 0 else i0
        rec = {"name": name, "kind": kind, "from": dates[i0], "to": dates[i1]}
        for key, eq in curves.items():
            rec[key] = num(eq[i1] / eq[base] - 1)
        rec["strategy_drawdown"] = num(float(drawdown(strat[base:i1 + 1]).min()))
        out.append(rec)

    if market == "US":
        for name, a, b in US_CRISES:
            i0 = int(np.searchsorted(d, a, side="left"))
            i1 = int(np.searchsorted(d, b, side="right")) - 1
            if 0 <= i0 < i1 < len(d) and dates[0] <= a and b <= dates[-1]:
                window(name, i0, i1, "named")
    bench = curves.get("buy_hold")
    if bench is not None:
        for peak, trough, _, depth in worst_drawdowns(bench):
            if trough > peak:
                window(f"{names['buy_hold']}回撤 {depth:.0%}", peak + 1 if peak + 1 <= trough else peak, trough, "drawdown")
    return out
