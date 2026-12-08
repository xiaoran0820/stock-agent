"""研究模块的训练放到 Google Colab 上跑（方案 8.9）：导出成笔记本，导回结果以后记成一次运行（在哪儿跑的记 Colab）。

底座（笔记本、指纹、压缩包、核对）在运行环境（runtime/colab.py，tx-runtime）；这里定哪些任务能导、带上去什么、
导回来怎么用。在 Colab 上跑的入口函数在 colab_entry.py。**没有在真的 Colab 上跑过**：测试里是在本机一个干净的
进程里把导出的笔记本一格一格跑（google.colab 用替身），导回以后和本机直接算的数核对。

能导的
- quant_model：模型评估（岭回归 / 逻辑回归的滚动训练），和用模型打分的组合回测。Colab 上只做训练：整段数据一遍，
  再把数据截在 55%、75%、92% 处各一遍；评估、回测是导回以后在本机拿 Colab 算的打分算的（这两步快，而且和本机跑的
  是同一段代码，数一样）。
- quant_dl：深度学习模板（deep.py，多层感知机），只在 Colab 上跑；别的和 quant_model 一样。

导回时（运行环境先核对任务号、代码 / 参数 / 数据的指纹、每个结果文件，对不上就拒收，这里不再管）
- 本机的数据要和导出时一样：同一个股票池、同样的日期和价格（导出以后新加的日子不算）。重新下载过、更新改了以前的
  价格、改了留出期，就拒收并说清楚——Colab 上的打分对不上现在的数据。
- 查偷看未来：截短的数据重训出的打分，截断点以前的要和整段的一样（和成果库同一个检查，library.lookahead）。
  没过的照样记下，说明的第一条写没过、这次的数不能信。
- 结果文件当不可信的数据读：`np.load(..., allow_pickle=False)`，形状、类型都核对；训练记录只取认得的字段。
"""

from __future__ import annotations

import hashlib
import math
import uuid

import numpy as np

from . import colab_entry, deep, specs
from . import model as model_mod
from .common import ResearchError, now_iso
from .library import CHECK_POINTS, lookahead
from .pycode import data_digest
from .runs import fingerprint

KINDS = {"quant_model": "模型训练", "quant_dl": "深度学习（只在 Colab 上跑）"}
WHAT = {"model": "模型评估", "backtest": "组合回测"}
ENTRY = {"quant_model": "stockagent.server.research.colab_entry:run_model",
         "quant_dl": "stockagent.server.research.deep:run_colab"}
SOURCES = {"quant_model": ["stockagent.server.research.colab_entry"], "quant_dl": ["stockagent.server.research.deep"]}
IMPORT_HINT = "回到看盘助手的「研究」页，在「Colab」里点「导回结果」选这个压缩包（运行环境页的「导回」也行）。"
HOW = ["下载笔记本（.ipynb；数据大的另有一个数据压缩包，一起下载）。",
       "打开 colab.research.google.com，File 菜单里选 Upload notebook，选这个笔记本。",
       "从上到下一格一格跑；跑到「上传数据」那一格时选一起下载的数据压缩包。中途断了，从上到下重跑会接着用存下的进度。",
       "最后一格把结果打成「任务号-result.zip」并下载；回到这里点「导回结果」选它。"]
NOT_RUN_ON_COLAB = ("这条路还没有在真的 Colab 上跑过：测试里是在本机一个干净的进程里把导出的笔记本一格一格跑的"
                    "（google.colab 用替身），导回以后和本机直接算的数对得上。第一次在 Colab 上跑请留意每一格的输出。")
REFIT_KEYS = ("index", "date", "rows", "from", "to", "intercept", "weights", "converged", "trained", "loss", "train_ic")
MAX_REFITS = 20_000


def _problem(text: str) -> Exception:
    """导回时拒收用运行环境的 RuntimeProblem（页面照原话显示）；用到时才 import，运行环境没装时这个文件照样能 import。"""
    from ..runtime.process import RuntimeProblem
    return RuntimeProblem(text)


class ColabJobs:
    def __init__(self, research) -> None:
        self.r = research
        self.colab = None

    # ---------------------------------------------------------------- 接上运行环境 ----

    def attach(self, colab) -> None:
        """运行环境建好 Colab 以后（事件 runtime.colab）登记导回的处理函数。"""
        if colab is None or colab is self.colab:
            return
        self.colab = colab
        for kind in KINDS:
            colab.on_import(kind, self.import_model)

    def _need(self):
        if self.colab is None:
            raise ResearchError("运行环境模块没有起来，导不出 Colab 笔记本（「模块」里看原因）")
        return self.colab

    # ---------------------------------------------------------------- 导出 ----

    def export(self, body: dict) -> dict:
        what = str((body or {}).get("what") or "model")
        if what in WHAT:
            return self.export_model(what, (body or {}).get("spec") or {})
        raise ResearchError("能放到 Colab 上跑的：" + " / ".join(f"{k}（{v}）" for k, v in WHAT.items()))

    def export_model(self, what: str, raw: dict) -> dict:
        from ..runtime.colab import Job, collect_sources      # 运行环境只让 import 这两个名字（docs/tx-runtime-notes.md 9.1）
        colab = self._need()
        spec, signal = self._model_spec(what, raw)
        kind = "quant_dl" if deep.is_deep(signal) else "quant_model"
        panel, notes = self.r.sample(spec["pool"], spec["end"])
        self._precheck(panel, signal)
        blob = colab_entry.pack_panel(panel)
        code, _ = collect_sources(SOURCES[kind])
        meta = {"what": what, "spec": spec, "data": fingerprint(panel), "digest": data_digest(panel), "notes": notes,
                "panel_sha256": hashlib.sha256(blob).hexdigest()}
        exp = colab.export_job(Job(
            kind=kind, title=f"Colab 训练｜{self._title(what, spec)}", code=code, entry=ENTRY[kind],
            params={"signal": signal, "checks": list(CHECK_POINTS)}, data={colab_entry.PANEL_FILE: blob},
            describe=self._describe(panel, signal, notes), meta=meta, import_hint=IMPORT_HINT))
        return self._view(exp)

    @staticmethod
    def _model_spec(what: str, raw: dict) -> tuple[dict, dict]:
        """规格照本机的核对；深度学习模板（model: mlp）照 deep.py 的。"""
        raw = raw if isinstance(raw, dict) else {}
        if what == "backtest":
            sig = raw.get("signal") if isinstance(raw.get("signal"), dict) else {}
            spec = deep.backtest_spec(raw) if deep.is_deep(sig) else specs.backtest_spec(raw)
            signal = spec["signal"]
            if signal["kind"] != "model":
                raise ResearchError("放到 Colab 上的是要训练的模型：用公式或 Python 代码打分的回测在本机跑就行")
            return spec, signal
        spec = deep.signal_spec(raw) if deep.is_deep(raw) else specs.signal_spec(dict(raw, kind="model"))
        return spec, spec

    @staticmethod
    def _title(what: str, spec: dict) -> str:
        if what == "backtest":
            return f"组合回测：{specs.signal_text(spec['signal'])[:40]}，持有 {spec['hold']} 只"
        return f"模型评估：{model_mod.KIND_NAMES[spec['model']]}，{len(spec['features'])} 个特征"

    @staticmethod
    def _precheck(panel, signal: dict) -> None:
        """导出前能在本机很快查出来的问题（省得到 Colab 上才报错）。"""
        t, n = panel.close.shape
        if n < model_mod.MIN_NAMES:
            raise ResearchError(f"股票池里至少要有 {model_mod.MIN_NAMES} 只股票")
        if t * n * len(signal["features"]) > model_mod.MAX_CELLS:
            raise ResearchError("数据太多：少用几个特征，或者换小一点的股票池")
        need = signal["train_days"] + signal["horizon"] + 1 + 30
        if t < need:
            raise ResearchError(f"数据不够：训练要先攒 {signal['train_days']} 个样本日、再留 {signal['horizon'] + 1} 天等收益揭晓，"
                                f"之后还要至少 30 天来评估；现在只有 {t} 个交易日")

    def _pool_name(self, pool_id: str) -> str:
        for p in self.r.warehouse.status():
            if p.get("id") == pool_id:
                return str(p.get("name") or pool_id)
        return pool_id

    def _describe(self, panel, signal: dict, notes: list[str]) -> list[str]:
        fp = fingerprint(panel)
        feats = "；".join(signal["features"])
        lines = [f"行情：{self._pool_name(panel.pool)}（{fp['symbols']} 只）的日线，{fp['first']} ~ {fp['last']}，"
                 f"{fp['days']} 个交易日（开高低收、成交量、复权因子、涨跌停标记）",
                 f"模型：{model_mod.KIND_NAMES[signal['model']]}，{len(signal['features'])} 个特征：{feats[:200]}",
                 *([f"网络：{deep.net_text(signal['net'])}"] if deep.is_deep(signal) else []),
                 "在 Colab 上做的：用整段数据滚动训练一遍，再把数据截在 "
                 + "、".join(f"{p:.0%}" for p in CHECK_POINTS) + " 处各重训一遍（导回以后查偷看未来）",
                 "评估、回测是导回以后在本机用 Colab 算的打分算的。不带任何密钥：只有上面的行情、看盘助手的源码和这次的参数。"]
        return lines + list(notes)

    @staticmethod
    def _view(exp: dict) -> dict:
        """运行环境给的导出结果，加上下载地址（下载要过运行环境的门槛，带 X-Runtime-Token）。"""
        from urllib.parse import quote
        out = dict(exp)
        out["downloads"] = [dict(f, url=f"/api/runtime/colab/{exp['job_id']}/files/{quote(f['name'])}")
                            for f in exp.get("files", [])]
        return out

    def list(self) -> list[dict]:
        if self.colab is None:
            return []
        return [self._view(x) for x in self.colab.list() if x.get("kind") in KINDS]

    @staticmethod
    def what_view() -> dict:
        """页面用：哪些能放到 Colab 上跑、怎么打开、诚实的说明。"""
        return {"what": [{"id": k, "name": v} for k, v in WHAT.items()], "kinds": KINDS, "how": HOW,
                "not_run_on_colab": NOT_RUN_ON_COLAB}

    # ---------------------------------------------------------------- 导回 ----

    def import_model(self, imp) -> dict:
        """运行环境核对过指纹以后交过来的结果：在本机算评估或回测，记成一次运行（在 Colab 上跑的）。"""
        meta = imp.meta if isinstance(imp.meta, dict) else {}
        what = meta.get("what")
        if what not in WHAT or not isinstance(meta.get("spec"), dict):
            raise _problem("这份结果的导出记录不全（不知道是评估还是回测），没有导回")
        try:
            spec, signal = self._model_spec(what, meta["spec"])
        except ResearchError as exc:
            raise _problem(f"导出时的规格现在用不了了（{exc}），没有导回") from None
        panel, notes = self._panel_as_exported(spec, meta)
        score, first, fit, cuts = self._read_scores(imp, panel, signal)
        check = lookahead(panel, {"score": (score, 0)}, lambda p: self._cut_scores(imp, cuts, p))
        if what == "model":
            out = self.r.finish_signal(None, spec, panel, notes, score, first, fit)
        else:
            out = self.r.finish_backtest(None, spec, panel, notes, score, first, fit)
        info = imp.info if isinstance(imp.info, dict) else {}
        on_colab = bool(info.get("colab"))
        took = info.get("seconds")
        where = "在 Colab 上" if on_colab else "在别的地方（不是 Colab）"
        line = (f"这次的模型是{where}训练的（任务 {imp.job_id}"
                + (f"，Python {str(info.get('python'))[:12]}" if info.get("python") else "")
                + (f"，用了 {_minutes(took)}" if isinstance(took, (int, float)) else "")
                + "）；评估、回测是导回以后在本机算的。")
        look = ("偷看未来的检查过了——" + check["text"] if check["ok"]
                else "没过偷看未来的检查：" + check["text"] + " 这次的数不能信。")
        out["notes"] = [line, look] + list(out.get("notes") or [])
        out["lookahead"] = check
        out["place"] = "colab"
        out["colab"] = {"job_id": imp.job_id, "on_colab": on_colab, "python": info.get("python"), "seconds": took,
                        "finished": info.get("finished"), "imported_at": now_iso()}
        kind = "model" if what == "model" else "backtest"
        run_id = uuid.uuid4().hex[:12]
        title = self._title(what, spec) + "（Colab）"
        self.r.runs.save(run_id, kind, title, out, place="colab", pinned=self.r._pinned())
        text = f"记成了一次运行：{title}" + ("" if check["ok"] else "。没过偷看未来的检查，这次的数不能信")
        return {"run_id": run_id, "kind": kind, "text": text, "lookahead_ok": bool(check["ok"])}

    def _panel_as_exported(self, spec: dict, meta: dict):
        """导出时用的那份面板：现在的数据截到导出时的最后一天，摘要要和导出时一样。"""
        try:
            panel, notes = self.r.sample(spec["pool"], spec["end"])
        except ResearchError as exc:
            raise _problem(f"本机这个股票池的数据现在读不出来（{exc}），没有导回") from None
        last = (meta.get("data") or {}).get("last")
        if last:
            panel = panel.until(last)
        if len(panel.dates) == 0 or data_digest(panel) != meta.get("digest"):
            raise _problem("本机这个股票池的数据和导出时不一样了（重新下载过、更新改了以前的价格，或者改了留出期），"
                           "Colab 上算的打分对不上现在的数据，没有导回。在看盘助手里重新导出一次，到 Colab 上再跑。")
        return panel, notes

    def _read_scores(self, imp, panel, signal: dict):
        res = imp.result if isinstance(imp.result, dict) else {}
        t, n = len(panel.dates), len(panel.symbols)
        if res.get("shape") != [t, n]:
            raise _problem(f"结果的大小（{res.get('shape')}）和导出时的数据（{t} 天 × {n} 只）对不上，没有导回")
        score = _array(imp.files, colab_entry.SCORE_FILE, (t, n))
        first = res.get("first")
        if not isinstance(first, int) or isinstance(first, bool) or not 0 <= first <= t:
            raise _problem("结果里第一次训练的位置不对，没有导回")
        if res.get("lag") != signal["horizon"] + 1:
            raise _problem("结果里等收益揭晓的天数和模型的设定对不上，没有导回")
        if np.isfinite(score[:first]).any():
            raise _problem("结果在第一次训练以前就有打分，不合规矩，没有导回")
        fit = {"refits": _refits(res.get("refits")), "lag": res["lag"],
               "notes": [str(x)[:300] for x in (res.get("notes") or [])[:10]] if isinstance(res.get("notes"), list) else []}
        cuts = {}
        for c in res.get("cuts") or []:
            if isinstance(c, dict) and isinstance(c.get("rows"), int):
                cuts[c["rows"]] = c
        want = {colab_entry.cut_rows(t, p) for p in CHECK_POINTS}
        if set(cuts) != want:
            raise _problem("结果里缺了截短数据重训的那几份（查偷看未来要用），没有导回")
        return score, first, fit, cuts

    @staticmethod
    def _cut_scores(imp, cuts: dict, p) -> dict:
        rows = len(p.dates)
        c = cuts[rows]
        if "error" in c:
            raise ResearchError(str(c["error"])[:300])
        return {"score": (_array(imp.files, str(c.get("file") or ""), (rows, len(p.symbols))), 0)}


def _array(files: dict, name: str, shape: tuple) -> np.ndarray:
    """读导回的一个 .npy（不可信的数据）：不许 pickle，形状、类型要对。"""
    path = (files or {}).get(name)
    if path is None:
        raise _problem(f"结果里没有 {name[:60]}，没有导回")
    try:
        arr = np.load(path, mmap_mode="r", allow_pickle=False)
    except (ValueError, OSError):
        raise _problem(f"结果文件 {name[:60]} 读不了，没有导回") from None
    if not isinstance(arr, np.ndarray) or arr.shape != tuple(shape) or arr.dtype.kind != "f":
        raise _problem(f"结果文件 {name[:60]} 的大小或类型不对（要 {shape[0]} × {shape[1]} 的小数），没有导回")
    out = np.array(arr, dtype=float)
    out[~np.isfinite(out)] = np.nan
    return out


def _refits(raw) -> list[dict]:
    """训练记录只取认得的字段，类型不对的当没有（页面和 model.describe 用）。"""
    out = []
    if not isinstance(raw, list):
        return out
    for r in raw[:MAX_REFITS]:
        if not isinstance(r, dict):
            continue
        rec = {}
        for k in REFIT_KEYS:
            if k not in r:                     # 只留它有的字段（岭回归没有 loss，深度学习没有权重）
                continue
            v = r[k]
            if k == "weights":
                v = [_num(x) for x in v[:model_mod.MAX_FEATURES]] if isinstance(v, list) else None
            elif k in ("converged", "trained"):
                v = bool(v)
            elif k in ("date", "from", "to"):
                v = str(v)[:10] if v is not None else None
            elif k in ("index", "rows"):
                v = int(v) if isinstance(v, int) and not isinstance(v, bool) else None
            else:
                v = _num(v)
            rec[k] = v
        out.append(rec)
    return out


def _num(v):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return None
    return float(v)


def _minutes(seconds: float) -> str:
    if seconds < 90:
        return f"{seconds:.0f} 秒"
    return f"{seconds / 60:.1f} 分钟"
