"""价格行为模块自己的库（`<数据目录>/pa.db`，方案 8.1：模块的数据存在自己的文件里，不改 `stockagent/store.py`）。

三张表：
- pa_runs：每次分析的完整结果（和接口当时返回的一样）。上限 MAX_PA_RUNS 条，超了删最老的；
  同一个 key（股票 + 周期 + 数据日期 + 请求摘要）只留一条，再分析一次就更新那一条（id 不变、时间改成现在）。
  outcome 是事后跟踪的结果，按需刷新（分析同一只股票时、查跟踪时），经验库只读这一列，不联网。
- pa_predictions：下一根 / 下一段的预测和后来的实际结果，算命中率用。同一只股票、同一个周期、同一天、同一种算法只留一条
  （四档倾向的预测是一样的，不重复计数）。上限 MAX_PREDICTIONS 条。删分析记录不删预测：命中率要攒得住。
- pa_pool_stats：股票池的形态统计（`pool.py`，后台算好存在这里，分析时只读）。按"池 + 数据版本 + 周期 + 倾向 + 方向 + 截止日"
  一条，上限 MAX_POOL_STATS 条，超了删最老的。
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import threading
import time
from pathlib import Path

MAX_PA_RUNS = 500
MAX_PREDICTIONS = 5000
MAX_POOL_STATS = 300
FINAL_OUTCOMES = ("stopped", "target", "invalidated", "expired")

SCHEMA = """
CREATE TABLE IF NOT EXISTS pa_runs (
    id TEXT PRIMARY KEY, key TEXT NOT NULL, created_at REAL NOT NULL, symbol TEXT NOT NULL, name TEXT NOT NULL,
    market TEXT NOT NULL, timeframe TEXT NOT NULL, as_of TEXT NOT NULL, mode TEXT NOT NULL, stance TEXT NOT NULL,
    action TEXT NOT NULL, order_type TEXT NOT NULL, direction TEXT NOT NULL, trend TEXT NOT NULL,
    cycle_position TEXT NOT NULL, has_plan INTEGER NOT NULL, outcome TEXT, outcome_at REAL, track TEXT,
    ref TEXT NOT NULL, payload TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_pa_runs_key ON pa_runs(key);
CREATE INDEX IF NOT EXISTS idx_pa_runs_symbol ON pa_runs(symbol, timeframe, as_of);
CREATE INDEX IF NOT EXISTS idx_pa_runs_time ON pa_runs(created_at);
CREATE TABLE IF NOT EXISTS pa_predictions (
    symbol TEXT NOT NULL, timeframe TEXT NOT NULL, as_of TEXT NOT NULL, kind TEXT NOT NULL, method TEXT NOT NULL,
    created_at REAL NOT NULL, horizon INTEGER NOT NULL, unpredictable INTEGER NOT NULL, predicted TEXT,
    probabilities TEXT, base_rate TEXT NOT NULL, actual TEXT, hit INTEGER, base_hit INTEGER, brier REAL,
    base_brier REAL, resolved_at REAL,
    PRIMARY KEY (symbol, timeframe, as_of, kind, method));
CREATE INDEX IF NOT EXISTS idx_pa_pred_time ON pa_predictions(created_at);
CREATE TABLE IF NOT EXISTS pa_pool_stats (
    key TEXT PRIMARY KEY, pool TEXT NOT NULL, version TEXT NOT NULL, timeframe TEXT NOT NULL, stance TEXT NOT NULL,
    direction TEXT NOT NULL, until TEXT NOT NULL, computed_at REAL NOT NULL, data TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_pa_pool_time ON pa_pool_stats(computed_at);
"""


class PaStore:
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

    # ---- 分析记录 ----------------------------------------------------------
    def save_run(self, result: dict, key: str, ref: dict) -> str:
        """存一次分析，返回记录 id。result 里的 record_id 会改成存下来的 id。"""
        with self._lock:
            old = self._one("SELECT id FROM pa_runs WHERE key=?", (key,))
            rid = old["id"] if old else secrets.token_urlsafe(8)
            payload = {**result, "record_id": rid}
            d = payload.get("decision") or {}
            diag = payload.get("diagnosis") or {}
            values = (key, time.time(), payload["symbol"], payload.get("name") or "", payload.get("market") or "",
                      payload.get("timeframe") or "1d", payload["as_of"], payload.get("mode") or "program",
                      (payload.get("stance") or {}).get("id", ""), d.get("action", "observe"), d.get("order_type", "none"),
                      d.get("direction", "none"), diag.get("trend", "range"), diag.get("cycle_position", "consolidation"),
                      1 if payload.get("plan") else 0, json.dumps(ref, ensure_ascii=False),
                      json.dumps(payload, ensure_ascii=False, allow_nan=False), rid)
            if old:
                self._run("UPDATE pa_runs SET key=?, created_at=?, symbol=?, name=?, market=?, timeframe=?, as_of=?, mode=?, "
                          "stance=?, action=?, order_type=?, direction=?, trend=?, cycle_position=?, has_plan=?, "
                          "outcome=NULL, outcome_at=NULL, track=NULL, ref=?, payload=? WHERE id=?", values)
            else:
                self._run("INSERT INTO pa_runs(key, created_at, symbol, name, market, timeframe, as_of, mode, stance, action, "
                          "order_type, direction, trend, cycle_position, has_plan, ref, payload, id) "
                          "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", values)
            self._run("DELETE FROM pa_runs WHERE id NOT IN (SELECT id FROM pa_runs ORDER BY created_at DESC LIMIT ?)",
                      (MAX_PA_RUNS,))
        return rid

    def get_run(self, rid: str) -> dict | None:
        row = self._one("SELECT payload FROM pa_runs WHERE id=?", (rid,))
        return json.loads(row["payload"]) if row else None

    def get_ref(self, rid: str) -> dict | None:
        """跟踪依据，加上已经跟踪出的结果（outcome）；结果已经定了的（止损、止盈、作废、到期），final 是当时的完整跟踪结果。"""
        row = self._one("SELECT ref, outcome, track FROM pa_runs WHERE id=?", (rid,))
        if not row:
            return None
        final = json.loads(row["track"]) if row["track"] and row["outcome"] in FINAL_OUTCOMES else None
        return {**json.loads(row["ref"]), "outcome": row["outcome"], "final": final}

    def run_row(self, rid: str) -> dict | None:
        return self._one(_ROW_SQL + " WHERE id=?", (rid,))

    def list_runs(self, symbol: str | None = None, limit: int = 50) -> list[dict]:
        if symbol:
            return self._all(_ROW_SQL + " WHERE symbol=? ORDER BY created_at DESC LIMIT ?", (symbol, limit))
        return self._all(_ROW_SQL + " ORDER BY created_at DESC LIMIT ?", (limit,))

    def delete_run(self, rid: str) -> bool:
        return self._run("DELETE FROM pa_runs WHERE id=?", (rid,)) > 0

    def previous_run(self, symbol: str, timeframe: str, before_as_of: str) -> dict | None:
        """同一只股票、同一个周期，数据日期更早的最近一条（同一天的不算"上一次"）。"""
        row = self._one("SELECT id FROM pa_runs WHERE symbol=? AND timeframe=? AND as_of<? "
                        "ORDER BY as_of DESC, created_at DESC LIMIT 1", (symbol, timeframe, before_as_of))
        return None if row is None else {"row": self.run_row(row["id"]), "payload": self.get_run(row["id"]),
                                         "ref": self.get_ref(row["id"])}

    def open_runs(self, symbol: str, timeframe: str) -> list[dict]:
        """还没跟踪出结果的、带计划的记录（刷新跟踪结果用）。"""
        return self._all("SELECT id, ref, outcome FROM pa_runs WHERE symbol=? AND timeframe=? AND has_plan=1 AND "
                         "(outcome IS NULL OR outcome NOT IN ('stopped','target','invalidated','expired'))",
                         (symbol, timeframe))

    def set_outcome(self, rid: str, outcome: str | None, track: dict | None = None) -> None:
        """记下跟踪结果。结果定了的连完整的跟踪结果一起存，以后查跟踪不用再取行情。"""
        keep = json.dumps(track, ensure_ascii=False) if track is not None and outcome in FINAL_OUTCOMES else None
        self._run("UPDATE pa_runs SET outcome=?, outcome_at=?, track=? WHERE id=?", (outcome, time.time(), keep, rid))

    def experience_rows(self) -> list[dict]:
        return self._all(_ROW_SQL + " WHERE has_plan=1 ORDER BY created_at DESC")

    # ---- 预测 --------------------------------------------------------------
    def save_prediction(self, *, symbol: str, timeframe: str, as_of: str, kind: str, method: str, horizon: int,
                        unpredictable: bool, predicted: str | None, probabilities: dict | None, base_rate: dict) -> None:
        with self._lock:
            old = self._one("SELECT resolved_at FROM pa_predictions WHERE symbol=? AND timeframe=? AND as_of=? AND kind=? "
                            "AND method=?", (symbol, timeframe, as_of, kind, method))
            if old and old["resolved_at"]:
                return                      # 已经对过答案的不再改
            self._run("INSERT OR REPLACE INTO pa_predictions(symbol, timeframe, as_of, kind, method, created_at, horizon, "
                      "unpredictable, predicted, probabilities, base_rate) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                      (symbol, timeframe, as_of, kind, method, time.time(), horizon, 1 if unpredictable else 0, predicted,
                       None if probabilities is None else json.dumps(probabilities), json.dumps(base_rate)))
            self._run("DELETE FROM pa_predictions WHERE rowid NOT IN "
                      "(SELECT rowid FROM pa_predictions ORDER BY created_at DESC LIMIT ?)", (MAX_PREDICTIONS,))

    def pending_predictions(self, symbol: str, timeframe: str) -> list[dict]:
        return [_pred(r) for r in self._all("SELECT * FROM pa_predictions WHERE symbol=? AND timeframe=? AND resolved_at IS NULL",
                                            (symbol, timeframe))]

    def get_prediction(self, symbol: str, timeframe: str, as_of: str, kind: str, method: str) -> dict | None:
        row = self._one("SELECT * FROM pa_predictions WHERE symbol=? AND timeframe=? AND as_of=? AND kind=? AND method=?",
                        (symbol, timeframe, as_of, kind, method))
        return None if row is None else _pred(row)

    def resolve_prediction(self, p: dict, *, actual: str, hit: bool | None, base_hit: bool, brier: float | None,
                           base_brier: float) -> None:
        self._run("UPDATE pa_predictions SET actual=?, hit=?, base_hit=?, brier=?, base_brier=?, resolved_at=? "
                  "WHERE symbol=? AND timeframe=? AND as_of=? AND kind=? AND method=?",
                  (actual, None if hit is None else int(hit), int(base_hit), brier, base_brier, time.time(),
                   p["symbol"], p["timeframe"], p["as_of"], p["kind"], p["method"]))

    def resolved_predictions(self, symbol: str | None = None, timeframe: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM pa_predictions WHERE resolved_at IS NOT NULL", []
        if symbol:
            sql += " AND symbol=?"
            args.append(symbol)
        if timeframe:
            sql += " AND timeframe=?"
            args.append(timeframe)
        return [_pred(r) for r in self._all(sql, tuple(args))]

    def count_predictions(self, symbol: str | None = None, timeframe: str | None = None,
                          method: str | None = None) -> int:
        sql, args = "SELECT COUNT(*) AS n FROM pa_predictions WHERE 1=1", []
        if symbol:
            sql += " AND symbol=?"
            args.append(symbol)
        if timeframe:
            sql += " AND timeframe=?"
            args.append(timeframe)
        if method:
            sql += " AND method=?"
            args.append(method)
        row = self._one(sql, tuple(args))
        return int(row["n"]) if row else 0


    # ---- 股票池的形态统计 -------------------------------------------------------
    def get_pool_stat(self, key: str) -> dict | None:
        row = self._one("SELECT data FROM pa_pool_stats WHERE key=?", (key,))
        return json.loads(row["data"]) if row else None

    def save_pool_stat(self, key: str, *, pool: str, version: str, timeframe: str, stance: str, direction: str,
                       until: str, data: dict) -> None:
        with self._lock:
            self._run("INSERT INTO pa_pool_stats(key, pool, version, timeframe, stance, direction, until, computed_at, data)"
                      " VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET computed_at=excluded.computed_at,"
                      " data=excluded.data",
                      (key, pool, version, timeframe, stance, direction, until, time.time(),
                       json.dumps(data, ensure_ascii=False)))
            self._run("DELETE FROM pa_pool_stats WHERE key NOT IN "
                      "(SELECT key FROM pa_pool_stats ORDER BY computed_at DESC LIMIT ?)", (MAX_POOL_STATS,))


_ROW_SQL = ("SELECT id, symbol, name, market, timeframe, as_of, created_at, mode, stance, action, order_type, direction, "
            "trend, cycle_position, has_plan, outcome FROM pa_runs")

def _pred(row: dict) -> dict:
    out = dict(row)
    out["probabilities"] = json.loads(row["probabilities"]) if row.get("probabilities") else None
    out["base_rate"] = json.loads(row["base_rate"]) if row.get("base_rate") else {}
    out["unpredictable"] = bool(row["unpredictable"])
    for k in ("hit", "base_hit"):
        out[k] = None if row.get(k) is None else bool(row[k])
    return out
