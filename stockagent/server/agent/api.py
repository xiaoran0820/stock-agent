"""助手模块的路由（/api/agent/…）和启动：建 AgentService，把 AgentHooks 挂到直连大脑上。

模块怎么写见 server/registry.py 开头。features 报 "agent"：页面据此显示权限档、计划模式、撤销这些入口
（iPhone 版的 Swift 后端没有这个模块，自然不显示）。"""

from __future__ import annotations

from fastapi import HTTPException, Query
from pydantic import BaseModel, Field

from ...brain.direct import DirectBrain
from ..app import dump
from . import policy
from .approvals import ApprovalError
from .changes import ChangeError
from .convs import THINKING, ConvError
from .hooks import AgentHooks
from .service import CODE_NOTE, PLAN_GO, AgentService

try:                                                # 外部 AI（MCP）的批准钩子装在工具目录上（后端会话的模块）
    from ..agent_api import mcp as api_mcp
except Exception:                                   # noqa: BLE001
    api_mcp = None


class ConvPatch(BaseModel):
    permission: str | None = Field(default=None, max_length=20)
    plan_mode: bool | None = None
    model: str | None = Field(default=None, max_length=120)
    thinking: str | None = Field(default=None, max_length=20)


class DecisionBody(BaseModel):
    decision: str = Field(max_length=30)
    reason: str = Field(default="", max_length=500)


class EditBody(BaseModel):
    message_id: int
    text: str = Field(max_length=8000)
    undo_changes: bool = True


class ForkBody(BaseModel):
    message_id: int


class PlanBody(BaseModel):
    accept: bool
    instruction: str = Field(default="", max_length=8000)


class DefaultsBody(BaseModel):
    permission: str = Field(max_length=20)


def _fail(exc: Exception) -> HTTPException:
    return HTTPException(getattr(exc, "status", 400), str(exc))


def register(deps) -> dict:
    service = AgentService(deps.settings, deps.store, deps.chat, deps.profiles, deps.registry)
    deps.app.state.agent = service
    direct = getattr(deps.brain, "direct", None)
    if isinstance(direct, DirectBrain):
        direct.hooks = AgentHooks(service)
    deps.chat.on_delete.append(service.forget)
    approver = service.external_approval
    if api_mcp is not None:
        api_mcp.set_approver(approver)
    app = deps.app

    def close() -> None:
        if api_mcp is not None and api_mcp.current_approver() is approver:
            api_mcp.set_approver(None)
        service.close()

    @app.get("/api/agent/meta")
    def agent_meta():
        return {"levels": [{"id": k, **policy.LEVEL_INFO[k]} for k in policy.LEVELS],
                "default_permission": service.convs.defaults()["permission"],
                "effects": policy.EFFECT_INFO, "thinking": [t for t in THINKING if t], "plan_go": PLAN_GO,
                "code_note": CODE_NOTE}

    @app.put("/api/agent/defaults")
    def agent_defaults(body: DefaultsBody):
        try:
            service.convs.set_default_permission(body.permission)
        except ConvError as exc:
            raise HTTPException(400, str(exc)) from None
        return {"default_permission": body.permission}

    @app.get("/api/agent/tools")
    def agent_tools():
        return {"tools": [e.public() for e in service.catalog.entries()]}

    @app.get("/api/agent/conversations/{cid}")
    def agent_conversation(cid: str):
        return service.view(cid[:40])

    @app.patch("/api/agent/conversations/{cid}")
    def agent_conversation_update(cid: str, body: ConvPatch):
        # 模型、思考强度给 null = 改回默认；权限档、计划模式给 null = 不改
        changes = {k: ("" if v is None else v) for k, v in dump(body, exclude_unset=True).items()
                   if v is not None or k in ("model", "thinking")}
        try:
            return service.update(cid[:40], changes)
        except ConvError as exc:
            raise HTTPException(400, str(exc)) from None

    @app.delete("/api/agent/conversations/{cid}/allowances/{aid}")
    def agent_allowance_revoke(cid: str, aid: str):
        if not service.approvals.revoke(cid[:40], aid[:40]):
            raise HTTPException(404, "没有这条放行记录")
        return service.view(cid[:40])

    @app.get("/api/agent/approvals")
    def agent_approvals(conversation_id: str | None = Query(None, max_length=40)):
        """在等用户点的批准。不给 conversation_id 时是全部（外部 AI 的请求 conversation_id 是 "external"）。"""
        return {"waiting": service.approvals.waiting(conversation_id)}

    @app.post("/api/agent/approvals/{aid}")
    def agent_approval_decide(aid: str, body: DecisionBody):
        try:
            return service.approvals.decide(aid[:40], body.decision, body.reason)
        except ApprovalError as exc:
            raise _fail(exc) from None

    @app.post("/api/agent/conversations/{cid}/turns/{turn_id}/undo")
    def agent_undo(cid: str, turn_id: str):
        try:
            return service.undo(cid[:40], turn_id[:40])
        except ChangeError as exc:
            raise _fail(exc) from None

    @app.post("/api/agent/conversations/{cid}/turns/{turn_id}/redo")
    def agent_redo(cid: str, turn_id: str):
        try:
            return service.redo(cid[:40], turn_id[:40])
        except ChangeError as exc:
            raise _fail(exc) from None

    @app.post("/api/agent/conversations/{cid}/edit")
    def agent_edit(cid: str, body: EditBody):
        return service.edit(cid[:40], body.message_id, body.text, body.undo_changes)

    @app.post("/api/agent/conversations/{cid}/fork")
    def agent_fork(cid: str, body: ForkBody):
        return service.fork(cid[:40], body.message_id)

    @app.post("/api/agent/conversations/{cid}/plan")
    def agent_plan(cid: str, body: PlanBody):
        return service.plan_decision(cid[:40], body.accept, body.instruction)

    return {"features": ["agent"], "close": close}
