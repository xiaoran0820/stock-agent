"""行情模块自己的库：`<数据目录>/market.db`。

存四样东西：
- 多个自选表（lists / groups / items）。原有的自选股（`store.watchlist()`，别的页面和 iPhone 版都在用）不搬进来，
  它就是"默认自选"：股票本身仍存在原来的表里，这里只存它的分组和组内顺序（list_id = 0 的行）。
- 公式选股的记录（formula_runs）：原有的选股记录表按"股票池 + 内置策略或条件"去重，装不下公式，所以另存。
- 数据源的健康记录（kv 里的 health）：重启以后还看得到上次的成功、失败时刻。
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

DEFAULT_LIST = 0
MAX_LISTS = 30
MAX_ITEMS = 200            # 每个自选表最多几只（TalyxTerminal 的自选表也是 200）
MAX_GROUPS = 30
MAX_RUNS = 200
NAME_MAX = 30

SCHEMA = """
CREATE TABLE IF NOT EXISTS lists (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    sort INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS groups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    list_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    sort INTEGER NOT NULL DEFAULT 0,
    collapsed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS items (
    list_id INTEGER NOT NULL,
    symbol TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    market TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'stock',
    group_id INTEGER,
    sort INTEGER NOT NULL DEFAULT 0,
    added_at REAL NOT NULL,
    PRIMARY KEY (list_id, symbol)
);
CREATE TABLE IF NOT EXISTS formula_runs (
    key TEXT PRIMARY KEY,
    created_at REAL NOT NULL,
    title TEXT NOT NULL,
    result TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class MarketDB:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._db.executescript(SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # -- 基础 ----------------------------------------------------------------
    def all(self, sql: str, args: tuple = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, args).fetchall()]

    def one(self, sql: str, args: tuple = ()) -> dict | None:
        with self._lock:
            row = self._db.execute(sql, args).fetchone()
            return dict(row) if row else None

    def run(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._db.execute(sql, args)

    def transaction(self):
        """with db.transaction(): …  一组写操作要么都成、要么都不成。"""
        return _Tx(self)

    # -- kv ------------------------------------------------------------------
    def get_kv(self, key: str):
        row = self.one("SELECT value FROM kv WHERE key=?", (key,))
        if not row:
            return None
        try:
            return json.loads(row["value"])
        except ValueError:
            return None

    def set_kv(self, key: str, value) -> None:
        self.run("INSERT INTO kv(key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (key, json.dumps(value, ensure_ascii=False)))

    # -- 公式选股记录 ----------------------------------------------------------
    def save_run(self, key: str, title: str, result: dict) -> None:
        with self._lock:
            self.run("INSERT INTO formula_runs(key, created_at, title, result) VALUES (?,?,?,?) "
                     "ON CONFLICT(key) DO UPDATE SET created_at=excluded.created_at, title=excluded.title, "
                     "result=excluded.result", (key, time.time(), title[:200], json.dumps(result, ensure_ascii=False)))
            self.run("DELETE FROM formula_runs WHERE key NOT IN "
                     "(SELECT key FROM formula_runs ORDER BY created_at DESC LIMIT ?)", (MAX_RUNS,))

    def list_runs(self, limit: int = 50) -> list[dict]:
        rows = self.all("SELECT key, created_at, title, result FROM formula_runs ORDER BY created_at DESC LIMIT ?",
                        (limit,))
        out = []
        for r in rows:
            res = json.loads(r["result"])
            out.append({"key": r["key"], "created_at": r["created_at"], "title": r["title"],
                        "formula": res.get("formula"), "universe": res.get("universe"),
                        "matched": (res.get("counts") or {}).get("matched"), "as_of": res.get("as_of")})
        return out

    def get_run(self, key: str) -> dict | None:
        row = self.one("SELECT result FROM formula_runs WHERE key=?", (key,))
        return json.loads(row["result"]) if row else None


class _Tx:
    def __init__(self, db: MarketDB) -> None:
        self.db = db

    def __enter__(self):
        self.db._lock.acquire()
        self.db._db.execute("BEGIN")
        return self.db

    def __exit__(self, exc_type, exc, tb):
        try:
            self.db._db.execute("ROLLBACK" if exc_type else "COMMIT")
        finally:
            self.db._lock.release()
        return False
