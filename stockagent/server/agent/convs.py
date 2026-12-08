"""每段对话自己的设置：权限档、计划模式、用哪个模型、思考强度。没单独设过的取全局默认。"""

from __future__ import annotations

import time

from .db import AgentDB, dumps, loads
from .policy import DEFAULT_LEVEL, LEVELS, normalize_level

SCHEMA = """
CREATE TABLE IF NOT EXISTS conv_settings (conversation_id TEXT PRIMARY KEY, data TEXT NOT NULL, updated_at REAL NOT NULL);
"""
THINKING = ("", "off", "low", "medium", "high")     # 空 = 用服务商的默认
MAX_MODEL = 120


class ConvError(ValueError):
    pass


class ConvSettings:
    def __init__(self, db: AgentDB) -> None:
        self.db = db
        db.script(SCHEMA)

    def defaults(self) -> dict:
        return {"permission": normalize_level(self.db.get("default_permission", DEFAULT_LEVEL)),
                "plan_mode": False, "model": "", "thinking": ""}

    def set_default_permission(self, level: str) -> None:
        if level not in LEVELS:
            raise ConvError("权限档只能是 read_only / auto / full")
        self.db.put("default_permission", level)

    def get(self, conversation_id: str) -> dict:
        row = self.db.one("SELECT data FROM conv_settings WHERE conversation_id=?", (str(conversation_id),))
        saved = loads(row["data"], {}) if row else {}
        out = self.defaults()
        for key in out:
            if key in saved:
                out[key] = saved[key]
        out["permission"] = normalize_level(out["permission"])
        out["plan_mode"] = bool(out["plan_mode"])
        return out

    def update(self, conversation_id: str, changes: dict) -> tuple[dict, dict]:
        """改几项，返回 (改之前, 改之后)。"""
        before = self.get(conversation_id)
        after = dict(before)
        if "permission" in changes:
            if changes["permission"] not in LEVELS:
                raise ConvError("权限档只能是 read_only / auto / full")
            after["permission"] = changes["permission"]
        if "plan_mode" in changes:
            if not isinstance(changes["plan_mode"], bool):
                raise ConvError("plan_mode 只能是 true / false")
            after["plan_mode"] = changes["plan_mode"]
        if "model" in changes:
            model = str(changes["model"] or "").strip()
            if len(model) > MAX_MODEL or any(ch.isspace() or ord(ch) < 32 for ch in model):
                raise ConvError("模型名称里不能有空格或换行")
            after["model"] = model
        if "thinking" in changes:
            if changes["thinking"] not in THINKING:
                raise ConvError("思考强度只能是 off / low / medium / high，或者留空用默认")
            after["thinking"] = changes["thinking"]
        self.db.run("INSERT INTO conv_settings VALUES (?,?,?) ON CONFLICT(conversation_id) "
                    "DO UPDATE SET data=excluded.data, updated_at=excluded.updated_at",
                    (str(conversation_id), dumps(after), time.time()))
        return before, after

    def copy(self, source: str, target: str) -> None:
        row = self.db.one("SELECT data FROM conv_settings WHERE conversation_id=?", (str(source),))
        if row:
            self.db.run("INSERT OR REPLACE INTO conv_settings VALUES (?,?,?)", (str(target), row["data"], time.time()))

    def forget(self, conversation_id: str) -> None:
        self.db.run("DELETE FROM conv_settings WHERE conversation_id=?", (str(conversation_id),))
