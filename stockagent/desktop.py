"""电脑版：在本机后台起服务，用原生窗口打开页面——不经过浏览器。

    python -m stockagent.desktop                         需要先 pip install pywebview
    python -m stockagent.desktop --self-check 结果.json    只检查服务能不能启动、页面文件在不在，不开窗口
    python -m stockagent.desktop --smoke-test 结果.json    打开窗口，等页面真的显示出来就自动关掉

安装包里的程序（Mac 的 QPan金融终端.app、Windows 的 QPan-Terminal.exe）运行的就是它，后两个开关给打包后的检查用。
打包好的程序把数据放在当前用户的应用数据目录（macOS：~/Library/Application Support/QPan金融终端，
Windows：%APPDATA%\\QPan金融终端；改名以前装过的，接着用原来的「看盘助手」目录，见 embedded.user_data_dir）；
从源码运行时和网页版一样用项目里的 data/。STOCKAGENT_DATA_DIR 两种情况都优先。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import traceback
import urllib.request
from pathlib import Path

from .embedded import APP_NAME, EmbeddedServer, user_data_dir

FROZEN = bool(getattr(sys, "frozen", False))         # PyInstaller 打包出来的程序
WEBVIEW2_URL = "https://developer.microsoft.com/microsoft-edge/webview2/"
PAGE_STATE_JS = "document.querySelector('.shell') ? 'shell' : document.querySelector('.login') ? 'login' : ''"


def data_dir() -> Path:
    if os.environ.get("STOCKAGENT_DATA_DIR"):
        return Path(os.environ["STOCKAGENT_DATA_DIR"]).expanduser()
    if FROZEN:
        return user_data_dir()
    from .config import BASE_DIR
    return BASE_DIR / "data"


def _unseen(stream) -> bool:
    """这路输出有没有人看得见：Windows 上不带控制台的程序是 None；Mac 上从访达打开的 .app 接在 /dev/null 上。"""
    if stream is None:
        return True
    try:
        here, null = os.fstat(stream.fileno()), os.stat(os.devnull)
    except (AttributeError, OSError, ValueError):                 # 没有文件描述符（比如被测试框架接管了）
        return False
    return (here.st_dev, here.st_ino) == (null.st_dev, null.st_ino)


def _redirect_output(log_path: Path) -> None:
    """打包后的程序没有控制台：print 和日志改写到文件里，出了问题有地方查（出错窗口里指的就是这个文件）。"""
    out_lost, err_lost = _unseen(sys.stdout), _unseen(sys.stderr)
    if not (out_lost or err_lost):
        return
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if log_path.exists() and log_path.stat().st_size > 2_000_000:
        log_path.unlink()                                    # 太大就从头记
    stream = open(log_path, "a", encoding="utf-8", buffering=1)  # noqa: SIM115 - 整个进程都用它
    print(f"\n==== {time.strftime('%Y-%m-%d %H:%M:%S')} 启动", file=stream)
    if out_lost:
        sys.stdout = stream
    if err_lost:
        sys.stderr = stream


def system_dark() -> bool:
    """系统是不是深色外观。只用来定窗口在页面画出来之前的底色，免得深色模式下先白闪一下。"""
    try:
        if sys.platform == "darwin":
            out = subprocess.run(["defaults", "read", "-g", "AppleInterfaceStyle"], capture_output=True,
                                 text=True, timeout=2)
            return out.stdout.strip().lower() == "dark"
        if os.name == "nt":
            import winreg
            key = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
                return winreg.QueryValueEx(handle, "AppsUseLightTheme")[0] == 0
    except Exception:  # noqa: BLE001 - 读不到就当浅色
        pass
    return False


def _status(url: str) -> dict:
    with urllib.request.urlopen(url + "api/status", timeout=10) as resp:
        return json.load(resp)


def _module_problems(url: str) -> list[str]:
    """登记在注册表里的功能模块，没装上或者起不来的，一个一句。

    功能模块是运行时按名字加载的，打包工具靠静态分析看不到：2026-12-09 打出来的 Mac 包里少了六个模块的 api.py，
    注册表把"找不到"当成"还没做"，页面只是少了几个入口，那时的自检照样通过。所以自检要看这一项。"""
    with urllib.request.urlopen(url + "api/modules", timeout=10) as resp:
        view = json.load(resp)
    return [f"{m.get('id')}：{m.get('error') or '没有装上'}" for m in view.get("modules", [])
            if not (m.get("present") and m.get("ok"))]


def self_check(server: EmbeddedServer) -> dict:
    """不开窗口：服务能启动、能回答 /api/status，页面引用的文件都在，登记的功能模块都装上了。"""
    from .__main__ import missing_web_files

    url = server.start()
    status = _status(url)
    with urllib.request.urlopen(url, timeout=10) as resp:
        page = resp.read().decode("utf-8")
    missing = missing_web_files()
    modules = _module_problems(url)
    return {"ok": status.get("authenticated") is True and APP_NAME in page and not missing and not modules,
            "version": status.get("version"), "missing": missing, "modules": modules, "data_dir": str(server.data_dir)}


def _smoke(window, url: str, result: dict) -> None:
    """在窗口打开后运行（pywebview 的后台线程）：等页面把主界面画出来，记下结果，再关掉窗口。"""
    try:
        if not window.events.loaded.wait(90):
            result["error"] = "页面 90 秒内没有加载完"
            return
        state, deadline = "", time.monotonic() + 60
        while time.monotonic() < deadline:
            # 不用 evaluate_js：它把脚本包进 eval()，被页面的内容安全策略（不许 eval）拦下。run_js 原样执行，
            # 返回值在 Mac 上是字符串本身，在 Windows（WebView2）上是 JSON 编码过的字符串
            state = str(window.run_js(PAGE_STATE_JS) or "").strip('"')
            if state:
                break
            time.sleep(0.5)
        result.update(ok=state == "shell", page=state or "空白", version=_status(url).get("version"))
    except Exception as exc:  # noqa: BLE001
        result["error"] = repr(exc)
    finally:
        window.destroy()


def _error_window(message: str, log_path: Path) -> None:
    import webview

    from html import escape
    html = (f"<body style='font:15px/1.7 -apple-system,\"Microsoft YaHei UI\",sans-serif;padding:28px;color:#14213A'>"
            f"<h2 style='margin-top:0'>{APP_NAME}没能启动</h2><p>{escape(message)}</p>"
            f"<p style='color:#657287'>详细的记录在：{escape(str(log_path))}</p></body>")
    webview.create_window(APP_NAME, html=html, width=560, height=320)
    webview.start()


def _windows_message(text: str) -> None:
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, APP_NAME, 0x10)
    except Exception:  # noqa: BLE001
        print(text, file=sys.stderr)


def run_window(url: str, smoke: bool) -> dict:
    import webview

    # 让页面上的「导出 / 下载」存得下文件。pywebview 默认把下载一律取消（ALLOW_DOWNLOADS 关着）：窗口里点导出什么都不
    # 发生，也没有提示——Colab 笔记本、图表和研究的导出、自选表的 CSV、复盘的 .md 都走浏览器的下载。开了以后弹系统的
    # 保存框（默认在「下载」文件夹），存不存、存到哪由用户在框里定。2026-12-19 在 Mac 的真窗口里验过（保存框用替身答应）；
    # Windows 上是 WebView2 的 DownloadStarting 加保存框，没有在 Windows 上试过。
    webview.settings["ALLOW_DOWNLOADS"] = True
    window = webview.create_window(APP_NAME, url, width=1280, height=820, min_size=(420, 560), text_select=True,
                                   background_color="#0E131B" if system_dark() else "#EEF1F5")
    result: dict = {"ok": False}
    icon = None
    if sys.platform == "darwin" and not FROZEN:          # 打包好的 .app 用自己的图标；Windows 用 .exe 里的图标
        icon = str(Path(__file__).with_name("web") / "icons" / "icon-512.png")
    webview.start(_smoke if smoke else None, (window, url, result) if smoke else (),
                  private_mode=False, storage_path=str(data_dir() / "webview"), icon=icon)
    return result


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m stockagent.desktop", description=f"用原生窗口打开{APP_NAME}。")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--self-check", metavar="结果.json", type=Path, help="只检查服务能否启动，不开窗口")
    group.add_argument("--smoke-test", metavar="结果.json", type=Path, help="打开窗口，页面显示出来后自动退出")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    folder = data_dir()
    log_path = folder / "desktop.log"
    _redirect_output(log_path)
    from .__main__ import _prepare_output
    _prepare_output()                                   # 控制台不支持中文时用 ? 代替，而不是在打印结果时崩溃
    server = EmbeddedServer(folder)
    report = args.self_check or args.smoke_test
    result: dict = {"ok": False}
    try:
        if args.self_check:
            result = self_check(server)
        else:
            url = server.start()
            result = run_window(url, smoke=bool(args.smoke_test))
            if not args.smoke_test:
                result["ok"] = True
    except Exception as exc:  # noqa: BLE001 - 任何启动失败都要让用户看得到
        traceback.print_exc()
        result["error"] = f"{type(exc).__name__}: {exc}"
        if not report:
            hint = ""
            if os.name == "nt" and "webview2" in str(exc).lower():
                hint = f"\n\n这台电脑缺少 Microsoft Edge WebView2 运行库，到 {WEBVIEW2_URL} 下载安装后再打开。"
            try:
                if os.name == "nt":
                    _windows_message(f"{APP_NAME}没能启动：{exc}{hint}\n\n详细记录：{log_path}")
                else:
                    _error_window(f"{exc}{hint}", log_path)
            except Exception:  # noqa: BLE001
                traceback.print_exc()
    finally:
        server.stop()
    if report:
        report.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(result, ensure_ascii=False))
    code = 0 if result.get("ok") else 1
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)      # 后台对话线程可能还在：窗口关了就整个退出，不留下看不见的进程


if __name__ == "__main__":
    main()
