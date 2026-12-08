"""助手模块自己的库：数据目录下的 agent.db。各部分（批准、改动、账本、Bot……）各建各的表。"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

FILE_NAME = "agent.db"


class AgentDB:
    def __init__(self, path: Path | str) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        if self.path != ":memory:":
            try:                                # 里面有通知渠道的密钥：只给自己读写（和 ai_api.json 一样）；
                os.chmod(self.path, 0o600)      # WAL 文件 SQLite 会照库文件的权限建。Windows 上这句基本不起作用
            except OSError:
                pass
        with self._lock:
            if self.path != ":memory:":
                self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def script(self, sql: str) -> None:
        with self._lock:
            self._db.executescript(sql)

    def all(self, sql: str, args: tuple = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, args).fetchall()]

    def one(self, sql: str, args: tuple = ()) -> dict | None:
        with self._lock:
            row = self._db.execute(sql, args).fetchone()
            return dict(row) if row else None

    def run(self, sql: str, args: tuple = ()) -> int:
        """执行一句，返回影响的行数。"""
        with self._lock:
            return self._db.execute(sql, args).rowcount

    def insert(self, sql: str, args: tuple = ()) -> int:
        """执行一句插入，返回新行的 rowid。"""
        with self._lock:
            return int(self._db.execute(sql, args).lastrowid or 0)

    def many(self, sql: str, rows: list[tuple]) -> None:
        """同一句执行多次（知识库的倒排表一次插几百行）。"""
        with self._lock:
            self._db.executemany(sql, rows)

    @contextmanager
    def tx(self) -> Iterator[None]:
        """一组写操作要么全做、要么全不做。可以嵌套（里层的不另开事务）。"""
        with self._lock:
            if self._db.in_transaction:
                yield
                return
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    # ---------------------------------------------------------------- 设置 ----
    def get(self, key: str, default: Any = None) -> Any:
        row = self.one("SELECT value FROM settings WHERE key=?", (key,))
        if row is None:
            return default
        try:
            return json.loads(row["value"])
        except ValueError:
            return default

    def put(self, key: str, value: Any) -> None:
        self.run("INSERT INTO settings(key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (key, json.dumps(value, ensure_ascii=False)))


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def loads(text: str | None, default: Any = None) -> Any:
    if text is None:
        return default
    try:
        return json.loads(text)
    except ValueError:
        return default
