"""看板「数据源」页上可以登记的数据源：保存启用状态、设置、密钥，把取数转给 `data/providers` 里的各家。

存在 `<数据目录>/market_sources.json`（权限 600，先写临时文件再换上去，和 aiprofile 一样）。给页面的东西里没有密钥，
只说填没填；换了密钥或设置，上次测试的结果作废。默认都不打开：打开以后才会往外取数（测试除外，测试是用户点的）。
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from ...data.http import DataError
from ...data.providers import INTERVALS, KINDS, Config, Provider, ProviderError, create_all
from ...data.providers.base import INTERVAL_SECONDS, UpstreamError, sp
from .watchlists import NotFound

STORE_NAME = "market_sources.json"
QUOTE_TTL = 30.0
BARS_TTL = {"1m": 30.0, "5m": 60.0, "15m": 120.0, "1h": 300.0, "1d": 600.0}
_CACHE_MAX = 200


# 助手的工具不替用户取这几家（按量收费的，取一次花一次钱；页面上用户自己点才取）
NO_ASSISTANT: dict[str, str] = {
    "databento": "Databento 按量收费，取一次花一次钱：助手不替你取，要看的话在看板「数据源」页自己点「试一下」",
    "futu": "富途的历史 K 线有额度（最近 7 天里每取一只新的股票占 1 个）：助手不替你用，要看的话在看板「数据源」页自己点「试一下」",
}


class ProviderInputError(ValueError):
    """设置填得不对、还没打开、这家不提供这种数据。"""


def _empty() -> dict:
    return {"enabled": False, "settings": {}, "secrets": {}, "last_test": None}


class Hub:
    def __init__(self, data_dir: Path, providers: list[Provider] | None = None):
        self.path = Path(data_dir) / STORE_NAME
        self.providers: dict[str, Provider] = {p.id: p for p in (providers if providers is not None else create_all())}
        self._lock = threading.Lock()
        self._state = self._load()
        self._cache: dict[tuple, tuple[float, object]] = {}

    # ------------------------------------------------------------ 存取 ----
    def _load(self) -> dict:
        try:
            raw = json.loads(self.path.read_text("utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            return {}                    # 坏了就当没有（页面上是都没打开），下次保存时重写
        out = {}
        for pid, e in (raw.get("providers") or {}).items() if isinstance(raw, dict) else ():
            if not isinstance(e, dict):
                continue
            out[pid] = {"enabled": bool(e.get("enabled")),
                        "settings": e.get("settings") if isinstance(e.get("settings"), dict) else {},
                        "secrets": {k: v for k, v in (e.get("secrets") or {}).items() if isinstance(v, str) and v}
                        if isinstance(e.get("secrets"), dict) else {},
                        "last_test": e.get("last_test") if isinstance(e.get("last_test"), dict) else None}
        return out

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "providers": self._state}, fh, ensure_ascii=False, indent=2)
        os.chmod(tmp, 0o600)                           # 临时文件若早已存在，创建时给的权限不会生效
        os.replace(tmp, self.path)

    def provider(self, pid: str) -> Provider:
        p = self.providers.get(pid)
        if p is None:
            raise NotFound(f"没有叫 {pid[:40]} 的数据源")
        return p

    def _entry(self, pid: str) -> dict:
        return self._state.get(pid) or _empty()

    def config(self, pid: str) -> Config:
        p = self.provider(pid)
        with self._lock:
            e = self._entry(pid)
            return Config(p, dict(e["settings"]), dict(e["secrets"]))

    # ------------------------------------------------------------ 给页面看的 ----
    def view(self, pid: str) -> dict:
        p = self.provider(pid)
        with self._lock:
            e = self._entry(pid)
            settings = {f.id: e["settings"].get(f.id, f.default) for f in p.fields if f.kind != "secret"}
            secrets_set = {f.id: bool(e["secrets"].get(f.id)) for f in p.fields if f.kind == "secret"}
            last_test = dict(e["last_test"]) if e.get("last_test") else None
            enabled = e["enabled"]
        missing = [f.label for f in p.fields if f.required and
                   not (secrets_set.get(f.id) if f.kind == "secret" else str(settings.get(f.id) or "").strip())]
        reason = p.unavailable()
        out = p.describe()
        out.update({"kind_label": KINDS.get(p.kind, p.kind), "enabled": enabled, "settings": settings,
                    "secrets_set": secrets_set, "missing": missing, "unavailable": reason,
                    "ready": enabled and not reason and not missing, "status": p.status.view(), "last_test": last_test})
        return out

    def overview(self) -> dict:
        return {"providers": [self.view(pid) for pid in self.providers], "kinds": KINDS, "intervals": list(INTERVALS),
                "note": "这里的数据源默认都关着，打开以后才会去取；密钥只存在这台电脑上，保存以后不再显示，只发往那一家自己的主机。"}

    # ------------------------------------------------------------ 改设置 ----
    def update(self, pid: str, enabled: bool | None = None, settings: dict | None = None,
               secrets: dict | None = None, clear: list[str] | None = None) -> dict:
        p = self.provider(pid)
        fields = {f.id: f for f in p.fields}
        with self._lock:
            e = json.loads(json.dumps(self._entry(pid)))          # 先在副本上改，校验都过了才换上
            changed = False
            for key, value in (settings or {}).items():
                f = fields.get(key)
                if f is None or f.kind == "secret":
                    raise ProviderInputError(f"{sp(p.name)}没有「{str(key)[:30]}」这项设置")
                try:
                    e["settings"][key] = f.clean(value)
                except ValueError as exc:
                    raise ProviderInputError(str(exc)) from None
                changed = True
            for key, value in (secrets or {}).items():
                f = fields.get(key)
                if f is None or f.kind != "secret":
                    raise ProviderInputError(f"{sp(p.name)}没有「{str(key)[:30]}」这项密钥")
                text = str(value if value is not None else "").strip()
                if not text:
                    continue                                       # 空着就是不改（页面上密钥框保存后是空的）
                if len(text) > f.max_length or any(ch.isspace() for ch in text) or not text.isprintable():
                    raise ProviderInputError(f"「{f.label}」的格式不对：不能有空格、换行，最长 {f.max_length} 个字")
                e["secrets"][key] = text
                changed = True
            for key in clear or []:
                if key not in fields:
                    raise ProviderInputError(f"{sp(p.name)}没有「{str(key)[:30]}」这一项")
                e["secrets"].pop(key, None)
                e["settings"].pop(key, None)
                changed = True
            if enabled is not None:
                if enabled and p.unavailable():
                    raise ProviderInputError(f"{sp(p.name)}在这台电脑上用不了：{p.unavailable()}")
                e["enabled"] = bool(enabled)
            if changed:
                e["last_test"] = None                              # 换了密钥或设置，上次的测试不算数了
                self._drop_cache(pid)
            self._state[pid] = e
            self._save()
        if changed or enabled is False:
            p.release()                                            # 本机程序：停掉工作进程，下次按新设置连
        return self.view(pid)

    # ------------------------------------------------------------ 测试和取数 ----
    def test(self, pid: str) -> dict:
        p = self.provider(pid)
        reason = p.unavailable()
        if reason:
            raise ProviderInputError(f"{sp(p.name)}在这台电脑上用不了：{reason}")
        missing = self.view(pid)["missing"]
        if missing:                                        # 没填全就不发请求，也不记一条"测试没通过"
            raise ProviderInputError(f"{sp(p.name)}还缺「{'」「'.join(missing)}」：先填好、保存，再测试")
        cfg = self.config(pid)
        t0 = time.time()
        try:
            result = dict(p.test(cfg))
            result.setdefault("ok", True)
        except ProviderError as exc:
            result = {"ok": False, "message": str(exc)}
        except Exception as exc:  # noqa: BLE001 —— 本机程序的包可能抛任何东西；测试要给个说法，不能 500
            result = {"ok": False, "message": f"{sp(p.name)}测试时出错：{type(exc).__name__}"}
        record = {"at": t0, "ok": bool(result.get("ok")), "partial": bool(result.get("partial")),
                  "message": str(result.get("message") or "")[:500]}
        with self._lock:
            e = json.loads(json.dumps(self._entry(pid)))
            e["last_test"] = record
            self._state[pid] = e
            self._save()
        return {**result, "provider": self.view(pid)}

    def _ready(self, pid: str) -> tuple[Provider, Config]:
        p = self.provider(pid)
        view = self.view(pid)
        if view["unavailable"]:
            raise ProviderInputError(f"{sp(p.name)}在这台电脑上用不了：{view['unavailable']}")
        if not view["enabled"]:
            raise ProviderInputError(f"{sp(p.name)}还没打开：在看板「数据源」页把它打开")
        if view["missing"]:
            raise ProviderInputError(f"{sp(p.name)}还缺「{'」「'.join(view['missing'])}」：在数据源页填上")
        return p, self.config(pid)

    def quote(self, pid: str, symbols: list[str]) -> dict:
        p, cfg = self._ready(pid)
        if not p.quotes:
            raise ProviderInputError(f"{sp(p.name)}不提供报价")
        symbols = [s.strip() for s in symbols if s and s.strip()]
        if not symbols:
            raise ProviderInputError("要给至少一个代码")
        key = (pid, "quote", tuple(symbols))
        return self._cached(key, QUOTE_TTL, lambda: {"source": pid, "quotes": p.quote(cfg, symbols)})

    def bars(self, pid: str, symbol: str, interval: str, start: int | None = None, end: int | None = None,
             count: int | None = None) -> dict:
        p, cfg = self._ready(pid)
        if interval not in INTERVALS:
            raise ProviderInputError(f"周期只能是 {'、'.join(INTERVALS)}")
        if interval not in p.intervals:
            raise ProviderInputError(f"{sp(p.name)}的 K 线只有 {'、'.join(p.intervals) or '（没有）'}")
        end = int(end or time.time())
        if not start:
            # 没给开始时间：按根数往前推。分钟级按一天 24 小时算（交易时间短的市场实际会少一些），日线按一周 5 个交易日
            span = INTERVAL_SECONDS[interval] * int(count or 300)
            start = end - (span * 7 // 5 if interval == "1d" else span)
        key = (pid, "bars", symbol.strip(), interval, int(start) // 60, end // 60)
        return self._cached(key, BARS_TTL[interval], lambda: p.bars(cfg, symbol.strip(), interval, int(start), end))

    def call(self, pid: str, method: str, *args) -> object:
        """各家自己特有的取数（CoinGecko 的排名、历史）。"""
        p, cfg = self._ready(pid)
        fn = getattr(p, method, None)
        if fn is None:
            raise ProviderInputError(f"{sp(p.name)}没有这种数据")
        key = (pid, method, args)
        return self._cached(key, QUOTE_TTL, lambda: fn(cfg, *args))

    def _cached(self, key: tuple, ttl: float, fn):
        now = time.monotonic()
        with self._lock:
            hit = self._cache.get(key)
            if hit and hit[0] > now:
                return hit[1]
        try:
            value = fn()
        except UpstreamError as exc:
            raise DataError(str(exc)) from None
        except ProviderError as exc:
            raise ProviderInputError(str(exc)) from None
        with self._lock:
            self._cache[key] = (now + ttl, value)
            if len(self._cache) > _CACHE_MAX:
                for k in sorted(self._cache, key=lambda k: self._cache[k][0])[: len(self._cache) - _CACHE_MAX]:
                    self._cache.pop(k, None)
        return value

    def _drop_cache(self, pid: str) -> None:
        for k in [k for k in self._cache if k[0] == pid]:
            self._cache.pop(k, None)

    def close(self) -> None:
        for p in self.providers.values():
            closer = getattr(p, "close", None)
            if callable(closer):
                try:
                    closer()
                except Exception:  # noqa: BLE001 —— 关闭时尽量都关掉
                    pass
