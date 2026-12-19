"""盘面模块装进应用以后：功能名、路由、给助手的只读工具（docs/qfin-plan.md 3.2、3.6）。不联网，数据都是样本。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from stockagent.config import Settings
from stockagent.server.app import create_app
from tests.test_pulse_fakes import DAYS, NOW, pulse_net  # noqa: F401

CSRF = {"X-Requested-With": "stockagent"}
TOOLS = ("pulse_summary", "pulse_stock", "pulse_limit", "pulse_billboard", "pulse_sector_flow", "pulse_stock_flow")


@pytest.fixture
def client(tmp_path, pulse_net):
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path / "data", agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=False)
    with TestClient(create_app(settings), base_url="http://localhost:8000", client=("127.0.0.1", 50000),
                    headers=CSRF) as c:
        pulse = c.app.state.pulse
        pulse._now = lambda: NOW
        pulse._index_days = lambda: list(DAYS)
        c.net = pulse_net
        yield c


def test_module_is_registered(client):
    mods = {m["id"]: m for m in client.get("/api/modules").json()["modules"]}
    assert mods["pulse"]["ok"] and mods["pulse"]["features"] == ["pulse"]
    assert "pulse" in client.get("/api/status").json()["features"]
    tools = {t["name"]: t for t in client.app.state.modules.tools() if t["name"].startswith("pulse_")}
    assert set(tools) == set(TOOLS)
    assert all(t["effects"] == ["read"] for t in tools.values())
    assert client.net.calls == []                       # 装上的时候不联网


def test_meta(client):
    got = client.get("/api/pulse/meta").json()
    assert got["latest"] == "2026-12-18" and len(got["days"]) == 40 and not got["estimated"]
    assert set(got["tabs"]) == {"limit", "billboard", "flow"} and got["sector_kinds"]["hy"] == "申万一级行业"
    assert got["tabs"]["flow"]["notes"][-1] == got["facts"]
    assert any("主力资金" in n for n in got["tabs"]["flow"]["notes"])


def test_routes(client):
    lim = client.get("/api/pulse/limit", params={"date": "2026-12-18"}).json()
    assert lim["summary"]["up"] == 50 and lim["summary"]["broken_rate"] == 0.2537
    bb = client.get("/api/pulse/billboard").json()
    assert bb["count"] == 71 and bb["date"] == "2026-12-18"
    seats = client.get("/api/pulse/billboard/seats", params={"symbol": "002630", "date": "2026-12-18"}).json()
    assert len(seats["records"]) == 2
    year = client.get("/api/pulse/billboard/stock", params={"symbol": "000721"}).json()
    assert year["times_1y"] == 7
    sec = client.get("/api/pulse/flow/sectors", params={"kind": "gn", "limit": 5}).json()
    assert sec["total"] == 811 and len(sec["items"]) == 5 and len(sec["bottom"]) == 5
    flow = client.get("/api/pulse/flow/stock", params={"symbol": "000721", "days": 5}).json()
    assert len(flow["rows"]) == 5 and flow["sums"]["5"]["main"] == 161765654
    summ = client.get("/api/pulse/summary").json()
    assert summ["limit"]["max_boards"] == 3 and summ["flow"]["industry_top"][0]["name"] == "公用事业"
    other = client.get("/api/pulse/stock", params={"symbol": "00700.HK"}).json()
    assert other["supported"] is False


def test_bad_requests_say_why(client):
    for path, params, words in (("/api/pulse/limit", {"date": "2026-12-13"}, "周末"),
                                ("/api/pulse/limit", {"date": "abc"}, "2026-12-18 这样"),
                                ("/api/pulse/flow/sectors", {"kind": "zz"}, "板块只能是"),
                                ("/api/pulse/flow/stock", {"symbol": "00700.HK"}, "不是 A 股"),
                                ("/api/pulse/billboard/seats", {"symbol": "510300"}, "ETF")):
        r = client.get(path, params=params)
        assert r.status_code == 400 and words in r.json()["error"], (path, r.text)


def test_refused_source_is_a_502_with_the_reason(client):
    client.net.refuse("push2ex.eastmoney.com")
    r = client.get("/api/pulse/limit")
    assert r.status_code == 502 and "HTTP 502" in r.json()["error"] and "过几分钟再试" in r.json()["error"]
    client.net.refuse("push2his.eastmoney.com")
    r = client.get("/api/pulse/flow/stock", params={"symbol": "000721"})
    assert r.status_code == 502 and "个股资金流向" in r.json()["error"]


def test_tools_through_the_registry(client):
    read = client.app.state.modules.read
    summ = read("pulse_summary", {})
    assert summ["limit"]["up"] == 50 and summ["billboard"]["top"][0]["symbol"] == "002119.SZ"
    stock = read("pulse_stock", {"symbol": "000721"})
    assert stock["limit"]["state"] == "up" and stock["billboard"]["times_1y"] == 7 and stock["flow"]["d5"] == 161765654
    lim = read("pulse_limit", {"date": "2026-12-18"})
    assert [g["count"] for g in lim["ladder"]] == [2, 8, 40] and len(lim["broken"]) == 17
    bb = read("pulse_billboard", {})
    assert len(bb["top_net_buy"]) == 10 and bb["bottom_net_buy"][0]["symbol"] == "000811.SZ"
    seats = read("pulse_billboard", {"symbol": "002630", "date": "2026-12-18"})
    assert len(seats["records"]) == 2
    sec = read("pulse_sector_flow", {"kind": "hy", "limit": 3})
    assert [x["name"] for x in sec["top"]] == ["公用事业", "社会服务", "银行"]
    flow = read("pulse_stock_flow", {"symbol": "000721", "days": 3})
    assert len(flow["rows"]) == 3
    with pytest.raises(ValueError, match="周末"):
        read("pulse_limit", {"date": "2026-12-13"})
    client.net.refuse("push2his.eastmoney.com")                     # 000721 的已经在缓存里，换一只
    with pytest.raises(ValueError, match="个股资金流向"):            # 数据源的错误也变成给模型看的话
        read("pulse_stock_flow", {"symbol": "600519"})
