"""组合回测：在一个股票池里按打分挑股票、定期调仓，按真实规矩撮合，扣成本和滑点。

撮合规则和单只股票的回测引擎（`server/quant/engine.py`，手算样例在 `tests/test_engine.py`）一致：
- 第 t 天收盘后定目标权重，默认第 t+1 天开盘价成交（execution="next_open"），也可以当天收盘价成交（"close"）。
- 先卖后买。买入按手取整（每只股票自己的每手股数），钱不够时所有买单按比例缩小，再按手取整，连费用一起不超过现金。
- 费用按每只股票所在市场的规则（`markets.default_rules`）：佣金（含最低收费）、印花税、过户费/规费；
  滑点让成交价往不利的方向挪一个比例。成本倍数（cost_multiple）把这些费率和滑点一起放大，稳健性检查的"成本翻倍"用它。
- A 股涨停买不进、跌停卖不出（开盘成交看开盘，收盘成交看收盘）；停牌的买不了也卖不了。没成交的单子留着，
  之后每天同一个时点再试，直到成交或者下一次调仓换了目标。T+1：每次调仓都在一个时点先卖后买做完，
  同一只股票当天不会又买又卖，所以自然满足（代码里仍然按当天买入的数量拦着）。
- 价格用复权价（等于分红再投资）；股数、按股收的费用、每手多少股按当时的真实股价折算（真实价 = 复权价 / 复权因子）。
- 很小的调整不做：要买卖的金额不到组合的 min_trade（默认 0.1%）就不动；清仓不受这个限制。
- 拿着的股票没有行情时一直拿着（卖单每天再试），按最后一个收盘价算在净值里。只有**有名单的池**（按当时的成分股）
  会了结：那天已经不在名单里、又连着 `GONE_AFTER` 个交易日没有行情的（退市、被合并、换了代码），按最后一个收盘价
  了结，不算费用和滑点，钱回到现金里——退市的股票也在这种池里，不了结的话钱会一直压在上面。只看过去：不用
  "它以后再也没有行情"这件当时不知道的事，只用当天的名单。那天还在名单里的不了结：退市、被合并的股票指数公司几个月内
  就调出了（12-26 数的：没有行情满 250 个交易日时，后来再没恢复的 30 只全都已经不在名单里），留在名单里的是长期停牌，
  以后要复牌（长江电力 2008-05 ~ 2009-05 停了 251 个交易日，一直在名单里）。
  没有名单的池分不清长期停牌和退市，所以不了结，和 2026-12-26 以前一样。依据是 12-26 拿真实日线数的，数在
  `docs/qpan-plan.md` 6.4。了结了几只、期末还有几只很久没有行情的持仓，都写在结果的说明里；真退市的实际拿到的
  可能不是最后那个价，暂停上市几年以后又恢复的（当时分不出来）之后的涨跌也没算。
- 有名单的池（`panel.member`，按当时的成分股）：打分已经只在当天的成分股里有值，所以调出名单的持仓在下一次调仓卖掉；
  两个不算成本的基准也只分给决定那天在名单里的股票。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from ...markets import default_rules, parse_symbol
from . import allocation
from .common import ResearchError, day_str

REASON_REBALANCE = "调仓"
REASON_RETRY = "补单"           # 前几天没成交（涨跌停、停牌），之后补上的
REASON_GONE = "调出名单又一年没有行情，了结"
GONE_AFTER = 250                # 调出名单的持仓连着这么多个交易日没有行情就了结（一年左右；重组停牌几个月的不算）


@dataclass
class Config:
    capital: float = 1_000_000.0
    execution: str = "next_open"
    slippage: float = 0.0005
    cost_multiple: float = 1.0
    min_trade: float = 0.001


@dataclass
class Fees:
    """每只股票一份的费率（已经乘过成本倍数）。"""
    lot: np.ndarray
    rate: np.ndarray
    minimum: np.ndarray
    per_share: np.ndarray
    duty_buy: np.ndarray
    duty_sell: np.ndarray
    other: np.ndarray
    limit: bool
    describe: list[str]

    def of(self, j: int, side: str, raw_px: float, shares: float) -> tuple[float, float, float, float]:
        """(合计, 佣金, 印花税, 其他规费)。"""
        value = raw_px * shares
        if value <= 0:
            return 0.0, 0.0, 0.0, 0.0
        commission = max(value * self.rate[j] + shares * self.per_share[j], self.minimum[j])
        duty = value * (self.duty_buy[j] if side == "buy" else self.duty_sell[j])
        other = value * self.other[j]
        return commission + duty + other, commission, duty, other


def fees_for(panel, multiple: float = 1.0) -> Fees:
    n = len(panel.symbols)
    cols = {k: np.zeros(n) for k in ("rate", "minimum", "per_share", "duty_buy", "duty_sell", "other")}
    lot = np.ones(n, dtype=int)
    texts, limit = [], False
    for j, s in enumerate(panel.symbols):
        r = default_rules(parse_symbol(s))
        cols["rate"][j], cols["minimum"][j], cols["per_share"][j] = r.commission_rate, r.min_commission, r.commission_per_share
        cols["duty_buy"][j], cols["duty_sell"][j], cols["other"][j] = r.stamp_duty_buy, r.stamp_duty_sell, r.other_fee_rate
        lot[j] = int(panel.lots[j]) if int(panel.lots[j]) > 0 else r.lot_size
        limit = limit or r.has_price_limit
        if r.describe() not in texts:
            texts.append(r.describe())
    for k in cols:
        cols[k] = cols[k] * multiple
    return Fees(lot=lot, limit=limit, describe=texts, **cols)


@dataclass
class Result:
    dates: list[str]
    equity: np.ndarray
    cash: np.ndarray
    invested: np.ndarray
    holdings: np.ndarray                     # 每天收盘持有几只
    weights: np.ndarray                      # 每天收盘的权重（日期 × 股票）
    orders: list[dict] = field(default_factory=list)
    trades: list[dict] = field(default_factory=list)
    blocked: dict = field(default_factory=lambda: {"limit_up": 0, "limit_down": 0, "suspended": 0, "unaffordable": 0})
    blocked_events: list[dict] = field(default_factory=list)
    costs: dict = field(default_factory=lambda: {"commission": 0.0, "duty": 0.0, "other": 0.0, "slippage": 0.0})
    pnl: np.ndarray | None = None            # 每只股票的盈亏（已平仓 + 期末持仓按收盘价估值）
    first_trade: int | None = None
    settled: list[dict] = field(default_factory=list)     # 调出名单又一年没有行情、按最后一个收盘价了结的持仓
    idle_end: list[dict] = field(default_factory=list)    # 期末还拿着、但已经一年以上没有行情的持仓（没有了结）


def run(panel, decisions: dict[int, np.ndarray], cfg: Config, i0: int, i1: int) -> Result:
    """在第 i0~i1 行之间模拟。decisions[t] 是第 t 天收盘后定下的目标权重（长度 = 股票数，加起来不超过 1）。"""
    if cfg.execution not in ("next_open", "close"):
        raise ResearchError("成交方式只能是 next_open（次日开盘）或 close（当天收盘）")
    fees = fees_for(panel, cfg.cost_multiple)
    slip = max(0.0, cfg.slippage) * cfg.cost_multiple
    t_len, n = panel.close.shape
    factor = panel.factor
    mark = pd.DataFrame(panel.close).ffill().to_numpy()
    at_open = cfg.execution == "next_open"
    exec_px = panel.open if at_open else panel.close
    up = panel.up_open if at_open else panel.up_close
    dn = panel.dn_open if at_open else panel.dn_close
    vol = panel.volume

    days = i1 - i0 + 1
    res = Result(dates=[day_str(d) for d in panel.dates[i0:i1 + 1]], equity=np.zeros(days), cash=np.zeros(days),
                 invested=np.zeros(days), holdings=np.zeros(days, dtype=int), weights=np.zeros((days, n)))
    cash = float(cfg.capital)
    units = np.zeros(n)                       # 复权单位
    bought = np.zeros(n)                      # 当天买入的复权单位（T+1）
    target = np.zeros(n)
    pending: set[int] = set()
    open_trade: dict[int, dict] = {}
    pnl = np.zeros(n)
    has_bar = np.isfinite(panel.close)
    idle = np.zeros(n, dtype=int)             # 每只股票已经连着几个交易日没有行情（买得进的那天一定有行情，从 0 数起）
    member = getattr(panel, "member", None)   # 有名单的池：那天在不在名单里（没有名单的池是 None，不了结）

    def order(i: int, j: int, side: str, px: float, shares: float, reason: str) -> None:
        nonlocal cash
        fill = px * (1 + slip) if side == "buy" else px * (1 - slip)
        raw = fill / factor[i, j]
        total, commission, duty, other = fees.of(j, side, raw, shares)
        amount = raw * shares
        d_units = shares / factor[i, j]
        if side == "buy":
            cash -= amount + total
            units[j] += d_units
            bought[j] += d_units
            tr = open_trade.get(j)
            if tr is None:
                tr = open_trade[j] = {"symbol": panel.symbols[j], "entry_index": i, "cost": 0.0, "proceeds": 0.0,
                                      "bought": 0.0, "sold": 0.0}
            tr["cost"] += amount + total
            tr["bought"] += shares
        else:
            cash += amount - total
            units[j] -= d_units
            tr = open_trade[j]
            tr["proceeds"] += amount - total
            tr["sold"] += shares
            if units[j] <= 1e-9:
                units[j] = 0.0
                _close_trade(res, panel, tr, i, raw, "调出")
                pnl[j] += tr["proceeds"] - tr["cost"]
                del open_trade[j]
        res.costs["commission"] += commission
        res.costs["duty"] += duty
        res.costs["other"] += other
        res.costs["slippage"] += abs(fill - px) / factor[i, j] * shares
        v = vol[i, j]
        res.orders.append({"index": i, "date": day_str(panel.dates[i]), "symbol": panel.symbols[j], "side": side,
                           "price": fill, "raw_price": raw, "shares": shares, "amount": amount, "fee": total,
                           "reason": reason, "volume_share": shares / v if np.isfinite(v) and v > 0 else None})
        if res.first_trade is None:
            res.first_trade = i

    def settle(i: int, j: int) -> None:
        """已经不在名单里、又连着 GONE_AFTER 个交易日没有行情的持仓：按最后一个收盘价了结（不是真的卖出，不算费用和滑点）。"""
        nonlocal cash
        seen = np.flatnonzero(has_bar[:i + 1, j] & np.isfinite(factor[:i + 1, j]))
        if not len(seen):
            return
        k = int(seen[-1])
        px, fac = float(panel.close[k, j]), float(factor[k, j])
        shares, amount = float(units[j] * fac), float(units[j] * px)
        cash += amount
        tr = open_trade.pop(j)
        tr["proceeds"] += amount
        tr["sold"] += shares
        units[j] = 0.0
        pending.discard(j)
        _close_trade(res, panel, tr, i, px / fac, REASON_GONE)
        pnl[j] += tr["proceeds"] - tr["cost"]
        res.orders.append({"index": i, "date": day_str(panel.dates[i]), "symbol": panel.symbols[j], "side": "sell",
                           "price": px, "raw_price": px / fac, "shares": shares, "amount": amount, "fee": 0.0,
                           "reason": REASON_GONE, "volume_share": None})
        res.settled.append({"date": day_str(panel.dates[i]), "symbol": panel.symbols[j],
                            "last_bar": day_str(panel.dates[k]), "amount": amount})

    def block(i: int, j: int, side: str, why: str) -> None:
        res.blocked[why] += 1
        if len(res.blocked_events) < 500:
            res.blocked_events.append({"date": day_str(panel.dates[i]), "symbol": panel.symbols[j], "side": side,
                                       "why": why})

    def execute(i: int, syms, reason: str) -> None:
        px = exec_px[i]
        ok = np.isfinite(px) & np.isfinite(factor[i])
        price = np.where(ok, px, mark[i])
        value = units * np.nan_to_num(price)
        total = cash + float(value.sum())
        want = target * total
        floor = cfg.min_trade * total
        still: set[int] = set()
        # 先卖
        for j in syms:
            gap = value[j] - want[j]
            if units[j] <= 0 or gap <= 1e-9 or (target[j] > 0 and gap < floor):
                continue
            if not ok[j]:
                block(i, j, "sell", "suspended")
                still.add(j)
                continue
            if fees.limit and dn[i, j]:
                block(i, j, "sell", "limit_down")
                still.add(j)
                continue
            sellable = units[j] - bought[j]
            raw_px = px[j] / factor[i, j]
            if target[j] <= 0:
                shares = float(sellable * factor[i, j])
            else:
                lot = int(fees.lot[j])
                shares = math.floor(gap / raw_px / lot + 1e-9) * lot
                shares = min(shares, sellable * factor[i, j])
            if shares > 1e-9:
                order(i, j, "sell", px[j], shares, reason)
        # 再买
        value = units * np.nan_to_num(price)
        buys = []
        for j in syms:
            gap = want[j] - value[j]
            if target[j] <= 0 or gap <= 1e-9 or gap < floor:
                continue
            if not ok[j]:
                block(i, j, "buy", "suspended")
                still.add(j)
                continue
            if fees.limit and up[i, j]:
                block(i, j, "buy", "limit_up")
                still.add(j)
                continue
            buys.append((j, gap))
        need = sum(g for _, g in buys) * (1 + slip)
        scale = min(1.0, cash / need) if need > 0 else 1.0
        for j, gap in sorted(buys, key=lambda x: -x[1]):
            fill = px[j] * (1 + slip)
            raw_px = fill / factor[i, j]
            lot = int(fees.lot[j])
            shares = math.floor(min(gap * scale, cash) / raw_px / lot + 1e-9) * lot
            while shares > 0 and shares * raw_px + fees.of(j, "buy", raw_px, shares)[0] > cash + 1e-9:
                shares -= lot
            if shares <= 0:
                block(i, j, "buy", "unaffordable")
                continue
            order(i, j, "buy", px[j], shares, reason)
        pending.clear()
        pending.update(still)

    for k, i in enumerate(range(i0, i1 + 1)):
        bought[:] = 0.0
        idle = np.where(has_bar[i], 0, idle + 1)
        if member is not None and member[i].any():        # 那天有名单可查（名单过期、还没有名单的日子整行是假，不判断）
            for j in np.flatnonzero((units > 0) & (idle >= GONE_AFTER) & ~member[i]):
                settle(i, int(j))
        decided = decisions.get(i - 1) if at_open else decisions.get(i)
        if decided is not None:
            target = np.asarray(decided, dtype=float)
            execute(i, range(n), REASON_REBALANCE)
        elif pending:
            execute(i, sorted(pending), REASON_RETRY)
        value = units * np.nan_to_num(mark[i])
        res.cash[k] = cash
        res.invested[k] = float(value.sum())
        res.equity[k] = cash + res.invested[k]
        res.holdings[k] = int((units > 0).sum())
        if res.equity[k] > 0:
            res.weights[k] = value / res.equity[k]
    for j, tr in list(open_trade.items()):            # 期末还拿着的：按最后收盘价估值
        worth = units[j] * float(np.nan_to_num(mark[i1, j]))
        _close_trade(res, panel, tr, i1, float(np.nan_to_num(mark[i1, j])) / factor[i1, j], "期末持仓", worth)
        pnl[j] += tr["proceeds"] + worth - tr["cost"]
    for j in np.flatnonzero((units > 0) & (idle >= GONE_AFTER)):       # 期末还拿着、很久没有行情的：没了结，说明里要写
        seen = np.flatnonzero(has_bar[:i1 + 1, j])
        res.idle_end.append({"symbol": panel.symbols[int(j)], "last_bar": day_str(panel.dates[int(seen[-1])]) if len(seen) else None,
                             "days": int(idle[j]), "amount": round(float(units[j] * np.nan_to_num(mark[i1, j])), 2)})
    res.pnl = pnl
    return res


def _close_trade(res: Result, panel, tr: dict, i: int, exit_raw: float, reason: str, worth: float = 0.0) -> None:
    pnl = tr["proceeds"] + worth - tr["cost"]
    res.trades.append({
        "symbol": tr["symbol"], "entry_date": day_str(panel.dates[tr["entry_index"]]), "exit_date": day_str(panel.dates[i]),
        "days": i - tr["entry_index"], "cost": tr["cost"], "pnl": pnl,
        "return": pnl / tr["cost"] if tr["cost"] > 0 else 0.0, "entry_price": tr["cost"] / tr["bought"] if tr["bought"] else None,
        "exit_price": exit_raw, "shares": tr["bought"], "reason": reason, "open": reason == "期末持仓"})


# ---------------------------------------------------------------- 选股和权重 ----

def select(score_row: np.ndarray, held: np.ndarray, hold: int, keep: int) -> np.ndarray:
    """当天打分从高到低挑 hold 只；已经拿着、而且还排在前 keep 名的先留下（减少来回换）。返回选中的位置。"""
    ok = np.flatnonzero(np.isfinite(score_row))
    if not len(ok):
        return ok
    order = ok[np.argsort(-score_row[ok], kind="stable")]
    rank = {int(j): r for r, j in enumerate(order)}
    stay = [int(j) for j in np.flatnonzero(held) if int(j) in rank and rank[int(j)] < keep]
    stay = sorted(stay, key=lambda j: rank[j])[:hold]
    out = list(stay)
    for j in order:
        if len(out) >= hold:
            break
        if int(j) not in stay:
            out.append(int(j))
    return np.array(sorted(out, key=lambda j: rank[j]), dtype=int)


def decide(panel, score: np.ndarray, spec: dict, days: list[int], returns: np.ndarray | None = None,
           job=None) -> tuple[dict[int, np.ndarray], list[str]]:
    """每个调仓日的目标权重。held 用"上一次的目标"近似（这样选股不依赖撮合的结果，扫描参数时也能先算好）。"""
    n = score.shape[1]
    out: dict[int, np.ndarray] = {}
    held = np.zeros(n, dtype=bool)
    notes: list[str] = []
    short = 0
    if spec["weighting"] != "equal" and returns is None:
        returns = allocation.daily_returns(panel)
    for m, t in enumerate(days):
        if job is not None and m % 10 == 0:
            job.check()
        pick = select(score[t], held, spec["hold"], spec["keep"])
        w = np.zeros(n)
        if len(pick):
            if spec["weighting"] == "equal":
                w[pick] = 1.0 / len(pick)
            else:
                lb = spec["lookback"]
                use, cov, mu, _ = allocation.estimate(returns[max(0, t - lb + 1):t + 1, pick], "ledoit_wolf")
                if len(use) >= 2:
                    w[pick[use]] = allocation.weights(spec["weighting"], cov, mu, spec["max_weight"], spec["risk_aversion"])
                else:
                    w[pick] = 1.0 / len(pick)
                    short += 1
        out[t] = w
        held = w > 0
    if short:
        notes.append(f"有 {short} 次挑中的股票回看期里行情不够，没法估协方差，改成了等权。")
    return out, notes


def schedule(score: np.ndarray, first: int, last: int, every: int, need: int) -> list[int]:
    """调仓日：从 first 起每 every 个交易日一次，到 last 为止；当天有打分的不到 need 只的跳过。"""
    have = np.isfinite(score).sum(axis=1)
    return [t for t in range(first, last + 1, every) if have[t] >= need]


# ---------------------------------------------------------------- 基准 ----

def frictionless(panel, days: list[int], i0: int, i1: int, execution: str, rebalance: bool) -> np.ndarray:
    """不算成本的等权：在第一个成交日把钱平均分给当天能买的股票；rebalance=True 时每个成交日都重新分平。
    days 是成交日（不是决定日）。返回第 i0~i1 行的净值（起点 1）。
    有名单的池：只分给决定那天（开盘成交是前一天收盘后定的）在名单里的；不重新分平的那条买了就一直拿着，
    后来退市的按最后一个收盘价留在净值里。"""
    px = panel.open if execution == "next_open" else panel.close
    member = getattr(panel, "member", None)
    lag = 1 if execution == "next_open" else 0
    mark = pd.DataFrame(panel.close).ffill().to_numpy()
    units = np.zeros(panel.close.shape[1])
    cash = 1.0
    out = np.zeros(i1 - i0 + 1)
    first = True
    marks = set(days)
    for k, i in enumerate(range(i0, i1 + 1)):
        if i in marks and (first or rebalance):
            ok = np.isfinite(px[i])
            worth = np.where(ok, px[i], mark[i])          # 当天有成交价的按成交价折钱（调出名单的也是），停牌的按最后的收盘价
            if member is not None:
                ok = ok & member[max(0, i - lag)]
            if ok.any():
                total = cash + float(np.nansum(units * worth))
                units = np.where(ok, total / ok.sum() / np.where(ok, px[i], 1.0), 0.0)
                cash = 0.0
                first = False
        out[k] = cash + float(np.nansum(units * mark[i]))
    return out
