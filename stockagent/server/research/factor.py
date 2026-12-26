"""因子评估：一个"日期 × 股票"的打分表，之后的收益跟它有没有关系。

口径（看结果之前定下，改了要在 notes 里说）：
- 之后的收益：打分在第 t 天收盘后才知道，第 t+1 天开盘买、第 t+1+h 天开盘卖（execution="next_open"，默认，
  和回测一样）；也可以选收盘成交（第 t 天收盘到第 t+h 天收盘，略微高估）。用复权价（分红再投资）。
  第 t+1 天没有开盘价（停牌）的不算；卖出那天没有价格（停牌、退市）就按之前最后一个价格算。
- 每天的秩相关 IC：当天有打分、有之后收益的股票里，两者排名的相关系数（Spearman）。
  平均 IC 的 t 用 Newey–West（持有 h 天的收益每天看一次，相邻 h−1 天互相重叠，滞后取 h−1）。
- 分层：每 h 天调一次，按当天的打分把股票分成 G 层（数量相等），每层等权持有 h 天；最高层减最低层是多空。
  换手：这次在这一层、上次不在的只数占这一层的比例。成本：每换手 1 单位，买卖两边各收一次 cost_bps。
- 衰减：持有 1、2、3、5、10、20 天各自的平均 IC。
- 检查的及格线取自 TalyxTerminal（Apache-2.0）的站内门槛：|t| ≥ 3、整年里至少 75% 和全期同方向、
  每层中位数至少 30 只、盈亏平衡成本至少是假设成本的 2 倍。没过的标出来，不拦。
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from .common import CONCLUSION, DISCLAIMER, ResearchError, day_str, listed_count, num, nums, only_members
from .formula import MIN_NAMES

PERIODS_PER_YEAR = {"CN": 244, "HK": 246, "US": 252}      # 和 markets.default_rules 的年化天数一致
DECAY = (1, 2, 3, 5, 10, 20)

FACTOR_CHECKS = {
    "significance": {"name": "显著性", "op": ">=", "value": 3.0, "need": "|t| ≥ 3",
                     "meaning": "每天秩相关 IC 的平均值的 t（Newey–West，按持有天数修正重叠）"},
    "every_year": {"name": "每年同向", "op": ">=", "value": 0.75, "need": "≥ 75%",
                   "meaning": "整年里，平均 IC 和全期同方向的年份占比"},
    "group_size": {"name": "每层只数", "op": ">=", "value": 30, "need": "≥ 30 只",
                   "meaning": "中位数那天每层有几只（太少的话分层收益很不稳）"},
    "cost_room": {"name": "成本余量", "op": ">=", "value": 2.0, "need": "≥ 假设成本的 2 倍",
                  "meaning": "多空的毛收益刚好被成本吃光时，每次交易的成本（基点），和假设成本比"},
}


def periods_per_year(market: str) -> int:
    return PERIODS_PER_YEAR.get(market, 252)


# ---------------------------------------------------------------- 基本运算 ----

def row_rank(x: np.ndarray) -> np.ndarray:
    """每行内的排名（1 起，并列取平均），NaN 不参加。"""
    return pd.DataFrame(x).rank(axis=1, method="average").to_numpy()


def row_corr(a: np.ndarray, b: np.ndarray, min_count: int = MIN_NAMES) -> np.ndarray:
    """逐行的皮尔逊相关（两边都有值的格子）；不到 min_count 对、或者一边全一样的行是 NaN。"""
    ok = np.isfinite(a) & np.isfinite(b)
    n = ok.sum(axis=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        ma = np.where(ok, a, 0.0).sum(axis=1) / n
        mb = np.where(ok, b, 0.0).sum(axis=1) / n
        da = np.where(ok, a - ma[:, None], 0.0)
        db = np.where(ok, b - mb[:, None], 0.0)
        va, vb = (da * da).sum(axis=1), (db * db).sum(axis=1)
        r = (da * db).sum(axis=1) / np.sqrt(va * vb)
    r[(n < min_count) | ~(va > 1e-18) | ~(vb > 1e-18)] = np.nan
    return r


def rank_ic(score: np.ndarray, ret: np.ndarray, min_count: int = MIN_NAMES) -> np.ndarray:
    """每天的秩相关 IC。"""
    ok = np.isfinite(score) & np.isfinite(ret)
    return row_corr(row_rank(np.where(ok, score, np.nan)), row_rank(np.where(ok, ret, np.nan)), min_count)


def newey_west_t(series, lags: int) -> float | None:
    """有重叠的序列的平均值的 t（Newey–West，Bartlett 权重）。lags=0 就是普通的 t（方差除以 n）。"""
    x = np.asarray(series, dtype=float)
    x = x[np.isfinite(x)]
    n = len(x)
    if n < 3:
        return None
    c = x - x.mean()
    var = float(c @ c) / n
    for lag in range(1, min(int(lags), n - 1) + 1):
        var += 2 * (1 - lag / (lags + 1)) * float(c[lag:] @ c[:-lag]) / n
    if var <= 0:
        return None
    return float(x.mean() / math.sqrt(var / n))


def forward_returns(panel, horizon: int, execution: str = "next_open") -> np.ndarray:
    """第 t 行：第 t 天收盘后知道打分，之后 horizon 天的收益（口径见文件开头）。最后几行没有。"""
    if execution not in ("next_open", "close"):
        raise ResearchError("成交方式只能是 next_open（次日开盘）或 close（当天收盘）")
    t = len(panel.dates)
    out = np.full(panel.close.shape, np.nan)
    if execution == "next_open":
        px = panel.open
        held = pd.DataFrame(px).ffill().to_numpy()
        if t > horizon + 1:
            with np.errstate(invalid="ignore", divide="ignore"):
                out[:t - horizon - 1] = held[horizon + 1:] / px[1:t - horizon] - 1
    else:
        px = panel.close
        held = pd.DataFrame(px).ffill().to_numpy()
        if t > horizon:
            with np.errstate(invalid="ignore", divide="ignore"):
                out[:t - horizon] = held[horizon:] / px[:t - horizon] - 1
    out[~np.isfinite(out)] = np.nan
    return out


# ---------------------------------------------------------------- 分层 ----

def assign_groups(score_row: np.ndarray, groups: int) -> np.ndarray:
    """一天的打分分成 groups 层（0 是最低）；没有打分的是 -1。数量尽量相等，并列的排名取平均。"""
    out = np.full(len(score_row), -1)
    ok = np.isfinite(score_row)
    n = int(ok.sum())
    if n < groups:
        return out
    r = pd.Series(score_row[ok]).rank(method="average").to_numpy()
    out[ok] = np.minimum((((r - 0.5) / n) * groups).astype(int), groups - 1)
    return out


def layered(score: np.ndarray, ret: np.ndarray, horizon: int, groups: int, first: int) -> dict:
    """从第 first 行起每 horizon 行调一次。返回每次调仓的各层收益、换手。"""
    rows, members_prev = [], None
    t = score.shape[0]
    for i in range(first, t, horizon):
        ok = np.isfinite(score[i]) & np.isfinite(ret[i])
        g = assign_groups(np.where(ok, score[i], np.nan), groups)
        if (g >= 0).sum() < groups:
            continue
        rets = [float(np.mean(ret[i][g == k])) if (g == k).any() else np.nan for k in range(groups)]
        members = [set(np.flatnonzero(g == k)) for k in range(groups)]
        turn = []
        for k in range(groups):
            if members_prev is None or not members[k]:
                turn.append(1.0)
            else:
                turn.append(len(members[k] - members_prev[k]) / len(members[k]))
        rows.append({"index": i, "returns": rets, "turnover": turn, "all": float(np.mean(ret[i][g >= 0])),
                     "size": [int((g == k).sum()) for k in range(groups)]})
        members_prev = members
    return {"rows": rows}


# ---------------------------------------------------------------- 评估 ----

def evaluate(panel, score: np.ndarray, *, horizon: int = 5, groups: int = 5, execution: str = "next_open",
             cost_bps: float = 5.0, decay: tuple[int, ...] = DECAY) -> dict:
    """完整的评估结果（可以直接转 JSON）。panel 应该已经截在留出期之前。"""
    if not 1 <= horizon <= 60:
        raise ResearchError("持有天数要在 1 到 60 之间")
    if not 2 <= groups <= 20:
        raise ResearchError("分层数要在 2 到 20 之间")
    if not 0 <= cost_bps <= 500:
        raise ResearchError("成本要在 0 到 500 个基点之间")
    if score.shape != panel.close.shape:
        raise ResearchError("打分表和行情的形状对不上")
    score = only_members(panel, score)                 # 有名单的池：IC、分层只在当天的成分股里算（打分多半已经筛过）
    ppy = periods_per_year(panel.market)
    ret = forward_returns(panel, horizon, execution)
    ic = rank_ic(score, ret)
    has = np.isfinite(ic)
    if has.sum() < 20:
        raise ResearchError("能算 IC 的日子不到 20 天：数据太短、股票太少，或者公式要的窗口太长")
    dates = panel.dates
    lags = max(horizon - 1, 0)
    ic_mean = float(np.nanmean(ic))
    ic_std = float(np.nanstd(ic[has], ddof=1)) if has.sum() > 1 else None
    t_nw = newey_west_t(ic, lags)

    # 每年
    years = []
    year_of = dates.astype("datetime64[Y]").astype(int) + 1970
    first_day, last_day = day_str(dates[has][0]), day_str(dates[has][-1])
    for y in sorted(set(year_of[has].tolist())):
        sel = has & (year_of == y)
        whole = first_day <= f"{y}-01-10" and last_day >= f"{y}-12-20"
        years.append({"year": int(y), "ic": num(np.mean(ic[sel])), "t": num(newey_west_t(ic[sel], lags), 2),
                      "days": int(sel.sum()), "whole": bool(whole)})
    whole_years = [y for y in years if y["whole"] and y["ic"] is not None]
    same = [y for y in whole_years if (y["ic"] > 0) == (ic_mean > 0)]
    every_year = len(same) / len(whole_years) if whole_years else None

    # 分层
    first = int(np.flatnonzero(has)[0])
    lay = layered(score, ret, horizon, groups, first)["rows"]
    if len(lay) < 4:
        raise ResearchError("能分层的调仓次数不到 4 次：时间太短或者持有天数太长")
    group_ret = np.array([r["returns"] for r in lay], dtype=float)
    turn = np.array([r["turnover"] for r in lay], dtype=float)
    top, bottom = groups - 1, 0
    gross = group_ret[:, top] - group_ret[:, bottom]
    traded = 2 * turn[:, top] + 2 * turn[:, bottom]
    traded[0] = 2.0                                            # 第一次只买：两条腿各买一份
    net = gross - traded * cost_bps / 1e4
    per_year = ppy / horizon

    def ann(r: np.ndarray) -> float | None:
        r = r[np.isfinite(r)]
        if not len(r):
            return None
        growth = float(np.prod(1 + r))
        return growth ** (per_year / len(r)) - 1 if growth > 0 else -1.0

    def sharpe(r: np.ndarray) -> float | None:
        r = r[np.isfinite(r)]
        return float(r.mean() / r.std(ddof=1) * math.sqrt(per_year)) if len(r) > 2 and r.std(ddof=1) > 0 else None

    break_even = float(gross.mean() / traded.mean() * 1e4) if traded.mean() > 0 else None
    room = break_even / cost_bps if break_even is not None and cost_bps > 0 else None
    sizes = np.array([r["size"] for r in lay])
    median_group = float(np.median(sizes.min(axis=1)))

    # 衰减、排名的自相关
    decay_rows = []
    for k in decay:
        if k == horizon:
            decay_rows.append({"horizon": k, "ic": num(ic_mean)})
            continue
        rk = forward_returns(panel, k, execution)
        decay_rows.append({"horizon": k, "ic": num(np.nanmean(rank_ic(score, rk)))})
    auto = row_corr(row_rank(score[horizon:]), row_rank(score[:-horizon])) if len(score) > horizon else np.array([])
    autocorr = num(np.nanmean(auto)) if np.isfinite(auto).any() else None

    def check(cid: str, value: float | None) -> dict:
        rule = FACTOR_CHECKS[cid]
        passed = None if value is None else (value >= rule["value"])
        return {"id": cid, "name": rule["name"], "need": rule["need"], "meaning": rule["meaning"],
                "value": num(value, 3), "passed": passed}

    checks = [check("significance", abs(t_nw) if t_nw is not None else None), check("every_year", every_year),
              check("group_size", median_group), check("cost_room", room)]

    cum_ic = np.nancumsum(np.where(has, ic, 0.0))
    eq_dates = [day_str(dates[r["index"]]) for r in lay]
    notes = [f"区间 {day_str(dates[0])} ~ {day_str(dates[-1])}，能算 IC 的 {int(has.sum())} 天，"
             f"{'次日开盘买、持有 ' + str(horizon) + ' 天后开盘卖' if execution == 'next_open' else '收盘成交，持有 ' + str(horizon) + ' 天'}（复权价）"]
    if ic_mean < 0:
        notes.append("平均 IC 是负的：打分越高，之后反而越差。想反过来用，在公式前面加负号再看一遍（这也算多试了一次）。")
    if median_group < 30:
        notes.append(f"每层只有约 {median_group:.0f} 只，分层收益受个别股票影响大。")
    notes += list(panel.notes) + [
        "停牌的股票不进当天的截面；A 股涨停买不进、跌停卖不出这些规矩这里没算（组合回测里算）。",
        DISCLAIMER, CONCLUSION]
    return {
        "summary": {
            "ic_mean": num(ic_mean), "ic_std": num(ic_std), "icir": num(ic_mean / ic_std if ic_std else None, 3),
            "t": num(t_nw, 2), "positive_share": num(float((ic[has] > 0).mean()), 3), "days": int(has.sum()),
            "long_short_annual": num(ann(gross)), "long_short_net_annual": num(ann(net)),
            "long_short_sharpe": num(sharpe(net), 2), "turnover": num(float(np.mean(turn[1:, [bottom, top]])) if len(turn) > 1 else None, 3),
            "break_even_bps": num(break_even, 1), "rank_autocorr": autocorr, "coverage": num(float(np.median(np.isfinite(score).sum(axis=1))), 1),
            "names_per_group": num(median_group, 1), "rebalances": len(lay),
        },
        "ic": {"dates": [day_str(d) for d in dates[has]], "values": nums(ic[has]), "cumulative": nums(cum_ic[has])},
        "years": years,
        "groups": {
            "dates": eq_dates,
            "equity": [nums(np.cumprod(1 + np.nan_to_num(group_ret[:, k]))) for k in range(groups)],
            "mean_return": [num(np.nanmean(group_ret[:, k]) * per_year) for k in range(groups)],
            "long_short": nums(np.cumprod(1 + np.nan_to_num(gross))),
            "long_short_net": nums(np.cumprod(1 + np.nan_to_num(net))),
            "all": nums(np.cumprod(1 + np.array([r["all"] for r in lay]))),
            "turnover_top": nums(turn[:, top], 3), "turnover_bottom": nums(turn[:, bottom], 3),
        },
        "decay": decay_rows,
        "checks": checks,
        "settings": {"horizon": horizon, "groups": groups, "execution": execution, "cost_bps": cost_bps,
                     "start": day_str(dates[0]), "end": day_str(dates[-1]), "symbols": len(panel.symbols),
                     **({} if listed_count(panel) is None else {"listed": listed_count(panel)})},
        "notes": notes,
    }


def snapshot(panel, score: np.ndarray, day: str, horizon: int = 5, execution: str = "next_open") -> dict:
    """某一天的截面：每只股票的打分、当天排名、之后的收益（看清楚这个因子到底挑出了谁）。"""
    i = panel.index_of(day)
    if i < 0:
        raise ResearchError("这一天不在数据里")
    ret = forward_returns(panel, horizon, execution)[i]
    s = only_members(panel, score)[i]
    rank = row_rank(s[None, :])[0]
    cnt = int(np.isfinite(s).sum())
    rows = []
    for j in np.argsort(-np.nan_to_num(s, nan=-np.inf)):
        if not np.isfinite(s[j]):
            continue
        rows.append({"symbol": panel.symbols[j], "name": panel.names[j], "value": num(s[j], 6),
                     "rank": num((rank[j] - 1) / max(cnt - 1, 1), 3), "forward_return": num(ret[j])})
    return {"date": day_str(panel.dates[i]), "count": cnt, "rows": rows}
