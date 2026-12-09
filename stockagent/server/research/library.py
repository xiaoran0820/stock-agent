"""成果库：存因子、模型、策略和结果，笔记本里 `q.library.read(名字)` 读的就是这里。

- **存之前查"偷看未来"**（照 Talyx 的 `library_publish.py`）：用全部（留出期以前的）数据算一遍值，再把数据截在
  这段时间的 55%、75%、92% 处各重算一遍；截断点以前的每个值都要和全部数据算的一样（相对误差 1e-6、绝对误差 1e-9 以内）。
  用全部数据有值、截断以后没了，也算变了。有一个值变了就不入库，并指出是哪只股票、哪一天、截在哪天时变的。
  因子和模型查打分；策略查打分和每个调仓日的目标权重（第二天开盘成交的，截断那天本来就定不了，不比）。留出期永远不用来查。
- 存进去的是：规格（参数）、代码、算出来的值（压缩的 npz，按日期 × 股票）、数据的指纹、这次的几个关键数（因子是 IC、t、
  多空收益；策略是夏普、收益、回撤和同期买入持有）。"结果"类只是钉住一次运行（不再算值，运行记录不会被删）。
- **一键更新**：数据仓有了新数据以后，用同一个规格重算、再查一遍，过了就换成新的值，每次更新记一行历史；没过就留着旧的、
  把原因记进历史。可以给某一项打开"自动更新"：服务每天看一次，先更新它用的股票池的数据，再更新它。
"""

from __future__ import annotations

import csv
import io
import json
import threading
import uuid
from pathlib import Path

import numpy as np

from . import factor as factor_mod
from . import specs
from . import strategy as strategy_mod
from .common import CONCLUSION, DISCLAIMER, ResearchError, day_str, jsonable, now_iso, num
from .db import dumps, loads
from .runs import KIND_NAMES as RUN_KIND_NAMES
from .runs import fingerprint, headline

CHECK_POINTS = (0.55, 0.75, 0.92)
RTOL, ATOL = 1e-6, 1e-9
KINDS = {"factor": "因子", "model": "模型", "strategy": "策略", "result": "结果"}
VALUE_NAMES = {"score": "打分", "weights": "目标权重"}
AUTO_EVERY = 24 * 3600
MAX_NAME = 60
RUN_TO_KIND = {"factor": "factor", "model": "model", "backtest": "strategy"}
TABLE_SOURCE = "notebook-table"     # 笔记本里用自己给的打分表跑的回测（qapi.TABLE_SOURCE）


# ---------------------------------------------------------------- 偷看未来 ----

def lookahead(panel, full: dict, compute, points=CHECK_POINTS) -> dict:
    """full = {名字: (数组 T×N, 末尾几行不比)}，是用整段数据算的；compute(截短的面板) 给同样形状的结果。"""
    t_len = len(panel.dates)
    done = []
    for f in points:
        c = int(f * (t_len - 1))
        try:
            cut = compute(panel.slice(0, c))
        except ResearchError as exc:
            had = any(np.isfinite(np.asarray(arr, dtype=float)[:max(0, c - tail) + 1]).any() for arr, tail in full.values())
            if had:                                    # 用全部数据时这之前已经有值，截短以后却算不出来：也算变了
                return {"ok": False, "point": f, "cutoff": day_str(panel.dates[c]), "what": None, "count": None,
                        "text": f"把数据截在 {day_str(panel.dates[c])}（这段时间的 {f:.0%} 处）重算时算不出来（{exc}），"
                                "而用全部数据算时这之前已经有值。"}
            done.append({"point": f, "cutoff": day_str(panel.dates[c]), "compared": 0, "skipped": str(exc)})
            continue
        compared = 0
        for name, (arr, tail) in full.items():
            last = c - tail
            if last < 0:
                continue
            a = np.asarray(arr, dtype=float)[:last + 1]
            b = np.asarray(cut[name][0], dtype=float)[:last + 1]
            have = np.isfinite(a)
            with np.errstate(invalid="ignore"):
                same = np.isfinite(b) & np.isclose(a, b, rtol=RTOL, atol=ATOL)
            bad = have & ~same
            compared += int(have.sum())
            if bad.any():
                rows, cols = np.nonzero(bad)
                k = int(np.lexsort((cols, rows))[0])
                i, j = int(rows[k]), int(cols[k])
                cut_v = float(b[i, j]) if np.isfinite(b[i, j]) else None
                what = VALUE_NAMES.get(name, name)
                return {"ok": False, "point": f, "cutoff": day_str(panel.dates[c]), "what": name, "what_name": what,
                        "date": day_str(panel.dates[i]), "symbol": panel.symbols[j], "name": panel.names[j],
                        "full": float(a[i, j]), "cut": cut_v, "count": int(bad.sum()),
                        "text": (f"把数据截在 {day_str(panel.dates[c])}（这段时间的 {f:.0%} 处）重算时，{panel.symbols[j]}"
                                 f"{('（' + panel.names[j] + '）') if panel.names[j] else ''} 在 {day_str(panel.dates[i])} 的{what}"
                                 f"从 {a[i, j]:.6g} 变成了 {'没有值' if cut_v is None else format(cut_v, '.6g')}"
                                 f"（这一次一共 {int(bad.sum())} 个值变了）：算这个值时用到了它以后的数据。")}
        done.append({"point": f, "cutoff": day_str(panel.dates[c]), "compared": compared})
    return {"ok": True, "points": done, "rtol": RTOL, "atol": ATOL,
            "text": "把数据截在 " + "、".join(f"{p['cutoff']}（{p['point']:.0%}）" for p in done) + " 重算，截断点以前的值都没变。"}


def _colab_only(spec: dict) -> bool:
    """只在 Colab 上跑的模型（深度学习模板，deep.py）：本机重算不了。"""
    sig = spec.get("signal") if isinstance(spec.get("signal"), dict) else spec
    return sig.get("model") == "mlp"


# ---------------------------------------------------------------- 成果库 ----

class Library:
    def __init__(self, research) -> None:
        self.r = research
        self.db = research.db
        self.dir = Path(research.root) / "library"
        self.dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    # ---- 读 ----
    def _item(self, row: dict, history: bool = False) -> dict:
        latest = loads(row["latest"], {})
        if latest.get("run_kind"):          # 「结果」：页面要的运行种类和标题直接带上（figures 就是那次运行的 summary）
            latest = dict(latest, run_kind_name=RUN_KIND_NAMES.get(latest["run_kind"], latest["run_kind"]),
                          run_title=self._run_title(latest.get("run")))
        out = {"id": row["id"], "kind": row["kind"], "kind_name": KINDS.get(row["kind"], row["kind"]), "name": row["name"],
               "spec": loads(row["spec"], {}), "created_at": row["created_at"], "updated_at": row["updated_at"],
               "auto_update": bool(row["auto_update"]), "check": loads(row["checks"], {}), "latest": latest,
               "note": row["note"], "has_values": (self.dir / f"{row['id']}.npz").exists()}
        if history:
            out["history"] = [dict(h, summary=loads(h["summary"], {})) for h in
                              self.db.rows("SELECT id, at, data_end, summary FROM library_history WHERE item=? ORDER BY id DESC",
                                           (row["id"],))]
        return out

    def _run_title(self, run_id) -> str | None:
        try:
            run = self.r.runs.get(str(run_id or ""), with_result=False)
        except ResearchError:
            return None
        return run["title"] if run else None

    def items(self, kind: str | None = None) -> list[dict]:
        rows = self.db.rows("SELECT * FROM library" + (" WHERE kind=?" if kind else "") + " ORDER BY updated_at DESC",
                            (kind,) if kind else ())
        return [self._item(r) for r in rows]

    def get(self, item_id: str) -> dict:
        row = self.db.row("SELECT * FROM library WHERE id=?", (item_id,))
        if row is None:
            raise ResearchError("成果库里没有这一项")
        return self._item(row, history=True)

    def find(self, name: str) -> dict:
        row = self.db.row("SELECT * FROM library WHERE name=?", (name,))
        if row is None:
            names = [r["name"] for r in self.db.rows("SELECT name FROM library ORDER BY updated_at DESC LIMIT 20")]
            raise ResearchError(f"成果库里没有叫「{name}」的" + ("。有：" + "、".join(names) if names else "（成果库是空的）"))
        return self._item(row, history=True)

    def pinned(self) -> set[str]:
        return {loads(r["latest"], {}).get("run") for r in self.db.rows("SELECT latest FROM library")} - {None}

    def values(self, item_id: str) -> dict:
        """存下的值：{"dates", "symbols", "names", 名字: 数组}。"""
        path = self.dir / f"{item_id}.npz"
        if not path.exists():
            raise ResearchError("这一项没有存值（「结果」类只钉住一次运行）")
        with np.load(path, allow_pickle=False) as z:
            out = {k: z[k] for k in z.files}
        out["dates"] = [day_str(d) for d in out["dates"].astype("datetime64[D]")]
        out["symbols"] = [str(s) for s in out["symbols"]]
        out["names"] = [str(s) for s in out["names"]]
        return out

    # ---- 存 ----
    def save_request(self, body: dict) -> dict:
        name = str(body.get("name") or "").strip()
        if not name:
            raise ResearchError("要给它起个名字")
        if len(name) > MAX_NAME:
            raise ResearchError(f"名字最多 {MAX_NAME} 个字")
        if self.db.row("SELECT id FROM library WHERE name=?", (name,)):
            raise ResearchError(f"成果库里已经有叫「{name}」的了：换个名字，或者去更新那一项")
        note = str(body.get("note") or "").strip()[:500]
        kind = body.get("kind")
        run_id = body.get("run")
        run = None
        if run_id:
            run = self.r.runs.get(str(run_id)[:32], with_result=False)
            if run is None:
                raise ResearchError("没有这次运行")
            table = ((run["spec"] or {}).get("signal") or {}).get("source") == TABLE_SOURCE
            colab_only = _colab_only(run["spec"] or {})
            if kind in (None, "", "auto"):
                kind = "result" if table or colab_only else RUN_TO_KIND.get(run["kind"], "result")
            if table and kind != "result":
                raise ResearchError("这次运行的打分是笔记本里给的表：没法重算，也没法查偷看未来，只能存成「结果」（钉住这次运行）")
            if run["kind"] == "rl_tune" and kind != "result":
                raise ResearchError("强化学习调参的运行只能存成「结果」（钉住这次运行）")
            if colab_only and kind != "result":
                raise ResearchError("这次运行用的是深度学习模板，只在 Colab 上训练，本机重算不了：只能存成「结果」（钉住这次运行，"
                                    "偷看未来的检查导回时已经做过，结果里写着）")
        if kind not in KINDS:
            raise ResearchError("能存的：" + " / ".join(f"{k}（{v}）" for k, v in KINDS.items()))
        if kind == "result":
            if run is None:
                raise ResearchError("「结果」要指定是哪一次运行（run）")
            return {"kind": kind, "name": name, "note": note, "run": run, "spec": run["spec"]}
        raw = run["spec"] if run is not None else body.get("spec") or {}
        if kind == "strategy":
            spec = specs.backtest_spec(raw)
        else:
            spec = specs.signal_spec(dict(raw, kind=kind))
        return {"kind": kind, "name": name, "note": note, "run": run, "spec": spec}

    def start_save(self, body: dict) -> dict:
        req = self.save_request(body or {})
        if req["kind"] != "result":
            self.r.warehouse.panel(req["spec"]["pool"])
        job = self.r.jobs.submit("library", f"存进成果库：{req['name']}", lambda job: self.run_save(job, req),
                                 params={"name": req["name"], "kind": req["kind"]})
        return {"job": job.public()}

    def run_save(self, job, req: dict) -> dict:
        with self._lock:
            if self.db.row("SELECT id FROM library WHERE name=?", (req["name"],)):
                raise ResearchError(f"成果库里已经有叫「{req['name']}」的了")
        item_id = uuid.uuid4().hex[:12]
        if req["kind"] == "result":
            run = req["run"]
            latest = {"run": run["id"], "run_kind": run["kind"], "figures": run["summary"], "data": run["data"],
                      "place": run["place"]}
            check = {"ok": None, "text": "「结果」钉住的是一次做完的运行，不再重算；偷看未来的检查在存因子、模型、策略时做。"}
            self._insert(item_id, req, check, latest, run["data"].get("last"))
            return {"saved": True, "item": self.get(item_id)}
        computed = self._compute(job, req["kind"], req["spec"])
        if not computed["check"]["ok"]:
            return {"saved": False, "check": computed["check"],
                    "notes": ["没有存进成果库：" + computed["check"]["text"], "改掉用到以后数据的地方再存。"]}
        if req["run"] is not None:
            computed["latest"]["run"] = req["run"]["id"]
        self._write_values(item_id, computed["values"])
        self._insert(item_id, req, computed["check"], computed["latest"], computed["latest"]["data"]["last"])
        return {"saved": True, "item": self.get(item_id), "notes": [computed["check"]["text"], DISCLAIMER, CONCLUSION]}

    def _insert(self, item_id: str, req: dict, check: dict, latest: dict, data_end: str | None) -> None:
        at = now_iso()
        self.db.execute("INSERT INTO library (id, kind, name, spec, created_at, updated_at, auto_update, checks, latest, note) "
                        "VALUES (?,?,?,?,?,?,0,?,?,?)",
                        (item_id, req["kind"], req["name"], dumps(req["spec"]), at, at, dumps(jsonable(check)),
                         dumps(jsonable(latest)), req["note"]))
        self.db.execute("INSERT INTO library_history (item, at, data_end, summary) VALUES (?,?,?,?)",
                        (item_id, at, data_end, dumps(jsonable({"event": "存入", "figures": latest.get("figures"),
                                                               "data": latest.get("data"), "check": check.get("ok")}))))

    def _write_values(self, item_id: str, values: dict) -> None:
        tmp = self.dir / f"{item_id}.tmp.npz"
        np.savez_compressed(tmp, **values)
        tmp.replace(self.dir / f"{item_id}.npz")

    # ---- 算值、查、关键数 ----
    def _compute(self, job, kind: str, spec: dict) -> dict:
        """用留出期以前的全部数据算值，查偷看未来，算关键数。"""
        pool = spec["pool"]
        panel, notes = self.r.sample(pool)
        signal = spec["signal"] if kind == "strategy" else spec

        def values_of(p, with_fit: bool = False):
            score, first, fit = self.r.signal_scores(signal, p, cancel=job)
            arrays = {"score": (score, 0)}
            if kind == "strategy":
                days, decisions, _ = strategy_mod.plan(p, score, first, spec)
                w = np.full(score.shape, np.nan)
                for d in days:
                    w[d] = decisions[d]
                arrays["weights"] = (w, 1 if spec["execution"] == "next_open" else 0)
            return (arrays, first, fit) if with_fit else arrays

        if job is not None:
            job.progress(0, len(CHECK_POINTS) + 2, "算值", "用全部数据算一遍")
        full, first, fit = values_of(panel, with_fit=True)

        def cut_values(p):
            if job is not None:
                job.check()
                job.progress(stage="查偷看未来", message=f"截到 {day_str(p.dates[-1])} 重算")
            return values_of(p)

        check = lookahead(panel, full, cut_values)
        latest = {"data": fingerprint(panel), "figures": {}, "notes": notes, "place": "local"}
        values = {"dates": np.asarray(panel.dates).astype("datetime64[D]"), "symbols": np.array(panel.symbols),
                  "names": np.array(panel.names)}
        values.update({k: np.asarray(v[0], dtype=float) for k, v in full.items()})
        if check["ok"]:
            if job is not None:
                job.progress(stage="关键数", message="算这次的关键数")
            latest["figures"] = self._figures(kind, spec, panel, full["score"][0], first, fit)
        return {"check": check, "values": values, "latest": latest}

    def _figures(self, kind: str, spec: dict, panel, score, first: int, fit) -> dict:
        if kind == "strategy":
            out = strategy_mod.run(panel, score, first, spec, fit)
            figs = headline("backtest", out)
            figs["tries"] = self.r.tries.count(specs.strategy_key(spec))
            figs["holdout"] = self.r.holdouts.counts(spec["pool"], specs.spec_key(spec))
            return figs
        i0 = max(first, panel.first_on_or_after(spec["start"]) if spec.get("start") else 0)
        res = factor_mod.evaluate(panel.slice(i0, len(panel.dates) - 1), score[i0:], horizon=spec["horizon"],
                                  groups=spec["groups"], execution=spec["execution"], cost_bps=spec["cost_bps"])
        figs = {k: res["summary"].get(k) for k in ("ic_mean", "t", "icir", "long_short_net_annual", "turnover", "days")}
        figs["holdout"] = self.r.holdouts.counts(spec["pool"], specs.spec_key(spec))
        return figs

    # ---- 更新 ----
    def start_update(self, item_id: str) -> dict:
        item = self.get(item_id)
        if item["kind"] == "result":
            raise ResearchError("「结果」钉住的是一次做完的运行，不能更新：重新跑一次再存")
        job = self.r.jobs.submit("library", f"更新成果库：{item['name']}", lambda job: self.run_update(job, item_id),
                                 params={"item": item_id}, key=f"library-update:{item_id}")
        return {"job": job.public()}

    def run_update(self, job, item_id: str) -> dict:
        item = self.get(item_id)
        before = item["latest"].get("data") or {}
        computed = self._compute(job, item["kind"], item["spec"])
        at = now_iso()
        data = computed["latest"]["data"]
        if not computed["check"]["ok"]:
            self.db.execute("INSERT INTO library_history (item, at, data_end, summary) VALUES (?,?,?,?)",
                            (item_id, at, data["last"], dumps(jsonable({"event": "更新没过检查", "check": computed["check"]}))))
            return {"updated": False, "check": computed["check"], "item": self.get(item_id),
                    "notes": ["这次没有更新（留着上一次的值）：" + computed["check"]["text"]]}
        latest = dict(computed["latest"], run=item["latest"].get("run"))
        self._write_values(item_id, computed["values"])
        self.db.execute("UPDATE library SET updated_at=?, checks=?, latest=? WHERE id=?",
                        (at, dumps(jsonable(computed["check"])), dumps(jsonable(latest)), item_id))
        changed = before.get("digest") != data["digest"]
        self.db.execute("INSERT INTO library_history (item, at, data_end, summary) VALUES (?,?,?,?)",
                        (item_id, at, data["last"], dumps(jsonable({"event": "更新", "figures": latest["figures"], "data": data,
                                                                     "data_changed": changed, "check": True}))))
        note = (f"数据从 {before.get('last')} 更新到 {data['last']}。" if changed else "数据没有变（指纹一样），值和关键数也一样。")
        return {"updated": True, "item": self.get(item_id), "notes": [note, computed["check"]["text"]]}

    def refresh_auto(self, wait: bool = False) -> list[str]:
        """定时调用：打开了自动更新的各项，先更新它们用的股票池的数据，再逐项更新。返回登记了的更新任务。"""
        items = [i for i in self.items() if i["auto_update"] and i["kind"] != "result"]
        if not items:
            return []
        started: list[str] = []

        def work() -> None:
            for pool in sorted({i["spec"]["pool"] for i in items}):
                try:
                    dl = self.r.jobs.get(self.r.start_download(pool)["job"]["id"])
                    dl.wait(6 * 3600)
                except ResearchError:
                    pass                                       # 数据没更新成也照样用现有的数据更新（结果里写着数据到哪天）
                for i in items:
                    if i["spec"]["pool"] == pool:
                        try:
                            started.append(self.start_update(i["id"])["job"]["id"])
                        except ResearchError:
                            continue

        if wait:
            work()
        else:
            threading.Thread(target=work, name="research-library-auto", daemon=True).start()
        return started

    # ---- 改、删、导出 ----
    def edit(self, item_id: str, name: str | None = None, note: str | None = None, auto_update: bool | None = None) -> dict:
        item = self.get(item_id)
        if name is not None:
            name = name.strip()
            if not name or len(name) > MAX_NAME:
                raise ResearchError(f"名字不能为空，最多 {MAX_NAME} 个字")
            other = self.db.row("SELECT id FROM library WHERE name=? AND id<>?", (name, item_id))
            if other:
                raise ResearchError(f"成果库里已经有叫「{name}」的了")
            self.db.execute("UPDATE library SET name=? WHERE id=?", (name, item_id))
        if note is not None:
            self.db.execute("UPDATE library SET note=? WHERE id=?", (note.strip()[:500], item_id))
        if auto_update is not None:
            if auto_update and item["kind"] == "result":
                raise ResearchError("「结果」不能自动更新")
            self.db.execute("UPDATE library SET auto_update=? WHERE id=?", (1 if auto_update else 0, item_id))
        return self.get(item_id)

    def delete(self, item_id: str) -> dict:
        self.get(item_id)
        self.db.execute("DELETE FROM library WHERE id=?", (item_id,))
        self.db.execute("DELETE FROM library_history WHERE item=?", (item_id,))
        (self.dir / f"{item_id}.npz").unlink(missing_ok=True)
        return {"deleted": item_id}

    def export(self, item_id: str, fmt: str = "csv") -> tuple[str, str, str]:
        """(文本, 文件名, 类型)。CSV 是长表：date, symbol, 每种值一列（目标权重只有调仓日有）。"""
        item = self.get(item_id)
        if item["kind"] == "result":
            run = self.r.runs.get(item["latest"]["run"])
            if run is None:
                raise ResearchError("钉住的那次运行不在了")
            body = json.dumps(jsonable({"item": _public(item), "run": run}), ensure_ascii=False)
            return body, f"{item['name']}.json", "application/json"
        v = self.values(item_id)
        keys = [k for k in ("score", "weights") if k in v]
        if fmt == "json":
            body = json.dumps(jsonable({"item": _public(item), "dates": v["dates"], "symbols": v["symbols"], "names": v["names"],
                                        **{k: v[k] for k in keys}}), ensure_ascii=False)
            return body, f"{item['name']}.json", "application/json"
        if fmt != "csv":
            raise ResearchError("导出格式只能是 csv / json")
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["date", "symbol"] + keys)
        for i, d in enumerate(v["dates"]):
            row_vals = [v[k][i] for k in keys]
            for j, s in enumerate(v["symbols"]):
                cells = [x[j] for x in row_vals]
                if any(np.isfinite(c) for c in cells):
                    w.writerow([d, s] + ["" if not np.isfinite(c) else num(float(c), 10) for c in cells])
        return buf.getvalue(), f"{item['name']}.csv", "text/csv; charset=utf-8"


def _public(item: dict) -> dict:
    return {k: item[k] for k in ("id", "kind", "name", "spec", "created_at", "updated_at", "check", "latest", "note")}
