"""运行环境的路由：/api/runtime/…（挂法见 server/registry.py 开头，接口表见 docs/tx-runtime-notes.md 第 8 节）。

门槛：除了 /status 和 /modules 的列表，都要过 `service.check(request)`（开关、只认本机、Origin、口令，见 gate.py）；
模块页面的文件（/modules/<id>/files/…）不要口令（`<script type=module>` 带不了请求头），别的照旧。
别的模块用 `app.state.runtime`（RuntimeService）。
"""

from __future__ import annotations

import tempfile
from urllib.parse import quote

from fastapi import Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from ..app import list_field, opt_list_field
from . import colab as colab_mod
from .modules import MAX_UPLOAD as MODULE_ZIP_MAX
from .modules import WARNING as MODULE_WARNING
from .modules import ModuleExists, Modules
from .packages import MAX_PACKAGES, Packages
from .gate import REMOTE_SETTING, TOKEN_HEADER, Denied
from .kernels import AI_WAIT, KernelManager
from .notebooks import Conflict, Notebooks, NotFound, dumps, new_cell
from .process import RuntimeProblem
from .service import DEFAULT_TIMEOUT, MAX_TIMEOUT, RuntimeService

AI_TEXT_LIMIT = 4000            # 给助手看的输出每段最多多少字（Talyx 的 notebook_routes 也是 4000）
AI_TIMEOUT = 120.0


class SettingsBody(BaseModel):
    enabled: bool | None = None
    allow_remote: bool | None = None


class RunBody(BaseModel):
    code: str = Field(max_length=200_000)
    inputs: dict | None = None
    returns: list[str] | None = opt_list_field(50)
    timeout: float | None = Field(default=DEFAULT_TIMEOUT, gt=0, le=MAX_TIMEOUT)


class CreateBody(BaseModel):
    name: str = Field(max_length=200)
    notebook: dict | None = None                # 给了就是导入（.ipynb 的内容）


class SaveBody(BaseModel):
    notebook: dict
    version: str | None = Field(default=None, max_length=64)


class NameBody(BaseModel):
    name: str = Field(max_length=200)


class ExecuteBody(BaseModel):
    cell: str = Field(max_length=64)
    code: str = Field(max_length=1_000_000)


class InputBody(BaseModel):
    cell: str = Field(max_length=64)
    value: str = Field(default="", max_length=100_000)


class ColabExportBody(BaseModel):
    files: list[str] | None = opt_list_field(colab_mod.LIST_FILES_MAX)


class PackagesBody(BaseModel):
    packages: list[str] = list_field(MAX_PACKAGES * 2)          # 具体的条数和写法在 packages.parse_specs 里查


class ModulePathBody(BaseModel):
    path: str = Field(max_length=1000)                          # 文件夹或 .zip 的完整路径（本机的调用方用）
    replace: bool = False


def _attachment(name: str) -> dict:
    return {"Content-Disposition": f"attachment; filename=\"download\"; filename*=UTF-8''{quote(name)}",
            "Cache-Control": "no-store"}


async def _denied(request: Request, exc: Denied):
    return JSONResponse({"error": str(exc.detail), "code": exc.code}, status_code=403)


async def _problem(request: Request, exc: RuntimeProblem):
    return JSONResponse({"error": str(exc)}, status_code=409)


async def _conflict(request: Request, exc: Conflict):
    return JSONResponse({"error": str(exc), "code": "conflict"}, status_code=409)


async def _not_found(request: Request, exc: NotFound):
    return JSONResponse({"error": str(exc)}, status_code=404)


async def _exists(request: Request, exc: ModuleExists):
    return JSONResponse({"error": str(exc), "code": "exists", "installed": exc.installed, "incoming": exc.incoming},
                        status_code=409)


def register(deps):
    service = RuntimeService(deps.settings.data_dir, spare=bool(deps.live))
    notebooks = Notebooks(service.root)
    kernels = KernelManager(service, notebooks)
    colab = colab_mod.Colab(service.root / "colab", files_dir=service.files_dir, settings_dir=service.data_dir)
    packages = Packages(service.root, on_change=service.drop_spare)
    service.site_dirs = packages.site_dirs
    modules = Modules(service.root, service.data_dir, deps, switch_on=lambda: service.enabled)
    service.switch_hooks.append(modules.on_switch)              # 关掉时全部摘下，打开时装回启用了的
    service.notebooks, service.kernels, service.colab, service.packages = notebooks, kernels, colab, packages
    service.modules = modules
    app = deps.app
    app.state.runtime = service
    app.add_exception_handler(Denied, _denied)
    app.add_exception_handler(RuntimeProblem, _problem)
    app.add_exception_handler(Conflict, _conflict)
    app.add_exception_handler(NotFound, _not_found)
    app.add_exception_handler(ModuleExists, _exists)

    def status_view(request: Request) -> dict:
        out = service.status(request)
        out["kernels"] = [k.brief() for k in kernels.all()]
        mods = modules.public()
        out["modules"] = {"installed": len(mods), "up": sum(1 for m in mods if m["up"])}
        return out

    @app.get("/api/runtime/status")
    def status(request: Request):
        return status_view(request)

    @app.get("/api/runtime/token")
    def token(request: Request):
        service.check(request, need_enabled=False, need_token=False)
        return JSONResponse({"token": service.gate.issue_token(), "header": TOKEN_HEADER},
                            headers={"Cache-Control": "no-store"})

    @app.post("/api/runtime/settings")
    def change_settings(request: Request, body: SettingsBody):
        if not service.gate.is_local(request):
            raise Denied("remote", REMOTE_SETTING)
        service.check(request, need_enabled=False)
        service.set_settings(enabled=body.enabled, allow_remote=body.allow_remote)
        return status_view(request)

    @app.post("/api/runtime/run")
    def run(request: Request, body: RunBody):
        service.check(request)
        returns = ["result"] if body.returns is None else body.returns
        result = service.run(body.code, body.inputs, returns=returns, timeout=body.timeout, label="页面")
        return result.public()

    # ------------------------------------------------------------ 笔记本 ----
    @app.get("/api/runtime/notebooks")
    def nb_list(request: Request):
        service.check(request)
        return {"notebooks": notebooks.list(), "kernels": [k.brief() for k in kernels.all()]}

    @app.post("/api/runtime/notebooks")
    def nb_create(request: Request, body: CreateBody):
        service.check(request)
        nb_id, nb, version = notebooks.create(body.name, body.notebook)
        return {"id": nb_id, "notebook": nb, "version": version}

    @app.get("/api/runtime/notebooks/{nb_id}")
    def nb_read(request: Request, nb_id: str):
        service.check(request)
        nb, version = notebooks.read(nb_id)
        kernel = kernels.get(nb_id)
        return {"id": nb_id, "notebook": nb, "version": version, "kernel": kernel.snapshot()}

    @app.put("/api/runtime/notebooks/{nb_id}")
    def nb_save(request: Request, nb_id: str, body: SaveBody):
        service.check(request)
        _, version = notebooks.save(nb_id, body.notebook, body.version or "")
        return {"version": version}

    @app.delete("/api/runtime/notebooks/{nb_id}")
    def nb_delete(request: Request, nb_id: str):
        service.check(request)
        notebooks.read(nb_id)                                       # 没有就 404
        kernels.drop(nb_id)
        notebooks.delete(nb_id)
        return {"ok": True}

    @app.post("/api/runtime/notebooks/{nb_id}/rename")
    def nb_rename(request: Request, nb_id: str, body: NameBody):
        service.check(request)
        nb, version = notebooks.rename(nb_id, body.name)
        name = nb["metadata"]["kanpan"]["name"]
        kernels.rename(nb_id, name)
        return {"name": name, "version": version}

    @app.get("/api/runtime/notebooks/{nb_id}/file")
    def nb_file(request: Request, nb_id: str):
        """下载 .ipynb（Jupyter、Colab 都能直接打开）。页面带着口令取，再存成文件。"""
        service.check(request)
        nb, _ = notebooks.read(nb_id)
        name = nb["metadata"]["kanpan"]["name"]
        return Response(dumps(nb), media_type="application/x-ipynb+json",
                        headers={"Content-Disposition": f"attachment; filename=\"notebook.ipynb\"; "
                                                        f"filename*=UTF-8''{quote(name + '.ipynb')}",
                                 "Cache-Control": "no-store"})

    @app.get("/api/runtime/notebooks/{nb_id}/kernel")
    def kernel_view(request: Request, nb_id: str):
        service.check(request)
        return kernels.get(nb_id).snapshot()

    @app.post("/api/runtime/notebooks/{nb_id}/kernel/execute")
    def kernel_execute(request: Request, nb_id: str, body: ExecuteBody):
        service.check(request)
        return kernels.get(nb_id).execute(body.cell, body.code)

    @app.post("/api/runtime/notebooks/{nb_id}/kernel/interrupt")
    def kernel_interrupt(request: Request, nb_id: str):
        service.check(request)
        kernels.get(nb_id).interrupt()
        return {"ok": True}

    @app.post("/api/runtime/notebooks/{nb_id}/kernel/restart")
    def kernel_restart(request: Request, nb_id: str):
        service.check(request)
        return kernels.get(nb_id).restart()

    @app.post("/api/runtime/notebooks/{nb_id}/kernel/stop")
    def kernel_stop(request: Request, nb_id: str):
        service.check(request)
        kernels.get(nb_id).stop()
        return {"ok": True}

    @app.post("/api/runtime/notebooks/{nb_id}/kernel/input")
    def kernel_input(request: Request, nb_id: str, body: InputBody):
        service.check(request)
        kernels.get(nb_id).reply(body.cell, body.value)
        return {"ok": True}

    @app.get("/api/runtime/notebooks/{nb_id}/kernel/events")
    def kernel_events(request: Request, nb_id: str, after: int = Query(0, ge=0),
                      wait: float = Query(0, ge=0, le=25), epoch: str = Query("", max_length=16)):
        service.check(request)
        return kernels.get(nb_id).events(after, wait, epoch)

    @app.get("/api/runtime/notebooks/{nb_id}/kernel/variables/{name}")
    def kernel_variable(request: Request, nb_id: str, name: str):
        service.check(request)
        if not name.isidentifier():
            raise RuntimeProblem("变量名不对")
        return {"name": name, "table": kernels.get(nb_id).table(name)}

    # ------------------------------------------------------------- Colab ----
    # 导出、导回不在本机跑代码，所以不要求运行环境开着（研究页的训练任务也走这里导回）；门槛的其余几条照样要过。
    @app.get("/api/runtime/notebooks/{nb_id}/colab")
    def colab_plan(request: Request, nb_id: str):
        service.check(request)
        nb, _ = notebooks.read(nb_id)
        return colab.plan_notebook(nb)

    @app.post("/api/runtime/notebooks/{nb_id}/colab")
    def colab_export_notebook(request: Request, nb_id: str, body: ColabExportBody):
        service.check(request)
        nb, _ = notebooks.read(nb_id)
        return colab.export_notebook(nb_id, nb, nb["metadata"]["kanpan"]["name"], body.files or [])

    @app.get("/api/runtime/colab")
    def colab_list(request: Request):
        service.check(request, need_enabled=False)
        return {"exports": colab.list(), "not_on_real_colab": colab_mod.NOT_ON_REAL_COLAB}

    @app.get("/api/runtime/colab/{job_id}")
    def colab_get(request: Request, job_id: str):
        service.check(request, need_enabled=False)
        return colab.get(job_id)

    @app.get("/api/runtime/colab/{job_id}/files/{name}")
    def colab_file(request: Request, job_id: str, name: str):
        service.check(request, need_enabled=False)
        path = colab.file(job_id, name)
        media = "application/x-ipynb+json" if name.endswith(".ipynb") else "application/zip"
        return FileResponse(path, media_type=media, headers=_attachment(name))

    @app.delete("/api/runtime/colab/{job_id}")
    def colab_delete(request: Request, job_id: str):
        service.check(request, need_enabled=False)
        colab.delete(job_id)
        return {"ok": True}

    @app.post("/api/runtime/colab/import")
    async def colab_import(request: Request):
        """导回结果：请求体就是压缩包（边收边存到临时文件，超过上限就停）。"""
        service.check(request, need_enabled=False)
        with tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024) as fh:
            size = 0
            async for chunk in request.stream():
                size += len(chunk)
                if size > colab_mod.RESULT_ZIP_MAX:
                    raise RuntimeProblem(f"压缩包太大（超过 {colab_mod.helper.fmt_size(colab_mod.RESULT_ZIP_MAX)}）")
                fh.write(chunk)
            if not size:
                raise RuntimeProblem("没有收到压缩包")
            return await run_in_threadpool(colab.import_result, fh)

    # 装包（第 6 节）----------------------------------------------------------
    def packages_view() -> dict:
        out = packages.state()
        since = packages.changed_at
        stale = service.stale_sessions(since) if since else []
        by_session = {id(k.session): k for k in kernels.all() if k.session is not None}
        out["restart"] = [{"id": by_session[id(s)].nb_id, "name": by_session[id(s)].name}
                          for s in stale if id(s) in by_session]
        out["other_sessions"] = [s.label or "（没起名字）" for s in stale if id(s) not in by_session]
        return out

    @app.get("/api/runtime/packages")
    def packages_state(request: Request):
        service.check(request)
        return packages_view()

    @app.post("/api/runtime/packages/install")
    def packages_install(request: Request, body: PackagesBody):
        service.check(request)
        packages.install(body.packages)
        return packages_view()

    @app.post("/api/runtime/packages/uninstall")
    def packages_uninstall(request: Request, body: PackagesBody):
        service.check(request)
        packages.uninstall(body.packages)
        return packages_view()

    @app.post("/api/runtime/packages/cancel")
    def packages_cancel(request: Request):
        service.check(request)
        packages.cancel()
        return packages_view()

    # 从文件装模块（第 7 节）---------------------------------------------------
    def modules_view() -> dict:
        return {"modules": modules.public(), "on": service.enabled, "warning": MODULE_WARNING}

    @app.get("/api/runtime/modules")
    def modules_list():
        return modules_view()

    @app.post("/api/runtime/modules/install")
    async def modules_install(request: Request, replace: bool = Query(False)):
        """请求体就是 ZIP（页面上选的文件夹，页面先打成不压缩的 ZIP）。边收边存，超过上限就停。"""
        service.check(request)
        with tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024) as fh:
            size = 0
            async for chunk in request.stream():
                size += len(chunk)
                if size > MODULE_ZIP_MAX:
                    raise RuntimeProblem(f"压缩包太大（超过 {MODULE_ZIP_MAX // (1024 * 1024)} MB）")
                fh.write(chunk)
            if not size:
                raise RuntimeProblem("没有收到压缩包")
            row = await run_in_threadpool(modules.install_zip, fh, replace=replace)
        return {"module": row, **modules_view()}

    @app.post("/api/runtime/modules/install-path")
    def modules_install_path(request: Request, body: ModulePathBody):
        service.check(request)
        return {"module": modules.install_path(body.path, replace=body.replace), **modules_view()}

    @app.post("/api/runtime/modules/{mid}/{action}")
    def modules_action(request: Request, mid: str, action: str):
        service.check(request)
        do = {"enable": modules.enable, "disable": modules.disable, "reload": modules.reload}.get(action)
        if do is None:
            raise NotFound("没有这个操作")
        return {"module": do(mid[:40]), **modules_view()}

    @app.delete("/api/runtime/modules/{mid}")
    def modules_uninstall(request: Request, mid: str):
        service.check(request)
        return {"removed": modules.uninstall(mid[:40]), **modules_view()}

    @app.get("/api/runtime/modules/{mid}/files/{stamp}/{path:path}")
    def modules_file(request: Request, mid: str, stamp: str, path: str):
        service.check(request, need_token=False)
        full, ctype = modules.page_file(mid[:40], stamp[:20], path)
        return FileResponse(full, media_type=ctype, headers={"Cache-Control": "no-store"})

    def close() -> None:
        modules.close()
        packages.close()
        kernels.close()
        service.close()

    # 先注册的模块（研究模块）拿不到 app.state.runtime，靠这个事件登记导回的处理函数（Colab.on_import）。
    # 只在这里发一次：订阅的一方要在自己的 register 里先订阅（docs/tx-runtime-notes.md 9.1）。
    deps.events.publish("runtime.colab", {"colab": colab})
    # 开关开着时，把上次启用了的模块按依赖的先后装回来（自带的模块都在运行环境之前装好了）
    if service.enabled:
        modules.load_enabled()
    return {"features": ["runtime"], "tools": _tools(service, notebooks, kernels, packages, modules), "close": close}


# ---------------------------------------------------------------- 工具 ----
def _clip(text: str, limit: int = AI_TEXT_LIMIT) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n…（后面还有 {len(text) - limit:,} 个字没有给出）"


def _output_text(output: dict) -> str:
    """给助手看的一条输出：只留文字（图、表给一句说明），每段最多 4000 字。"""
    kind = output.get("output_type")
    if kind == "stream":
        return _clip(str(output.get("text", "")))
    if kind == "error":
        lines = output.get("traceback") or [f"{output.get('ename')}: {output.get('evalue')}"]
        return _clip("\n".join(str(x) for x in lines))
    data = output.get("data") or {}
    notes = []
    if "image/png" in data:
        notes.append("（一张图）")
    table = data.get("application/vnd.kanpan.table+json")
    if isinstance(table, dict):
        notes.append(f"（一张表，{table.get('shape')}）")
    if "application/vnd.kanpan.chart+json" in data:
        notes.append("（一张折线 / 柱状图）")
    return _clip(" ".join(notes + [str(data.get("text/plain", ""))]).strip())


def _cell_view(cell: dict) -> dict:
    out = {"id": cell.get("id"), "type": cell.get("cell_type"), "source": _clip(str(cell.get("source", "")), 20_000)}
    if cell.get("cell_type") == "code":
        out["execution_count"] = cell.get("execution_count")
        out["outputs"] = [_output_text(o) for o in cell.get("outputs") or []]
    return out


def _tools(service: RuntimeService, notebooks: Notebooks, kernels: KernelManager, packages: Packages,
           modules: Modules) -> list[dict]:
    def guard(fn):
        def handler(args: dict) -> dict:
            why = service.why_not()
            if why:
                return {"error": why}
            try:
                return fn(args or {})
            except RuntimeProblem as exc:
                return {"error": str(exc)}
        return handler

    def run_python(args: dict) -> dict:
        timeout = min(float(args.get("timeout") or 30), AI_TIMEOUT)
        returns = args.get("returns") or ["result"]
        result = service.run(str(args.get("code", "")), None, returns=returns, timeout=timeout, label="助手")
        out = result.public()
        out["stdout"], out["stderr"] = _clip(out["stdout"]), _clip(out["stderr"])
        if out.get("error"):
            out["error"] = {k: out["error"].get(k) for k in ("ename", "evalue", "line")} | {
                "text": _clip(out["error"].get("text") or "")}
        return out

    def nb_list(args: dict) -> dict:
        return {"notebooks": [{k: n[k] for k in ("id", "name", "cells", "updated")} for n in notebooks.list()]}

    def nb_read(args: dict) -> dict:
        nb, version = notebooks.read(str(args.get("notebook", "")))
        return {"id": args.get("notebook"), "name": nb["metadata"]["kanpan"]["name"], "version": version,
                "cells": [_cell_view(c) for c in nb["cells"]]}

    def nb_edit(args: dict) -> dict:
        nb_id = str(args.get("notebook", ""))
        source = str(args.get("source", ""))
        kind = args.get("type") or "code"
        if kind not in ("code", "markdown"):
            raise RuntimeProblem("type 只能是 code 或 markdown")
        target, after = args.get("cell"), args.get("after")
        box: dict = {}

        def change(nb: dict) -> None:
            cells = nb["cells"]
            if target:
                cell = next((c for c in cells if c["id"] == target), None)
                if cell is None:
                    raise RuntimeProblem("没有这一格")
                cell["source"] = source
                if cell["cell_type"] == "code":
                    cell["outputs"], cell["execution_count"] = [], None
                box["cell"] = cell["id"]
                return
            cell = new_cell(kind, source)
            at = len(cells)
            if after:
                at = next((i + 1 for i, c in enumerate(cells) if c["id"] == after), None)
                if at is None:
                    raise RuntimeProblem("没有 after 指的那一格")
            cells.insert(at, cell)
            box["cell"] = cell["id"]

        _, version = notebooks.update(nb_id, change)
        return {"cell": box["cell"], "version": version,
                "note": "页面上开着这个笔记本时，页面会提示别处改过了，重新打开就能看到"}

    def nb_run(args: dict) -> dict:
        nb_id, cell_id = str(args.get("notebook", "")), str(args.get("cell", ""))
        nb, _ = notebooks.read(nb_id)
        cell = next((c for c in nb["cells"] if c["id"] == cell_id), None)
        if cell is None or cell["cell_type"] != "code":
            raise RuntimeProblem("没有这一格代码")
        shown = args.get("_shown_code")                 # 批准卡片上给用户看的那份（助手执行时传回来，见 nb_code）
        if isinstance(shown, str) and shown != cell["source"]:
            raise RuntimeProblem("这一格在给用户看过以后又改过了，没有跑。要跑的话重新调用，让用户看到改过的代码再批准")
        kernel = kernels.get(nb_id)
        started = kernel.execute(cell_id, cell["source"])          # 跑的就是上面核对过的这一份
        if not kernel.wait(started["run"], AI_WAIT):
            return {"status": "running", "note": f"超过 {AI_WAIT:.0f} 秒还在跑，结果在笔记本页里看；要停就让用户点中断"}
        info = kernel.result(cell_id) or {}
        return {"status": info.get("status"), "execution_count": info.get("count"),
                "outputs": [_output_text(o) for o in info.get("outputs") or []]}

    def nb_code(args: dict) -> str:
        """给助手的批准卡片看的：要跑的那一格保存下来的源码（tx-agent 要的 code_for）。找不到就是空字符串。"""
        try:
            nb, _ = notebooks.read(str((args or {}).get("notebook", "")))
        except (NotFound, RuntimeProblem):
            return ""
        cell = next((c for c in nb["cells"] if c["id"] == str((args or {}).get("cell", ""))), None)
        return str(cell["source"]) if cell is not None and cell["cell_type"] == "code" else ""

    def pkg_list(args: dict) -> dict:
        state = packages.state()
        job = state["job"]
        return {"can_install": state["can"], "why_not": state["why"], "python": state["python"],
                "installed": [{k: d[k] for k in ("name", "version", "requested")} for d in state["installed"]],
                "bundled": [f"{d['name']}=={d['version']}" for d in state["bundled"]],
                "last_job": None if job is None else {k: job[k] for k in ("action", "packages", "state", "error")},
                "note": "装、卸只能由用户在「运行环境 → 装包」里点；软件自带的包不能换版本"}

    def mod_list(args: dict) -> dict:
        keys = ("id", "name", "version", "description", "enabled", "up", "error", "tools")
        return {"modules": [{k: m[k] for k in keys} for m in modules.public()],
                "note": "装、卸、启用、停用只能由用户在「运行环境 → 模块」里点；模块不是沙箱，只装用户信任的"}

    nb_prop = {"notebook": {"type": "string", "description": "笔记本的 id（runtime_notebooks 列出的）"}}
    return [
        {
            "name": "runtime_run_python",
            "title": "跑一段 Python",
            "description": (
                "在一个和服务分开的全新 Python 进程里跑一段代码，返回打印的内容、指定变量的值（默认取 result）、"
                "报错的行号和调用栈。进程跑完就扔掉，变量不留。最长等 120 秒。"
                "代码以用户的身份和权限运行，没有沙箱：能读写用户的文件、能联网，所以先说清要跑什么。"
                "用户没有在「运行环境 → 设置」里打开时返回「运行环境没有打开」，这时不要替用户打开。"),
            "effects": ["code", "write", "delete", "external"],
            "input_schema": {
                "type": "object",
                "properties": {
                    "code": {"type": "string", "description": "Python 源代码"},
                    "returns": {"type": "array", "items": {"type": "string"},
                                "description": "跑完要取回的变量名，默认 [\"result\"]"},
                    "timeout": {"type": "number", "minimum": 1, "maximum": AI_TIMEOUT,
                                "description": "最多跑多少秒，默认 30"},
                },
                "required": ["code"],
            },
            "handler": guard(run_python),
        },
        {
            "name": "runtime_notebooks",
            "title": "笔记本列表",
            "description": "列出用户的笔记本（id、名字、格数、最后修改时间）。运行环境没有打开时返回「运行环境没有打开」。",
            "effects": ["read"],
            "input_schema": {"type": "object", "properties": {}},
            "handler": guard(nb_list),
        },
        {
            "name": "runtime_notebook_read",
            "title": "读笔记本",
            "description": "读一个笔记本的每一格：源代码和保存下来的输出（只给文字，图和表给一句说明，每段最多 4000 字）。",
            "effects": ["read"],
            "input_schema": {"type": "object", "properties": nb_prop, "required": ["notebook"]},
            "handler": guard(nb_read),
        },
        {
            "name": "runtime_notebook_edit",
            "title": "改笔记本的一格",
            "description": (
                "改一格的源代码（给 cell），或者加一格新的（不给 cell；给 after 就加在那一格后面，否则加在最后）。"
                "只改文件，不运行。用户在页面上开着这个笔记本时，页面会提示别处改过了。"),
            "effects": ["write"],
            "input_schema": {"type": "object", "properties": {
                **nb_prop,
                "cell": {"type": "string", "description": "要改的那一格的 id；不给就是加一格"},
                "after": {"type": "string", "description": "新的一格加在哪一格后面"},
                "type": {"type": "string", "enum": ["code", "markdown"], "description": "新格子的类型，默认 code"},
                "source": {"type": "string", "description": "这一格的内容"},
            }, "required": ["notebook", "source"]},
            "handler": guard(nb_edit),
        },
        {
            "name": "runtime_notebook_run",
            "title": "跑笔记本的一格",
            "description": (
                "在这个笔记本的内核里跑一格（用保存下来的源代码；变量和页面上跑的共用），最多等 120 秒，返回输出的文字。"
                "代码以用户的身份和权限运行，没有沙箱。"),
            "effects": ["code", "write", "delete", "external"],
            "input_schema": {"type": "object", "properties": {
                **nb_prop, "cell": {"type": "string", "description": "要跑的那一格的 id"}},
                "required": ["notebook", "cell"]},
            "handler": guard(nb_run),
            # 参数里没有代码：批准卡片用它取出要跑的源码（docs/tx-agent-notes.md 第 6 节）。
            # 给用户看过以后这一格又被改了（页面上、别的对话、外部 AI）怎么办：执行时参数里带 `_shown_code`（看过的那份），
            # 对不上就不跑；没带的照跑的时候读到的跑。见 docs/tx-runtime-notes.md 9.4。
            "code_for": nb_code,
        },
        {
            "name": "runtime_packages",
            "title": "装了哪些 Python 包",
            "description": (
                "列出运行环境里能用的第三方包：软件自带的（名字==版本）和用户在「装包」里装的。写代码前用它看看有没有要用的包。"
                "这个工具只读：装包、卸包要联网、会跑别人的代码，只能由用户在页面上点，不要替用户装，可以告诉用户去哪里装、装什么。"),
            "effects": ["read"],
            "input_schema": {"type": "object", "properties": {}},
            "handler": guard(pkg_list),
        },
        {
            "name": "runtime_modules",
            "title": "从文件装的模块",
            "description": (
                "列出用户从文件装的模块：名字、版本、说明、开着没有、没起来的原因、给助手的工具名。"
                "这个工具只读：装、卸、启用、停用模块只能由用户在「运行环境 → 模块」里点。"),
            "effects": ["read"],
            "input_schema": {"type": "object", "properties": {}},
            "handler": guard(mod_list),
        },
    ]
