import numpy as np
import pandas as pd
import pytest

from stockagent import indicators as ind
from stockagent.backtest import expr, runner
from stockagent.backtest.strategies import (STRATEGIES, StrategyError, compute_target, describe,
                                            list_strategies, normalize_params, warmup_bars)
from stockagent.data.service import History
from stockagent.markets import parse_symbol

from .conftest import make_frame

CUSTOM = {"buy_when": "cross_above(ma(close, 5), ma(close, 20)) and volume > 0.5 * ma(volume, 20)",
          "sell_when": "close < ma(close, 20) or rsi(14) > 80"}


def _params(name):
    return normalize_params(name, CUSTOM if name == "custom" else {})


@pytest.mark.parametrize("name", list(STRATEGIES))
def test_strategies_never_look_ahead(name, random_frame):
    """只给到第 t 天的数据算出的仓位，必须等于用全部数据算出的第 t 天仓位。"""
    params = _params(name)
    full = compute_target(name, params, random_frame, 100)
    assert full.min() >= 0 and full.max() <= 1
    for t in (130, 211, 305, 419):
        part = compute_target(name, params, random_frame.iloc[:t + 1].reset_index(drop=True), 100)
        assert part[-1] == pytest.approx(full[t]), f"{name} 在第 {t} 天用到了未来数据"


def test_strategies_actually_trade(random_frame):
    for name in STRATEGIES:
        target = compute_target(name, _params(name), random_frame, 100)
        assert target.max() > 0, f"{name} 从不持仓"
        if name != "buy_hold":
            assert np.abs(np.diff(target)).sum() > 0, f"{name} 仓位从不变化"


def test_ma_cross_matches_manual_calculation():
    close = [10] * 6 + [11, 12, 13, 14, 13, 12, 11, 10, 9, 8]
    df = make_frame(close)
    target = compute_target("ma_cross", normalize_params("ma_cross", {"fast": 2, "slow": 4}), df, 0)
    s = pd.Series(close, dtype=float)
    expected = (s.rolling(2).mean() > s.rolling(4).mean()).astype(float).to_numpy()
    np.testing.assert_array_equal(target, expected)
    assert target[:6].sum() == 0 and target[6] == 1 and target[-1] == 0


def test_normalize_params_validation():
    assert normalize_params("ma_cross", {"fast": "10"}) == {"fast": 10, "slow": 20, "ma_type": "sma"}
    assert normalize_params("macd", {"above_zero": "true"})["above_zero"] is True
    for bad in ({"fast": 1}, {"fast": 5.5}, {"nope": 3}, {"ma_type": "wma"}, {"slow": 9999}):
        with pytest.raises(StrategyError):
            normalize_params("ma_cross", bad)
    with pytest.raises(StrategyError):
        normalize_params("no_such_strategy", {})
    with pytest.raises(StrategyError):
        normalize_params("custom", {"buy_when": "close > 1"})                 # 缺卖出条件
    with pytest.raises(StrategyError):
        compute_target("ma_cross", normalize_params("ma_cross", {"fast": 30, "slow": 20}), make_frame([1] * 50), 0)


def test_catalog_and_descriptions():
    names = [s["name"] for s in list_strategies()]
    assert names[0] == "buy_hold" and "custom" in names and len(names) == len(set(names))
    for name in STRATEGIES:
        assert describe(name, _params(name))
    assert warmup_bars("ma_cross", {"fast": 5, "slow": 120, "ma_type": "sma"}) == 365
    assert warmup_bars("custom", CUSTOM) == 245          # 表达式里最大的数字是 80（阈值也算，宁多勿少）


# ------------------------------------------------------------ 指标口径 ----

def test_indicator_reference_values():
    c = pd.Series([10, 10.5, 10.2, 10.8, 11.0, 10.6, 10.9, 11.4, 11.2, 11.8], dtype=float)
    assert ind.sma(c, 3).iloc[-1] == pytest.approx((11.4 + 11.2 + 11.8) / 3)
    e = c.iloc[0]
    for x in c.iloc[1:]:
        e = (2 * x + 2 * e) / 4                                              # EMA(3)
    assert ind.ema(c, 3).iloc[-1] == pytest.approx(e)
    k, d, j = ind.kdj(c + 0.2, c - 0.2, c, 5, 3, 3)
    assert j.iloc[-1] == pytest.approx(3 * k.iloc[-1] - 2 * d.iloc[-1])
    assert 0 <= ind.rsi(c, 5).iloc[-1] <= 100
    up, mid, low = ind.boll(c, 5, 2)
    assert mid.iloc[-1] == pytest.approx(c.iloc[-5:].mean())
    assert up.iloc[-1] - mid.iloc[-1] == pytest.approx(2 * c.iloc[-5:].std(ddof=1))
    rising = pd.Series(np.arange(1, 40, dtype=float))
    assert ind.rsi(rising, 14).iloc[-1] == pytest.approx(100.0)              # 只涨不跌


def test_indicator_snapshot_is_descriptive(random_frame):
    snap = ind.snapshot(random_frame)
    assert set(snap["ma"]) == {"ma5", "ma10", "ma20", "ma60", "ma120", "ma250"}
    assert snap["states"] and all(isinstance(s, str) for s in snap["states"])
    assert "建议" not in "".join(snap["states"]) and "买入" not in "".join(snap["states"])


# -------------------------------------------------------------- 表达式 ----

@pytest.mark.parametrize("text", [
    "close > ma(close, 20)",
    "MA(C,5) > MA(C,20) and V > 1.5*MA(V,20)",
    "cross(ema(close,12), ema(close,26)) or rsi(6) < 20",
    "not (close < boll_lower(20, 2)) & (macd_hist() > 0)",
    "low <= llv(low, 20) || kdj_j() < 0",
    "0.95 * hhv(high, 60) < close <= hhv(high, 60)",
    "abs(pct_change(close, 5)) > 0.03 and max(open, close) > ref(close, 1)",
    "close > ma(close，20）",                                                # 全角标点
])
def test_expressions_evaluate(text, random_frame):
    out = expr.evaluate(text, random_frame)
    assert out.dtype == bool and len(out) == len(random_frame)


@pytest.mark.parametrize("text", [
    "__import__('os').system('id')",
    "close.__class__",
    "close[0] > 1",
    "(lambda: 1)()",
    "open('x')",
    "[c for c in close]",
    "close > 'abc'",
    "close ** 2 > 1",
    "ma(close, 0) > 1",
    "ma(close, 99999) > 1",
    "ma(close, 2.5) > 1",
    "ref(close, -1) > close",                                                # 负周期 = 偷看未来
    "foo(close) > 1",
    "bar > 1",
    "ma(close) > 1",
    "close + 1",                                                             # 不是条件
    "ma(close, n=5) > 1",
    "close > 1; import os",
    "",
    "1 +",
    "close > 1 if True else close < 1",
])
def test_expressions_reject_unsafe_or_invalid(text, random_frame):
    with pytest.raises(expr.ExprError):
        expr.evaluate(text, random_frame)


def test_expression_limits(random_frame):
    with pytest.raises(expr.ExprError):
        expr.evaluate("close > 1 and " * 80 + "close > 1", random_frame)      # 超长
    assert expr.max_window("ma(close, 5) > ma(close, 120) and rsi(14) < 30") == 120


# ------------------------------------------------- 回测入口（不联网）----

@pytest.fixture
def offline(monkeypatch, random_frame):
    sym = parse_symbol("600000")
    hist = History(sym, random_frame, "total_return", "", [{"date": "2024-06-03", "ratio": 0.98, "text": "10派5元"}])
    monkeypatch.setattr(runner.ds, "resolve", lambda s: sym)
    monkeypatch.setattr(runner.ds, "get_history", lambda *a, **k: hist)
    monkeypatch.setattr(runner.ds, "get_quote", lambda s: {"name": "测试股份", "lot_size": 100})
    return random_frame


def test_run_backtest_end_to_end(offline):
    start = offline["date"].iloc[100].date()
    r = runner.run_backtest(runner.BacktestSpec("600000", "ma_cross", {"fast": 5, "slow": 20}, start=start))
    assert r["name"] == "测试股份" and r["period"]["start"] == start.isoformat()
    assert len(r["series"]["dates"]) == len(r["series"]["equity"]) == r["period"]["bars"] == 320
    assert r["settings"]["capital_auto"] is True and r["settings"]["initial_capital"] >= 100_000
    m = r["metrics"]
    assert m["trades"] >= 1 and m["max_drawdown_pct"] <= 0 and "benchmark" in m
    assert r["series"]["equity"][-1] == m["final_equity"]
    s = runner.summarize(r)
    assert "series" not in s and "fills" not in s and len(s["trades_sample"]) <= 6
    assert s["corporate_actions_adjusted"] == 1


def test_buy_hold_tracks_benchmark_minus_costs(offline):
    start = offline["date"].iloc[100].date()
    r = runner.run_backtest(runner.BacktestSpec("600000", "buy_hold", start=start, slippage_pct=0))
    m = r["metrics"]
    assert abs(m["total_return_pct"] - m["benchmark"]["total_return_pct"]) < 1.0   # 只差手数取整和手续费
    assert m["exposure_pct"] == 100.0


@pytest.mark.parametrize("kwargs,msg", [
    ({"strategy": "nope"}, "没有名为"),
    ({"params": {"fast": 50, "slow": 20}}, "快线周期"),
    ({"initial_capital": 10}, "初始资金"),
    ({"execution": "now"}, "execution"),
    ({"stop_loss_pct": 500}, "止损"),
    ({"start": "2030-01-01", "end": "2029-01-01"}, "开始日期"),
    ({"start": "not-a-date"}, "日期格式"),
])
def test_run_backtest_reports_clear_errors(offline, kwargs, msg):
    with pytest.raises(runner.BacktestError, match=msg):
        runner.run_backtest(runner.BacktestSpec("600000", **{"strategy": "ma_cross", **kwargs}))


def test_low_capital_produces_explanatory_note(offline):
    start = offline["date"].iloc[100].date()
    r = runner.run_backtest(runner.BacktestSpec("600000", "buy_hold", start=start, initial_capital=1_000))
    assert r["metrics"]["trades"] == 0
    assert any("不够买入一手" in n for n in r["notes"])


def test_compare_and_optimize(offline):
    start = offline["date"].iloc[100].date()
    cmp = runner.compare(["600000"], [{"strategy": "buy_hold"}, {"strategy": "ma_cross", "params": {"fast": 5, "slow": 20}},
                                      {"strategy": "rsi", "label": "RSI 反弹"}, {"strategy": "bogus"}],
                         {"start": start})
    assert [r["label"] for r in cmp["rows"]] == ["买入持有", "5/20日双均线", "RSI 反弹"]
    assert len(cmp["errors"]) == 1 and cmp["errors"][0]["strategy"] == "bogus"
    curves = cmp["series"]["curves"]
    assert curves[0]["benchmark"] is True and len(curves) == 3        # 买入持有本身充当参照线
    no_bh = runner.compare(["600000"], [{"strategy": "ma_cross"}, {"strategy": "macd"}], {"start": start})
    assert [c["label"] for c in no_bh["series"]["curves"]][0] == "买入持有（不计费用）"
    assert len(no_bh["series"]["curves"]) == 3
    assert all(len(c["values"]) == len(cmp["series"]["dates"]) for c in curves)

    opt = runner.optimize("600000", "ma_cross", {"fast": [3, 5, 10, 30], "slow": [20, 30]}, common={"start": start})
    assert opt["skipped_invalid"] == 2                      # fast=30 与 slow=20/30 的组合不合法
    assert 1 <= len(opt["top"]) <= 5 and opt["tested"] <= 6
    assert opt["in_sample_period"]["end"] < opt["out_of_sample_period"]["start"]
    scores = [row["in_sample"]["sharpe"] for row in opt["top"]]
    assert scores == sorted(scores, reverse=True)
    with pytest.raises(runner.BacktestError):
        runner.optimize("600000", "ma_cross", {"fast": list(range(2, 40)), "slow": list(range(40, 60))})
