"""图表的警报（stockagent/server/chart/alerts.py）：条件检查、画的线的价位、判断（收盘比 / 盘中按上一次检查比）、
频率、到期、日志和事件、取数的次数。行情换成替身，不联网。"""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from stockagent.data import service as ds
from stockagent.data.http import DataError
from stockagent.markets import MARKET_TZ
from stockagent.server.chart import alerts as al
from stockagent.server.chart import store as cs
from stockagent.server.chart.library import ChartError

from .conftest import make_frame

CN = MARKET_TZ["CN"]
PRICE = {"kind": "price"}


def val(x):
    return {"kind": "value", "value": x}


def frame_of(closes, highs=None, lows=None, period="day", forming=False, quote=None):
    df = make_frame(closes, highs=highs, lows=lows)
    df["volume"] = 1000.0
    df = df[["date", "open", "high", "low", "close", "volume"]]
    return al.Frame(df, period, forming, quote, df["date"].dt.strftime("%Y-%m-%d").tolist())


# ------------------------------------------------------------------ 检查 ----

def test_check_alert_normalizes():
    a = al.check_alert({"symbol": "600519.SH", "conditions": [{"left": PRICE, "op": "crossing_up", "right": val(1500)}]})
    assert a["symbol"] == "600519.SH" and a["frequency"] == "once" and a["period"] == "day" and a["sound"] is True
    assert a["conditions"] == [{"left": {"kind": "price"}, "op": "crossing_up", "right": {"kind": "value", "value": 1500.0}}]
    ind = al.check_alert({"symbol": "600519.SH", "frequency": "once_per_bar_close", "conditions": [
        {"left": {"kind": "indicator", "id": "ma", "params": {"n1": 5}, "output": "ma1"}, "op": "crossing_up",
         "right": {"kind": "indicator", "id": "ma", "params": {"n1": 20}}}]})
    assert ind["conditions"][0]["right"] == {"kind": "indicator", "id": "ma",
                                             "params": {"n1": 20, "n2": 10, "n3": 20, "n4": 60}, "output": "ma1"}
    ch = al.check_alert({"symbol": "600519.SH", "conditions": [
        {"left": PRICE, "op": "exiting_channel", "right": {"kind": "drawing", "id": "C1"}}]})
    assert ch["conditions"][0]["right2"] == {"kind": "drawing", "id": "C1", "line": 1}
    f = al.check_alert({"symbol": "600519.SH", "conditions": [{"left": {"kind": "formula", "formula_id": "F1"},
                                                               "op": "greater", "right": val(0)}]},
                       formulas={"F1": {"code": "A: C-MA(C,N)", "params": {"N": 5}}})
    assert f["conditions"][0]["left"] == {"kind": "formula", "code": "A: C-MA(C,N)", "params": {"N": 5.0},
                                          "output": "A", "formula_id": "F1"}


@pytest.mark.parametrize("raw, msg", [
    ({"conditions": []}, "1 到 5 个"),
    ({"conditions": [{"left": PRICE, "op": "greater", "right": val(1)}] * 6}, "1 到 5 个"),
    ({"conditions": [{"left": PRICE, "op": "above", "right": val(1)}]}, "运算只能是"),
    ({"conditions": [{"left": {"kind": "news"}, "op": "greater", "right": val(1)}]}, "左边只能是"),
    ({"conditions": [{"left": PRICE, "op": "greater", "right": {"kind": "value", "value": "1"}}]}, "要是数字"),
    ({"conditions": [{"left": {"kind": "indicator", "id": "ma", "output": "x"}, "op": "greater", "right": val(1)}]},
     "没有「x」"),
    ({"conditions": [{"left": {"kind": "indicator", "id": "vp_fixed"}, "op": "greater", "right": val(1)}]}, "不能当条件"),
    ({"conditions": [{"left": {"kind": "formula", "code": "MA(C,"}, "op": "greater", "right": val(1)}]}, "第 1 行"),
    ({"conditions": [{"left": PRICE, "op": "inside_channel", "right": val(1)}]}, "通道要两条边"),
    ({"conditions": [{"left": PRICE, "op": "moving_up", "amount": 0}]}, "大于 0"),
    ({"conditions": [{"left": PRICE, "op": "greater", "right": PRICE}]}, "没有意义"),
    ({"conditions": [{"left": PRICE, "op": "greater", "right": val(1)}], "frequency": "hourly"}, "频率"),
    ({"conditions": [{"left": PRICE, "op": "greater", "right": val(1)}], "expires_at": 1000}, "以后"),
    ({"conditions": [{"left": PRICE, "op": "greater", "right": val(1)}], "period": "year"}, "周期"),
])
def test_check_alert_errors(raw, msg):
    with pytest.raises(ChartError, match=msg):
        al.check_alert({"symbol": "600519.SH", **raw})


def test_describe():
    c = al.check_condition({"left": {"kind": "indicator", "id": "rsi", "params": {"n1": 6}}, "op": "crossing_down",
                            "right": val(30)})
    assert al.describe(c) == "RSI6 下穿 30"                       # 线名里已经有指标名，不再重复
    macd = al.check_condition({"left": {"kind": "indicator", "id": "macd", "output": "dif"}, "op": "greater", "right": val(0)})
    assert al.describe(macd) == "MACD DIF 大于 0"
    m = al.check_condition({"left": PRICE, "op": "moving_up_pct", "amount": 5, "bars": 3})
    assert al.describe(m) == "价格 3 根里上涨至少 5%"


# ------------------------------------------------------------------ 画的线 ----

def test_bar_index_and_future_business_days():
    dates = ["2024-03-27", "2024-03-28", "2024-03-29"]           # 周三、周四、周五
    assert al.bar_index("2024-03-28", dates, "day") == 1
    assert al.bar_index("2024-04-02", dates, "day") == 4       # 下周一是第 3 根、周二第 4 根
    assert al.bar_index("2024-03-26", dates, "day") == -1
    assert al.bar_index("2024-03-30", dates, "day") == 3         # 最后一根以后的周六：算到下周一那根
    assert al.bar_index("2024-04-26", ["2024-03-29"], "week") == 4
    assert al.bar_index("2024-06-28", ["2024-03-29"], "month") == 3


def test_line_values():
    dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2024-01-01", periods=6)]

    def item(kind, pts, **style):
        return {"kind": kind, "points": [{"t": dates[i] if i < 6 else "2024-01-10", "p": p} for i, p in pts],
                "style": style}

    v = al.line_values(item("trendline", [(1, 10), (3, 14)]), dates, "day")[0]
    assert np.isnan(v[0]) and v[1:4].tolist() == [10, 12, 14] and np.isnan(v[4])
    v = al.line_values(item("trendline", [(1, 10), (3, 14)], extend_right=True), dates, "day")[0]
    assert v[5] == 18
    v = al.line_values(item("ray", [(3, 14), (1, 10)]), dates, "day")[0]       # 往左的射线
    assert v[0] == 8 and np.isnan(v[4])
    v = al.line_values(item("extended", [(1, 10), (2, 11)]), dates, "day")[0]
    assert v.tolist() == [9, 10, 11, 12, 13, 14]
    v = al.line_values(item("hray", [(2, 7)]), dates, "day")[0]
    assert np.isnan(v[1]) and v[2:].tolist() == [7] * 4
    ch = al.line_values(item("channel", [(0, 10), (2, 12), (1, 8)]), dates, "day")
    assert ch[0][:3].tolist() == [10, 11, 12] and ch[1][:3].tolist() == [7, 8, 9]
    r = al.line_values(item("rect", [(1, 12), (3, 9)]), dates, "day")
    assert r[0][2] == 12 and r[1][2] == 9 and np.isnan(r[0][4])
    f = al.line_values(item("fib", [(0, 10), (2, 20)], levels=[0, 0.5, 1]), dates, "day")
    assert (f[0][3], f[1][3], f[2][3]) == (20, 15, 10)
    with pytest.raises(ChartError, match="不能当警报"):
        al.line_values(item("vline", [(1, 1)]), dates, "day")


# ------------------------------------------------------------------ 判断 ----

def test_bar_mode_crossing_and_compare():
    fr = frame_of([10, 11, 9, 12])
    up = [al.check_condition({"left": PRICE, "op": "crossing_up", "right": val(10)})]
    assert al.evaluate(up, fr, mode="bar")[0]                 # 9 → 12
    down = [al.check_condition({"left": PRICE, "op": "crossing_down", "right": val(10)})]
    assert not al.evaluate(down, fr, mode="bar")[0]
    both = up + [al.check_condition({"left": PRICE, "op": "greater", "right": val(11.5)})]
    ok, details, _ = al.evaluate(both, fr, mode="bar")
    assert ok and [d["ok"] for d in details] == [True, True] and details[0]["left"] == 12
    assert not al.evaluate(up + [al.check_condition({"left": PRICE, "op": "less", "right": val(11.5)})], fr)[0]


def test_moving_and_channel_and_volume():
    fr = frame_of([10, 10, 10, 11])
    assert al.evaluate([al.check_condition({"left": PRICE, "op": "moving_up_pct", "amount": 10, "bars": 2})], fr)[0]
    assert not al.evaluate([al.check_condition({"left": PRICE, "op": "moving_up", "amount": 1.5, "bars": 3})], fr)[0]
    assert al.evaluate([al.check_condition({"left": PRICE, "op": "moving_down", "amount": 1, "bars": 1})],
                       frame_of([10, 9]))[0]
    inside = al.check_condition({"left": PRICE, "op": "inside_channel", "right": val(10.5), "right2": val(12)})
    assert al.evaluate([inside], fr)[0]
    enter = al.check_condition({"left": PRICE, "op": "entering_channel", "right": val(10.5), "right2": val(12)})
    assert al.evaluate([enter], fr)[0]
    vr = al.check_condition({"left": {"kind": "volume_ratio", "n": 2}, "op": "greater", "right": val(1.5)})
    fr.df.loc[3, "volume"] = 2000.0
    assert al.evaluate([vr], fr)[0]


def test_indicator_formula_and_drawing_operands():
    closes = [10] * 20 + [9, 8, 9, 12]
    fr = frame_of(closes)
    golden = al.check_condition({"left": {"kind": "indicator", "id": "ma", "params": {"n1": 2}},
                                 "op": "crossing_up", "right": {"kind": "indicator", "id": "ma", "params": {"n1": 5}}})
    assert al.evaluate([golden], fr)[0]
    form = al.check_condition({"left": {"kind": "formula", "code": "X: C - REF(C,1)"}, "op": "greater", "right": val(2)})
    assert al.evaluate([form], fr)[0]
    line = {"id": "L1", "kind": "hline", "points": [{"t": fr.dates[0], "p": 11}], "style": {}}
    cond = al.check_condition({"left": PRICE, "op": "crossing_up", "right": {"kind": "drawing", "id": "L1"}})
    assert al.evaluate([cond], fr, {"L1": line})[0]
    with pytest.raises(al.MissingDrawing):
        al.evaluate([cond], fr, {})


def test_live_mode_needs_a_baseline_and_sees_intrabar_spikes():
    cond = [al.check_condition({"left": PRICE, "op": "crossing_up", "right": val(10)})]
    fr = frame_of([9, 9.5], highs=[9.2, 9.6], lows=[8.8, 9.4], forming=True)
    ok, _, base = al.evaluate(cond, fr, mode="live", baselines=None)
    assert not ok and base["0"]["l"] == 9.5 and base["0"]["hi"] == 9.6        # 第一次只记下起点
    fr2 = frame_of([9, 9.7], highs=[9.2, 10.4], lows=[8.8, 9.4], forming=True)   # 冲到 10.4 又回到 9.7
    ok, _, base2 = al.evaluate(cond, fr2, mode="live", baselines=base)
    assert ok
    fr3 = frame_of([9, 9.8], highs=[9.2, 10.4], lows=[8.8, 9.4], forming=True)   # 最高没变：不算又穿了一次
    assert not al.evaluate(cond, fr3, mode="live", baselines=base2)[0]
    fr4 = frame_of([9, 10.2], highs=[9.2, 10.4], lows=[8.8, 9.4], forming=True)
    assert al.evaluate(cond, fr4, mode="live", baselines=base2)[0]               # 收盘价从下面上来


# ------------------------------------------------------------------ 定时检查 ----

class Market:
    """替身：日 K、批量行情，数着取了几次。"""

    def __init__(self, monkeypatch, closes):
        self.hist_calls = 0
        self.quote_calls = 0
        self.closes = list(closes)
        self.quote = None
        monkeypatch.setattr(ds, "get_history", self.history)
        monkeypatch.setattr(ds, "get_quotes", self.quotes)

    def history(self, sym, start=None, end=None, **kw):
        self.hist_calls += 1
        df = make_frame(self.closes, start="2024-03-01")
        df["volume"] = 1000.0
        return SimpleNamespace(df=df, quality="vendor", note="", events=[], degraded=False)

    def quotes(self, symbols):
        self.quote_calls += 1
        if self.quote is None:
            raise DataError("连不上")
        return [dict(self.quote, symbol=s) for s in symbols]

    def set(self, price, when, high=None, low=None, open_=None):
        self.quote = {"name": "测试股", "price": price, "open": open_ or price, "high": high or price,
                      "low": low or price, "volume": 5000.0 + price, "time": when.isoformat(), "change_pct": 1.0}


def last_day(closes):
    return pd.bdate_range("2024-03-01", periods=len(closes))[-1]


@pytest.fixture
def setup(tmp_path, monkeypatch):
    st = cs.ChartStore(tmp_path / "chart.db")
    events = []
    closes = [10.0] * 30
    mk = Market(monkeypatch, closes)
    eng = al.AlertEngine(st, lambda topic, payload: events.append((topic, payload)))
    yield SimpleNamespace(st=st, mk=mk, eng=eng, events=events, day=last_day(closes) + pd.offsets.BDay(1))
    st.close()


def at(day, hh, mm=0):
    return datetime(day.year, day.month, day.day, hh, mm, tzinfo=CN)


def add(st, freq="once", **cond):
    payload = al.check_alert({"symbol": "600519.SH", "frequency": freq, "name": "测试",
                              "conditions": [cond or {"left": PRICE, "op": "crossing_up", "right": val(10.5)}]})
    return st.add_alert(payload)


def test_once_fires_logs_publishes_and_stops(setup):
    s = setup
    a = add(s.st)
    s.mk.set(10.2, at(s.day, 10, 0))
    assert s.eng.check(at(s.day, 10, 0)) == []                 # 第一次只记起点
    s.mk.set(10.8, at(s.day, 10, 1))
    fired = s.eng.check(at(s.day, 10, 1))
    assert len(fired) == 1 and fired[0]["price"] == 10.8 and fired[0]["stock"] == "测试股"
    assert fired[0]["message"] == "价格 上穿 10.5" and fired[0]["bar"] == s.day.strftime("%Y-%m-%d")
    assert s.events == [("chart.alert_fired", fired[0])]
    assert s.st.alert_log()[0]["id"] == fired[0]["id"]
    assert s.st.alert(a["id"])["status"] == "triggered" and s.st.alert(a["id"])["state"]["fired"] == 1
    s.mk.set(10.2, at(s.day, 10, 2))
    s.eng.check(at(s.day, 10, 2))
    s.mk.set(10.9, at(s.day, 10, 3))
    assert s.eng.check(at(s.day, 10, 3)) == []                 # 已经停用
    assert s.mk.hist_calls == 1                                 # 日 K 一天只取一次
    assert s.mk.quote_calls == 2                                # 停用以后不再取行情


def test_unchanged_quote_is_not_rechecked(setup):
    s = setup
    add(s.st, "every", left=PRICE, op="greater", right=val(10))
    s.mk.set(10.2, at(s.day, 10, 0))
    assert len(s.eng.check(at(s.day, 10, 0))) == 1
    assert s.eng.check(at(s.day, 10, 5)) == []                 # 行情没变（休市时就是这样）
    s.mk.set(10.3, at(s.day, 10, 1))
    assert s.eng.check(at(s.day, 10, 0) + timedelta(seconds=30)) == []          # 每次满足：最多每分钟一次
    s.mk.set(10.4, at(s.day, 10, 2))
    assert len(s.eng.check(at(s.day, 10, 2))) == 1


def test_once_per_bar(setup):
    s = setup
    add(s.st, "once_per_bar", left=PRICE, op="greater", right=val(10))
    s.mk.set(10.2, at(s.day, 10, 0))
    assert len(s.eng.check(at(s.day, 10, 0))) == 1
    s.mk.set(10.3, at(s.day, 10, 1))
    assert s.eng.check(at(s.day, 10, 1)) == []
    nxt = s.day + pd.offsets.BDay(1)
    s.mk.closes.append(10.3)
    s.mk.set(10.4, at(nxt, 10, 0))
    assert len(s.eng.check(at(nxt, 10, 0))) == 1                # 新的一根
    assert s.mk.hist_calls == 2                                 # 换了一天才再取日 K


def test_once_per_bar_close(setup):
    s = setup
    add(s.st, "once_per_bar_close", left=PRICE, op="crossing_up", right=val(10.5))
    s.mk.set(11, at(s.day, 10, 0))
    assert s.eng.check(at(s.day, 10, 0)) == []                 # 盘中不看
    s.mk.closes.append(11.0)                                    # 收盘定下来以后，日 K 里有了今天这根
    fired = s.eng.check(at(s.day, 15, 40))
    assert len(fired) == 1 and fired[0]["bar"] == s.day.strftime("%Y-%m-%d")
    assert s.eng.check(at(s.day, 15, 50)) == []                # 同一根只判断一次
    assert s.mk.hist_calls == 2                                 # 定下来以前一次、以后一次


def test_expiry_and_missing_drawing(setup):
    s = setup
    a = add(s.st)
    payload = {k: v for k, v in a.items() if k not in ("id", "status", "created_at", "updated_at", "state")}
    s.st.update_alert(a["id"], payload={**payload, "expires_at": at(s.day, 9, 0).timestamp()})
    b = add(s.st, left=PRICE, op="crossing_up", right={"kind": "drawing", "id": "gone"})
    s.mk.set(10.2, at(s.day, 10, 0))
    s.eng.check(at(s.day, 10, 0))
    assert s.st.alert(a["id"])["status"] == "expired"
    paused = s.st.alert(b["id"])
    assert paused["status"] == "paused" and "删了" in paused["state"]["reason"]


def test_drawing_alert_uses_live_geometry(setup):
    s = setup
    s.st.apply("600519.SH", "day", None, [{"op": "add", "item": {"id": "H", "kind": "hline", "points": [
        {"t": "2024-03-01", "p": 10.5}]}}])
    add(s.st, "once", left=PRICE, op="crossing_up", right={"kind": "drawing", "id": "H"})
    s.mk.set(10.2, at(s.day, 10, 0))
    s.eng.check(at(s.day, 10, 0))
    s.st.apply("600519.SH", "day", None, [{"op": "update", "id": "H", "item": {"kind": "hline", "points": [
        {"t": "2024-03-01", "p": 10.3}]}}])                      # 拖了线：按新位置判断
    s.mk.set(10.4, at(s.day, 10, 1))
    fired = s.eng.check(at(s.day, 10, 1))
    assert len(fired) == 1 and fired[0]["conditions"][0]["right"] == 10.3


def test_quote_failure_does_not_crash(setup):
    s = setup
    add(s.st)
    assert s.eng.check(at(s.day, 10, 0)) == [] and "行情没取到" in s.eng.last_run["error"]


def test_live_bar_from_quote():
    today = datetime(2024, 4, 1).date()
    q = {"price": 10.5, "open": 10.0, "high": 10.6, "low": 9.9, "volume": 100.0, "time": "2024-04-01T10:00:00+08:00"}
    assert al.live_bar(q, "CN", today) == {"date": pd.Timestamp(today), "open": 10.0, "high": 10.6, "low": 9.9,
                                           "close": 10.5, "volume": 100.0}
    assert al.live_bar({**q, "time": "2024-03-29T15:00:00+08:00"}, "CN", today) is None      # 还没开盘
    assert al.live_bar({**q, "open": None}, "CN", today) is None


def test_week_frame_merges_live_day(setup, monkeypatch):
    s = setup
    s.mk.set(12.0, at(s.day, 10, 0), high=12.5)
    sym = ds.resolve("600519.SH")
    fr = s.eng.feed.frame(sym, "week", "qfq", s.mk.quote, at(s.day, 10, 0))
    assert fr.forming and fr.df["close"].iloc[-1] == 12.0 and fr.df["high"].iloc[-1] == 12.5
    done = s.eng.feed.frame(sym, "week", "qfq", s.mk.quote, at(s.day, 10, 0), live=False)
    assert done.df["date"].iloc[-1] < pd.Timestamp(s.day)
