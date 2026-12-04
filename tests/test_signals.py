"""策略信号：和回测走同一条路径、只用完整的日 K、预热不够不乱报、自选股总览（不联网，合成行情）。"""

from __future__ import annotations

from datetime import datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from stockagent.backtest import runner, signals
from stockagent.backtest.signals import SignalError, read_state
from stockagent.backtest.strategies import compute_target, normalize_params, warmup_bars
from stockagent.data import service
from stockagent.data.http import DataError
from stockagent.data.service import History
from stockagent.markets import CN_TZ, parse_symbol

from .conftest import make_frame


def frame(n: int = 900, seed: int = 7, start: str = "2023-01-02") -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 50 * np.exp(np.cumsum(rng.normal(0.0004, 0.02, n)))
    open_ = close * (1 + rng.normal(0, 0.004, n))
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.006, n)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.006, n)))
    df = make_frame(close, open_, high, low, start=start)
    df["volume"] = rng.uniform(5e5, 5e6, n)
    return df


@pytest.fixture
def market(monkeypatch):
    """把行情换成合成的：frames[代码] = 日 K；get_history 和真的一样按 end 截断。"""
    state = {"frames": {}, "fail": set(), "history_calls": []}

    def resolve(s):
        return s if not isinstance(s, str) else parse_symbol(s)

    def get_history(sym, start=None, end=None, warmup_days=0):
        sym = resolve(sym)
        state["history_calls"].append(sym.canonical)
        if sym.canonical in state["fail"]:
            raise DataError("K 线接口超时")
        df = state["frames"][sym.canonical]
        if end is not None:
            df = df[df["date"] <= pd.Timestamp(end)].reset_index(drop=True)
        return History(sym, df, "total_return", "", [])

    def get_quotes(symbols):
        return [{"symbol": resolve(s).canonical, "name": f"名{resolve(s).code}", "price": 10.0, "change_pct": 1.5,
                 "lot_size": 100, "time": "2026-12-03T15:00:00+08:00"} for s in symbols]

    monkeypatch.setattr(service, "resolve", resolve)
    monkeypatch.setattr(service, "get_history", get_history)
    monkeypatch.setattr(service, "get_quotes", get_quotes)
    monkeypatch.setattr(service, "get_quote", lambda s: get_quotes([s])[0])
    return state


# ------------------------------------------------------------ 读状态 ----

def test_read_state_on_hand_made_targets():
    dates = [f"d{i}" for i in range(6)]
    st = read_state(np.array([0, 0, 0, 1, 1, 1.0]), dates, 0)
    assert (st["state"], st["since"], st["since_known"], st["bars"]) == ("hold", "d3", True, 2)
    assert st["last_change"] == {"date": "d3", "direction": "enter", "direction_text": "转为持有",
                                 "from_pct": 0.0, "to_pct": 100.0, "bars_ago": 2}
    assert st["changed_on_last_bar"] is False
    flat = read_state(np.array([1, 1, 1, 1, 1, 0.0]), dates, 0)
    assert flat["state_text"] == "空仓" and flat["changed_on_last_bar"] and flat["last_change"]["direction_text"] == "转为空仓"
    never = read_state(np.ones(6), dates, 2)
    assert never["since"] == "d2" and never["since_known"] is False and never["last_change"] is None
    part = read_state(np.array([0, 0.5, 0.5, 1, 1, 0.75]), dates, 0)
    assert part["state"] == "partial" and part["position_pct"] == 75.0 and part["since"] == "d5"
    assert part["last_change"]["direction_text"] == "减仓"
    grow = read_state(np.array([0, 0.25, 0.25, 0.5, 0.5, 0.5]), dates, 0)
    assert grow["since"] == "d1" and grow["last_change"]["date"] == "d3" and grow["last_change"]["direction_text"] == "加仓"
    text = signals._sentence("测试", grow, "d5")
    assert "部分持有（50% 仓位）" in text and "最近一次变化是 d3 加仓（25% → 50%）" in text


def test_changes_before_the_window_do_not_count():
    st = read_state(np.array([0, 1, 1, 1, 1.0]), ["a", "b", "c", "d", "e"], 2)
    assert st["since"] == "c" and st["since_known"] is False


# ------------------------------------------------------- 和回测一致 ----

def test_state_is_the_backtests_last_target(market):
    df = frame()
    market["frames"]["600000.SH"] = df
    out = signals.for_symbol("600000")
    assert [s["name"] for s in out["strategies"]] == signals.signal_strategies()
    assert {s["name"] for s in out["skipped"]} == {"buy_hold", "grid", "custom"} and not out["errors"]
    as_of = out["as_of"]
    assert as_of == df["date"].iloc[-1].strftime("%Y-%m-%d") and out["intraday"] is False
    checked_next_day = 0
    for s in out["strategies"]:
        params = normalize_params(s["name"], {})
        spec = runner.BacktestSpec("600000", s["name"], params, start=pd.Timestamp(as_of).date() - timedelta(days=365 * 3),
                                   end=pd.Timestamp(as_of).date())
        prep = runner._prepare(spec, warmup_bars(s["name"], params))
        target = compute_target(s["name"], params, prep.hist.df, prep.i0)
        assert s["position_pct"] == round(target[-1] * 100, 1), s["name"]
        page = runner.run_backtest(spec)                    # 回测页同样的请求
        for k in ("total_return_pct", "max_drawdown_pct", "sharpe", "trades", "exposure_pct"):
            assert s["backtest"][k] == page["metrics"][k], (s["name"], k)
        assert s["backtest"]["buy_hold"]["total_return_pct"] == page["metrics"]["benchmark"]["total_return_pct"]
        assert out["period"] == {"start": page["period"]["start"], "end": as_of, "bars": page["period"]["bars"]}
        ch = s["last_change"]
        if ch and ch["bars_ago"] > 0 and ch["direction"] == "enter":   # 信号日收盘后转为持有，回测在下一天开盘才有仓位
            dates = page["series"]["dates"]
            j = dates.index(ch["date"])
            assert page["series"]["position_pct"][j] == 0 and page["series"]["position_pct"][j + 1] > 0
            checked_next_day += 1
    assert checked_next_day >= 1
    assert len(set(market["history_calls"])) == 1


def test_custom_strategy_needs_params_and_then_works(market):
    market["frames"]["600000.SH"] = frame()
    with pytest.raises(SignalError, match="必须提供"):
        signals.for_symbol("600000", "custom")
    out = signals.for_symbol("600000", "custom", {"buy_when": "close > ma(close, 20)", "sell_when": "close < ma(close, 20)"})
    one = out["strategies"]
    assert len(one) == 1 and out["skipped"] == [] and one[0]["description"] == "自定义条件"
    ma = signals.for_symbol("600000", "ma_trend", {"period": 20})["strategies"][0]
    assert one[0]["position_pct"] == ma["position_pct"] and one[0]["since"] == ma["since"]


@pytest.mark.parametrize("strategy, params, match", [
    ("nope", None, "没有名为"),
    ("grid", None, "基准价"),
    ("buy_hold", None, "一直是持有"),
    ("ma_cross", {"fast": 30, "slow": 10}, "快线周期 < 慢线周期"),
    ("ma_cross", {"fast": float("inf")}, "有效数字"),
    ("ma_cross", {"speed": 3}, "没有参数"),
    (None, {"fast": 5}, "和 strategy 一起给"),
])
def test_bad_requests_are_explained(market, strategy, params, match):
    market["frames"]["600000.SH"] = frame()
    with pytest.raises(SignalError, match=match):
        signals.for_symbol("600000", strategy, params)


def test_params_text_is_parsed_strictly():
    assert signals.parse_params(None) is None and signals.parse_params(" ") is None
    assert signals.parse_params('{"fast": 5}') == {"fast": 5}
    for bad in ("[1, 2]", "{fast: 5}", "5", "x" * 2001):
        with pytest.raises(SignalError):
            signals.parse_params(bad)


# ---------------------------------------------------- 只用完整的日 K ----

def test_unfinished_bar_is_left_out_during_trading(market, monkeypatch):
    df = frame(start="2023-05-01")
    last = df["date"].iloc[-1].date()
    market["frames"]["600000.SH"] = df
    real = service.complete_bars
    morning = datetime(last.year, last.month, last.day, 10, 30, tzinfo=CN_TZ)       # 那天上午还在交易
    monkeypatch.setattr(service, "complete_bars", lambda d, m, now=None: real(d, m, morning))
    out = signals.for_symbol("600000", "ma_cross")
    assert out["intraday"] is True and out["as_of"] == df["date"].iloc[-2].strftime("%Y-%m-%d")
    assert out["period"]["end"] == out["as_of"] and "今天的日 K 还没定下来" in out["notes"][0]
    whole = compute_target("ma_cross", normalize_params("ma_cross", {}), df.iloc[:-1].reset_index(drop=True), 0)
    assert out["strategies"][0]["position_pct"] == whole[-1] * 100
    settling = datetime(last.year, last.month, last.day, 15, 20, tzinfo=CN_TZ)      # 收盘了，盘后交易还在加成交量
    monkeypatch.setattr(service, "complete_bars", lambda d, m, now=None: real(d, m, settling))
    assert signals.for_symbol("600000", "ma_cross")["intraday"] is True
    evening = datetime(last.year, last.month, last.day, 16, 0, tzinfo=CN_TZ)        # 收盘后再过一段，这根才算数
    monkeypatch.setattr(service, "complete_bars", lambda d, m, now=None: real(d, m, evening))
    after = signals.for_symbol("600000", "ma_cross")
    assert after["intraday"] is False and after["as_of"] == last.isoformat()


def test_backtests_leave_the_unfinished_bar_out_too(market, monkeypatch):
    """回测和信号一个规矩：今天这根日 K 没定下来就不算，结果里写明截至哪天收盘。

    2026-12-04 盘中看到的：信号说"截至 12-03 收盘"，同一时刻回测页的区间到 12-04，终点按现价算，没有任何提示。"""
    df = frame(start="2023-05-01")
    last, before = df["date"].iloc[-1].date(), df["date"].iloc[-2].date()
    market["frames"]["600000.SH"] = df
    real = service.complete_bars
    spec = runner.BacktestSpec("600000", "ma_cross", start=last - timedelta(days=365 * 3), end=last)

    def at(hour, minute):
        now = datetime(last.year, last.month, last.day, hour, minute, tzinfo=CN_TZ)
        monkeypatch.setattr(service, "complete_bars", lambda d, m, now_=None: real(d, m, now))

    at(10, 30)                                                              # 上午还在交易
    page = runner.run_backtest(spec)
    assert page["period"]["end"] == before.isoformat() and page["series"]["dates"][-1] == before.isoformat()
    assert page["notes"][0] == (f"今天的日 K 还没定下来（交易时段，或者刚收盘、收盘价和成交量还在更新），不算；"
                                f"回测截至 {before} 收盘，今天这根定下来以后再跑才会算进去。")
    sig = signals.for_symbol("600000", "ma_cross")                          # 同一时刻的信号：同一段行情、同一个结果
    assert sig["period"]["end"] == page["period"]["end"] and sum("还没定下来" in n for n in sig["notes"]) == 1
    assert sig["strategies"][0]["backtest"]["total_return_pct"] == page["metrics"]["total_return_pct"]
    whole = runner.run_backtest(runner.BacktestSpec("600000", "ma_cross", start=spec.start, end=before))
    assert whole["metrics"] == page["metrics"] and not any("还没定下来" in n for n in whole["notes"])
    close = runner.run_backtest(runner.BacktestSpec("600000", "ma_cross", start=spec.start, end=last, execution="close"))
    assert close["period"]["end"] == before.isoformat()                     # 按收盘价成交也一样，不拿没走完的这根成交
    assert all(f["date"] <= before.isoformat() for f in close["fills"])
    grid = runner.optimize("600000", "ma_cross", {"fast": [5, 10]}, common={"start": spec.start, "end": last})
    assert any("还没定下来" in n for n in grid["notes"])
    both = runner.compare(["600000"], [{"strategy": "ma_cross"}, {"strategy": "buy_hold"}], {"start": spec.start, "end": last})
    assert both["period"]["end"] == before.isoformat() and len(both["rows"]) == 2
    assert all(any("还没定下来" in n for n in row["notes"]) for row in both["rows"])

    at(15, 20)                                                              # 收盘了，盘后交易还在加成交量：仍然不算
    assert runner.run_backtest(spec)["period"]["end"] == before.isoformat()
    at(16, 0)                                                               # 定下来以后：算进去，不再提示
    done = runner.run_backtest(spec)
    assert done["period"]["end"] == last.isoformat() and not any("还没定下来" in n for n in done["notes"])


# ---------------------------------------------------------- 预热 ----

def test_short_history_does_not_make_up_a_state(market):
    market["frames"]["600000.SH"] = frame(n=150)
    out = signals.for_symbol("600000")
    ok = {s["name"] for s in out["strategies"]}
    bad = {e["name"]: e["error"] for e in out["errors"]}
    assert "ma_cross" in ok and "kdj" in bad and "momentum" in bad          # 默认参数要 65 根 / 305 根 / 185 根
    assert "不够这个策略预热" in bad["kdj"]
    for s in out["strategies"]:                                              # 找"从哪天开始"不进预热那段
        assert s["since"] >= market["frames"]["600000.SH"]["date"].iloc[warmup_bars(s["name"], {})].strftime("%Y-%m-%d") \
            or not s["since_known"]
    market["frames"]["600000.SH"] = frame(n=40)
    with pytest.raises(SignalError, match="不够这个策略预热"):
        signals.for_symbol("600000")
    with pytest.raises(SignalError, match="不够这个策略预热"):
        signals.for_symbol("600000", "ma_cross")


# -------------------------------------------------------- 自选股 ----

def test_watchlist_overview_keeps_going_when_one_fails(market):
    for code, seed in (("600000.SH", 1), ("000001.SZ", 2), ("00700.HK", 3), ("000300.SH", 4)):
        market["frames"][code] = frame(seed=seed)
    market["fail"].add("000001.SZ")
    wl = [{"symbol": "600000.SH", "name": "浦发银行", "market": "CN", "kind": "stock"},
          {"symbol": "000001.SZ", "name": "平安银行", "market": "CN", "kind": "stock"},
          {"symbol": "00700.HK", "name": "腾讯控股", "market": "HK", "kind": "stock"},
          {"symbol": "000300.SH", "name": "沪深300", "market": "CN", "kind": "index"}]
    out = signals.for_watchlist(wl, "ma_cross", {"fast": 10, "slow": 30})
    assert [i["symbol"] for i in out["items"]] == ["600000.SH", "00700.HK", "000300.SH"]
    assert out["errors"] == [{"symbol": "000001.SZ", "name": "平安银行", "error": "K 线接口超时"}]
    assert out["counts"]["total"] == 4 and out["counts"]["errors"] == 1
    assert out["counts"]["hold"] + out["counts"]["flat"] + out["counts"]["partial"] == 3
    assert out["strategy"]["description"] == "10/30日双均线"
    index = out["items"][-1]
    assert index["tradable"] is False and any("指数不能直接交易" in n for n in out["notes"])
    single = signals.for_symbol("00700.HK", "ma_cross", {"fast": 10, "slow": 30})["strategies"][0]
    tencent = out["items"][1]
    assert (tencent["state"], tencent["since"], tencent["bars"]) == (single["state"], single["since"], single["bars"])
    assert tencent["price"] == 10.0 and tencent["currency"] == "HKD" and "backtest" not in tencent
    with pytest.raises(SignalError, match="基准价"):
        signals.for_watchlist(wl, "grid")


def test_watchlist_is_capped(market, monkeypatch):
    monkeypatch.setattr(signals, "WATCHLIST_MAX", 2)
    for code in ("600000.SH", "600001.SH", "600002.SH"):
        market["frames"][code] = frame()
    out = signals.for_watchlist([{"symbol": c} for c in ("600000.SH", "600001.SH", "600002.SH")], "ma_trend")
    assert len(out["items"]) == 2 and "只算了前 2 只" in out["notes"][0]


def test_words_stay_within_the_boundary(market):
    market["frames"]["600000.SH"] = frame()
    out = signals.for_symbol("600000")
    text = str(out)
    assert "策略是纪律，不是预测" in out["disclaimer"] and "买入持有" in out["disclaimer"]
    for word in ("推荐", "建议买入", "目标价", "必涨", "稳赚"):
        assert word not in text
    for s in out["strategies"]:
        assert "买入" not in s["text"] and "卖出" not in s["text"]
