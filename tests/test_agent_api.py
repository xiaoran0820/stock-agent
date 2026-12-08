"""工具目录、调用记录、MCP（终端版方案 5.8）：副作用标签、只开放只读的、鉴权和 Origin、回答超长报错、记录留 30 天。不联网。"""

from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient

from .pa_helpers import frame, patch_loader
from .test_tools_screen_signals import _no_recommending
from stockagent import tools
from stockagent.config import Settings
from stockagent.server.agent_api import calls, catalog, mcp
from stockagent.server.agent_api.api import mcp_info
from stockagent.server.app import create_app
from stockagent.store import Store

JSON = {"content-type": "application/json"}


def _settings(tmp_path, password: str = "") -> Settings:
    return Settings(host="0.0.0.0" if password else "127.0.0.1", port=8000, app_password=password,
                    data_dir=tmp_path / "data", agent_id="", environment_id="", session_budget_usd=2.0,
                    workspace="default", fake_brain=False)


@pytest.fixture()
def client(tmp_path, monkeypatch):
    patch_loader(monkeypatch, {"600519": frame(2).iloc[:1700].reset_index(drop=True)})
    with TestClient(create_app(_settings(tmp_path)), base_url="http://localhost:8000", client=("127.0.0.1", 50000),
                    headers={"X-Requested-With": "stockagent", "User-Agent": "test-client/1.0"}) as c:
        yield c


def rpc(client, method, params=None, mid=1, headers=None):
    msg = {"jsonrpc": "2.0", "id": mid, "method": method}
    if params is not None:
        msg["params"] = params
    return client.post("/mcp", json=msg, headers=headers or {})


# ------------------------------------------------------------- 工具目录 ----

def test_every_shared_tool_has_an_honest_label():
    assert set(catalog.LEGACY_EFFECTS) == {t.name for t in tools.TOOLS}
    assert catalog.LEGACY_EFFECTS["update_watchlist"] == ["write"]
    assert all(v == ["read"] for k, v in catalog.LEGACY_EFFECTS.items() if k != "update_watchlist")
    assert catalog.legacy_effects() == catalog.LEGACY_EFFECTS and catalog.legacy_effects() is not catalog.LEGACY_EFFECTS
    assert catalog.clean_effects(["read"]) == ["read"]
    assert catalog.clean_effects(None) == ["write"]                       # 没报的按 write 算
    assert catalog.clean_effects(["read", "funds"]) == ["write"]          # 报了不认识的也按 write
    assert catalog.clean_effects(["delete", "write"]) == ["write", "delete"]


def test_catalog_endpoint(client):
    out = client.get("/api/tools").json()
    assert out["limit_chars"] == 20_000
    by_name = {t["name"]: t for t in out["tools"]}
    assert [t["name"] for t in out["tools"]][:16] == [t.name for t in tools.TOOLS]
    for t in out["tools"]:
        assert {"name", "title", "description", "effects", "input_schema", "mcp", "source", "saves_result"} <= set(t)
        assert t["mcp"] == (t["effects"] == ["read"])
    assert by_name["analyze_price_action"]["source"] == "module:pa" and by_name["analyze_price_action"]["mcp"]
    assert not by_name["update_watchlist"]["mcp"] and by_name["run_backtest"]["saves_result"]
    assert out["mcp"]["url"] == "http://localhost:8000/mcp" and out["mcp"]["auth"] == "local"
    assert out["mcp"]["command"] == "claude mcp add --transport http kanpan http://localhost:8000/mcp"
    assert "tools" in client.get("/api/status").json()["features"]


def test_mcp_info_never_contains_the_password(tmp_path):
    class Req:
        base_url = "http://192.168.1.5:8000/"
    info = mcp_info(Req(), _settings(tmp_path, password="s3cret-pass"))
    assert info["auth"] == "bearer" and "Authorization: Bearer <你的访问口令>" in info["command"]
    assert "s3cret-pass" not in json.dumps(info, ensure_ascii=False)


# ------------------------------------------------------------- 调用记录 ----

def test_assistant_calls_are_recorded_once(client):
    ctx = tools.ToolContext(Store(":memory:"))
    args = {"symbol": "600519"}
    out = tools.execute("get_evidence", args, ctx)
    assert not out.is_error, out.data
    rows = client.get("/api/calls").json()["calls"]
    assert len(rows) == 1
    row = rows[0]
    assert (row["origin"], row["tool"], row["effects"], row["ok"]) == ("assistant", "get_evidence", ["read"], True)
    assert {"id", "at", "origin", "client", "tool", "effects", "ok", "summary", "ms"} <= set(row)
    assert row["summary"].startswith("量化证据：600519")

    # 上层自己记（助手模块包住一次调用）：里面经过 tools.execute 的那层不重复记
    res = calls.record_run("assistant", "get_evidence", ["read"], args, lambda: tools.execute("get_evidence", args, ctx))
    assert not res.is_error
    assert len(client.get("/api/calls").json()["calls"]) == 2

    bad = tools.execute("analyze_price_action", {"symbol": "600519", "risk_pct": 50}, ctx)
    assert bad.is_error
    last = client.get("/api/calls", params={"tool": "analyze_price_action"}).json()["calls"][0]
    assert not last["ok"] and "单笔风险额度" in last["summary"]


def test_records_are_kept_30_days(tmp_path):
    log = calls.CallLog(tmp_path / "c.db")
    now = time.time()
    log.add(origin="external", tool="a", effects=["read"], ok=True, summary="old", at=now - 31 * 86400)
    log.add(origin="assistant", tool="b", effects=["read"], ok=True, summary="new", at=now - 86400)
    assert [r["tool"] for r in log.list()] == ["b"]              # 过期的不给
    log.prune(now)
    assert log._db.execute("SELECT COUNT(*) FROM calls").fetchone()[0] == 1
    assert [r["tool"] for r in log.list(origin="external")] == []
    log.close()


# ------------------------------------------------------------------ MCP ----

def test_initialize_ping_and_list(client):
    r = rpc(client, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                   "clientInfo": {"name": "t", "version": "1"}})
    res = r.json()["result"]
    assert res["protocolVersion"] == "2025-06-18" and res["capabilities"] == {"tools": {"listChanged": False}}
    assert res["serverInfo"]["name"] == "kanpan"
    newer = rpc(client, "initialize", {"protocolVersion": "2099-01-01"}).json()["result"]
    assert newer["protocolVersion"] == mcp.PROTOCOL_VERSIONS[0]
    assert rpc(client, "ping", mid="p").json() == {"jsonrpc": "2.0", "id": "p", "result": {}}

    listed = rpc(client, "tools/list").json()["result"]["tools"]
    names = {t["name"] for t in listed}
    assert {"get_quotes", "analyze_price_action", "get_evidence"} <= names
    assert "update_watchlist" not in names                                 # 会改数据的不开放
    for t in listed:
        assert t["inputSchema"]["type"] == "object" and t["annotations"]["readOnlyHint"] is True


def test_tools_call(client):
    r = rpc(client, "tools/call", {"name": "analyze_price_action", "arguments": {"symbol": "600519"}})
    res = r.json()["result"]
    assert res["isError"] is False
    data = json.loads(res["content"][0]["text"])
    assert {"conclusion", "gates", "evidence", "disclaimer"} <= set(data)
    assert len(res["content"][0]["text"]) <= catalog.MAX_CHARS

    bad = rpc(client, "tools/call", {"name": "analyze_price_action", "arguments": {"symbol": "600519", "risk_pct": 99}})
    assert bad.json()["result"]["isError"] is True

    for name in ("update_watchlist", "no_such_tool"):
        err = rpc(client, "tools/call", {"name": name, "arguments": {}}).json()["error"]
        assert err["code"] == -32602
    assert rpc(client, "tools/call", {"name": "get_quotes", "arguments": [1]}).json()["error"]["code"] == -32602

    rows = client.get("/api/calls", params={"origin": "external"}).json()["calls"]
    assert [r["tool"] for r in rows] == ["analyze_price_action", "analyze_price_action"]
    assert rows[0]["client"] == "test-client/1.0" and rows[0]["ok"] is False and rows[1]["ok"] is True
    assert client.get("/api/calls", params={"origin": "assistant"}).json()["calls"] == []    # 外部调用不算成助手的


def test_long_answers_fail_instead_of_being_cut(client, monkeypatch):
    real = tools.execute

    def huge(name, args, ctx):
        if name == "get_watchlist":
            return tools.ToolResult({"items": ["x" * 100] * 300})
        return real(name, args, ctx)

    monkeypatch.setattr(tools, "execute", huge)
    res = rpc(client, "tools/call", {"name": "get_watchlist", "arguments": {}}).json()["result"]
    assert res["isError"] is True
    msg = json.loads(res["content"][0]["text"])["error"]
    assert "结果太长" in msg and "20000" in msg
    row = client.get("/api/calls", params={"origin": "external"}).json()["calls"][0]
    assert not row["ok"] and "结果太长" in row["summary"]


def test_protocol_edges(client):
    assert client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}).status_code == 202
    assert client.post("/mcp", json={"jsonrpc": "2.0", "id": 9, "result": {}}).status_code == 202
    batch = client.post("/mcp", json=[{"jsonrpc": "2.0", "id": 1, "method": "ping"}])
    assert batch.status_code == 400 and batch.json()["error"]["code"] == -32600
    parse = client.post("/mcp", content=b"{oops", headers=JSON)
    assert parse.status_code == 400 and parse.json()["error"]["code"] == -32700
    assert client.post("/mcp", json={"id": 1, "method": "ping"}).json()["error"]["code"] == -32600
    assert client.post("/mcp", json={"jsonrpc": "2.0", "id": None, "method": "ping"}).json()["error"]["code"] == -32600
    assert rpc(client, "resources/list").json()["error"]["code"] == -32601
    old = rpc(client, "ping", headers={"MCP-Protocol-Version": "1999-01-01"})
    assert old.status_code == 400
    assert rpc(client, "ping", headers={"MCP-Protocol-Version": "2025-06-18"}).status_code == 200
    got = client.get("/mcp")
    assert got.status_code == 405 and got.headers["allow"] == "POST"


def test_local_only_without_password(client, tmp_path):
    assert rpc(client, "ping", headers={"Origin": "http://localhost:8000"}).status_code == 200
    assert rpc(client, "ping", headers={"Origin": "https://evil.example"}).status_code == 403
    assert rpc(client, "ping", headers={"Origin": "null"}).status_code == 403
    assert rpc(client, "ping", headers={"Host": "evil.example"}).status_code == 403          # DNS 重绑定
    text = client.post("/mcp", content=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}),
                       headers={"content-type": "text/plain"})
    assert text.status_code == 415
    with TestClient(client.app, base_url="http://localhost:8000", client=("192.168.1.20", 50000)) as remote:
        assert rpc(remote, "ping").status_code == 403


def test_bearer_password(tmp_path, monkeypatch):
    patch_loader(monkeypatch)
    app = create_app(_settings(tmp_path, password="pw-123456"))
    with TestClient(app, base_url="http://192.168.1.5:8000", client=("192.168.1.20", 50000)) as c:
        no = rpc(c, "ping")
        assert no.status_code == 401 and no.headers["www-authenticate"].startswith("Bearer")
        assert rpc(c, "ping", headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert c.post("/mcp?token=pw-123456", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 401
        ok = rpc(c, "ping", headers={"Authorization": "Bearer pw-123456"})
        assert ok.status_code == 200 and ok.json()["result"] == {}
        cross = rpc(c, "ping", headers={"Authorization": "Bearer pw-123456", "Origin": "https://evil.example"})
        assert cross.status_code == 403
        for _ in range(mcp.MAX_FAILURES):
            rpc(c, "ping", headers={"Authorization": "Bearer nope"})
        assert rpc(c, "ping", headers={"Authorization": "Bearer pw-123456"}).status_code == 429   # 连续输错锁一会儿


def test_external_calls_cannot_write(tmp_path):
    store = Store(tmp_path / "s.db")
    ro = catalog.ReadOnlyStore(store)
    assert ro.save_artifact("backtest", "t", {"a": 1}) is None
    assert store.get_artifact("x") is None and ro.watchlist() == store.watchlist()
    with pytest.raises(tools.ToolError):
        ro.watchlist_add("600519.SH", "贵州茅台", "CN", "stock")
    before = store.watchlist()
    assert before, "新库里有默认的自选"
    out = tools.execute("update_watchlist", {"remove": [before[0]["symbol"]]}, tools.ToolContext(ro))
    assert out.is_error and "只读" in out.data["error"] and store.watchlist() == before


def test_words():
    _no_recommending(mcp.INSTRUCTIONS)
    assert "策略是纪律，不是预测" in mcp.INSTRUCTIONS

    class Req:
        base_url = "http://localhost:8000/"
    _no_recommending(json.dumps(mcp_info(Req(), _settings_stub()), ensure_ascii=False))


def _settings_stub():
    class S:
        app_password = ""
    return S()
