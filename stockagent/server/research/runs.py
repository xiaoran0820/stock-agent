"""运行记录：每个做完的研究任务（因子、模型、配置、回测、扫描、滚动验证、稳健性检查、留出期验证、笔记本里的回测）
都记成一次运行，服务重启以后还在，笔记本里 `q.run(编号)` 读的就是它。

每次运行冻结：规格（参数）、代码（公式的原文，或者 Python 代码的全文）、数据的指纹（哪个股票池、哪个版本、日期范围、
几只、收盘价和复权因子的摘要）、在哪儿跑的（本机 / 笔记本 / Colab）、是哪个程序算的（stockagent/program.py：版本号、
代码摘要，从源码跑时再加提交号和没提交的改动；记录它的那个进程自己的，笔记本里跑的记笔记本内核那个进程的）。
在 Colab 上跑的另记导出笔记本时的程序（result["colab"]["program"]，导回的那一步给的；没给就是没记下）。
这一项是 2026-12-26 加的：以前的运行没有，页面上写"没有记录"。完整结果存成压缩的 JSON 文件
（`research/runs/<编号>.json.gz`），库里只放摘要。行情本身不复制进每次运行（那样每次几十 MB）：
数据仓更新以后，拿指纹对一下就知道数据变没变；成果库里的东西另存它算出来的值（library.py）。

最多留 KEEP 次，多了删最旧的（成果库引用着的不删）。
"""

from __future__ import annotations

import gzip
import hashlib
import json
import sqlite3
import threading
from pathlib import Path

import numpy as np

from ... import program as program_mod
from .common import ResearchError, day_str, jsonable, now_iso
from .db import ResearchDB, dumps, loads

KEEP = 300
WHERE = {"local": "本机", "notebook": "笔记本", "colab": "Colab"}
KIND_NAMES = {"factor": "因子评估", "model": "模型评估", "allocation": "资产配置", "backtest": "组合回测", "sweep": "参数扫描",
              "walk": "滚动验证", "robust": "稳健性检查", "holdout": "留出期验证",
              "rl_tune": "强化学习调参"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, created_at TEXT NOT NULL, place TEXT NOT NULL,
    pool TEXT NOT NULL DEFAULT '', strategy_key TEXT NOT NULL DEFAULT '', spec TEXT NOT NULL DEFAULT '{}',
    code TEXT NOT NULL DEFAULT '', data TEXT NOT NULL DEFAULT '{}', summary TEXT NOT NULL DEFAULT '{}', size INTEGER DEFAULT 0,
    program TEXT NOT NULL DEFAULT '{}');
"""
NO_PROGRAM = "没有记录（这次运行是加上这一项以前记的）"
NO_COLAB_PROGRAM = "没有记下（导回的这一步没有把导出时的程序传过来）"


def fingerprint(panel) -> dict:
    """数据的指纹：同一份数据得到同一个摘要（日期、代码、收盘价、复权因子的字节；「按当时的成分股」的池再加每天的名单
    panel.member，前面先放一个 b"member" 隔开）。没有名单的池不加这一段，摘要和加名单以前一模一样，已有的记录还对得上。"""
    h = hashlib.sha256()
    h.update(np.asarray(panel.dates).astype("datetime64[D]").astype("int64").tobytes())
    h.update("\n".join(panel.symbols).encode("utf-8"))
    h.update(np.ascontiguousarray(panel.close, dtype=float).tobytes())
    h.update(np.ascontiguousarray(panel.factor, dtype=float).tobytes())
    member = getattr(panel, "member", None)
    if member is not None:
        h.update(b"member")
        h.update(np.ascontiguousarray(member, dtype=bool).tobytes())
    return {"pool": panel.pool, "version": panel.version, "market": panel.market, "first": day_str(panel.dates[0]),
            "last": day_str(panel.dates[-1]), "days": len(panel.dates), "symbols": len(panel.symbols),
            "digest": h.hexdigest()[:16]}


def program_of(place: str, result: dict) -> dict:
    """这次运行记哪个程序：本进程的；在 Colab 上跑的再加上导出笔记本时的那一份（没给就是 None，页面上写没记下）。"""
    out = program_mod.info()
    if place == "colab":
        colab = result.get("colab") if isinstance(result.get("colab"), dict) else {}
        out["colab"] = colab.get("program") if isinstance(colab.get("program"), dict) else None
    return out


def program_text(p: dict | None) -> str:
    """给人看的一句（运行记录页的"程序"那一行）。"""
    if not isinstance(p, dict) or not p:
        return NO_PROGRAM
    if "colab" not in p:
        return program_mod.describe(p)
    colab = program_mod.describe(p["colab"]) if p.get("colab") else NO_COLAB_PROGRAM
    return f"导回以后在本机算的：{program_mod.describe(p)}；在 Colab 上跑的代码是导出笔记本时的那一份：{colab}"


def code_of(spec: dict) -> str:
    """规格里给人看的"代码"：公式、特征公式，或者 Python 代码的全文。"""
    sig = spec.get("signal") if isinstance(spec.get("signal"), dict) else spec
    if sig.get("code"):
        return str(sig["code"])
    if sig.get("formula"):
        return str(sig["formula"])
    if sig.get("features"):
        return "\n".join(sig["features"])
    return ""


def headline(kind: str, result: dict) -> dict:
    """一次运行的几个关键数（列表里显示、成果库里引用）。"""
    try:
        if kind in ("backtest", "holdout") and "summary" in result and "strategy" in result["summary"]:
            s = result["summary"]
            out = {k: s["strategy"].get(k) for k in ("sharpe", "total_return", "annual_return", "max_drawdown", "orders")}
            out["buy_hold_return"] = s.get("buy_hold", {}).get("total_return")
            if "tries" in result:
                out["tries"] = result["tries"]
            return out
        if kind in ("factor", "model", "holdout") and "summary" in result:
            s = result["summary"]
            return {k: s.get(k) for k in ("ic_mean", "t", "icir", "long_short_net_annual", "days")}
        if kind == "allocation" and "methods" in result:
            return {m["id"]: (m.get("summary") or {}).get("sharpe") for m in result["methods"]}
        if kind == "sweep":
            return {"best": result.get("best"), "tries": result.get("tries")}
        if kind == "walk":
            return {"efficiency": result.get("efficiency"), "mean_oos": result.get("mean_oos"), "tries": result.get("tries")}
        if kind == "robust":
            return {"tally": result.get("tally"), "tries": result.get("tries")}
        if kind == "rl_tune" and isinstance(result.get("tune"), dict):     # 在 Colab 上跑的调参（colab_rl.py）
            t = result["tune"]
            hold = ((t.get("test_summary") or {}).get("holdout") or {}).get("best") or {}
            return {"best_score": (t.get("table") or [{}])[0].get("score"), "holdout_sharpe": hold.get("sharpe"),
                    "holdout_bh_sharpe": hold.get("bh_sharpe"), "tries": result.get("tries"),
                    "lookahead_ok": (result.get("lookahead") or {}).get("ok")}
    except (TypeError, AttributeError):
        return {}
    return {}


class Runs:
    def __init__(self, db: ResearchDB, root: Path, keep: int = KEEP) -> None:
        self.db = db
        self.dir = Path(root) / "runs"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.keep = keep
        self._lock = threading.Lock()
        with db._lock:
            db._conn.executescript(SCHEMA)
            cols = {r[1] for r in db._conn.execute("PRAGMA table_info(runs)")}
            if "program" not in cols:            # 2026-12-26 以前的库没有这一列：补上，旧的运行是 '{}'（没有记录）
                try:
                    db._conn.execute("ALTER TABLE runs ADD COLUMN program TEXT NOT NULL DEFAULT '{}'")
                except sqlite3.OperationalError as exc:      # 笔记本内核同时开着这个库，它先补上了
                    if "duplicate column" not in str(exc).lower():
                        raise
            db._conn.commit()

    def path(self, run_id: str) -> Path:
        if not run_id or not all(c in "0123456789abcdef" for c in run_id) or len(run_id) > 32:
            raise ResearchError("运行编号不对")
        return self.dir / f"{run_id}.json.gz"

    def save(self, run_id: str, kind: str, title: str, result: dict, *, place: str = "local",
             pinned: set[str] | None = None) -> dict:
        """记一次运行（同一个编号再记就覆盖）。result 里要有 spec；数据的指纹在 result["data"]。"""
        if place not in WHERE:
            raise ResearchError("在哪儿跑的只能是 " + " / ".join(WHERE))
        result = jsonable(result)
        spec = result.get("spec") or {}
        raw = json.dumps(result, ensure_ascii=False, default=str).encode("utf-8")
        blob = gzip.compress(raw, compresslevel=5)
        with self._lock:
            self.path(run_id).write_bytes(blob)
            from .specs import strategy_key
            skey = ""
            if isinstance(spec, dict) and spec.get("kind") == "backtest":
                skey = strategy_key(spec)
            self.db.execute(
                "INSERT INTO runs (id, kind, title, created_at, place, pool, strategy_key, spec, code, data, summary, size, "
                "program) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET kind=excluded.kind, "
                "title=excluded.title, place=excluded.place, pool=excluded.pool, strategy_key=excluded.strategy_key, "
                "spec=excluded.spec, code=excluded.code, data=excluded.data, summary=excluded.summary, size=excluded.size, "
                "program=excluded.program",
                (run_id, kind, title[:200], now_iso(), place, str(spec.get("pool") or (spec.get("base") or {}).get("pool") or ""),
                 skey, dumps(spec), code_of(spec if spec.get("kind") != "sweep" else spec.get("base") or {}),
                 dumps(result.get("data") or {}), dumps(jsonable(headline(kind, result))), len(blob),
                 dumps(jsonable(program_of(place, result)))))
            self._prune(pinned or set())
        return self.get(run_id, with_result=False)

    def _prune(self, pinned: set[str]) -> None:
        rows = self.db.rows("SELECT id FROM runs ORDER BY created_at DESC, id DESC")
        for r in rows[self.keep:]:
            if r["id"] in pinned:
                continue
            self.db.execute("DELETE FROM runs WHERE id=?", (r["id"],))
            self.path(r["id"]).unlink(missing_ok=True)

    def _row(self, r: dict) -> dict:
        return {"id": r["id"], "kind": r["kind"], "kind_name": KIND_NAMES.get(r["kind"], r["kind"]), "title": r["title"],
                "created_at": r["created_at"], "place": r["place"], "place_name": WHERE.get(r["place"], r["place"]),
                "pool": r["pool"], "strategy_key": r["strategy_key"], "code": r["code"], "data": loads(r["data"], {}),
                "summary": loads(r["summary"], {}), "spec": loads(r["spec"], {}), "size": r["size"],
                "program": loads(r.get("program"), {}), "program_text": program_text(loads(r.get("program"), {}))}

    def list(self, kind: str | None = None, pool: str | None = None, strategy_key: str | None = None,
             limit: int = 100) -> list[dict]:
        sql, args = "SELECT * FROM runs WHERE 1=1", []
        for col, v in (("kind", kind), ("pool", pool), ("strategy_key", strategy_key)):
            if v:
                sql += f" AND {col}=?"
                args.append(v)
        sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
        args.append(max(1, min(int(limit), 500)))
        return [self._row(r) for r in self.db.rows(sql, tuple(args))]

    def get(self, run_id: str, with_result: bool = True) -> dict | None:
        self.path(run_id)
        r = self.db.row("SELECT * FROM runs WHERE id=?", (run_id,))
        if r is None:
            return None
        out = self._row(r)
        if with_result:
            out["result"] = self.result(run_id)
        return out

    def result(self, run_id: str) -> dict:
        p = self.path(run_id)
        if not p.exists():
            raise ResearchError("这次运行的结果文件不在了")
        return json.loads(gzip.decompress(p.read_bytes()).decode("utf-8"))
