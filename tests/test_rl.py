"""强化学习实验（"猴子学炒股"）：用合成行情检验它确实在学、训练时没有偷看测试期、
几种奖惩方案学出视频里说的毛病，以及网页接口和助手工具。不联网。"""

import numpy as np
import pytest

from stockagent import tools
from stockagent.backtest import rl, runner
from stockagent.backtest.runner import BacktestError
from stockagent.data.service import History
from stockagent.markets import parse_symbol
from stockagent.store import Store

from .conftest import make_frame

N = 1600
SPLIT = int(N * 0.7)          # 合成行情从第 0 根就在区间里，所以测试期从这一根开始


def _frame(returns: np.ndarray, rng: np.random.Generator):
    close = 30 * np.exp(np.cumsum(returns))
    open_ = np.concatenate([[close[0]], close[:-1]]) * (1 + rng.normal(0, 0.002, len(close)))
    df = make_frame(close, open_, start="2016-01-04")
    df["volume"] = rng.uniform(5e5, 5e6, len(close))
    return df


def regime_frame(seed: int = 1):
    """涨 60 天、跌 60 天交替：20 日涨跌看得出身处哪一段，学得会的猴子应该涨段拿着、跌段空仓。"""
    rng = np.random.default_rng(seed)
    drift = np.where((np.arange(N) // 60) % 2 == 0, 0.004, -0.004)
    return _frame(drift + rng.normal(0, 0.01, N), rng)


def walk_frame(seed: int = 2):
    """纯随机游走：没有任何规律可学。"""
    rng = np.random.default_rng(seed)
    return _frame(rng.normal(0, 0.02, N), rng)


@pytest.fixture
def market(monkeypatch):
    sym = parse_symbol("600000")
    holder = {}

    def use(df):
        holder["hist"] = History(sym, df, "total_return", "", [])

    monkeypatch.setattr(runner.ds, "resolve", lambda s: sym)
    monkeypatch.setattr(runner.ds, "get_quote", lambda s: {"name": "测试股份", "lot_size": 100})
    monkeypatch.setattr(runner.ds, "get_history", lambda *a, **k: holder["hist"])
    return use


def train(market, df, **over) -> dict:
    """默认按视频版的赛博猴练（各条测试测的是它的行为）；要测别的方案就传 preset。"""
    market(df)
    base = dict(symbol="600000", start="2016-01-01", end="2030-01-01", episodes=60, monkeys=3, preset="cyber")
    return rl.run(rl.RLSpec(**{**base, **over}))


def rewrite_test_period(df, seed: int = 99):
    """把测试期的行情整个改掉（价格乘一段随机走势，成交量倒过来）。"""
    changed = df.copy()
    rng = np.random.default_rng(seed)
    scale = np.exp(np.cumsum(rng.normal(0.01, 0.05, N - SPLIT)))
    for col in ("open", "high", "low", "close", "raw_open", "raw_high", "raw_low", "raw_close"):
        changed.loc[SPLIT:, col] = changed.loc[SPLIT:, col].to_numpy() * scale
    changed.loc[SPLIT:, "volume"] = changed.loc[SPLIT:, "volume"].to_numpy()[::-1]
    return changed


def common_rows(result: dict) -> list[dict]:
    return [r for r in result["policy"]["rows"] if r["train_days"] >= 5]


# ---------------------------------------------------------------- 确实在学 ----

@pytest.mark.parametrize("seed", [1, 2, 3])
def test_learns_a_real_pattern_and_keeps_it_on_unseen_data(market, seed):
    r = train(market, regime_frame(seed))
    test = r["vote"]["test"]
    assert test["total_return_pct"] > test["benchmark_return_pct"] + 10        # 测试期明显好过买入持有
    assert r["random"]["beat_pct"] >= 90                                         # 也好过绝大多数随机猴子
    assert r["curve"]["test_return_pct"][-1] > r["curve"]["test_return_pct"][0] or \
        r["curve"]["test_return_pct"][0] > test["benchmark_return_pct"]


def test_fits_noise_on_a_random_walk_and_says_so(market):
    r = train(market, walk_frame())
    train_ret, test_ret = r["vote"]["train"]["total_return_pct"], r["vote"]["test"]["total_return_pct"]
    assert train_ret > test_ret + 50                       # 纯噪声上也能"学"出好看的训练期收益——这就是过拟合
    assert train_ret > r["vote"]["train"]["benchmark_return_pct"]
    assert any("过拟合" in n for n in r["notes"])
    assert r["curve"]["train_return_pct"][-1] > r["curve"]["test_return_pct"][-1]


def test_is_reproducible(market):
    a = train(market, regime_frame())
    b = train(market, regime_frame())
    assert a == b
    c = train(market, regime_frame(), seed=8)
    assert c["monkeys"] != a["monkeys"]                                          # 换个种子，猴子就不一样


# ------------------------------------------------------------ 没有偷看未来 ----

def test_features_only_use_past_data():
    df = regime_frame()
    full = rl._features(df)
    for t in (25, 400, 1200):
        part = rl._features(df.iloc[:t + 1].reset_index(drop=True))
        np.testing.assert_array_equal(part[-1], full[t])


@pytest.mark.parametrize("execution", ["next_open", "close"])
def test_training_never_sees_the_test_period(market, execution):
    df = regime_frame()
    first = train(market, df, initial_capital=200_000, execution=execution)

    second = train(market, rewrite_test_period(df), initial_capital=200_000, execution=execution)

    assert second["test_period"] == first["test_period"] and first["test_period"]["bars"] == N - SPLIT
    assert second["policy"] == first["policy"] and second["features"] == first["features"]
    assert second["vote"]["train"] == first["vote"]["train"]
    assert second["curve"]["train_return_pct"] == first["curve"]["train_return_pct"]
    assert [m["train_return_pct"] for m in second["monkeys"]] == [m["train_return_pct"] for m in first["monkeys"]]
    assert second["vote"]["test"] != first["vote"]["test"]                       # 测试期确实换了


# -------------------------------------------- 视频里的几种"学坏"都能复现 ----

def test_reward_only_on_selling_teaches_holding_losers(market):
    r = train(market, walk_frame(), preset="realized")
    rows = common_rows(r)
    sell_in_profit = sum(1 for x in rows if x["actions"][1] == 0)
    sell_in_loss = sum(1 for x in rows if x["actions"][2] == 0) + sum(1 for x in rows if x["actions"][3] == 0)
    assert sell_in_profit > sell_in_loss                                         # 赚一点就跑、亏了死扛
    assert sum(1 for x in rows if x["actions"][2] == 0) <= 2                     # 小亏几乎从不卖
    assert any("亏损的交易平均拿了" in n or "全是赚钱的" in n for n in r["notes"])


def test_heavy_loss_penalty_teaches_doing_nothing(market):
    r = train(market, walk_frame(), preset="scared")
    assert r["vote"]["test"]["trades"] == 0 and r["vote"]["test"]["exposure_pct"] == 0
    assert any("只要不买，就不会亏" in n for n in r["notes"])
    assert r["random"]["beat_pct"] is None                                       # 一笔不买，跟随机猴子比没有意义


def test_ignoring_costs_teaches_overtrading(market):
    free = cyber = 0
    for seed in (2, 5, 9):
        free += train(market, walk_frame(seed), preset="free")["vote"]["train"]["trades"]
        cyber += train(market, walk_frame(seed), preset="cyber")["vote"]["train"]["trades"]
    assert free > 1.1 * cyber


def test_presets_are_listed_for_the_page():
    listed = rl.presets_public()
    assert [p["id"] for p in listed] == ["steady", "calm", "cyber", "champion", "realized", "free", "scared"]
    assert all(p["title"] and p["summary"] and p["lesson"] for p in listed)
    assert [p["id"] for p in listed if p["default"]] == [rl.DEFAULT_PRESET] == ["steady"]
    assert rl.RLSpec(symbol="x").preset == "steady"


def test_tuned_presets_are_what_the_search_found():
    """数值来自 2026-11-27 的调参（README「哪种奖惩最合适」）；改了要重新跑 rl_tune 并更新文档。"""
    cyber = rl.knob_values(rl.PRESETS["cyber"])
    assert rl.knob_values(rl.PRESETS["calm"]) == {**cyber, "cost_mult": 8.0}           # 第一次的单项冠军：只加重成本
    assert rl.knob_values(rl.PRESETS["steady"]) == {**cyber, "cost_mult": 8.0, "red_mult": 1.0}   # 第二次：再去掉红线
    assert rl.knob_values(rl.PRESETS["champion"]) == {"sharpe": 0.0, "loss_mult": 2.0, "red_mult": 1.0,
                                                      "cost_mult": 8.0, "risk": 0.0, "miss": 0.5, "gamma": 0.98}


def test_calm_monkey_trades_far_less(market):
    calm = cyber = 0
    for seed in (2, 5):
        calm += train(market, walk_frame(seed), preset="calm")["vote"]["train"]["trades"]
        cyber += train(market, walk_frame(seed))["vote"]["train"]["trades"]
    assert calm < 0.5 * cyber
    r = train(market, walk_frame(2), preset="calm")
    assert any("按 8 倍算" in n and "真实费用" in n for n in r["notes"])


# ------------------------------------------------------------ 自定义奖惩 ----

def test_custom_reward_starts_from_the_default(market):
    custom = train(market, regime_frame(), preset="custom")
    default = train(market, regime_frame(), preset=rl.DEFAULT_PRESET)
    assert custom["vote"] == default["vote"] and custom["monkeys"] == default["monkeys"]   # 不改旋钮就是默认方案
    assert custom["preset"]["id"] == "custom"
    assert custom["preset"]["reward"] == rl.knob_values(rl.PRESETS[rl.DEFAULT_PRESET])
    assert custom["params"]["reward"] == custom["preset"]["reward"] and "reward" not in default["params"]
    assert custom["label"] == "强化学习·自定义奖惩"


def test_custom_reward_is_described_in_words(market):
    r = train(market, regime_frame(), preset="custom",
              reward={"loss_mult": 1.25, "cost_mult": 4, "red_mult": 1, "risk": 2, "miss": 0.1, "gamma": 0.95})
    text = r["preset"]["summary"]
    for part in ("亏 1% 罚 1.25 分", "4 倍的手续费", "波动", "涨 1% 罚 0.1 分", "0.95"):
        assert part in text
    assert "红线" not in text                                                    # 红线加罚为 1：不加罚，就不提
    assert r["preset"]["reward"]["cost_mult"] == 4.0


@pytest.mark.parametrize("reward, hint", [
    ({"nope": 1}, "不认识的奖惩旋钮"), ({"loss_mult": "abc"}, "应为数字"), ({"loss_mult": True}, "应为数字"),
    ({"loss_mult": 50}, "0.5 ~ 20"), ({"gamma": 1.0}, "0 ~ 0.99"), ({"cost_mult": -1}, "成本倍数"),
    ({"miss": float("nan")}, "应为数字"), ([1, 2], "应为对象"), ({"sharpe": 0.5}, "只能是"),
])
def test_custom_reward_rejects_bad_knobs(market, reward, hint):
    with pytest.raises(BacktestError) as err:
        train(market, regime_frame(), preset="custom", reward=reward)
    assert hint in str(err.value)


def test_higher_cost_multiplier_trades_less(market):
    cheap = dear = 0
    for seed in (2, 5, 9):
        cheap += train(market, walk_frame(seed), preset="custom", reward={"cost_mult": 1})["vote"]["train"]["trades"]
        dear += train(market, walk_frame(seed), preset="custom", reward={"cost_mult": 8})["vote"]["train"]["trades"]
    assert dear < 0.7 * cheap


def test_missing_out_penalty_keeps_the_monkey_in(market):
    base = train(market, walk_frame())["vote"]["test"]["exposure_pct"]
    keen = train(market, walk_frame(), preset="custom", reward={"cost_mult": 1, "red_mult": 2, "miss": 0.5}
                 )["vote"]["test"]["exposure_pct"]
    assert keen > base + 20                                                      # 怕踏空：拿得久多了（亏过红线还是会卖）


def test_volatility_penalty_avoids_wild_stocks(market):
    rng = np.random.default_rng(4)
    df = _frame(0.0008 + rng.normal(0, 0.03, N), rng)                            # 小幅上涨，但波动很大
    calm = train(market, df, preset="custom", reward={"cost_mult": 1, "red_mult": 1})["vote"]["train"]["exposure_pct"]
    wary = train(market, df, preset="custom", reward={"cost_mult": 1, "red_mult": 1, "risk": 8}
                 )["vote"]["train"]["exposure_pct"]
    assert wary < calm / 2


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_sharpe_reward_still_learns_a_real_pattern(market, seed):
    r = train(market, regime_frame(seed), preset="custom", reward={"sharpe": 1, "cost_mult": 1})
    test = r["vote"]["test"]
    assert test["total_return_pct"] > test["benchmark_return_pct"] and r["random"]["beat_pct"] >= 85
    assert "夏普比率" in r["preset"]["summary"] and r["preset"]["reward"]["sharpe"] == 1


def test_sharpe_reward_never_sees_the_test_period(market):
    kw = dict(preset="custom", reward={"sharpe": 1}, initial_capital=200_000)   # 资金自动取时会看整段的最高价
    first = train(market, regime_frame(), **kw)
    second = train(market, rewrite_test_period(regime_frame()), **kw)      # 奖惩的尺度也只用训练期的数据定
    assert second["policy"] == first["policy"] and second["vote"]["train"] == first["vote"]["train"]
    assert second["vote"]["test"] != first["vote"]["test"]
    plain = train(market, regime_frame(), preset="custom", reward={"sharpe": 0}, initial_capital=200_000)
    assert plain["policy"] != first["policy"]                                  # 换了奖惩依据，学到的东西就不一样


def test_custom_option_is_listed_for_the_page():
    custom = rl.custom_public()
    assert custom["id"] == "custom" and custom["lesson"]
    assert [k["key"] for k in custom["knobs"]] == list(rl.KNOB_KEYS)
    assert all(k["min"] < k["max"] and k["step"] > 0 and k["help"] for k in custom["knobs"])
    for p in rl.presets_public():
        assert set(p["reward"]) == set(rl.KNOB_KEYS)
        if not p["realized"]:                                                    # 每个按天结算的方案都能用旋钮表达
            assert rl.custom_preset(p["reward"]).summary


# ------------------------------------------------------------ 检验和对照 ----

def test_evaluation_goes_through_the_backtest_engine(market):
    r = train(market, regime_frame())
    test = r["test"]
    assert r["vote"]["test"]["total_return_pct"] == test["metrics"]["total_return_pct"]
    assert r["series"]["dates"] == test["series"]["dates"] and test["period"] == {
        "start": r["test_period"]["start"], "end": r["test_period"]["end"], "bars": r["test_period"]["bars"]}
    assert all(c["values"][0] == 1.0 for c in r["series"]["curves"] if not c.get("benchmark"))   # 从空仓开始
    assert test["fills"] and test["fills"][0]["date"] > r["test_period"]["start"]
    assert r["train_period"]["end"] < r["test_period"]["start"]
    assert len(r["monkeys"]) == 3 and r["monkeys"][0]["name"] == "猴001"
    assert len(r["curve"]["episodes"]) == len(r["curve"]["train_return_pct"]) == len(r["curve"]["test_return_pct"])
    assert r["curve"]["episodes"][-1] == 60


def test_random_monkeys_trade_about_as_much(market):
    r = train(market, regime_frame())
    rnd = r["random"]
    assert rnd["count"] == rl.RANDOM_MONKEYS and rnd["p10_pct"] <= rnd["median_pct"] <= rnd["p90_pct"]
    assert 0 <= rnd["beat_pct"] <= 100
    assert abs(rnd["exposure_pct"] - r["vote"]["test"]["exposure_pct"]) < 3


def test_policy_table_and_summary(market):
    r = train(market, regime_frame())
    pol = r["policy"]
    assert len(pol["rows"]) == rl.N_MARKET and pol["pos_states"] == list(rl.POS_STATES)
    assert sum(x["train_days"] for x in pol["rows"]) > 1000
    assert all(len(x["actions"]) == len(x["votes"]) == rl.N_POS for x in pol["rows"])
    assert all(v <= 3 for x in pol["rows"] for v in x["votes"])
    assert [f["key"] for f in r["features"]] == ["trend", "short", "volume"]
    assert "≤" in r["features"][0]["text"] and len(pol["summary"]) == 4


def test_summary_for_the_assistant_is_small(market):
    r = train(market, regime_frame())
    s = rl.summarize(r)
    assert "series" not in s and "test" not in s and "policy" not in s
    assert s["learned"] == r["policy"]["summary"] and s["learning_curve"]["last"]["episode"] == 60
    assert len(str(s)) < 6000


# ------------------------------------------------------------ 参数和边界 ----

@pytest.mark.parametrize("over, hint", [
    ({"preset": "nope"}, "训练方案"), ({"episodes": 5}, "训练轮数"), ({"monkeys": 16}, "猴子数量"),
    ({"train_ratio": 0.95}, "训练期占比"), ({"seed": -1}, "随机种子"), ({"episodes": 1.5}, "整数"),
])
def test_rejects_bad_settings(market, over, hint):
    with pytest.raises(BacktestError) as err:
        train(market, regime_frame(), **over)
    assert hint in str(err.value)


def test_needs_enough_history(market):
    with pytest.raises(BacktestError) as err:
        train(market, regime_frame().iloc[:300].reset_index(drop=True))
    assert "区间太短" in str(err.value)


def test_long_runs_are_capped(market, monkeypatch):
    monkeypatch.setattr(rl, "MAX_STEPS", 50_000)
    r = train(market, regime_frame(), episodes=100)
    assert r["params"]["episodes"] < 100 and any("训练轮数降到了" in n for n in r["notes"])


# ---------------------------------------------------------------- 助手工具 ----

def test_assistant_tool(market):
    market(regime_frame())
    ctx = tools.ToolContext(Store(":memory:"))
    out = tools.execute("run_rl_experiment", {"symbol": "600000", "start": "2016-01-01", "episodes": 30,
                                              "monkeys": 1, "preset": "realized"}, ctx)
    assert not out.is_error, out.data
    assert out.data["result_id"] and out.data["preset"]["id"] == "realized" and "reminder" in out.data
    assert out.card["type"] == "rl" and out.card["headline"]["test_return_pct"] is not None
    saved = ctx.store.get_artifact(out.data["result_id"])
    assert saved["kind"] == "rl" and saved["payload"]["type"] == "rl"
    assert tools.describe_call("run_rl_experiment", {"symbol": "600000", "preset": "scared"}) == \
        "强化学习训练：600000，亏损重罚"

    bad = tools.execute("run_rl_experiment", {"symbol": "600000", "preset": "nope"}, ctx)
    assert bad.is_error and "训练方案" in bad.data["error"]


def test_assistant_tool_with_custom_reward(market):
    market(regime_frame())
    ctx = tools.ToolContext(Store(":memory:"))
    args = {"symbol": "600000", "start": "2016-01-01", "episodes": 20, "monkeys": 1, "reward": {"loss_mult": 1.2}}
    out = tools.execute("run_rl_experiment", args, ctx)                          # 只给旋钮也算自定义
    assert not out.is_error, out.data
    assert out.data["preset"]["id"] == "custom" and "亏 1% 罚 1.2 分" in out.data["preset"]["summary"]
    assert tools.describe_call("run_rl_experiment", args) == "强化学习训练：600000，自定义奖惩"
    ignored = tools.execute("run_rl_experiment", {**args, "preset": "scared"}, ctx)   # 选了现成方案，旋钮不起作用
    assert not ignored.is_error and ignored.data["preset"]["id"] == "scared"
    bad = tools.execute("run_rl_experiment", {**args, "reward": {"loss_mult": 99}}, ctx)
    assert bad.is_error and "亏损惩罚" in bad.data["error"]
    schema = tools.TOOL_MAP["run_rl_experiment"].input_schema["properties"]
    assert "custom" in schema["preset"]["enum"] and set(schema["reward"]["properties"]) == set(rl.KNOB_KEYS)


def test_random_monkeys_start_where_they_usually_are():
    """几乎一直拿着的策略，对照的随机猴子也该几乎一直拿着，而且开局就在场内（否则涨势里它们白白吃亏）。"""
    held = np.array([rl._random_targets(np.random.default_rng(s), 300, 0, 299, 0.999, 0.002) for s in range(400)])
    assert held[:, 0].mean() > 0.98 and held.mean() > 0.98
    half = np.array([rl._random_targets(np.random.default_rng(s), 300, 0, 299, 0.5, 0.05) for s in range(400)])
    assert abs(half[:, 0].mean() - 0.5) < 0.08 and abs(half.mean() - 0.5) < 0.04
