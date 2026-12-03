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


# random_frame 只有 420 根，这段随机行情的 12 个月涨跌一直是负的：默认回看 252 日的两个策略在上面不会持仓，
# 通用用例里给它们换短一点的周期；默认参数另有用例（test_new_strategies_hold_with_default_params）。
TEST_PARAMS = {"custom": CUSTOM, "vol_target": {"lookback": 60, "vol_com": 20},
               "trend_vote": {"short": 10, "mid": 30, "long": 120}}


def _params(name):
    return normalize_params(name, TEST_PARAMS.get(name, {}))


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


def test_grid_counts_full_steps_both_ways():
    """A4：离基准价走满几整格才加减一档，向上向下一样（以前向下只要低一点点就加一档，跌 15% 多就满仓）。"""
    p = normalize_params("grid", {"step_pct": 5, "levels": 4})      # 每档 1/8 仓位，跌满 4 格（-20%）满仓
    df = make_frame([100, 99.9, 95, 104.9, 105, 85.1, 84.9, 120, 90, 80, 75])
    target = compute_target("grid", p, df, 1)                        # 基准 = 第 0 根收盘价 100
    # 100 基准；99.9 还在基准格；95 跌满 1 格；104.9 没涨满 1 格；105 涨满 1 格；85.1 跌满 2 格（-14.9%）；
    # 84.9 跌满 3 格；120 涨满 4 格清仓；90 跌满 2 格；80 跌满 4 格满仓；75 跌了 5 格，最多满仓
    np.testing.assert_allclose(target, [0.5, 0.5, 0.625, 0.5, 0.375, 0.75, 0.875, 0.0, 0.75, 1.0, 1.0])


def test_huge_or_infinite_numbers_are_rejected_politely(random_frame):
    """A6：整数参数给 inf、1e999、1e300、几百位的整数，表达式里写几百位的整数，都要变成看得懂的错误，不能抛 OverflowError。"""
    for bad, msg in (({"fast": "inf"}, "有效数字"), ({"fast": "1e999"}, "有效数字"), ({"fast": float("inf")}, "有效数字"),
                     ({"fast": float("nan")}, "有效数字"), ({"fast": 1e300}, "之间"), ({"fast": 10 ** 400}, "fast")):
        with pytest.raises(StrategyError, match=msg):
            normalize_params("ma_cross", bad)
    with pytest.raises(StrategyError, match="有效数字"):
        normalize_params("grid", {"step_pct": float("inf")})
    with pytest.raises(expr.ExprError, match="太大"):
        expr.evaluate("close > " + "9" * 400, random_frame)
    with pytest.raises(expr.ExprError, match="太大"):
        expr.evaluate("close > ma(close, 1e999)", random_frame)            # int(inf)
    with pytest.raises(expr.ExprError, match="之间"):
        expr.evaluate("close > ma(close, 1e300)", random_frame)            # 有限的大数本来就有范围检查
    params = normalize_params("custom", {"buy_when": "close > " + "9" * 400, "sell_when": "close < 1"})
    with pytest.raises(StrategyError, match="太大"):
        compute_target("custom", params, random_frame, 0)


def test_catalog_and_descriptions():
    names = [s["name"] for s in list_strategies()]
    assert names[0] == "buy_hold" and "custom" in names and len(names) == len(set(names))
    for name in STRATEGIES:
        assert describe(name, _params(name))
    assert warmup_bars("ma_cross", {"fast": 5, "slow": 120, "ma_type": "sma"}) == 365
    assert warmup_bars("custom", CUSTOM) == 245          # 表达式里最大的数字是 80（阈值也算，宁多勿少）


# ------------------------------------------------------ 这个项目自己加的三个 ----

def _bars(closes, spread=1.0):
    """最高价 = 收盘价 + spread，最低价 = 收盘价 − spread，开盘价 = 收盘价：ATR 好手算。"""
    c = np.asarray(closes, dtype=float)
    return make_frame(c, c, c + spread, c - spread)


def test_chandelier_trails_the_highest_high_since_entry():
    p = normalize_params("chandelier", {"entry": 5, "atr_period": 2, "atr_mult": 1})
    # 真实波幅 = max(2, |涨跌| + 1)。第 6 天 12.5 突破前 5 天最高价 11：ATR=(2+3.5)/2=2.75，止损线 13.5−2.75=10.75，持有；
    # 第 7 天最高价 15；第 8 天 ATR 2.25、止损线 15−2.25=12.75，收 13 还在上方；
    # 第 9 天 ATR 2、止损线 13，收 12.5 跌破，转为空仓（按最近 2 天的最高价 14 算止损线是 12，就还拿着——这里跟的是持有以来的最高价）；
    # 第 10 天没有新突破（前 5 天最高价 15），第 11 天 16.2 才重新突破
    df = _bars([10] * 6 + [12.5, 14, 13, 12.5, 12.6, 16.2])
    np.testing.assert_array_equal(compute_target("chandelier", p, df, 0), [0] * 6 + [1, 1, 1, 0, 0, 1])


def test_chandelier_stays_out_when_the_breakout_day_already_breaks_the_stop():
    p = normalize_params("chandelier", {"entry": 5, "atr_period": 2, "atr_mult": 1})
    df = _bars([10] * 6 + [12, 12.2, 12.4])
    df.loc[6, "high"] = 20.0                    # 长上影：收 12 突破了 11，但离最高价 20 超过 1 倍 ATR（6）
    np.testing.assert_array_equal(compute_target("chandelier", p, df, 0), np.zeros(9))


def _alternating(n, up, down, start=100.0):
    """一天涨 up、一天跌 down 的收盘价：波动率已知，涨跌方向由两者的大小定。"""
    r = np.where(np.arange(n) % 2 == 0, up, -down)
    return start * np.cumprod(1 + r)


def test_vol_target_sizes_by_recent_volatility_and_moves_only_at_month_starts():
    p = normalize_params("vol_target", {"lookback": 60, "vol_com": 20, "target_vol_pct": 40})
    calm = _alternating(150, 0.010, 0.008)                    # 日波动约 0.9%，年化约 14%：满仓
    wild = _alternating(150, 0.030, 0.025, calm[-1])          # 日波动约 2.75%，年化约 44%：40/44≈0.91，取 90%
    falling = _alternating(100, 0.020, 0.030, wild[-1])       # 一路跌：空仓
    df = make_frame(np.concatenate([calm, wild, falling]))
    target = compute_target("vol_target", p, df, 0)
    months = (df["date"].dt.year * 12 + df["date"].dt.month).to_numpy()
    moved = np.flatnonzero(np.diff(target)) + 1
    assert len(moved) and (months[moved] != months[moved - 1]).all()          # 只在每月第一个交易日变
    assert target[:61].max() == 0                                            # 回看 60 天以前没有动量，空仓
    assert target[100:150].min() == target[100:150].max() == 1.0
    assert target[260:300].min() == target[260:300].max() == pytest.approx(0.9)
    assert target[-20:].max() == 0


def test_trend_vote_counts_three_horizons_once_a_month():
    # 2024-01-02 起的工作日：第 22 根是 2 月 1 日，第 43 根是 3 月 1 日
    close = [10 + 0.1 * i for i in range(41)] + [14 - 0.15 * k for k in range(1, 10)]
    df = make_frame(close)
    starts = np.flatnonzero(df["date"].dt.day.to_numpy() == 1)
    assert list(starts) == [22, 43]
    # 2 月 1 日：5、10、20 天都在涨（3 票）；3 月 1 日：5 天在跌（13.55 < 13.8），10 天、20 天还在涨（2 票）
    two = compute_target("trend_vote", normalize_params("trend_vote", {"short": 5, "mid": 10, "long": 20}), df, 0)
    three = compute_target("trend_vote", normalize_params("trend_vote", {"short": 5, "mid": 10, "long": 20, "need": 3}), df, 0)
    np.testing.assert_array_equal(two, [0] * 22 + [1] * 28)        # 月中（第 41、42 根）短周期已经转跌，也不变
    np.testing.assert_array_equal(three, [0] * 22 + [1] * 21 + [0] * 7)
    with pytest.raises(StrategyError):
        compute_target("trend_vote", normalize_params("trend_vote", {"short": 30, "mid": 20, "long": 100}), df, 0)
    for bad in ({"need": 0}, {"need": 4}, {"long": 10}):
        with pytest.raises(StrategyError):
            normalize_params("trend_vote", bad)


def _long_frame(n=900, seed=11):
    rng = np.random.default_rng(seed)
    close = 30 * np.exp(np.cumsum(rng.normal(0.0008, 0.018, n)))
    high = close * (1 + np.abs(rng.normal(0, 0.008, n)))
    low = close * (1 - np.abs(rng.normal(0, 0.008, n)))
    return make_frame(close, close, high, low)


def test_new_strategies_hold_with_default_params():
    df = _long_frame()
    for name in ("chandelier", "vol_target", "trend_vote"):
        target = compute_target(name, normalize_params(name, {}), df, 300)
        assert target[300:].max() > 0 and np.abs(np.diff(target)).sum() > 0, name   # 这段一直涨，定仓的可以一直满仓


@pytest.mark.parametrize("name", ["vol_target", "trend_vote"])
def test_monthly_strategies_need_only_their_warmup(name):
    """回测从第 i0 根开始、往前只给 warmup_bars 根时，算出来的仓位和给全部历史一样（每月调整的要多留一个月）。"""
    df = _long_frame()
    params = normalize_params(name, {})
    warm = warmup_bars(name, params)
    assert warm == 283
    full = compute_target(name, params, df, 0)
    for i0 in (400, 517, 640):
        part = compute_target(name, params, df.iloc[i0 - warm:].reset_index(drop=True), warm)
        # 指数加权的波动只能近似（截掉的部分权重约 e^-3），仓位最多差一档
        np.testing.assert_allclose(part[warm - 1:], full[i0 - 1:], atol=0.1 if name == "vol_target" else 0)


def test_chandelier_needs_only_its_warmup():
    """R7：吊灯止损带状态（持有以来的最高价）。预热只够指标（默认参数 61 根）时，区间开头"是不是持有"
    取决于预热给了几根，这里的 400 个起点里有 31 个对不上；按 3 倍窗口留以后，只给预热和给全部历史一样。"""
    params = normalize_params("chandelier", {})
    warm = warmup_bars("chandelier", params)
    assert warm == 3 * 55 + 5
    for seed in range(8):
        df = _long_frame(seed=seed)
        full = compute_target("chandelier", params, df, 0)
        for i0 in range(250, 890, 13):
            part = compute_target("chandelier", params, df.iloc[i0 - warm:].reset_index(drop=True), warm)
            np.testing.assert_array_equal(part[warm - 1:], full[i0 - 1:], err_msg=f"seed={seed} i0={i0}")


def test_new_strategies_describe_and_warm_up_by_their_own_windows():
    assert describe("chandelier", normalize_params("chandelier", {})) == "55日突破 + 吊灯止损(22日ATR×3)"
    assert describe("vol_target", normalize_params("vol_target", {})) == "252日动量 + 波动率定仓(目标40%)"
    assert describe("trend_vote", normalize_params("trend_vote", {})) == "21/63/252日涨跌表决(至少2票)"
    assert warmup_bars("chandelier", normalize_params("chandelier", {})) == 170
    assert warmup_bars("chandelier", normalize_params("chandelier", {"entry": 20, "atr_period": 10})) == 65
    assert warmup_bars("vol_target", normalize_params("vol_target", {"vol_com": 120})) == 3 * 120 + 30
    assert warmup_bars("trend_vote", normalize_params("trend_vote", {"long": 750})) == 750 + 31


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


def test_optimize_by_calmar_shows_it_and_warns_about_overfitting(monkeypatch):
    """A5：按卡玛比率寻优时，结果行里要有卡玛，样本外明显变差时要给出过拟合提醒（以前卡玛不在结果行里，提醒永远不出）。"""
    rng = np.random.default_rng(3)
    n = 400
    drift = np.where(np.arange(n) < 280, 0.004, -0.004)                 # 前 70% 涨、后 30% 跌
    close = 20 * np.exp(np.cumsum(drift + rng.normal(0, 0.012, n)))
    df = make_frame(close, close, close * 1.01, close * 0.99)
    sym = parse_symbol("600000")
    monkeypatch.setattr(runner.ds, "resolve", lambda s: sym)
    monkeypatch.setattr(runner.ds, "get_history", lambda *a, **k: History(sym, df, "total_return", "", []))
    monkeypatch.setattr(runner.ds, "get_quote", lambda s: {"name": "测试股份", "lot_size": 100})
    start = df["date"].iloc[60].date()
    notes = {}
    for objective, key in (("sharpe", "sharpe"), ("calmar", "calmar")):
        r = runner.optimize("600000", "ma_trend", {"period": [5, 10, 20, 40]}, objective=objective, common={"start": start})
        best = r["top"][0]
        assert best["in_sample"][key] is not None and best["out_of_sample"][key] is not None
        assert best["in_sample"][key] > 0 > best["out_of_sample"][key]
        notes[objective] = r["notes"][-1]
    assert "过拟合迹象较强" in notes["sharpe"] and "过拟合迹象较强" in notes["calmar"]
    cmp = runner.compare(["600000"], [{"strategy": "ma_trend"}], {"start": start})
    assert "calmar" not in cmp["rows"][0]                                 # 对比表的列没变
