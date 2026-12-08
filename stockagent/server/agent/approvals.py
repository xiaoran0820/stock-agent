"""批准卡片：一次要先问用户的工具调用，等用户点"批准 / 拒绝 / 这次对话都允许"。

一轮对话在后台线程里跑；要问的时候这个线程停在 wait() 上，用户在页面上点了以后由接口线程 decide() 叫醒。
等的时候用户点了停止、或者超时，都算没做（被打断 / 过期），结果照实交给模型。
服务重启时还在等的卡片记成过期（那一轮的线程已经不在了）。

外部 AI（MCP，工具目录的 `mcp.set_approver`）要调会改东西的工具时也在这里等：conversation_id 记成 EXTERNAL，
页面上单独列出来；只能批准或拒绝这一次，没有"都允许"。
"""

from __future__ import annotations

import threading
import time

from ...store import new_id
from .db import AgentDB, dumps, loads
from .policy import rememberable

EXTERNAL = "external"           # 外部 AI 的请求不属于哪段对话
MAX_ARGS_CHARS = 4000
WAIT_SECONDS = 10 * 60          # 对话里等用户批准最多多久
BACKGROUND_WAIT_SECONDS = 30 * 60   # Bot 在后台运行时等批准最多多久（没人回应就记为没做）
DECISIONS = ("allow", "deny", "allow_conversation")
STATES = ("waiting", "allowed", "denied", "expired", "interrupted")
STATE_TEXT = {
    "allowed": "用户批准了这一步，已经执行。",
    "denied": "用户拒绝了这一步，没有执行。",
    "expired": "等用户批准超时了，这一步没有执行。",
    "interrupted": "用户停止了这一轮，这一步没有执行。",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, turn_id TEXT NOT NULL DEFAULT '', tool TEXT NOT NULL,
    title TEXT NOT NULL, args TEXT NOT NULL, risks TEXT NOT NULL, state TEXT NOT NULL, decision TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '', message_id INTEGER, created_at REAL NOT NULL, decided_at REAL,
    code TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS idx_approvals_conv ON approvals(conversation_id, created_at);
CREATE TABLE IF NOT EXISTS allowances (
    id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, tool TEXT NOT NULL, risks TEXT NOT NULL, created_at REAL NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS idx_allowances ON allowances(conversation_id, tool, risks);
"""


class ApprovalError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _args_text(args: dict) -> str:
    """参数存成 JSON；太长的存一段预览（截断的 JSON 读不回来），要跑的代码另存一列，不截。"""
    text = dumps(args)
    return text if len(text) <= MAX_ARGS_CHARS else dumps({"预览": text[:MAX_ARGS_CHARS] + "…"})


def _public(row: dict | None) -> dict | None:
    if row is None:
        return None
    external = row["conversation_id"] == EXTERNAL
    return {"id": row["id"], "conversation_id": row["conversation_id"], "turn_id": row["turn_id"], "tool": row["tool"],
            "title": row["title"], "args": loads(row["args"], {}), "risks": loads(row["risks"], []),
            "state": row["state"], "decision": row["decision"], "reason": row["reason"],
            "message_id": row["message_id"], "created_at": row["created_at"], "decided_at": row["decided_at"],
            "code": row.get("code") or "", "external": external,
            "rememberable": rememberable(loads(row["risks"], [])) and not external}


class Approvals:
    def __init__(self, db: AgentDB) -> None:
        self.db = db
        db.script(SCHEMA)
        self._events: dict[str, threading.Event] = {}
        self._lock = threading.Lock()
        db.run("UPDATE approvals SET state='expired', decided_at=? WHERE state='waiting'", (time.time(),))

    # ---------------------------------------------------------------- 卡片 ----
    def request(self, conversation_id: str, turn_id: str, tool: str, title: str, args: dict, risk: list[str],
                code: str = "") -> dict:
        aid = new_id()
        self.db.run("INSERT INTO approvals(id, conversation_id, turn_id, tool, title, args, risks, state, created_at, code) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (aid, conversation_id, str(turn_id or ""), tool, title[:200], _args_text(args), dumps(risk),
                     "waiting", time.time(), code or ""))
        with self._lock:
            self._events[aid] = threading.Event()
        return self.get(aid)  # type: ignore[return-value]

    def attach_message(self, aid: str, message_id: int | None) -> None:
        if message_id is not None:
            self.db.run("UPDATE approvals SET message_id=? WHERE id=?", (int(message_id), aid))

    def get(self, aid: str) -> dict | None:
        return _public(self.db.one("SELECT * FROM approvals WHERE id=?", (aid,)))

    def list(self, conversation_id: str, limit: int = 100) -> list[dict]:
        rows = self.db.all("SELECT * FROM approvals WHERE conversation_id=? ORDER BY created_at DESC LIMIT ?",
                           (conversation_id, limit))
        return [_public(r) for r in rows]  # type: ignore[misc]

    def waiting(self, conversation_id: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM approvals WHERE state='waiting'", ()
        if conversation_id:
            sql, args = sql + " AND conversation_id=?", (conversation_id,)
        return [_public(r) for r in self.db.all(sql + " ORDER BY created_at", args)]  # type: ignore[misc]

    def wait(self, aid: str, stop: threading.Event | None, timeout: float) -> str:
        """等用户的决定，返回最终状态（allowed / denied / expired / interrupted）。"""
        with self._lock:
            event = self._events.get(aid)
        deadline = time.monotonic() + max(0.0, timeout)
        try:
            while event is not None and not event.is_set():
                if stop is not None and stop.is_set():
                    self._close(aid, "interrupted")
                    break
                left = deadline - time.monotonic()
                if left <= 0:
                    self._close(aid, "expired")
                    break
                event.wait(min(0.2, left))
        finally:
            with self._lock:
                self._events.pop(aid, None)
        row = self.get(aid)
        return row["state"] if row else "expired"

    def _close(self, aid: str, state: str) -> None:
        self.db.run("UPDATE approvals SET state=?, decided_at=? WHERE id=? AND state='waiting'", (state, time.time(), aid))

    def decide(self, aid: str, decision: str, reason: str = "") -> dict:
        """用户点了卡片上的按钮。卡片已经不在等了（过期、被打断、点过了）时报 409。"""
        if decision not in DECISIONS:
            raise ApprovalError("decision 只能是 allow / deny / allow_conversation")
        row = self.get(aid)
        if row is None:
            raise ApprovalError("没有这张批准卡片", 404)
        if decision == "allow_conversation" and not row["rememberable"]:
            what = "、".join(n for k, n in (("code", "运行代码"), ("delete", "删除")) if k in row["risks"]) or "这一步"
            raise ApprovalError("外部 AI 的请求只能一次一批" if row["external"]
                                else f"{what}每次都要单独批准，不能整段对话都允许")
        state = "denied" if decision == "deny" else "allowed"
        changed = self.db.run("UPDATE approvals SET state=?, decision=?, reason=?, decided_at=? "
                              "WHERE id=? AND state='waiting'", (state, decision, str(reason or "")[:500], time.time(), aid))
        if not changed:
            raise ApprovalError("这张卡片已经不在等你决定了（可能已过期、已处理，或者那一轮被停止了）", 409)
        if decision == "allow_conversation":
            self.remember(row["conversation_id"], row["tool"], row["risks"])
        with self._lock:
            event = self._events.get(aid)
        if event is not None:
            event.set()
        return self.get(aid)  # type: ignore[return-value]

    # ------------------------------------------------------ 这次对话都允许 ----
    def remember(self, conversation_id: str, tool: str, risk: list[str]) -> None:
        if not rememberable(risk):
            return
        self.db.run("INSERT OR IGNORE INTO allowances VALUES (?,?,?,?,?)",
                    (new_id(), conversation_id, tool, dumps(sorted(risk)), time.time()))

    def allows(self, conversation_id: str, tool: str, risk: list[str]) -> bool:
        if not rememberable(risk):
            return False
        return self.db.one("SELECT 1 AS x FROM allowances WHERE conversation_id=? AND tool=? AND risks=?",
                           (conversation_id, tool, dumps(sorted(risk)))) is not None

    def allowances(self, conversation_id: str) -> list[dict]:
        rows = self.db.all("SELECT * FROM allowances WHERE conversation_id=? ORDER BY created_at", (conversation_id,))
        return [{"id": r["id"], "tool": r["tool"], "risks": loads(r["risks"], []), "created_at": r["created_at"]}
                for r in rows]

    def revoke(self, conversation_id: str, allowance_id: str) -> bool:
        return self.db.run("DELETE FROM allowances WHERE id=? AND conversation_id=?", (allowance_id, conversation_id)) > 0

    def clear(self, conversation_id: str) -> None:
        """权限调严、对话被删时：之前点过的"都允许"一并作废。"""
        self.db.run("DELETE FROM allowances WHERE conversation_id=?", (conversation_id,))

    def forget(self, conversation_id: str) -> None:
        self.clear(conversation_id)
        self.db.run("DELETE FROM approvals WHERE conversation_id=?", (conversation_id,))
