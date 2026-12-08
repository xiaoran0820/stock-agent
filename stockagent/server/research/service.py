"""把研究模块的各部分装在一起：库、数据仓、留出期、后台任务。路由（api.py）和测试都从这里拿。"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Callable

from . import allocation as allocation_mod
from . import factor as factor_mod
from . import formula as formula_mod
from . import model as model_mod
from . import specs
from .common import CONCLUSION, DISCLAIMER, ResearchError, day_str, parse_day
from .db import ResearchDB
from .holdout import Holdouts, cut_before
from .jobs import Job, JobRunner
from .warehouse import DEFAULT_START, Bars, Panel, Warehouse, catalog


class Research:
    def __init__(self, data_dir: Path, *, fetch: Callable[[str, date], Bars] | None = None,
                 members=None, quotes=None, pause: float | None = None, retry_waits: tuple | None = None,
                 lanes: dict | None = None) -> None:
        self.root = Path(data_dir) / "research"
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
        self.warehouse = Warehouse(self.root, self.db, **kw)
        self.holdouts = Holdouts(self.db)
        self.jobs = JobRunner(lanes)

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
            notes.append(f"留出期从 {ho.isoformat()} 起，这次没有用到（只用 {cut.isoformat()} 及以前的数据）")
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

    # ---- 因子 ----
    def check_formula(self, formula: str, params: dict | None = None) -> dict:
        info = formula_mod.check(formula, params or {})
        return dict(info, doc=formula_mod.DOC)

    def signal_scores(self, spec: dict, panel: Panel, job: Job | None = None) -> tuple:
        """打分表（日期 × 股票）、第一天有打分的位置、模型的训练记录（因子没有，是 None）。"""
        if spec["kind"] == "factor":
            if job:
                job.progress(stage="算公式", message="在算每天每只股票的值")
            return formula_mod.evaluate(panel, spec["formula"], spec["params"]), 0, None
        fit = model_mod.run(panel, spec, job)
        return fit["score"], fit["first"], fit

    def run_signal(self, job: Job | None, spec: dict) -> dict:
        """因子或模型的评估：IC、分层、换手、衰减（模型的打分全是样本外的，从第一次训练以后算起）。"""
        panel, notes = self.sample(spec["pool"], spec["end"])
        score, first, fit = self.signal_scores(spec, panel, job)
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
        result["holdout"] = self.holdouts.counts(spec["pool"], specs.spec_key(spec))
        result["spec"] = spec
        return result

    def start_signal(self, body: dict, kind: str) -> dict:
        spec = specs.signal_spec(dict(body or {}, kind=kind))
        self.warehouse.panel(spec["pool"])                     # 没下载的话马上报错，不进队列
        if kind == "factor":
            title, what = "因子评估：" + spec["formula"][:40], spec["formula"]
        else:
            title, what = f"模型评估：{model_mod.KIND_NAMES[spec['model']]}，{len(spec['features'])} 个特征", spec["features"]
        job = self.jobs.submit(kind, title, lambda job: self.run_signal(job, spec),
                               params={"pool": spec["pool"], "what": what})
        return {"job": job.public()}

    def snapshot(self, body: dict, day: str) -> dict:
        """某一天的打分从高到低，以及之后的收益（已经知道的话）。"""
        spec = specs.signal_spec(body)
        panel, _ = self.sample(spec["pool"], spec["end"])
        score, _, _ = self.signal_scores(spec, panel)
        return factor_mod.snapshot(panel, score, day, spec["horizon"], spec["execution"])

    # ---- 资产配置 ----
    def run_allocation(self, job: Job | None, spec: dict) -> dict:
        panel, notes = self.sample(spec["pool"], spec["end"])
        out = allocation_mod.simulate(panel, spec, job)
        out["notes"] = notes + out["notes"]
        out["holdout"] = self.holdouts.counts(spec["pool"], specs.spec_key(spec))
        out["spec"] = spec
        return out

    def start_allocation(self, body: dict) -> dict:
        spec = specs.allocation_spec(body or {})
        panel = self.warehouse.panel(spec["pool"])
        allocation_mod.pick(panel, spec["symbols"])          # 股票不在池里、池太大的话马上报错
        job = self.jobs.submit("allocation", f"资产配置：{len(spec['methods'])} 种办法",
                               lambda job: self.run_allocation(job, spec), params={"pool": spec["pool"]})
        return {"job": job.public()}

    # ---- 说明 ----
    def meta(self) -> dict:
        return {
            "pools": [{"id": p.id, "name": p.name, "market": p.market, "kind": p.kind, "help": p.help}
                      for p in catalog()],
            "default_start": DEFAULT_START,
            "formula_doc": formula_mod.DOC,
            "fields": formula_mod.FIELDS,
            "factor_checks": factor_mod.FACTOR_CHECKS,
            "models": model_mod.KIND_NAMES,
            "allocation_methods": allocation_mod.METHODS,
            "disclaimer": DISCLAIMER,
            "conclusion": CONCLUSION,
        }
