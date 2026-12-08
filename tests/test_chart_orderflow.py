"""订单流（stockagent/server/chart/orderflow.py）：足迹的合并、POC、价值区、斜着比的失衡和连续失衡（手算核对）、
不完整的历史 K 线、步长、Delta 的推算和来历、CVD 归零、足迹图能不能出、示例数据、逐笔接口的约定、热力图、盘口梯、
警报里的订单流条件；Python 写的指标（整理结果、语法检查、经运行环境真的跑一次）。数据层换成替身，不联网。"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from stockagent.data import service as ds
from stockagent.data.http import DataError
from stockagent.markets import MARKET_TZ
from stockagent.server.chart import alerts as al
from stockagent.server.chart import library as lib
from stockagent.server.chart import orderflow as of
from stockagent.server.chart import series
from stockagent.server.chart.library import ChartError

from .conftest import make_frame

CN = MARKET_TZ["CN"]
AFTER = datetime(2025, 3, 1, 16, 0, tzinfo=CN)
LEVELS = [[10.00, 10, 50], [10.01, 200, 20], [10.02, 90, 5], [10.03, 40, 60], [10.05, 30, 0]]


# ------------------------------------------------------------------ 足迹的算法 ----

def test_aggregate_base_step_hand_checked():
    a = of.aggregate(LEVELS, 0.01, ratio=3, min_run=2)
    flags = {lv[0]: lv[3] for lv in a["levels"]}
    # 主动买失衡：这一格的买 ≥ 下一格的卖 × 3 —— 10.01（200 ≥ 150）、10.02（90 ≥ 60）、10.03（40 ≥ 15）；
    # 10.05 下面那格 10.04 没有成交，不算。主动卖失衡：卖 ≥ 上一格的买 × 3 —— 一格都没有。
    assert flags == {10.0: 0, 10.01: 1, 10.02: 1, 10.03: 1, 10.05: 0}
    assert a["buy_runs"] == [[10.01, 10.03, 3]] and a["sell_runs"] == []
    assert a["poc"] == 10.01                                          # 220 最大
    # 价值区：总量 505，70% 是 353.5；从 10.01（220）起，上 95 ≥ 下 60 并上去（315），再上 100 ≥ 60（415）
    assert (a["val"], a["vah"]) == (10.01, 10.03)
    assert of.aggregate(LEVELS, 0.01, ratio=3, min_run=4)["buy_runs"] == []


def test_aggregate_merged_step():
    a = of.aggregate(LEVELS, 0.02)
    # [10.00, 10.02)：买 210 卖 70；[10.02, 10.04)：买 130 卖 65；[10.04, 10.06)：买 30
    assert [lv[:3] for lv in a["levels"]] == [[10.0, 210, 70], [10.02, 130, 65], [10.04, 30, 0]]
    assert all(lv[3] == 0 for lv in a["levels"]) and a["poc"] == 10.0


def test_poc_tie_takes_middle_then_lower():
    assert of.find_poc([{"price": 10.0, "buy": 60, "sell": 40}, {"price": 10.01, "buy": 50, "sell": 0},
                        {"price": 10.02, "buy": 100, "sell": 0}]) == 10.0
    assert of.find_poc([{"price": 1.0, "buy": 1, "sell": 0}, {"price": 2.0, "buy": 5, "sell": 0},
                        {"price": 3.0, "buy": 5, "sell": 0}, {"price": 4.0, "buy": 1, "sell": 0}]) == 2.0


def test_too_many_levels_and_nice_step():
    with pytest.raises(ChartError, match="步长"):
        of.aggregate([[10 + i * 0.01, 1, 1] for i in range(500)], 0.01)
    assert of.nice_step(0.01, 0.005) == 0.01
    assert of.nice_step(0.01, 0.025) == 0.03            # 2.5 倍 → 3 倍
    assert of.nice_step(0.01, 0.15) == 0.2              # 15 倍 → 20 倍
    assert of.nice_step(0.01, 0.07) == 0.08


def test_partial_history_bar():
    assert of.is_partial([[10.0, 50, 50], [10.2, 0, 0]], (10, 11, 9, 10.5), 1000)          # 盖住 0.2 / 2，量 100 / 1000
    assert not of.is_partial([[10.0, 200, 200], [10.2, 0, 0]], (10, 11, 9, 10.5), 1000)    # 量够了
    assert not of.is_partial([[9.0, 50, 50], [11.0, 0, 0]], (10, 11, 9, 10.5), 1000)       # 范围够了


# ------------------------------------------------------------------ Delta、CVD ----

def test_polarity_rules():
    d = of.polarity([10, 10, 10, 10], [11, 9, 10, 10], [5, 6, 7, 8], [np.nan, 10, 9, 11])
    assert d.tolist() == [5, -6, 7, -8]                  # 平盘的两根和上一根收盘比


def minute_frame(rows):
    return pd.DataFrame({"date": pd.to_datetime([r[0] for r in rows]), "open": [r[1] for r in rows],
                         "high": [max(r[1], r[2]) for r in rows], "low": [min(r[1], r[2]) for r in rows],
                         "close": [r[2] for r in rows], "volume": [float(r[3]) for r in rows]})


def test_infer_daily_from_hourly_bars():
    parent = make_frame([10.2, 10.4, 10.1], start="2024-03-04")
    parent["volume"] = 1000.0
    sub = minute_frame([("2024-03-04 10:30", 10, 10.5, 100), ("2024-03-04 15:00", 10.5, 10.2, 50),
                        ("2024-03-05 10:30", 10.2, 10.4, 80), ("2024-03-05 15:00", 10.4, 10.4, 20),
                        ("2024-03-06 10:30", 10.4, 10.1, 60)])
    d, got = of.infer(parent, "day", {"60m": sub})
    assert np.isnan(d[0]) and d[1:].tolist() == [80, -60] and got.tolist() == [False, True, True]
    delta, est = of.delta_series(parent, ds.resolve("600000.SH"), "day", "auto", trades={}, subs={"60m": sub})
    assert delta[1:].tolist() == [80, -60] and est.tolist() == [of.EST_BAR, of.EST_LOWER, of.EST_LOWER]
    only, est2 = of.delta_series(parent, ds.resolve("600000.SH"), "day", "ticks", trades={}, subs={"60m": sub})
    assert np.isnan(only).all() and np.isnan(est2).all()


def test_cvd_resets_by_day_for_minutes():
    df = minute_frame([("2024-03-04 14:55", 1, 1, 1), ("2024-03-04 15:00", 1, 1, 1),
                       ("2024-03-05 09:35", 1, 1, 1), ("2024-03-05 09:40", 1, 1, 1)])
    delta = np.array([5.0, np.nan, -2.0, 4.0])
    assert of.cvd(delta, df, "5m", "auto")[[0, 2, 3]].tolist() == [5, -2, 2]
    assert np.isnan(of.cvd(delta, df, "5m", "auto")[1])
    assert of.cvd(delta, df, "day", "auto")[[0, 2, 3]].tolist() == [5, 3, 7]      # 日线及以上不归零


def test_library_delta_cvd_use_orderflow_ctx():
    df = make_frame([10, 11, 10.5])
    df["volume"] = 100.0
    seen = []

    def ctx_fn(mode):
        seen.append(mode)
        return np.array([1.0, 2.0, 3.0]), np.array([0.0, 1.0, 2.0])
    out = lib.compute("cvd", {"mode": "ticks", "reset": "none"}, df, {"period": "day", "orderflow": ctx_fn})["outputs"]
    assert out["cvd"].tolist() == [1, 3, 6] and out["est"].tolist() == [0, 1, 2] and seen == ["ticks"]
    assert lib.compute("delta", None, df, {"period": "day"})["outputs"]["est"].tolist() == [2, 2, 2]
    assert {"delta", "cvd"} <= {i["id"] for i in lib.catalog() if i["category"] == "订单流"}


# ------------------------------------------------------------------ 足迹图出不出、数据从哪来 ----

@pytest.fixture
def market(monkeypatch):
    n = 60
    i = np.arange(n)
    df = make_frame(20 + np.sin(i / 5) + i * 0.02, start="2024-11-01")
    df["open"] = df["close"] - 0.1 * np.sign(np.sin(i))
    df["high"] = df[["open", "close"]].max(axis=1) + 0.15
    df["low"] = df[["open", "close"]].min(axis=1) - 0.15
    df["volume"] = 1e6 + i * 1000
    monkeypatch.setattr(ds, "get_history", lambda sym, start=None, end=None, **kw: SimpleNamespace(
        df=df, quality="vendor", note="", events=[], degraded=False))
    monkeypatch.setattr(ds, "get_quote", lambda sym: {"name": "测试股"})

    def no_minutes(*a, **k):
        raise DataError("测试里没有分钟线")
    monkeypatch.setattr(ds, "get_minute_bars", no_minutes, raising=False)
    return df


def test_footprint_support_rules(market):
    assert "港股" in of.footprint_support(ds.resolve("00700.HK"), "day")
    assert "周线" in of.footprint_support(ds.resolve("600000.SH"), "week")
    assert of.footprint_support(ds.resolve("600000.SH"), "5m") is None
    out = series.build({"symbol": "00700.HK", "count": 30, "chart_type": "footprint"}, now=AFTER)
    assert out["footprint"]["available"] is False and "港股" in out["notes"][-1]
    none = series.build({"symbol": "600000.SH", "count": 30, "chart_type": "footprint"}, now=AFTER)
    assert none["footprint"] == {"available": False, "reason": of.NO_TRADES, "can_sample": True}
    assert len(none["bars"]["c"]) == 30                                       # 退回普通蜡烛


def test_footprint_sample_is_labelled_and_stable(market):
    req = {"symbol": "600000.SH", "count": 30, "chart_type": "footprint", "footprint": {"sample": True}}
    a = series.build(req, now=AFTER)
    fp = a["footprint"]
    assert fp["available"] and fp["sample"] and of.SAMPLE_NOTE in a["notes"] and fp["sides"]["label"] == "内盘 × 外盘"
    assert len(fp["bars"]) == 30 and fp["bars"][0]["i"] == 0
    bar = fp["bars"][-1]
    assert bar["delta"] == bar["buy"] - bar["sell"] and bar["poc"] is not None
    assert sum(lv[1] for lv in bar["levels"]) == bar["buy"] and all(lv[1] % 100 == 0 for lv in bar["levels"])
    assert series.build(req, now=AFTER)["footprint"] == fp                    # 同一根每次一样
    wide = series.build({**req, "footprint": {"sample": True, "step": fp["base_step"] * 3.2}}, now=AFTER)["footprint"]
    assert wide["step"] == pytest.approx(fp["base_step"] * 3)                 # 按最小价位的整数倍
    assert len(wide["bars"][-1]["levels"]) < len(bar["levels"])
    with pytest.raises(ChartError):
        series.build({**req, "footprint": {"sample": True, "cluster": "pie"}}, now=AFTER)


def test_footprint_from_provider_contract(market, monkeypatch):
    calls = []

    def fake(sym, period, first, last):
        calls.append((sym.canonical, period, first, last))
        return {"step": 0.01, "side_kind": "bid_ask", "source": "录制", "bars": [
            {"date": "2025-01-21", "buy": 300.0, "sell": 100.0, "levels": [[20.0, 100, 50], [20.01, 200, 50]]},
            {"date": "2025-01-22", "buy": 50.0, "sell": 400.0, "levels": [[20.1, 50, 400]], "complete": True}]}
    monkeypatch.setattr(ds, "get_orderflow_bars", fake, raising=False)
    out = series.build({"symbol": "600000.SH", "count": 20, "chart_type": "footprint",
                        "indicators": [{"uid": "d", "id": "delta"}]}, now=AFTER)
    fp = out["footprint"]
    keys = out["bars"]["d"]
    assert fp["available"] and not fp["sample"] and [keys[b["i"]] for b in fp["bars"]] == ["2025-01-21", "2025-01-22"]
    assert calls and calls[0][1] == "day"
    d = next(o for o in out["indicators"][0]["outputs"] if o["key"] == "delta")["values"]
    est = next(o for o in out["indicators"][0]["outputs"] if o["key"] == "est")["values"]
    at = keys.index("2025-01-21")
    assert d[at] == 200 and d[at + 1] == -350 and est[at] == of.EST_REAL and est[at - 1] == of.EST_BAR


def _recorded(keys, **over):
    """行情模块 /api/market/orderflow/bars?levels=true 的样子（docs/tx-market-notes.md 5.2），三根日线。"""
    k1, k2, k3 = keys
    bar = lambda k, buy, sell, neutral, cov, levels: {          # noqa: E731
        "start": f"{k} 09:30", "end": f"{k} 15:00", "ts": 0, "buy": buy, "sell": sell, "neutral": neutral,
        "delta": buy - sell, "volume": buy + sell + neutral, "trades": 9, "coverage": cov, "poc": None, "levels": levels}
    return {"symbol": "600000.SH", "market": "CN", "period": 1440, "step": 0.01, "min_step": 0.01, "unit": "股",
            "timezone": "Asia/Shanghai", "source": "腾讯分笔（每 3 秒左右一笔）", "recording": "running",
            "segments": [], "notes": [],
            "bars": [bar(k1, 300.0, 100.0, 500.0, "full", [[20.01, 200, 50, 0], [20.0, 100, 50, 500]]),
                     bar(k2, 50.0, 400.0, 0.0, "partial", [[20.1, 50, 400, 0]]),
                     bar(k3, 80.0, 20.0, 10.0, "full", [[20.2, 80, 20, 10]])], **over}


def test_footprint_from_recorded_market_bars(market):
    """页面从行情模块取来、随请求带上的分笔：按 end 对到 K 线上；中性量算进成交量和 POC、不算 Delta；只录到一部分的
    历史 K 线按蜡烛画、Delta 按推算；不是这只、这个周期的不用；一根没录到时说怎么录；格式不对报错。"""
    plain = {"symbol": "600000.SH", "count": 20, "chart_type": "footprint", "indicators": [{"uid": "d", "id": "delta"}]}
    keys = series.build(plain, now=AFTER)["bars"]["d"]
    k1, k2, k3 = keys[-4], keys[-3], keys[-2]
    rec = _recorded((k1, k2, k3))
    out = series.build({**plain, "footprint": {"step": 0.01}, "orderflow": {"recorded": rec}}, now=AFTER)
    fp = out["footprint"]
    assert fp["available"] and not fp["sample"] and "外盘" in fp["note"] and fp["step"] == 0.01
    rows = {keys[b["i"]]: b for b in fp["bars"]}
    assert set(rows) == {k1, k2, k3}
    assert not rows[k1]["partial"] and rows[k2]["partial"]                # 只录到一部分的历史 K 线
    # 20.00 那格：买 100 卖 50 中性 500，比 20.01 那格（250）大：POC 算上中性量；Delta 不算中性量
    assert rows[k1]["poc"] == 20.0 and rows[k1]["delta"] == 200
    assert [lv[0] for lv in rows[k1]["levels"]] == [20.0, 20.01] and [lv[4] for lv in rows[k1]["levels"]] == [500, 0]
    assert all(len(lv) == 4 for lv in rows[k2]["levels"])                 # 这根没有中性量，不带第 5 个数
    d = next(o for o in out["indicators"][0]["outputs"] if o["key"] == "delta")["values"]
    est = next(o for o in out["indicators"][0]["outputs"] if o["key"] == "est")["values"]
    assert d[keys.index(k1)] == 200 and est[keys.index(k1)] == of.EST_REAL
    assert est[keys.index(k2)] != of.EST_REAL                             # 少算了的不拿来当真，按推算
    assert d[keys.index(k3)] == 60 and est[keys.index(k3)] == of.EST_REAL
    # 没给步长：有数据的那几根，高低差的中位数分 24 格左右
    auto = series.build({**plain, "orderflow": {"recorded": rec}}, now=AFTER)
    h, lo = auto["bars"]["h"], auto["bars"]["l"]
    want = float(np.median([h[keys.index(k)] - lo[keys.index(k)] for k in (k1, k2, k3)])) / 24
    assert auto["footprint"]["base_step"] == 0.01 and auto["footprint"]["step"] == of.nice_step(0.01, want) > 0.01
    # 不是这只、这个周期的：不用
    for other in ({**rec, "symbol": "600001.SH"}, {**rec, "period": 5}, {**rec, "market": "CRYPTO"}):
        got = series.build({**plain, "orderflow": {"recorded": other}}, now=AFTER)["footprint"]
        assert got == {"available": False, "reason": of.NO_TRADES, "can_sample": True}
    # 一根也没录到：说怎么录，页面据 can_record 给去录的链接
    empty = series.build({**plain, "orderflow": {"recorded": {**rec, "bars": []}}}, now=AFTER)
    assert empty["footprint"]["reason"] == of.NOT_RECORDED and empty["footprint"]["can_record"]
    assert of.NOT_RECORDED in empty["notes"]
    # 录到的不在这一段（比如回放到更早的日子）：也是没录到
    later = _recorded(("2026-01-05", "2026-01-06", "2026-01-07"))
    assert series.build({**plain, "orderflow": {"recorded": later}}, now=AFTER)["footprint"]["reason"] == of.NOT_RECORDED
    # 格式不对
    for bad, msg in (({**rec, "bars": "x"}, "格式"), ([1, 2], "格式"),
                     ({**rec, "bars": [{**rec["bars"][0], "levels": [[20.0, "x", 1]]}]}, "不是数字"),
                     ({**rec, "bars": [{**rec["bars"][0], "buy": -1}]}, "不对"),
                     ({**rec, "bars": [{**rec["bars"][0], "levels": [[20.0, 1]]}]}, "格式"),
                     ({**rec, "bars": [rec["bars"][0]] * (of.RELAY_MAX_BARS + 1)}, "太长")):
        with pytest.raises(ChartError, match=msg):
            series.build({**plain, "orderflow": {"recorded": bad}}, now=AFTER)
    # 示例数据优先（用户点了看示例）
    smp = series.build({**plain, "footprint": {"sample": True}, "orderflow": {"recorded": rec, "sample": True}}, now=AFTER)
    assert smp["footprint"]["sample"]


def test_recorded_bars_reach_export_and_minutes(market):
    """导出也用带来的分笔；分钟线按 end 的"日期 时:分"对上（和腾讯分钟 K 线一个时刻）。"""
    import json

    from stockagent.server.chart import extras
    plain = {"symbol": "600000.SH", "count": 20, "indicators": [{"uid": "d", "id": "delta"}]}
    keys = series.build(plain, now=AFTER)["bars"]["d"]
    rec = _recorded((keys[-4], keys[-3], keys[-2]))
    name, body, _ = extras.export({**plain, "orderflow": {"recorded": rec}}, "json", now=AFTER)
    data = json.loads(body)
    col = next(i for i, c in enumerate(data["columns"]) if c.startswith("Delta"))
    row = next(r for r in data["rows"] if r[0] == keys[-4])
    assert row[col] == 200
    sym = ds.resolve("600000.SH")
    got = of.from_market({**rec, "period": 5, "bars": [{**rec["bars"][0], "end": "2025-02-28 09:35"}]}, sym, "5m")
    assert list(got["bars"]) == ["2025-02-28 09:35"] and got["recorded"]
    assert of.from_market({**rec, "period": 5}, sym, "1m") is None


def test_heatmap_and_ladder(market):
    sym = ds.resolve("600000.SH")
    assert of.heatmap(sym, "day", market, False)["reason"] == of.HEATMAP_CN_HK
    us = ds.resolve("AAPL")
    empty = of.heatmap(us, "day", market.tail(5), False)
    assert not empty["available"] and empty["can_sample"]
    smp = of.heatmap(us, "day", market.tail(5), True)
    assert smp["sample"] and len(smp["snapshots"]) == 5 and len(smp["snapshots"][0]["bids"]) == 20
    book = {"bids": [{"price": 9.99, "volume": 300}, {"price": 9.98, "volume": 100}],
            "asks": [{"price": 10.0, "volume": 200}, {"price": 10.01, "volume": 500}]}
    lad = of.ladder(book)
    assert [r["price"] for r in lad["rows"]] == [10.01, 10.0, 9.99, 9.98]
    assert lad["rows"][0]["ask_cum"] == 700 and lad["rows"][3]["bid_cum"] == 400 and lad["max"] == 500


def test_alert_conditions_on_orderflow(market, monkeypatch):
    cond = {"left": {"kind": "footprint", "side": "buy", "run": 2}, "op": "greater", "right": {"kind": "value", "value": 0}}
    # 警报在后台算，拿不到行情模块录的分笔（模块之间没有给后台用的取数接口）：这个条件建不了，说清原因
    with pytest.raises(ChartError, match="拿不到行情模块录的分笔"):
        al.check_condition(cond)
    held: dict = {"bars": []}
    monkeypatch.setattr(ds, "get_orderflow_bars", lambda *a: {"step": 0.01, "bars": held["bars"]}, raising=False)
    c = al.check_condition(cond)
    assert c["left"] == {"kind": "footprint", "side": "buy", "ratio": 3.0, "run": 2}
    assert al.describe(c).startswith("足迹图主动买连续失衡")
    with pytest.raises(ChartError):
        al.check_condition({"left": {"kind": "footprint", "side": "both"}, "op": "greater",
                            "right": {"kind": "value", "value": 0}})
    sym = ds.resolve("600000.SH")
    df = market[["date", "open", "high", "low", "close", "volume"]].tail(3).reset_index(drop=True)
    fr = al.Frame(df, "day", False, None, df["date"].dt.strftime("%Y-%m-%d").tolist(), sym)
    with pytest.raises(ChartError, match="没有录下来的分笔"):
        al.operand_series(c["left"], fr)
    key = fr.dates[-1]
    held["bars"] = [{"date": key, "buy": 1, "sell": 1, "levels": LEVELS}]
    s = al.operand_series(c["left"], fr)
    assert np.isnan(s[0]) and s[-1] == 1                  # 10.01~10.03 一段
    ok, details, _ = al.evaluate([c], fr)
    assert ok
    cvd = al.check_condition({"left": {"kind": "indicator", "id": "cvd", "params": {"mode": "ticks", "reset": "none"}},
                              "op": "greater", "right": {"kind": "value", "value": 0}})
    vals = al.operand_series(cvd["left"], fr)
    assert np.isnan(vals[0]) and vals[-1] == 0.0      # 只有最后一根有逐笔：1 − 1


# ------------------------------------------------------------------ Python 写的指标 ----

def test_python_lines_shapes_and_errors():
    n = 3
    one = series.python_lines(pd.Series([1, 2, 3]), None, None, n)
    assert one[0]["name"] == "值" and one[0]["values"].tolist() == [1, 2, 3]
    two = series.python_lines(pd.DataFrame({"a": [1, 2, 3], "b": [3, 2, 1]}), {"b": "hist"}, {"a": "#ff0000"}, n)
    assert [(x["name"], x["style"], x["color"]) for x in two] == [("a", "line", "#ff0000"), ("b", "hist", None)]
    for bad, msg in ((None, "result"), ([1, 2], "一样多"), ({"x": ["a", "b", "c"]}, "不是数字"),
                     ({f"k{i}": [1, 2, 3] for i in range(13)}, "12")):
        with pytest.raises(ChartError, match=msg):
            series.python_lines(bad, None, None, n)
    with pytest.raises(ChartError, match="第 2 行"):
        series.check_python("a = 1\nb = (\n")
    with pytest.raises(ChartError):
        series.check_py_params({"bad-name": 1})


def test_build_runs_python_through_given_runner(market):
    seen = []

    def runner(code, df, params):
        seen.append((code, len(df), params))
        return series.python_lines({"两倍": df["close"] * 2}, {"两倍": "dash"}, None, len(df))
    req = {"symbol": "600000.SH", "count": 20, "indicators": [{"uid": "p", "python": "result = bars.close * 2",
                                                              "params": {"n": 5}, "name": "试试"}]}
    out = series.build(req, now=AFTER, python=runner)
    ind = out["indicators"][0]
    assert ind["kind"] == "python" and ind["name"] == "试试" and ind["outputs"][0]["style"] == "dash"
    assert ind["outputs"][0]["values"] == pytest.approx((market["close"].iloc[-20:] * 2).round(6).tolist())
    assert seen[0][1] == len(market) and seen[0][2] == {"n": 5}             # 带上了预热
    off = series.build(req, now=AFTER)["indicators"][0]
    assert "运行环境" in off["error"]


def test_python_indicator_end_to_end_through_runtime(tmp_path, market):
    from fastapi.testclient import TestClient

    from stockagent.config import Settings
    from stockagent.server.app import create_app
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path / "data", agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=False)
    with TestClient(create_app(settings), base_url="http://localhost:8000", client=("127.0.0.1", 50000),
                    headers={"X-Requested-With": "stockagent"}) as c:
        body = {"symbol": "600000.SH", "count": 20, "indicators": [
            {"uid": "p", "python": "n = int(params['n'])\nresult = {'均线': bars.close.rolling(n).mean()}", "params": {"n": 5}}]}
        r = c.post("/api/chart/series", json=body)
        assert r.status_code in (403, 409)                                   # 运行环境默认关着
        rt = c.app.state.runtime
        rt.set_settings(enabled=True)
        token = c.get("/api/runtime/token").json()["token"]
        hdr = {"Origin": "http://localhost:8000", "X-Runtime-Token": token}
        assert c.post("/api/chart/series", json=body).status_code == 403      # 没带口令
        r = c.post("/api/chart/series", json=body, headers=hdr)
        assert r.status_code == 200, r.text
        vals = r.json()["indicators"][0]["outputs"][0]["values"]
        assert vals == pytest.approx(market["close"].rolling(5).mean().iloc[-20:].round(6).tolist())
        bad = c.post("/api/chart/series", headers=hdr, json={**body, "indicators": [{"uid": "q", "python": "result = 1/0"}]})
        assert "ZeroDivisionError" in bad.json()["indicators"][0]["error"]
        f = c.post("/api/chart/formulas", json={"name": "py", "lang": "python", "code": "result = bars.close"}).json()
        assert f["lang"] == "python"
        assert c.post("/api/chart/formulas", json={"name": "坏", "lang": "python", "code": "x = ("}).status_code == 400
