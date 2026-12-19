"""量化研究模块的路由：/api/research/…（挂法见 server/registry.py 开头的说明）。

耗时的事（下载、因子评估、回测、扫描……）都登记成后台任务，接口马上返回任务；页面用
`GET /api/research/jobs/{id}` 看进度、取结果，`POST /api/research/jobs/{id}/cancel` 叫停。

规格里有 Python 代码（pycode.py）的请求，和运行环境自己的接口一个门槛：运行环境打开了、请求来自本机
（或者允许了别的设备）、来源是 QPan金融终端自己的页面、带着 X-Runtime-Token（见 docs/tx-runtime-notes.md）。
"""

from __future__ import annotations

from typing import Optional

from fastapi import HTTPException, Query, Request
from fastapi.responses import PlainTextResponse, Response
from pydantic import BaseModel, Field

from ..app import opt_list_field
from . import pycode, qapi
from .colab_jobs import ColabJobs
from .tools import make_tools
from .common import ResearchError
from .library import AUTO_EVERY
from .service import Research
from .warehouse import MAX_CUSTOM, WarehouseReader


class DownloadBody(BaseModel):
    pool: str = Field(default="", max_length=60)
    start: str = Field(default="", max_length=10)
    name: str = Field(default="", max_length=40)
    symbols: list[str] | None = opt_list_field(MAX_CUSTOM + 50)


class FormulaBody(BaseModel):
    formula: str = Field(default="", max_length=600)
    params: dict | None = None


class SpecBody(BaseModel):
    spec: dict = Field(default_factory=dict)
    date: str = Field(default="", max_length=10)


class HoldoutBody(BaseModel):
    start: str = Field(default="", max_length=10)
    reason: str = Field(default="", max_length=200)


class ValidateBody(BaseModel):
    kind: str = Field(default="backtest", max_length=20)
    spec: dict = Field(default_factory=dict)
    purpose: str = Field(default="", max_length=200)


class LibraryBody(BaseModel):
    kind: str = Field(default="", max_length=20)
    name: str = Field(default="", max_length=60)
    note: str = Field(default="", max_length=500)
    run: str = Field(default="", max_length=32)
    spec: dict = Field(default_factory=dict)


class CodeBody(BaseModel):
    code: str = Field(default="", max_length=2 * pycode.MAX_CODE)     # 超过 MAX_CODE 的由 check_text 说清楚
    params: dict | None = None
    use: str = Field(default="backtest", max_length=20)               # factor：只能是 score()；backtest：score() 或 weights()
    run: bool = False


class ColabBody(BaseModel):
    what: str = Field(default="model", max_length=20)
    spec: dict = Field(default_factory=dict)


class LibraryEdit(BaseModel):
    name: Optional[str] = Field(default=None, max_length=60)
    note: Optional[str] = Field(default=None, max_length=500)
    auto_update: Optional[bool] = None


def _guard(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except ResearchError as exc:
        raise HTTPException(400, str(exc)) from None


def _uses_code(obj, depth: int = 0) -> bool:
    """规格里（因子、回测的打分、扫描和稳健性检查的底……）有没有 Python 代码。"""
    if not isinstance(obj, dict) or depth > 4:
        return False
    if isinstance(obj.get("code"), str) and obj["code"].strip():
        return True
    return any(_uses_code(v, depth + 1) for v in obj.values() if isinstance(v, dict))


def _attachment(filename: str) -> str:
    """下载的文件名：中文名用 RFC 5987 的写法，另给一个只有 ASCII 的。"""
    from urllib.parse import quote
    plain = "".join(c if c.isascii() and (c.isalnum() or c in "-_.") else "_" for c in filename) or "export"
    return f"attachment; filename=\"{plain}\"; filename*=UTF-8''{quote(filename)}"


def _csv(text: str, filename: str) -> PlainTextResponse:
    return PlainTextResponse(text, media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": _attachment(filename)})


def register(deps):
    app = deps.app

    def runtime():
        return getattr(app.state, "runtime", None)

    research = Research(deps.settings.data_dir, runtime=runtime)
    app.state.research = research                # 测试里拿得到；别的模块不要直接用它（走 deps.events）

    reader = WarehouseReader(research.warehouse)

    def lend_warehouse(payload: dict) -> None:
        """别的模块要读数据仓（价格行为的股票池形态统计，方案 5.6）：publish("research.warehouse", {"reply": 收的函数})，
        收到一个只读的外壳（pools、data_version、symbol_rows、panel）。读面板要读文件，别在请求里等。"""
        reply = (payload or {}).get("reply")
        if callable(reply):
            reply(reader)

    deps.events.subscribe("research.warehouse", lend_warehouse)

    # 训练放到 Colab 上跑（方案 8.9，colab_jobs.py）：运行环境注册得比这里晚，建好 Colab 以后发 runtime.colab，
    # 在那时登记导回的处理函数（导回走运行环境的 POST /api/runtime/colab/import）。
    colab_jobs = ColabJobs(research)
    deps.events.subscribe("runtime.colab", lambda payload: colab_jobs.attach((payload or {}).get("colab")))

    def code_gate(request: Request, *found) -> None:
        """规格里有 Python 代码时先过运行环境的门槛（只认本机、核对来源、带口令）。后台任务不再查请求，
        但运行环境的开关关着时照样跑不了（pycode.Runner）。"""
        if not any(_uses_code(x) for x in found):
            return
        rt = runtime()
        if rt is None:
            raise HTTPException(409, "运行环境模块没起来，跑不了 Python 代码（「模块」里看原因）")
        rt.check(request)

    def colab_gate(request: Request) -> None:
        """导出到 Colab、看导出过的任务：和运行环境自己的 Colab 接口一个门槛（只认本机、核对来源、带口令；
        不要求运行环境开着——导出导回都不在本机跑代码）。"""
        rt = runtime()
        if rt is None:
            raise HTTPException(409, "运行环境模块没起来，导不出 Colab 笔记本（「模块」里看原因）")
        rt.check(request, need_enabled=False)
        colab_jobs.attach(getattr(rt, "colab", None))          # 兜底：事件没收到时也登记得上

    @app.get("/api/research/meta")
    def meta():
        return research.meta()

    # ------------------------------------------------------------ Colab ----
    @app.get("/api/research/colab")
    def colab_list(request: Request):
        colab_gate(request)
        return {"exports": colab_jobs.list(), "what": colab_jobs.what_view()}

    @app.post("/api/research/colab/export")
    def colab_export(request: Request, body: ColabBody):
        """把一次训练导出成 Colab 笔记本（what：model 模型评估 / backtest 用模型打分的回测）。返回任务号和下载地址。"""
        colab_gate(request)
        return _guard(colab_jobs.export, {"what": body.what, "spec": body.spec})

    # ------------------------------------------------------------ 数据仓 ----
    @app.get("/api/research/pools")
    def pools():
        return {"catalog": research.meta()["pools"], "stored": research.warehouse.status()}

    @app.post("/api/research/pools/download")
    def pools_download(body: DownloadBody):
        return _guard(research.start_download, body.pool, body.start, body.name, body.symbols)

    @app.get("/api/research/pools/{pool_id}/symbols")
    def pools_symbols(pool_id: str):
        return _guard(research.warehouse.symbols_view, pool_id[:60])

    @app.delete("/api/research/pools/{pool_id}")
    def pools_delete(pool_id: str):
        return _guard(research.warehouse.delete_pool, pool_id[:60])

    @app.get("/api/research/export/bars")
    def export_bars(symbol: str = Query(..., max_length=20)):
        text = _guard(research.warehouse.export_symbol_csv, symbol)
        return _csv(text, f"{symbol}.csv")

    @app.get("/api/research/export/panel")
    def export_panel(pool: str = Query(..., max_length=60), field: str = Query("close", max_length=20)):
        text = _guard(research.warehouse.export_panel_csv, pool, field)
        return _csv(text, f"{pool}-{field}.csv")

    # ------------------------------------------------------------ 因子 ----
    @app.post("/api/research/factor/check")
    def factor_check(body: FormulaBody):
        return _guard(research.check_formula, body.formula, body.params)

    @app.post("/api/research/factor/evaluate")
    def factor_evaluate(request: Request, body: SpecBody):
        code_gate(request, body.spec)
        return _guard(research.start_signal, body.spec, "factor")

    @app.post("/api/research/code/check")
    def code_check(request: Request, body: CodeBody):
        """写代码时的检查：只看写法（解析，不执行）；run=true 时在合成数据上试跑一次、查偷看未来（要过门槛）。
        代码本身的问题照常返回（ok=false，error_detail 指到行），不当成请求出错。"""
        if body.run:
            code_gate(request, {"code": body.code or "#"})
        try:
            return research.check_code({"code": body.code, "params": body.params, "use": body.use}, body.run)
        except ResearchError as exc:
            return {"ok": False, "error": str(exc), "error_detail": getattr(exc, "detail", None)}

    @app.post("/api/research/model/evaluate")
    def model_evaluate(body: SpecBody):
        return _guard(research.start_signal, body.spec, "model")

    @app.post("/api/research/allocation/evaluate")
    def allocation_evaluate(body: SpecBody):
        return _guard(research.start_allocation, body.spec)

    @app.post("/api/research/backtest/run")
    def backtest_run(request: Request, body: SpecBody):
        code_gate(request, body.spec)
        return _guard(research.start_backtest, body.spec)

    @app.post("/api/research/sweep/run")
    def sweep_run(request: Request, body: SpecBody):
        code_gate(request, body.spec)
        return _guard(research.start_sweep, body.spec, False)

    @app.post("/api/research/walk/run")
    def walk_run(request: Request, body: SpecBody):
        code_gate(request, body.spec)
        return _guard(research.start_sweep, body.spec, True)

    # ------------------------------------------------------------ 留出期 ----
    @app.get("/api/research/holdouts/{pool_id}")
    def holdout_get(pool_id: str):
        return _guard(research.holdout_info, pool_id[:60])

    @app.post("/api/research/holdouts/{pool_id}")
    def holdout_set(pool_id: str, body: HoldoutBody):
        return _guard(research.set_holdout, pool_id[:60], body.start, body.reason)

    @app.post("/api/research/validate")
    def holdout_validate(request: Request, body: ValidateBody):
        code_gate(request, body.spec)
        return _guard(research.start_validate, {"kind": body.kind, "spec": body.spec, "purpose": body.purpose})

    @app.post("/api/research/robust/run")
    def robust_run(request: Request, body: SpecBody):
        code_gate(request, body.spec)
        return _guard(research.start_robust, body.spec)

    @app.post("/api/research/snapshot")
    def signal_snapshot(request: Request, body: SpecBody):
        code_gate(request, body.spec)
        return _guard(research.snapshot, body.spec, body.date)

    # ------------------------------------------------------------ 任务 ----
    @app.get("/api/research/jobs")
    def jobs(kind: str | None = Query(None, max_length=30)):
        return {"jobs": [j.public() for j in research.jobs.list(kind)]}

    @app.get("/api/research/jobs/{job_id}")
    def job_view(job_id: str):
        job = research.jobs.get(job_id[:20])
        if job is None:
            raise HTTPException(404, "没有这个任务（服务重启以后，之前的任务不再保留）")
        return job.public(with_result=True)

    # ------------------------------------------------------------ 成果库 ----
    lib = research.library

    @app.get("/api/research/library")
    def library_list(kind: str | None = Query(None, max_length=20)):
        return {"items": lib.items(kind)}

    @app.post("/api/research/library")
    def library_save(request: Request, body: LibraryBody):
        run = _guard(research.runs.get, body.run[:32], False) if body.run else None
        if body.kind != "result":                  # 「结果」只钉住做完的运行，不重算
            code_gate(request, body.spec, (run or {}).get("spec"))
        return _guard(lib.start_save, {"kind": body.kind, "name": body.name, "note": body.note, "run": body.run,
                                       "spec": body.spec})

    @app.get("/api/research/library/{item_id}")
    def library_item(item_id: str):
        return _guard(lib.get, item_id[:20])

    @app.post("/api/research/library/{item_id}/update")
    def library_update(request: Request, item_id: str):
        code_gate(request, _guard(lib.get, item_id[:20]).get("spec"))
        return _guard(lib.start_update, item_id[:20])

    @app.post("/api/research/library/{item_id}/edit")
    def library_edit(item_id: str, body: LibraryEdit):
        return _guard(lib.edit, item_id[:20], body.name, body.note, body.auto_update)

    @app.delete("/api/research/library/{item_id}")
    def library_delete(item_id: str):
        return _guard(lib.delete, item_id[:20])

    @app.get("/api/research/library/{item_id}/export")
    def library_export(item_id: str, format: str = Query("csv", max_length=8)):
        text, name, media = _guard(lib.export, item_id[:20], format)
        return Response(text, media_type=media, headers={"Content-Disposition": _attachment(name)})

    deps.scheduler.every(AUTO_EVERY, lambda: lib.refresh_auto(), "研究模块：成果库自动更新")

    # ------------------------------------------------------------ 运行记录 ----
    @app.get("/api/research/runs")
    def runs_list(kind: str | None = Query(None, max_length=20), pool: str | None = Query(None, max_length=60),
                  strategy_key: str | None = Query(None, max_length=20), limit: int = Query(100, ge=1, le=500)):
        return {"runs": research.runs.list(kind, pool, strategy_key, limit)}

    @app.get("/api/research/runs/{run_id}")
    def run_view(run_id: str):
        run = _guard(research.runs.get, run_id[:32])
        if run is None:
            raise HTTPException(404, "没有这次运行（最多留最近 300 次，成果库引用着的一直留着）")
        return run

    # 「在笔记本中打开」：给一个 .ipynb，页面交给运行环境的 POST /api/runtime/notebooks 导入
    @app.get("/api/research/runs/{run_id}/notebook")
    def run_notebook(run_id: str):
        run = _guard(research.runs.get, run_id[:32], False)
        if run is None:
            raise HTTPException(404, "没有这次运行")
        nb = qapi.notebook_for_run(run)
        return {"name": nb["metadata"]["kanpan"]["name"], "notebook": nb}

    @app.get("/api/research/library/{item_id}/notebook")
    def library_notebook(item_id: str):
        nb = qapi.notebook_for_item(_guard(lib.get, item_id[:20]))
        return {"name": nb["metadata"]["kanpan"]["name"], "notebook": nb}

    @app.get("/api/research/jobs/{job_id}/export")
    def job_export(job_id: str, part: str = Query(..., max_length=20)):
        text, name = _guard(research.export_job, job_id[:20], part)
        return _csv(text, name)

    @app.post("/api/research/jobs/{job_id}/cancel")
    def job_cancel(job_id: str):
        return {"cancelled": research.jobs.cancel(job_id[:20])}

    return {"features": ["research"], "tools": make_tools(research), "close": research.close}
