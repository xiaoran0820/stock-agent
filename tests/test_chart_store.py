"""图表模块的存储（stockagent/server/chart/store.py）：画线的增删改、撤销重做 100 步、版本冲突、检查；警报、日志、模板、笔记、公式。"""

from __future__ import annotations

import time

import pytest

from stockagent.server.chart import store as cs
from stockagent.server.chart.library import ChartError


@pytest.fixture
def st(tmp_path):
    s = cs.ChartStore(tmp_path / "chart.db")
    yield s
    s.close()


def line(i=1, price=10.0, kind="trendline"):
    pts = {1: [{"t": "2024-01-02", "p": price}], 2: [{"t": "2024-01-02", "p": price}, {"t": "2024-02-01", "p": price + 1}],
           3: [{"t": "2024-01-02", "p": price}, {"t": "2024-02-01", "p": price + 1}, {"t": "2024-01-10", "p": price - 1}]}
    item = {"id": f"L{i}", "kind": kind, "points": pts[cs.KINDS[kind][1]], "style": {"color": "c2", "width": 2}}
    if kind == "text":
        item["text"] = "备注"
    return item


def test_add_update_remove_and_versions(st):
    d = st.drawings("600519.SH", "day")
    assert d["version"] == 0 and d["items"] == [] and d["undo"] == 0
    d = st.apply("600519.SH", "day", 0, [{"op": "add", "item": line(1)}, {"op": "add", "item": line(2, 12)}])
    assert d["version"] == 1 and [x["id"] for x in d["items"]] == ["L1", "L2"] and d["undo"] == 1
    moved = {**line(1, 11), "points": [{"t": "2024-01-03", "p": 11}, {"t": "2024-02-02", "p": 13}]}
    d = st.apply("600519.SH", "day", 1, [{"op": "update", "id": "L1", "item": moved}])
    assert d["items"][0]["points"][0] == {"t": "2024-01-03", "p": 11.0}
    d = st.apply("600519.SH", "day", 2, [{"op": "remove", "id": "L2"}])
    assert [x["id"] for x in d["items"]] == ["L1"] and d["version"] == 3
    assert st.drawings("600519.SH", "week")["items"] == []             # 图层分开
    assert st.all_drawings("600519.SH") == {"day": d["items"]}


def test_undo_redo(st):
    st.apply("AAPL.US", "day", None, [{"op": "add", "item": line(1)}])
    st.apply("AAPL.US", "day", None, [{"op": "add", "item": line(2)}])
    st.apply("AAPL.US", "day", None, [{"op": "clear"}])
    assert st.drawings("AAPL.US", "day")["items"] == []
    d = st.step("AAPL.US", "day", "undo")
    assert [x["id"] for x in d["items"]] == ["L1", "L2"] and d["redo"] == 1
    d = st.step("AAPL.US", "day", "undo")
    assert [x["id"] for x in d["items"]] == ["L1"]
    d = st.step("AAPL.US", "day", "redo")
    assert [x["id"] for x in d["items"]] == ["L1", "L2"]
    st.apply("AAPL.US", "day", None, [{"op": "add", "item": line(3)}])       # 新改动清掉重做
    d = st.drawings("AAPL.US", "day")
    assert d["redo"] == 0
    assert st.step("AAPL.US", "day", "redo")["version"] == d["version"]      # 没有可重做的，原样


def test_undo_keeps_100_steps(st):
    for i in range(120):
        st.apply("00700.HK", "day", None, [{"op": "add", "item": line(i)}])
    d = st.drawings("00700.HK", "day")
    assert len(d["items"]) == 120 and d["undo"] == cs.UNDO_STEPS
    for _ in range(cs.UNDO_STEPS):
        d = st.step("00700.HK", "day", "undo")
    assert len(d["items"]) == 20 and d["undo"] == 0
    assert st.step("00700.HK", "day", "undo")["items"] == d["items"]


def test_stale_version_is_refused(st):
    st.apply("600519.SH", "day", 0, [{"op": "add", "item": line(1)}])
    with pytest.raises(cs.StaleError) as e:
        st.apply("600519.SH", "day", 0, [{"op": "add", "item": line(2)}])
    assert e.value.current["version"] == 1 and len(e.value.current["items"]) == 1


def test_failed_batch_changes_nothing(st):
    st.apply("600519.SH", "day", None, [{"op": "add", "item": line(1)}])
    with pytest.raises(ChartError, match="要删的线不在了"):
        st.apply("600519.SH", "day", None, [{"op": "add", "item": line(2)}, {"op": "remove", "id": "nope"}])
    d = st.drawings("600519.SH", "day")
    assert [x["id"] for x in d["items"]] == ["L1"] and d["undo"] == 1


@pytest.mark.parametrize("item, msg", [
    ({"kind": "circle", "points": []}, "不认识的画线"),
    ({"kind": "trendline", "points": [{"t": "2024-01-02", "p": 1}]}, "要 2 个点"),
    ({"kind": "hline", "points": [{"t": "2024/01/02", "p": 1}]}, "2024-05-06"),
    ({"kind": "hline", "points": [{"t": "2024-01-02", "p": float("nan")}]}, "要是数字"),
    ({"kind": "hline", "points": [{"t": "2024-01-02", "p": 1}], "id": "a b"}, "id"),
    ({"kind": "hline", "points": [{"t": "2024-01-02", "p": 1}], "style": {"color": "red; x"}}, "颜色"),
    ({"kind": "hline", "points": [{"t": "2024-01-02", "p": 1}], "style": {"width": 9}}, "线宽"),
    ({"kind": "fib", "points": [{"t": "2024-01-02", "p": 1}, {"t": "2024-01-03", "p": 2}],
      "style": {"levels": [0.5, 9]}}, "档位"),
    ({"kind": "text", "points": [{"t": "2024-01-02", "p": 1}], "text": ""}, "写点字"),
    ({"kind": "text", "points": [{"t": "2024-01-02", "p": 1}], "text": "字" * 400}, "最长"),
])
def test_drawing_checks(item, msg):
    with pytest.raises(ChartError, match=msg):
        cs.check_drawing(item)


def test_drawing_keeps_only_known_fields():
    out = cs.check_drawing({"kind": "fib", "points": [{"t": "2024-01-02", "p": 1, "x": 9},
                                                      {"t": "2024-01-03 10:30", "p": 2}],
                            "style": {"levels": [0, 0.5, 1], "evil": "<script>"}, "onclick": "x"})
    assert set(out) == {"id", "kind", "points", "style", "text"}
    assert out["style"] == {"levels": [0.0, 0.5, 1.0]} and out["points"][0] == {"t": "2024-01-02", "p": 1.0}


def test_layer_and_symbol_checks(st):
    with pytest.raises(ChartError, match="图层"):
        st.drawings("600519.SH", "year")
    with pytest.raises(ChartError, match="股票代码"):
        st.drawings("../etc", "day")
    assert st.drawings("600519.sh", "day:renko")["layer"] == "day:renko"


def test_limits(st, monkeypatch):
    monkeypatch.setattr(cs, "MAX_DRAWINGS", 3)
    st.apply("600519.SH", "day", None, [{"op": "add", "item": line(i)} for i in range(3)])
    with pytest.raises(ChartError, match="最多 3 条线"):
        st.apply("600519.SH", "day", None, [{"op": "add", "item": line(9)}])
    with pytest.raises(ChartError, match="id 重复"):
        st.apply("600519.SH", "day", None, [{"op": "remove", "id": "L0"}, {"op": "add", "item": line(1)}])


def test_alerts_and_log(st):
    a = st.add_alert({"symbol": "600519.SH", "name": "破位", "conditions": []})
    assert a["status"] == "active" and a["state"] == {} and a["name"] == "破位"
    a = st.update_alert(a["id"], status="paused", state={"fired": 1})
    assert a["status"] == "paused" and a["state"] == {"fired": 1} and a["name"] == "破位"
    assert st.update_alert("nope", status="paused") is None
    now = time.time()
    old = st.log_fire(a["id"], {"message": "很久以前"}, at=now - 91 * 86400)
    e1 = st.log_fire(a["id"], {"message": "一"}, at=now - 10)
    e2 = st.log_fire(a["id"], {"message": "二"}, at=now)
    log = st.alert_log()
    assert [x["message"] for x in log] == ["二", "一"]                 # 90 天以前的删掉了
    assert old["id"] < e1["id"] < e2["id"] and st.last_log_id() == e2["id"]
    assert [x["message"] for x in st.alert_log(after=e1["id"])] == ["二"]
    assert st.delete_alert(a["id"]) and st.alerts() == []


def test_templates_formulas_notes_layout(st):
    t = st.save_template("我的均线", {"indicators": [{"id": "ma", "params": {"n1": 5}}]})
    t2 = st.save_template("改名", {"indicators": []}, t["id"])
    assert t2["id"] == t["id"] and st.templates()[0]["name"] == "改名"
    with pytest.raises(ChartError, match="不能是空的"):
        st.save_template(" ", {})
    f = st.save_formula("双均线差", {"code": "MA(C,5)-MA(C,20)", "params": {}, "placement": "pane"})
    assert st.formula(f["id"])["code"] == "MA(C,5)-MA(C,20)"
    assert st.delete_formula(f["id"]) and st.formula(f["id"]) is None
    n = st.save_note("600519.SH", "2024-03-01", "开了股东大会")
    st.save_note("600519.SH", "2024-02-01", "早一点的")
    assert [x["text"] for x in st.notes("600519.SH")] == ["早一点的", "开了股东大会"]
    st.save_note("600519.SH", "2024-03-02", "改过", n["id"])
    assert st.notes("600519.SH")[-1]["t"] == "2024-03-02"
    with pytest.raises(ChartError, match="不在了"):
        st.save_note("600519.SH", "2024-03-02", "x", "nope")
    st.set_kv("layout", {"cells": 4})
    assert st.get_kv("layout") == {"cells": 4} and st.get_kv("none") is None
    with pytest.raises(ChartError, match="太大"):
        st.set_kv("layout", {"x": "y" * 70000})


def test_survives_reopen(tmp_path):
    s = cs.ChartStore(tmp_path / "c.db")
    s.apply("600519.SH", "day", None, [{"op": "add", "item": line(1)}])
    s.close()
    s = cs.ChartStore(tmp_path / "c.db")
    d = s.drawings("600519.SH", "day")
    assert len(d["items"]) == 1 and d["undo"] == 1
    assert s.step("600519.SH", "day", "undo")["items"] == []
    s.close()
