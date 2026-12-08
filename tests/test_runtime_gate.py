"""运行环境的安全开关（server/runtime/gate.py）装在真实的应用上。

跑代码的接口：开关默认关；只认本机（别的设备要在本机上打开「允许别的设备使用」）；写操作要带 Origin 且是这个页面
自己的地址；还要带页面加载时取的口令。别的网页、缺口令、别的设备，一律 403，并说明原因。
"""

from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient

from stockagent.config import Settings
from stockagent.server.app import create_app
from stockagent.server.runtime import gate as gate_mod
from stockagent.server.runtime.gate import TOKEN_HEADER, Gate, _origin_matches

CSRF = {"X-Requested-With": "stockagent"}
LOCAL = "http://localhost:8000"


@pytest.fixture
def make(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path / "no-anthropic-profile"))
    made = []

    def build(password: str = "", address: str = LOCAL, client_host: str = "127.0.0.1"):
        settings = Settings(host="0.0.0.0" if password else "127.0.0.1", port=8000, app_password=password,
                            data_dir=tmp_path / "data", agent_id="", environment_id="",
                            session_budget_usd=2.0, workspace="default", fake_brain=True)
        client = TestClient(create_app(settings), base_url=address, client=(client_host, 50000), headers=CSRF)
        client.__enter__()
        made.append(client)
        client.origin = {"Origin": address}
        return client

    yield build
    for c in made:
        c.__exit__(None, None, None)


def token(client) -> str:
    resp = client.get("/api/runtime/token")
    assert resp.status_code == 200, resp.text
    assert resp.json()["header"] == TOKEN_HEADER and resp.headers["cache-control"] == "no-store"
    return resp.json()["token"]


def full(client, tok: str) -> dict:
    return {**client.origin, TOKEN_HEADER: tok}


def switch_on(client) -> str:
    tok = token(client)
    resp = client.post("/api/runtime/settings", json={"enabled": True}, headers=full(client, tok))
    assert resp.status_code == 200 and resp.json()["enabled"] is True
    return tok


def test_off_by_default_and_the_page_is_told_why(make):
    client = make()
    st = client.get("/api/runtime/status").json()
    assert st["enabled"] is False and st["available"] is False and "没有打开" in st["why"]
    assert "没有沙箱" in st["warning"] and st["local"] is True
    assert "runtime" in client.get("/api/status").json()["features"]
    tok = token(client)
    resp = client.post("/api/runtime/run", json={"code": "result = 1"}, headers=full(client, tok))
    assert resp.status_code == 403 and resp.json()["code"] == "off" and "没有打开" in resp.json()["error"]


def test_switching_on_with_everything_right_runs_code(make):
    client = make()
    tok = switch_on(client)
    resp = client.post("/api/runtime/run", json={"code": "print('你好')\nresult = sum(range(10))"},
                       headers=full(client, tok))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "ok" and body["values"] == {"result": 45} and body["stdout"] == "你好\n"
    saved = json.loads((client.app.state.runtime.root / "settings.json").read_text(encoding="utf-8"))
    assert saved == {"enabled": True, "allow_remote": False}


def test_code_errors_come_back_as_results_not_http_errors(make):
    client = make()
    tok = switch_on(client)
    resp = client.post("/api/runtime/run", json={"code": "x = 1\ny = x +\n"}, headers=full(client, tok))
    assert resp.status_code == 200 and resp.json()["status"] == "error" and resp.json()["error"]["line"] == 2
    resp = client.post("/api/runtime/run", json={"code": "import time\ntime.sleep(30)", "timeout": 0.5},
                       headers=full(client, tok))
    assert resp.status_code == 200 and resp.json()["status"] == "timeout"


@pytest.mark.parametrize("headers, code", [
    ({}, "origin"),                                                         # 写操作没带 Origin
    ({"Origin": "http://evil.example"}, "origin"),                          # 别的网页
    ({"Origin": "http://localhost:8001"}, "origin"),                        # 本机别的端口也是别的网页
    ({"Origin": "null"}, "origin"),                                         # 沙箱 iframe、本地文件
    ({"Origin": LOCAL, "Sec-Fetch-Site": "cross-site"}, "origin"),
    ({"Origin": LOCAL}, "token"),                                           # 没带口令
    ({"Origin": LOCAL, TOKEN_HEADER: "made-up"}, "token"),                  # 编的口令
])
def test_requests_that_are_not_from_the_app_page_are_refused(make, headers, code):
    client = make()
    switch_on(client)
    resp = client.post("/api/runtime/run", json={"code": "result = 1"}, headers=headers)
    assert resp.status_code == 403 and resp.json()["code"] == code


def test_other_web_pages_cannot_fetch_a_token(make):
    client = make()
    assert client.get("/api/runtime/token", headers={"Sec-Fetch-Site": "cross-site"}).json()["code"] == "origin"
    assert client.get("/api/runtime/token", headers={"Origin": "http://evil.example"}).json()["code"] == "origin"
    assert client.get("/api/runtime/token", headers={"Sec-Fetch-Site": "same-origin", **client.origin}).status_code == 200


def test_the_switch_itself_needs_origin_and_token(make):
    client = make()
    assert client.post("/api/runtime/settings", json={"enabled": True}).json()["code"] == "origin"
    assert client.post("/api/runtime/settings", json={"enabled": True}, headers=client.origin).json()["code"] == "token"
    assert client.get("/api/runtime/status").json()["enabled"] is False


def test_tokens_die_with_the_server(make):
    first = make()
    tok = switch_on(first)
    again = make()                                                          # 重启（同一个数据目录）
    resp = again.post("/api/runtime/run", json={"code": "result = 1"}, headers=full(again, tok))
    assert resp.status_code == 403 and resp.json()["code"] == "token"
    assert again.get("/api/runtime/status").json()["enabled"] is True        # 开关留着


def test_other_devices_are_refused_until_allowed_on_this_computer(make):
    local = make(password="pw-123456")
    assert local.post("/api/login", json={"password": "pw-123456"}).status_code == 200     # 设了口令本机也要登录
    tok = switch_on(local)
    remote = make(password="pw-123456", address="http://192.168.1.2:8000", client_host="192.168.1.23")
    assert remote.post("/api/login", json={"password": "pw-123456"}).status_code == 200
    resp = remote.get("/api/runtime/token")
    assert resp.status_code == 403 and resp.json()["code"] == "remote" and "允许别的设备使用" in resp.json()["error"]
    resp = remote.post("/api/runtime/run", json={"code": "result = 1"}, headers={**remote.origin, TOKEN_HEADER: tok})
    assert resp.status_code == 403 and resp.json()["code"] == "remote"
    assert remote.get("/api/runtime/status").json()["local"] is False       # 状态谁登录了都能看

    # 别的设备不能自己打开"允许"
    resp = remote.post("/api/runtime/settings", json={"allow_remote": True}, headers={**remote.origin, TOKEN_HEADER: tok})
    assert resp.status_code == 403 and "这台电脑上" in resp.json()["error"]

    # 在本机上打开以后（同一个数据目录；新起的服务读到这个设置）
    resp = local.post("/api/runtime/settings", json={"allow_remote": True}, headers=full(local, token(local)))
    assert resp.json()["allow_remote"] is True
    remote = make(password="pw-123456", address="http://192.168.1.2:8000", client_host="192.168.1.23")
    assert remote.post("/api/login", json={"password": "pw-123456"}).status_code == 200
    rtok = token(remote)
    resp = remote.post("/api/runtime/run", json={"code": "result = 6 * 7"}, headers=full(remote, rtok))
    assert resp.status_code == 200 and resp.json()["values"] == {"result": 42}
    resp = remote.post("/api/runtime/settings", json={"enabled": False}, headers=full(remote, rtok))
    assert resp.status_code == 403                                          # 开关仍然只能在本机上改


def test_not_logged_in_devices_never_reach_the_gate(make):
    make(password="pw-123456")
    remote = make(password="pw-123456", address="http://192.168.1.2:8000", client_host="192.168.1.23")
    assert remote.get("/api/runtime/token").status_code == 401


def test_the_assistant_tool_reports_the_switch(make):
    client = make()
    tool = next(t for t in client.app.state.modules.tools() if t["name"] == "runtime_run_python")
    assert set(tool["effects"]) == {"code", "write", "delete", "external"}
    assert "没有打开" in tool["handler"]({"code": "result = 1"})["error"]
    switch_on(client)
    out = tool["handler"]({"code": "print('x' * 9000)\nresult = 2"})
    assert out["values"] == {"result": 2} and "没有给出" in out["stdout"] and len(out["stdout"]) < 4100


# ------------------------------------------------------------ Gate 本身 ----
@pytest.mark.parametrize("origin, host, ok", [
    ("http://localhost:8000", "localhost:8000", True),
    ("http://LOCALHOST:8000", "localhost:8000", True),
    ("https://kanpan.example", "kanpan.example:443", True),                 # 反向代理：一边写了默认端口
    ("http://127.0.0.1", "127.0.0.1:80", True),
    ("http://localhost:8001", "localhost:8000", False),
    ("http://localhost:8000/page", "localhost:8000", False),
    ("null", "localhost:8000", False),
    ("file://", "localhost:8000", False),
    ("http://evil.example", "localhost:8000", False),
    ("", "localhost:8000", False),
])
def test_origin_matching(origin, host, ok):
    assert _origin_matches(origin, host) is ok


def test_tokens_expire_and_old_ones_are_dropped(tmp_path, monkeypatch):
    gate = Gate(tmp_path)
    now = [1_000_000.0]
    monkeypatch.setattr(gate_mod.time, "time", lambda: now[0])
    first = gate.issue_token()
    assert gate.token_ok(first) and not gate.token_ok("") and not gate.token_ok(None)
    now[0] += gate_mod.TOKEN_SECONDS + 1
    assert not gate.token_ok(first)
    tokens = [gate.issue_token() for _ in range(gate_mod.MAX_TOKENS + 5)]
    assert not gate.token_ok(tokens[0]) and gate.token_ok(tokens[-1])


def test_a_broken_settings_file_means_off(tmp_path):
    (tmp_path / "settings.json").write_text("{坏的", encoding="utf-8")
    assert Gate(tmp_path).enabled is False
    (tmp_path / "settings.json").write_text('{"enabled": "yes"}', encoding="utf-8")
    assert Gate(tmp_path).enabled is False                                  # 只认 true
    (tmp_path / "settings.json").write_text('{"enabled": true}', encoding="utf-8")
    assert Gate(tmp_path).enabled is True


def test_turning_off_stops_sessions(tmp_path):
    from stockagent.server.runtime.service import RuntimeService

    service = RuntimeService(tmp_path, no_network=True, spare=False)
    try:
        service.set_settings(enabled=True)
        s = service.session()
        s.execute("x = 1")
        proc = s.proc
        assert proc.alive
        service.set_settings(enabled=False)
        deadline = time.monotonic() + 5
        while proc.alive and time.monotonic() < deadline:
            time.sleep(0.02)
        assert not proc.alive and s.state == "none"
        with pytest.raises(service.Problem, match="没有打开"):
            s.execute("x")
    finally:
        service.close()
