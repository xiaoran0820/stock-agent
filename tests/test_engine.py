"""撮合引擎：每个场景都能手算核对。"""

import numpy as np
import pytest

from stockagent.backtest import engine, metrics
from stockagent.markets import TradingRules, default_rules, parse_symbol

from .conftest import make_frame

FREE = TradingRules(market="US", currency="USD", lot_size=1, t_plus_1=False, commission_rate=0.0,
                    min_commission=0.0, commission_per_share=0.0, stamp_duty_buy=0.0, stamp_duty_sell=0.0,
                    other_fee_rate=0.0, periods_per_year=252, has_price_limit=False)
CN = default_rules(parse_symbol("600519"))


def run(df, target, rules=FREE, capital=1000.0, i0=0, **kw):
    cfg = engine.EngineConfig(rules=rules, initial_capital=capital, slippage=kw.pop("slippage", 0.0), **kw)
    return engine.run(df, np.asarray(target, dtype=float), cfg, i0, len(df) - 1)


def test_buy_and_hold_fills_at_next_open():
    df = make_frame([10, 11, 12, 11, 13], opens=[10, 10.5, 11.5, 12, 11.5])
    res = run(df, [1, 1, 1, 1, 1], i0=1)
    # 第 1 根开盘 10.5 买入 95 股，剩余现金 2.5
    assert res.fills == [{"date": "2024-01-03", "side": "buy", "price": 10.5, "raw_price": 10.5, "shares": 95,
                          "amount": 997.5, "fee": 0.0, "reason": "信号"}]
    np.testing.assert_allclose(res.equity, [1047.5, 1142.5, 1047.5, 1237.5])
    np.testing.assert_allclose(res.benchmark, 1000 * np.array([11, 12, 11, 13]) / 10.5)
    assert res.trades[0]["open"] is True and res.trades[0]["exit_reason"] == "持仓中"


def test_signal_executes_on_following_bar_open():
    df = make_frame([10, 11, 12, 13, 14], opens=[10, 10, 11, 12, 13])
    res = run(df, [0, 1, 1, 0, 0])
    assert [(f["date"], f["side"], f["price"]) for f in res.fills] == [
        ("2024-01-04", "buy", 11.0), ("2024-01-08", "sell", 13.0)]
    np.testing.assert_allclose(res.equity, [1000, 1000, 1090, 1180, 1180])
    t = res.trades[0]
    assert (t["pnl"], t["return_pct"], t["bars"], t["open"]) == (180.0, 18.18, 2, False)


def test_close_execution_mode():
    df = make_frame([10, 11, 12, 13, 14], opens=[10, 10, 11, 12, 13])
    res = run(df, [0, 1, 1, 0, 0], execution="close")
    assert [(f["date"], f["side"], f["price"]) for f in res.fills] == [
        ("2024-01-03", "buy", 11.0), ("2024-01-05", "sell", 13.0)]
    np.testing.assert_allclose(res.equity, [1000, 1000, 1090, 1180, 1180])


def test_a_share_fees_lots_and_stamp_duty():
    df = make_frame([10, 10, 10, 10])
    res = run(df, [1, 1, 0, 0], rules=CN, capital=100_000)
    buy, sell = res.fills
    # 1 万股要 100,026 元（含费）买不起，降到 9900 股：佣金 24.75 + 过户费 0.99
    assert (buy["shares"], buy["fee"]) == (9900, 25.74)
    # 卖出：佣金 24.75 + 印花税 49.5 + 过户费 0.99
    assert (sell["shares"], sell["fee"]) == (9900, 75.24)
    assert res.fees == 100.98
    assert res.equity[-1] == pytest.approx(99_899.02)
    assert res.trades[0]["pnl"] == -100.98


def test_minimum_commission_applies():
    df = make_frame([10, 10, 10])
    res = run(df, [1, 1, 1], rules=CN, capital=10_000)
    assert (res.fills[0]["shares"], res.fills[0]["fee"]) == (900, 5.09)   # 佣金不足 5 元按 5 元


def test_slippage_moves_fill_prices_against_you():
    df = make_frame([10, 10, 10, 10])
    res = run(df, [1, 1, 0, 0], slippage=0.01)
    assert [f["price"] for f in res.fills] == [10.1, 9.9]


def test_limit_up_blocks_buy_until_tradable():
    df = make_frame([10, 11, 11.5, 12], up_open=[False, True, False, False])
    res = run(df, [1, 1, 1, 1], rules=CN, capital=100_000)
    assert res.blocked_buys == 1
    assert res.fills[0]["date"] == "2024-01-04"            # 顺延一天


def test_limit_down_blocks_sell_until_tradable():
    df = make_frame([10, 10, 9, 8.1, 8], dn_open=[False, False, False, True, False])
    res = run(df, [1, 1, 0, 0, 0], rules=CN, capital=100_000)
    assert res.blocked_sells == 1
    assert [(f["side"], f["date"]) for f in res.fills] == [("buy", "2024-01-03"), ("sell", "2024-01-08")]


def test_unaffordable_lot_is_reported():
    df = make_frame([1500, 1500, 1500])
    res = run(df, [1, 1, 1], rules=CN, capital=100_000)     # 一手 15 万
    assert res.fills == [] and res.unaffordable >= 1
    np.testing.assert_allclose(res.equity, 100_000)


def test_stop_loss_respects_t_plus_1():
    # 第 1 根开盘 10 买入，当天最低 8；A 股当天不能卖，次日开盘 9 低开直接按开盘价止损
    df = make_frame([9.8, 9.0, 8.6, 8.8], opens=[10, 10, 9.0, 8.7], lows=[9.8, 8.0, 8.5, 8.6])
    res = run(df, [1, 1, 1, 1], rules=CN, capital=100_000, stop_loss=0.05)
    sell = res.fills[1]
    assert (sell["date"], sell["price"], sell["reason"]) == ("2024-01-04", 9.0, "止损")


def test_stop_loss_same_day_on_t_plus_0_market():
    df = make_frame([9.8, 9.0, 8.6, 8.8], opens=[10, 10, 9.0, 8.7], lows=[9.8, 8.0, 8.5, 8.6])
    res = run(df, [1, 1, 1, 1], stop_loss=0.05)
    sell = res.fills[1]
    assert (sell["date"], sell["price"], sell["reason"]) == ("2024-01-03", 9.5, "止损")   # 开盘在止损价上方，按止损价成交


def test_no_reentry_after_stop_until_signal_resets():
    closes = [10, 9, 9.5, 10, 10.5, 11, 11.5]
    df = make_frame(closes, opens=[10, 10, 9, 9.5, 10, 10.5, 11], lows=[10, 8.9, 9, 9.5, 10, 10.5, 11])
    stay_long = run(df, [1] * 7, stop_loss=0.05)
    assert [f["side"] for f in stay_long.fills] == ["buy", "sell"]            # 信号一直为多：止损后不再进场
    reset = run(df, [1, 1, 0, 1, 1, 1, 1], stop_loss=0.05)
    assert [f["side"] for f in reset.fills] == ["buy", "sell", "buy"]         # 信号归零后重新给出，才再次进场
    assert reset.fills[2]["date"] == "2024-01-08"


def test_take_profit_and_gap_up():
    df = make_frame([10, 11.2, 11.3], opens=[10, 10, 11.4], highs=[10, 11.5, 11.5])
    res = run(df, [1, 1, 1], take_profit=0.10)
    assert (res.fills[1]["price"], res.fills[1]["reason"]) == (11.0, "止盈")
    gap = make_frame([10, 10.5, 11.6], opens=[10, 10, 11.4], highs=[10, 10.6, 11.7])
    res2 = run(gap, [1, 1, 1], take_profit=0.10)
    assert res2.fills[1]["price"] == 11.4                                      # 高开越过止盈价，按开盘价


def test_trailing_stop_uses_peak_up_to_previous_bar():
    df = make_frame([10.4, 11.8, 10.6, 10.5], opens=[10, 10, 10.6, 11.5],
                    highs=[10.5, 10.5, 12, 11.6], lows=[10, 10, 10.5, 10.5])
    res = run(df, [1, 1, 1, 1], trailing_stop=0.10)
    # 第 2 根的高点 12 要到第 3 根才生效：止损线 12 × 0.9 = 10.8
    assert (res.fills[1]["date"], res.fills[1]["price"], res.fills[1]["reason"]) == ("2024-01-05", 10.8, "移动止损")


def test_lot_rounding_uses_real_share_price():
    # 复权因子 0.5：复权价 5 元对应当时真实股价 10 元，一手 100 股要 1000 元
    df = make_frame([5, 5, 6], factor=[0.5, 0.5, 0.5])
    res = run(df, [1, 1, 1], rules=CN, capital=1_050)
    buy = res.fills[0]
    assert (buy["shares"], buy["raw_price"], buy["amount"]) == (100, 10.0, 1000.0)
    assert res.equity[-1] == pytest.approx(1_050 - 1000 - buy["fee"] + 200 * 6)   # 200 个复权单位 × 6


def test_partial_targets_rebalance_in_steps():
    df = make_frame([10] * 6)
    res = run(df, [0.5, 0.5, 1.0, 1.0, 0.0, 0.0])
    assert [(f["side"], f["shares"]) for f in res.fills] == [("buy", 50), ("buy", 50), ("sell", 100.0)]
    np.testing.assert_allclose(res.position, [0, 0.5, 0.5, 1.0, 1.0, 0.0])
    assert len(res.trades) == 1 and res.trades[0]["pnl"] == 0.0


def test_metrics_on_known_curve():
    dates = ["2024-01-02", "2024-01-03", "2024-01-04"]
    eq = np.array([110.0, 99.0, 121.0])
    stats = metrics.curve_stats(dates, eq, 100.0, 252)
    assert stats["total_return_pct"] == 21.0
    assert stats["max_drawdown_pct"] == -10.0
    assert (stats["max_drawdown_peak"], stats["max_drawdown_trough"], stats["max_drawdown_recovered"]) == (
        "2024-01-02", "2024-01-03", "2024-01-04")
    assert stats["annual_return_pct"] is None and stats["sharpe"] is None     # 样本太短不做年化
    np.testing.assert_allclose(metrics.drawdown_series(eq, 100.0), [0, -0.1, 0])


def test_trade_stats():
    trades = [{"pnl": 100, "return_pct": 10.0, "bars": 5, "open": False},
              {"pnl": -50, "return_pct": -5.0, "bars": 3, "open": False},
              {"pnl": -20, "return_pct": -2.0, "bars": 2, "open": False},
              {"pnl": 30, "return_pct": 3.0, "bars": 4, "open": True}]
    s = metrics.trade_stats(trades)
    assert (s["trades"], s["closed_trades"], s["open_position"]) == (4, 3, True)
    assert s["win_rate_pct"] == 33.3
    assert (s["avg_win_pct"], s["avg_loss_pct"], s["payoff_ratio"]) == (10.0, -3.5, 2.86)
    assert s["profit_factor"] == 1.43 and s["max_consecutive_losses"] == 2


def test_yearly_returns_split_by_calendar_year():
    dates = ["2023-12-28", "2023-12-29", "2024-01-02", "2024-01-03"]
    out = metrics.yearly_returns(dates, np.array([100, 110, 121, 133.1]), np.array([100, 100, 90, 99.0]), 100.0)
    assert out == [{"year": "2023", "strategy_pct": 10.0, "benchmark_pct": 0.0},
                   {"year": "2024", "strategy_pct": 21.0, "benchmark_pct": -1.0}]


def test_stop_loss_on_an_add_on_day_sells_what_can_be_sold():
    """A7：A 股加仓那天也要查止损。01-03 开盘买 5000 股，01-04 开盘加 4900 股、盘中最低 9.0 跌破止损线 9.5：
    01-03 买的 5000 股当天按 9.5 卖出；当天买的 4900 股 T+1 卖不了，01-05 开盘按 9.9 卖出，原因都是"止损"。"""
    df = make_frame([10, 10, 9.9, 9.9], opens=[10, 10, 10, 9.9], lows=[10, 10, 9.0, 9.8])
    res = run(df, [0.5, 1, 1, 1], rules=CN, capital=100_000, stop_loss=0.05)
    assert [(f["date"], f["side"], f["shares"], f["price"], f["reason"]) for f in res.fills] == [
        ("2024-01-03", "buy", 5000, 10.0, "信号"), ("2024-01-04", "buy", 4900, 10.0, "信号"),
        ("2024-01-04", "sell", 5000, 9.5, "止损"), ("2024-01-05", "sell", 4900, 9.9, "止损")]
    # 费用：买 50000×0.025%+0.001% = 13.00、49000 → 12.74；卖再加 0.05% 印花税：47500 → 36.10、48510 → 36.8676
    assert [f["fee"] for f in res.fills] == [13.0, 12.74, 36.1, 36.87]
    assert res.equity[-1] == pytest.approx(100_000 - 50_013 - 49_012.74 + 47_500 - 36.1 + 48_510 - 36.8676)
    assert res.position[-1] == 0
    assert len(res.trades) == 1 and res.trades[0]["exit_date"] == "2024-01-05" and res.trades[0]["exit_reason"] == "止损"
    assert not res.trades[0]["open"]
    # 收盘成交的方式不受影响：止损检查时当天还没买，整个仓位当天按 9.5 卖完
    close_mode = run(df, [0.5, 1, 1, 1], rules=CN, capital=100_000, stop_loss=0.05, execution="close")
    assert [(f["date"], f["side"], f["reason"]) for f in close_mode.fills][-1] == ("2024-01-04", "sell", "止损")
    assert close_mode.position[-1] == 0


def test_rest_of_a_stopped_position_waits_out_limit_down_opens_and_blocks_new_buys():
    """A7：止损那天买入的部分，后面几天开盘跌停卖不出就顺延（计入 blocked_sells）；没卖完之前，信号重新给出买入也不买。"""
    dn = [False, False, False, True, True, True, False]
    df = make_frame([10, 10, 9.9, 9.0, 8.1, 7.3, 7.5], opens=[10, 10, 10, 9.0, 8.1, 7.3, 7.4],
                    lows=[10, 10, 9.0, 8.9, 8.1, 7.3, 7.3], dn_open=dn)
    res = run(df, [0.5, 1, 1, 0, 1, 1, 1], rules=CN, capital=100_000, stop_loss=0.05)
    assert [(f["date"], f["side"], f["reason"]) for f in res.fills] == [
        ("2024-01-03", "buy", "信号"), ("2024-01-04", "buy", "信号"), ("2024-01-04", "sell", "止损"),
        ("2024-01-10", "sell", "止损"), ("2024-01-10", "buy", "信号")]
    assert res.blocked_sells == 3
    assert res.fills[3]["shares"] == 4900 and res.fills[3]["price"] == 7.4
    assert res.trades[0]["exit_date"] == "2024-01-10" and res.trades[0]["exit_reason"] == "止损"
