"""连 Baostock 的那一层（stockagent/data/bs_client.py + bs_worker.py）。工作进程 import 到的是
tests/fake_baostock.py 放的替身，不连真的服务器。"""

from __future__ import annotations

import importlib.util
import sys
import time

import pytest

from stockagent.data import bs_client
from stockagent.data.bs_client import BaostockError, Session, Usage
from tests.fake_baostock import codes, install


def scenario(**extra) -> dict:
    a = codes(0, 50)
    return {"timeline": {"sz50": [["2006-01-02", a], ["2006-07-03", a[5:] + codes(100, 5)]]}, **extra}


def test_members_come_back_through_the_worker(tmp_path):
    path = install(tmp_path, scenario())
    with Session(python_path=[path], pause=0) as s:
        assert s.client_version == "fake"
        update, rows = s.members("sz50", "2006-01-05")           # 周四：给的是那一周周一的名单
        assert update == "2006-01-02" and len(rows) == 50
        assert rows[0] == ("600000.SH", "名字0000")              # 代码换成这边的写法
        update, rows = s.members("sz50", "2006-07-04")
        assert update == "2006-07-03" and ("600100.SH", "名字0100") in rows and "600000.SH" not in dict(rows)
        assert s.members("sz50", "2005-06-01") == (None, [])     # 还没有数据的日子
        assert s.members("hs300", "2010-01-04") == (None, [])
        assert s.requests == 4
        proc = s.proc
    assert proc.poll() == 0                                      # 用完登出、正常退出
    with pytest.raises(BaostockError, match="没有这个指数"):
        with Session(python_path=[path], pause=0) as s:
            s.members("kc50")


def test_a_blacklisted_ip_is_reported_and_not_retried(tmp_path):
    path = install(tmp_path, scenario(login="10001011", login_msg="黑名单用户，请与管理员联系"))
    with pytest.raises(BaostockError, match="黑名单") as err:
        with Session(python_path=[path]):
            pass
    assert err.value.code == bs_client.BLACKLISTED and "不会换地址再试" in str(err.value)
    ok = install(tmp_path / "ok", scenario())
    with Session(python_path=[ok], pause=0) as s:                # 锁放掉了：别的任务还能用
        assert s.members("sz50", "2006-01-02")[0] == "2006-01-02"


def test_an_error_from_the_server_is_quoted(tmp_path):
    path = install(tmp_path, scenario(error_on="2006-02-06"))
    with Session(python_path=[path], pause=0) as s:
        with pytest.raises(BaostockError, match="日期格式不正确") as err:
            s.members("sz50", "2006-02-06")
        assert err.value.code == "10004010"
        assert len(s.members("sz50", "2006-02-13")[1]) == 50     # 一次出错不影响接着问


def test_a_stuck_worker_is_killed(tmp_path):
    path = install(tmp_path, scenario(hang_on="2006-02-06"))
    t0 = time.monotonic()
    with pytest.raises(BaostockError, match="没有回话") as err:
        with Session(python_path=[path], pause=0, timeout=1.5) as s:
            proc = s.proc
            s.members("sz50", "2006-02-06")
    assert err.value.code == "timeout" and time.monotonic() - t0 < 20
    assert proc.poll() is not None                               # 工作进程没留着


def test_a_worker_that_dies_is_reported(tmp_path):
    path = install(tmp_path, scenario(exit_on="2006-02-06"))
    with pytest.raises(BaostockError, match="退出了") as err:
        with Session(python_path=[path], pause=0) as s:
            s.members("sz50", "2006-02-06")
    assert err.value.code == "worker_exit"


def test_only_one_connection_at_a_time(tmp_path):
    path = install(tmp_path, scenario())
    with Session(python_path=[path], pause=0):
        with pytest.raises(BaostockError, match="同时开两个连接") as err:
            with Session(python_path=[path], pause=0):
                pass
        assert err.value.code == "busy"
    with Session(python_path=[path], pause=0) as s:              # 前一个关了就能开
        assert s.proc is not None


def test_requests_are_spaced(tmp_path):
    path = install(tmp_path, scenario())
    with Session(python_path=[path], pause=0.3) as s:
        s.members("sz50", "2006-01-02")
        t0 = time.monotonic()
        s.members("sz50", "2006-01-09")
        assert time.monotonic() - t0 >= 0.28


def test_the_daily_cap_stops_before_the_server_does(tmp_path):
    path = install(tmp_path / "pkg", scenario())
    file = tmp_path / "usage" / "baostock_usage.json"
    usage = Usage(file, cap=3)
    with Session(usage, python_path=[path], pause=0) as s:       # 登录算 1 次
        s.members("sz50", "2006-01-02")
        s.members("sz50", "2006-01-09")
        with pytest.raises(BaostockError, match="自己定的上限") as err:
            s.members("sz50", "2006-01-16")
        assert err.value.code == "daily_cap" and s.requests == 2  # 第三次没有发出去
    assert Usage(file, cap=3).count == 3                         # 记在文件里，重启接着数
    with pytest.raises(BaostockError, match="自己定的上限"):
        with Session(Usage(file, cap=3), python_path=[path]):    # 到了上限连登录都不发
            pass


def test_the_worker_does_not_inherit_credentials(tmp_path, monkeypatch):
    seen = tmp_path / "env.txt"
    path = install(tmp_path / "pkg", scenario(env_to=str(seen)))
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "not-a-real-token")
    monkeypatch.setenv("SOME_API_KEY", "x")
    with Session(python_path=[path], pause=0):
        pass
    names = seen.read_text(encoding="utf-8").split()
    assert "PYTHONPATH" in names
    assert not [n for n in names if "ANTHROPIC" in n or "KEY" in n or "TOKEN" in n]


def test_tests_cannot_reach_the_real_server():
    with pytest.raises(BaostockError, match="测试里不连真的") as err:
        with Session():
            pass
    assert err.value.code == "test_guard"


def test_available_says_how_to_install(monkeypatch):
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    ok, why = bs_client.available()
    assert not ok and "pip install baostock" in why
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    ok, why = bs_client.available()
    assert not ok and "安装包" in why


def test_codes_are_rewritten():
    assert bs_client.canonical("sh.600000") == "600000.SH"
    assert bs_client.canonical("SZ.000001") == "000001.SZ"
    assert bs_client.canonical("bj.430047") == "430047.BJ"
    assert bs_client.canonical("hk.00700") is None and bs_client.canonical("600000") is None
