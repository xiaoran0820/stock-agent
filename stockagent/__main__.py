"""启动网页服务：python -m stockagent [--open]"""

from __future__ import annotations

import argparse
import atexit
import errno
import os
import re
import socket
import sys
import threading
import time
import webbrowser
from collections.abc import Callable

from .aiprofile import ProfileStore
from .brain import agent_status
from .config import LOOPBACK_HOSTS, WEB_DIR, get_settings

WILDCARD_HOSTS = {"0.0.0.0", "::", ""}
# 绑定端口失败的原因。后面的数字是 Windows 上的错误码（WSAEADDRINUSE、WSAEACCES、WSAEADDRNOTAVAIL）
PORT_IN_USE = {errno.EADDRINUSE, 10048}
PORT_FORBIDDEN = {errno.EACCES, 10013}
HOST_MISSING = {errno.EADDRNOTAVAIL, 10049}
QUICK_EDIT, EXTENDED_FLAGS = 0x0040, 0x0080          # Windows 控制台输入模式的两个标志位


def _lan_ip() -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))      # 不会真的发包，只是让系统选出默认网卡地址
            return s.getsockname()[0]
    except OSError:
        return None


def _prepare_output() -> None:
    """启动信息要立刻可见：输出被重定向时也按行刷新；控制台不支持中文时用 ? 代替而不是崩溃。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(line_buffering=True, errors="replace")
        except (AttributeError, ValueError):
            pass


def quick_edit_off(mode: int) -> int:
    return (mode | EXTENDED_FLAGS) & ~QUICK_EDIT


def _keep_console_responsive() -> None:
    """Windows 的控制台默认开着"快速编辑模式"：在窗口里点一下就进入选择状态，这时程序一往窗口里写字就整个
    卡住，直到按回车或 Esc——服务跟着停摆，页面像死机了一样。这里只对这个窗口关掉它，退出时恢复原样。"""
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetStdHandle.restype = wintypes.HANDLE
        kernel32.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        handle = kernel32.GetStdHandle(-10)                          # STD_INPUT_HANDLE
        mode = wintypes.DWORD()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return                                                   # 不是控制台窗口（比如输入被重定向了）
        if mode.value & QUICK_EDIT and kernel32.SetConsoleMode(handle, quick_edit_off(mode.value)):
            atexit.register(kernel32.SetConsoleMode, handle, mode.value)
    except Exception:  # noqa: BLE001 - 关不掉也不影响使用
        pass


def port_problem(host: str, port: int) -> str | None:
    """先试着占一下端口。占不上时返回看得懂的说明：uvicorn 只会打印一行系统错误（Windows 上还是本地化的
    错误码说明），看不出该改什么。"""
    if not 0 < port < 65536:
        # 超出范围的端口，getaddrinfo 报的错和地址写错一样；0 则会让系统随便挑一个，窗口里印出来的地址就不对了
        return f"端口 {port} 不能用：端口号要在 1~65535 之间。在 .env 里把 STOCKAGENT_PORT 改成比如 8001 再启动。"
    try:
        family, kind, proto, _, address = socket.getaddrinfo(host or None, port, type=socket.SOCK_STREAM,
                                                             flags=socket.AI_PASSIVE)[0]
    except (socket.gaierror, UnicodeError):
        return (f"监听地址 {host} 无效。检查 .env 里的 STOCKAGENT_HOST："
                "只在这台电脑上用写 127.0.0.1，让手机访问写 0.0.0.0。")
    with socket.socket(family, kind, proto) as probe:
        if os.name != "nt":
            # 和 uvicorn 一致，免得刚停掉的服务留下的连接让检查误报。Windows 上这个选项意思不同（允许抢占），不设
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(address)
        except OSError as exc:
            codes = {exc.errno, getattr(exc, "winerror", None)}
            if codes & PORT_IN_USE:
                return (f"端口 {port} 已经被占用。可能是 QPan金融终端已经在运行了（直接打开 http://localhost:{port} 就行），"
                        f"也可能是别的程序在用它。要换一个端口，在 .env 里加一行 STOCKAGENT_PORT=8001 再启动。")
            if codes & PORT_FORBIDDEN:
                return (f"没有权限使用端口 {port}。在 Windows 上，这通常是因为它落在了系统保留的端口范围里"
                        "（装了 Hyper-V、WSL 或 Docker 之后常见）。在 .env 里加一行 STOCKAGENT_PORT=8765 换一个端口再启动。")
            if codes & HOST_MISSING:
                return (f"这台电脑上没有 {host} 这个地址。检查 .env 里的 STOCKAGENT_HOST："
                        "只在这台电脑上用写 127.0.0.1，让手机访问写 0.0.0.0。")
            return f"端口 {port} 用不了：{exc}。可以在 .env 里用 STOCKAGENT_PORT 换一个端口。"
    return None


def browser_url(host: str, port: int) -> str:
    shown = "localhost" if host in LOOPBACK_HOSTS or host in WILDCARD_HOSTS else host
    return f"http://[{shown}]:{port}" if ":" in shown else f"http://{shown}:{port}"


def open_when_ready(host: str, port: int, opener: Callable[[str], object] = webbrowser.open,
                    timeout: float = 30.0) -> threading.Thread:
    """服务开始接受连接后，用默认浏览器打开页面。在后台线程里等，不耽误启动。"""
    url = browser_url(host, port)
    target = {"0.0.0.0": "127.0.0.1", "": "127.0.0.1", "::": "::1"}.get(host, host)

    def wait_then_open() -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                with socket.create_connection((target, port), timeout=1):
                    break
            except OSError:
                time.sleep(0.25)
        else:
            return
        try:
            opener(url)
        except Exception:  # noqa: BLE001 - 打不开浏览器就算了，地址已经打印在窗口里
            pass

    thread = threading.Thread(target=wait_then_open, name="open-browser", daemon=True)
    thread.start()
    return thread


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m stockagent",
        description="启动 QPan金融终端的网页服务。监听地址、端口、访问口令写在 .env 里（见 .env.example）。")
    parser.add_argument("--open", action="store_true",
                        help="服务就绪后用默认浏览器打开页面")
    return parser.parse_args(argv)


def missing_web_files() -> list[str]:
    """index.html 引用了、但磁盘上不存在的本地文件（相对 web 目录的路径）。"""
    try:
        page = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    except OSError:
        return ["index.html"]
    refs = re.findall(r'''(?:src|href)="/([^"?#]+)"''', page)
    return sorted({ref for ref in refs if not (WEB_DIR / ref).is_file()})


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or [])
    _prepare_output()
    _keep_console_responsive()
    missing = missing_web_files()
    if missing:
        print("页面需要的文件不见了：\n  " + "\n  ".join(missing) + "\n"
              "这通常是搬动或复制项目文件夹时被漏掉了。请从原来的位置把它们补回来再启动。", file=sys.stderr)
        return 2
    settings = get_settings()
    if not settings.is_loopback and not settings.app_password:
        print("为了安全，监听在非本机地址（如 0.0.0.0）时必须设置访问口令。\n"
              "请在 .env 里设置 STOCKAGENT_PASSWORD=你的口令 后再启动。", file=sys.stderr)
        return 2
    problem = port_problem(settings.host, settings.port)
    if problem:
        print(problem, file=sys.stderr)
        return 2
    import uvicorn

    from .server.app import create_app

    app = create_app(settings, warm=True)
    print("\n  QPan金融终端已启动")
    print(f"  本机访问：  http://localhost:{settings.port}")
    if not settings.is_loopback:
        ip = _lan_ip()
        if ip:
            print(f"  手机/其他设备（同一 Wi-Fi）： http://{ip}:{settings.port}")
    else:
        print("  （当前只允许本机访问；要让手机访问，见 README「让手机也能用」）")
    agent = agent_status(settings, ProfileStore(settings.data_dir))
    if agent["mode"] == "demo":
        print("  AI 对话：演示模式（未连接大模型）")
    elif agent["mode"] == "custom":
        print(f"  AI 对话：已接入 {agent['provider']} · {agent['model']}（在页面的「设置」里可以更换或断开）")
    elif agent["ready"]:
        print("  AI 对话：已接入 Claude Managed Agents（.env 里的配置）")
    else:
        print("  AI 对话：未接入。要用助手对话，在页面的「设置」里填写你自己的 API；行情、回测、快讯不受影响")
    if settings.ignored_env:
        print(f"  注意：环境里有别的工具的模型凭据设置（{'、'.join(settings.ignored_env)}），本应用不会使用它们。")
    print("  这个窗口要一直开着；按 Ctrl+C 或关掉窗口就会停止服务")
    print()
    if args.open:
        open_when_ready(settings.host, settings.port)
    uvicorn.run(app, host=settings.host, port=settings.port, log_level="warning", access_log=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
