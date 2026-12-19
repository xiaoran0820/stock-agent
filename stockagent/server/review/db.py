"""存下来的每日复盘：一天一份（同一天重新生成就覆盖那一份），存在数据目录下自己的 review.db 里，最多留 MAX_DAYS 份。"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

MAX_DAYS = 500

SCHEMA = """
CREATE TABLE IF NOT EXISTS daily (
    date TEXT PRIMARY KEY, generated_at REAL NOT NULL, headline TEXT NOT NULL, payload TEXT NOT NULL);
"""


class ReviewDB:
    def __init__(self, path: str | Path) -> None:
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.executescript(SCHEMA)
            self._db.commit()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def save(self, report: dict) -> None:
        body = json.dumps(report, ensure_ascii=False, default=str)
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO daily (date, generated_at, headline, payload) VALUES (?,?,?,?)",
                             (report["date"], float(report["generated_ts"]), report.get("headline") or "", body))
            self._db.execute("DELETE FROM daily WHERE date NOT IN (SELECT date FROM daily ORDER BY date DESC LIMIT ?)",
                             (MAX_DAYS,))
            self._db.commit()

    def get(self, day: str) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT payload FROM daily WHERE date=?", (str(day)[:10],)).fetchone()
        return json.loads(row["payload"]) if row else None

    def latest(self) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT payload FROM daily ORDER BY date DESC LIMIT 1").fetchone()
        return json.loads(row["payload"]) if row else None

    def list(self, limit: int = 60, before: str | None = None) -> list[dict]:
        sql, args = "SELECT date, generated_at, headline FROM daily", []
        if before:
            sql += " WHERE date < ?"
            args.append(str(before)[:10])
        sql += " ORDER BY date DESC LIMIT ?"
        args.append(max(1, min(int(limit), MAX_DAYS)))
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [{"date": r["date"], "generated_at": r["generated_at"], "headline": r["headline"]} for r in rows]

    def count(self) -> int:
        with self._lock:
            return int(self._db.execute("SELECT COUNT(*) FROM daily").fetchone()[0])
