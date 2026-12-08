"""助手在一轮对话里对本机数据做的改动：逐次记下来，可以按轮撤销、重做。

一轮 = 用户的一条消息和它引出的全部回答（turn_id 是那条用户消息的 id）。每次成功的写 / 删操作记一条：
改了哪些东西（objects）、撤销和重做要用的数据（data）、能不能撤销（undoable）。

撤销一轮时连带撤掉之后各轮对同一个东西的改动（不然撤完的状态和之后的记录对不上，做法取自 TalyxTerminal 的
changes.py）；全部倒着撤。重做只重做这一轮被撤掉的那几条。做不到撤销的（往外发出去的通知、模块没给撤销钩子的写操作）
记成 undoable=0，页面上标出来。

谁能撤：
- 自选股（update_watchlist）：执行前后比对自选股，撤销 = 加的删掉、删的加回来（加回来的排在最后）。
- 助手自己的数据（记忆、知识库、Bot……）：各部分用 register(kind, undo, redo) 登记，工具结果里带 `_change` 交给这里。
- 别的模块的写操作：工具 dict 里带了 undo / redo 的，撤销时调用它们。
"""

from __future__ import annotations

import time
from typing import Any, Callable

from .db import AgentDB, dumps, loads

SCHEMA = """
CREATE TABLE IF NOT EXISTS changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT NOT NULL, turn_id TEXT NOT NULL, call_id TEXT NOT NULL,
    tool TEXT NOT NULL, title TEXT NOT NULL, objects TEXT NOT NULL, data TEXT NOT NULL, undoable INTEGER NOT NULL,
    state TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS idx_changes_conv ON changes(conversation_id, id);
"""

Handler = Callable[[dict], None]


class ChangeError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _public(row: dict) -> dict:
    return {"id": row["id"], "turn_id": row["turn_id"], "tool": row["tool"], "title": row["title"],
            "objects": loads(row["objects"], []), "undoable": bool(row["undoable"]), "state": row["state"],
            "note": row["note"], "created_at": row["created_at"]}


class Changes:
    def __init__(self, db: AgentDB) -> None:
        self.db = db
        db.script(SCHEMA)
        self._kinds: dict[str, tuple[Handler, Handler]] = {}
        self._module_hooks: Callable[[str], tuple[Callable | None, Callable | None]] = lambda name: (None, None)

    def register(self, kind: str, undo: Handler, redo: Handler) -> None:
        self._kinds[kind] = (undo, redo)

    def use_module_hooks(self, lookup: Callable[[str], tuple[Callable | None, Callable | None]]) -> None:
        """撤销别的模块的改动时，按工具名找到它的 undo / redo。"""
        self._module_hooks = lookup

    # ------------------------------------------------------------------ 记 ----
    def record(self, conversation_id: str, turn_id: str, call_id: str, tool: str, title: str,
               objects: list[str], data: dict, undoable: bool, note: str = "") -> dict:
        rid = self.db.insert(
            "INSERT INTO changes(conversation_id, turn_id, call_id, tool, title, objects, data, undoable, state, note, "
            "created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (str(conversation_id), str(turn_id or ""), call_id, tool, title[:200], dumps(sorted(set(objects))),
             dumps(data), 1 if undoable else 0, "done", note[:300], time.time()))
        return self.get(rid)  # type: ignore[return-value]

    def get(self, rid: int) -> dict | None:
        row = self.db.one("SELECT * FROM changes WHERE id=?", (rid,))
        return _public(row) if row else None

    def list(self, conversation_id: str, turn_id: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM changes WHERE conversation_id=?", (str(conversation_id),)
        if turn_id is not None:
            sql, args = sql + " AND turn_id=?", args + (str(turn_id),)
        return [_public(r) for r in self.db.all(sql + " ORDER BY id", args)]

    def turns(self, conversation_id: str) -> dict[str, dict]:
        """每一轮的改动概况：{turn_id: {count, undoable, undone, not_undoable}}。页面在用户消息旁边显示撤销按钮用。"""
        out: dict[str, dict] = {}
        for row in self.list(conversation_id):
            item = out.setdefault(row["turn_id"], {"count": 0, "undoable": 0, "undone": 0, "not_undoable": 0})
            item["count"] += 1
            if not row["undoable"]:
                item["not_undoable"] += 1
            elif row["state"] == "undone":
                item["undone"] += 1
            else:
                item["undoable"] += 1
        return out

    def created_here(self, conversation_id: str, obj: str) -> bool:
        """这段对话自己建的东西（建了以后没撤销）：自动档里删它不用问。"""
        for row in self.db.all("SELECT objects, data FROM changes WHERE conversation_id=? AND state='done'",
                               (str(conversation_id),)):
            if obj in loads(row["objects"], []) and loads(row["data"], {}).get("op") == "create":
                return True
        return False

    # ---------------------------------------------------------------- 撤销 ----
    def _apply(self, row: dict, direction: str) -> None:
        data = loads(row["data"], {})
        kind = data.get("kind")
        if kind == "module":
            undo, redo = self._module_hooks(row["tool"])
            fn = undo if direction == "undo" else redo
            if fn is None:
                raise ChangeError(f"「{row['title']}」所在的模块现在没有提供撤销", 409)
            fn(data.get("args") or {}, data.get("result"))
            return
        handlers = self._kinds.get(str(kind))
        if handlers is None:
            raise ChangeError(f"「{row['title']}」做不到撤销", 409)
        (handlers[0] if direction == "undo" else handlers[1])(data)

    def undo_turn(self, conversation_id: str, turn_id: str) -> dict:
        rows = self.db.all("SELECT * FROM changes WHERE conversation_id=? ORDER BY id", (str(conversation_id),))
        mine = [r for r in rows if r["turn_id"] == str(turn_id) and r["state"] == "done"]
        if not mine:
            raise ChangeError("这一轮没有可以撤销的改动", 409)
        touched = {o for r in mine for o in loads(r["objects"], [])}
        first = min(r["id"] for r in mine)
        later = [r for r in rows if r["id"] > first and r["turn_id"] != str(turn_id) and r["state"] == "done"
                 and touched & set(loads(r["objects"], []))]
        todo = sorted(mine + later, key=lambda r: -r["id"])      # 倒着撤
        skipped = [r for r in todo if not r["undoable"]]
        done, failed = [], []
        for row in todo:
            if not row["undoable"]:
                continue
            try:
                self._apply(row, "undo")
            except Exception as exc:                            # noqa: BLE001 —— 一条撤不了，别的照撤，结果里写明
                failed.append({"id": row["id"], "title": row["title"], "error": str(exc)[:200]})
                continue
            self.db.run("UPDATE changes SET state='undone' WHERE id=?", (row["id"],))
            done.append(row["id"])
        return {"undone": len(done), "also_later": len([r for r in later if r["id"] in done]),
                "not_undoable": [{"id": r["id"], "title": r["title"]} for r in skipped], "failed": failed}

    def redo_turn(self, conversation_id: str, turn_id: str) -> dict:
        rows = self.db.all("SELECT * FROM changes WHERE conversation_id=? AND turn_id=? AND state='undone' ORDER BY id",
                           (str(conversation_id), str(turn_id)))
        if not rows:
            raise ChangeError("这一轮没有撤销过的改动可以重做", 409)
        done, failed = [], []
        for row in rows:
            try:
                self._apply(row, "redo")
            except Exception as exc:                            # noqa: BLE001
                failed.append({"id": row["id"], "title": row["title"], "error": str(exc)[:200]})
                continue
            self.db.run("UPDATE changes SET state='done' WHERE id=?", (row["id"],))
            done.append(row["id"])
        return {"redone": len(done), "failed": failed}

    def undo_after(self, conversation_id: str, turn_ids: list[str]) -> dict:
        """"从这里改"：把这些轮（从那条消息起往后）的改动全部倒着撤掉。"""
        wanted = {str(t) for t in turn_ids}
        rows = self.db.all("SELECT * FROM changes WHERE conversation_id=? AND state='done' ORDER BY id DESC",
                           (str(conversation_id),))
        done, skipped, failed = 0, [], []
        for row in rows:
            if row["turn_id"] not in wanted:
                continue
            if not row["undoable"]:
                skipped.append({"id": row["id"], "title": row["title"]})
                continue
            try:
                self._apply(row, "undo")
            except Exception as exc:                            # noqa: BLE001
                failed.append({"id": row["id"], "title": row["title"], "error": str(exc)[:200]})
                continue
            self.db.run("UPDATE changes SET state='undone' WHERE id=?", (row["id"],))
            done += 1
        return {"undone": done, "not_undoable": skipped, "failed": failed}

    def forget(self, conversation_id: str) -> None:
        self.db.run("DELETE FROM changes WHERE conversation_id=?", (str(conversation_id),))


# ------------------------------------------------------------ 自选股的改动 ----

def watchlist_diff(before: list[dict], after: list[dict]) -> dict:
    """执行前后的自选股 → 加了哪些、删了哪些（整行留着，撤销时加回去要用）。"""
    old = {w["symbol"]: w for w in before}
    new = {w["symbol"]: w for w in after}
    return {"kind": "watchlist", "added": [new[s] for s in new if s not in old],
            "removed": [old[s] for s in old if s not in new]}


def watchlist_handlers(store: Any) -> tuple[Handler, Handler]:
    def undo(data: dict) -> None:
        for row in data.get("added") or []:
            store.watchlist_remove(row["symbol"])
        for row in data.get("removed") or []:
            store.watchlist_add(row["symbol"], row["name"], row["market"], row.get("kind") or "stock")

    def redo(data: dict) -> None:
        for row in data.get("removed") or []:
            store.watchlist_remove(row["symbol"])
        for row in data.get("added") or []:
            store.watchlist_add(row["symbol"], row["name"], row["market"], row.get("kind") or "stock")

    return undo, redo
