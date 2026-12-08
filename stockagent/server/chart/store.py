"""图表模块自己的存储：`settings.data_dir / "chart.db"`（SQLite，单用户，一把锁）。

- 画线：按（股票, 图层）存一份当前的线，图层 = 周期（砖形图等不按时间的图另起一层：`day:renko`，
  因为它们的横轴不是日期，线画不到一起）。每次改动前把原来的整份压缩后存进撤销栈，最多 100 步；
  撤销、重做也是整份换。带版本号：前端拿着旧版本来改会得到 409，重新取了再改（两个窗口开着同一张图时不互相覆盖）。
- 警报、警报日志（留 90 天）、模板、图上的笔记、自己写的公式、工作台布局。
"""

from __future__ import annotations

import json
import math
import re
import secrets
import sqlite3
import threading
import time
import zlib
from pathlib import Path

from .library import ChartError

SCHEMA = """
CREATE TABLE IF NOT EXISTS drawings (
    symbol TEXT NOT NULL, layer TEXT NOT NULL, version INTEGER NOT NULL, items TEXT NOT NULL, updated_at REAL NOT NULL,
    PRIMARY KEY (symbol, layer));
CREATE TABLE IF NOT EXISTS drawing_steps (
    symbol TEXT NOT NULL, layer TEXT NOT NULL, stack TEXT NOT NULL, seq INTEGER NOT NULL, items BLOB NOT NULL,
    PRIMARY KEY (symbol, layer, stack, seq));
CREATE TABLE IF NOT EXISTS alerts (
    id TEXT PRIMARY KEY, created_at REAL NOT NULL, updated_at REAL NOT NULL, status TEXT NOT NULL,
    payload TEXT NOT NULL, state TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS alert_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, alert_id TEXT NOT NULL, fired_at REAL NOT NULL, payload TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_alert_log_time ON alert_log(fired_at);
CREATE TABLE IF NOT EXISTS templates (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS notes (
    id TEXT PRIMARY KEY, symbol TEXT NOT NULL, t TEXT NOT NULL, text TEXT NOT NULL,
    created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS idx_notes_symbol ON notes(symbol, t);
CREATE TABLE IF NOT EXISTS formulas (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

UNDO_STEPS = 100
MAX_DRAWINGS = 500              # 一张图（一只股票的一个图层）最多多少条线
MAX_ITEM_BYTES = 4000
LOG_DAYS = 90
MAX_ALERTS = 200
MAX_TEMPLATES = 100
MAX_FORMULAS = 200
MAX_NOTES = 2000                # 一只股票
MAX_LAYOUT_BYTES = 60000

# 画线的种类和要几个点
KINDS = {
    "trendline": ("趋势线", 2), "ray": ("射线", 2), "extended": ("直线", 2), "hline": ("水平线", 1),
    "hray": ("水平射线", 1), "vline": ("竖线", 1), "channel": ("平行通道", 3), "rect": ("矩形", 2),
    "fib": ("斐波那契回撤", 2), "text": ("文字", 1), "measure": ("量尺", 2), "vprofile": ("成交量分布（选定区间）", 2),
    "arrow": ("箭头", 2),
}
FIB_LEVELS = (0.0, 0.236, 0.382, 0.5, 0.618, 0.786, 1.0)
_ID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_T = re.compile(r"^\d{4}-\d{2}-\d{2}( \d{2}:\d{2})?$")
_COLOR = re.compile(r"^(#[0-9a-fA-F]{6}|c[1-6]|up|down|muted|accent)$")
_SYMBOL = re.compile(r"^[A-Z0-9.^_-]{1,20}$")
_LAYER = re.compile(r"^(day|week|month|1m|5m|15m|30m|60m)(:(renko|kagi|point_figure|line_break|range))?$")


def new_id() -> str:
    return secrets.token_urlsafe(9).replace("-", "a").replace("_", "b")


def _num(v, what: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ChartError(f"{what}要是数字")
    return float(v)


def _text(v, what: str, limit: int, empty: bool = True) -> str:
    if v is None:
        v = ""
    if not isinstance(v, str):
        raise ChartError(f"{what}要是文字")
    v = v.strip()
    if not empty and not v:
        raise ChartError(f"{what}不能是空的")
    if len(v) > limit:
        raise ChartError(f"{what}最长 {limit} 个字")
    return v


def check_symbol(symbol: str) -> str:
    s = str(symbol or "").upper()
    if not _SYMBOL.match(s):
        raise ChartError("股票代码不对")
    return s


def check_layer(layer: str) -> str:
    if not isinstance(layer, str) or not _LAYER.match(layer):
        raise ChartError("图层只能是周期（day / week / month / 分钟），或者 周期:砖形图类型")
    return layer


def check_time(t, what: str = "时间") -> str:
    if not isinstance(t, str) or not _T.match(t):
        raise ChartError(f"{what}要写成 2024-05-06 或 2024-05-06 10:30")
    return t


def check_drawing(item: dict) -> dict:
    """检查一条线，只留认识的字段。"""
    if not isinstance(item, dict):
        raise ChartError("每条线要是一个对象")
    kind = item.get("kind")
    if kind not in KINDS:
        raise ChartError(f"不认识的画线：{str(kind)[:20]}")
    name, npts = KINDS[kind]
    pts = item.get("points")
    if not isinstance(pts, list) or len(pts) != npts:
        raise ChartError(f"{name}要 {npts} 个点")
    points = []
    for p in pts:
        if not isinstance(p, dict):
            raise ChartError("点要写成 {t, p}")
        points.append({"t": check_time(p.get("t"), "点的时间"), "p": _num(p.get("p"), "点的价格")})
    did = item.get("id") or new_id()
    if not isinstance(did, str) or not _ID.match(did):
        raise ChartError("线的 id 只能用字母、数字、- 和 _")
    style = item.get("style") or {}
    if not isinstance(style, dict):
        raise ChartError("样式要是一个对象")
    out_style: dict = {}
    if "color" in style:
        if not isinstance(style["color"], str) or not _COLOR.match(style["color"]):
            raise ChartError("颜色要写成 #RRGGBB 或调色板里的名字")
        out_style["color"] = style["color"]
    if "width" in style:
        w = _num(style["width"], "线宽")
        if not 1 <= w <= 4:
            raise ChartError("线宽 1 到 4")
        out_style["width"] = int(w)
    for flag in ("dash", "fill", "extend_left", "extend_right", "locked", "hidden"):
        if flag in style:
            out_style[flag] = bool(style[flag])
    if "levels" in style:
        lv = style["levels"]
        if not isinstance(lv, list) or not 1 <= len(lv) <= 16:
            raise ChartError("斐波那契的档位要 1 到 16 个")
        out_style["levels"] = [_num(x, "档位") for x in lv]
        if any(not -5 <= x <= 5 for x in out_style["levels"]):
            raise ChartError("斐波那契的档位在 −5 到 5 之间")
    if "rows" in style:
        r = _num(style["rows"], "价位格数")
        if not 4 <= r <= 200:
            raise ChartError("价位格数 4 到 200")
        out_style["rows"] = int(r)
    out = {"id": did, "kind": kind, "points": points, "style": out_style,
           "text": _text(item.get("text"), "文字", 300)}
    if kind == "text" and not out["text"]:
        raise ChartError("文字标注要写点字")
    if len(json.dumps(out, ensure_ascii=False).encode()) > MAX_ITEM_BYTES:
        raise ChartError("这条线的内容太长了")
    return out


def _pack(items: list) -> bytes:
    return zlib.compress(json.dumps(items, ensure_ascii=False, separators=(",", ":")).encode(), 6)


def _unpack(blob: bytes) -> list:
    return json.loads(zlib.decompress(blob).decode())


class ChartStore:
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

    # ------------------------------------------------------------ 画线 ----

    def _steps(self, symbol: str, layer: str, stack: str) -> int:
        row = self._one("SELECT COUNT(*) AS n FROM drawing_steps WHERE symbol=? AND layer=? AND stack=?",
                        (symbol, layer, stack))
        return int(row["n"]) if row else 0

    def drawings(self, symbol: str, layer: str) -> dict:
        symbol, layer = check_symbol(symbol), check_layer(layer)
        row = self._one("SELECT version, items FROM drawings WHERE symbol=? AND layer=?", (symbol, layer))
        return {"symbol": symbol, "layer": layer, "version": int(row["version"]) if row else 0,
                "items": json.loads(row["items"]) if row else [],
                "undo": self._steps(symbol, layer, "undo"), "redo": self._steps(symbol, layer, "redo")}

    def all_drawings(self, symbol: str) -> dict[str, list]:
        symbol = check_symbol(symbol)
        return {r["layer"]: json.loads(r["items"]) for r in
                self._all("SELECT layer, items FROM drawings WHERE symbol=?", (symbol,))}

    def _write(self, symbol: str, layer: str, items: list, version: int) -> None:
        self._db.execute("INSERT INTO drawings VALUES (?,?,?,?,?) ON CONFLICT(symbol, layer) DO UPDATE SET "
                         "version=excluded.version, items=excluded.items, updated_at=excluded.updated_at",
                         (symbol, layer, version, json.dumps(items, ensure_ascii=False), time.time()))

    def _push(self, symbol: str, layer: str, stack: str, items: list) -> None:
        row = self._db.execute("SELECT MAX(seq) FROM drawing_steps WHERE symbol=? AND layer=? AND stack=?",
                               (symbol, layer, stack)).fetchone()
        seq = (row[0] or 0) + 1
        self._db.execute("INSERT INTO drawing_steps VALUES (?,?,?,?,?)", (symbol, layer, stack, seq, _pack(items)))
        self._db.execute("DELETE FROM drawing_steps WHERE symbol=? AND layer=? AND stack=? AND seq <= ?",
                         (symbol, layer, stack, seq - UNDO_STEPS))

    def _pop(self, symbol: str, layer: str, stack: str) -> list | None:
        row = self._db.execute("SELECT seq, items FROM drawing_steps WHERE symbol=? AND layer=? AND stack=? "
                               "ORDER BY seq DESC LIMIT 1", (symbol, layer, stack)).fetchone()
        if row is None:
            return None
        self._db.execute("DELETE FROM drawing_steps WHERE symbol=? AND layer=? AND stack=? AND seq=?",
                         (symbol, layer, stack, row["seq"]))
        return _unpack(row["items"])

    def apply(self, symbol: str, layer: str, base: int | None, ops: list) -> dict:
        """一批改动（一步撤销）：add / update / remove / clear。base 是前端手里的版本号，对不上抛 StaleError。"""
        symbol, layer = check_symbol(symbol), check_layer(layer)
        if not isinstance(ops, list) or not ops or len(ops) > MAX_DRAWINGS:
            raise ChartError(f"一次要改 1 到 {MAX_DRAWINGS} 处")
        with self._lock:
            cur = self.drawings(symbol, layer)
            if base is not None and base != cur["version"]:
                raise StaleError(cur)
            items = [dict(x) for x in cur["items"]]
            for op in ops:
                if not isinstance(op, dict):
                    raise ChartError("每处改动要是一个对象")
                kind = op.get("op")
                if kind == "add":
                    item = check_drawing(op.get("item"))
                    if any(x["id"] == item["id"] for x in items):
                        raise ChartError("这条线已经有了（id 重复）")
                    items.append(item)
                elif kind == "update":
                    item = check_drawing({**(op.get("item") or {}), "id": op.get("id")})
                    at = next((i for i, x in enumerate(items) if x["id"] == item["id"]), None)
                    if at is None:
                        raise ChartError("要改的线不在了")
                    items[at] = item
                elif kind == "remove":
                    before = len(items)
                    items = [x for x in items if x["id"] != op.get("id")]
                    if len(items) == before:
                        raise ChartError("要删的线不在了")
                elif kind == "clear":
                    items = []
                else:
                    raise ChartError(f"不认识的改动：{str(kind)[:20]}")
            if len(items) > MAX_DRAWINGS:
                raise ChartError(f"一张图最多 {MAX_DRAWINGS} 条线")
            if items == cur["items"]:
                return cur
            self._db.execute("BEGIN")
            try:
                self._push(symbol, layer, "undo", cur["items"])
                self._db.execute("DELETE FROM drawing_steps WHERE symbol=? AND layer=? AND stack='redo'",
                                 (symbol, layer))
                self._write(symbol, layer, items, cur["version"] + 1)
                self._db.execute("COMMIT")
            except Exception:
                self._db.execute("ROLLBACK")
                raise
            return self.drawings(symbol, layer)

    def step(self, symbol: str, layer: str, direction: str) -> dict:
        """撤销（undo）或重做（redo）一步；没有可撤销的就原样返回。"""
        symbol, layer = check_symbol(symbol), check_layer(layer)
        if direction not in ("undo", "redo"):
            raise ChartError("只能撤销或重做")
        other = "redo" if direction == "undo" else "undo"
        with self._lock:
            cur = self.drawings(symbol, layer)
            self._db.execute("BEGIN")
            try:
                items = self._pop(symbol, layer, direction)
                if items is None:
                    self._db.execute("ROLLBACK")
                    return cur
                self._push(symbol, layer, other, cur["items"])
                self._write(symbol, layer, items, cur["version"] + 1)
                self._db.execute("COMMIT")
            except Exception:
                self._db.execute("ROLLBACK")
                raise
            return self.drawings(symbol, layer)

    # ------------------------------------------------------------ 警报 ----

    def alerts(self, status: str | None = None) -> list[dict]:
        rows = self._all("SELECT * FROM alerts" + (" WHERE status=?" if status else "") + " ORDER BY created_at",
                         (status,) if status else ())
        return [self._alert(r) for r in rows]

    def alert(self, aid: str) -> dict | None:
        row = self._one("SELECT * FROM alerts WHERE id=?", (str(aid),))
        return self._alert(row) if row else None

    @staticmethod
    def _alert(row: dict) -> dict:
        return {**json.loads(row["payload"]), "id": row["id"], "status": row["status"], "created_at": row["created_at"],
                "updated_at": row["updated_at"], "state": json.loads(row["state"])}

    def add_alert(self, payload: dict) -> dict:
        n = self._one("SELECT COUNT(*) AS n FROM alerts")["n"]
        if n >= MAX_ALERTS:
            raise ChartError(f"警报最多 {MAX_ALERTS} 个，先删掉一些")
        aid, now = new_id(), time.time()
        self._run("INSERT INTO alerts VALUES (?,?,?,?,?,?)",
                  (aid, now, now, "active", json.dumps(payload, ensure_ascii=False), "{}"))
        return self.alert(aid)

    def update_alert(self, aid: str, payload: dict | None = None, status: str | None = None,
                     state: dict | None = None) -> dict | None:
        cur = self._one("SELECT * FROM alerts WHERE id=?", (str(aid),))
        if cur is None:
            return None
        self._run("UPDATE alerts SET payload=?, status=?, state=?, updated_at=? WHERE id=?",
                  (json.dumps(payload, ensure_ascii=False) if payload is not None else cur["payload"],
                   status or cur["status"], json.dumps(state, ensure_ascii=False) if state is not None else cur["state"],
                   time.time(), str(aid)))
        return self.alert(aid)

    def delete_alert(self, aid: str) -> bool:
        return self._run("DELETE FROM alerts WHERE id=?", (str(aid),)) > 0

    def log_fire(self, aid: str, payload: dict, at: float | None = None) -> dict:
        at = time.time() if at is None else at
        with self._lock:
            cur = self._db.execute("INSERT INTO alert_log (alert_id, fired_at, payload) VALUES (?,?,?)",
                                   (aid, at, json.dumps(payload, ensure_ascii=False)))
            self._db.execute("DELETE FROM alert_log WHERE fired_at < ?", (at - LOG_DAYS * 86400,))
            return {"id": cur.lastrowid, "alert_id": aid, "fired_at": at, **payload}

    def alert_log(self, after: int = 0, limit: int = 200, alert_id: str | None = None) -> list[dict]:
        sql = "SELECT * FROM alert_log WHERE id > ?" + (" AND alert_id=?" if alert_id else "") + " ORDER BY id DESC LIMIT ?"
        args = (int(after), alert_id, int(limit)) if alert_id else (int(after), int(limit))
        return [{"id": r["id"], "alert_id": r["alert_id"], "fired_at": r["fired_at"], **json.loads(r["payload"])}
                for r in self._all(sql, args)]

    def last_log_id(self) -> int:
        row = self._one("SELECT MAX(id) AS n FROM alert_log")
        return int(row["n"] or 0)

    # ------------------------------------------------------------ 模板、公式 ----

    def _named(self, table: str) -> list[dict]:
        return [{"id": r["id"], "name": r["name"], "created_at": r["created_at"], "updated_at": r["updated_at"],
                 **json.loads(r["payload"])} for r in self._all(f"SELECT * FROM {table} ORDER BY created_at")]

    def _save_named(self, table: str, limit: int, what: str, name: str, payload: dict, rid: str | None) -> dict:
        now = time.time()
        body = json.dumps(payload, ensure_ascii=False)
        if len(body.encode()) > 40000:
            raise ChartError(f"这个{what}太大了")
        if rid:
            if self._run(f"UPDATE {table} SET name=?, payload=?, updated_at=? WHERE id=?", (name, body, now, rid)) == 0:
                raise ChartError(f"这个{what}不在了")
        else:
            if self._one(f"SELECT COUNT(*) AS n FROM {table}")["n"] >= limit:
                raise ChartError(f"{what}最多 {limit} 个")
            rid = new_id()
            self._run(f"INSERT INTO {table} VALUES (?,?,?,?,?)", (rid, name, now, now, body))
        return next(x for x in self._named(table) if x["id"] == rid)

    def templates(self) -> list[dict]:
        return self._named("templates")

    def save_template(self, name: str, payload: dict, tid: str | None = None) -> dict:
        return self._save_named("templates", MAX_TEMPLATES, "模板", _text(name, "模板名", 40, empty=False), payload, tid)

    def delete_template(self, tid: str) -> bool:
        return self._run("DELETE FROM templates WHERE id=?", (str(tid),)) > 0

    def formulas(self) -> list[dict]:
        return self._named("formulas")

    def formula(self, fid: str) -> dict | None:
        return next((x for x in self.formulas() if x["id"] == fid), None)

    def save_formula(self, name: str, payload: dict, fid: str | None = None) -> dict:
        return self._save_named("formulas", MAX_FORMULAS, "公式", _text(name, "公式名", 30, empty=False), payload, fid)

    def delete_formula(self, fid: str) -> bool:
        return self._run("DELETE FROM formulas WHERE id=?", (str(fid),)) > 0

    # ------------------------------------------------------------ 笔记 ----

    def notes(self, symbol: str) -> list[dict]:
        return self._all("SELECT id, symbol, t, text, created_at, updated_at FROM notes WHERE symbol=? ORDER BY t",
                         (check_symbol(symbol),))

    def save_note(self, symbol: str, t: str, text: str, nid: str | None = None) -> dict:
        symbol, t = check_symbol(symbol), check_time(t, "笔记的日期")
        text = _text(text, "笔记", 500, empty=False)
        now = time.time()
        if nid:
            if self._run("UPDATE notes SET t=?, text=?, updated_at=? WHERE id=? AND symbol=?",
                         (t, text, now, nid, symbol)) == 0:
                raise ChartError("这条笔记不在了")
        else:
            if self._one("SELECT COUNT(*) AS n FROM notes WHERE symbol=?", (symbol,))["n"] >= MAX_NOTES:
                raise ChartError(f"一只股票最多 {MAX_NOTES} 条笔记")
            nid = new_id()
            self._run("INSERT INTO notes VALUES (?,?,?,?,?,?)", (nid, symbol, t, text, now, now))
        return self._one("SELECT id, symbol, t, text, created_at, updated_at FROM notes WHERE id=?", (nid,))

    def delete_note(self, nid: str) -> bool:
        return self._run("DELETE FROM notes WHERE id=?", (str(nid),)) > 0

    # ------------------------------------------------------------ 布局 ----

    def get_kv(self, key: str):
        row = self._one("SELECT value FROM kv WHERE key=?", (key,))
        return json.loads(row["value"]) if row else None

    def set_kv(self, key: str, value) -> None:
        body = json.dumps(value, ensure_ascii=False)
        if len(body.encode()) > MAX_LAYOUT_BYTES:
            raise ChartError("要存的东西太大了")
        self._run("INSERT INTO kv VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, body))


class StaleError(ChartError):
    """前端手里的画线版本旧了（别的窗口改过）。current 是现在的样子。"""

    def __init__(self, current: dict) -> None:
        super().__init__("这张图的画线在别处改过了，已经换成最新的，请再改一次")
        self.current = current
