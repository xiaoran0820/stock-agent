"""A 股练、美股和日本股票验（rl_pool.py）：一起练和单独练的关系、规律能不能带到没见过的股票上、
不偷看测试期、半仓、按规则抽样、「能用」的判定。用合成行情，不联网。"""

import numpy as np
import pytest

from stockagent.backtest import rl, rl_pool, rl_tune, runner
from stockagent.data.service import History
from stockagent.markets import parse_symbol

from .conftest import make_frame

N = 2800                       # 2016-01 到 2026-09 左右的交易日，覆盖 rl_pool 里写死的训练期、验证段和测试期


def regime(seed: int, drift: float = 0.004, period: int = 60):
    """涨一段、跌一段交替：看 20 日涨跌就知道身处哪一段，学得会的猴子应该涨段拿着、跌段空仓。"""
    rng = np.random.default_rng(seed)
    phase = rng.integers(0, period)
    r = np.where(((np.arange(N) + phase) // period) % 2 == 0, drift, -drift) + rng.normal(0, 0.01, N)
    close = 30 * np.exp(np.cumsum(r))
    open_ = np.concatenate([[close[0]], close[:-1]]) * (1 + rng.normal(0, 0.002, N))
    df = make_frame(close, open_, start="2016-01-04")
    df["volume"] = rng.uniform(5e5, 5e6, N)
    return df


def rewrite_after(df, day: str, seed: int = 5):
    """把 day 之后的行情整个改掉。"""
    out = df.copy()
    k = int(np.searchsorted(out["date"].to_numpy(), np.datetime64(day), side="right"))
    rng = np.random.default_rng(seed)
    scale = np.exp(np.cumsum(rng.normal(0.01, 0.05, len(out) - k)))
    for col in ("open", "high", "low", "close", "raw_open", "raw_high", "raw_low", "raw_close"):
        out.loc[k:, col] = out.loc[k:, col].to_numpy() * scale
    out.loc[k:, "volume"] = out.loc[k:, "volume"].to_numpy()[::-1]
    return out


@pytest.fixture
def basket(monkeypatch):
    """几只合成股票：{代码: DataFrame} → 和 Basket.data 一样的 {代码: (BacktestSpec, 准备好的行情)}。"""
    frames = {}
    monkeypatch.setattr(runner.ds, "resolve", lambda s: parse_symbol(s) if isinstance(s, str) else s)
    monkeypatch.setattr(runner.ds, "get_quote", lambda s: {"name": f"测试{s.code}", "lot_size": 100})
    monkeypatch.setattr(runner.ds, "get_history",
                        lambda sym, *a, **k: History(sym, frames[sym.canonical], "total_return", "", []))

    def use(**dfs) -> dict:
        frames.clear()
        frames.update({parse_symbol(code).canonical: df for code, df in dfs.items()})
        out = {}
        for code in dfs:
            bt = rl.backtest_spec(rl.RLSpec(symbol=code, start="2016-01-01", end="2027-01-01"))
            out[code] = (bt, runner._prepare(bt, rl_pool.WARMUP))
        return out

    return use


def small(**over):
    base = dict(fset="base", sizes="full", epochs=12, monkeys=3)
    return rl_pool.Config(**{**base, **over})


# ---------------------------------------------------------------- 训练 ----

def test_one_stock_pool_is_the_single_stock_trainer(basket):
    data = basket(**{"600000": regime(1)})
    _, prep = data["600000"]
    raw = rl_pool.raw_features(prep, None)
    split = rl_pool.first_on_or_after(prep, "2023-11-27")
    env, _, ta = rl_pool.make_env(prep, raw, rl_pool.FEATURE_SETS["base"], split - 1)
    span = (ta, split - 3)
    for preset in (rl.PRESETS["steady"], rl.PRESETS["cyber"], rl.custom_preset({"miss": 0.1, "risk": 1})):
        single = rl._train(env, preset, span, 15, 42, set(), span)[0]
        pooled = rl_pool.train_pool([(env, span)], rl.N_MARKET, (0.0, 1.0), preset, 15, 42)
        assert pooled == single                       # 一只股票、只有空仓满仓时，就是原来的训练


def test_a_pattern_learned_on_some_stocks_carries_to_a_new_one(basket):
    codes = ["600000", "600001", "600002", "600003"]
    data = basket(**{c: regime(i + 1) for i, c in enumerate(codes)}, **{"600004": regime(99)})
    cfg = small()
    stocks = []
    for c in codes:
        _, prep = data[c]
        split = rl_pool.first_on_or_after(prep, "2023-11-27")
        env, _, ta = rl_pool.make_env(prep, rl_pool.raw_features(prep, None), rl_pool.FEATURE_SETS["base"], split - 1)
        stocks.append((env, (ta, split - 3)))
    policy = rl_pool._train_policy(cfg, stocks, seed=3)
    _, new = data["600004"]                           # 一只没练过的股票，分档只用它自己测试期以前的数据
    lo = rl_pool.first_on_or_after(new, "2023-11-27")
    env, _, _ = rl_pool.make_env(new, rl_pool.raw_features(new, None), rl_pool.FEATURE_SETS["base"], lo - 1)
    st = rl_pool._window_stats(new, env, policy, (lo, new.i1 - 2), (0.0, 1.0), seed=3)
    assert st["return_pct"] > st["bh_return_pct"] + 10 and st["beat_pct"] >= 90


def test_training_never_sees_the_test_period(basket):
    codes = ["600000", "600001", "600002"]
    first = basket(**{c: regime(i + 1) for i, c in enumerate(codes)}, **{"510300": regime(50)})
    second = basket(**{c: rewrite_after(regime(i + 1), rl_pool.SPLIT, i) for i, c in enumerate(codes)},
                    **{"510300": rewrite_after(regime(50), rl_pool.SPLIT, 9)})
    cfg = small(fset="market")
    pols = []
    for data in (first, second):
        rl_pool._init_worker(None, data)
        pols.append(rl_pool._final_policy_job((cfg, 4, codes))[1])
    assert pols[0] == pols[1]                         # 训练池的测试期、大盘的测试期都改了，练出来的一模一样
    _, a = first["600000"]
    _, b = second["600000"]
    lo = rl_pool.first_on_or_after(a, "2023-11-27")
    edges = [rl_pool.make_env(p, rl_pool.raw_features(p, None), rl_pool.FEATURE_SETS["long"], lo - 1)[1] for p in (a, b)]
    assert edges[0] == edges[1]                       # 检验股票的分档也只看测试期以前


def test_market_feature_only_uses_the_past(basket):
    data = basket(**{"600000": regime(1), "510300": regime(2)})
    _, stock = data["600000"]
    _, proxy = data["510300"]
    mk = rl_pool.market_series(proxy)
    full = rl_pool.raw_features(stock, mk)["market"]
    cut = rl_pool.market_series(proxy).loc[:"2020-06-30"]   # 只给到 2020-06-30 的大盘数据
    part = rl_pool.raw_features(stock, cut)["market"]
    k = rl_pool.last_on_or_before(stock, "2020-06-30")
    np.testing.assert_array_equal(part[:k + 1], full[:k + 1])


# ---------------------------------------------------------------- 半仓 ----

def test_half_positions_cost_and_earn_half(basket):
    data = basket(**{"600000": regime(1)})
    _, prep = data["600000"]
    lo = rl_pool.first_on_or_after(prep, "2023-11-27")
    env, _, _ = rl_pool.make_env(prep, rl_pool.raw_features(prep, None), rl_pool.FEATURE_SETS["base"], lo - 1)
    sizes = rl_pool.SIZES["half"]
    always_half = [1] * (rl.N_MARKET * rl_pool.n_pos(sizes))
    daily, pos = rl_pool.simulate(env, always_half, (lo, lo + 99), sizes)
    ret = np.asarray(env.ret[lo:lo + 100])
    assert (pos == 0.5).all()
    assert daily[0] == pytest.approx((1 - 0.5 * env.buy_cost) * (1 + 0.5 * ret[0]) - 1)
    np.testing.assert_allclose(daily[1:], 0.5 * ret[1:])
    tgt = rl_pool.targets(env, always_half, lo, prep.i1, len(prep.hist.df), sizes)
    assert set(np.unique(tgt[lo:prep.i1 + 1])) == {0.5}
    from stockagent.backtest import engine
    res = engine.run(prep.hist.df, tgt, prep.cfg, lo, prep.i1)
    assert 0.4 < float(np.median(res.position[5:])) < 0.6   # 回测引擎真的只买了一半


def test_position_states_split_by_size():
    assert rl_pool.n_pos((0.0, 1.0)) == rl.N_POS and rl_pool.n_pos((0.0, 0.5, 1.0)) == 7
    assert rl_pool.pos_state(0, 10.0, 0.0) == 0
    assert [rl_pool.pos_state(1, c, 10.0) for c in (10.5, 9.8, 9.5)] == [1, 2, 3]   # 和 rl.py 的四种持仓状态一样
    assert [rl_pool.pos_state(2, c, 10.0) for c in (10.5, 9.8, 9.5)] == [4, 5, 6]


def test_vote_prefers_smaller_positions_on_ties():
    q1 = [0.0, 2.0, 1.0] + [0.0] * 3                   # 状态 0：猴子 1 选半仓
    q2 = [0.0, 1.0, 2.0] + [0.0] * 3                   # 猴子 2 选满仓
    assert rl_pool.vote([q1, q2], 2, 3) == [1, 0]     # 一票对一票取小的；都没练过的状态空仓
    assert rl_pool.vote([q1, q2, q2], 2, 3) == [2, 0]


# ---------------------------------------------------------------- 抽样 ----

def test_drawing_follows_the_rule_only():
    codes = [f"{i:06d}" for i in range(50)]
    picked, passed = rl_pool.draw(codes, 10, lambda c: None if int(c) % 3 else "行情太短", skip=("000004",))
    again, _ = rl_pool.draw(list(reversed(codes)), 10, lambda c: None if int(c) % 3 else "行情太短", skip=("000004",))
    assert picked == again                             # 名单的排列顺序不影响结果
    assert len(picked) == 10 and all(int(c) % 3 for c in picked) and "000004" not in picked
    assert set(passed.values()) <= {"行情太短", "规则排除"}
    assert rl_pool.draw(codes, 10, lambda c: None, seed=1)[0] != rl_pool.draw(codes, 10, lambda c: None, seed=2)[0]


def test_universe_file_lists_where_the_names_came_from():
    u = rl_pool.universe()
    assert len(u["csi300"]["成分"]) == 300 and all(len(c) == 6 for c in u["csi300"]["成分"])
    assert len(u["sp500"]["代码"]) == 503 and set(rl_pool.US_SEEN) <= set(u["sp500"]["代码"])
    assert set(rl_pool.SECOND_CLASS) <= set(u["sp500"]["代码"])
    assert "EWJ" in u["japan_adr"]["代码"] and all(u[k]["来源" if k != "japan_adr" else "规则"] for k in u if k != "说明")


# ---------------------------------------------------------------- 判定 ----

def _row(sym, seed, sharpe, bh, beat):
    return {"sym": sym, "name": sym, "group": "US", "seed": seed, "sharpe": sharpe, "bh_sharpe": bh,
            "return_pct": 0.0, "bh_return_pct": 0.0, "mdd_pct": -10.0, "bh_mdd_pct": -20.0, "exposure_pct": 50.0,
            "switches": 1.0, "trades": 3, "fees_pct": 0.1, "beat_pct": beat}


def test_usable_needs_both_rules():
    good = [_row("A", 1, 0.9, 0.8, 70), _row("A", 2, 0.7, 0.8, 60), _row("B", 1, 0.5, 0.4, 65)]
    v = rl_pool.verdict(good)
    assert v["stocks"] == 2 and v["sharpe"] == pytest.approx((0.8 + 0.5) / 2) and v["usable"]
    weak_timing = [_row("A", 1, 0.9, 0.8, 55), _row("B", 1, 0.5, 0.4, 50)]
    assert rl_pool.verdict(weak_timing)["pass_sharpe"] and not rl_pool.verdict(weak_timing)["usable"]
    lags = [_row("A", 1, 0.5, 0.8, 80), _row("B", 1, 0.3, 0.4, 70)]
    assert rl_pool.verdict(lags)["pass_random"] and not rl_pool.verdict(lags)["usable"]


def test_check_runs_end_to_end(basket):
    codes = ["600000", "600001"]
    data = basket(**{c: regime(i + 1) for i, c in enumerate(codes)}, **{"510300": regime(7)},
                  **{"SPY": regime(8), "EWJ": regime(9), "MSFT": regime(10), "TM": regime(11)})
    sample = {"pool": codes, "us": ["MSFT"], "jp": ["TM", "EWJ"]}
    res = rl_pool.check(small(sizes="half"), sample, seeds=(1, 2), data=data)
    assert res["us"]["stocks"] == 1 and res["jp"]["stocks"] == 2 and res["cn"]["stocks"] == 2
    assert {r["seed"] for r in res["rows"]} == {1, 2} and all(r["start"] >= "2023-11-27" for r in res["rows"])
    assert isinstance(res["us_jp"]["usable"], bool)
    solo = rl_pool.check(small(solo=True), sample, seeds=(1,), data=data)   # 对照：每只股票各练各的
    assert solo["us"]["stocks"] == 1 and solo["config"].startswith("单独练")
    dev = rl_pool.dev(codes, configs=[small(), small(solo=True)], seeds=(1,), data=data)
    assert len(dev["table"]) == 2 and dev["best"] == small().name == "一起练/base/full/练12轮"
    assert all(len(r["folds"]) == len(rl_pool.FOLDS) for r in dev["table"])


def test_configs_name_their_tweaks():
    cfg = rl_pool.Config("slow", "half", tweak=(("gamma", 0.98),), epochs=60)
    assert cfg.name == "一起练/slow/half/gamma=0.98/练60轮"
    assert cfg.preset().gamma == 0.98 and cfg.preset().cost_mult == rl.PRESETS["steady"].cost_mult
    assert len({c.name for c in rl_pool.ALL_CONFIGS}) == len(rl_pool.ALL_CONFIGS)


def test_pooled_training_refuses_rewards_it_does_not_implement():
    for preset in (rl.custom_preset({"sharpe": 1}), rl.PRESETS["realized"]):
        with pytest.raises(ValueError):
            rl_pool.train_pool([], 27, (0.0, 1.0), preset, 1, 0)      # 不支持的就报错，不能悄悄当成别的


# ---------------------------------------------------------------- 财报 ----

def test_fundamentals_are_only_seen_after_they_are_published():
    import pandas as pd
    dates = pd.bdate_range("2024-04-01", "2024-09-30")
    recs = [{"period": "2023-12-31", "notice": "2024-04-10", "growth": 10.0, "sales": 5.0},
            {"period": "2024-03-31", "notice": "2024-04-25", "growth": 20.0, "sales": 6.0},
            {"period": "2023-09-30", "notice": "2024-06-03", "growth": -99.0, "sales": -99.0},   # 旧报告期、晚补发
            {"period": "2024-06-30", "notice": "2024-08-20", "growth": -5.0, "sales": 7.0}]
    f = rl_pool.fund_features(recs, dates)
    at = {d.strftime("%Y-%m-%d"): i for i, d in enumerate(dates)}
    assert np.isnan(f["growth"][at["2024-04-10"]])                    # 公告当天还看不到
    assert f["growth"][at["2024-04-11"]] == 10.0 and f["fresh"][at["2024-04-11"]] == 0
    assert f["fresh"][at["2024-04-15"]] == 2                          # 4-11 起第 3 个交易日
    assert f["growth"][at["2024-04-26"]] == 20.0                      # 新一期出来就换
    assert f["growth"][at["2024-06-04"]] == 20.0 and f["fresh"][at["2024-06-04"]] == 0   # 旧报告期补发：不盖掉新的
    assert f["growth"][at["2024-08-20"]] == 20.0 and f["growth"][at["2024-08-21"]] == -5.0
    assert f["sales"][at["2024-09-30"]] == 7.0


def test_fetching_fundamentals_for_both_markets(monkeypatch):
    calls = []

    def fake_rows(report, filt, columns, sort):
        calls.append((report, filt))
        if report == "RPT_LICO_FN_CPD":
            return [{"REPORTDATE": "2024-03-31 00:00:00", "NOTICE_DATE": "2024-04-20 00:00:00", "SJLTZ": 12.5, "YSTZ": 3.0},
                    {"REPORTDATE": "2024-06-30 00:00:00", "NOTICE_DATE": "2024-01-01 00:00:00", "SJLTZ": 1, "YSTZ": 1}]
        if filt.endswith('.O")'):
            return []                                               # 不在纳斯达克：换纽交所再找
        return [{"REPORT_DATE": "2024-03-31", "NOTICE_DATE": "2024-04-25", "DATE_TYPE": "单季报",
                 "PARENT_HOLDER_NETPROFIT_YOY": 8.0, "OPERATE_INCOME_YOY": 4.0},
                {"REPORT_DATE": "2024-03-31", "NOTICE_DATE": "2024-04-25", "DATE_TYPE": "累计季报",
                 "PARENT_HOLDER_NETPROFIT_YOY": 99.0, "OPERATE_INCOME_YOY": 99.0}]

    monkeypatch.setattr(rl_pool, "_fund_rows", fake_rows)

    class P:
        def __init__(self, code):
            self.sym = parse_symbol(code)

    cn = rl_pool.fetch_fundamentals(P("600000"))
    assert cn == [{"period": "2024-03-31", "notice": "2024-04-20", "growth": 12.5, "sales": 3.0}]   # 公告早于报告期的丢掉
    us = rl_pool.fetch_fundamentals(P("KO"))
    assert us == [{"period": "2024-03-31", "notice": "2024-04-25", "growth": 8.0, "sales": 4.0}]    # 只用单季报
    assert [f for _, f in calls[1:]] == ['(SECUCODE="KO.O")', '(SECUCODE="KO.N")']
    assert calls[1][0] == "RPT_USF10_FN_GMAININDICATOR"
    assert rl_pool.fetch_fundamentals(P("510300")) == []          # 基金没有财报


def test_check_leaves_out_stocks_without_fundamentals(basket):
    codes = ["600000", "600001"]
    data = basket(**{c: regime(i + 1) for i, c in enumerate(codes)}, **{"510300": regime(7)},
                  **{"SPY": regime(8), "EWJ": regime(9), "MSFT": regime(10), "TM": regime(11)})
    days = [d.strftime("%Y-%m-%d") for d in data["600000"][1].hist.df["date"][::60]]
    recs = [{"period": d, "notice": d, "growth": float(i % 5 - 2), "sales": 1.0} for i, d in enumerate(days)]
    fund = {"600000": recs, "600001": recs, "MSFT": recs, "TM": recs}     # EWJ 没有财报
    sample = {"pool": codes, "us": ["MSFT"], "jp": ["TM", "EWJ"]}
    res = rl_pool.check(small(fset="earn"), sample, seeds=(1,), data=data, fund=fund)
    assert res["excluded"] == ["EWJ"] and res["jp"]["stocks"] == 1 and res["us"]["stocks"] == 1
    plain = rl_pool.check(small(), sample, seeds=(1,), data=data, fund=fund)
    assert plain["excluded"] == [] and plain["jp"]["stocks"] == 2       # 不用财报特征时照常参加


def test_financial_companies_come_from_their_own_tables(monkeypatch):
    def fake_rows(report, filt, columns, sort):
        if report == "RPT_USF10_FN_IMAININDICATOR" and filt == '(SECUCODE="TRV.N")':
            return [{"REPORT_DATE": "2024-03-31", "NOTICE_DATE": "2024-04-18", "DATE_TYPE": "单季报",
                     "PARENT_HOLDER_NETPROFIT_YOY": 30.0, "TOTAL_INCOME_YOY": 9.0}]
        return []

    monkeypatch.setattr(rl_pool, "_fund_rows", fake_rows)

    class P:
        sym = parse_symbol("TRV")

    assert rl_pool.fetch_fundamentals(P()) == [{"period": "2024-03-31", "notice": "2024-04-18", "growth": 30.0,
                                               "sales": 9.0}]   # 保险公司：营收用总收入同比


def test_valuation_is_used_one_day_late():
    import pandas as pd
    dates = pd.bdate_range("2024-01-01", periods=6)
    rows = [["2024-01-01", 10.0, 2.0], ["2024-01-02", 20.0, 4.0], ["2024-01-04", -5.0, 1.0]]   # 1-03 没有数据
    f = rl_pool.val_features(rows, dates)
    assert np.isnan(f["ey"][0])                                        # 第一天：前一天还没有估值
    assert f["ey"][1] == pytest.approx(0.1) and f["bp"][1] == pytest.approx(0.5)   # 用的是前一天的
    assert f["ey"][3] == pytest.approx(0.05)                           # 1-04 用 1-03 的，1-03 沿用 1-02
    assert f["ey"][4] == pytest.approx(-0.2)                           # 亏损：盈利收益率为负
    assert rl_pool.val_features([], dates)["ey"].tolist() == [None] * 6 or np.isnan(rl_pool.val_features([], dates)["ey"]).all()
