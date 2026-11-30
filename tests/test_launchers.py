"""启动：Windows 的 run.bat 只负责找到 Python，其余交给 scripts/bootstrap.py（在这里能测到）；
python -m stockagent 的 --open、端口检查和 Windows 控制台的处理。

run.bat 本身没法在这里运行，只检查它不会被 cmd.exe 读坏（纯 ASCII、CRLF 换行）、引用的文件都在。
"""

from __future__ import annotations

import errno
import importlib.util
import json
import shutil
import socket
import subprocess
import sys

import pytest

import stockagent.__main__ as entry
from stockagent.config import BASE_DIR, Settings

BOOTSTRAP = BASE_DIR / "scripts" / "bootstrap.py"


def load_bootstrap():
    spec = importlib.util.spec_from_file_location("bootstrap", BOOTSTRAP)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


boot = load_bootstrap()


# ------------------------------------------------------------------ run.bat ----
def test_run_bat_stays_ascii_with_crlf_line_endings():
    raw = (BASE_DIR / "run.bat").read_bytes()
    raw.decode("ascii")                       # 中文提示在 bootstrap.py 和 no-python.txt 里，不放进批处理文件
    assert raw.count(b"\n") > 10 and raw.count(b"\n") == raw.count(b"\r\n")


def test_run_bat_points_at_files_that_exist():
    text = (BASE_DIR / "run.bat").read_text(encoding="ascii")
    for ref in ("scripts\\bootstrap.py", "scripts\\no-python.txt"):
        assert ref in text
        assert (BASE_DIR / ref.replace("\\", "/")).is_file()
    note = (BASE_DIR / "scripts" / "no-python.txt").read_text(encoding="utf-8")
    assert "python.org" in note and "3.10" in note


def test_bootstrap_source_parses_on_old_pythons():
    """版本太旧时也要能把"请装新版本"说出来，所以 bootstrap.py 不能用新语法写。"""
    import ast
    ast.parse(BOOTSTRAP.read_text(encoding="utf-8"), feature_version=(3, 6))


# -------------------------------------------------------------- bootstrap ----
def test_bootstrap_modes_and_arguments():
    assert boot.parse([]) == ("run", [])
    assert boot.parse(["--open"]) == ("run", ["--open"])
    assert boot.parse(["test", "-k", "engine"]) == ("test", ["-k", "engine"])


def test_bootstrap_finds_the_venv_python_on_each_system(tmp_path):
    assert boot.venv_python(tmp_path, windows=True).relative_to(tmp_path).parts == (".venv", "Scripts", "python.exe")
    assert boot.venv_python(tmp_path, windows=False).relative_to(tmp_path).parts == (".venv", "bin", "python")


def test_bootstrap_refuses_old_pythons_with_a_readable_message():
    with pytest.raises(boot.Failure, match=r"3\.10 或更新的版本，当前用的是 3\.9\.18"):
        boot.check_python((3, 9, 18))
    boot.check_python()                                                 # 跑测试的这个 Python 当然够新


def make_project(tmp_path):
    """一个最小的"项目"：依赖只有 pip（新建的虚拟环境里本来就有，不用联网），stockagent 只记下收到的参数。"""
    root = tmp_path / "proj"
    (root / "scripts").mkdir(parents=True)
    (root / "stockagent").mkdir()
    shutil.copy(BOOTSTRAP, root / "scripts" / "bootstrap.py")
    (root / "stockagent" / "__init__.py").write_text("", encoding="utf-8")
    (root / "stockagent" / "__main__.py").write_text(
        "import json, os, sys\n"
        "open('ran.json', 'w').write(json.dumps({'argv': sys.argv[1:], 'prefix': sys.prefix, 'cwd': os.getcwd()}))\n"
        "raise SystemExit(7)\n", encoding="utf-8")
    (root / "requirements.txt").write_text("pip\n", encoding="utf-8")
    (root / "requirements-dev.txt").write_text("-r requirements.txt\n", encoding="utf-8")
    return root


def run_bootstrap(root, *args, cwd):
    return subprocess.run([sys.executable, str(root / "scripts" / "bootstrap.py"), *args], cwd=cwd,
                          capture_output=True, text=True, encoding="utf-8", timeout=300)


def test_bootstrap_builds_the_venv_installs_once_and_runs_the_app(tmp_path):
    root = make_project(tmp_path)
    first = run_bootstrap(root, "--open", "x", cwd=tmp_path)           # 从别的目录启动也要在项目目录里运行
    assert first.returncode == 7, first.stdout + first.stderr          # 退出码原样带回来（run.bat 靠它决定要不要暂停）
    assert "创建虚拟环境" in first.stdout and "安装依赖" in first.stdout
    ran = json.loads((root / "ran.json").read_text(encoding="utf-8"))
    assert ran["argv"] == ["--open", "x"]
    assert (root / ".venv").samefile(ran["prefix"]) and root.samefile(ran["cwd"])

    again = run_bootstrap(root, cwd=tmp_path)
    assert again.returncode == 7 and "创建虚拟环境" not in again.stdout and "安装依赖" not in again.stdout

    (root / "requirements.txt").write_text("pip  # 依赖清单变了\n", encoding="utf-8")
    changed = run_bootstrap(root, cwd=tmp_path)
    assert changed.returncode == 7 and "安装依赖" in changed.stdout and "创建虚拟环境" not in changed.stdout

    # 建它的 Python 被卸载或升级后，虚拟环境里的 python 就用不了了：要能自己重建
    boot.venv_python(root).unlink()
    rebuilt = run_bootstrap(root, cwd=tmp_path)
    assert rebuilt.returncode == 7 and "重新建一个" in rebuilt.stdout and "安装依赖" in rebuilt.stdout


def test_bootstrap_waits_for_the_app_the_windows_way(tmp_path, monkeypatch):
    """Windows 上不能"换成"子进程，只能等它结束，再把退出码交回给 run.bat。"""
    root = make_project(tmp_path)
    monkeypatch.chdir(tmp_path)                                         # launch() 会切到项目目录，测完换回来
    assert boot.main(["--open"], root=root, replace=False) == 7
    assert json.loads((root / "ran.json").read_text(encoding="utf-8"))["argv"] == ["--open"]


def test_bootstrap_reports_a_failed_install_without_a_traceback(tmp_path, capsys, monkeypatch):
    root = make_project(tmp_path)
    monkeypatch.setattr(boot, "venv_works", lambda python: True)
    calls = []
    monkeypatch.setattr(boot.subprocess, "call", lambda command: calls.append(command) or 1)
    assert boot.main([], root=root) == 1
    out = capsys.readouterr().out
    assert "依赖安装失败" in out and "PIP_INDEX_URL" in out and "3.13" in out
    assert [c[-2:] for c in calls] == [["-r", str(root / "requirements.txt")], ["--upgrade", "pip"],
                                       ["-r", str(root / "requirements.txt")]]   # 失败后升级 pip 再试一次
    assert not (root / ".venv" / ".bootstrap-run").exists()             # 没装成功就不记"装过了"


# -------------------------------------------------------- python -m stockagent ----
def test_open_flag():
    assert entry.parse_args([]).open is False
    assert entry.parse_args(["--open"]).open is True


def test_browser_url():
    assert entry.browser_url("127.0.0.1", 8000) == "http://localhost:8000"
    assert entry.browser_url("0.0.0.0", 8010) == "http://localhost:8010"
    assert entry.browser_url("192.168.1.5", 8000) == "http://192.168.1.5:8000"
    assert entry.browser_url("fe80::1", 8000) == "http://[fe80::1]:8000"


def test_opens_the_browser_once_the_server_accepts_connections():
    opened = []
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        port = server.getsockname()[1]
        entry.open_when_ready("0.0.0.0", port, opener=opened.append, timeout=5).join(5)
    assert opened == [f"http://localhost:{port}"]


def test_gives_up_quietly_when_the_server_never_comes_up():
    opened = []
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))                                    # 占着端口但不监听：连接一直被拒绝
        port = taken.getsockname()[1]
        thread = entry.open_when_ready("127.0.0.1", port, opener=opened.append, timeout=0.6)
        thread.join(5)
    assert not thread.is_alive() and opened == []


def test_a_free_port_passes_the_check():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    assert entry.port_problem("127.0.0.1", port) is None


def test_a_busy_port_gets_a_readable_message():
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        port = server.getsockname()[1]
        message = entry.port_problem("127.0.0.1", port)
    assert f"端口 {port} 已经被占用" in message and "STOCKAGENT_PORT" in message


@pytest.mark.parametrize("code, winerror, expected", [
    (errno.EACCES, None, "系统保留"),
    (10013, 10013, "系统保留"),               # Windows：端口落在 Hyper-V / WSL 保留的范围里
    (10048, 10048, "已经被占用"),             # Windows 的"地址已在使用"
    (errno.EADDRNOTAVAIL, None, "没有 127.0.0.1 这个地址"),
    (errno.ENOBUFS, None, "用不了"),
])
def test_port_problem_names_the_cause(monkeypatch, code, winerror, expected):
    def refuse(self, address):
        exc = OSError(code, "refused")
        if winerror is not None:
            exc.winerror = winerror
        raise exc
    monkeypatch.setattr(socket.socket, "bind", refuse)
    assert expected in entry.port_problem("127.0.0.1", 8000)


def test_an_invalid_host_is_explained():
    assert "STOCKAGENT_HOST" in entry.port_problem("not a host name..", 8000)


def test_main_stops_before_starting_when_the_port_is_busy(monkeypatch, capsys, tmp_path):
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        port = server.getsockname()[1]
        settings = Settings(host="127.0.0.1", port=port, app_password="", data_dir=tmp_path, agent_id="",
                            environment_id="", session_budget_usd=0, workspace="default", fake_brain=False)
        monkeypatch.setattr(entry, "get_settings", lambda: settings)
        assert entry.main([]) == 2
    assert "已经被占用" in capsys.readouterr().err


def test_quick_edit_is_switched_off_and_nothing_else():
    assert entry.quick_edit_off(0x01F7) == 0x01B7                       # Windows 控制台默认的输入模式
    assert entry.quick_edit_off(0x0007) == 0x0087                       # 改这一位要同时带上"扩展标志"


def test_console_tweak_is_a_no_op_elsewhere():
    entry._keep_console_responsive()                                    # 不是 Windows：什么都不做，也不报错
