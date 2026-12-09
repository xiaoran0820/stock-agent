"""运行环境：工作进程（server/runtime/worker.py、process.py、service.py）。

起的是真的子进程（和服务分开的 Python），所以这里测得到：超时、中途停、输出上限、崩了不连累服务、
报错给出用户代码里的行号、环境里的凭据不传过去、测试里的工作进程不能联网。
"""

from __future__ import annotations

import os
import sys
import threading
import time

import numpy as np
import pandas as pd
import pytest

from stockagent.server.runtime import process as process_mod
from stockagent.server.runtime.gate import OFF
from stockagent.server.runtime.service import RuntimeService


@pytest.fixture
def rt(tmp_path):
    service = RuntimeService(tmp_path / "data", no_network=True, spare=False)
    service.set_settings(enabled=True)
    yield service
    service.close()


# ------------------------------------------------------------ 一次性运行 ----
def test_values_go_in_and_come_back(rt):
    bars = pd.DataFrame({"close": [10.0, 11.0, 12.5, 12.0]},
                        index=pd.date_range("2026-12-01", periods=4, tz="Asia/Shanghai", name="date"))
    res = rt.run("import numpy as np\nma = bars.close.rolling(2).mean()\nresult = {'n': len(bars), 'arr': np.arange(3)}\n"
                 "print('算好了', n)", {"bars": bars, "n": 4}, returns=["result", "ma", "nope"])
    assert res.status == "ok" and res.ok
    assert res.stdout == "算好了 4\n" and res.stderr == ""
    assert res.values["result"]["n"] == 4 and res.values["result"]["arr"].tolist() == [0, 1, 2]
    ma = res.values["ma"]
    assert isinstance(ma, pd.Series) and str(ma.index.tz) == "Asia/Shanghai"
    assert ma.tolist()[1:] == [10.5, 11.75, 12.25] and np.isnan(ma.iloc[0])
    assert res.missing == ["nope"] and "nope" not in res.values


def test_each_run_starts_fresh(rt):
    assert rt.run("x = 1\nresult = 1").ok
    res = rt.run("result = x")
    assert res.status == "error" and res.error["ename"] == "NameError"


def test_errors_give_the_line_in_the_users_code_and_hide_library_frames(rt):
    res = rt.run("a = 1\n\nimport json\njson.loads('{坏')\n")
    assert res.status == "error" and res.error["ename"] == "JSONDecodeError"
    assert res.error["line"] == 4
    text = res.error["text"]
    assert 'File "<代码>", line 4' in text and "json.loads('{坏')" in text
    assert "层在 Python 标准库 里" in text and "decoder.py" not in text      # 库里的几层折成一行

    res = rt.run("def f(:\n    pass\n")
    assert res.status == "error" and res.error["ename"] == "SyntaxError" and res.error["line"] == 1

    res = rt.run("import sys\nsys.exit(3)")
    assert res.status == "error" and res.error["ename"] == "SystemExit"     # 用户代码退出不算崩溃


def test_timeout_interrupts_the_code(rt):
    started = time.monotonic()
    res = rt.run("import time\nprint('开始', flush=True)\ntime.sleep(60)", timeout=1)
    assert res.status == "timeout" and "已经中断" in res.error["text"]
    assert res.stdout == "开始\n"
    assert time.monotonic() - started < 6


def test_code_that_ignores_interrupts_is_killed(rt):
    code = "import signal\nsignal.signal(signal.SIGINT, signal.SIG_IGN)\nwhile True:\n    pass\n"
    started = time.monotonic()
    res = rt.run(code, timeout=0.5)
    assert res.status == "timeout" and "强制停止" in res.error["text"]
    assert time.monotonic() - started < 0.5 + process_mod.GRACE_SECONDS + 4


def test_a_crashing_worker_does_not_take_the_service_down(rt):
    res = rt.run("import os\nos._exit(7)")
    assert res.status == "crashed" and "退出码 7" in res.error["evalue"]
    # 被信号直接杀掉。不用真的段错误（faulthandler._sigsegv）：这台 Mac 的 Python 是 framework 版，可执行文件在
    # Python.app 里，段错误一次 macOS 就弹一次"Python 意外退出"、存一份崩溃报告——2026-12-08 一晚上弹了 11 次。
    # Windows 没有 SIGKILL，os.kill 配 SIGTERM 在那边是 TerminateProcess，一样是不打招呼就没了。
    res = rt.run("import os, signal\nos.kill(os.getpid(), getattr(signal, 'SIGKILL', signal.SIGTERM))")
    assert res.status == "crashed"
    assert rt.run("result = 1 + 1").values == {"result": 2}                # 服务照常


def test_output_is_capped(rt):
    res = rt.run("print('x' * 1_500_000)\nprint('末尾')")
    assert res.ok and res.truncated
    assert len(res.stdout) <= process_mod.TEXT_LIMIT + 200
    assert res.stdout.startswith("xxx") and "没有保留" in res.stdout and "末尾" not in res.stdout


def test_input_is_not_available_in_one_shot_runs(rt):
    res = rt.run("name = input('名字？')")
    assert res.status == "error" and "不能用 input()" in res.error["evalue"]


def test_unicode_survives_both_ways(rt):
    res = rt.run("print(s * 2)\nresult = s[::-1]", {"s": "贵州茅台🙂"})
    assert res.stdout == "贵州茅台🙂贵州茅台🙂\n" and res.values["result"] == "🙂台茅州贵"


def test_big_arrays_cross_without_becoming_lists(rt):
    big = np.random.default_rng(0).normal(size=2_000_000)
    res = rt.run("result = x * 2", {"x": big}, timeout=60)
    assert res.ok and res.values["result"].dtype == np.float64
    np.testing.assert_array_equal(res.values["result"], big * 2)


def test_inputs_that_cannot_cross_are_refused_before_running(rt):
    with pytest.raises(rt.Problem, match="传不过去"):
        rt.run("result = 1", {"lock": threading.Lock()})
    with pytest.raises(rt.Problem, match="变量名"):
        rt.run("result = 1", {"not a name": 1})
    with pytest.raises(rt.Problem, match="代码太长"):
        rt.run("#" * 300_000)


def test_unrepresentable_results_come_back_as_a_description(rt):
    res = rt.run("import threading\nresult = threading.Lock()")
    assert res.ok and "lock" in res.values["result"].text.lower()


def test_runs_in_parallel(rt):
    results = [None] * 3

    def go(i):
        results[i] = rt.run("import time\ntime.sleep(0.5)\nresult = i * 10", {"i": i})

    threads = [threading.Thread(target=go, args=(i,)) for i in range(3)]
    started = time.monotonic()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert [r.values["result"] for r in results] == [0, 10, 20]
    assert time.monotonic() - started < 5


# ------------------------------------------------------------ 环境和网络 ----
def test_credentials_in_the_environment_are_not_passed_on(rt, monkeypatch):
    fake = "fake-value-for-test"
    names = ["ANTHROPIC_API_KEY", "OPENAI_API_KEY", "MY_SERVICE_TOKEN", "AWS_SECRET_ACCESS_KEY", "GITHUB_PASSWORD",
             "STOCKAGENT_PASSWORD", "SOME_CREDENTIALS_FILE", "DB_AUTH"]
    for name in names:
        monkeypatch.setenv(name, fake)
    monkeypatch.setenv("KANPAN_TEST_VISIBLE", "yes")
    res = rt.run("import os\nresult = {k: v for k, v in os.environ.items() if v == fake or k == 'KANPAN_TEST_VISIBLE'}\n"
                 "data_dir = os.environ.get('STOCKAGENT_DATA_DIR')", {"fake": fake}, returns=["result", "data_dir"])
    assert res.values["result"] == {"KANPAN_TEST_VISIBLE": "yes"}
    assert res.values["data_dir"] == str(rt.data_dir)


def test_project_dotenv_is_not_read_into_the_worker(rt):
    res = rt.run("import stockagent.config as c\nresult = c._load_dotenv()")
    assert res.ok and res.values["result"] == {}


def test_workers_started_by_tests_cannot_reach_the_network(rt):
    res = rt.run("import socket\nsocket.create_connection(('192.0.2.1', 9), timeout=2)")
    assert res.status == "error" and "不许联网" in res.error["evalue"]
    res = rt.run("import socket\nsocket.getaddrinfo('example.com', 443)")
    assert res.status == "error" and "不许联网" in res.error["evalue"]


def test_the_working_directory_is_the_files_folder_and_importable(rt):
    (rt.files_dir).mkdir(parents=True, exist_ok=True)
    (rt.files_dir / "mytools.py").write_text("def double(x):\n    return x * 2\n", encoding="utf-8")
    res = rt.run("import os, mytools\nresult = (os.getcwd(), mytools.double(21))")
    assert res.ok
    assert os.path.samefile(res.values["result"][0], rt.files_dir) and res.values["result"][1] == 42


# ------------------------------------------------------------ 开关、启动方式 ----
def test_nothing_runs_while_the_switch_is_off(tmp_path):
    service = RuntimeService(tmp_path / "data", no_network=True, spare=False)
    try:
        assert service.enabled is False and service.why_not() == OFF
        with pytest.raises(service.Problem, match="没有打开"):
            service.run("result = 1")
        with pytest.raises(service.Problem, match="没有打开"):
            service.session()
    finally:
        service.close()


def test_turning_the_switch_off_stops_running_code(rt):
    box = {}
    t = threading.Thread(target=lambda: box.setdefault("res", rt.run("import time\ntime.sleep(60)", timeout=120)))
    t.start()
    deadline = time.monotonic() + 10
    while not rt.status()["running"] and time.monotonic() < deadline:
        time.sleep(0.05)
    rt.set_settings(enabled=False)
    t.join(10)
    assert box["res"].status == "interrupted" and "关掉了" in box["res"].error["text"]


def test_a_packaged_app_without_the_worker_entry_says_so(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    fake_main = type(sys)("__main__")
    monkeypatch.setitem(sys.modules, "__main__", fake_main)
    command, why = process_mod.launch_command()
    assert command is None and "安装包" in why
    fake_main.RUNTIME_WORKER_FLAG = process_mod.WORKER_FLAG                # packaging/desktop/launch.py 认这个参数以后
    command, why = process_mod.launch_command()
    assert command == [sys.executable, process_mod.WORKER_FLAG] and why is None


def test_the_desktop_entry_knows_the_worker_flag():
    from pathlib import Path

    launch = (Path(__file__).resolve().parents[1] / "packaging" / "desktop" / "launch.py").read_text(encoding="utf-8")
    assert f'RUNTIME_WORKER_FLAG = "{process_mod.WORKER_FLAG}"' in launch
    assert "stockagent.server.runtime.worker" in launch


def test_a_spare_worker_is_kept_warm_and_used(tmp_path):
    service = RuntimeService(tmp_path / "data", no_network=True, spare=True)
    service.set_settings(enabled=True)
    try:
        first = service.run("import os\nresult = os.getpid()")
        deadline = time.monotonic() + 30
        while service._spare is None and time.monotonic() < deadline:
            time.sleep(0.05)
        spare = service._spare
        assert spare is not None and spare.alive
        second = service.run("import os, sys\nresult = (os.getpid(), 'pandas' in sys.modules)")
        # 拿工作进程自己报的进程号比：Windows 的虚拟环境里 python.exe 是个转发程序，我们启动的那个进程（spare.pid）
        # 和真正跑代码的进程不是同一个号（2026-12-09 GitHub 的 Windows 机器上：600 和 5568）
        mine = spare.hello["pid"]
        assert second.values["result"] == (mine, True) and first.values["result"] != mine
    finally:
        service.close()
    assert not spare.alive


# ------------------------------------------------------------------ 会话 ----
def test_session_keeps_variables_and_shows_results_like_jupyter(rt):
    shown = []
    with rt.session(label="测试") as s:
        s.set("bars", pd.DataFrame({"close": [1.0, 2.0, 3.0]}))
        res = s.execute("ma = bars.close.rolling(2).mean()\nprint('ok')\nlen(bars)", on_output=shown.append)
        assert res.ok and res.execution_count == 1
        assert [o["output_type"] for o in res.outputs] == ["stream", "execute_result"]
        assert res.outputs[1]["data"]["text/plain"] == "3"
        assert [o["output_type"] for o in shown] == ["stream", "execute_result"]
        assert s.get("ma").tolist()[1:] == [1.5, 2.5]
        names = {v["name"]: v for v in s.variables()}
        assert set(names) == {"bars", "ma"} and names["bars"]["type"] == "DataFrame" and names["bars"]["shape"] == "3 × 1"
        with pytest.raises(KeyError):
            s.get("nothing")
        res = s.execute("display(bars)\nchart(bars, title='收盘')")
        table = res.outputs[0]["data"]["application/vnd.kanpan.table+json"]
        assert table["shape"] == [3, 1] and table["rows"] == [[1.0], [2.0], [3.0]]
        spec = res.outputs[1]["data"]["application/vnd.kanpan.chart+json"]
        assert spec["title"] == "收盘" and spec["series"][0]["values"] == [1.0, 2.0, 3.0]
        res = s.execute("1/0")
        assert res.status == "error" and res.outputs[-1]["output_type"] == "error" and res.error["line"] == 1
        assert 'File "<单元格 [3]>", line 1' in res.error["text"]
    with pytest.raises(rt.Problem, match="会话已经关了"):
        s.execute("1")


def test_interrupt_keeps_variables_and_restart_clears_them(rt):
    with rt.session() as s:
        s.execute("keep = 42")
        threading.Timer(0.5, s.interrupt).start()
        started = time.monotonic()
        res = s.execute("import time\ntime.sleep(60)")
        assert res.status == "interrupted" and time.monotonic() - started < 10
        assert s.get("keep") == 42
        s.restart()
        with pytest.raises(KeyError):
            s.get("keep")


def test_restart_while_running_stops_the_running_code(rt):
    with rt.session() as s:
        box = {}
        t = threading.Thread(target=lambda: box.setdefault("res", s.execute(
            "import signal, time\nsignal.signal(signal.SIGINT, signal.SIG_IGN)\nwhile True:\n    time.sleep(0.01)")))
        t.start()
        deadline = time.monotonic() + 10
        while s.state != "busy" and time.monotonic() < deadline:
            time.sleep(0.02)
        time.sleep(0.3)
        s.interrupt()                                           # 不理中断：会话不自动杀，要重启
        time.sleep(0.5)
        assert t.is_alive()
        s.restart()
        t.join(10)
        assert box["res"].status == "interrupted" and "重启" in box["res"].error["text"]
        assert s.execute("1 + 1").outputs[0]["data"]["text/plain"] == "2"


def test_a_crashed_session_starts_over_on_next_use(rt):
    with rt.session() as s:
        s.execute("x = 1")
        res = s.execute("import os\nos._exit(9)")
        assert res.status == "crashed" and "退出码 9" in res.error["text"] and s.state == "dead"
        res = s.execute("y = 2\ny")
        assert res.ok and res.execution_count == 1
        with pytest.raises(KeyError):
            s.get("x")


def test_input_in_a_session_asks_the_caller(rt):
    with rt.session() as s:
        def answer(head):
            if head.get("type") == "input_request":
                s.proc.send({"type": "input_reply", "id": head["id"], "value": "茅台"})

        res = s.execute("name = input('哪只？')\nname", allow_input=True, on_event=answer)
        assert res.ok and res.outputs[-1]["data"]["text/plain"] == "'茅台'"
        assert "哪只？茅台" in res.stdout


def test_q_that_failed_to_load_says_why_when_used(monkeypatch):
    """q 载不进来时命名空间里放一个替身：一用就说清为什么，而不是 NameError。"""
    import importlib

    from stockagent.server.runtime import worker as wk

    def missing(name):
        raise ModuleNotFoundError(f"No module named {name!r}", name=name)

    monkeypatch.setattr(importlib, "import_module", missing)
    fake = type("W", (), {})()
    fake.ns, fake.q_problem = {}, None
    wk._preload_q(fake)
    assert "还没写好" in fake.q_problem
    q = fake.ns["q"]
    with pytest.raises(RuntimeError, match="还没写好"):
        q.load("600519")
    assert "不能用" in repr(q)
    with pytest.raises(AttributeError):
        q.__array__                                              # numpy 之类探测特殊属性时照常说没有
