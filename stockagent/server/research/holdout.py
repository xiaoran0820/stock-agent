"""留出期登记：每个股票池可以留出最后一段不看的数据。

- 设了留出期以后，因子、模型、配置、回测、扫描、滚动验证这些平时的计算都只用它**之前**的数据（`Research.sample`）。
- 要看留出期只有一种办法：单独的"在留出期验证"，每看一次记一次（什么时候、为了什么、看的是哪个规格、结果摘要），
  次数显示在结果旁边。看过以后再改、再看，它就不再是样本外了——次数就是让人看到这一点。
- 起点可以改，改动也记下来；改了以后原来的次数仍然算在这个池上（`looks` 按池记，另按起点、规格分开数）。
- 「按当时的成分股」的池和它对应的那个今天名单的池（沪深300 的两个池这样）共用一份留出期和次数（`alias`，
  `warehouse.holdout_pool`）：同一个指数、同一段行情，换个池再看一遍也是又看了一次。
"""

from __future__ import annotations

from datetime import date, timedelta

from .common import ResearchError, now_iso, parse_day
from .db import ResearchDB, dumps, loads

MIN_HOLDOUT_DAYS = 60          # 留出期至少多长（日历天）


class Holdouts:
    def __init__(self, db: ResearchDB, alias=None) -> None:
        self.db = db
        self.alias = alias or (lambda pool: pool)      # 池 → 留出期记在哪个池上

    def get(self, pool: str) -> dict | None:
        asked, pool = pool, self.alias(pool)
        row = self.db.row("SELECT * FROM holdouts WHERE pool=?", (pool,))
        if row is None:
            return None
        looks = self.looks(pool)
        return {"pool": asked, "start": row["start"], "set_at": row["set_at"], "history": loads(row["history"], []),
                "looks": len(looks), "looks_this_start": sum(1 for x in looks if x["start"] == row["start"]),
                "last_look": looks[0] if looks else None}

    def start(self, pool: str) -> date | None:
        pool = self.alias(pool)
        row = self.db.row("SELECT start FROM holdouts WHERE pool=?", (pool,))
        return parse_day(row["start"]) if row else None

    def set(self, pool: str, start_text: str, data_end: date | None = None, reason: str = "") -> dict:
        asked, pool = pool, self.alias(pool)
        start = parse_day(start_text, "留出期起点")
        if data_end is not None and (data_end - start).days < MIN_HOLDOUT_DAYS:
            raise ResearchError(f"留出期至少要留 {MIN_HOLDOUT_DAYS} 天（数据到 {data_end.isoformat()}）")
        old = self.db.row("SELECT * FROM holdouts WHERE pool=?", (pool,))
        history = loads(old["history"], []) if old else []
        if old and old["start"] == start.isoformat():
            return self.get(asked)
        history.append({"at": now_iso(), "from": old["start"] if old else None, "to": start.isoformat(),
                        "reason": (reason or "").strip()[:200]})
        self.db.execute("INSERT INTO holdouts (pool, start, set_at, history) VALUES (?,?,?,?) ON CONFLICT(pool) DO UPDATE "
                        "SET start=excluded.start, set_at=excluded.set_at, history=excluded.history",
                        (pool, start.isoformat(), now_iso(), dumps(history)))
        return self.get(asked)

    def record_look(self, pool: str, start: str, purpose: str, kind: str, spec_key: str, summary: dict) -> dict:
        pool = self.alias(pool)
        purpose = (purpose or "").strip()[:200]
        if not purpose:
            raise ResearchError("看留出期要写一句为了什么（会记下来）")
        at = now_iso()
        cur = self.db.execute("INSERT INTO looks (pool, start, at, purpose, kind, spec_key, summary) VALUES (?,?,?,?,?,?,?)",
                              (pool, start, at, purpose, kind, spec_key, dumps(summary)))
        return {"id": cur.lastrowid, "pool": pool, "start": start, "at": at, "purpose": purpose, "kind": kind,
                "spec_key": spec_key}

    def looks(self, pool: str, spec_key: str | None = None) -> list[dict]:
        sql = "SELECT id, pool, start, at, purpose, kind, spec_key, summary FROM looks WHERE pool=?"
        args: tuple = (self.alias(pool),)
        if spec_key:
            sql += " AND spec_key=?"
            args += (spec_key,)
        rows = self.db.rows(sql + " ORDER BY id DESC", args)
        for r in rows:
            r["summary"] = loads(r["summary"], {})
        return rows

    def counts(self, pool: str, spec_key: str | None = None) -> dict:
        """结果旁边显示的次数：这个池一共看了几次、这个起点看了几次、这个规格看了几次。"""
        info = self.get(pool)
        if info is None:
            return {"set": False}
        out = {"set": True, "start": info["start"], "pool_looks": info["looks"], "start_looks": info["looks_this_start"],
               "changes": max(0, len(info["history"]) - 1)}
        if spec_key:
            out["spec_looks"] = sum(1 for x in self.looks(pool, spec_key) if x["start"] == info["start"])
        return out


def cut_before(start: date) -> date:
    return start - timedelta(days=1)
