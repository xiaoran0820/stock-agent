"""多个自选表，表里可以分组。2026-12-08 起（终端版的行情模块；分组、组内排序、每表 200 只的做法取自 TalyxTerminal 的说明）。

"默认自选"（id 0）就是原有的自选股（`store.watchlist()`）：加、删都走原来的表，别的页面和 iPhone 版看到的一样；
分组和组内顺序只存在 market.db 里（list_id = 0 的行），不改原来的表，也不改原来的顺序。
别的自选表整个存在 market.db 里。
"""

from __future__ import annotations

import time
from typing import Callable

from .db import DEFAULT_LIST, MAX_GROUPS, MAX_ITEMS, MAX_LISTS, NAME_MAX, MarketDB

DEFAULT_NAME = "默认自选"


class WatchlistError(ValueError):
    """请求不合法（提示可以直接给用户看）。"""


class NotFound(WatchlistError):
    pass


def _name(text: str, what: str) -> str:
    name = " ".join(str(text or "").split())
    if not name:
        raise WatchlistError(f"{what}的名字不能是空的")
    if len(name) > NAME_MAX:
        raise WatchlistError(f"{what}的名字最多 {NAME_MAX} 个字")
    return name


class Watchlists:
    """lookup(texts) -> [{"input", "symbol", "name", "market", "kind", "error"}]：把用户给的代码或名称认成股票（要联网，
    测试里换成替身）。"""

    def __init__(self, db: MarketDB, store, lookup: Callable[[list[str]], list[dict]]) -> None:
        self.db = db
        self.store = store
        self.lookup = lookup

    # ------------------------------------------------------------ 表 ----
    def lists(self) -> list[dict]:
        counts = {r["list_id"]: r["n"] for r in self.db.all("SELECT list_id, COUNT(*) AS n FROM items GROUP BY list_id")}
        out = [{"id": DEFAULT_LIST, "name": DEFAULT_NAME, "default": True, "count": len(self.store.watchlist()),
                "max": MAX_ITEMS}]
        for r in self.db.all("SELECT id, name FROM lists ORDER BY sort, id"):
            out.append({"id": r["id"], "name": r["name"], "default": False, "count": counts.get(r["id"], 0),
                        "max": MAX_ITEMS})
        return out

    def _check_list(self, list_id: int) -> None:
        if list_id == DEFAULT_LIST:
            return
        if not self.db.one("SELECT 1 AS x FROM lists WHERE id=?", (list_id,)):
            raise NotFound("没有这个自选表（可能已经删了）")

    def create(self, name: str) -> dict:
        name = _name(name, "自选表")
        with self.db.transaction() as db:
            n = db.one("SELECT COUNT(*) AS n FROM lists")["n"]
            if n >= MAX_LISTS - 1:
                raise WatchlistError(f"最多 {MAX_LISTS} 个自选表（含默认自选）")
            if name == DEFAULT_NAME or db.one("SELECT 1 AS x FROM lists WHERE name=?", (name,)):
                raise WatchlistError(f"已经有一个叫「{name}」的自选表")
            sort = db.one("SELECT COALESCE(MAX(sort), 0) + 1 AS s FROM lists")["s"]
            cur = db.run("INSERT INTO lists(name, sort, created_at) VALUES (?,?,?)", (name, sort, time.time()))
            new_id = cur.lastrowid
        return {"id": new_id, "name": name, "default": False, "count": 0, "max": MAX_ITEMS}

    def rename(self, list_id: int, name: str) -> dict:
        if list_id == DEFAULT_LIST:
            raise WatchlistError("默认自选不能改名（别的页面也在用它）")
        self._check_list(list_id)
        name = _name(name, "自选表")
        if name == DEFAULT_NAME or self.db.one("SELECT 1 AS x FROM lists WHERE name=? AND id<>?", (name, list_id)):
            raise WatchlistError(f"已经有一个叫「{name}」的自选表")
        self.db.run("UPDATE lists SET name=? WHERE id=?", (name, list_id))
        return next(x for x in self.lists() if x["id"] == list_id)

    def delete(self, list_id: int) -> None:
        if list_id == DEFAULT_LIST:
            raise WatchlistError("默认自选不能删（别的页面也在用它）")
        self._check_list(list_id)
        with self.db.transaction() as db:
            db.run("DELETE FROM items WHERE list_id=?", (list_id,))
            db.run("DELETE FROM groups WHERE list_id=?", (list_id,))
            db.run("DELETE FROM lists WHERE id=?", (list_id,))

    # ------------------------------------------------------------ 内容 ----
    def _items(self, list_id: int) -> list[dict]:
        """表里的股票（按组内顺序），每项带 group_id。默认自选以原来的表为准，分组只是叠在上面。"""
        rows = self.db.all("SELECT symbol, name, market, kind, group_id, sort, added_at FROM items WHERE list_id=? "
                           "ORDER BY sort, added_at", (list_id,))
        if list_id != DEFAULT_LIST:
            return rows
        overlay = {r["symbol"]: r for r in rows}
        base = self.store.watchlist()
        out = []
        for i, w in enumerate(base):
            o = overlay.get(w["symbol"])
            out.append({"symbol": w["symbol"], "name": w.get("name") or w["symbol"], "market": w.get("market") or "",
                        "kind": w.get("kind") or "stock", "group_id": o["group_id"] if o else None,
                        "sort": o["sort"] if o else 1_000_000 + i})
        out.sort(key=lambda r: r["sort"])
        return out

    def symbols(self, list_id: int) -> list[dict]:
        self._check_list(list_id)
        return [{k: r[k] for k in ("symbol", "name", "market", "kind")} for r in self._items(list_id)]

    def view(self, list_id: int) -> dict:
        self._check_list(list_id)
        meta = next(x for x in self.lists() if x["id"] == list_id)
        groups = self.db.all("SELECT id, name, collapsed FROM groups WHERE list_id=? ORDER BY sort, id", (list_id,))
        by_group: dict = {g["id"]: [] for g in groups}
        ungrouped = []
        for r in self._items(list_id):
            item = {k: r[k] for k in ("symbol", "name", "market", "kind")}
            (by_group[r["group_id"]] if r["group_id"] in by_group else ungrouped).append(item)
        return {"list": meta,
                "groups": [{"id": g["id"], "name": g["name"], "collapsed": bool(g["collapsed"]),
                            "items": by_group[g["id"]]} for g in groups],
                "ungrouped": ungrouped}

    def _check_group(self, list_id: int, group_id: int | None) -> None:
        if group_id is None:
            return
        if not self.db.one("SELECT 1 AS x FROM groups WHERE id=? AND list_id=?", (group_id, list_id)):
            raise NotFound("这个自选表里没有这个分组")

    def add(self, list_id: int, texts: list[str], group_id: int | None = None) -> dict:
        """加几只股票（代码或名称）。已经在表里的跳过；认不出的、超过上限的列在 skipped 里，不整批失败。"""
        self._check_list(list_id)
        self._check_group(list_id, group_id)
        texts = [str(t).strip() for t in texts if str(t or "").strip()]
        if not texts:
            raise WatchlistError("没有要加的股票")
        if len(texts) > MAX_ITEMS:
            raise WatchlistError(f"一次最多加 {MAX_ITEMS} 只")
        found = self.lookup(texts)
        have = {r["symbol"] for r in self._items(list_id)}
        added, skipped = [], []
        next_sort = (self.db.one("SELECT COALESCE(MAX(sort), 0) + 1 AS s FROM items WHERE list_id=?", (list_id,)) or {}
                     ).get("s", 1)
        for f in found:
            if f.get("error") or not f.get("symbol"):
                skipped.append({"input": f.get("input"), "reason": f.get("error") or "认不出这只股票"})
                continue
            sym = f["symbol"]
            if sym in have:
                skipped.append({"input": f.get("input"), "symbol": sym, "reason": "已经在这个自选表里"})
                continue
            if len(have) >= MAX_ITEMS:
                skipped.append({"input": f.get("input"), "symbol": sym, "reason": f"每个自选表最多 {MAX_ITEMS} 只"})
                continue
            if list_id == DEFAULT_LIST:
                self.store.watchlist_add(sym, f.get("name") or sym, f.get("market") or "", f.get("kind") or "stock")
                self.db.run("INSERT OR REPLACE INTO items(list_id, symbol, group_id, sort, added_at) VALUES (?,?,?,?,?)",
                            (DEFAULT_LIST, sym, group_id, next_sort, time.time()))
            else:
                self.db.run("INSERT INTO items(list_id, symbol, name, market, kind, group_id, sort, added_at) "
                            "VALUES (?,?,?,?,?,?,?,?)",
                            (list_id, sym, f.get("name") or sym, f.get("market") or "", f.get("kind") or "stock",
                             group_id, next_sort, time.time()))
            next_sort += 1
            have.add(sym)
            added.append(sym)
        return {"added": added, "skipped": skipped, "view": self.view(list_id)}

    def remove(self, list_id: int, symbol: str) -> dict:
        self._check_list(list_id)
        symbol = str(symbol or "").strip().upper()
        if list_id == DEFAULT_LIST:
            if not self.store.watchlist_remove(symbol):
                raise NotFound("默认自选里没有这只股票")
            self.db.run("DELETE FROM items WHERE list_id=? AND symbol=?", (DEFAULT_LIST, symbol))
        elif self.db.run("DELETE FROM items WHERE list_id=? AND symbol=?", (list_id, symbol)).rowcount == 0:
            raise NotFound("这个自选表里没有这只股票")
        return self.view(list_id)

    # ------------------------------------------------------------ 分组 ----
    def add_group(self, list_id: int, name: str) -> dict:
        self._check_list(list_id)
        name = _name(name, "分组")
        with self.db.transaction() as db:
            if db.one("SELECT COUNT(*) AS n FROM groups WHERE list_id=?", (list_id,))["n"] >= MAX_GROUPS:
                raise WatchlistError(f"每个自选表最多 {MAX_GROUPS} 个分组")
            if db.one("SELECT 1 AS x FROM groups WHERE list_id=? AND name=?", (list_id, name)):
                raise WatchlistError(f"已经有一个叫「{name}」的分组")
            sort = db.one("SELECT COALESCE(MAX(sort), 0) + 1 AS s FROM groups WHERE list_id=?", (list_id,))["s"]
            db.run("INSERT INTO groups(list_id, name, sort) VALUES (?,?,?)", (list_id, name, sort))
        return self.view(list_id)

    def update_group(self, list_id: int, group_id: int, name: str | None = None, collapsed: bool | None = None) -> dict:
        self._check_list(list_id)
        self._check_group(list_id, group_id)
        if name is not None:
            name = _name(name, "分组")
            if self.db.one("SELECT 1 AS x FROM groups WHERE list_id=? AND name=? AND id<>?", (list_id, name, group_id)):
                raise WatchlistError(f"已经有一个叫「{name}」的分组")
            self.db.run("UPDATE groups SET name=? WHERE id=?", (name, group_id))
        if collapsed is not None:
            self.db.run("UPDATE groups SET collapsed=? WHERE id=?", (1 if collapsed else 0, group_id))
        return self.view(list_id)

    def delete_group(self, list_id: int, group_id: int) -> dict:
        """删分组：组里的股票留在表里，变成未分组。"""
        self._check_list(list_id)
        self._check_group(list_id, group_id)
        with self.db.transaction() as db:
            db.run("UPDATE items SET group_id=NULL WHERE list_id=? AND group_id=?", (list_id, group_id))
            db.run("DELETE FROM groups WHERE id=?", (group_id,))
        return self.view(list_id)

    def set_layout(self, list_id: int, groups: list[dict], ungrouped: list[str]) -> dict:
        """整个表的排法：groups = [{"id": 分组, "symbols": [...]}]（分组按给的先后排），ungrouped = [...]。
        拖动以后页面把整个表的排法发过来。表里有、排法里没提到的股票放到未分组的最后；排法里有、表里没有的报错。"""
        self._check_list(list_id)
        known_groups = {g["id"] for g in self.db.all("SELECT id FROM groups WHERE list_id=?", (list_id,))}
        given_ids = [int(g.get("id")) for g in groups]
        if len(set(given_ids)) != len(given_ids) or not set(given_ids) <= known_groups:
            raise WatchlistError("排法里的分组和这个自选表对不上，请刷新后再试")
        items = {r["symbol"]: r for r in self._items(list_id)}
        placed: list[tuple[str, int | None]] = []
        seen = set()
        for g in groups:
            for s in g.get("symbols") or []:
                placed.append((str(s), int(g["id"])))
        placed += [(str(s), None) for s in ungrouped or []]
        for s, _ in placed:
            if s not in items:
                raise WatchlistError(f"{s} 不在这个自选表里，请刷新后再试")
            if s in seen:
                raise WatchlistError(f"{s} 在排法里出现了两次")
            seen.add(s)
        placed += [(s, None) for s in items if s not in seen]
        with self.db.transaction() as db:
            for order, gid in enumerate(given_ids):
                db.run("UPDATE groups SET sort=? WHERE id=?", (order + 1, gid))
            for order, (s, gid) in enumerate(placed):
                if list_id == DEFAULT_LIST:
                    db.run("INSERT INTO items(list_id, symbol, group_id, sort, added_at) VALUES (?,?,?,?,?) "
                           "ON CONFLICT(list_id, symbol) DO UPDATE SET group_id=excluded.group_id, sort=excluded.sort",
                           (DEFAULT_LIST, s, gid, order + 1, time.time()))
                else:
                    db.run("UPDATE items SET group_id=?, sort=? WHERE list_id=? AND symbol=?", (gid, order + 1, list_id, s))
        return self.view(list_id)
