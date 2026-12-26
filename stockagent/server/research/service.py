"""把研究模块的各部分装在一起：库、数据仓、留出期、后台任务。路由（api.py）和测试都从这里拿。"""

from __future__ import annotations

import hashlib
import threading
from collections import OrderedDict
from datetime import date
from pathlib import Path
from typing import Callable

import numpy as np

from . import allocation as allocation_mod
from . import factor as factor_mod
from . import formula as formula_mod
from . import model as model_mod
from . import pycode
from . import robust as robust_mod
from . import specs
from . import strategy as strategy_mod
from . import sweep as sweep_mod
from .common import CONCLUSION, DISCLAIMER, ResearchError, day_str, digest, parse_day
from .db import ResearchDB
from .holdout import MIN_HOLDOUT_DAYS, Holdouts, cut_before
from .jobs import Job, JobRunner
from .library import Library, lookahead
from .runs import Runs, fingerprint
from .tries import Tries
from .warehouse import DEFAULT_START, Bars, Panel, Warehouse, catalog, holdout_pool


MIN_INSAMPLE_DAYS = 250        # 设留出期时，它以前至少要留多少个交易日给平时的研究
# 平时的结果是样本内还是样本外，说明里写一句（笔记本 q.run 的说法见 qapi.py，同一个意思）
NO_HOLDOUT_NOTE = ("样本内：这个股票池没设留出期，用的是全段数据。规格要是看着这段数据挑的，结果在这段上会偏好；"
                   "想留一段只看一次，先给这个池设留出期。")
CODE_CACHE = 8                 # Python 代码算的打分、偷看未来的检查各留几份（同样的代码、参数、数据不重算）


def _listing_mark(panel) -> str | None:
    """有名单的池（按当时的成分股）：每天名单的摘要；别的池是 None。留出期的登记用它认"数据是不是同一份"。"""
    member = getattr(panel, "member", None)
    if member is None:
        return None
    table = np.ascontiguousarray(member, dtype=bool)
    return hashlib.sha1(repr(table.shape).encode() + table.tobytes()).hexdigest()[:12]


class Research:
    def __init__(self, data_dir: Path, *, fetch: Callable[[str, date], Bars] | None = None,
                 members=None, quotes=None, pause: float | None = None, retry_waits: tuple | None = None,
                 lanes: dict | None = None, runtime: Callable | None = None, history: Callable | None = None) -> None:
        """runtime() 给运行环境的服务（app.state.runtime，没有就是 None）：Python 代码写的因子、策略在它的工作进程里跑。"""
        self.root = Path(data_dir) / "research"
        self.runtime = runtime or (lambda: None)
        self._code_lock = threading.Lock()
        self._code_scores: OrderedDict = OrderedDict()
        self._code_checks: OrderedDict = OrderedDict()
        self.db = ResearchDB(self.root / "research.db")
        kw = {}
        if fetch is not None:
            kw["fetch"] = fetch
        if members is not None:
            kw["members"] = members
        if quotes is not None:
            kw["quotes"] = quotes
        if pause is not None:
            kw["pause"] = pause
        if retry_waits is not None:
            kw["retry_waits"] = retry_waits
        if history is not None:
            kw["history"] = history
        self.warehouse = Warehouse(self.root, self.db, **kw)
        self.holdouts = Holdouts(self.db, alias=holdout_pool)      # 按当时的成分股的池和原来那个池共用留出期
        self.tries = Tries(self.db)
        self.runs = Runs(self.db, self.root)
        self.jobs = JobRunner(lanes)
        self.library = Library(self)

    RUN_KINDS = ("factor", "model", "allocation", "backtest", "sweep", "walk", "robust", "holdout")

    def _submit(self, kind: str, title: str, fn, params: dict | None = None) -> Job:
        """研究任务：做完以后记成一次运行（runs.py）。"""
        return self.jobs.submit(kind, title, fn, params=params, on_done=self._record_run)

    def _pinned(self) -> set[str]:
        return self.library.pinned()

    def _record_run(self, job: Job) -> None:
        if job.state == "done" and job.kind in self.RUN_KINDS and isinstance(job.result, dict):
            self.runs.save(job.id, job.kind, job.title, job.result, place=job.result.get("place") or "local",
                           pinned=self._pinned())

    def close(self) -> None:
        self.jobs.close()
        self.db.close()

    # ---- 数据仓 ----
    def start_download(self, pool_id: str, start: str = "", name: str = "", symbols: list[str] | None = None) -> dict:
        pool = self.warehouse.prepare_download(pool_id, start or None, symbols, name)
        est = self.warehouse.estimate(pool, parse_day(pool["start"]))
        if est["bytes"] * 2 > est["free_bytes"]:
            raise ResearchError(f"磁盘剩余空间不够：估计要 {est['bytes'] / 1e6:.0f} MB，只剩 {est['free_bytes'] / 1e6:.0f} MB")
        job = self.jobs.submit("download", f"下载 {pool['name']} 的日线", lambda job: self.warehouse.download(job, pool["id"]),
                               lane="download", params={"pool": pool["id"], "start": pool["start"]},
                               key=f"download:{pool['id']}")
        return {"job": job.public(), "estimate": est, "pool": {"id": pool["id"], "name": pool["name"]}}

    # ---- 样本：平时只用留出期之前的数据 ----
    def sample(self, pool_id: str, end: str | None = None) -> tuple[Panel, list[str]]:
        """平时的计算用的面板：从数据的第一天（指标要预热）到 end，但不超过留出期起点的前一天。"""
        panel = self.warehouse.panel(pool_id)
        notes = []
        ho = self.holdouts.start(pool_id)
        stop = parse_day(end, "结束日期") if end else None
        if ho is not None:
            cut = cut_before(ho)
            if stop is None or stop > cut:
                stop = cut
            notes.append(f"样本内：留出期从 {ho.isoformat()} 起，这次没有用到（只用 {cut.isoformat()} 及以前的数据）")
        else:
            notes.append(NO_HOLDOUT_NOTE)
        out = panel.until(stop) if stop else panel
        if len(out.dates) < 30:
            raise ResearchError("可用的数据不到 30 个交易日（留出期以前的数据太短，或者还没下载）")
        return out, notes

    def holdout_sample(self, pool_id: str) -> tuple[Panel, int, date]:
        """在留出期验证用：整段数据（留出期以前的那段只当预热），返回 (面板, 留出期第一行的位置, 起点)。"""
        ho = self.holdouts.start(pool_id)
        if ho is None:
            raise ResearchError("这个股票池还没设留出期")
        panel = self.warehouse.panel(pool_id)
        i0 = int(panel.index_of(cut_before(ho))) + 1
        if i0 >= len(panel.dates) - 20:
            raise ResearchError("留出期里的数据不到 20 个交易日，先更新数据")
        return panel, i0, ho

    # ---- 留出期：设起点、单独去看（每看一次都登记） ----
    def holdout_info(self, pool_id: str) -> dict:
        panel = self.warehouse.panel(pool_id)
        return {"pool": pool_id, "holdout": self.holdouts.get(pool_id), "looks": self.holdouts.looks(pool_id),
                "data": {"first": day_str(panel.dates[0]), "last": day_str(panel.dates[-1]), "days": len(panel.dates)},
                "min_days": MIN_HOLDOUT_DAYS, "min_insample_days": MIN_INSAMPLE_DAYS}

    def set_holdout(self, pool_id: str, start: str, reason: str = "") -> dict:
        panel = self.warehouse.panel(pool_id)
        before = panel.first_on_or_after(parse_day(start, "留出期起点"))
        if before < MIN_INSAMPLE_DAYS:
            raise ResearchError(f"留出期以前至少要留 {MIN_INSAMPLE_DAYS} 个交易日给平时的研究（现在只有 {before} 个）")
        self.holdouts.set(pool_id, start, parse_day(day_str(panel.dates[-1])), reason)
        return self.holdout_info(pool_id)

    @staticmethod
    def validate_spec(body: dict) -> dict:
        kind = body.get("kind") or "backtest"
        purpose = str(body.get("purpose") or "").strip()
        if not purpose:
            raise ResearchError("看留出期要写一句为了什么（会记下来）")
        raw = body.get("spec") or {}
        if kind == "backtest":
            spec = specs.backtest_spec(raw)
        elif kind in ("factor", "model"):
            spec = specs.signal_spec(dict(raw, kind=kind))
        else:
            raise ResearchError("能在留出期验证的：backtest（组合回测）、factor（因子）、model（模型）")
        return {"kind": kind, "spec": spec, "purpose": purpose[:200]}

    def start_validate(self, body: dict) -> dict:
        v = self.validate_spec(body or {})
        pool = v["spec"]["pool"]
        self.holdout_sample(pool)                          # 没设留出期、留出期里数据太少的话马上报错
        skey = specs.spec_key(v["spec"])
        job = self._submit("holdout", f"在留出期验证（{v['kind']}）：{v['purpose'][:30]}",
                               lambda job: self.run_validate(job, v), params={"pool": pool, "purpose": v["purpose"]})
        return {"job": job.public(), "before": self.holdouts.counts(pool, skey)}

    def run_validate(self, job: Job | None, v: dict) -> dict:
        """在留出期上跑一次（留出期以前的数据只当预热），和留出期以前的结果并排，并登记这一次看。
        同一个规格、同一个起点、同样的数据再看一次，给同样的结果，不另记（没有看到新东西）。"""
        spec, kind = v["spec"], v["kind"]
        pool = spec["pool"]
        panel, i0, ho = self.holdout_sample(pool)
        inside, _ = self.sample(pool, spec["end"])
        n_in = len(inside.dates)
        signal = spec["signal"] if kind == "backtest" else spec
        score, first, fit = self.signal_scores(signal, panel, job)      # 打分只用当天及以前的数据：前 n_in 行就是在留出期以前算的
        data_end = day_str(panel.dates[-1])
        listing = _listing_mark(panel)
        ppy = factor_mod.periods_per_year(panel.market)
        notes: list[str] = []
        if kind == "backtest":
            out = strategy_mod.run(panel, score, first, dict(spec, start=ho.isoformat(), end=None), fit, job)
            st = out["summary"]
            held = st["strategy"]["sharpe"] if st["strategy"]["orders"] else 0.0
            try:
                sharpe_in = sweep_mod.measure(strategy_mod.simulate(inside, score[:n_in], first, spec), ppy)["sharpe"]
            except ResearchError as exc:
                sharpe_in = None
                notes.append(f"留出期以前没法跑出对比：{exc}")
            summary = {"sharpe": held, "sharpe_insample": sharpe_in,
                       "ratio": held / sharpe_in if held is not None and sharpe_in and sharpe_in > 0 else None,
                       "total_return": st["strategy"]["total_return"], "max_drawdown": st["strategy"]["max_drawdown"],
                       "buy_hold_return": st["buy_hold"]["total_return"], "equal_weight_return": st["equal_weight"]["total_return"],
                       "orders": st["strategy"]["orders"], "from": out["equity"]["dates"][0], "to": out["equity"]["dates"][-1],
                       "data_end": data_end}
            notes.append(f"留出期这段：策略 {_pct(summary['total_return'])}，同期买入持有 {_pct(summary['buy_hold_return'])}、"
                         f"等权 {_pct(summary['equal_weight_return'])}（基准不算成本）；夏普 {_fx(held)}，留出期以前 {_fx(sharpe_in)}。")
        else:
            i_s = max(i0, first)
            if i_s > len(panel.dates) - 20:
                raise ResearchError("留出期里能评估的日子不到 20 天")
            ev = dict(horizon=spec["horizon"], groups=spec["groups"], execution=spec["execution"], cost_bps=spec["cost_bps"])
            out = factor_mod.evaluate(panel.slice(i_s, len(panel.dates) - 1), score[i_s:], **ev)
            j0 = max(first, inside.first_on_or_after(spec["start"]) if spec["start"] else 0)
            ins = factor_mod.evaluate(inside.slice(j0, n_in - 1), score[j0:n_in], **ev)["summary"] if n_in - j0 >= 30 else {}
            if fit is not None:
                out["model"] = model_mod.describe(spec, fit, out["summary"]["ic_mean"])
            summary = {"ic_mean": out["summary"]["ic_mean"], "t": out["summary"]["t"],
                       "long_short_net_annual": out["summary"]["long_short_net_annual"], "ic_mean_insample": ins.get("ic_mean"),
                       "t_insample": ins.get("t"), "from": day_str(panel.dates[i_s]), "to": data_end, "data_end": data_end}
            notes.append(f"留出期这段的平均 IC {_fx(summary['ic_mean'], 4)}（t = {_fx(summary['t'])}），"
                         f"留出期以前 {_fx(summary['ic_mean_insample'], 4)}（t = {_fx(summary['t_insample'])}）。")
        if listing is not None:
            summary["listing"] = listing          # 有名单的池：名单变了（补全了、续上了）结果就可能不一样，不算"同样的数据"
        skey = specs.spec_key(spec)
        prev = next((x for x in self.holdouts.looks(pool, skey) if x["start"] == ho.isoformat() and x["kind"] == kind
                     and (x["summary"] or {}).get("data_end") == data_end
                     and (x["summary"] or {}).get("listing") == listing), None)
        look = prev or self.holdouts.record_look(pool, ho.isoformat(), v["purpose"], kind, skey, summary)
        number = sum(1 for x in self.holdouts.looks(pool) if x["id"] <= look["id"])
        counts = self.holdouts.counts(pool, skey)
        if prev is None:
            head = (f"这是这个股票池第 {number} 次看留出期（这个规格第 {counts.get('spec_looks')} 次）。"
                    "看过以后再改、再看，留出期就不再是样本外了。")
        else:
            head = (f"这个规格在同一段留出期、同样的数据上已经看过（第 {number} 次，{look['at'][:10]}），结果一样，这次没有另记。")
        out["notes"] = [f"留出期 {ho.isoformat()} 起，数据到 {data_end}；留出期以前的数据只当预热。", head] + notes + out["notes"]
        self._attach_code(out, signal, panel, job, "（检查只用留出期以前的数据）", check_on=inside)
        out["look"] = {"recorded": prev is None, "number": number, "at": look["at"], "purpose": look["purpose"], "summary": summary}
        out["holdout"] = counts
        out["spec"] = spec
        out["kind"] = kind
        out["data"] = fingerprint(panel)
        return out

    # ---- 因子 ----
    def check_formula(self, formula: str, params: dict | None = None) -> dict:
        info = formula_mod.check(formula, params or {})
        return dict(info, doc=formula_mod.DOC)

    def signal_scores(self, spec: dict, panel: Panel, job: Job | None = None, *, cancel: Job | None = None) -> tuple:
        """打分表（日期 × 股票）、第一天有打分的位置、模型的训练记录（因子没有，是 None）。
        cancel：不报进度、只用来叫停正在跑的 Python 代码的任务（参数扫描、成果库里一次要算好几遍的地方用）。"""
        if spec["kind"] == "factor":
            if specs.is_code(spec):
                return self.code_scores(spec, panel, job or cancel, progress=job is not None)[0], 0, None
            if job:
                job.progress(stage="算公式", message="在算每天每只股票的值")
            return formula_mod.evaluate(panel, spec["formula"], spec["params"]), 0, None
        fit = model_mod.run(panel, spec, job)
        return fit["score"], fit["first"], fit

    # ---- Python 代码写的因子、策略（pycode.py） ----
    def _code_key(self, sig: dict, panel: Panel) -> str:
        return digest([sig["code"], sig.get("entry"), sig.get("params"), pycode.data_digest(panel)], 20)

    def _remember(self, store: OrderedDict, key: str, value) -> None:
        with self._code_lock:
            store[key] = value
            store.move_to_end(key)
            while len(store) > CODE_CACHE:
                store.popitem(last=False)

    def code_scores(self, sig: dict, panel: Panel, job: Job | None = None, progress: bool = True) -> tuple:
        """代码算的表（对齐到面板）和这次的输出：(数组, {"stdout", "seconds"})。同样的代码、参数、数据只算一次。"""
        key = self._code_key(sig, panel)
        with self._code_lock:
            hit = self._code_scores.get(key)
        if hit is None:
            if job and progress:
                job.progress(stage="跑 Python 代码", message=f"在运行环境的工作进程里跑 {sig.get('entry', 'score')}()")
            with pycode.Runner(self.runtime(), "quant.code", job) as runner:
                hit = runner.compute(sig["code"], sig.get("entry", "score"), sig.get("params") or {}, panel)
            self._remember(self._code_scores, key, hit)
        return hit[0].copy(), dict(hit[1])

    def code_check(self, sig: dict, panel: Panel, job: Job | None = None) -> dict:
        """代码有没有偷看未来：和存成果库时一样，截在 55%、75%、92% 处各重算一遍（每次一个新进程）。"""
        key = self._code_key(sig, panel)
        with self._code_lock:
            hit = self._code_checks.get(key)
        if hit is not None:
            return hit
        score = self.code_scores(sig, panel, job)[0]
        if job:
            job.check()
            job.progress(stage="查偷看未来", message="把数据截在 55%、75%、92% 处各重算一遍")
        entry, params = sig.get("entry", "score"), sig.get("params") or {}
        with pycode.Runner(self.runtime(), "quant.lookahead", job) as runner:
            chk = lookahead(panel, {"score": (score, 0)}, lambda p: {"score": (runner.compute(sig["code"], entry, params, p)[0], 0)})
        self._remember(self._code_checks, key, chk)
        return chk

    def _attach_code(self, out: dict, sig: dict, panel: Panel, job: Job | None, more: str = "",
                     check_on: Panel | None = None) -> None:
        """用代码的结果都带上偷看未来的检查和代码打印的东西；没过的放在说明的第一条。
        check_on：检查用的数据（留出期验证时只用留出期以前的）；不给就是 panel。"""
        if not specs.is_code(sig):
            return
        chk = self.code_check(sig, panel if check_on is None else check_on, job)
        info = self.code_scores(sig, panel, job, progress=False)[1]
        out["lookahead"] = chk
        out["code_run"] = {"entry": sig.get("entry"), "stdout": info.get("stdout") or "", "seconds": info.get("seconds")}
        if chk["ok"]:
            line = "Python 代码：偷看未来的检查过了——" + chk["text"] + more
        else:
            line = "Python 代码没过偷看未来的检查：" + chk["text"] + " 这次的数不能信，也存不进成果库。" + more
        out["notes"] = [line] + list(out.get("notes") or [])

    def check_code(self, body: dict, run: bool = False) -> dict:
        """写代码时的检查：先看写法（只解析不执行）；run=True 时在一份合成数据上试跑，并查偷看未来。"""
        from .synthetic import synthetic_panel
        code = pycode.check_text(body.get("code"))
        entries = ("score",) if body.get("use") == "factor" else tuple(pycode.ENTRIES)
        entry = pycode.entry_of(code, entries)
        params = pycode.code_params(body.get("params"))
        out = {"ok": True, "entry": entry, "entry_name": pycode.ENTRIES[entry], "params": params, "ran": False}
        if not run:
            return out
        panel, _ = synthetic_panel(12, date(2019, 1, 1), date(2020, 12, 31), seed=3, market="CN")
        with pycode.Runner(self.runtime(), "quant.check", timeout=60) as runner:
            table, info = runner.compute(code, entry, params, panel)
            if entry == "weights":
                pycode.target_weights(panel, table, 0, len(panel.dates) - 1)
            chk = lookahead(panel, {"score": (table, 0)}, lambda p: {"score": (runner.compute(code, entry, params, p)[0], 0)})
        out.update(ran=True, lookahead=chk, stdout=info.get("stdout") or "", filled=float(np.isfinite(table).mean()),
                   note=f"在一份合成数据上试跑（{len(panel.symbols)} 只、{len(panel.dates)} 个交易日，不是真实行情），"
                        "只看代码能不能跑通、返回的表对不对、有没有偷看未来。")
        return out

    def run_signal(self, job: Job | None, spec: dict) -> dict:
        """因子或模型的评估：IC、分层、换手、衰减（模型的打分全是样本外的，从第一次训练以后算起）。"""
        panel, notes = self.sample(spec["pool"], spec["end"])
        score, first, fit = self.signal_scores(spec, panel, job)
        return self.finish_signal(job, spec, panel, notes, score, first, fit)

    def finish_signal(self, job: Job | None, spec: dict, panel: Panel, notes: list[str], score: np.ndarray,
                      first: int, fit: dict | None) -> dict:
        """有了打分以后的评估：本机算的打分，或者在 Colab 上训练好导回的（colab_jobs.py）。"""
        i0 = max(first, panel.first_on_or_after(spec["start"]) if spec["start"] else 0)
        if i0 > len(panel.dates) - 30:
            raise ResearchError("能评估的日子不到 30 天（模型要先攒够训练用的天数；或者开始日期太晚）")
        if job:
            job.check()
            job.progress(stage="评估", message="在算 IC、分层收益、换手、衰减")
        result = factor_mod.evaluate(panel.slice(i0, len(panel.dates) - 1), score[i0:], horizon=spec["horizon"],
                                     groups=spec["groups"], execution=spec["execution"], cost_bps=spec["cost_bps"])
        if fit is not None:
            result["model"] = model_mod.describe(spec, fit, result["summary"]["ic_mean"])
            notes = notes + fit["notes"]
        result["notes"] = notes + result["notes"]
        self._attach_code(result, spec, panel, job)
        result["holdout"] = self.holdouts.counts(spec["pool"], specs.spec_key(spec))
        result["spec"] = spec
        result["data"] = fingerprint(panel)
        return result

    def start_signal(self, body: dict, kind: str) -> dict:
        spec = specs.signal_spec(dict(body or {}, kind=kind))
        self.warehouse.panel(spec["pool"])                     # 没下载的话马上报错，不进队列
        if kind == "factor":
            title, what = "因子评估：" + specs.signal_text(spec)[:40], spec.get("code") or spec["formula"]
        else:
            title, what = f"模型评估：{model_mod.KIND_NAMES[spec['model']]}，{len(spec['features'])} 个特征", spec["features"]
        job = self._submit(kind, title, lambda job: self.run_signal(job, spec),
                               params={"pool": spec["pool"], "what": what})
        return {"job": job.public()}

    def snapshot(self, body: dict, day: str) -> dict:
        """某一天的打分从高到低，以及之后的收益（已经知道的话）。"""
        spec = specs.signal_spec(body)
        panel, _ = self.sample(spec["pool"], spec["end"])
        score, _, _ = self.signal_scores(spec, panel)
        out = factor_mod.snapshot(panel, score, day, spec["horizon"], spec["execution"])
        if specs.is_code(spec):                    # 打分是代码算的：哪一天的名次都要先看它有没有偷看未来
            out["lookahead"] = self.code_check(spec, panel)
        return out

    # ---- 资产配置 ----
    def run_allocation(self, job: Job | None, spec: dict) -> dict:
        panel, notes = self.sample(spec["pool"], spec["end"])
        out = allocation_mod.simulate(panel, spec, job)
        out["notes"] = notes + out["notes"]
        out["holdout"] = self.holdouts.counts(spec["pool"], specs.spec_key(spec))
        out["spec"] = spec
        out["data"] = fingerprint(panel)
        return out

    def start_allocation(self, body: dict) -> dict:
        spec = specs.allocation_spec(body or {})
        panel = self.warehouse.panel(spec["pool"])
        allocation_mod.pick(panel, spec["symbols"])          # 股票不在池里、池太大的话马上报错
        job = self._submit("allocation", f"资产配置：{len(spec['methods'])} 种办法",
                               lambda job: self.run_allocation(job, spec), params={"pool": spec["pool"]})
        return {"job": job.public()}

    # ---- 组合回测 ----
    def run_backtest(self, job: Job | None, spec: dict) -> dict:
        panel, notes = self.sample(spec["pool"], spec["end"])
        score, first, fit = self.signal_scores(spec["signal"], panel, job)
        return self.finish_backtest(job, spec, panel, notes, score, first, fit)

    def finish_backtest(self, job: Job | None, spec: dict, panel: Panel, notes: list[str], score: np.ndarray,
                        first: int, fit: dict | None) -> dict:
        """有了打分以后的回测：本机算的打分，或者在 Colab 上训练好导回的（colab_jobs.py）。"""
        out = strategy_mod.run(panel, score, first, spec, fit, job)
        out["notes"] = notes + out["notes"]
        self._attach_code(out, spec["signal"], panel, job)
        skey = specs.strategy_key(spec)
        self.tries.record(skey, specs.try_key(spec), out["summary"]["strategy"]["sharpe"])
        out["tries"] = self.tries.count(skey)
        if out["tries"] > 1:
            add_note(out["notes"], tries_note(out["tries"]))
        out["holdout"] = self.holdouts.counts(spec["pool"], specs.spec_key(spec))
        out["spec"] = spec
        out["data"] = fingerprint(panel)
        return out

    def start_backtest(self, body: dict) -> dict:
        spec = specs.backtest_spec(body or {})
        self.warehouse.panel(spec["pool"])
        what = specs.signal_text(spec["signal"])
        job = self._submit("backtest", f"组合回测：{what[:40]}，持有 {spec['hold']} 只",
                               lambda job: self.run_backtest(job, spec), params={"pool": spec["pool"]})
        return {"job": job.public()}

    # ---- 参数扫描、滚动验证 ----
    def _record_try(self, spec: dict, sharpe: float | None) -> None:
        self.tries.record(specs.strategy_key(spec), specs.try_key(spec), sharpe)

    def run_sweep(self, job: Job | None, spec: dict) -> dict:
        base = specs.backtest_spec(spec["base"])
        panel, notes = self.sample(base["pool"], base["end"])
        compute = lambda signal: self.signal_scores(signal, panel, cancel=job)          # noqa: E731
        if spec["kind"] == "sweep":
            out = sweep_mod.run_sweep(panel, spec, compute, job, self._record_try)
        else:
            out = sweep_mod.run_walk(panel, spec, compute, job)
            for c in spec["combos"]:                                         # 滚动验证试过的组合也算尝试（没有整段的夏普）
                self._record_try(c["spec"], None)
        out["notes"] = notes + out["notes"] + list(panel.notes) + [DISCLAIMER, CONCLUSION]
        varied = any(sweep_mod.PARAM_AXIS.match(a["name"]) for a in spec["axes"])
        self._attach_code(out, base["signal"], panel, job,
                          "（只查了底的那组参数；参数不同的各组没逐个查）" if varied else "")
        out["tries"] = self.tries.count(specs.strategy_key(base))
        out["holdout"] = self.holdouts.counts(base["pool"], specs.spec_key(base))
        out["spec"] = {k: v for k, v in spec.items() if k != "combos"}
        out["data"] = fingerprint(panel)
        return out

    def start_sweep(self, body: dict, walk: bool = False) -> dict:
        spec = sweep_mod.sweep_spec(body or {}, walk)
        base = spec["combos"][0]["spec"]
        self.warehouse.panel(base["pool"])
        title = ("滚动验证" if walk else "参数扫描") + f"：{len(spec['combos'])} 组" + (
            "（" + " × ".join(a["label"] for a in spec["axes"]) + "）" if spec["axes"] else "")
        job = self._submit("walk" if walk else "sweep", title, lambda job: self.run_sweep(job, spec),
                               params={"pool": base["pool"], "cells": len(spec["combos"])})
        return {"job": job.public()}

    # ---- 稳健性检查 ----
    def last_look(self, spec: dict) -> dict | None:
        """这组参数最近一次在现在这个留出期上验证的摘要（加上什么时候、是这个池第几次看）；没有就是 None。"""
        start = self.holdouts.start(spec["pool"])
        if start is None:
            return None
        every = self.holdouts.looks(spec["pool"])
        for look in self.holdouts.looks(spec["pool"], specs.spec_key(spec)):
            if look["start"] == start.isoformat() and look["kind"] == "backtest":
                number = sum(1 for x in every if x["id"] <= look["id"])
                return dict(look["summary"], at=look["at"], number=number)
        return None

    def run_robust(self, job: Job | None, rs: dict) -> dict:
        spec = rs["spec"]
        panel, notes = self.sample(spec["pool"], spec["end"])
        skey = specs.strategy_key(spec)
        out = robust_mod.run(panel, rs, lambda signal: self.signal_scores(signal, panel, cancel=job),
                             tries_of=lambda: (self.tries.count(skey), self.tries.sharpes(skey)),
                             record=self._record_try, heldout=self.last_look(spec), job=job)
        out["notes"] = notes + out["notes"] + list(panel.notes) + [DISCLAIMER, CONCLUSION]
        varied = any(sweep_mod.PARAM_AXIS.match(a["name"]) for a in rs["axes"])
        self._attach_code(out, spec["signal"], panel, job,
                          "（只查了这组参数；扫描里参数不同的各组没逐个查）" if varied else "")
        out["tries"] = self.tries.count(skey)
        out["holdout"] = self.holdouts.counts(spec["pool"], specs.spec_key(spec))
        out["spec"] = spec
        out["data"] = fingerprint(panel)
        return out

    def start_robust(self, body: dict) -> dict:
        rs = robust_mod.robust_spec(body or {})
        self.warehouse.panel(rs["spec"]["pool"])
        cells = len(rs["sweep"]["combos"]) if rs["sweep"] else 0
        what = f"持有 {rs['spec']['hold']} 只" if rs["spec"]["signal"].get("entry") != "weights" else "weights() 给仓位"
        job = self._submit("robust", f"稳健性检查：{what}，" + (f"扫描 {cells} 组" if cells else "不扫参数"),
                               lambda job: self.run_robust(job, rs), params={"pool": rs["spec"]["pool"], "cells": cells})
        return {"job": job.public()}

    def export_job(self, job_id: str, part: str) -> tuple[str, str]:
        """把一个做完的任务结果里的一部分导出成 CSV：(文本, 文件名)。"""
        job = self.jobs.get(job_id)
        if job is not None and job.state == "done" and isinstance(job.result, dict):
            return export_part(job.result, part), f"{job.kind}-{job.id}-{part}.csv"
        run = self.runs.get(job_id) if all(c in "0123456789abcdef" for c in job_id) else None
        if run is None:
            raise ResearchError("这个任务没有做完，或者没有这次运行")
        return export_part(run["result"], part), f"{run['kind']}-{run['id']}-{part}.csv"

    # ---- 说明 ----
    def meta(self) -> dict:
        return {
            "pools": [{"id": p.id, "name": p.name, "market": p.market, "kind": p.kind, "help": p.help + pool_blocker(p)}
                      for p in catalog()],
            "default_start": DEFAULT_START,
            "formula_doc": formula_mod.DOC,
            "fields": formula_mod.FIELDS,
            "factor_checks": factor_mod.FACTOR_CHECKS,
            "models": model_mod.KIND_NAMES,
            "allocation_methods": allocation_mod.METHODS,
            "benchmarks": strategy_mod.BENCH_NAMES,
            "sweep_axes": sweep_mod.AXES,
            "sweep_metrics": sweep_mod.METRICS,
            "robust_checks": robust_mod.CHECKS,
            "holdout": {"min_days": MIN_HOLDOUT_DAYS, "min_insample_days": MIN_INSAMPLE_DAYS},
            "robust_shuffles": {"shuffles": robust_mod.SHUFFLES, "seed": robust_mod.SHUFFLE_SEED, "min_trades": robust_mod.MIN_TRADES},
            "code": {"entries": pycode.ENTRIES, "templates": pycode.TEMPLATES, "max_code": pycode.MAX_CODE,
                     "timeout": pycode.TIMEOUT, "max_params": pycode.MAX_PARAMS},
            "disclaimer": DISCLAIMER,
            "conclusion": CONCLUSION,
        }


def pool_blocker(pdef) -> str:
    """这个池现在下载不了的话，原因接在说明后面（按当时的成分股的池要装 Baostock 的客户端）。"""
    if pdef.kind != "history":
        return ""
    from ...data import bs_client
    ok, why = bs_client.available()
    return "" if ok else f" 现在取不了名单：{why}。"


def _pct(v) -> str:
    return "—" if v is None else f"{v:.1%}"


def _fx(v, digits: int = 2) -> str:
    return "—" if v is None else f"{v:.{digits}f}"


EXPORT_PARTS = ("equity", "orders", "trades", "instruments", "monthly", "ic", "groups")


def _table(cols: dict) -> str:
    import csv
    import io
    buf = io.StringIO()
    w = csv.writer(buf)
    keys = list(cols)
    w.writerow(keys)
    for row in zip(*(cols[k] for k in keys)):
        w.writerow(["" if v is None else v for v in row])
    return buf.getvalue()


def export_part(result: dict, part: str) -> str:
    """结果 → CSV。回测有 equity / orders / trades / instruments / monthly，因子和模型有 ic / groups。"""
    if part not in EXPORT_PARTS:
        raise ResearchError("能导出的部分：" + " / ".join(EXPORT_PARTS))
    if part == "equity" and "equity" in result:
        eq = result["equity"]
        keys = [k for k in ("strategy", "buy_hold", "equal_weight") if k in eq]
        return _table({"date": eq["dates"], **{k: eq[k] for k in keys}})
    if part in ("orders", "trades") and part in result:
        full = result.get("_full") or {}
        return _table(full.get(part) or result[part]["rows"])
    if part == "instruments" and "instruments" in result:
        rows = result["instruments"]
        keys = list(rows[0]) if rows else ["symbol"]
        return _table({k: [r.get(k) for r in rows] for k in keys})
    if part == "monthly" and "periods" in result:
        rows = result["periods"]["monthly"]
        cols = {"year": [r["year"] for r in rows]}
        for m in range(12):
            cols[f"{m + 1:02d}"] = [r["months"][m] for r in rows]
        cols["year_return"] = [r["year_return"] for r in rows]
        return _table(cols)
    if part == "ic" and "ic" in result:
        return _table({"date": result["ic"]["dates"], "ic": result["ic"]["values"], "cumulative": result["ic"]["cumulative"]})
    if part == "groups" and "groups" in result:
        g = result["groups"]
        cols = {"date": g["dates"]}
        for k, series in enumerate(g["equity"]):
            cols[f"group_{k + 1}"] = series
        cols["long_short"] = g["long_short"]
        cols["long_short_net"] = g["long_short_net"]
        return _table(cols)
    raise ResearchError("这个结果里没有这一部分")


def tries_note(tries: int) -> str:
    """组合回测换参数试过不止一组时，说明里加的那一句（研究页、助手、笔记本的 q.backtest 一样）。"""
    return (f"这个策略在这个股票池上一共试过 {tries} 组参数（换参数再算也数进去）：试得越多，"
            "最好的那组越可能只是运气；稳健性检查里的折算夏普按这个数折算。")


def add_note(notes: list[str], line: str) -> None:
    """加一条说明，放在末尾的"策略是纪律，不是预测"和这个项目自己的结论前面。"""
    k = len(notes)
    while k > 0 and notes[k - 1] in (DISCLAIMER, CONCLUSION):
        k -= 1
    notes.insert(k, line)
