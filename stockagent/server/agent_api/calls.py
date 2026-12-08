"""调用记录（终端版方案 5.8）：助手和外部 AI 每调一次工具记一条（开始、用时、来源、工具、结果摘要），留 30 天。

存在自己的库 `data/agent_api.db`，和用户的数据（自选股、对话……）分开，不碰 `store.py`。

谁来记：
- 外部 AI（MCP）：`mcp.py` 在入口记，来源 external，客户端取请求的 User-Agent。
- 助手：`tools.execute` 每执行一次就通知这里（`tools.set_call_observer`），来源 assistant。
  上层自己记的（比如助手模块用 `record_run` 包住一次调用），里面那层 `tools.execute` 不再重复记。

参考：TalyxTerminal 的 docs/architecture.md（"Call records are separate from business state…kept for 30 days"）。
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable

from ... import tools as legacy

RETENTION_DAYS = 30
MAX_ROWS = 50_000               # 30 天里再多也只留这么多条（防止某个外部客户端狂调把库撑大）
PRUNE_EVERY = 300.0             # 最多每 5 分钟清一次过期的
SUMMARY_CHARS = 160
ARGS_CHARS = 300
ORIGINS = ("assistant", "external")

SCHEMA = """
CREATE TABLE IF NOT EXISTS calls (
    id TEXT PRIMARY KEY,
    at REAL NOT NULL,
    origin TEXT NOT NULL,
    client TEXT NOT NULL DEFAULT '',
    tool TEXT NOT NULL,
    effects TEXT NOT NULL,
    ok INTEGER NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    args TEXT NOT NULL DEFAULT '',
    ms INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS calls_at ON calls(at);
"""


def _clip(text: str, n: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[:n - 1] + "…"


def summarize(tool: str, args: Any, result: legacy.ToolResult | None, error: str | None = None) -> str:
    """结果摘要：出错时是错误信息；成功时是"做了什么 · 结果多长"。"""
    if error is None and result is not None and result.is_error:
        error = str((result.data or {}).get("error") or "出错")
    if error is not None:
        return _clip(error, SUMMARY_CHARS)
    try:
        what = legacy.describe_call(tool, args if isinstance(args, dict) else {})
    except Exception:  # noqa: BLE001 - 摘要出错不影响记录
        what = tool
    size = len(result.text()) if result is not None else 0
    return _clip(f"{what} · {size} 字符", SUMMARY_CHARS)


class CallLog:
    def __init__(self, path: Path | str) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            if self.path != ":memory:":
                self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(SCHEMA)
            self._db.commit()
        self._pruned = 0.0

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def add(self, *, origin: str, tool: str, effects: list[str], ok: bool, summary: str, args: Any = None,
            ms: float = 0.0, client: str = "", at: float | None = None) -> str:
        cid = uuid.uuid4().hex[:12]
        try:
            args_text = json.dumps(args, ensure_ascii=False, separators=(",", ":"), default=str) if args else ""
        except (TypeError, ValueError):
            args_text = str(args)
        now = time.time()
        with self._lock:
            self._db.execute("INSERT INTO calls VALUES (?,?,?,?,?,?,?,?,?,?)",
                             (cid, at if at is not None else now, origin if origin in ORIGINS else "external",
                              _clip(client, 80), tool[:80], json.dumps(list(effects)), 1 if ok else 0,
                              _clip(summary, SUMMARY_CHARS), _clip(args_text, ARGS_CHARS), int(round(ms))))
            if now - self._pruned >= PRUNE_EVERY:
                self._prune(now)
            self._db.commit()
        return cid

    def _prune(self, now: float) -> None:
        self._db.execute("DELETE FROM calls WHERE at < ?", (now - RETENTION_DAYS * 86400,))
        self._db.execute("DELETE FROM calls WHERE id NOT IN (SELECT id FROM calls ORDER BY at DESC LIMIT ?)", (MAX_ROWS,))
        self._pruned = now

    def prune(self, now: float | None = None) -> None:
        with self._lock:
            self._prune(now if now is not None else time.time())
            self._db.commit()

    def list(self, limit: int = 100, origin: str | None = None, tool: str | None = None) -> list[dict]:
        sql, params = "SELECT * FROM calls", []
        where = []
        if origin:
            where.append("origin = ?")
            params.append(origin)
        if tool:
            where.append("tool = ?")
            params.append(tool)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY at DESC LIMIT ?"
        params.append(int(limit))
        cutoff = time.time() - RETENTION_DAYS * 86400
        with self._lock:
            rows = self._db.execute(sql, params).fetchall()
        return [{"id": r["id"], "at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(r["at"])) + _tz(r["at"]),
                 "origin": r["origin"], "client": r["client"], "tool": r["tool"], "effects": json.loads(r["effects"]),
                 "ok": bool(r["ok"]), "summary": r["summary"], "args": r["args"], "ms": r["ms"]}
                for r in rows if r["at"] >= cutoff]


def _tz(ts: float) -> str:
    off = time.localtime(ts).tm_gmtoff or 0
    sign = "+" if off >= 0 else "-"
    off = abs(off)
    return f"{sign}{off // 3600:02d}:{off % 3600 // 60:02d}"


# ---- 现在用哪一份记录（服务起来时由 agent_api.register 设置）----------------------------

_log: CallLog | None = None
_effects_of: Callable[[str], list[str]] = lambda name: ["write"]


def install(log: CallLog | None, effects_of: Callable[[str], list[str]] | None = None) -> None:
    global _log, _effects_of
    _log = log
    if effects_of is not None:
        _effects_of = effects_of


def current() -> CallLog | None:
    return _log


def record(*, origin: str, tool: str, effects: list[str], args: Any, result: legacy.ToolResult | None,
           ms: float, client: str = "", error: str | None = None) -> None:
    log = _log
    if log is None:
        return
    ok = error is None and result is not None and not result.is_error
    try:
        log.add(origin=origin, tool=tool, effects=effects, ok=ok, summary=summarize(tool, args, result, error),
                args=args, ms=ms, client=client)
    except sqlite3.Error:
        pass                                    # 记不下来不能影响调用本身


def record_run(origin: str, tool: str, effects: list[str], args: Any, fn: Callable[[], legacy.ToolResult],
               client: str = "") -> legacy.ToolResult:
    """执行 fn()（一次工具调用，返回 ToolResult）并记一条。里面经过 tools.execute 的那层不再重复记。
    给助手模块（server/agent 的 AgentService.run_tool）用：module 工具不经过 tools.execute，靠这里才记得到。"""
    t0 = time.perf_counter()
    result: legacy.ToolResult | None = None
    error: str | None = None
    try:
        with legacy.call_observer_paused():
            result = fn()
        return result
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        record(origin=origin, tool=tool, effects=effects, args=args, result=result,
               ms=(time.perf_counter() - t0) * 1000, client=client, error=error)


def observe_assistant(name: str, args: Any, result: legacy.ToolResult, ms: float) -> None:
    """`tools.execute` 的通知：助手的一次调用。"""
    record(origin="assistant", tool=name, effects=_effects_of(name), args=args, result=result, ms=ms)


@contextmanager
def paused():
    with legacy.call_observer_paused():
        yield
