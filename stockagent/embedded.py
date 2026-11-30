"""把服务放进后台线程里跑：电脑版的原生窗口（desktop.py）和 iPhone App 都靠它，页面由它们自己显示。

服务只监听 127.0.0.1、不设口令（auth.py：本机地址打开的请求直接放行），别的设备连不上。
"""

from __future__ import annotations

import dataclasses
import os
import socket
import sys
import threading
import time
from pathlib import Path

APP_NAME = "看盘助手"
# 固定端口：页面把主题、涨跌配色存在浏览器的本地存储里，存储按"地址 + 端口"区分，端口一变设置就没了。
# 被占用时退回到系统随便给的端口，只是这一次的显示设置是默认的。
PREFERRED_PORT = 37415


def user_data_dir() -> Path:
    """当前用户放应用数据的目录。安装目录（.app 包、Program Files）是只读的，自选股、对话、密钥不能放那里。"""
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / APP_NAME


def pick_port(preferred: int = PREFERRED_PORT) -> int:
    from .__main__ import port_problem

    if port_problem("127.0.0.1", preferred) is None:
        return preferred
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class EmbeddedServer:
    """在后台线程里运行的服务。start() 等到它能接受连接，返回页面地址。"""

    def __init__(self, data_dir: Path, port: int | None = None) -> None:
        self.data_dir = Path(data_dir)
        self.port = port
        self.server = None
        self.thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    def start(self, timeout: float = 60.0) -> str:
        import uvicorn

        from .config import get_settings
        from .server.app import create_app

        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.port = self.port or pick_port()
        settings = dataclasses.replace(get_settings(), host="127.0.0.1", port=self.port, app_password="",
                                       data_dir=self.data_dir)
        app = create_app(settings, warm=True)
        config = uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning", access_log=False)
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, name="kanpan-server", daemon=True)
        self.thread.start()
        deadline = time.monotonic() + timeout
        while not self.server.started:
            if not self.thread.is_alive():
                raise RuntimeError(f"服务没能启动（端口 {self.port}），详情见日志")
            if time.monotonic() > deadline:
                raise RuntimeError("服务启动超时")
            time.sleep(0.05)
        return self.url

    def stop(self, timeout: float = 5.0) -> None:
        if self.server is not None:
            self.server.should_exit = True
        if self.thread is not None:
            self.thread.join(timeout)
