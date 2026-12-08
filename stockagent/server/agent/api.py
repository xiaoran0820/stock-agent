"""助手模块的路由（/api/agent/…）和启动：建 AgentService，把 AgentHooks 挂到直连大脑上。

模块怎么写见 server/registry.py 开头。features 报 "agent"：页面据此显示权限档、计划模式、撤销这些入口
（iPhone 版的 Swift 后端没有这个模块，自然不显示）。"""

from __future__ import annotations

from fastapi import HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from ...brain import oneshot
from ...brain.direct import DirectBrain
from .. import auth
from ..app import dump, opt_list_field
from . import inputs as inputs_mod
from . import policy
from .approvals import ApprovalError
from .changes import ChangeError
from .convs import THINKING, ConvError
from .hooks import AgentHooks
from .notify import NotifyError
from .service import CODE_NOTE, PLAN_GO, AgentService
from .usage import CURRENCIES, UsageError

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


class UsageSettingsBody(BaseModel):
    currency: str | None = Field(default=None, max_length=8)
    cap: float | None = None
    clear_cap: bool = False


class PriceBody(BaseModel):
    provider: str = Field(max_length=120)
    model: str = Field(max_length=120)
    input: float
    output: float


class UploadBody(BaseModel):
    name: str = Field(default="", max_length=200)
    data: str = Field(max_length=(max(inputs_mod.MAX_TEXT_BYTES, inputs_mod.MAX_IMAGE_BYTES) * 4) // 3 + 8)


class RefBody(BaseModel):
    kind: str = Field(max_length=20)
    id: str = Field(max_length=40)
    label: str = Field(default="", max_length=80)


class ChannelBody(BaseModel):
    kind: str = Field(default="", max_length=20)
    name: str | None = Field(default=None, max_length=80)
    enabled: bool | None = None
    values: dict | None = None          # 各项的值：没给 / null = 不改，"" = 清空（只收字符串和数字）


class SendBody(BaseModel):
    text: str = Field(default="", max_length=8000)
    attachments: list[str] | None = opt_list_field(20)
    refs: list[RefBody] | None = opt_list_field(20)


def _fail(exc: Exception) -> HTTPException:
    return HTTPException(getattr(exc, "status", 400), str(exc))


REMOTE_APPROVE = ("跑代码的批准只能在这台电脑上点，别的设备上只能拒绝。要让别的设备也能批准，"
                  "请在这台电脑上打开「运行环境 → 设置 → 允许别的设备使用」。")


def origin_of(request: Request) -> str:
    """发起这一轮的请求是不是这台电脑上的（和运行环境的"只认本机"同一个判断：回环地址，Host 是本机地址）。"""
    return "local" if auth._is_loopback(request) and auth._local_address(request) else "remote"


def register(deps) -> dict:
    service = AgentService(deps.settings, deps.store, deps.chat, deps.profiles, deps.registry)
    deps.app.state.agent = service
    direct = getattr(deps.brain, "direct", None)
    if isinstance(direct, DirectBrain):
        direct.hooks = AgentHooks(service)
        # 设置页里接了接口时这一轮走直连大脑（brain.SwitchBrain），图片由上面的 hooks 带上；否则不收图
        service.allow_images = lambda: deps.profiles.get() is not None
    deps.chat.on_delete.append(service.forget)

    def remote_code_ok() -> bool:                          # 运行环境的"允许别的设备使用"（别的模块用 app.state.runtime）
        gate = getattr(getattr(deps.app.state, "runtime", None), "gate", None)
        return getattr(gate, "allow_remote", False) is True

    service.remote_code_ok = remote_code_ok
    approver = service.external_approval
    if api_mcp is not None:
        api_mcp.set_approver(approver)
    app = deps.app

    def oneshot_guard(info: dict) -> None:                 # 别的模块的一次性补全也受每月上限管、也记账
        reason = service.usage.check(str(info.get("provider") or ""), str(info.get("model") or ""))
        if reason:
            raise oneshot.LimitReached(reason)

    def oneshot_record(info: dict) -> None:
        service.usage.record(str(info.get("provider") or ""), str(info.get("model") or ""), info.get("input_tokens", 0),
                             info.get("output_tokens", 0), purpose=str(info.get("purpose") or "一次性补全"))

    unwatch = oneshot.watch(oneshot_guard, oneshot_record)

    def close() -> None:
        unwatch()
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
    def agent_approval_decide(aid: str, body: DecisionBody, request: Request):
        row = service.approvals.get(aid[:40])
        if (row is not None and "code" in row["risks"] and body.decision != "deny" and origin_of(request) != "local"
                and not service.remote_code_allowed()):
            raise HTTPException(403, REMOTE_APPROVE)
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
    def agent_edit(cid: str, body: EditBody, request: Request):
        return service.edit(cid[:40], body.message_id, body.text, body.undo_changes, origin_of(request))

    @app.post("/api/agent/conversations/{cid}/fork")
    def agent_fork(cid: str, body: ForkBody):
        return service.fork(cid[:40], body.message_id)

    @app.post("/api/agent/conversations/{cid}/plan")
    def agent_plan(cid: str, body: PlanBody, request: Request):
        return service.plan_decision(cid[:40], body.accept, body.instruction, origin_of(request))

    # ---------------------------------------------------------- 第 4 项：发消息 ----
    @app.post("/api/agent/conversations/{cid}/send")
    def agent_send(cid: str, body: SendBody, request: Request):
        """页面发消息：/ 命令就地执行（不开始一轮）；否则带上附件和引用开始一轮。"""
        cid = cid[:40]
        refs = [dump(r) for r in (body.refs or [])]
        try:
            return inputs_mod.send(service, cid, body.text, body.attachments or [], refs, service.allow_images,
                                   origin_of(request))
        except ConvError as exc:
            raise HTTPException(400, str(exc)) from None
        except ChangeError as exc:
            raise _fail(exc) from None

    @app.get("/api/agent/commands")
    def agent_commands():
        return {"commands": inputs_mod.HELP}

    @app.post("/api/agent/conversations/{cid}/attachments")
    def agent_attachment_upload(cid: str, body: UploadBody):
        service._conversation(cid[:40])
        return service.inputs.upload(cid[:40], body.name, body.data)

    @app.delete("/api/agent/conversations/{cid}/attachments/{aid}")
    def agent_attachment_discard(cid: str, aid: str):
        if not service.inputs.discard(cid[:40], aid[:40]):
            raise HTTPException(404, "没有这个还没发出去的附件")
        return {"ok": True}

    @app.get("/api/agent/attachments/{aid}")
    def agent_attachment(aid: str):
        item = service.inputs.get(aid[:40])
        if item is None:
            raise HTTPException(404, "附件已经不在了")
        return item

    @app.get("/api/agent/attachments/{aid}/raw")
    def agent_attachment_raw(aid: str):
        got = service.inputs.raw(aid[:40])
        if got is None:
            raise HTTPException(404, "没有这张图")
        data, mime = got
        return Response(content=data, media_type=mime,          # 只会是四种按文件头认过的图片类型
                        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=86400"})

    # ---------------------------------------------------------- 第 5 项：用量 ----
    def titled(cid: str) -> str:
        conv = deps.store.get_conversation(cid)
        return conv["title"] if conv else ""

    @app.get("/api/agent/usage")
    def agent_usage(month: str | None = Query(None, max_length=7)):
        if month is not None and not (len(month) == 7 and month[4] == "-" and month.replace("-", "").isdigit()):
            raise HTTPException(400, "月份写成 2026-12 这样")
        return {**service.usage.summary(month, titled), "currencies": CURRENCIES}

    @app.put("/api/agent/usage/settings")
    def agent_usage_settings(body: UsageSettingsBody):
        try:
            return service.usage.set_settings(body.currency, body.cap, clear_cap=body.clear_cap)
        except UsageError as exc:
            raise HTTPException(400, str(exc)) from None

    @app.get("/api/agent/usage/prices")
    def agent_usage_prices():
        return {"prices": service.usage.prices(), **service.usage.settings()}

    @app.put("/api/agent/usage/prices")
    def agent_usage_price_set(body: PriceBody):
        try:
            return service.usage.set_price(body.provider, body.model, body.input, body.output)
        except UsageError as exc:
            raise HTTPException(400, str(exc)) from None

    @app.delete("/api/agent/usage/prices")
    def agent_usage_price_delete(provider: str = Query(max_length=120), model: str = Query(max_length=120)):
        if not service.usage.delete_price(provider, model):
            raise HTTPException(404, "没有这个价格")
        return {"ok": True}

    # ---------------------------------------------------------- 第 9 项：通知渠道 ----
    def _values(body: ChannelBody) -> dict:
        values = body.values or {}
        if len(values) > 10 or any(len(str(k)) > 40 or len(str(v or "")) > 600 for k, v in values.items()):
            raise HTTPException(400, "填的内容太长")
        if any(v is not None and not isinstance(v, (str, int)) or isinstance(v, bool) for v in values.values()):
            raise HTTPException(400, "每一项都填文字")
        return {str(k): (None if v is None else str(v)) for k, v in values.items()}

    @app.get("/api/agent/notify/kinds")
    def agent_notify_kinds():
        return {"kinds": service.notify.kinds()}

    @app.get("/api/agent/notify/channels")
    def agent_notify_channels():
        return {"channels": service.notify.channels()}

    @app.post("/api/agent/notify/channels")
    def agent_notify_create(body: ChannelBody):
        try:
            return service.notify.create(body.kind, body.name, _values(body))
        except NotifyError as exc:
            raise HTTPException(400, str(exc)) from None

    @app.put("/api/agent/notify/channels/{cid}")
    def agent_notify_update(cid: str, body: ChannelBody):
        try:
            return service.notify.update(cid[:40], name=body.name, enabled=body.enabled, values=_values(body))
        except NotifyError as exc:
            raise HTTPException(404 if "没有这个" in str(exc) else 400, str(exc)) from None

    @app.delete("/api/agent/notify/channels/{cid}")
    def agent_notify_delete(cid: str):
        if not service.notify.delete(cid[:40]):
            raise HTTPException(404, "没有这个通知渠道")
        return {"ok": True}

    @app.post("/api/agent/notify/channels/{cid}/test")
    def agent_notify_test(cid: str):
        """发一条测试通知（在线程池里跑：最多等连接 5 秒、读 10 秒）。发没发成都回 200，看 ok 和 detail。"""
        try:
            return service.notify.test(cid[:40])
        except NotifyError as exc:
            raise HTTPException(404 if "没有这个" in str(exc) else 400, str(exc)) from None

    @app.get("/api/agent/notify/log")
    def agent_notify_log(limit: int = Query(100, ge=1, le=500), channel_id: str | None = Query(None, max_length=40)):
        return {"log": service.notify.log(limit, channel_id)}

    @app.get("/api/agent/refs")
    def agent_refs(q: str = Query("", max_length=40), limit: int = Query(12, ge=1, le=30)):
        """@ 的候选里本机的记录（回测类、选股）；股票的候选走 /api/search。"""
        return {"items": service.inputs.search_refs(q, limit)}

    return {"features": ["agent"], "close": close}
