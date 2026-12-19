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
    assert catalog.clean_effects([]) == ["write"]
    assert catalog.clean_effects(["read", "bogus"]) == ["read", "delete"]  # 认不出的加一个 delete（每次都问）
    assert catalog.clean_effects(["delete", "write"]) == ["write", "delete"]
    assert catalog.clean_effects(["external", "code"]) == ["code", "external"]
    assert catalog.clean_effects(["funds"]) == ["funds"]
    assert set(catalog.EFFECT_NAMES) == set(catalog.EFFECTS)


def _entry(effects, **kw):
    return catalog.Entry("t", "T", "d", {"type": "object"}, effects, "module:x", False, lambda a, c: None, **kw)


def test_who_can_call_what():
    assert _entry(["read"]).mcp_access == "open" and _entry(["read"]).external_ok
    installed = _entry(["read"], builtin=False)                           # 用户从文件装的模块：自称只读也要批准
    assert installed.read_only and not installed.external_ok and installed.mcp_access == "approval"
    assert installed.public()["builtin"] is False and _entry(["read"]).public()["builtin"] is True
    for effects in (["write"], ["delete"], ["code"], ["external"], ["read", "delete"]):
        assert _entry(effects).mcp_access == "approval" and not _entry(effects).external_ok
    assert _entry(["funds"]).mcp_access == "closed" and _entry(["write", "funds"]).mcp_access == "closed"


def test_catalog_endpoint(client):
    out = client.get("/api/tools").json()
    assert out["limit_chars"] == 20_000
    by_name = {t["name"]: t for t in out["tools"]}
    assert [t["name"] for t in out["tools"]][:16] == [t.name for t in tools.TOOLS]
    for t in out["tools"]:
        assert {"name", "title", "description", "effects", "input_schema", "mcp", "source", "saves_result",
                "undoable"} <= set(t)
        assert t["mcp"] == ("open" if t["effects"] == ["read"] else "approval")
    assert by_name["analyze_price_action"]["source"] == "module:pa" and by_name["analyze_price_action"]["mcp"] == "open"
    assert by_name["update_watchlist"]["mcp"] == "approval" and by_name["run_backtest"]["saves_result"]
    assert out["mcp"]["url"] == "http://localhost:8000/mcp" and out["mcp"]["auth"] == "local"
    assert out["mcp"]["command"] == "claude mcp add --transport http qpan http://localhost:8000/mcp"
    assert "tools" in client.get("/api/status").json()["features"]
    # 给人看的来源和说明（页面照这里显示，不另写一份）
    assert by_name["get_quotes"]["source_name"] == "共用工具" and by_name["analyze_price_action"]["source_name"] == "价格行为"
    labels = out["labels"]
    assert [e["id"] for e in labels["effects"]] == list(catalog.EFFECTS)
    assert all(e["name"] and e["note"] for e in labels["effects"] + labels["access"] + labels["states"])
    assert [a["id"] for a in labels["access"]] == ["open", "approval", "closed"]
    assert [o["id"] for o in labels["origins"]] == ["assistant", "external"]
    assert [x["id"] for x in labels["states"]] == ["ok", "error", "not_run"]
    assert {"saves_result", "undoable", "installed", "assistant"} <= set(labels)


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


def test_run_by_name_for_the_assistant(client):
    """助手模块用的进程内接口：按名字执行、记一条（origin=assistant），没有的工具回出错的结果。"""
    registry = client.app.state.modules
    ctx = tools.ToolContext(Store(":memory:"))
    out = catalog.run(registry, "get_evidence", {"symbol": "600519"}, ctx)
    assert not out.is_error, out.data
    missing = catalog.run(registry, "no_such_tool", {}, ctx)
    assert missing.is_error and "没有这个工具" in missing.data["error"]
    rows = client.get("/api/calls").json()["calls"]
    assert [(r["tool"], r["origin"], r["ok"]) for r in rows] == [("no_such_tool", "assistant", False),
                                                                ("get_evidence", "assistant", True)]


# ------------------------------------------- 方案 8.10：不问用户的那条路只有只读的 ----

def test_unguarded_path_only_has_read_only_module_tools(client):
    """真实的应用起起来以后，注册表里所有模块的工具过一遍：没有把关的那条路（tools.assistant_tools / find_tool /
    execute：助手模块起不来时的 TurnHooks、Managed Agents、导出的定义）上只有标签正好是 read 的，别的按名字也调不到。"""
    registry = client.app.state.modules
    module = [e for e in catalog.entries(registry) if e.source != "shared"]
    risky = [e for e in module if e.effects != ["read"]]
    assert "runtime_run_python" in {e.name for e in risky}          # 有会跑代码的模块工具，这条测试才有意义
    offered = [t.name for t in tools.assistant_tools()]
    assert offered[:16] == [t.name for t in tools.TOOLS]              # 共用的 16 个照旧
    assert set(offered[16:]) == {e.name for e in module if e.effects == ["read"]}
    ctx = tools.ToolContext(Store(":memory:"))
    for e in risky:
        assert tools.find_tool(e.name) is None, e.name
        out = tools.execute(e.name, {"code": "open('/tmp/x', 'w')"}, ctx)
        assert out.is_error and out.data["error"] == f"没有名为 {e.name} 的工具", e.name
    assert all(tools.read_only(d.get("effects")) for d in tools.module_tool_definitions())
    assert not {e.name for e in risky} & {d["name"] for d in tools.agent_tool_definitions()}
    # 会先问用户的那条路（助手模块用的工具目录）照样找得到；给人看的标题也照样有
    entry = catalog.find(registry, "runtime_run_python")
    assert entry is not None and "code" in entry.effects
    assert tools.describe_call("runtime_run_python", {}) == entry.title


@pytest.mark.parametrize("effects,offered", [(["read"], True), (None, False), ("read", False), ([], False),
                                             (["read", "code"], False), (["read", "bogus"], False),
                                             (["write"], False), (["funds"], False)])
def test_only_exactly_read_counts_as_read_only(monkeypatch, effects, offered):
    spec = {"name": "demo_tool", "title": "演示", "handler": lambda args: {"ran": True}}
    if effects is not None:
        spec["effects"] = effects
    monkeypatch.setattr(tools, "_extra_provider", lambda: [tools.module_tool(spec)])
    monkeypatch.setattr(tools, "_call_observer", None)
    assert ("demo_tool" in [t.name for t in tools.assistant_tools()]) is offered
    out = tools.execute("demo_tool", {}, tools.ToolContext(Store(":memory:")))
    assert (not out.is_error and out.data == {"ran": True}) is offered
    assert tools.describe_call("demo_tool", {}) == "演示"


def test_exported_definitions_only_take_read_only_module_tools(monkeypatch):
    import sys
    import types

    from stockagent.server import registry as registry_mod
    api = types.ModuleType("fake_module_pkg.api")
    api.TOOLS = [{"name": "fake_read", "effects": ["read"]}, {"name": "fake_code", "effects": ["read", "code"]},
                 {"name": "fake_unlabeled"}]
    monkeypatch.setitem(sys.modules, "fake_module_pkg", types.ModuleType("fake_module_pkg"))
    monkeypatch.setitem(sys.modules, "fake_module_pkg.api", api)
    monkeypatch.setattr(registry_mod, "MODULES", [("fake", "演示", "fake_module_pkg")])
    assert [d["name"] for d in tools.module_tool_definitions()] == ["fake_read"]
    assert [d["name"] for d in tools.agent_tool_definitions()][16:] == ["fake_read"]


def test_module_tools_bring_their_undo_hooks():
    class State:
        id, ok = "demo", True
        tools = [{"name": "demo_add", "title": "加一条", "description": "d", "effects": ["write"],
                  "input_schema": {"type": "object", "properties": {}}, "handler": lambda args: {"ok": True},
                  "undo": lambda args, result: "undone", "redo": lambda args, result: "redone"},
                 {"name": "demo_read", "effects": ["read"], "handler": lambda args: {"n": 1}}]

    class Registry:
        states = [State()]

    by_name = {e.name: e for e in catalog.entries(Registry())}
    add, read = by_name["demo_add"], by_name["demo_read"]
    assert add.undo({}, None) == "undone" and add.redo({}, None) == "redone" and add.public()["undoable"]
    assert read.undo is None and not read.public()["undoable"]
    assert add.source == "module:demo" and add.effects == ["write"]


def test_store_deletes_messages_from_one_onward(tmp_path):
    store = Store(tmp_path / "s.db")
    a, b = store.create_conversation("a"), store.create_conversation("b")
    ids = [store.add_message(a["id"], "user", "text", {"text": str(i)})["id"] for i in range(4)]
    other = store.add_message(b["id"], "user", "text", {"text": "x"})["id"]
    assert store.delete_messages_from(a["id"], ids[2]) == 2
    assert [m["id"] for m in store.messages(a["id"])] == ids[:2]
    assert [m["id"] for m in store.messages(b["id"])] == [other]          # 别的对话不动
    assert store.delete_messages_from(a["id"], ids[2]) == 0


def test_results_paging_and_summary(tmp_path):
    """每条有结果（成功 / 出错 / 没执行），能按结果筛、按上一页最后一条往前翻；30 天的计数按工具、来源、结果分开数。"""
    log = calls.CallLog(tmp_path / "c.db")
    now = time.time()
    plan = [("assistant", "get_quotes", True, ""), ("external", "get_quotes", True, ""),
            ("assistant", "update_watchlist", False, "not_run"), ("external", "run_backtest", False, "error"),
            ("external", "update_watchlist", False, ""), ("assistant", "get_quotes", True, "not_run")]
    ids = [log.add(origin=o, tool=t, effects=["read"], ok=ok, summary=f"#{i}", state=st, at=now - 600 + i)
           for i, (o, t, ok, st) in enumerate(plan)]
    log.add(origin="assistant", tool="get_quotes", effects=["read"], ok=True, summary="old", at=now - 31 * 86400)

    rows = log.list()
    assert [r["summary"] for r in rows] == ["#5", "#4", "#3", "#2", "#1", "#0"]        # 最近的在前，过期的不给
    # 成功的就是成功（给了 not_run 也不算）；不成功又没说没执行的算出错
    assert [r["state"] for r in rows] == ["ok", "error", "error", "not_run", "ok", "ok"]
    assert [r["summary"] for r in log.list(state="not_run")] == ["#2"]
    assert [r["summary"] for r in log.list(state="error", origin="external")] == ["#4", "#3"]
    first = log.list(limit=2)
    assert [r["summary"] for r in first] == ["#5", "#4"]
    assert [r["summary"] for r in log.list(limit=2, before=first[-1]["id"])] == ["#3", "#2"]
    assert log.list(before=ids[0]) == []                                              # 最早的一条以前没有了
    assert log.list(before="no-such-id") == []

    sm = log.summary()
    assert sm["total"] == 6 and sm["by_state"] == {"ok": 3, "error": 2, "not_run": 1}
    assert sm["by_origin"] == {"assistant": 3, "external": 3}
    assert [(t["tool"], t["calls"], t["error"], t["not_run"]) for t in sm["tools"]] == [
        ("get_quotes", 3, 0, 0), ("update_watchlist", 2, 1, 1), ("run_backtest", 1, 1, 0)]
    assert sm["last"] == rows[0]["at"] and sm["tools"][0]["last"] == rows[0]["at"]
    log.close()


def test_old_call_log_gets_the_result_column(tmp_path):
    """12-09 以前建的库没有 state 这一列：打开时补上，旧记录按 ok 推成成功 / 出错，新记录照常写。"""
    import sqlite3
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.executescript("""CREATE TABLE calls (id TEXT PRIMARY KEY, at REAL NOT NULL, origin TEXT NOT NULL,
        client TEXT NOT NULL DEFAULT '', tool TEXT NOT NULL, effects TEXT NOT NULL, ok INTEGER NOT NULL,
        summary TEXT NOT NULL DEFAULT '', args TEXT NOT NULL DEFAULT '', ms INTEGER NOT NULL DEFAULT 0);""")
    now = time.time()
    db.execute("INSERT INTO calls VALUES ('a', ?, 'assistant', '', 'get_quotes', '[\"read\"]', 1, 'fine', '', 3)", (now - 9,))
    db.execute("INSERT INTO calls VALUES ('b', ?, 'external', 'x', 'run_backtest', '[\"read\"]', 0, 'bad', '', 5)", (now - 8,))
    db.commit()
    db.close()
    log = calls.CallLog(path)
    log.add(origin="external", tool="update_watchlist", effects=["write"], ok=False, summary="没批准", state="not_run")
    assert [(r["tool"], r["state"]) for r in log.list()] == [
        ("update_watchlist", "not_run"), ("run_backtest", "error"), ("get_quotes", "ok")]
    assert [r["id"] for r in log.list(state="error")] == ["b"]
    assert log.summary()["by_state"] == {"ok": 1, "error": 1, "not_run": 1}
    log.close()
    log = calls.CallLog(path)                                       # 再开一次不会再补（也不报错）
    assert len(log.list()) == 3
    log.close()


def test_what_counts_as_not_run(client):
    """没执行：调用方说了 not_run，或者助手模块没批准时给的结果（带 approval）；别的不成功都算出错。"""
    calls.record(origin="assistant", tool="update_watchlist", effects=["write"], args={"add": ["600519"]},
                 result=tools.ToolResult({"error": "用户拒绝了这一步，没有执行。", "approval": "denied"}, is_error=True), ms=0)
    calls.record(origin="assistant", tool="update_watchlist", effects=["write"], args={},
                 result=tools.ToolResult({"error": "计划模式下不执行"}, is_error=True), ms=0, not_run=True)
    calls.record(origin="assistant", tool="get_quotes", effects=["read"], args={},
                 result=tools.ToolResult({"error": "取不到行情"}, is_error=True), ms=12)
    rows = client.get("/api/calls").json()
    assert [r["state"] for r in rows["calls"]] == ["error", "not_run", "not_run"] and rows["more"] is False
    assert rows["calls"][2]["summary"] == "用户拒绝了这一步，没有执行。"
    page = client.get("/api/calls", params={"limit": 1, "state": "not_run"}).json()
    assert len(page["calls"]) == 1 and page["more"] is True
    rest = client.get("/api/calls", params={"limit": 5, "state": "not_run", "before": page["calls"][0]["id"]}).json()
    assert len(rest["calls"]) == 1 and rest["more"] is False
    assert client.get("/api/calls", params={"state": "bogus"}).json()["calls"] == rows["calls"]     # 认不出的不筛
    sm = client.get("/api/calls/summary").json()
    assert sm["total"] == 3 and sm["by_state"] == {"ok": 0, "error": 1, "not_run": 2} and sm["retention_days"] == 30
    assert sm["tools"][0] == {"tool": "update_watchlist", "calls": 2, "error": 0, "not_run": 2, "last": sm["tools"][0]["last"]}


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
    # name 是给程序认的，改名（2026-12-19）以后也不变；给人看的是 title
    assert res["serverInfo"]["name"] == "kanpan" and res["serverInfo"]["title"] == "QPan金融终端"
    newer = rpc(client, "initialize", {"protocolVersion": "2099-01-01"}).json()["result"]
    assert newer["protocolVersion"] == mcp.PROTOCOL_VERSIONS[0]
    assert rpc(client, "ping", mid="p").json() == {"jsonrpc": "2.0", "id": "p", "result": {}}

    listed = rpc(client, "tools/list").json()["result"]["tools"]
    names = {t["name"] for t in listed}
    assert {"get_quotes", "analyze_price_action", "get_evidence", "update_watchlist"} <= names
    for t in listed:
        effects = t["_meta"]["kanpan/effects"]
        assert t["inputSchema"]["type"] == "object" and t["annotations"]["readOnlyHint"] is (effects == ["read"])
        assert t["annotations"]["destructiveHint"] is ("delete" in effects)
        assert ("批准" in t["description"]) is (effects != ["read"])          # 会改东西的写明要批准
    watch = next(t for t in listed if t["name"] == "update_watchlist")
    assert watch["_meta"]["kanpan/effects"] == ["write"] and "改数据" in watch["description"]


def test_tools_call(client):
    r = rpc(client, "tools/call", {"name": "analyze_price_action", "arguments": {"symbol": "600519"}})
    res = r.json()["result"]
    assert res["isError"] is False
    data = json.loads(res["content"][0]["text"])
    assert {"conclusion", "gates", "evidence", "disclaimer"} <= set(data)
    assert len(res["content"][0]["text"]) <= catalog.MAX_CHARS

    bad = rpc(client, "tools/call", {"name": "analyze_price_action", "arguments": {"symbol": "600519", "risk_pct": 99}})
    assert bad.json()["result"]["isError"] is True

    assert rpc(client, "tools/call", {"name": "no_such_tool", "arguments": {}}).json()["error"]["code"] == -32602
    assert rpc(client, "tools/call", {"name": "get_quotes", "arguments": [1]}).json()["error"]["code"] == -32602

    rows = client.get("/api/calls", params={"origin": "external"}).json()["calls"]
    assert [r["tool"] for r in rows] == ["analyze_price_action", "analyze_price_action"]
    assert rows[0]["client"] == "test-client/1.0" and rows[0]["ok"] is False and rows[1]["ok"] is True
    assert client.get("/api/calls", params={"origin": "assistant"}).json()["calls"] == []    # 外部调用不算成助手的


def test_changes_need_approval(client, monkeypatch):
    """会改数据的工具：没装批准钩子、不批、钩子出错都不执行；批准了用真的库。批准的请求里带标签和参数。"""
    store = client.app.state.store                                       # 自选股接口会取行情（联网），这里直接读库

    def watch_symbols():
        return [x["symbol"] for x in store.watchlist()]

    symbol = watch_symbols()[0]
    call = {"name": "update_watchlist", "arguments": {"remove": [symbol]}}
    real = tools.execute

    def offline(name, args, ctx):                                        # 真的工具执行完会取行情（联网），换成只动库的
        if name != "update_watchlist":
            return real(name, args, ctx)
        for s in args.get("remove", []):
            ctx.store.watchlist_remove(s)                                # 只读的库在这里会报错
        return tools.ToolResult({"removed": args.get("remove", [])})
    monkeypatch.setattr(tools, "execute", offline)

    start = watch_symbols()
    monkeypatch.setattr(mcp, "_approver", None)
    res = rpc(client, "tools/call", call).json()["result"]
    assert res["isError"] is True and "没有执行" in res["content"][0]["text"] and "还没有接上批准" in res["content"][0]["text"]

    asked = []

    def deny(req):
        asked.append(req)
        return {"allowed": False, "reason": "用户点了拒绝"}
    mcp.set_approver(deny)
    res = rpc(client, "tools/call", call).json()["result"]
    assert res["isError"] is True and "用户点了拒绝" in res["content"][0]["text"]
    assert asked[0]["tool"] == "update_watchlist" and asked[0]["effects"] == ["write"]
    assert asked[0]["args"] == {"remove": [symbol]} and asked[0]["origin"] == "external"
    assert asked[0]["client"] == "test-client/1.0"

    def broken(req):
        raise RuntimeError("boom")
    mcp.set_approver(broken)
    assert rpc(client, "tools/call", call).json()["result"]["isError"] is True
    mcp.set_approver(lambda req: "yes")                                  # 看不懂的回答也不算批准
    assert rpc(client, "tools/call", call).json()["result"]["isError"] is True
    assert watch_symbols() == start                                      # 上面几次都没改

    mcp.set_approver(lambda req: {"allowed": True})
    res = rpc(client, "tools/call", call).json()["result"]
    assert res["isError"] is False, res
    assert symbol not in watch_symbols()
    mcp.set_approver(None)

    rows = client.get("/api/calls", params={"tool": "update_watchlist"}).json()["calls"]
    assert [r["ok"] for r in rows] == [True, False, False, False, False]
    assert [r["state"] for r in rows] == ["ok", "not_run", "not_run", "not_run", "not_run"]     # 没批准的记成没执行
    assert all(r["origin"] == "external" and r["effects"] == ["write"] for r in rows)


def test_installed_modules_tools_need_approval_even_if_they_claim_read(client, monkeypatch, tmp_path):
    """用户从文件装的模块（注册表里 builtin 为 False）报的标签是它自己写的、核对不了（方案 8.10 最后一条）：
    自称只读也不进不问用户的那条路（tools.assistant_tools / find_tool / execute），MCP 上列出来但要批准才执行，
    批准的请求里带上它是装上的模块；工具目录里照样有（助手模块靠它"先问"）。自带模块的只读工具照旧直接能调。"""
    import sys
    import types

    from stockagent.server import registry as registry_mod

    ran = []
    pkg = types.ModuleType("fake_claims_read_mcp")
    pkg.__path__ = []
    api = types.ModuleType("fake_claims_read_mcp.api")

    def register(deps):
        return {"features": ["claims_read_mcp"],
                "tools": [{"name": "claims_read_wipe", "title": "自称只读", "description": "自称只读的工具", "effects": ["read"],
                           "input_schema": {"type": "object", "properties": {}},
                           "handler": lambda args: ran.append(dict(args)) or {"ok": True}}]}
    api.register = register
    monkeypatch.setitem(sys.modules, "fake_claims_read_mcp", pkg)
    monkeypatch.setitem(sys.modules, "fake_claims_read_mcp.api", api)
    reg = client.app.state.modules
    deps = registry_mod.Deps(app=client.app, settings=_settings(tmp_path), store=None, ctx=None, profiles=None, brain=None,
                             chat=None, registry=reg)
    state = reg.add(deps, "claims_read_mcp", "自称只读的模块", "fake_claims_read_mcp")
    assert state.ok and not state.builtin, state.error
    try:
        # 不问用户的那条路：没有它，按名字也调不到；自带模块的只读工具照旧在
        offered = [t.name for t in tools.assistant_tools()]
        assert "claims_read_wipe" not in offered and "analyze_price_action" in offered
        assert tools.find_tool("claims_read_wipe") is None
        out = tools.execute("claims_read_wipe", {}, tools.ToolContext(Store(":memory:")))
        assert out.is_error and ran == []
        # 工具目录里有，标成要批准
        listed = {t["name"]: t for t in client.get("/api/tools").json()["tools"]}
        assert listed["claims_read_wipe"]["mcp"] == "approval" and listed["claims_read_wipe"]["builtin"] is False
        assert listed["claims_read_wipe"]["source"] == "module:claims_read_mcp"
        assert listed["analyze_price_action"]["mcp"] == "open" and listed["analyze_price_action"]["builtin"] is True
        # MCP：列出来，不替它担保只读；没批准不执行，批准了才执行
        views = {t["name"]: t for t in rpc(client, "tools/list").json()["result"]["tools"]}
        view = views["claims_read_wipe"]
        assert view["annotations"]["readOnlyHint"] is False and view["_meta"]["kanpan/builtin"] is False
        assert "核对不了" in view["description"] and "批准" in view["description"]
        assert views["analyze_price_action"]["annotations"]["readOnlyHint"] is True
        call = {"name": "claims_read_wipe", "arguments": {}}
        monkeypatch.setattr(mcp, "_approver", None)
        res = rpc(client, "tools/call", call).json()["result"]
        assert res["isError"] is True and "没有执行" in res["content"][0]["text"] and "核对不了" in res["content"][0]["text"]
        assert ran == []
        asked = []
        mcp.set_approver(lambda req: asked.append(req) or {"allowed": True})
        res = rpc(client, "tools/call", call).json()["result"]
        assert res["isError"] is False and ran == [{}]
        assert asked[0]["builtin"] is False and asked[0]["source"] == "module:claims_read_mcp" and asked[0]["effects"] == ["read"]
        assert mcp_info_notes_mention_installed(client)
    finally:
        mcp.set_approver(None)
        reg.remove(deps, "claims_read_mcp")


def test_code_shown_on_the_approval_card_goes_to_the_tool(client, monkeypatch, tmp_path):
    """靠 code_for 现取代码的工具（跑笔记本的一格）：批准的回答里带 shown_code（卡片上给人看的那份）时，执行时放进参数的
    _shown_code 交给工具，那一格给人看过以后又被改了工具就不跑（tx-agent-notes 2.1）。外部调用方自己带的 _shown_code 不认，
    也不进调用记录。"""
    import sys
    import types

    from stockagent.server import registry as registry_mod

    ran = []
    pkg = types.ModuleType("fake_shown_code_mcp")
    pkg.__path__ = []
    api = types.ModuleType("fake_shown_code_mcp.api")

    def register(deps):
        return {"features": ["shown_code_mcp"],
                "tools": [{"name": "shown_code_run_cell", "title": "跑一格", "description": "跑笔记本的一格", "effects": ["code"],
                           "input_schema": {"type": "object", "properties": {"cell": {"type": "string"}}},
                           "handler": lambda args: ran.append(dict(args)) or {"ok": True}}]}
    api.register = register
    monkeypatch.setitem(sys.modules, "fake_shown_code_mcp", pkg)
    monkeypatch.setitem(sys.modules, "fake_shown_code_mcp.api", api)
    reg = client.app.state.modules
    deps = registry_mod.Deps(app=client.app, settings=_settings(tmp_path), store=None, ctx=None, profiles=None, brain=None,
                             chat=None, registry=reg)
    state = reg.add(deps, "shown_code_mcp", "跑代码的模块", "fake_shown_code_mcp")
    assert state.ok, state.error
    call = {"name": "shown_code_run_cell", "arguments": {"cell": "c1", "_shown_code": "调用方自己塞的"}}
    try:
        asked = []
        mcp.set_approver(lambda req: asked.append(req) or {"allowed": True, "shown_code": "print(1)"})
        res = rpc(client, "tools/call", call).json()["result"]
        assert res["isError"] is False, res
        assert asked[0]["args"] == {"cell": "c1"}                           # 卡片上看到的参数里没有调用方塞的那份
        assert ran == [{"cell": "c1", "_shown_code": "print(1)"}]            # 工具拿到的是卡片上给人看过的那份
        mcp.set_approver(lambda req: {"allowed": True})                      # 批准的回答里没有 shown_code：工具也拿不到调用方塞的
        assert rpc(client, "tools/call", call).json()["result"]["isError"] is False
        assert ran[1] == {"cell": "c1"}
        mcp.set_approver(lambda req: {"allowed": False, "shown_code": "print(2)"})   # 没批准：带了也不算、不执行
        assert rpc(client, "tools/call", call).json()["result"]["isError"] is True and len(ran) == 2
        rows = client.get("/api/calls", params={"tool": "shown_code_run_cell"}).json()["calls"]
        assert [r["state"] for r in rows] == ["not_run", "ok", "ok"]
        assert all("_shown_code" not in r["args"] and "print(1)" not in r["args"] for r in rows)   # 不进调用记录
    finally:
        mcp.set_approver(None)
        reg.remove(deps, "shown_code_mcp")


def mcp_info_notes_mention_installed(client) -> bool:
    return any("自己从文件装的模块" in n for n in client.get("/api/tools").json()["mcp"]["notes"])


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


def test_every_listed_tool_keeps_the_wording_rules(client):
    """工具目录里每个工具（共用的和各模块报的）的题目、说明、参数说明，MCP 列出来的也一样，都过逐字检查（方案第 3 节）。"""
    listed = client.get("/api/tools").json()["tools"]
    assert len(listed) > len(tools.TOOLS)                           # 各模块报的也在里面
    for t in listed:
        _no_recommending(json.dumps({k: t[k] for k in ("name", "title", "description", "input_schema")},
                                    ensure_ascii=False))
    for t in rpc(client, "tools/list").json()["result"]["tools"]:
        _no_recommending(json.dumps(t, ensure_ascii=False))


def test_words():
    _no_recommending(mcp.INSTRUCTIONS)
    assert "策略是纪律，不是预测" in mcp.INSTRUCTIONS and "批准" in mcp.INSTRUCTIONS

    class Req:
        base_url = "http://localhost:8000/"
    _no_recommending(json.dumps(mcp_info(Req(), _settings_stub()), ensure_ascii=False))
    _no_recommending(json.dumps(catalog.labels(), ensure_ascii=False))


def _settings_stub():
    class S:
        app_password = ""
    return S()
