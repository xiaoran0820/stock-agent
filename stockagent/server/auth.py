"""访问控制。

- 设了访问口令（STOCKAGENT_PASSWORD）：登录后发一个签名 Cookie，之后的接口都要带。改了口令，之前发出的 Cookie 全部作废。
- 没设口令：只接受来自本机、并且是用本机地址（localhost / 127.0.0.1）打开的请求（服务也只监听 127.0.0.1）。
- 所有会改数据或花钱的请求（非 GET）必须带自定义请求头，跨站网页无法伪造（防 CSRF）。
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import secrets
import threading
import time

from fastapi import Request
from itsdangerous import BadSignature, URLSafeTimedSerializer

from ..config import LOOPBACK_HOSTS, Settings
from ..store import Store

COOKIE = "sa_session"
MAX_AGE = 30 * 24 * 3600
CSRF_HEADER = "x-requested-with"
CSRF_VALUE = "stockagent"
MAX_FAILURES = 5
LOCK_SECONDS = 60
OPEN_PATHS = {"/api/status", "/api/login", "/api/logout"}


class Auth:
    def __init__(self, settings: Settings, store: Store) -> None:
        self.settings = settings
        key = store.get_kv("secret_key")
        if not key:
            key = secrets.token_hex(32)
            store.set_kv("secret_key", key)
        # 盐里带上口令的摘要：口令一换，签名的密钥跟着换，之前登录拿到的 Cookie 都验不过（口令泄露后改口令才管用）
        digest = hashlib.sha256(settings.app_password.encode()).hexdigest()
        self._signer = URLSafeTimedSerializer(key, salt="stockagent-session:" + digest)
        self._failures: dict[str, tuple[int, float]] = {}
        self._lock = threading.Lock()

    @property
    def required(self) -> bool:
        return bool(self.settings.app_password)

    def is_authenticated(self, request: Request) -> bool:
        if not self.required:
            return _is_loopback(request) and _local_address(request)
        token = request.cookies.get(COOKIE)
        if not token:
            return False
        try:
            self._signer.loads(token, max_age=MAX_AGE)
            return True
        except BadSignature:
            return False

    def check(self, request: Request) -> tuple[int, str] | None:
        """返回 None 表示放行，否则 (状态码, 原因)。"""
        path = request.url.path
        if not path.startswith("/api/"):
            return None
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            if request.headers.get(CSRF_HEADER, "").lower() != CSRF_VALUE:
                return 403, "请求缺少必要的请求头"
        if path in OPEN_PATHS:
            return None
        if not self.required and not _is_loopback(request):
            return 403, "未设置访问口令时只允许本机访问。请设置 STOCKAGENT_PASSWORD 后重启服务。"
        if not self.required and not _local_address(request):
            return 403, "未设置访问口令时，只能用 localhost 或 127.0.0.1 这样的本机地址打开。"
        if not self.is_authenticated(request):
            return 401, "请先登录"
        return None

    def login(self, request: Request, password: str) -> tuple[bool, str, str | None]:
        """返回 (是否成功, 提示, Cookie 值)。同一来源连续输错会被暂时锁定。"""
        if not self.required:
            return True, "无需登录", None
        ip = request.client.host if request.client else "?"
        now = time.time()
        with self._lock:
            count, until = self._failures.get(ip, (0, 0.0))
            if until > now:
                return False, f"尝试次数过多，请 {int(until - now) + 1} 秒后再试", None
            ok = hmac.compare_digest(password.encode(), self.settings.app_password.encode())
            if ok:
                self._failures.pop(ip, None)
            else:
                count += 1
                self._failures[ip] = (0, now + LOCK_SECONDS) if count >= MAX_FAILURES else (count, 0.0)
                if len(self._failures) > 5000:
                    self._failures.clear()
        if not ok:
            return False, "口令不正确", None
        return True, "ok", self._signer.dumps({"v": 1})


def _is_loopback(request: Request) -> bool:
    host = request.client.host if request.client else ""
    return host in LOOPBACK_HOSTS or host.startswith("127.")


def _local_address(request: Request) -> bool:
    """请求里的 Host 是不是本机地址。

    没设口令时，"来自本机"是唯一的门槛；而浏览器里的恶意网页可以把自己的域名解析到 127.0.0.1，
    借用户的浏览器从"本机"发请求（DNS 重绑定）。这种请求的 Host 是那个外部域名，据此拒掉。"""
    host = request.headers.get("host", "").strip().lower()
    if not host:
        return True                                    # 没有 Host 的不是浏览器发的
    name = host[1:host.find("]")] if host.startswith("[") else host.rsplit(":", 1)[0]
    if name in LOOPBACK_HOSTS or name.endswith(".localhost"):   # *.localhost 浏览器直接解析到本机，不查 DNS
        return True
    # 127.x 只认 IP 写法：127.0.0.1.evil.example 这样的名字是别人的域名，DNS 重绑定正好可以用它
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False
