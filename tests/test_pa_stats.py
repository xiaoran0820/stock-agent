"""撮合规则（事后跟踪和形态统计共用）、形态统计不看未来、下一根 / 下一段的历史频率。不联网。"""

from __future__ import annotations

import numpy as np
import pytest

from .pa_helpers import frame
from .test_pa_features import _mangle_after
from stockagent.markets import default_rules, parse_symbol
from stockagent.server.features.kline import KlineFeatures
from stockagent.server.pa import stats
from stockagent.server.pa.plan import HOLD_BARS, TRIGGER_BARS
from stockagent.server.pa.stance import get as get_stance
from stockagent.server.pa.track import make_ref, track


def _bars(rows):
    """rows: [(open, high, low, close)]；第 0 根是出信号那根。"""
    a = np.array(rows, dtype=float)
    return a[:, 0], a[:, 1], a[:, 2], a[:, 3]


def sim(rows, **kw):
    o, h, lo, c = _bars(rows)
    kw.setdefault("direction", "long")
    return stats.simulate(o, h, lo, c, 1, len(rows) - 1, **kw)


LONG = dict(entry=10.0, stop=9.0, take_profit=12.0)


def test_limit_fills_at_price_or_at_a_lower_open():
    out = sim([(10, 10, 10, 10), (10.5, 10.6, 9.95, 10.4), (10.4, 12.2, 10.3, 12.0)], order_type="limit", **LONG)
    assert (out.status, out.fill_idx, out.fill_price) == ("target", 1, 10.0)
    assert (out.exit_idx, out.exit_price, out.exit_kind) == (2, 12.0, "target")
    out = sim([(10, 10, 10, 10), (9.6, 9.9, 9.5, 9.8)], order_type="limit", **LONG)
    assert (out.status, out.fill_price) == ("triggered", 9.6)            # 低开在挂单价下面：按开盘价成交


def test_limit_is_void_when_it_opens_through_the_stop():
    out = sim([(10, 10, 10, 10), (8.8, 9.5, 8.5, 9.2)], order_type="limit", **LONG)
    assert out.status == "invalidated" and out.fill_idx is None


def test_breakout_gap_fills_at_open_and_void_if_stop_comes_first():
    out = sim([(10, 10, 10, 10), (10.4, 10.8, 10.3, 10.6)], order_type="breakout", **LONG)
    assert (out.status, out.fill_price) == ("triggered", 10.4)
    out = sim([(10, 10, 10, 10), (9.5, 9.8, 8.9, 9.1)], order_type="breakout", **LONG)
    assert out.status == "invalidated"


def test_same_bar_stop_and_target_counts_as_stop():
    out = sim([(10, 10, 10, 10), (10, 10.1, 9.9, 10), (10, 12.5, 8.5, 10)], order_type="market", **LONG)
    assert (out.status, out.exit_kind, out.exit_price) == ("stopped", "stop", 9.0)


def test_gaps_exit_at_the_open():
    out = sim([(10, 10, 10, 10), (10, 10.1, 9.9, 10), (8.5, 8.7, 8.2, 8.4)], order_type="market", **LONG)
    assert (out.status, out.exit_price) == ("stopped", 8.5)
    out = sim([(10, 10, 10, 10), (10, 10.1, 9.9, 10), (12.6, 13, 12.4, 12.8)], order_type="market", **LONG)
    assert (out.status, out.exit_price) == ("target", 12.6)


def test_t_plus_1_ignores_the_fill_bar():
    rows = [(10, 10, 10, 10), (10, 10.1, 8.5, 10.0), (10.0, 10.2, 9.8, 10.1)]
    assert sim(rows, order_type="market", **LONG).status == "stopped"                 # 能当天卖：成交那根就止损
    assert sim(rows, order_type="market", t_plus_1=True, **LONG).status == "triggered"  # A 股：那一根不查


def test_orders_expire_and_holds_time_out():
    flat = (10.5, 10.6, 10.4, 10.5)
    out = sim([(10, 10, 10, 10)] + [flat] * (TRIGGER_BARS + 2), order_type="limit", **LONG)
    assert out.status == "expired" and out.fill_idx is None and out.end_idx == TRIGGER_BARS
    out = sim([(10, 10, 10, 10)] + [(10, 10.2, 9.8, 10.1)] * (HOLD_BARS + 3), order_type="market", **LONG)
    assert (out.status, out.exit_kind, out.exit_idx) == ("expired", "time", 1 + HOLD_BARS)
    out = sim([(10, 10, 10, 10)] + [flat] * 2, order_type="limit", **LONG)
    assert out.status == "waiting"


def test_short_is_the_mirror_image():
    rows = [(10, 10, 10, 10), (10.5, 10.6, 9.95, 10.4), (10.4, 12.2, 10.3, 12.0)]
    mirror = [(-o, -lo, -h, -c) for o, h, lo, c in rows]
    a = sim(rows, order_type="limit", **LONG)
    b = sim(mirror, order_type="limit", direction="short", entry=-10.0, stop=-9.0, take_profit=-12.0)
    assert (a.status, a.fill_idx, a.exit_idx) == (b.status, b.fill_idx, b.exit_idx)
    assert (a.fill_price, a.exit_price) == (-b.fill_price, -b.exit_price)
    assert stats.r_multiple("short", 10, 11, 10, 8) == 2.0 and stats.r_multiple("long", 10, 9, 10, 8.5) == -1.5


def test_track_rescales_after_ex_rights():
    """分析以后除权：现在那天的复权收盘只有记下的一半，计划价按比例换算，返回的仍是当时的口径。"""
    plan = {"direction": "long", "order_type": "limit", "entry": 20.0, "stop_loss": 18.0, "take_profit": 24.0}
    import pandas as pd
    rows = [(10, 10.2, 9.9, 10.0), (10.2, 10.3, 9.95, 10.1), (10.1, 12.3, 10.0, 12.1)]
    df = pd.DataFrame(rows, columns=["open", "high", "low", "close"])
    df.insert(0, "date", pd.bdate_range("2026-11-02", periods=3))
    ref = make_ref("2026-11-02", 20.0, plan, False, "1d", 0.01)
    out = track(ref, df)
    assert out["status"] == "target" and out["exit"]["price"] == 24.0 and out["r_multiple"] == 2.0
    assert any("除权" in n for n in out["notes"])
    assert track({**ref, "date": "2020-01-01"}, df)["status"] == "unknown"
    assert track(make_ref("2026-11-02", 10.0, None, False, "1d", 0.01), df)["status"] is None


# ------------------------------------------------------------ 形态统计 ----

@pytest.mark.parametrize("stance", ["conservative", "extreme"])
def test_pattern_scan_never_looks_ahead(stance):
    """形态统计截到第 t 根：用整段算、只给到第 t 根、把以后改掉，结果一模一样。"""
    df = frame(2, n=900)
    rules = default_rules(parse_symbol("00700.HK"))
    st = get_stance(stance)
    t = 760
    full = stats.scan_trades(KlineFeatures(df), "long", st, 0.01, 1.0, rules, last=t)
    cut = stats.scan_trades(KlineFeatures(df.iloc[:t + 1]), "long", st, 0.01, 1.0, rules)
    changed = stats.scan_trades(KlineFeatures(_mangle_after(df, t)), "long", st, 0.01, 1.0, rules, last=t)
    assert full == cut == changed
    if stance == "extreme":
        assert full.trades, "极度激进这一档在 900 根里总该出过计划"
        assert all(tr.exit_idx <= t for tr in full.trades)


def test_pattern_evidence_counts_independent_trades():
    """方案 5.6（leader 12-08 定）：五个数都按不重叠的那批算，逐日的放 daily；对照的持有根数也按不重叠的。"""
    df = frame(1, n=1600)
    feats = KlineFeatures(df)
    rules = default_rules(parse_symbol("00700.HK"))
    scan = stats.scan_trades(feats, "long", get_stance("extreme"), 0.01, 1.0, rules)
    ev, ctx, extra = stats.pattern_evidence(scan, feats, "long", rules, evidence_id="ev_1", subject="x",
                                            computed_at="2026-12-08T00:00:00+08:00", data_source="合成")
    oos = [tr for tr in scan.trades if tr.signal_idx >= scan.split]
    solo = scan.independent(oos)
    assert len(solo) < len(oos), "这份合成行情上逐日的样本应当有重叠"
    assert all(b.signal_idx >= a.exit_idx for a, b in zip(solo, solo[1:]))
    assert ev.sample_size == len(solo) and ev.out_of_sample and ev.kind == "pattern_stat"
    assert ev.win_rate == round(sum(1 for t in solo if t.ret_pct > 0) / len(solo), 4)
    assert ev.avg_return_pct == round(float(np.mean([t.ret_pct for t in solo])), 2)
    assert ctx["holding_days"] == stats.mean_hold(solo)
    assert extra["counting"] == "independent" and "independent" not in extra
    daily = extra["daily"]
    assert daily["sample_size"] == len(oos) and daily["sample_size"] > ev.sample_size
    assert daily["win_rate"] == round(sum(1 for t in oos if t.ret_pct > 0) / len(oos), 4)
    assert sum(extra["exits"].values()) == ev.sample_size and sum(daily["exits"].values()) == len(oos)
    ins = [tr for tr in scan.trades if tr.signal_idx < scan.split]
    assert extra["in_sample"]["sample_size"] == len(scan.independent(ins))
    assert extra["in_sample"]["daily_sample_size"] == len(ins)
    assert scan.signals == len(scan.trades) + scan.unfilled + scan.open_at_end
    assert set(ctx) == {"baseline_avg_return_pct", "buy_hold_pct", "holding_days"}


def test_baseline_is_every_day_in_and_hold():
    c = np.array([10.0, 11.0, 12.1, 13.31])
    rules = default_rules(parse_symbol("AAPL"))
    cost = stats.round_trip_cost_pct(rules, 10.0)
    got = stats.baseline(c, 0, 3, 1, "long", rules)
    assert got == pytest.approx(10.0 - cost, abs=0.02)
    assert stats.baseline(c, 0, 3, 1, "short", rules) == pytest.approx(-10.0 - cost, abs=0.02)
    assert stats.baseline(c, 0, 1, 5, "long", rules) is None


# ---------------------------------------------------------------- 预测 ----

def test_percentages_add_up_to_100():
    for counts in ({"up": 1, "down": 1, "flat": 1}, {"up": 7, "down": 0, "flat": 2}, {"a": 33, "b": 33, "c": 34, "d": 1}):
        p = stats.percentages(counts)
        assert sum(p.values()) == 100 and set(p) == set(counts)
    assert stats.percentages({"up": 0, "down": 0}) == {"up": 0, "down": 0}


def test_predict_needs_samples_and_a_real_difference():
    few = stats._predict(["up"] * 20, ["up", "down"] * 100, stats.NEXT_BAR_KEYS)
    assert few["unpredictable"] and few["why"] == "few"
    same = stats._predict(["up", "down"] * 30, ["up", "down"] * 300, stats.NEXT_BAR_KEYS)
    assert same["unpredictable"] and same["why"] == "same"
    diff = stats._predict(["up"] * 50 + ["down"] * 10, ["up", "down"] * 300, stats.NEXT_BAR_KEYS)
    assert not diff["unpredictable"] and diff["pick"] == "up"
    assert sum(diff["probabilities"].values()) == 100 and sum(diff["base_rate"].values()) == 100


def test_brier():
    assert stats.brier({"up": 100, "down": 0, "flat": 0}, "up") == 0.0
    assert stats.brier({"up": 0, "down": 100, "flat": 0}, "up") == 2.0
    assert stats.brier({"up": 50, "down": 50, "flat": 0}, "up") == 0.5


def test_predictions_never_look_ahead():
    df = frame(4, n=800)
    t = 700
    full, cut, changed = KlineFeatures(df), KlineFeatures(df.iloc[:t + 1]), KlineFeatures(_mangle_after(df, t))
    for fn in (stats.next_bar, stats.next_phase):
        a, b, c = fn(full, t), fn(cut, t), fn(changed, t)
        assert a == b == c
        assert a["samples"] > 0 and sum(a["base_rate"].values()) == 100
