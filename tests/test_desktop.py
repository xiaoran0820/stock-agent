"""电脑版窗口和 iPhone App 共用的后台服务（embedded.py），以及电脑版入口（desktop.py）里不需要窗口的部分。

真的开窗口的检查（--smoke-test）要图形界面，在打包脚本和 GitHub Actions 里做，这里不跑。
"""

from __future__ import annotations

import json
import os
import socket
import sys
import urllib.request
from pathlib import Path

import pytest

from stockagent import desktop, embedded
from stockagent.config import BASE_DIR, Settings


@pytest.fixture
def offline(monkeypatch, tmp_path):
    """不连真实的行情接口，也不读外面的设置：启动时的预取换成空操作，设置用测试自己的。"""
    monkeypatch.setattr("stockagent.data.service.warm_up", lambda symbols=None: None)
    settings = Settings(host="0.0.0.0", port=1, app_password="外面设的口令", data_dir=tmp_path / "ignored",
                        agent_id="", environment_id="", session_budget_usd=0, workspace="default", fake_brain=False)
    monkeypatch.setattr("stockagent.config.get_settings", lambda: settings)
    return tmp_path


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def get(url: str):
    with urllib.request.urlopen(url, timeout=10) as resp:
        return resp.status, resp.read().decode("utf-8")


def test_embedded_server_serves_the_app_on_loopback_without_a_password(offline):
    server = embedded.EmbeddedServer(offline / "data", port=free_port())
    url = server.start(timeout=30)
    try:
        assert url == f"http://127.0.0.1:{server.port}/"
        status = json.loads(get(url + "api/status")[1])
        # 只监听本机、不设口令：外面 .env 里的监听地址和口令都不用（否则窗口里要先登录）
        assert status["authenticated"] is True and status["auth_required"] is False
        assert embedded.APP_NAME in get(url)[1]
        assert (offline / "data" / "stockagent.db").exists()           # 数据放在指定的目录
    finally:
        server.stop()
    assert not server.thread.is_alive()


def test_pick_port_prefers_the_fixed_port_and_falls_back_when_busy():
    port = free_port()
    assert embedded.pick_port(port) == port
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", port))
        taken.listen()
        other = embedded.pick_port(port)
    assert other != port and other > 0


def test_user_data_dir_is_outside_the_install_location():
    path = embedded.user_data_dir()
    assert path.name in (embedded.DATA_DIR_NAME, *embedded.OLD_DATA_DIR_NAMES) and Path.home() in path.parents


def test_user_data_dir_keeps_the_folder_from_before_the_rename(tmp_path):
    """2026-12-19 改名：已经有「看盘助手」目录的（装过旧版）接着用它，没有的（新装的）才用新名字；不搬、不改名。"""
    assert embedded.DATA_DIR_NAME == "QPan金融终端" and embedded.OLD_DATA_DIR_NAMES == ("看盘助手",)
    assert embedded.user_data_dir(tmp_path) == tmp_path / "QPan金融终端"            # 新装的
    (tmp_path / "看盘助手").write_text("不是目录", encoding="utf-8")
    assert embedded.user_data_dir(tmp_path) == tmp_path / "QPan金融终端"            # 同名的文件不算
    (tmp_path / "看盘助手").unlink()
    (tmp_path / "看盘助手").mkdir()
    assert embedded.user_data_dir(tmp_path) == tmp_path / "看盘助手"                # 装过旧版的
    (tmp_path / "QPan金融终端").mkdir()
    assert embedded.user_data_dir(tmp_path) == tmp_path / "看盘助手"                # 两个都在时还是旧的（数据在那里）
    assert sorted(p.name for p in tmp_path.iterdir()) == ["QPan金融终端", "看盘助手"]   # 只看，不搬不删


def test_the_installed_app_reuses_the_old_data_folder(monkeypatch, tmp_path):
    """安装包（FROZEN）走的就是上面那条：旧目录里的数据库、窗口的本地存储（webview）原样接着用。"""
    monkeypatch.delenv("STOCKAGENT_DATA_DIR", raising=False)
    monkeypatch.setattr(desktop, "FROZEN", True)
    monkeypatch.setattr(embedded, "data_base", lambda: tmp_path)
    assert desktop.data_dir() == tmp_path / "QPan金融终端"
    old = tmp_path / "看盘助手"
    (old / "webview").mkdir(parents=True)
    (old / "stockagent.db").write_bytes(b"")
    assert desktop.data_dir() == old


def test_self_check_reports_a_working_server(offline):
    report = desktop.self_check(embedded.EmbeddedServer(offline / "data", port=free_port()))
    assert report["ok"] is True and report["missing"] == [] and report["version"]


def test_data_dir_choice(monkeypatch, tmp_path):
    monkeypatch.delenv("STOCKAGENT_DATA_DIR", raising=False)
    monkeypatch.setattr(desktop, "FROZEN", False)
    assert desktop.data_dir() == BASE_DIR / "data"                      # 从源码运行：和网页版用同一份数据
    monkeypatch.setattr(desktop, "FROZEN", True)
    assert desktop.data_dir() == embedded.user_data_dir()              # 安装包：放在用户目录，安装目录可能只读
    monkeypatch.setenv("STOCKAGENT_DATA_DIR", str(tmp_path))
    assert desktop.data_dir() == tmp_path


def test_every_package_uses_the_same_version():
    """版本号写在好几处，改版本时漏一处，打出来的安装包（文件名、安装程序、App 信息）就和程序自己说的对不上。"""
    from stockagent import __version__ as version
    packaging = BASE_DIR / "packaging"
    expected = {
        packaging / "desktop" / "build_mac.sh": f"VERSION={version}",
        packaging / "desktop" / "kanpan.spec": f'VERSION = "{version}"',
        packaging / "desktop" / "installer.iss": f'#define AppVersion "{version}"',
        packaging / "ios" / "pyproject.toml": f'version = "{version}"',
    }
    for path, line in expected.items():
        assert line in path.read_text(encoding="utf-8-sig"), f"{path.relative_to(BASE_DIR)} 里的版本号不是 {version}"
    # iPhone 版（Swift）的 Xcode 工程：调试版、发布版各写了一处，都要是这个版本
    project = (BASE_DIR / "ios" / "Kanpan.xcodeproj" / "project.pbxproj").read_text(encoding="utf-8")
    marketing = [line.strip() for line in project.splitlines() if "MARKETING_VERSION" in line]
    assert marketing and all(line == f"MARKETING_VERSION = {version};" for line in marketing), \
        f"ios/Kanpan.xcodeproj 里的版本号不是 {version}：{marketing}"


def test_the_window_lets_pages_save_files(monkeypatch, tmp_path):
    """窗口库默认把下载都取消掉：安装包里点「导出」「下载」什么都不发生。开窗口以前要把它打开。"""
    import types

    seen = {}
    fake = types.ModuleType("webview")
    fake.settings = {"ALLOW_DOWNLOADS": False}
    fake.create_window = lambda *a, **k: seen.setdefault("at_create", fake.settings["ALLOW_DOWNLOADS"]) and object()
    fake.start = lambda *a, **k: seen.setdefault("at_start", fake.settings["ALLOW_DOWNLOADS"])
    monkeypatch.setitem(sys.modules, "webview", fake)
    monkeypatch.setenv("STOCKAGENT_DATA_DIR", str(tmp_path))
    desktop.run_window("http://127.0.0.1:1/", smoke=False)
    assert seen == {"at_create": True, "at_start": True}


def test_check_flags_exclude_each_other():
    assert desktop.parse_args(["--self-check", "a.json"]).self_check == Path("a.json")
    assert desktop.parse_args([]).smoke_test is None
    with pytest.raises(SystemExit):
        desktop.parse_args(["--self-check", "a.json", "--smoke-test", "b.json"])


def test_self_check_runs_end_to_end_from_the_command_line(tmp_path):
    """和打包后的检查同一条路：子进程里运行，结果写进文件，退出码表示成败。不开窗口。"""
    import os
    import subprocess

    report = tmp_path / "report.json"
    # 要继承完整的环境变量：Windows 上 Python 靠 USERPROFILE 找用户目录，精简过的环境里没有它会直接报错
    env = {**os.environ, "STOCKAGENT_DATA_DIR": str(tmp_path / "data")}
    code = ("import stockagent.data.service as ds; ds.warm_up = lambda symbols=None: None; "   # 不连真实行情接口
            "import sys; from stockagent.desktop import main; main(sys.argv[1:])")
    result = subprocess.run([sys.executable, "-c", code, "--self-check", str(report)], cwd=BASE_DIR, env=env,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(report.read_text(encoding="utf-8"))["ok"] is True


@pytest.mark.parametrize("where", ["mac", "windows"])
def test_output_nobody_sees_goes_to_the_log(tmp_path, monkeypatch, where):
    # 打包后的程序：Windows 上不带控制台，标准输出是 None；Mac 上从访达打开的 .app，标准输入输出都接在
    # /dev/null 上（不是 None）。以前 Mac 上因此什么都没记，出错窗口里却说"详细的记录在 desktop.log"
    null = open(os.devnull, "w", encoding="utf-8") if where == "mac" else None
    monkeypatch.setattr(sys, "stdout", null)
    monkeypatch.setattr(sys, "stderr", null)
    log = tmp_path / "data" / "desktop.log"
    desktop._redirect_output(log)
    logged = sys.stdout
    try:
        print("启动失败的原因")
        print("Traceback (most recent call last)", file=sys.stderr)
        sys.stdout.flush()
        sys.stderr.flush()
        text = log.read_text(encoding="utf-8") if log.exists() else ""
    finally:
        if logged is not null:
            logged.close()
        if null is not None:
            null.close()
    assert "启动失败的原因" in text and "Traceback" in text


def test_output_someone_reads_is_left_alone(tmp_path, monkeypatch):
    # 从终端、打包脚本或 CI 里运行时，输出接在终端、管道或文件上：照旧输出到那里，不另记日志
    out = open(tmp_path / "captured.txt", "w", encoding="utf-8")
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", out)
    try:
        desktop._redirect_output(tmp_path / "desktop.log")
        assert sys.stdout is out and sys.stderr is out
    finally:
        out.close()
    assert not (tmp_path / "desktop.log").exists()
