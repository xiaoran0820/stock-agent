"""研究模块自己的库：data_dir/research/research.db（不改 stockagent/store.py，见 server/registry.py 的约定）。

表：
    pools        股票池：名单、来源、什么时候取的、下载的起始日期
    symbols      已存的每只股票：日期范围、根数、来源、什么时候取的、上次的错误
    holdouts     每个股票池的留出期起点和改动记录
    looks        看了几次留出期：什么时候、为了什么、看的是哪个规格
    tries        每个策略试过的参数组合（折算夏普要按试过的组合数折算）
    library      成果库：因子、模型、策略、结果
    library_history  成果库每一项每次更新的摘要
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS pools (
    id TEXT PRIMARY KEY, data TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS symbols (
    symbol TEXT PRIMARY KEY, market TEXT NOT NULL, first TEXT, last TEXT, bars INTEGER DEFAULT 0,
    start TEXT, exhausted INTEGER DEFAULT 0, fetched_at REAL DEFAULT 0, source TEXT DEFAULT '',
    quality TEXT DEFAULT '', note TEXT DEFAULT '', error TEXT DEFAULT '', error_at REAL DEFAULT 0, size INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS holdouts (
    pool TEXT PRIMARY KEY, start TEXT NOT NULL, set_at TEXT NOT NULL, history TEXT NOT NULL DEFAULT '[]');
CREATE TABLE IF NOT EXISTS looks (
    id INTEGER PRIMARY KEY AUTOINCREMENT, pool TEXT NOT NULL, start TEXT NOT NULL, at TEXT NOT NULL,
    purpose TEXT NOT NULL, kind TEXT NOT NULL, spec_key TEXT NOT NULL, summary TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS tries (
    strategy_key TEXT NOT NULL, combo_key TEXT NOT NULL, sharpe REAL, at TEXT NOT NULL,
    PRIMARY KEY (strategy_key, combo_key));
CREATE TABLE IF NOT EXISTS library (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL, spec TEXT NOT NULL, created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL, auto_update INTEGER NOT NULL DEFAULT 0, checks TEXT NOT NULL DEFAULT '{}',
    latest TEXT NOT NULL DEFAULT '{}', note TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS library_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT, item TEXT NOT NULL, at TEXT NOT NULL, data_end TEXT, summary TEXT NOT NULL);
"""


class ResearchDB:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False, timeout=15)
        self._conn.row_factory = sqlite3.Row
        try:            # 笔记本的内核是另一个进程，也开这个库（qapi.py）：WAL 让读和写互不挡
            self._conn.execute("PRAGMA journal_mode=WAL")
        except sqlite3.DatabaseError:
            pass
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._conn.commit()

    def execute(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._conn.execute(sql, args)
            self._conn.commit()
            return cur

    def rows(self, sql: str, args: tuple = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, args).fetchall()]

    def row(self, sql: str, args: tuple = ()) -> dict | None:
        with self._lock:
            r = self._conn.execute(sql, args).fetchone()
            return dict(r) if r is not None else None

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str)


def loads(text: str | None, default=None):
    if not text:
        return default
    try:
        return json.loads(text)
    except ValueError:
        return default
