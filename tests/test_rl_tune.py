"""给猴子挑奖惩规则的离线工具：验证段都在训练期以内、挑选时完全不看测试期、断点续跑、
最后的检验和网页上的结果一致。用合成行情，不联网。"""

import numpy as np
import pytest

from stockagent.backtest import rl, rl_tune, runner
from stockagent.data.service import History
from stockagent.markets import parse_symbol

from .test_rl import N, SPLIT, regime_frame, rewrite_test_period, walk_frame

START, END = "2016-01-01", "2030-01-01"


@pytest.fixture
def stocks(monkeypatch):
    """几只合成股票：{代码: DataFrame}，按代码分别返回行情。"""
    frames = {}

    def hist(sym, *a, **k):
        return History(sym, frames[sym.canonical], "total_return", "", [])

    monkeypatch.setattr(runner.ds, "resolve", lambda s: parse_symbol(s) if isinstance(s, str) else s)
    monkeypatch.setattr(runner.ds, "get_quote", lambda s: {"name": "测试股份", "lot_size": 100})
    monkeypatch.setattr(runner.ds, "get_history", hist)

    def use(**dfs) -> dict:
        frames.clear()
        frames.update({parse_symbol(code).canonical: df for code, df in dfs.items()})
        out = {}
        for code in dfs:
            bt = rl.backtest_spec(rl.RLSpec(symbol=code, start=START, end=END))
            out[code] = (bt, runner._prepare(bt, rl.WARMUP_BARS))
        return out

    return use


@pytest.fixture
def small(monkeypatch):
    """缩小的搜索：两个旋钮各三档，训练轮数和猴子都少，几秒钟跑完。"""
    monkeypatch.setattr(rl_tune, "SWEEP", {"cost_mult": (1.0, 4.0, 8.0), "miss": (0.0, 0.1, 0.5)})
    return dict(episodes=12, monkeys=1, seed=3)


def test_validation_windows_stay_inside_the_training_period(stocks):
    data = stocks(**{"600000": regime_frame()})
    _, prep = data["600000"]
    wins = rl_tune.windows(prep)
    split = rl.split_index(prep, rl_tune.TRAIN_RATIO)
    assert split == SPLIT and len(wins) == len(rl_tune.FOLDS)
    assert wins[-1][1] == split - 1                                   # 最后一段验证正好到训练期最后一天
    for (a, b), (c, _) in zip(wins, wins[1:]):
        assert prep.i0 < a <= b < c                                   # 一段接一段，互不重叠
    for v0, v1 in wins:
        env, train, val = rl_tune.fold_env(prep, v0, v1)
        assert train[1] < v0 and val[0] == v0 and val[1] < v1          # 训练用到的价格都在验证段之前


def test_tuning_never_sees_the_test_period(stocks, small):
    a, b = regime_frame(1), walk_frame(2)
    first = rl_tune.search(stocks(**{"600000": a, "600001": b}), **small)
    second = rl_tune.search(stocks(**{"600000": rewrite_test_period(a), "600001": rewrite_test_period(b, 7)}), **small)
    assert first["table"] == second["table"] and first["best"] == second["best"]
    assert first["evaluation"]["bh"] == second["evaluation"]["bh"]
    tried = {rl_tune._key(r) for r in rl_tune.sweep_rewards() + rl_tune.grid_rewards(first["levels"])}
    assert len(first["table"]) == len(tried) and 5 < len(tried) <= 9   # 第一轮 5 组，第二轮 2×2 组合里有新的


def test_search_ranks_by_validation_sharpe(stocks, small):
    res = rl_tune.search(stocks(**{"600000": regime_frame(1), "600001": regime_frame(2)}), **small)
    scores = [r["score"] for r in res["table"]]
    assert scores == sorted(scores, reverse=True) and res["best"] == res["table"][0]["reward"]
    assert set(res["levels"]) == {"cost_mult", "miss"} and all(len(v) == 2 for v in res["levels"].values())
    row = res["table"][0]
    assert 0 <= row["exposure_pct"] <= 100 and 0 <= row["beat_bh_pct"] <= 100 and row["mdd_pct"] <= 0
    vs = res["vs_default"]
    assert vs["stocks"] == 2 and vs["low"] <= vs["diff"] <= vs["high"]
    first = [rl_tune.summarize(res["evaluation"], r) for r in rl_tune.sweep_rewards()]
    assert res["first_best"] == max(first, key=lambda r: r["score"])["reward"]   # 第一轮冠军单独记下来
    assert res["first_vs_default"]["stocks"] == 2


def test_an_interrupted_search_resumes(stocks, small, monkeypatch):
    data = stocks(**{"600000": regime_frame(1)})
    saved = []
    first = rl_tune.search(data, **small, save=lambda ev: saved.append(ev))
    assert len(saved) == 2                                            # 每轮算完存一次
    monkeypatch.setattr(rl_tune, "score_window", lambda *a, **k: pytest.fail("算过的不该再算"))
    again = rl_tune.search(data, **small, state=saved[-1])
    assert again["table"] == first["table"]


def test_fast_scoring_matches_the_monkey_path():
    df = regime_frame()
    feats = rl._features(df)
    env, _ = rl._build_env(df, feats, (0, SPLIT - 1), "next_open", (0.001, 0.0015))
    policy = [1 if s % 3 else 0 for s in range(rl.N_STATES)]
    daily, pos = rl_tune._path(env, policy, (SPLIT, N - 3))
    assert np.isclose((np.prod(1 + daily) - 1) * 100, rl._policy_return(env, policy, (SPLIT, N - 3)))
    st = rl_tune._stats(daily, pos, 244)
    assert st["exposure_pct"] == pos.mean() * 100 and st["mdd_pct"] <= 0
    assert rl_tune._stats(np.zeros(50), np.zeros(50), 244)["sharpe"] == 0.0          # 一直空仓算 0 分


def test_random_monkeys_match_the_page_version():
    pos = rl_tune._random_positions(np.random.default_rng(0), 400, 300, 0.4, 0.05)
    page = np.array([rl._random_targets(np.random.default_rng(s), 300, 0, 299, 0.4, 0.05) for s in range(400)])
    for p in (pos, page):                                             # 两边持仓时间和买卖频率都和要求的差不多
        assert abs(p.mean() - 0.4) < 0.04
        assert abs(np.abs(np.diff(p.astype(float), axis=1)).mean() - 0.05) < 0.01
    ret = np.random.default_rng(1).normal(0.0005, 0.02, 300)
    totals = rl_tune._random_returns(5, ret, 0.4, 0.05, 0.001, 0.0015)
    assert totals.shape == (rl_tune.RANDOM,)
    assert np.array_equal(totals, rl_tune._random_returns(5, ret, 0.4, 0.05, 0.001, 0.0015))   # 同一批随机数


def test_final_check_is_the_same_run_as_the_page(stocks, monkeypatch):
    data = stocks(**{"600000": regime_frame()})
    monkeypatch.setattr(rl_tune, "MONKEYS", 1)
    monkeypatch.setattr(rl_tune, "EPISODES", 20)
    rows = rl_tune.final_test(data, {"default": rl_tune.base_reward()})
    row = rows["600000"]["default"]
    page = rl.run(rl.RLSpec(symbol="600000", preset="cyber", start=START, end=END, episodes=20, monkeys=1,
                            seed=rl_tune.SEED))                         # 调参的基准是视频版的赛博猴
    assert row["return_pct"] == page["vote"]["test"]["total_return_pct"]
    assert row["bh_return_pct"] == page["vote"]["test"]["benchmark_return_pct"]
    assert row["beat_random_pct"] == page["random"]["beat_pct"]
    summary = rl_tune.test_summary(rows, ["600000"], "default")
    assert summary["stocks"] == 1 and summary["beat_bh_return"] in (0, 1)


def test_round_settings_are_sane():
    for no, rd in sorted(rl_tune.ROUNDS.items()):
        assert rd.no == no and rd.base in rl.PRESETS and not set(rd.tune) & set(rd.holdout)
        base = rl_tune.base_reward(rd.base)
        for key, levels in rd.sweep.items():
            assert base[key] in levels                     # 单项搜索里有基准方案自己的值，才比得出好坏
            knob = next(k for k in rl.KNOBS if k["key"] == key)
            assert all(knob["min"] <= v <= knob["max"] for v in levels)
        last = 0.0
        for a, b in rd.folds:                              # 验证段一段接一段，都在训练期以内
            assert last <= a < b <= rl_tune.TRAIN_RATIO
            last = b
        assert rd.seeds and rd.test_seeds
    first, second = rl_tune.ROUNDS[1], rl_tune.ROUNDS[2]
    assert set(second.tune) == set(first.tune) | set(first.holdout) and second.base == "calm"
    assert not set(second.holdout) & (set(first.tune) | set(first.holdout))   # 第二次检验的股票两次都没碰过
    assert len(second.folds) == 5 and len(second.seeds) == 3


def test_validation_and_check_average_over_seeds(stocks, monkeypatch):
    data = stocks(**{"600000": regime_frame(1)})
    base = rl_tune.base_reward()
    two = rl_tune.evaluate(data, [base], episodes=12, monkeys=1, seeds=(3, 4))
    one = rl_tune.evaluate(data, [base], episodes=12, monkeys=1, seeds=(3,))
    assert len(two["windows"]) == 2 * len(one["windows"]) and {w[2] for w in two["windows"]} == {3, 4}
    assert two["rows"][rl_tune._key(base)][::2] == one["rows"][rl_tune._key(base)]

    monkeypatch.setattr(rl_tune, "MONKEYS", 1)
    monkeypatch.setattr(rl_tune, "EPISODES", 20)
    rows = rl_tune.final_test(data, {"default": base}, seeds=(3, 4))
    row = rows["600000"]["default"]
    assert set(row["seeds"]) == {"3", "4"}
    assert row["sharpe"] == pytest.approx(np.mean([row["seeds"][k]["sharpe"] for k in ("3", "4")]))
    assert row["trades"] == pytest.approx(np.mean([row["seeds"][k]["trades"] for k in ("3", "4")]))
    assert rl_tune.paired_test(rows, ["600000"], "default", "default")["diff"] == 0


def test_cached_data_must_match_the_end_date(stocks, tmp_path, monkeypatch):
    stocks(**{"600000": regime_frame(1)})                     # 准备好行情来源
    calls = []
    real = rl_tune._prepare
    monkeypatch.setattr(rl_tune, "_prepare", lambda *a, **k: calls.append(1) or real(*a, **k))
    cache = str(tmp_path / "basket.pkl")
    first = rl_tune.load(["600000"], "2021-06-30", cache)["600000"]
    again = rl_tune.load(["600000"], "2021-06-30", cache)["600000"]
    assert len(calls) == 1 and again[0].end == first[0].end               # 同一天：直接读缓存
    later = rl_tune.load(["600000"], "2022-06-30", cache)["600000"]
    assert len(calls) == 2 and str(later[0].end) == "2022-06-30"          # 换了日期：重新取，不拿旧的凑数
