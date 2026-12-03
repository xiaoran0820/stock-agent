"""测试的断网保护（tests/conftest.py）：本机以外的连接和域名解析当场被拦，漏了替身的测试会失败；本机的照常。"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from stockagent.brain import wire
from stockagent.data import http

from . import conftest
from .conftest import NetworkBlocked

OUTSIDE = ("192.0.2.1", 443)          # 192.0.2.0/24 是写文档专用的网段，没有东西在那儿


@pytest.mark.parametrize("host", ["127.0.0.1", "127.8.9.1", "::1", "[::1]", "::ffff:127.0.0.1", "localhost", "LocalHost.",
                                  "kanpan.localhost", b"127.0.0.1"])
def test_this_machine_counts_as_local(host):
    assert conftest._is_local(host)


@pytest.mark.parametrize("host", ["qt.gtimg.cn", "8.8.8.8", "192.168.1.5", "0.0.0.0", "::", "2001:db8::1",
                                  "127.0.0.1.evil.example", "localhost.evil.example", "127.1", "", None])
def test_everything_else_counts_as_outside(host):
    assert not conftest._is_local(host)


def test_a_connection_to_the_outside_is_refused_on_the_spot(network_attempts):
    with socket.socket() as s:
        with pytest.raises(NetworkBlocked, match="192.0.2.1:443"):
            s.connect(OUTSIDE)
        with pytest.raises(NetworkBlocked):
            s.connect_ex(OUTSIDE)                       # 平时它不抛异常、只回错误码，这里也一样拦
    with pytest.raises(NetworkBlocked):
        socket.create_connection(OUTSIDE, timeout=0.2)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        with pytest.raises(NetworkBlocked):
            s.connect(("8.8.8.8", 53))                  # UDP 的 connect 也算
    assert network_attempts == ["192.0.2.1:443"] * 3 + ["8.8.8.8:53"]
    network_attempts.clear()                            # 这几次是故意的，核对完清掉，不算这个测试的账


def test_a_host_name_is_refused_before_it_is_looked_up(network_attempts, monkeypatch):
    looked_up = []
    monkeypatch.setitem(conftest._originals, "getaddrinfo", (True, lambda host, *rest: looked_up.append(host) or []))
    with pytest.raises(NetworkBlocked, match="qt.gtimg.cn"):
        socket.getaddrinfo("qt.gtimg.cn", 443)
    assert looked_up == [] and network_attempts == ["qt.gtimg.cn:443（域名解析）"]       # 查询没有发出去
    network_attempts.clear()
    socket.getaddrinfo("localhost", 80)
    socket.getaddrinfo("127.0.0.1", 80)
    socket.getaddrinfo("8.8.8.8", 53)                                                  # IP 写法不用查，真去连时再拦
    socket.getaddrinfo(None, 80, flags=socket.AI_PASSIVE)
    socket.getaddrinfo("not a host name..", 8000, flags=socket.AI_PASSIVE)             # 给监听用的解析不拦
    assert looked_up == ["localhost", "127.0.0.1", "8.8.8.8", None, "not a host name.."] and network_attempts == []


def test_local_connections_still_work(network_attempts):
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        port = server.getsockname()[1]
        with socket.create_connection(("127.0.0.1", port), timeout=5):
            pass
        with socket.create_connection(("localhost", port), timeout=5):
            pass
        with socket.socket() as s:
            assert s.connect_ex(("127.0.0.1", port)) == 0
    assert network_attempts == []


def test_a_request_without_a_stand_in_is_not_mistaken_for_a_network_failure(network_attempts):
    """行情接口漏了替身：不能变成"无法连接数据源"（DataError），那样会被上层当成取不到数据、降级处理后照样通过。"""
    with pytest.raises(NetworkBlocked):
        http.get("https://qt.gtimg.cn/q=sh600519", retries=0)
    with pytest.raises(NetworkBlocked):                                     # 模型服务那一路（httpx）同样
        wire._httpx.get("https://api.anthropic.com/v1/models", trust_env=False)
    assert len(network_attempts) == 2
    network_attempts.clear()


def test_a_proxy_on_this_machine_is_not_a_way_out(network_attempts, monkeypatch):
    """本机开着代理时，请求连的是 127.0.0.1，会被代理转出去。测试进程里不走代理，所以还是直接去连目标、被拦下。"""
    for name in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    with pytest.raises(NetworkBlocked):
        http.get("https://qt.gtimg.cn/q=sh600519", retries=0)
    with pytest.raises(NetworkBlocked):
        wire._httpx.get("https://api.anthropic.com/v1/models")              # httpx 默认也读环境变量里的代理
    assert [a.split(":")[0] for a in network_attempts] == ["qt.gtimg.cn", "api.anthropic.com"]
    network_attempts.clear()


def test_a_test_that_swallows_the_refusal_still_fails(tmp_path):
    """整条路走一遍：另起一个 pytest，带着这份 conftest 跑一个把异常吞掉的测试，它得失败，并说出要连的是哪儿。"""
    (tmp_path / "conftest.py").write_text((Path(__file__).parent / "conftest.py").read_text(encoding="utf-8"),
                                          encoding="utf-8")
    (tmp_path / "test_leak.py").write_text(
        "import socket\n\n\n"
        "def test_leak():\n"
        "    try:\n"
        "        socket.create_connection(('192.0.2.1', 443), timeout=0.2)\n"
        "    except Exception:\n"
        "        pass\n\n\n"
        "def test_clean():\n"
        "    assert socket.getaddrinfo('127.0.0.1', 80)\n", encoding="utf-8")
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}       # Windows 上输出里的中文不靠系统编码
    result = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(tmp_path)],
                            cwd=tmp_path, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
                            timeout=300)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "192.0.2.1:443" in result.stdout and "2 passed, 1 error" in result.stdout, result.stdout


def test_the_guard_is_only_installed_inside_pytest():
    """ios/fixtures.py 这类脚本也 import tests.conftest：光 import 不能把它们的网络也拦了。"""
    code = ("import socket; before = socket.getaddrinfo; import tests.conftest; "
            "assert socket.getaddrinfo is before and 'connect' not in vars(socket.socket); print('ok')")
    result = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).parent.parent, capture_output=True, text=True,
                            timeout=120)
    assert result.returncode == 0 and result.stdout.strip() == "ok", result.stdout + result.stderr
