"""日线撮合引擎（单标的、只做多）。

规则：
- 目标仓位在 T 日收盘后确定，默认 T+1 日开盘价成交（execution="next_open"），
  也可选当日收盘价成交（execution="close"）。
- 买入数量按"手"取整；佣金（含最低收费）、印花税、过户费/规费、滑点全部计入。
- A 股：涨停价买不进、跌停价卖不出（顺延到能成交的那天）；T+1，当日买入不能当日卖出。
- 止损 / 止盈 / 移动止损按盘中最高最低价触发；跳空时按开盘价成交；
  触发后等到策略信号归零、再次给出买入信号才重新入场。
  A 股 T+1：只要有当天能卖的持仓就检查；触发时当天买入的那部分卖不了，下一个交易日开盘卖出
  （成交原因用触发的那一个，开盘跌停就顺延），卖完之前不再买入。
- 价格使用涨跌幅复权价（等价于分红再投资），下单数量和按股计费按当时的真实股价折算。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from ...markets import TradingRules


@dataclass
class EngineConfig:
    rules: TradingRules
    initial_capital: float = 100_000.0
    execution: str = "next_open"          # next_open | close
    slippage: float = 0.0005              # 单边滑点比例
    stop_loss: float | None = None        # 0.08 表示 -8% 止损
    take_profit: float | None = None
    trailing_stop: float | None = None    # 从持仓期间最高价回撤多少止损


@dataclass
class EngineResult:
    dates: list[str]
    equity: np.ndarray
    position: np.ndarray                  # 每日收盘时的仓位占比
    benchmark: np.ndarray                 # 买入持有（不计费用）
    close: np.ndarray                     # 复权收盘价
    fills: list[dict] = field(default_factory=list)
    trades: list[dict] = field(default_factory=list)
    fees: float = 0.0
    blocked_buys: int = 0                 # 因涨停没买进的次数
    blocked_sells: int = 0                # 因跌停没卖出的次数
    unaffordable: int = 0                 # 资金不够买一手的次数


def _fee(rules: TradingRules, side: str, raw_price: float, raw_shares: float) -> float:
    value = raw_price * raw_shares
    commission = value * rules.commission_rate + raw_shares * rules.commission_per_share
    commission = max(commission, rules.min_commission) if value > 0 else 0.0
    duty = value * (rules.stamp_duty_buy if side == "buy" else rules.stamp_duty_sell)
    return commission + duty + value * rules.other_fee_rate


def run(df: pd.DataFrame, target: np.ndarray, cfg: EngineConfig, i0: int, i1: int) -> EngineResult:
    """在 df 的 [i0, i1] 区间内模拟。target[j] 是第 j 根收盘后想要的仓位。"""
    if cfg.execution not in ("next_open", "close"):
        raise ValueError("execution 只能是 next_open 或 close")
    rules = cfg.rules
    o = df["open"].to_numpy(dtype=float).tolist()
    h = df["high"].to_numpy(dtype=float).tolist()
    l = df["low"].to_numpy(dtype=float).tolist()
    c = df["close"].to_numpy(dtype=float).tolist()
    f = df["factor"].to_numpy(dtype=float).tolist()
    up_o, dn_o = df["up_open"].tolist(), df["dn_open"].tolist()
    up_c, dn_c = df["up_close"].tolist(), df["dn_close"].tolist()
    date_str = df["date"].dt.strftime("%Y-%m-%d").tolist()
    tgt = [float(x) for x in target]
    lot = max(1, int(rules.lot_size))
    slip = max(0.0, cfg.slippage)
    limit = rules.has_price_limit

    n = i1 - i0 + 1
    equity = np.empty(n)
    position = np.empty(n)
    res = EngineResult(dates=date_str[i0:i1 + 1], equity=equity, position=position,
                       benchmark=np.empty(n), close=np.asarray(c[i0:i1 + 1]))

    cash = float(cfg.initial_capital)
    units = 0.0            # 持仓（复权后的股数单位）
    entry_px = 0.0         # 持仓均价（复权价，含滑点）
    peak = 0.0             # 持仓以来的最高价（到前一日为止）
    current = 0.0          # 已经执行到位的目标仓位
    stopped = False        # 止损/止盈离场后，等待信号归零
    pending_exit = ""      # 止损/止盈当天买入的部分（T+1 卖不了）等下一个交易日开盘卖出；值是触发的原因
    trade: dict | None = None
    bought_today = 0.0

    def desired(j: int) -> float:
        nonlocal stopped
        t = tgt[j] if j >= 0 else 0.0
        if stopped:
            if t <= 1e-9:
                stopped = False
            return 0.0
        return t

    def open_trade(i: int) -> dict:
        return {"entry_date": date_str[i], "entry_index": i, "cost": 0.0, "proceeds": 0.0,
                "entry_price": 0.0, "buy_units": 0.0}

    def buy(i: int, px: float, want: float) -> None:
        nonlocal cash, units, entry_px, peak, current, trade, bought_today
        value_now = units * px
        add_value = want * (cash + value_now) - value_now
        if add_value <= 0:
            current = want
            return
        exec_px = px * (1 + slip)
        raw_px = exec_px / f[i]
        shares = math.floor(min(add_value, cash) / raw_px / lot + 1e-9) * lot
        while shares > 0 and shares * raw_px + _fee(rules, "buy", raw_px, shares) > cash + 1e-9:
            shares -= lot
        if shares <= 0:
            res.unaffordable += 1
            return
        fee = _fee(rules, "buy", raw_px, shares)
        add_units = shares / f[i]
        cost = shares * raw_px
        cash -= cost + fee
        res.fees += fee
        if units <= 1e-12:
            trade = open_trade(i)
            peak = exec_px
            entry_px = exec_px
        else:
            entry_px = (entry_px * units + exec_px * add_units) / (units + add_units)
        units += add_units
        bought_today += add_units
        trade["cost"] += cost + fee
        trade["buy_units"] += add_units
        trade["entry_price"] = entry_px
        current = want
        res.fills.append({"date": date_str[i], "side": "buy", "price": round(exec_px, 4),
                          "raw_price": round(raw_px, 4), "shares": int(shares), "amount": round(cost, 2),
                          "fee": round(fee, 2), "reason": "信号"})

    def sell(i: int, px: float, want: float, reason: str) -> bool:
        nonlocal cash, units, entry_px, current, trade
        sellable = units - (bought_today if rules.t_plus_1 else 0.0)
        if sellable <= 1e-12:
            return False
        if want <= 1e-9:
            sell_units = sellable
        else:
            reduce_value = units * px - want * (cash + units * px)
            raw_n = math.floor(reduce_value / (px / f[i]) / lot + 1e-9) * lot
            sell_units = min(sellable, raw_n / f[i])
            if sell_units <= 1e-12:
                current = want
                return False
        exec_px = px * (1 - slip)
        raw_px = exec_px / f[i]
        raw_shares = sell_units * f[i]
        proceeds = sell_units * exec_px
        fee = _fee(rules, "sell", raw_px, raw_shares)
        cash += proceeds - fee
        res.fees += fee
        units -= sell_units
        trade["proceeds"] += proceeds - fee
        res.fills.append({"date": date_str[i], "side": "sell", "price": round(exec_px, 4),
                          "raw_price": round(raw_px, 4), "shares": round(raw_shares, 2),
                          "amount": round(proceeds, 2), "fee": round(fee, 2), "reason": reason})
        if units <= 1e-9:
            units = 0.0
            pnl = trade["proceeds"] - trade["cost"]
            res.trades.append({
                "entry_date": trade["entry_date"], "exit_date": date_str[i],
                "entry_price": round(trade["entry_price"], 4), "exit_price": round(exec_px, 4),
                "bars": i - trade["entry_index"], "pnl": round(pnl, 2),
                "return_pct": round(pnl / trade["cost"] * 100, 2) if trade["cost"] else 0.0,
                "exit_reason": reason, "open": False,
            })
            trade = None
            entry_px = 0.0
        if sellable >= units + sell_units - 1e-12:   # 全部可卖部分已处理
            current = want
        return True

    def rebalance(i: int, want: float, px: float, at_open: bool) -> None:
        nonlocal current
        if abs(want - current) < 1e-9:
            return
        if want > current:
            if pending_exit:                     # 止损后还有没卖完的，卖完之前不买
                return
            if limit and (up_o[i] if at_open else up_c[i]):
                res.blocked_buys += 1
                return
            buy(i, px, want)
        else:
            if units <= 1e-12:
                current = want
                return
            if limit and (dn_o[i] if at_open else dn_c[i]):
                res.blocked_sells += 1
                return
            sell(i, px, want, "信号")

    has_stops = bool(cfg.stop_loss or cfg.take_profit or cfg.trailing_stop)
    bench_base = o[i0]
    for k, i in enumerate(range(i0, i1 + 1)):
        bought_today = 0.0
        if pending_exit and units > 0:           # 前一天止损时卖不了的部分，今天开盘卖
            if limit and dn_o[i]:
                res.blocked_sells += 1
            else:
                sell(i, o[i], 0.0, pending_exit)
        if units <= 1e-12:
            pending_exit = ""
        if cfg.execution == "next_open":
            rebalance(i, desired(i - 1), o[i], True)

        sellable = units - (bought_today if rules.t_plus_1 else 0.0)
        if has_stops and not pending_exit and sellable > 1e-12:
            stop_px, stop_reason = None, ""
            if cfg.stop_loss:
                stop_px, stop_reason = entry_px * (1 - cfg.stop_loss), "止损"
            if cfg.trailing_stop:
                trail = peak * (1 - cfg.trailing_stop)
                if stop_px is None or trail > stop_px:
                    stop_px, stop_reason = trail, "移动止损"
            fill_px, reason = None, ""
            if stop_px is not None and l[i] <= stop_px:
                fill_px, reason = min(o[i], stop_px), stop_reason
            elif cfg.take_profit and h[i] >= entry_px * (1 + cfg.take_profit):
                fill_px, reason = max(o[i], entry_px * (1 + cfg.take_profit)), "止盈"
            if fill_px is not None:
                locked = limit and dn_c[i] and h[i] <= l[i] + 1e-12   # 一字跌停，全天卖不出
                if locked:
                    res.blocked_sells += 1
                elif sell(i, fill_px, 0.0, reason):
                    stopped = True
                    current = 0.0
                    if units > 1e-12:            # 当天买入的部分（T+1）留到下一个交易日开盘卖
                        pending_exit = reason
        if units > 0:
            peak = max(peak, h[i])

        if cfg.execution == "close":
            rebalance(i, desired(i), c[i], False)

        value = units * c[i]
        total = cash + value
        equity[k] = total
        position[k] = value / total if total > 0 else 0.0
        res.benchmark[k] = cfg.initial_capital * c[i] / bench_base

    if trade is not None and units > 0:   # 期末仍持仓：按最后收盘价估值，记为未平仓
        value = units * c[i1]
        pnl = trade["proceeds"] + value - trade["cost"]
        res.trades.append({
            "entry_date": trade["entry_date"], "exit_date": date_str[i1],
            "entry_price": round(trade["entry_price"], 4), "exit_price": round(c[i1], 4),
            "bars": i1 - trade["entry_index"], "pnl": round(pnl, 2),
            "return_pct": round(pnl / trade["cost"] * 100, 2) if trade["cost"] else 0.0,
            "exit_reason": "持仓中", "open": True,
        })
    res.fees = round(res.fees, 2)
    return res
