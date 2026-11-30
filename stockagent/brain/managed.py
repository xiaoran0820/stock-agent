"""Claude Managed Agents 对接。

分工：Anthropic 托管 agent 循环（模型推理、上下文、会话历史）；
本进程是"编排端"——打开会话的事件流、把用户消息发过去、在模型要用工具时
（agent.custom_tool_use）在本机执行行情/新闻/回测工具，再把结果回传。

agent 和环境是一次性创建的持久资源（见 agents/stock-agent.md，用 `ant apply` 同步），
这里只负责每个对话对应的 session：创建、发消息、读事件流。
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timezone

import anthropic
from anthropic.lib.sessions import accumulate_managed_agents_event

from .. import tools
from ..config import Settings
from ..tools import ToolContext
from . import BrainUnavailable, TurnSink
from .prompts import context_note

TURN_TIMEOUT = 600          # 单轮最长等待秒数
MAX_RECONNECTS = 3


def _explain(exc: Exception) -> str:
    """把 SDK 异常翻译成用户能看懂、能照着处理的话。"""
    if isinstance(exc, anthropic.AuthenticationError):
        return "Anthropic 凭据无效或已过期。请检查 ANTHROPIC_API_KEY，或重新运行 ant auth login。"
    if isinstance(exc, anthropic.PermissionDeniedError):
        return "当前凭据没有访问 Managed Agents 的权限（或所在地区/账号不支持）。"
    if isinstance(exc, anthropic.NotFoundError):
        return ("找不到 agent、环境或会话。请确认 STOCKAGENT_AGENT_ID / STOCKAGENT_ENVIRONMENT_ID 正确，"
                "并且和当前凭据属于同一个 workspace。")
    if isinstance(exc, anthropic.RateLimitError):
        return "请求太频繁，被限流了，请稍后再试。"
    if isinstance(exc, anthropic.BadRequestError):
        return f"请求被拒绝：{getattr(exc, 'message', str(exc))[:300]}"
    if isinstance(exc, anthropic.APIStatusError):
        if exc.status_code >= 500:
            return f"Anthropic 服务暂时不可用（HTTP {exc.status_code}），请稍后再试。"
        return f"请求失败（HTTP {exc.status_code}）：{getattr(exc, 'message', str(exc))[:300]}"
    if isinstance(exc, anthropic.APIConnectionError):
        return "连不上 Anthropic API，请检查网络（或代理设置）。"
    return f"对话出错：{type(exc).__name__}"


class ManagedBrain:
    def __init__(self, settings: Settings, ctx: ToolContext) -> None:
        self.settings = settings
        self.ctx = ctx
        self._client: anthropic.Anthropic | None = None
        self._lock = threading.Lock()

    def client(self) -> anthropic.Anthropic:
        status = self.settings.managed_status()
        if not status["ready"]:
            if "credentials" in status["missing"]:
                raise BrainUnavailable("还没有配置 Anthropic 凭据。请在 .env 里设置 ANTHROPIC_API_KEY，"
                                       "或运行 ant auth login，然后重启服务。")
            raise BrainUnavailable("还没有创建 agent。请按 README 的「开启 AI 对话」运行 ant apply，然后重启服务。")
        with self._lock:
            if self._client is None:
                # 凭据由 SDK 自行从环境变量或 ant auth login 的配置里解析
                self._client = anthropic.Anthropic(max_retries=2)
            return self._client

    # ------------------------------------------------------------- 会话 ----
    def _create_session(self, client: anthropic.Anthropic, conversation: dict) -> str:
        kwargs: dict = {}
        if self.settings.session_budget_usd > 0:
            cents = max(1, int(round(self.settings.session_budget_usd * 100)))
            kwargs["budget"] = {"type": "limit", "max_list_cost": {"amount": str(cents), "currency": "USD"}}
        session = client.beta.sessions.create(
            agent=self.settings.agent_id,                 # 字符串形式 = 使用 agent 的最新版本
            environment_id=self.settings.environment_id,
            title=(conversation.get("title") or "股票研究对话")[:80],
            metadata={"app": "stockagent", "conversation": str(conversation.get("id", ""))[:60]},
            **kwargs,
        )
        return session.id

    def interrupt(self, conversation: dict) -> None:
        sid = conversation.get("session_id")
        if not sid:
            return
        try:
            self.client().beta.sessions.events.send(sid, events=[{"type": "user.interrupt"}])
        except (anthropic.APIError, BrainUnavailable):
            pass

    def forget(self, conversation: dict) -> None:
        """用户在应用里删除对话时，同时删除 Anthropic 一侧的会话记录。"""
        sid = conversation.get("session_id")
        if not sid:
            return
        try:
            client = self.client()
            for _ in range(10):                              # 事件流报告空闲略早于可删除状态
                if client.beta.sessions.retrieve(sid).status != "running":
                    break
                time.sleep(0.3)
            client.beta.sessions.delete(sid)
        except (anthropic.APIError, BrainUnavailable):
            pass

    # ------------------------------------------------------------- 一轮 ----
    def run_turn(self, conversation: dict, text: str, sink: TurnSink, stop: threading.Event) -> None:
        try:
            client = self.client()
        except BrainUnavailable as exc:
            sink.error(str(exc))
            return
        message = {"type": "user.message", "content": [
            {"type": "text", "text": text}, {"type": "text", "text": context_note()}]}
        session_id = conversation.get("session_id") if conversation.get("session_state") == "live" else None
        try:
            if not session_id:
                session_id = self._create_session(client, conversation)
                sink.session(session_id)
            try:
                self._drive(client, session_id, message, sink, stop)
            except (anthropic.BadRequestError, anthropic.NotFoundError):
                if conversation.get("session_state") != "live":
                    raise
                # 旧会话卡在等待工具结果（比如服务中途重启过）或已被删除：换一个新会话重发
                session_id = self._create_session(client, conversation)
                sink.session(session_id)
                sink.notice("之前的会话无法继续，已开启新的会话上下文（模型不记得更早的对话内容）。")
                self._drive(client, session_id, message, sink, stop)
        except anthropic.APIError as exc:
            sink.error(_explain(exc))

    def _drive(self, client: anthropic.Anthropic, session_id: str, message: dict, sink: TurnSink,
               stop: threading.Event) -> None:
        state = _TurnState(started=datetime.now(timezone.utc), deadline=time.monotonic() + TURN_TIMEOUT)
        sent = False
        reconnects = 0
        while True:
            try:
                # 先开流、再发消息：事件流只推送打开之后发生的事件
                with client.beta.sessions.events.stream(session_id, event_deltas=["agent.message"]) as stream:
                    if not sent:
                        client.beta.sessions.events.send(session_id, events=[message])
                        sent = True
                    else:
                        # 断线重连：流不会重放，用事件列表补上断开期间的事件（按 id 去重）
                        for ev in client.beta.sessions.events.list(session_id, order="asc",
                                                                   created_at_gte=state.started, limit=1000):
                            if self._handle(client, session_id, ev, state, sink, stop):
                                return
                    for ev in stream:
                        if self._handle(client, session_id, ev, state, sink, stop):
                            return
                        if time.monotonic() > state.deadline:
                            self.interrupt({"session_id": session_id})
                            sink.error("这一轮用时过长，已中止。可以把问题拆小一点再试。")
                            return
                raise _StreamClosed()                 # 流在这一轮结束前就断了
            except (anthropic.APIConnectionError, _StreamClosed):
                if not sent:
                    raise
                reconnects += 1
                if reconnects > MAX_RECONNECTS:
                    sink.error("和 Anthropic 的连接反复中断，这一轮没有完成，请重试。")
                    return
                time.sleep(1.0 * reconnects)

    def _handle(self, client: anthropic.Anthropic, session_id: str, ev, state: "_TurnState",
                sink: TurnSink, stop: threading.Event) -> bool:
        """处理一个事件；返回 True 表示这一轮结束。"""
        etype = getattr(ev, "type", "")
        # 预览事件（不落库、没有自己的 id）：只用来做流式显示
        if etype == "event_start":
            state.preview = accumulate_managed_agents_event(None, ev)
            return False
        if etype == "event_delta":
            if state.preview is not None and ev.event_id == state.preview.id:
                state.preview = accumulate_managed_agents_event(state.preview, ev)
                piece = getattr(ev.delta.content, "text", "") if ev.delta.content.type == "text" else ""
                if piece:
                    sink.delta(piece)
            return False

        eid = getattr(ev, "id", None)
        if eid:
            if eid in state.seen:
                # 终止类事件即使见过也要再判断一次，否则重连后可能永远等不到结束
                return etype == "session.status_terminated" or (
                    etype == "session.status_idle" and ev.stop_reason.type != "requires_action")
            state.seen.add(eid)

        if etype == "agent.message":
            state.preview = None
            text = "".join(b.text for b in ev.content if b.type == "text")
            if text.strip():
                sink.message(text)
        elif etype == "agent.custom_tool_use":
            args = ev.input if isinstance(ev.input, dict) else {}
            sink.tool_start(ev.id, ev.name, args)
            result = tools.execute(ev.name, args, self.ctx)
            client.beta.sessions.events.send(session_id, events=[{
                "type": "user.custom_tool_result", "custom_tool_use_id": ev.id,
                "content": [{"type": "text", "text": result.text()}], "is_error": result.is_error,
            }])
            sink.tool_end(ev.id, result)
        elif etype == "span.model_request_end":
            state.preview = None                      # 出错/被打断的请求不会有完整消息，丢弃预览
            usage = getattr(ev, "model_usage", None)
            if usage is not None:
                inp = (getattr(usage, "input_tokens", 0) or 0) + (getattr(usage, "cache_read_input_tokens", 0) or 0) \
                    + (getattr(usage, "cache_creation_input_tokens", 0) or 0)
                sink.usage(inp, getattr(usage, "output_tokens", 0) or 0)
        elif etype == "session.error":
            err = ev.error
            retrying = getattr(getattr(err, "retry_status", None), "type", "") == "retrying"
            msg = getattr(err, "message", "") or getattr(err, "type", "未知错误")
            if retrying:
                sink.notice(f"模型请求出错，正在自动重试：{msg[:200]}")
            else:
                state.last_error = msg[:300]
        elif etype == "session.status_idle":
            reason = ev.stop_reason.type
            if reason == "requires_action":
                return False                          # 在等我们回传工具结果，继续读流
            if reason == "budget_reached":
                sink.error(f"这个对话已达到花费上限（${self.settings.session_budget_usd:g}）。请新开一个对话；"
                           "需要更高上限可调整 STOCKAGENT_SESSION_BUDGET_USD。")
            elif reason == "retries_exhausted":
                sink.error("模型请求多次失败，这一轮没有完成。" + (f"（{state.last_error}）" if state.last_error else ""))
            elif reason == "refusal":
                sink.notice("模型没有回应这个请求。")
            elif stop.is_set():
                sink.notice("已停止。")
            elif state.last_error:
                sink.error(f"这一轮中途出错：{state.last_error}")
            return True
        elif etype == "session.status_terminated":
            sink.error("会话已结束，下次提问会自动开启新会话。" + (f"（{state.last_error}）" if state.last_error else ""))
            sink.session("")                          # 通知上层：这个会话不能再用了
            return True
        return False


class _StreamClosed(anthropic.AnthropicError):
    """事件流没等到本轮结束就关闭了（需要重连补事件）。"""


class _TurnState:
    def __init__(self, started: datetime, deadline: float) -> None:
        self.started = started
        self.deadline = deadline
        self.seen: set[str] = set()
        self.preview = None
        self.last_error = ""
