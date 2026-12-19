"""助手模块的路由（/api/agent/…）和启动：建 AgentService，把 AgentHooks 挂到直连大脑上。

模块怎么写见 server/registry.py 开头。features 报 "agent"：页面据此显示权限档、计划模式、撤销这些入口
（iPhone 版的 Swift 后端没有这个模块，自然不显示）。"""

from __future__ import annotations

import base64
import binascii
import json

from fastapi import HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from ...brain import oneshot
from ...chat import ChatError
from ...brain.direct import DirectBrain
from .. import auth
from ..app import dump, opt_list_field
from . import inputs as inputs_mod
from . import policy
from .approvals import ApprovalError
from .bots import TICK_SECONDS, BotError, Bots
from .changes import ChangeError
from .convs import THINKING, ConvError
from .hooks import AgentHooks
from .inputs import MAX_TEXT_BYTES, decode_text
from .knowledge import MAX_DOC_CHARS, KnowledgeError
from .memory import MAX_MEMORIES, MAX_TEXT, MemoryError_
from .notify import RUN_STATES, SUB_KINDS, NotifyError
from .persona import SKILL_PRESETS, PersonaError
from .search import MAX_QUERY, SearchError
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


class PersonaBody(BaseModel):
    call: str | None = Field(default=None, max_length=40)
    style: str | None = Field(default=None, max_length=20)
    instructions: str | None = Field(default=None, max_length=4000)
    memory: bool | None = None                                  # 记忆的开关


class MemoryBody(BaseModel):
    text: str | None = Field(default=None, max_length=1000)
    pinned: bool | None = None
    bot_id: str | None = Field(default=None, max_length=40)     # 新建时：记在哪个 Bot 名下（空 = 共用的）


class CollectionBody(BaseModel):
    name: str | None = Field(default=None, max_length=80)
    note: str | None = Field(default=None, max_length=400)
    writable: bool | None = None
    enabled: bool | None = None


class DocBody(BaseModel):
    collection_id: str | None = Field(default=None, max_length=80)
    title: str | None = Field(default=None, max_length=200)
    text: str | None = Field(default=None, max_length=MAX_DOC_CHARS + 1000)
    name: str | None = Field(default=None, max_length=200)                      # 上传的文件名
    data: str | None = Field(default=None, max_length=(MAX_TEXT_BYTES * 4) // 3 + 8)   # 上传的文件（base64）


class SkillBody(BaseModel):
    name: str | None = Field(default=None, max_length=80)
    description: str | None = Field(default=None, max_length=400)
    body: str | None = Field(default=None, max_length=16_000)
    markdown: str | None = Field(default=None, max_length=20_000)               # 粘贴的 SKILL.md
    enabled: bool | None = None


class SubBody(BaseModel):
    channel_id: str = Field(default="", max_length=80)          # 渠道的编号或名字（新建时要）
    kind: str = Field(default="", max_length=20)                # alert / bot / task（新建时要）
    filters: dict | None = None                                 # alert：symbol；bot / task：owner_id、states
    enabled: bool | None = None


class BotBody(BaseModel):
    name: str | None = Field(default=None, max_length=80)
    duty: str | None = Field(default=None, max_length=8000)
    budget: float | None = None                     # 改的时候给 null = 去掉预算
    permission: str | None = Field(default=None, max_length=20)
    model: str | None = Field(default=None, max_length=120)     # 改的时候给 null 或 "" = 用接入时填的默认模型
    enabled: bool | None = None
    triggers: list[dict] | None = opt_list_field(10)
    schedules: list[dict] | None = opt_list_field(8)


class GroupBody(BaseModel):
    name: str | None = Field(default=None, max_length=80)
    members: list[dict] | None = opt_list_field(8)
    enabled: bool | None = None
    schedules: list[dict] | None = opt_list_field(8)


class TaskBody(BaseModel):
    name: str | None = Field(default=None, max_length=80)
    tool: str | None = Field(default=None, max_length=80)
    args: dict | None = None
    channel_id: str | None = Field(default=None, max_length=80)
    enabled: bool | None = None
    schedules: list[dict] | None = opt_list_field(8)


class RunBody(BaseModel):
    note: str = Field(default="", max_length=1000)


class SearchBody(BaseModel):
    provider: str | None = Field(default=None, max_length=20)
    base_url: str | None = Field(default=None, max_length=300)
    api_key: str | None = Field(default=None, max_length=200)   # 没给 / "" = 用原来的（换了服务或地址要重填）
    max_results: int | None = None
    enabled: bool | None = None


class SearchTestBody(BaseModel):
    query: str = Field(default="", max_length=MAX_QUERY)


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
    bots = Bots(service, deps.ctx, connected=lambda: deps.profiles.get() is not None)
    service.bots = bots
    deps.scheduler.every(TICK_SECONDS, bots.tick, name="agent.bots")
    for topic in ("chart.alert_fired",):
        deps.events.subscribe(topic, lambda payload, topic=topic: bots.on_event(topic, payload))
    bots.listeners.append(lambda run: deps.events.publish("agent.run_finished", run))
    for topic in sorted({v["topic"] for v in SUB_KINDS.values()}):          # 通知渠道的订阅
        deps.events.subscribe(topic, lambda payload, topic=topic: service.notify.on_event(topic, payload))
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
        bots.close()
        unwatch()
        if api_mcp is not None and api_mcp.current_approver() is approver:
            api_mcp.set_approver(None)
        service.close()

    @app.get("/api/agent/meta")
    def agent_meta():
        return {"levels": [{"id": k, **policy.LEVEL_INFO[k]} for k in policy.LEVELS],
                "default_permission": service.convs.defaults()["permission"],
                "effects": policy.EFFECT_INFO, "risks": policy.RISK_INFO,    # risks 多一项：装上的模块的工具
                "thinking": [t for t in THINKING if t], "plan_go": PLAN_GO, "code_note": CODE_NOTE}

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
        return {"commands": inputs_mod.command_list(service)}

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

    def _sub_filters(kind: str, filters: dict | None) -> dict | None:
        """订阅里指名的 Bot、群组、定时任务要在。"""
        if filters is not None and len(json.dumps(filters, ensure_ascii=False)) > 1000:
            raise HTTPException(400, "过滤条件太长")
        oid = str((filters or {}).get("owner_id") or "").strip()[:41]
        if oid and kind in ("bot", "task"):
            found = ([bots.db.one("SELECT id FROM bots WHERE id=?", (oid,)),
                      bots.db.one("SELECT id FROM bot_groups WHERE id=?", (oid,))] if kind == "bot"
                     else [bots.db.one("SELECT id FROM agent_tasks WHERE id=?", (oid,))])
            if not any(found):
                raise HTTPException(400, "没有这个 Bot 或群组" if kind == "bot" else "没有这个定时任务")
        return filters

    def _notify_call(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except NotifyError as exc:
            raise HTTPException(404 if "没有这个" in str(exc) or "没有叫" in str(exc) else 400, str(exc)) from None

    @app.get("/api/agent/notify/subscriptions")
    def agent_notify_subs(channel_id: str | None = Query(None, max_length=40)):
        return {"subscriptions": service.notify.subscriptions(channel_id), "kinds": service.notify.sub_kinds(),
                "states": [{"state": k, "label": v} for k, v in RUN_STATES.items()]}

    @app.post("/api/agent/notify/subscriptions")
    def agent_notify_subscribe(body: SubBody):
        return _notify_call(service.notify.subscribe, body.channel_id, body.kind, _sub_filters(body.kind, body.filters),
                            enabled=body.enabled is not False)

    @app.patch("/api/agent/notify/subscriptions/{sid}")
    def agent_notify_sub_update(sid: str, body: SubBody):
        row = service.notify.db.one("SELECT kind FROM notify_subs WHERE id=?", (sid[:40],))
        if row is None:
            raise HTTPException(404, "没有这个订阅")
        return _notify_call(service.notify.update_subscription, sid[:40],
                            filters=_sub_filters(row["kind"], body.filters), enabled=body.enabled)

    @app.delete("/api/agent/notify/subscriptions/{sid}")
    def agent_notify_unsubscribe(sid: str):
        if not service.notify.unsubscribe(sid[:40]):
            raise HTTPException(404, "没有这个订阅")
        return {"ok": True}

    # ---------------------------------------------------------- 第 6 项：Bot、群组、定时任务 ----
    def _bot_call(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except BotError as exc:
            raise HTTPException(exc.status, str(exc)) from None

    def _given(body: BaseModel) -> dict:
        return dump(body, exclude_unset=True)

    @app.get("/api/agent/bots/meta")
    def agent_bots_meta():
        return bots.meta()

    @app.get("/api/agent/bots")
    def agent_bots():
        return {"bots": bots.bots()}

    @app.post("/api/agent/bots")
    def agent_bot_create(body: BotBody):
        given = _given(body)
        return _bot_call(bots.create_bot, given.get("name"), given.get("duty"), budget=given.get("budget"),
                         permission=given.get("permission"), model=given.get("model"), triggers=given.get("triggers"),
                         schedules=given.get("schedules"), enabled=given.get("enabled") is not False)

    @app.get("/api/agent/bots/{bid}")
    def agent_bot(bid: str):
        return _bot_call(bots.bot, bid[:40])

    @app.patch("/api/agent/bots/{bid}")
    def agent_bot_update(bid: str, body: BotBody):
        given = _given(body)
        if "model" in given and given["model"] is None:
            given["model"] = ""                                   # null = 改回默认模型
        return _bot_call(bots.update_bot, bid[:40], **given)

    @app.delete("/api/agent/bots/{bid}")
    def agent_bot_delete(bid: str):
        if not bots.delete_bot(bid[:40]):
            raise HTTPException(404, "没有这个 Bot")
        return {"ok": True}

    @app.post("/api/agent/bots/{bid}/run")
    def agent_bot_run(bid: str, body: RunBody, request: Request):
        """现在运行一次（可以附一句这次要交代的话）。没运行时 run_id 是 null，原因在 run 里。"""
        rid = _bot_call(bots.wake, bid[:40], "手动运行", "", note=body.note, origin=origin_of(request))
        return {"run_id": rid, "run": bots.run(rid) if rid else bots.runs(1, "bot", bid[:40])[0]}

    @app.get("/api/agent/bot-groups")
    def agent_groups():
        return {"groups": bots.groups()}

    @app.post("/api/agent/bot-groups")
    def agent_group_create(body: GroupBody):
        given = _given(body)
        return _bot_call(bots.create_group, given.get("name"), given.get("members"), given.get("schedules"),
                         enabled=given.get("enabled") is not False)

    @app.patch("/api/agent/bot-groups/{gid}")
    def agent_group_update(gid: str, body: GroupBody):
        return _bot_call(bots.update_group, gid[:40], **_given(body))

    @app.delete("/api/agent/bot-groups/{gid}")
    def agent_group_delete(gid: str):
        if not bots.delete_group(gid[:40]):
            raise HTTPException(404, "没有这个群组")
        return {"ok": True}

    @app.post("/api/agent/bot-groups/{gid}/run")
    def agent_group_run(gid: str):
        """在后台依次叫醒各位，马上返回；进度看 /api/agent/bot-runs。"""
        rid = _bot_call(bots.run_group, gid[:40], "手动运行")
        return {"run_id": rid, "run": bots.run(rid)}

    @app.get("/api/agent/tasks")
    def agent_tasks():
        return {"tasks": bots.tasks()}

    @app.post("/api/agent/tasks")
    def agent_task_create(body: TaskBody):
        given = _given(body)
        return _bot_call(bots.create_task, given.get("name"), given.get("tool"), given.get("args"),
                         given.get("channel_id"), given.get("schedules"), enabled=given.get("enabled") is not False)

    @app.patch("/api/agent/tasks/{tid}")
    def agent_task_update(tid: str, body: TaskBody):
        return _bot_call(bots.update_task, tid[:40], **_given(body))

    @app.delete("/api/agent/tasks/{tid}")
    def agent_task_delete(tid: str):
        if not bots.delete_task(tid[:40]):
            raise HTTPException(404, "没有这个定时任务")
        return {"ok": True}

    @app.post("/api/agent/tasks/{tid}/run")
    def agent_task_run(tid: str):
        """现在跑一次：调工具、发通知，跑完才返回（在线程池里，最多等发通知的 15 秒加上工具本身的时间）。"""
        return {"run": _bot_call(bots.run_task, tid[:40], "手动运行")}

    @app.get("/api/agent/bot-runs")
    def agent_bot_runs(limit: int = Query(100, ge=1, le=500), owner_kind: str | None = Query(None, max_length=10),
                       owner_id: str | None = Query(None, max_length=40)):
        return {"runs": bots.runs(limit, owner_kind, owner_id)}

    # ---------------------------------------------------------- 第 7 项：个性化、记忆、知识库、技能 ----
    def _own(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (MemoryError_, KnowledgeError, PersonaError) as exc:
            raise HTTPException(exc.status, str(exc)) from None

    def _persona_view() -> dict:
        return {**service.persona.get(), "memory": service.memory.enabled()}

    @app.get("/api/agent/persona")
    def agent_persona():
        return _persona_view()

    @app.put("/api/agent/persona")
    def agent_persona_update(body: PersonaBody):
        _own(service.persona.update, call=body.call, style=body.style, instructions=body.instructions)
        if body.memory is not None:
            service.memory.set_enabled(body.memory)
        return _persona_view()

    @app.get("/api/agent/memories")
    def agent_memories(q: str = Query("", max_length=200), bot_id: str | None = Query(None, max_length=40)):
        return {"memories": service.memory.list(q, bot_id, MAX_MEMORIES), "enabled": service.memory.enabled(),
                "limits": {"count": MAX_MEMORIES, "chars": MAX_TEXT}}

    @app.post("/api/agent/memories")
    def agent_memory_add(body: MemoryBody):
        bot_id = (body.bot_id or "").strip()
        if bot_id and bots.db.one("SELECT id FROM bots WHERE id=?", (bot_id,)) is None:
            raise HTTPException(400, "没有这个 Bot")
        return _own(service.memory.add, body.text, pinned=body.pinned is not False, bot_id=bot_id, source="user")

    @app.patch("/api/agent/memories/{mid}")
    def agent_memory_update(mid: str, body: MemoryBody):
        return _own(service.memory.update, mid[:40], text=body.text, pinned=body.pinned)

    @app.delete("/api/agent/memories/{mid}")
    def agent_memory_delete(mid: str):
        if not service.memory.delete(mid[:40]):
            raise HTTPException(404, "没有这条记忆")
        return {"ok": True}

    @app.get("/api/agent/knowledge")
    def agent_knowledge():
        return {"collections": service.knowledge.collections(),
                "limits": {"doc_chars": MAX_DOC_CHARS, "file_bytes": MAX_TEXT_BYTES}}

    @app.post("/api/agent/knowledge/collections")
    def agent_kb_collection_add(body: CollectionBody):
        return _own(service.knowledge.create_collection, body.name, body.note or "", writable=bool(body.writable),
                    enabled=body.enabled is not False)

    @app.patch("/api/agent/knowledge/collections/{cid}")
    def agent_kb_collection_update(cid: str, body: CollectionBody):
        return _own(service.knowledge.update_collection, cid[:40], name=body.name, note=body.note,
                    writable=body.writable, enabled=body.enabled)

    @app.delete("/api/agent/knowledge/collections/{cid}")
    def agent_kb_collection_delete(cid: str):
        return {"ok": True, "deleted_docs": _own(service.knowledge.delete_collection, cid[:40])}

    @app.get("/api/agent/knowledge/docs")
    def agent_kb_docs(collection_id: str | None = Query(None, max_length=40)):
        return {"docs": _own(service.knowledge.docs, collection_id)}

    @app.post("/api/agent/knowledge/docs")
    def agent_kb_doc_add(body: DocBody):
        """粘贴的（title + text）或上传的文本文件（name + data，base64；标题默认是文件名）。"""
        text, source, title = body.text, "paste", body.title
        if body.data:
            try:
                raw = base64.b64decode(body.data, validate=True)
            except (binascii.Error, ValueError):
                raise HTTPException(400, "文件的内容不是合法的 base64") from None
            if len(raw) > MAX_TEXT_BYTES:
                raise HTTPException(400, f"文件太大（上限 {MAX_TEXT_BYTES // 1_000_000} MB）")
            try:
                text = decode_text(raw)
            except (ValueError, ChatError) as exc:                  # InputError 是 ChatError
                raise HTTPException(400, f"{exc}。只收文本文件（.txt、.md、.csv……）：PDF、Word 请先转成文字") from None
            source = "file"
            title = title or (body.name or "").rsplit("/", 1)[-1]
        return _own(service.knowledge.add_doc, body.collection_id or None, title, text, source=source)

    @app.get("/api/agent/knowledge/docs/{did}")
    def agent_kb_doc(did: str):
        return _own(service.knowledge.doc, did[:40])

    @app.patch("/api/agent/knowledge/docs/{did}")
    def agent_kb_doc_update(did: str, body: DocBody):
        return _own(service.knowledge.update_doc, did[:40], title=body.title, text=body.text,
                    collection=body.collection_id)

    @app.delete("/api/agent/knowledge/docs/{did}")
    def agent_kb_doc_delete(did: str):
        if not service.knowledge.delete_doc(did[:40]):
            raise HTTPException(404, "没有这份文档")
        return {"ok": True}

    @app.get("/api/agent/knowledge/search")
    def agent_kb_search(q: str = Query("", max_length=200), collection_id: str | None = Query(None, max_length=40),
                        limit: int = Query(20, ge=1, le=20)):
        """页面上的搜索：关着的文件夹也查（助手查不到它们）。"""
        return {"results": _own(service.knowledge.search, q, collection_id, limit, only_enabled=False)}

    @app.get("/api/agent/skills")
    def agent_skills():
        return {"skills": service.skills.list(), "builtin": service.skills.builtins(), "presets": SKILL_PRESETS}

    @app.post("/api/agent/skills")
    def agent_skill_add(body: SkillBody):
        return _own(service.skills.create, body.name, body.description, body.body, markdown=body.markdown,
                    enabled=body.enabled is not False)

    @app.patch("/api/agent/skills/{sid}")
    def agent_skill_update(sid: str, body: SkillBody):
        return _own(service.skills.update, sid[:40], name=body.name, description=body.description, body=body.body,
                    enabled=body.enabled)

    @app.delete("/api/agent/skills/{sid}")
    def agent_skill_delete(sid: str):
        if not _own(service.skills.delete, sid[:40]):
            raise HTTPException(404, "没有这个技能")
        return {"ok": True}

    # ---------------------------------------------------------- 第 8 项：联网搜索 ----
    def _search_call(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except SearchError as exc:
            raise HTTPException(exc.status, str(exc)) from None

    @app.get("/api/agent/search")
    def agent_search_view():
        return service.websearch.view()

    @app.put("/api/agent/search")
    def agent_search_save(body: SearchBody):
        _search_call(service.websearch.save, body.provider, body.base_url, body.api_key, body.max_results, body.enabled)
        return service.websearch.view()

    @app.delete("/api/agent/search")
    def agent_search_clear():
        service.websearch.clear()
        return service.websearch.view()

    @app.post("/api/agent/search/test")
    def agent_search_test(body: SearchTestBody):
        """用存好的设置真的搜一次（服务商照常收费；在线程池里跑，最多等 30 秒）。搜没搜成都回 200，看 ok 和 detail。"""
        return _search_call(service.websearch.test, body.query)

    @app.get("/api/agent/search/log")
    def agent_search_log(limit: int = Query(100, ge=1, le=500)):
        return {"log": service.websearch.log(limit), "month": service.websearch.month()}

    @app.get("/api/agent/refs")
    def agent_refs(q: str = Query("", max_length=40), limit: int = Query(12, ge=1, le=30)):
        """@ 的候选里本机的记录（回测类、选股）；股票的候选走 /api/search。"""
        return {"items": service.inputs.search_refs(q, limit)}

    return {"features": ["agent"], "close": close}
