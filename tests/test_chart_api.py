"""图表模块装在真实的应用上：/api/chart/… 的接口、警报触发后的日志和事件、给助手的工具、给人看的文字。网络全是替身。"""

from __future__ import annotations

import json
import re
from datetime import datetime
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi.testclient import TestClient

from stockagent.config import Settings
from stockagent.data import service as ds
from stockagent.markets import MARKET_TZ
from stockagent.server.app import create_app
from stockagent.server.registry import ToolUnavailable

from .conftest import make_frame

CSRF = {"X-Requested-With": "stockagent"}          # 写操作要带（server/auth.py）
BANNED = ("建议买入", "建议卖出", "目标价", "必涨", "稳赚")
N = 260


def no_recommending(text: str) -> None:
    for w in BANNED:
        assert w not in text, w
    for m in re.finditer("推荐", text):
        assert text[max(0, m.start() - 2):m.start()] in ("不是", "不当"), text[max(0, m.start() - 20):m.end() + 10]


@pytest.fixture
def client(tmp_path, monkeypatch):
    frames = {}

    def frame(code):
        if code not in frames:
            i = np.arange(N)
            df = make_frame(20 + 3 * np.sin(i / 9 + (hash(code) % 7)) + i * 0.01, start="2024-01-02")
            df["volume"] = 1e6
            frames[code] = df
        return frames[code]

    quote = {"price": 25.0, "open": 24.0, "high": 25.5, "low": 23.5, "volume": 1e6,
             "time": datetime.now(MARKET_TZ["CN"]).isoformat(timespec="seconds"), "change_pct": 1.0}
    monkeypatch.setattr(ds, "get_history", lambda sym, start=None, end=None, **kw: SimpleNamespace(
        df=frame(sym.code), quality="vendor", note="", events=[], degraded=False))
    monkeypatch.setattr(ds, "get_quote", lambda sym: {"name": f"名{getattr(sym, 'code', sym)}"})
    monkeypatch.setattr(ds, "get_quotes", lambda symbols: [dict(quote, symbol=str(s), name="测试股") for s in symbols])
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path / "data", agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=False)
    with TestClient(create_app(settings), base_url="http://localhost:8000", client=("127.0.0.1", 50000),
                    headers=CSRF) as c:
        c.frame = frame
        yield c


def tool(client, name):
    return next(t for t in client.app.state.modules.tools() if t["name"] == name)


def test_module_is_registered(client):
    mods = {m["id"]: m for m in client.get("/api/modules").json()["modules"]}
    assert mods["chart"]["ok"] and "chart_create_alert" in mods["chart"]["tools"]
    assert "chart" in client.get("/api/status").json()["features"]


def test_meta_lists_everything_and_wording(client):
    m = client.get("/api/chart/meta").json()
    # 12-09 加了交易时段成交量分布、衍生品三个；12-19 加了 BBI、神奇九转、两个背离、涨跌停价位线、筹码分布
    assert len(m["indicators"]) == 57 and len(m["chart_types"]) == 16
    assert "A 股" in m["categories"]
    assert m["not_done"] == []
    assert {p["id"] for p in m["periods"]} >= {"day", "week", "month", "5m"}
    assert m["drawings"]["undo_steps"] == 100 and len(m["drawings"]["kinds"]) == 13
    assert m["alerts"]["check_seconds"] == 30 and m["export"]["formats"] == ["csv", "json", "parquet"]
    assert "ma_cross" in {s["id"] for s in m["markers"]["strategies"]}
    no_recommending(json.dumps(m, ensure_ascii=False))


def test_series_endpoint_and_errors(client):
    r = client.post("/api/chart/series", json={"symbol": "600000.SH", "count": 60, "indicators": [{"id": "boll"}]})
    assert r.status_code == 200
    body = r.json()
    assert len(body["bars"]["c"]) == 60 and body["indicators"][0]["id"] == "boll"
    r = client.post("/api/chart/series", json={"symbol": "600000.SH", "chart_type": "pie"})
    assert r.status_code == 400 and "图表类型" in r.json()["error"]
    r = client.post("/api/chart/series", json={"symbol": "600000.SH", "count": 5})
    assert r.status_code == 400


def line(did="L1", p=20.0):
    return {"id": did, "kind": "hline", "points": [{"t": "2024-06-03", "p": p}]}


def test_drawings_undo_redo_and_stale(client):
    q = {"symbol": "600000.SH", "layer": "day"}
    r = client.post("/api/chart/drawings", json={**q, "base": 0, "ops": [{"op": "add", "item": line()}]})
    assert r.status_code == 200 and r.json()["version"] == 1 and r.json()["undo"] == 1
    r = client.post("/api/chart/drawings", json={**q, "base": 0, "ops": [{"op": "clear"}]})
    assert r.status_code == 409 and r.json()["current"]["version"] == 1 and "最新" in r.json()["error"]
    assert client.post("/api/chart/drawings/undo", json=q).json()["items"] == []
    assert client.post("/api/chart/drawings/redo", json=q).json()["items"][0]["id"] == "L1"
    got = client.get("/api/chart/drawings", params=q).json()
    assert got["items"][0]["kind"] == "hline" and got["redo"] == 0
    assert "day" in client.get("/api/chart/drawings/all", params={"symbol": "600000.SH"}).json()["layers"]
    r = client.post("/api/chart/drawings", json={**q, "ops": [{"op": "add", "item": {"id": "x", "kind": "nope"}}]})
    assert r.status_code == 400


def test_alerts_flow_fires_logs_and_publishes(client):
    events = []
    client.app.state.chart_alerts.publish.__self__.subscribe("chart.alert_fired", events.append)
    cond = {"left": {"kind": "price"}, "op": "greater", "right": {"kind": "value", "value": 5}}
    bad = client.post("/api/chart/alerts", json={"symbol": "600000.SH", "conditions": [
        {"left": {"kind": "price"}, "op": "crossing", "right": {"kind": "drawing", "id": "nope"}}]})
    assert bad.status_code == 400 and "不在" in bad.json()["error"]
    client.post("/api/chart/drawings", json={"symbol": "600000.SH", "layer": "day",
                                             "ops": [{"op": "add", "item": {"id": "T", "kind": "text",
                                                                            "points": [{"t": "2024-06-03", "p": 1}],
                                                                            "text": "注"}}]})
    bad = client.post("/api/chart/alerts", json={"symbol": "600000.SH", "conditions": [
        {"left": {"kind": "price"}, "op": "crossing", "right": {"kind": "drawing", "id": "T"}}]})
    assert bad.status_code == 400 and "不能当警报" in bad.json()["error"]

    a = client.post("/api/chart/alerts", json={"symbol": "600000.SH", "name": "高于 5", "conditions": [cond]}).json()
    listed = client.get("/api/chart/alerts").json()
    assert listed["alerts"][0]["texts"] == ["价格 大于 5"] and listed["check_seconds"] == 30
    fired = client.post("/api/chart/alerts/check").json()["fired"]
    assert len(fired) == 1 and fired[0]["alert"] == "高于 5" and fired[0]["stock"] == "测试股"
    assert events == fired
    log = client.get("/api/chart/alerts/log", params={"after": 0}).json()
    assert log["last_id"] == fired[0]["id"] and log["items"][0]["message"] == "价格 大于 5"
    assert client.get("/api/chart/alerts/log", params={"after": log["last_id"]}).json()["items"] == []
    assert client.get(f"/api/chart/alerts").json()["alerts"][0]["status"] == "triggered"

    r = client.post(f"/api/chart/alerts/{a['id']}/resume").json()
    assert r["status"] == "active" and r["state"] == {}
    assert client.post(f"/api/chart/alerts/{a['id']}/pause").json()["status"] == "paused"
    upd = client.put(f"/api/chart/alerts/{a['id']}", json={"symbol": "600000.SH", "frequency": "every",
                                                           "conditions": [cond]}).json()
    assert upd["frequency"] == "every" and upd["status"] == "active"
    assert client.put("/api/chart/alerts/nope", json={"symbol": "600000.SH", "conditions": [cond]}).status_code == 400
    assert client.delete(f"/api/chart/alerts/{a['id']}").json() == {"deleted": True}
    assert client.get("/api/chart/alerts").json()["alerts"] == []


def test_orderflow_alerts_go_through_the_market_modules_read_only_tool(client, monkeypatch):
    """足迹图、Delta、CVD 的警报经注册表调行情模块登记的只读工具取分笔：工具在不在决定页面能不能选、能不能建；
    这只没在录时建好以后说清会怎样（不替用户开始录：只调了这一个只读工具）。注册表换成替身，和行情模块现在登记了什么无关。"""
    reg = client.app.state.modules
    create_tool = tool(client, "chart_create_alert")["handler"]          # 下面换掉 tools() 之前先拿到
    calls = []
    present = {"on": True}

    def read(name, args):
        calls.append((name, dict(args)))
        if not present["on"] or name != "market_orderflow_bars":
            raise ToolUnavailable(name)
        return {"symbol": args["symbol"], "market": "CN", "period": args["period"], "step": 0.01, "bars": [],
                "recording": None, "segments": [], "notes": []}
    monkeypatch.setattr(reg, "read", read)
    monkeypatch.setattr(reg, "tools", lambda: [{"name": "market_orderflow_bars", "effects": ["read"]}] if present["on"] else [])
    assert client.get("/api/chart/meta").json()["orderflow"]["alert_trades"] is True
    fp = {"left": {"kind": "footprint", "side": "buy"}, "op": "greater", "right": {"kind": "value", "value": 0}}
    a = client.post("/api/chart/alerts", json={"symbol": "600000.SH", "conditions": [fp]})
    assert a.status_code == 200, a.text
    warn = a.json()["warnings"]
    assert len(warn) == 1 and "还没有录过 600000.SH 的分笔" in warn[0] and "不会替你开始录" in warn[0]
    assert {name for name, _ in calls} == {"market_orderflow_bars"}
    delta = {"left": {"kind": "indicator", "id": "delta"}, "op": "greater", "right": {"kind": "value", "value": 0}}
    d = client.post("/api/chart/alerts", json={"symbol": "600000.SH", "conditions": [delta]}).json()
    assert "推算" in d["warnings"][0]
    plain = client.post("/api/chart/alerts", json={"symbol": "600000.SH", "conditions": [
        {"left": {"kind": "price"}, "op": "greater", "right": {"kind": "value", "value": 5}}]}).json()
    assert "warnings" not in plain
    created = create_tool({"symbol": "600000.SH", "conditions": [fp]})
    assert "不会替你开始录" in created["warnings"][0]

    present["on"] = False                                        # 行情模块没起来、卸掉了
    assert client.get("/api/chart/meta").json()["orderflow"]["alert_trades"] is False
    r = client.post("/api/chart/alerts", json={"symbol": "600000.SH", "conditions": [fp]})
    assert r.status_code == 400 and "拿不到录下来的分笔" in r.json()["error"]
    d = client.post("/api/chart/alerts", json={"symbol": "600000.SH", "conditions": [delta]}).json()
    assert "行情模块没起来" in d["warnings"][0]
    no_recommending(json.dumps([warn, d["warnings"]], ensure_ascii=False))


def test_templates_formulas_notes_layout(client):
    t = client.post("/api/chart/templates", json={"name": "常用", "payload": {"indicators": [{"id": "macd"}],
                                                                             "chart_type": "hollow"}})
    assert t.status_code == 200 and t.json()["indicators"] == [{"id": "macd"}]
    bad = client.post("/api/chart/templates", json={"name": "坏", "payload": {"indicators": [{"id": "nope"}]}})
    assert bad.status_code == 400
    assert len(client.get("/api/chart/templates").json()["items"]) == 1
    assert client.delete(f"/api/chart/templates/{t.json()['id']}").json() == {"deleted": True}

    ok = client.post("/api/chart/formulas/check", json={"code": "A: MA(C,N);", "params": {"N": 5}}).json()
    assert ok["outputs"] == ["A"] and ok["params"] == {"N": 5.0}
    err = client.post("/api/chart/formulas/check", json={"code": "A: MA(C,"})
    assert err.status_code == 400 and err.json()["error"]
    f = client.post("/api/chart/formulas", json={"name": "均线差", "code": "A: C-MA(C,5);"}).json()
    got = client.get("/api/chart/formulas").json()
    assert got["items"][0]["id"] == f["id"] and got["doc"]
    r = client.post("/api/chart/series", json={"symbol": "600000.SH", "count": 20,
                                               "indicators": [{"formula_id": f["id"]}]}).json()
    assert r["indicators"][0]["name"] == "均线差"
    assert client.delete(f"/api/chart/formulas/{f['id']}").json() == {"deleted": True}

    n = client.post("/api/chart/notes", json={"symbol": "600000.SH", "t": "2024-06-03", "text": "看这里"}).json()
    assert client.get("/api/chart/notes", params={"symbol": "600000.SH"}).json()["items"][0]["id"] == n["id"]
    assert client.post("/api/chart/notes", json={"symbol": "600000.SH", "t": "昨天", "text": "x"}).status_code == 400
    assert client.delete(f"/api/chart/notes/{n['id']}").json() == {"deleted": True}

    assert client.get("/api/chart/layout").json() == {"layout": None}
    lay = {"grid": "2x2", "link": {"symbol": True}, "panes": [{"symbol": "600000.SH"}]}
    assert client.put("/api/chart/layout", json=lay).json() == {"saved": True}
    assert client.get("/api/chart/layout").json()["layout"] == lay
    assert client.put("/api/chart/layout", json={"x": "y" * 70000}).status_code == 400


def test_export_compare_markers_scan_profile(client):
    r = client.post("/api/chart/export", params={"format": "csv"}, json={"symbol": "600000.SH", "count": 20})
    assert r.status_code == 200 and 'attachment; filename="600000.SH_day_qfq_' in r.headers["content-disposition"]
    assert r.content.decode("utf-8").lstrip("﻿").count("\n") == 21
    pq = client.post("/api/chart/export", params={"format": "parquet"}, json={"symbol": "600000.SH"})
    assert pq.status_code == 409 and pq.json()["code"] == "pyarrow"          # 测试的环境里没有 pyarrow（test_chart_export.py）
    assert client.post("/api/chart/export", params={"format": "xlsx"}, json={"symbol": "600000.SH"}).status_code == 400
    c = client.post("/api/chart/compare", json={"symbol": "600000.SH", "count": 30, "symbols": ["000001.SZ"]}).json()
    assert len(c["series"][0]["close"]) == 30
    m = client.get("/api/chart/markers", params={"symbol": "600000.SH", "kinds": "signal", "strategy": "ma_cross",
                                                 "params": json.dumps({"fast": 5, "slow": 20}), "count": 200}).json()
    assert m["items"] and m["notes"]
    no_recommending(json.dumps(m, ensure_ascii=False))
    assert client.get("/api/chart/markers", params={"symbol": "600000.SH", "params": "{bad"}).status_code == 400
    client.app.state.store.watchlist_add("600000.SH", "甲", "CN")
    s = client.post("/api/chart/scan", json={"conditions": [{"left": {"kind": "price"}, "op": "greater",
                                                             "right": {"kind": "value", "value": 0}}]}).json()
    wl = client.app.state.store.watchlist()                    # 默认自选股加上刚加的那只
    assert s["total"] == len(wl) and s["matched"] == s["total"] and "600000.SH" in {r["symbol"] for r in s["rows"]}
    p = client.post("/api/chart/profile", json={"symbol": "600000.SH", "from": "2024-03-01", "to": "2024-04-30"}).json()
    assert p["rows"] and p["poc"] is not None


def test_agent_tools(client):
    ind = tool(client, "chart_read_indicators")["handler"]({"symbol": "600000.SH", "indicators": [{"id": "rsi"}],
                                                            "rows": 5})
    assert len(ind["dates"]) == 5 and "RSI" in "".join(ind["indicators"][0]["lines"])
    made = tool(client, "chart_create_alert")["handler"]({"symbol": "600000.SH", "conditions": [
        {"left": {"kind": "price"}, "op": "crossing_up", "right": {"kind": "value", "value": 30}}]})
    assert "不会下单" in made["note"]
    listed = tool(client, "chart_list_alerts")["handler"]({})
    assert listed["alerts"][0]["texts"] == ["价格 上穿 30"]
    client.post("/api/chart/drawings", json={"symbol": "600000.SH", "layer": "week", "ops": [{"op": "add", "item": line()}]})
    d = tool(client, "chart_read_drawings")["handler"]({"symbol": "sh600000"})
    assert d["layers"]["week"][0]["kind_name"] == "水平线"
    s = tool(client, "chart_scan")["handler"]({"symbols": ["600000.SH"], "conditions": [
        {"left": {"kind": "price"}, "op": "greater", "right": {"kind": "value", "value": 0}}]})
    assert s["matched"] == 1
    for t in client.app.state.modules.tools():
        if t["name"].startswith("chart_"):
            no_recommending(t["description"] + t["title"])
            assert t["effects"] in (["read"], ["write"])
