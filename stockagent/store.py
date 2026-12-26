"""本地存储（SQLite）：自选股、对话记录、回测结果、选股记录。单用户应用，一把锁足够。"""

from __future__ import annotations

import json
import secrets
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS watchlist (
    symbol TEXT PRIMARY KEY, name TEXT NOT NULL, market TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'stock',
    added_at REAL NOT NULL, position INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS artifacts (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, created_at REAL NOT NULL, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL,
    session_id TEXT, session_state TEXT NOT NULL DEFAULT 'none');
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT NOT NULL, role TEXT NOT NULL,
    kind TEXT NOT NULL, content TEXT NOT NULL, created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, id);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS brain_state (conversation_id TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS screen_runs (
    id TEXT PRIMARY KEY, created_at REAL NOT NULL, title TEXT NOT NULL, universe TEXT NOT NULL,
    preset TEXT, matched INTEGER NOT NULL, shown INTEGER NOT NULL, payload TEXT NOT NULL, key TEXT);
CREATE INDEX IF NOT EXISTS idx_screen_runs_time ON screen_runs(created_at);
CREATE TABLE IF NOT EXISTS backtest_tries (
    try_key TEXT PRIMARY KEY, strategy_key TEXT NOT NULL, symbol TEXT NOT NULL, strategy TEXT NOT NULL,
    sharpe REAL, first_at REAL NOT NULL, last_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS idx_backtest_tries_strategy ON backtest_tries(strategy_key);
CREATE INDEX IF NOT EXISTS idx_backtest_tries_symbol ON backtest_tries(symbol);
"""

MAX_ARTIFACTS = 400
MAX_SCREEN_RUNS = 500      # 选股记录单独一张表、单独的上限：要隔几周几个月回头看，不能被回测结果挤掉
# 回测页"试过几组"的账（server/quant/records.py）也单独一张表、不设上限：结果被挤掉了，试过的组数不能跟着少
DEFAULT_WATCHLIST = [
    ("000300.SH", "沪深300", "CN", "index"), ("600519.SH", "贵州茅台", "CN", "stock"),
    ("300750.SZ", "宁德时代", "CN", "stock"), ("00700.HK", "腾讯控股", "HK", "stock"),
    ("AAPL.US", "苹果", "US", "stock"), ("NVDA.US", "英伟达", "US", "stock"),
]


def new_id(nbytes: int = 8) -> str:
    return secrets.token_urlsafe(nbytes)


class Store:
    def __init__(self, path: Path | str) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(SCHEMA)
            cols = {r[1] for r in self._db.execute("PRAGMA table_info(screen_runs)")}
            if "key" not in cols:              # 第一版的选股记录表没有 key（同一天同样的选股只留一条）
                self._db.execute("ALTER TABLE screen_runs ADD COLUMN key TEXT")
            self._db.execute("CREATE INDEX IF NOT EXISTS idx_screen_runs_key ON screen_runs(key)")
            if self.get_kv("watchlist_seeded") is None:
                for i, (sym, name, market, kind) in enumerate(DEFAULT_WATCHLIST):
                    self._db.execute("INSERT OR IGNORE INTO watchlist VALUES (?,?,?,?,?,?)",
                                     (sym, name, market, kind, time.time(), i))
                self.set_kv("watchlist_seeded", "1")

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _all(self, sql: str, args: tuple = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, args).fetchall()]

    def _one(self, sql: str, args: tuple = ()) -> dict | None:
        with self._lock:
            row = self._db.execute(sql, args).fetchone()
            return dict(row) if row else None

    def _run(self, sql: str, args: tuple = ()) -> int:
        with self._lock:
            return self._db.execute(sql, args).rowcount

    # -- kv -------------------------------------------------------------------
    def get_kv(self, key: str) -> str | None:
        row = self._one("SELECT value FROM kv WHERE key=?", (key,))
        return row["value"] if row else None

    def set_kv(self, key: str, value: str) -> None:
        self._run("INSERT INTO kv(key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                  (key, value))

    # -- 自选股 ---------------------------------------------------------------
    def watchlist(self) -> list[dict]:
        return self._all("SELECT symbol, name, market, kind FROM watchlist ORDER BY position, added_at")

    def watchlist_add(self, symbol: str, name: str, market: str, kind: str = "stock") -> bool:
        with self._lock:
            if self._one("SELECT 1 AS x FROM watchlist WHERE symbol=?", (symbol,)):
                return False
            pos = (self._one("SELECT COALESCE(MAX(position), -1) + 1 AS p FROM watchlist") or {"p": 0})["p"]
            self._run("INSERT INTO watchlist VALUES (?,?,?,?,?,?)", (symbol, name, market, kind, time.time(), pos))
            return True

    def watchlist_remove(self, symbol: str) -> bool:
        return self._run("DELETE FROM watchlist WHERE symbol=?", (symbol,)) > 0

    # -- 回测结果等 -----------------------------------------------------------
    def save_artifact(self, kind: str, title: str, payload: dict) -> str:
        aid = new_id()
        with self._lock:
            self._run("INSERT INTO artifacts VALUES (?,?,?,?,?)",
                      (aid, kind, title[:200], time.time(), json.dumps(payload, ensure_ascii=False)))
            self._run("DELETE FROM artifacts WHERE id NOT IN "
                      "(SELECT id FROM artifacts ORDER BY created_at DESC LIMIT ?)", (MAX_ARTIFACTS,))
        return aid

    def get_artifact(self, aid: str) -> dict | None:
        row = self._one("SELECT * FROM artifacts WHERE id=?", (aid,))
        if not row:
            return None
        return {"id": row["id"], "kind": row["kind"], "title": row["title"], "created_at": row["created_at"],
                "payload": json.loads(row["payload"])}

    def list_artifacts(self, kind: str | None = None, limit: int = 30) -> list[dict]:
        sql = "SELECT id, kind, title, created_at FROM artifacts"
        args: tuple = ()
        if kind:
            sql += " WHERE kind=?"
            args = (kind,)
        return self._all(sql + " ORDER BY created_at DESC LIMIT ?", args + (limit,))

    # -- 回测试过几组（server/quant/records.py） ------------------------------
    def save_tries(self, items: list[dict]) -> int:
        """记下算过的各组：同一组（try_key）只记一次，再算只更新夏普（新的没有夏普时留着旧的）和时间。返回新添了几组。
        外部 AI 经 MCP 调用时库是只读的（agent_api/catalog.py 的 ReadOnlyStore），这个方法返回 None、什么都不记。"""
        now = time.time()
        added = 0
        with self._lock:
            self._db.execute("BEGIN")
            try:
                for t in items:
                    sharpe = t.get("sharpe")
                    cur = self._db.execute(
                        "INSERT OR IGNORE INTO backtest_tries(try_key, strategy_key, symbol, strategy, sharpe, first_at, last_at) "
                        "VALUES (?,?,?,?,?,?,?)", (t["try_key"], t["strategy_key"], t["symbol"], t["strategy"], sharpe, now, now))
                    if cur.rowcount:
                        added += 1
                    else:
                        self._db.execute("UPDATE backtest_tries SET sharpe=COALESCE(?, sharpe), last_at=? WHERE try_key=?",
                                         (sharpe, now, t["try_key"]))
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
        return added

    def tries_known(self, keys: list[str]) -> set[str]:
        """这些组里账上已经有的。"""
        out: set[str] = set()
        keys = list(dict.fromkeys(keys))
        for k in range(0, len(keys), 500):
            chunk = keys[k:k + 500]
            rows = self._all(f"SELECT try_key FROM backtest_tries WHERE try_key IN ({','.join('?' * len(chunk))})", tuple(chunk))
            out.update(r["try_key"] for r in rows)
        return out

    def tries_count(self, strategy_key: str | None = None, symbol: str | None = None) -> int:
        """同一个策略（strategy_key）或同一只股票（symbol）上一共试过几组。"""
        col, value = ("strategy_key", strategy_key) if strategy_key is not None else ("symbol", symbol)
        row = self._one(f"SELECT COUNT(*) AS n FROM backtest_tries WHERE {col}=?", (value,))
        return int(row["n"]) if row else 0

    def tries_sharpes(self, symbol: str) -> list[float]:
        rows = self._all("SELECT sharpe FROM backtest_tries WHERE symbol=? AND sharpe IS NOT NULL ORDER BY first_at, try_key",
                         (symbol,))
        return [float(r["sharpe"]) for r in rows]

    def tries_since(self) -> str | None:
        """这本账从哪天开始记（本机日期）；还没有记录时是 None。"""
        row = self._one("SELECT MIN(first_at) AS t FROM backtest_tries")
        return time.strftime("%Y-%m-%d", time.localtime(row["t"])) if row and row["t"] is not None else None

    # -- 选股记录 -------------------------------------------------------------
    def save_screen_run(self, result: dict, key: str | None = None) -> str:
        """存一次选股的完整结果（和接口当时返回的一样），返回记录 id。超过上限时删掉最老的。

        已经有同一个 key 的记录（同一个数据日期、同样的请求，见 screen.record_key）时更新那一条，
        id 不变、时间改成现在，不再加一条。
        """
        with self._lock:
            old = self._one("SELECT id FROM screen_runs WHERE key=?", (key,)) if key else None
            rid = old["id"] if old else new_id()
            values = (time.time(), str(result.get("title") or "")[:200], (result.get("universe") or {}).get("id", ""),
                      (result.get("preset") or {}).get("id"), int((result.get("counts") or {}).get("matched") or 0),
                      len(result.get("items") or []), json.dumps({**result, "id": rid}, ensure_ascii=False), key, rid)
            if old:
                self._run("UPDATE screen_runs SET created_at=?, title=?, universe=?, preset=?, matched=?, shown=?, "
                          "payload=?, key=? WHERE id=?", values)
            else:
                self._run("INSERT INTO screen_runs(created_at, title, universe, preset, matched, shown, payload, key, id) "
                          "VALUES (?,?,?,?,?,?,?,?,?)", values)
            self._run("DELETE FROM screen_runs WHERE id NOT IN "
                      "(SELECT id FROM screen_runs ORDER BY created_at DESC LIMIT ?)", (MAX_SCREEN_RUNS,))
        return rid

    def get_screen_run(self, rid: str) -> dict | None:
        row = self._one("SELECT created_at, payload FROM screen_runs WHERE id=?", (rid,))
        if not row:
            return None
        return {**json.loads(row["payload"]), "id": rid, "created_at": row["created_at"]}

    def list_screen_runs(self, limit: int = 50) -> list[dict]:
        return self._all("SELECT id, created_at, title, universe, preset, matched, shown FROM screen_runs "
                         "ORDER BY created_at DESC LIMIT ?", (limit,))

    def delete_screen_run(self, rid: str) -> bool:
        return self._run("DELETE FROM screen_runs WHERE id=?", (rid,)) > 0

    # -- 对话 -----------------------------------------------------------------
    def create_conversation(self, title: str = "新对话") -> dict:
        cid, now = new_id(), time.time()
        self._run("INSERT INTO conversations(id, title, created_at, updated_at) VALUES (?,?,?,?)",
                  (cid, title, now, now))
        return self.get_conversation(cid)  # type: ignore[return-value]

    def get_conversation(self, cid: str) -> dict | None:
        return self._one("SELECT * FROM conversations WHERE id=?", (cid,))

    def list_conversations(self, limit: int = 100) -> list[dict]:
        return self._all("SELECT id, title, created_at, updated_at FROM conversations "
                         "ORDER BY updated_at DESC LIMIT ?", (limit,))

    def update_conversation(self, cid: str, **fields) -> None:
        allowed = {k: v for k, v in fields.items() if k in ("title", "session_id", "session_state")}
        sets = ", ".join(f"{k}=?" for k in allowed)
        self._run(f"UPDATE conversations SET {sets + ', ' if sets else ''}updated_at=? WHERE id=?",
                  tuple(allowed.values()) + (time.time(), cid))

    def delete_conversation(self, cid: str) -> None:
        with self._lock:
            self._run("DELETE FROM messages WHERE conversation_id=?", (cid,))
            self._run("DELETE FROM brain_state WHERE conversation_id=?", (cid,))
            self._run("DELETE FROM conversations WHERE id=?", (cid,))

    # -- 模型上下文（直连自己的 API 时，发给模型的原始消息历史存在本机） ---------
    def get_brain_state(self, cid: str) -> dict | None:
        row = self._one("SELECT data FROM brain_state WHERE conversation_id=?", (cid,))
        if not row:
            return None
        try:
            data = json.loads(row["data"])
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def set_brain_state(self, cid: str, data: dict) -> None:
        self._run("INSERT INTO brain_state(conversation_id, data) VALUES (?,?) "
                  "ON CONFLICT(conversation_id) DO UPDATE SET data=excluded.data",
                  (cid, json.dumps(data, ensure_ascii=False)))

    def add_message(self, cid: str, role: str, kind: str, content: dict) -> dict:
        now = time.time()
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO messages(conversation_id, role, kind, content, created_at) VALUES (?,?,?,?,?)",
                (cid, role, kind, json.dumps(content, ensure_ascii=False), now))
            mid = cur.lastrowid
            self._run("UPDATE conversations SET updated_at=? WHERE id=?", (now, cid))
        return {"id": mid, "role": role, "kind": kind, "content": content, "created_at": now}

    def delete_messages_from(self, cid: str, message_id: int) -> int:
        """删掉一段对话里从这条消息起（含这条）的全部消息，返回删了几条。助手的"从这里改"用。"""
        return self._run("DELETE FROM messages WHERE conversation_id=? AND id>=?", (cid, int(message_id)))

    def update_message(self, mid: int, content: dict) -> None:
        self._run("UPDATE messages SET content=? WHERE id=?", (json.dumps(content, ensure_ascii=False), mid))

    def messages(self, cid: str) -> list[dict]:
        rows = self._all("SELECT id, role, kind, content, created_at FROM messages "
                         "WHERE conversation_id=? ORDER BY id", (cid,))
        for r in rows:
            r["content"] = json.loads(r["content"])
        return rows
