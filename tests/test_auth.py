"""访问控制（server/auth.py）的回归测试：没设口令时只认真正的本机地址；改了口令，以前登录的设备要重新登录。

其余登录、口令、请求头的用例在 test_server.py。
"""

import pytest
from fastapi.testclient import TestClient

from stockagent.config import Settings
from stockagent.server.app import create_app

CSRF = {"X-Requested-With": "stockagent"}


@pytest.fixture
def make(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path / "no-anthropic-profile"))
    made = []

    def build(password: str = "", address: str = "http://localhost:8000", client_host: str = "127.0.0.1"):
        settings = Settings(host="0.0.0.0" if password else "127.0.0.1", port=8000, app_password=password,
                            data_dir=tmp_path / "data", agent_id="", environment_id="",
                            session_budget_usd=2.0, workspace="default", fake_brain=True)
        client = TestClient(create_app(settings), base_url=address, client=(client_host, 50000))
        made.append(client)
        return client

    yield build
    for c in made:
        c.close()


@pytest.mark.parametrize("address", [
    "http://evil.example:8000",
    # DNS 重绑定用的是攻击者自己的域名，名字开头写成 127. 也一样是外部域名（nip.io 这类服务谁都能用）
    "http://127.0.0.1.evil.example:8000",
    "http://127.0.0.1.nip.io:8000",
    "http://127.evil.example:8000",
])
def test_outside_names_that_look_local_are_refused(make, address):
    client = make(address=address)
    resp = client.get("/api/conversations")
    assert resp.status_code == 403 and "本机地址" in resp.json()["error"]
    assert client.get("/api/status").json()["authenticated"] is False


@pytest.mark.parametrize("address", [
    "http://localhost:8000", "http://127.0.0.1:8000", "http://127.0.0.2:8000", "http://[::1]:8000",
    "http://kanpan.localhost:8000",
])
def test_real_local_addresses_still_work(make, address):
    client = make(address=address)
    assert client.get("/api/conversations").status_code == 200
    assert client.get("/api/status").json()["authenticated"] is True


def test_changing_the_password_signs_out_old_sessions(make):
    first = make(password="old-pass-1", client_host="192.168.1.23")
    assert first.post("/api/login", json={"password": "old-pass-1"}, headers=CSRF).status_code == 200
    cookie = first.cookies.get("sa_session")
    assert cookie and first.get("/api/conversations").status_code == 200

    restarted = make(password="old-pass-1", client_host="192.168.1.23")      # 口令没变，重启服务后照常可用
    restarted.cookies.set("sa_session", cookie)
    assert restarted.get("/api/conversations").status_code == 200

    changed = make(password="new-pass-2", client_host="192.168.1.23")        # 口令泄露了，换一个再启动
    changed.cookies.set("sa_session", cookie)
    assert changed.get("/api/conversations").status_code == 401
    assert changed.get("/api/status").json()["authenticated"] is False
