"""自有策略的评估脚本（stockagent/backtest/strategy_eval.py）：不联网，用造出来的行情。"""

from __future__ import annotations

import json
from datetime import date

import numpy as np
import pandas as pd
import pytest

from stockagent.backtest import runner
from stockagent.backtest import strategy_eval as ev
from stockagent.data.service import History
from stockagent.markets import parse_symbol

from .conftest import make_frame

END = date(2025, 6, 2)


def _frame(seed: int, n: int = 3000) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 20 * np.exp(np.cumsum(rng.normal(0.0003, 0.02, n)))
    high = close * (1 + np.abs(rng.normal(0, 0.008, n)))
    low = close * (1 - np.abs(rng.normal(0, 0.008, n)))
    return make_frame(close, close, high, low, start="2014-01-01")


@pytest.fixture
def offline(monkeypatch):
    state = {"frames": {"600000.SH": _frame(1), "600519.SH": _frame(2)}, "degraded": set(), "calls": []}

    def get_history(sym, start=None, end=None, warmup_days=0):
        state["calls"].append(sym.canonical)
        df = state["frames"][sym.canonical]
        if end is not None:
            df = df[df["date"] <= pd.Timestamp(end)].reset_index(drop=True)
        bad = sym.canonical in state["degraded"]
        return History(sym, df, "raw" if bad else "total_return", "", [], degraded=bad)

    monkeypatch.setattr(runner.ds, "resolve", parse_symbol)
    monkeypatch.setattr(runner.ds, "get_history", get_history)
    monkeypatch.setattr(runner.ds, "get_quote", lambda s: {"name": f"测试{s.code}", "lot_size": 100})
    monkeypatch.setattr(ev, "RETRY_WAIT", 0)
    return state


def _quiet(*_):
    pass


def test_every_strategy_runs_on_the_same_bars_and_capital(offline):
    data = ev.load(["600000", "600519"], END, pause=0, log=_quiet)
    result = ev.evaluate(data)
    assert not result["errors"] and set(result["per_symbol"]) == {"600000", "600519"}
    for d in result["per_symbol"].values():
        assert set(d["results"]) == set(ev.strategies()) and len(ev.strategies()) == 13
        assert d["start"] == "2015-06-02" and d["end"] == "2025-06-02" and d["capital"] >= 100_000
        assert d["results"]["buy_hold"]["exposure_pct"] == 100.0
        for name in ev.CANDIDATES:
            assert d["results"][name]["exposure_pct"] > 0, name
    s = result["summary"]
    assert set(s) == set(ev.strategies()) and all(v["stocks"] == 2 for v in s.values())
    assert s["buy_hold"]["higher_annual_than_buy_hold"] == 0
    assert set(result["same_family"]) == set(ev.CANDIDATES)
    json.dumps(result, ensure_ascii=False)                    # 能原样存成 JSON
    text = ev.report(result)
    assert "chandelier 比 donchian" in text and "vol_target 比 momentum" in text


def test_degraded_history_is_retried_then_listed_not_replaced(offline):
    offline["degraded"].add("600519.SH")
    data = ev.load(["600000", "600519"], END, pause=0, log=_quiet)
    assert isinstance(data["600519"], str) and "复权没做成" in data["600519"]
    assert offline["calls"].count("600519.SH") == 2                       # 等一会儿再试了一次
    result = ev.evaluate(data)
    assert list(result["per_symbol"]) == ["600000"]
    assert result["errors"] == [{"symbol": "600519", "error": data["600519"]}]
    assert all(v["stocks"] == 1 for v in result["summary"].values())


def test_fetching_stops_after_several_failures_in_a_row(offline, monkeypatch):
    monkeypatch.setattr(ev, "MAX_FAILS_IN_A_ROW", 2)
    for code in ("600001.SH", "600002.SH", "600003.SH"):
        offline["frames"][code] = offline["frames"]["600000.SH"]
        offline["degraded"].add(code)
    data = ev.load(["600001", "600002", "600003", "600000"], END, pause=0, log=_quiet)
    assert "停下了" in data["600003"] and "停下了" in data["600000"]
    assert "600003.SH" not in offline["calls"] and "600000.SH" not in offline["calls"]


def test_cache_lets_the_report_be_rebuilt_without_fetching(offline, tmp_path):
    cache = str(tmp_path / "basket.pkl")
    first = ev.evaluate(ev.load(["600000"], END, cache=cache, pause=0, log=_quiet))
    offline["calls"].clear()
    again = ev.evaluate(ev.load(["600000"], END, cache=cache, pause=0, log=_quiet))
    assert offline["calls"] == [] and again["summary"] == first["summary"]
    ev.load(["600000"], date(2025, 5, 30), cache=cache, pause=0, log=_quiet)   # 换了截止日期就重新取
    assert offline["calls"] == ["600000.SH"]


def _per(rows):
    """rows: [(候选年化, 候选回撤, 同类年化, 同类回撤)]，拼成 evaluate 输出里 per_symbol 的样子。"""
    return {f"s{i}": {"results": {"chandelier": {"annual_return_pct": a, "max_drawdown_pct": d},
                                  "donchian": {"annual_return_pct": fa, "max_drawdown_pct": fd}}}
            for i, (a, d, fa, fd) in enumerate(rows)}


def test_clearly_worse_needs_more_than_two_thirds_on_both_counts():
    worse = (1.0, -30.0, 2.0, -20.0)          # 年化低、回撤深
    only_return = (1.0, -10.0, 2.0, -20.0)    # 年化低、回撤浅
    assert ev.same_family(_per([worse] * 3))["chandelier"]["clearly_worse"] is True
    r = ev.same_family(_per([worse, worse, only_return]))["chandelier"]
    assert r["lower_annual_return"] == {"count": 3, "of": 3} and r["deeper_drawdown"] == {"count": 2, "of": 3}
    assert r["clearly_worse"] is False                     # 2/3 不算"超过三分之二"
    r = ev.same_family(_per([worse] * 3 + [(None, None, 2.0, -20.0)]))["chandelier"]
    assert r["lower_annual_return"]["of"] == 3 and r["clearly_worse"] is True       # 算不出年化的不进分母
    assert ev.same_family(_per([worse] * 3))["vol_target"]["clearly_worse"] is False  # 没有可比的股票
