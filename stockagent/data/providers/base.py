"""可登记的数据源（终端版方案 8.7，2026-12-09）：每一家声明自己给哪些市场、哪些数据、要不要密钥、要哪些设置。

和 `data/health.py` 里那张"公开接口"表的区别：那些是软件本来就在用的（腾讯、东方财富……），这里的是用户在
看板「数据源」页自己打开的（Yahoo Finance、贵金属现货、CoinGecko，要自己密钥的 Tushare Pro、Alpaca、Sharadar、
Databento，本机程序 MT5、IB Gateway、富途 OpenD）。做法取自 TalyxTerminal（Apache-2.0）的用户手册"数据源和密钥"一节
（每个源有启用开关、密钥和设置、测试、提供的数据、行情模块用途；密钥保存后不再显示），没有用它的代码。

几条不变的规矩：
- 只读数据。没有任何下单、改账户的调用；本机程序只开行情的连接（IB 用只读模式，富途只开行情上下文，MT5 只取 K 线和报价）。
- 密钥只发往这一家登记的主机（`Provider.hosts`）：每次请求先核对主机，不是就不发；不跟随跳转（回 3xx 直接报错）；
  不用环境变量里的代理和凭据（`trust_env = False`）；密钥只放在请求头、请求体或 Basic 认证里，不放进网址。
- 节奏：每家有最短间隔（`min_interval`），要密钥的四家还能在设置里填套餐的"每分钟请求数"。
- 要第三方 Python 包的（MT5、IB、富途）做成可选的：没装时 `unavailable()` 说怎么装，不进必装依赖。
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import requests

from ...markets import SymbolError, parse_symbol
from ..http import USER_AGENT

INTERVALS = ("1m", "5m", "15m", "1h", "1d")
INTERVAL_SECONDS = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "1d": 86400}
LOOPBACK = ("127.0.0.1", "localhost", "::1")
_RAW_CODE = re.compile(r"^[A-Za-z0-9^=._\-/:]{1,40}$")


def sp(name: str) -> str:
    """名字以西文、数字结尾时后面接中文要空一格（「Yahoo Finance 说……」「贵金属现货说……」）。"""
    return f"{name} " if name and name[-1].isascii() and name[-1].isalnum() else name


class ProviderError(Exception):
    """给人看的一句话：哪一家、出了什么事、怎么办。"""


class NotConfigured(ProviderError):
    """缺设置或密钥。"""


class UpstreamError(ProviderError):
    """对方连不上、回了错误、回的东西不对（不是用户填错了什么）。"""


@dataclass(frozen=True)
class Field:
    id: str
    label: str
    kind: str = "text"                       # text | secret | number | select | bool
    default: Any = None
    options: tuple[tuple[str, str], ...] = ()
    help: str = ""
    required: bool = False
    min: float | None = None
    max: float | None = None
    max_length: int = 200

    def describe(self) -> dict:
        return {"id": self.id, "label": self.label, "kind": self.kind, "default": self.default,
                "options": [{"value": v, "label": lab} for v, lab in self.options], "help": self.help,
                "required": self.required, "min": self.min, "max": self.max, "max_length": self.max_length}

    def clean(self, value: Any) -> Any:
        """校验并规整一个设置值；不合格抛 ValueError（说清楚是哪一项）。"""
        if self.kind == "bool":
            if isinstance(value, bool):
                return value
            raise ValueError(f"「{self.label}」要填是或否")
        if self.kind == "number":
            try:
                num = float(value)
            except (TypeError, ValueError):
                raise ValueError(f"「{self.label}」要填数字") from None
            if num != num or (self.min is not None and num < self.min) or (self.max is not None and num > self.max):
                raise ValueError(f"「{self.label}」要在 {self.min:g} 到 {self.max:g} 之间")
            return int(num) if num.is_integer() else num
        text = str(value if value is not None else "").strip()
        if len(text) > self.max_length:
            raise ValueError(f"「{self.label}」最长 {self.max_length} 个字")
        if self.kind == "select" and text not in {v for v, _ in self.options}:
            raise ValueError(f"「{self.label}」只能选 {'、'.join(lab for _, lab in self.options)}")
        if any(ch in text for ch in "\r\n\x00"):
            raise ValueError(f"「{self.label}」里不能有换行")
        return text


class Config:
    """一家数据源这次用的设置：普通设置（带默认值）+ 密钥。密钥只在这里取，不出现在给页面的东西里。"""

    def __init__(self, provider: "Provider", settings: dict | None = None, secrets: dict | None = None):
        self.provider = provider
        self._settings = dict(settings or {})
        self._secrets = dict(secrets or {})

    def get(self, key: str) -> Any:
        if key in self._settings:
            return self._settings[key]
        f = next((x for x in self.provider.fields if x.id == key), None)
        return f.default if f else None

    def secret(self, key: str) -> str:
        value = str(self._secrets.get(key) or "")
        if not value:
            f = next((x for x in self.provider.fields if x.id == key), None)
            raise NotConfigured(f"{sp(self.provider.name)}还没有填「{f.label if f else key}」：在数据源页点开它填上")
        return value

    def has_secret(self, key: str) -> bool:
        return bool(self._secrets.get(key))


class _Pacer:
    def __init__(self):
        self._lock = threading.Lock()
        self._last = 0.0

    def wait(self, interval: float) -> None:
        with self._lock:
            delay = self._last + interval - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            self._last = time.monotonic()


@dataclass
class Status:
    """这次启动以来的使用记录（只在内存里）。"""
    ok_count: int = 0
    fail_count: int = 0
    last_ok_at: float | None = None
    last_fail_at: float | None = None
    last_error: str = ""
    last_ms: int | None = None

    def ok(self, ms: float) -> None:
        self.ok_count += 1
        self.last_ok_at = time.time()
        self.last_ms = int(ms)

    def fail(self, message: str) -> None:
        self.fail_count += 1
        self.last_fail_at = time.time()
        self.last_error = message[:300]

    def view(self) -> dict:
        return {"ok_count": self.ok_count, "fail_count": self.fail_count, "last_ok_at": self.last_ok_at,
                "last_fail_at": self.last_fail_at, "last_error": self.last_error or None, "last_ms": self.last_ms}


class Provider:
    """一家可登记的数据源。子类填声明，实现 test / quote / bars 里它支持的。"""

    id = ""
    name = ""
    vendor = ""
    kind = "public"                              # public（不要密钥）| key（要自己的密钥）| local（本机程序）
    markets: tuple[str, ...] = ()                # US HK CN FX METAL CRYPTO …
    provides: tuple[str, ...] = ()               # 给人看的"提供的数据"
    intervals: tuple[str, ...] = ()              # bars 支持的周期（INTERVALS 里的）
    quotes = False                               # 有没有 quote
    fields: tuple[Field, ...] = ()
    base = ""                                    # 接口的根地址（测试里换成本机的模拟服务）
    hosts: tuple[str, ...] = ()                  # 只往这些主机发请求（密钥也只发往这里）
    docs = ""                                    # 照着写的官方文档
    verified = ""                                # 怎么验证过的，照实写
    uses: tuple[str, ...] = ()                   # 行情模块里用在哪
    limits = ""                                  # 已知的限制
    install = ""                                 # 本机程序：要装的 Python 包
    platforms: tuple[str, ...] = ()              # 只在这些系统上能用（sys.platform 的值），空 = 都行
    min_interval = 1.0                           # 两次请求至少隔几秒
    code_help = ""                               # 代码怎么写（页面上的提示）

    def __init__(self):
        self.status = Status()
        self._pacer = _Pacer()
        self._session = requests.Session()
        self._session.trust_env = False          # 不用环境变量里的代理、.netrc 里的凭据
        self._session.headers.update({"User-Agent": USER_AGENT})
        self._status_lock = threading.Lock()

    # ------------------------------------------------------------ 声明 ----
    def describe(self) -> dict:
        return {"id": self.id, "name": self.name, "vendor": self.vendor, "kind": self.kind,
                "markets": list(self.markets), "provides": list(self.provides), "intervals": list(self.intervals),
                "quotes": self.quotes, "fields": [f.describe() for f in self.fields], "hosts": list(self.hosts),
                "docs": self.docs, "verified": self.verified, "uses": list(self.uses), "limits": self.limits,
                "install": self.install, "code_help": self.code_help}

    def close(self) -> None:
        self._session.close()

    def release(self) -> None:
        """关掉了、或者换了设置：放掉手上的连接（本机程序的工作进程）。下次要用时按新设置再连。"""

    def unavailable(self) -> str | None:
        """这台电脑上用不了的原因（缺 Python 包、系统不对）；能用返回 None。"""
        return None

    def rpm(self, cfg: Config) -> float:
        """这一次的最短间隔：设置里填了每分钟请求数就按它，不然按 min_interval。"""
        value = cfg.get("rpm")
        try:
            per_minute = float(value) if value else 0.0
        except (TypeError, ValueError):
            per_minute = 0.0
        return max(self.min_interval, 60.0 / per_minute) if per_minute > 0 else self.min_interval

    # ------------------------------------------------------------ 取数（子类实现） ----
    def test(self, cfg: Config) -> dict:
        raise ProviderError(f"{sp(self.name)}没有测试的办法")

    def quote(self, cfg: Config, symbols: list[str]) -> list[dict]:
        raise ProviderError(f"{sp(self.name)}不提供报价")

    def bars(self, cfg: Config, symbol: str, interval: str, start: int, end: int) -> dict:
        raise ProviderError(f"{sp(self.name)}不提供 K 线")

    # ------------------------------------------------------------ 网络 ----
    def request(self, cfg: Config, method: str, url: str, *, params=None, json=None, data=None, headers=None,
                auth=None, timeout: float = 15.0, accept: tuple[int, ...] = ()) -> requests.Response:
        """发一次请求：主机必须是这家登记的；不跟随跳转；按节奏；记下成败。HTTP 层的错误在这里变成一句人话。
        `accept` 里的状态码照常返回（比如 Dukascopy 用 404 表示那天没有数据），由调用的代码自己看。"""
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if host not in self.hosts:
            raise ProviderError(f"{sp(self.name)}的请求要发往 {host or '?'}，不是这家登记的主机，没有发")
        if parts.scheme != "https" and host not in LOOPBACK:
            raise ProviderError(f"{sp(self.name)}的请求不是 https，没有发")
        who = self.label_for(host)
        self._pacer.wait(self.rpm(cfg))
        t0 = time.monotonic()
        try:
            resp = self._session.request(method, url, params=params, json=json, data=data, headers=headers,
                                         auth=auth, timeout=timeout, allow_redirects=False)
        except requests.RequestException as exc:
            msg = f"{sp(who)}连不上：{type(exc).__name__}"
            self._fail(msg)
            raise UpstreamError(msg) from None
        if 300 <= resp.status_code < 400:
            msg = f"{sp(who)}回了跳转（HTTP {resp.status_code}），没有跟过去"
            self._fail(msg)
            raise UpstreamError(msg)
        if resp.status_code >= 400 and resp.status_code not in accept:
            msg = self.http_error(resp)
            self._fail(msg)
            raise UpstreamError(msg)
        with self._status_lock:
            self.status.ok((time.monotonic() - t0) * 1000)
        return resp

    def label_for(self, host: str) -> str:
        """出错时怎么称呼对方。一家用了两个来源的（贵金属现货）按主机说是哪一个。"""
        return self.name

    def http_error(self, resp: requests.Response) -> str:
        """HTTP 错误码 → 一句话。子类可以按自家的错误格式补上原话。"""
        code = resp.status_code
        who = self.label_for((urlsplit(resp.url or "").hostname or "").lower())
        if code == 401:
            return f"{sp(who)}说密钥不对或没填（HTTP 401）"
        if code == 403:
            return f"{sp(who)}拒绝了（HTTP 403）：多半是套餐不含这份数据，或者地区限制"
        if code == 429:
            return f"{sp(who)}说请求太多（HTTP 429）：被限流了，过一阵再试"
        if code == 404:
            return f"{sp(who)}说没有这个（HTTP 404）"
        return f"{sp(who)}回了 HTTP {code}"

    def _fail(self, msg: str) -> None:
        with self._status_lock:
            self.status.fail(msg)

    def note_failure(self, msg: str) -> None:
        """接口回了 200、内容却是错误的（各家自己的错误码），由解析的代码记一笔。"""
        self._fail(msg)

    def upstream(self, msg: str) -> UpstreamError:
        """记一笔失败，返回一个 UpstreamError 给调用的代码 raise。"""
        self._fail(msg)
        return UpstreamError(msg)


# ------------------------------------------------------------ 代码换算 ----

def raw_code(text: str) -> str:
    """不是本软件代码写法的（^VIX、GC=F、EURUSD=X、XAUUSD …）原样用，但只许这些字符，免得拼进网址出事。"""
    text = (text or "").strip()
    if not _RAW_CODE.match(text):
        raise ProviderError(f"代码「{text[:20]}」里有不认识的字符")
    return text


def parse_canonical(text: str):
    """本软件的代码写法（600519.SH、00700.HK、AAPL.US）→ Symbol；不是这种写法的返回 None。"""
    t = (text or "").strip().upper()
    if not re.match(r"^[A-Z0-9.\-]+\.(SH|SZ|BJ|HK|US)$", t):
        return None
    try:
        return parse_symbol(t)
    except SymbolError:
        return None


def make_bars(provider: Provider, symbol: str, code: str, interval: str, rows: list, *, adjust: str,
              notes: list[str] | None = None, timezone: str = "UTC") -> dict:
    """统一的 K 线返回：ts 是这根开始的 unix 秒（UTC），按时间排好、去重。"""
    seen: dict[int, list] = {}
    for r in rows:
        ts, o, h, lo, c, v = r
        if None in (ts, o, h, lo, c):
            continue
        seen[int(ts)] = [int(ts), round(float(o), 6), round(float(h), 6), round(float(lo), 6), round(float(c), 6),
                         float(v or 0)]
    bars = [seen[k] for k in sorted(seen)]
    return {"source": provider.id, "source_name": provider.name, "symbol": symbol, "code": code,
            "interval": interval, "timezone": timezone, "adjust": adjust,
            "columns": ["ts", "open", "high", "low", "close", "volume"], "bars": bars, "notes": list(notes or [])}


def check_range(provider: Provider, interval: str, start: int, end: int, max_days: dict[str, int]) -> tuple[int, int]:
    """周期、起止时间的检查：周期要是这家支持的；一次最多取 max_days[周期] 天。"""
    if interval not in provider.intervals:
        raise ProviderError(f"{sp(provider.name)}的 K 线只有 {'、'.join(provider.intervals) or '（没有）'}")
    now = int(time.time())
    end = min(int(end or now), now + 86400)
    start = int(start or 0)
    limit = max_days.get(interval)
    if limit and end - start > limit * 86400:
        start = end - limit * 86400
    if start >= end:
        raise ProviderError("开始时间要早于结束时间")
    return start, end


@dataclass
class Quote:
    symbol: str
    code: str
    price: float | None
    prev_close: float | None = None
    change_pct: float | None = None
    time: float | None = None
    currency: str = ""
    name: str = ""
    extra: dict = field(default_factory=dict)

    def view(self) -> dict:
        out = {"symbol": self.symbol, "code": self.code, "price": self.price, "prev_close": self.prev_close,
               "change_pct": self.change_pct, "time": self.time, "currency": self.currency, "name": self.name}
        out.update(self.extra)
        return out
