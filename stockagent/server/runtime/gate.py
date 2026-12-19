"""安全开关：跑代码、装包、装模块的接口的门槛（规矩见 docs/tx-runtime-notes.md 第 1 节）。

- 开关默认关，存在 <data_dir>/runtime/settings.json（enabled、allow_remote）；
- 只认本机：客户端是回环地址，并且 Host 是本机地址（DNS 重绑定的请求 Host 是外部名字，算别的设备）；
  开了"允许别的设备使用"（只能在本机上开）才放别的设备进来——它们照样要过应用的登录；
- 核对 Origin：写操作必须带、并且等于这次请求自己的地址；GET 带了也要相等；Sec-Fetch-Site 只认 same-origin / none；
- 口令：页面加载时取一个（GET /api/runtime/token），之后每个请求带在 X-Runtime-Token 里。别的网页拿不到它
  （跨源读不到回应），所以就算浏览器替它带上了登录的 Cookie，也调不动这些接口。
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import threading
import time
from collections import OrderedDict
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import HTTPException

from .. import auth

TOKEN_HEADER = "X-Runtime-Token"
TOKEN_SECONDS = 12 * 3600
MAX_TOKENS = 50

WARNING = "代码以你的用户身份和权限运行，没有沙箱：它能读写你能读写的文件、能联网。只运行你信任的代码，只安装你信任的模块。"

OFF = "运行环境没有打开：到「运行环境 → 设置」里打开后才能跑代码、装包、装模块。"
REMOTE = ("跑代码、装包、装模块只能在这台电脑上用。要让别的设备也能用，"
          "请在这台电脑上打开「运行环境 → 设置 → 允许别的设备使用」。")
REMOTE_SETTING = "运行环境的开关只能在这台电脑上改。"
ORIGIN = "请求来源不对：这个接口只接受 QPan金融终端自己的页面发来的请求。"
TOKEN = "运行口令无效或已过期（服务重启过）。刷新页面再试。"


class Denied(HTTPException):
    """门槛没过。`code` 给页面分辨：off / remote / origin / token。"""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(status_code=403, detail=detail)
        self.code = code


class Gate:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.path = self.root / "settings.json"
        self._lock = threading.Lock()
        self._tokens: OrderedDict[str, float] = OrderedDict()
        self._settings = self._load()

    # 开关 --------------------------------------------------------------------
    def _load(self) -> dict:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        return {"enabled": raw.get("enabled") is True, "allow_remote": raw.get("allow_remote") is True}

    @property
    def enabled(self) -> bool:
        return self._settings["enabled"]

    @property
    def allow_remote(self) -> bool:
        return self._settings["allow_remote"]

    def settings(self) -> dict:
        return dict(self._settings)

    def save(self, *, enabled: bool | None = None, allow_remote: bool | None = None) -> dict:
        with self._lock:
            new = dict(self._settings)
            if enabled is not None:
                new["enabled"] = bool(enabled)
            if allow_remote is not None:
                new["allow_remote"] = bool(allow_remote)
            self.root.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(f".settings-{os.getpid()}-{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(new, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
            self._settings = new
            return dict(new)

    # 口令 --------------------------------------------------------------------
    def issue_token(self) -> str:
        token = secrets.token_urlsafe(32)
        now = time.time()
        with self._lock:
            self._expire(now)
            self._tokens[token] = now + TOKEN_SECONDS
            while len(self._tokens) > MAX_TOKENS:
                self._tokens.popitem(last=False)
        return token

    def _expire(self, now: float) -> None:
        for key in [k for k, until in self._tokens.items() if until <= now]:
            del self._tokens[key]

    def token_ok(self, token: str | None) -> bool:
        if not token:
            return False
        now = time.time()
        with self._lock:
            self._expire(now)
            found = False
            for known in self._tokens:                          # 逐个比，不按字典查：比较的时间不泄露口令
                if hmac.compare_digest(known.encode(), token.encode()):
                    found = True
            return found

    # 请求 --------------------------------------------------------------------
    @staticmethod
    def is_local(request) -> bool:
        return auth._is_loopback(request) and auth._local_address(request)

    @staticmethod
    def same_origin(request) -> bool:
        """Origin（有的话）等于这次请求自己的地址；Sec-Fetch-Site（有的话）是 same-origin / none。
        写操作必须带 Origin。"""
        site = request.headers.get("sec-fetch-site")
        if site is not None and site.lower() not in ("same-origin", "none"):
            return False
        origin = request.headers.get("origin")
        if origin is None:
            return request.method in ("GET", "HEAD")
        return _origin_matches(origin, request.headers.get("host", ""))

    def check(self, request, *, need_enabled: bool = True, need_token: bool = True) -> None:
        """不通过抛 Denied（HTTPException 403，detail 是给人看的中文）。"""
        if need_enabled and not self.enabled:
            raise Denied("off", OFF)
        if not self.is_local(request) and not self.allow_remote:
            raise Denied("remote", REMOTE)
        if not self.same_origin(request):
            raise Denied("origin", ORIGIN)
        if need_token and not self.token_ok(request.headers.get(TOKEN_HEADER)):
            raise Denied("token", TOKEN)


def _origin_matches(origin: str, host: str) -> bool:
    origin, host = origin.strip().lower(), host.strip().lower()
    if not origin or origin == "null" or not host:
        return False
    try:
        parts = urlsplit(origin)
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not parts.netloc or parts.path not in ("", "/"):
        return False
    netloc = parts.netloc
    if netloc == host:
        return True
    default = {"http": ":80", "https": ":443"}[parts.scheme]      # 一边写了默认端口、一边没写
    return netloc.removesuffix(default) == host.removesuffix(default)
