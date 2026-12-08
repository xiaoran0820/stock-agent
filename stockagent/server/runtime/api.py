"""运行环境的路由：/api/runtime/…（挂法见 server/registry.py 开头，接口表见 docs/tx-runtime-notes.md 第 8 节）。

门槛：除了 /status 和 /modules 的列表，都要过 `service.check(request)`（开关、只认本机、Origin、口令，见 gate.py）。
别的模块用 `app.state.runtime`（RuntimeService）。
"""

from __future__ import annotations

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ..app import opt_list_field
from .gate import REMOTE_SETTING, TOKEN_HEADER, Denied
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


async def _denied(request: Request, exc: Denied):
    return JSONResponse({"error": str(exc.detail), "code": exc.code}, status_code=403)


async def _problem(request: Request, exc: RuntimeProblem):
    return JSONResponse({"error": str(exc)}, status_code=409)


def register(deps):
    service = RuntimeService(deps.settings.data_dir, spare=bool(deps.live))
    app = deps.app
    app.state.runtime = service
    app.add_exception_handler(Denied, _denied)
    app.add_exception_handler(RuntimeProblem, _problem)

    @app.get("/api/runtime/status")
    def status(request: Request):
        return service.status(request)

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
        return service.status(request)

    @app.post("/api/runtime/run")
    def run(request: Request, body: RunBody):
        service.check(request)
        returns = ["result"] if body.returns is None else body.returns
        result = service.run(body.code, body.inputs, returns=returns, timeout=body.timeout, label="页面")
        return result.public()

    return {"features": ["runtime"], "tools": _tools(service), "close": service.close}


# ---------------------------------------------------------------- 工具 ----
def _clip(text: str, limit: int = AI_TEXT_LIMIT) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n…（后面还有 {len(text) - limit:,} 个字没有给出）"


def _tools(service: RuntimeService) -> list[dict]:
    def run_python(args: dict) -> dict:
        why = service.why_not()
        if why:
            return {"error": why}
        timeout = min(float(args.get("timeout") or 30), AI_TIMEOUT)
        returns = args.get("returns") or ["result"]
        try:
            result = service.run(str(args.get("code", "")), None, returns=returns, timeout=timeout, label="助手")
        except RuntimeProblem as exc:
            return {"error": str(exc)}
        out = result.public()
        out["stdout"], out["stderr"] = _clip(out["stdout"]), _clip(out["stderr"])
        if out.get("error"):
            out["error"] = {k: out["error"].get(k) for k in ("ename", "evalue", "line")} | {
                "text": _clip(out["error"].get("text") or "")}
        return out

    return [
        {
            "name": "runtime_run_python",
            "title": "跑一段 Python",
            "description": (
                "在一个和服务分开的全新 Python 进程里跑一段代码，返回打印的内容、指定变量的值（默认取 result）、"
                "报错的行号和调用栈。进程跑完就扔掉，变量不留。最长等 120 秒。"
                "代码以用户的身份和权限运行，没有沙箱：能读写用户的文件、能联网，所以先说清要跑什么。"
                "用户没有在「设置 → 运行环境」里打开时返回"
                "「运行环境没有打开」，这时不要替用户打开。"),
            "effects": ["write", "delete", "external"],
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
            "handler": run_python,
        },
    ]
