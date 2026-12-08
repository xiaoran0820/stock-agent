"""统一的 HTTP 出口：浏览器 UA、超时、一次重试、按主机限速。

每次请求的结果（成功、失败、状态码、耗时）记进 `health`，数据源页据此显示各来源最近的情况；只是记账，不改请求本身。
"""

from __future__ import annotations

import threading
import time
from urllib.parse import urlsplit

import requests
from requests.adapters import HTTPAdapter

from . import health

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)
MIN_INTERVAL = 0.06  # 同一主机两次请求的最小间隔（秒），避免瞬时并发过高

_session = requests.Session()
_session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"})
_adapter = HTTPAdapter(pool_connections=16, pool_maxsize=16)
_session.mount("https://", _adapter)
_session.mount("http://", _adapter)

_lock = threading.Lock()
_last_call: dict[str, float] = {}


class DataError(RuntimeError):
    """数据源请求失败或返回了无法解析的内容。"""


def _throttle(host: str) -> None:
    with _lock:
        now = time.monotonic()
        wait = _last_call.get(host, 0.0) + MIN_INTERVAL - now
        _last_call[host] = max(now, now + wait) if wait > 0 else now
    if wait > 0:
        time.sleep(wait)


def get(url: str, params: dict | None = None, headers: dict | None = None,
        timeout: float = 8.0, encoding: str | None = None, retries: int = 1,
        allow_redirects: bool = True) -> requests.Response:
    """allow_redirects=False 时 3xx 响应原样返回，由调用方决定是否跟随。"""
    host = urlsplit(url).hostname or ""
    last: Exception | None = None
    for attempt in range(retries + 1):
        _throttle(host)
        started = time.monotonic()
        try:
            resp = _session.get(url, params=params, headers=headers, timeout=timeout,
                                allow_redirects=allow_redirects)
        except requests.RequestException as exc:
            last = exc
            if attempt < retries:
                time.sleep(0.4 * (attempt + 1))
                continue
            health.record(url, ok=False, error=f"无法连接：{type(exc).__name__}")
            raise DataError(f"无法连接数据源 {host}：{type(exc).__name__}") from exc
        ms = (time.monotonic() - started) * 1000
        if resp.status_code in (429, 500, 502, 503, 504) and attempt < retries:
            health.record(url, ok=False, status=resp.status_code, ms=ms)     # 重试以前也记一笔：被限流过要看得到
            time.sleep(0.6 * (attempt + 1))
            continue
        if resp.status_code >= 400:
            health.record(url, ok=False, status=resp.status_code, ms=ms)
            raise DataError(f"数据源 {host} 返回 HTTP {resp.status_code}")
        if encoding:
            resp.encoding = encoding
        health.record(url, ok=True, status=resp.status_code, ms=ms)
        return resp
    raise DataError(f"无法连接数据源 {host}：{last}")  # pragma: no cover


def get_json(url: str, params: dict | None = None, headers: dict | None = None,
             timeout: float = 8.0, retries: int = 1) -> dict | list:
    resp = get(url, params=params, headers=headers, timeout=timeout, retries=retries)
    try:
        return resp.json()
    except ValueError as exc:
        host = urlsplit(url).hostname or ""
        health.record(url, ok=False, status=resp.status_code, error="返回的不是 JSON（接口可能改版了）")
        raise DataError(f"数据源 {host} 返回的不是 JSON") from exc
