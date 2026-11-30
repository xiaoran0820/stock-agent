"""对话"大脑"：负责和大模型交互、在需要时执行本地工具。

对上层（chat.py）只暴露三件事：run_turn 处理一轮对话，interrupt 打断正在进行的一轮，forget 在对话被删除时
清理。过程中的输出通过 TurnSink 回调推给网页。

默认不接任何模型。接入有两条路：
- 在设置页填自己的 API（direct.py）：agent 循环在本机跑，保存后立即生效；
- 在 .env 里配好 Claude Managed Agents（managed.py）：循环由 Anthropic 托管。
两条都配了时，以设置页里填的为准。
"""

from __future__ import annotations

import threading
from typing import Protocol

from ..aiprofile import ProfileStore
from ..config import Settings
from ..tools import ToolContext, ToolResult


class BrainUnavailable(RuntimeError):
    """对话功能还没配置好（缺凭据 / 缺 agent ID 等），message 可直接展示给用户。"""


class TurnSink(Protocol):
    """一轮对话中的输出回调（由后台线程调用）。"""

    def session(self, session_id: str) -> None: ...            # 新建了远端会话
    def delta(self, text: str) -> None: ...                    # 正在生成的文字片段
    def message(self, text: str) -> None: ...                  # 一段完整的助手文字
    def tool_start(self, tool_id: str, name: str, args: dict) -> None: ...
    def tool_end(self, tool_id: str, result: ToolResult) -> None: ...
    def notice(self, text: str) -> None: ...                   # 提示信息（不算出错）
    def error(self, text: str) -> None: ...
    def usage(self, input_tokens: int, output_tokens: int) -> None: ...


class Brain(Protocol):
    def run_turn(self, conversation: dict, text: str, sink: TurnSink, stop: threading.Event) -> None: ...
    def interrupt(self, conversation: dict) -> None: ...
    def forget(self, conversation: dict) -> None: ...          # 对话被删除时清理远端会话


def agent_status(settings: Settings, profiles: ProfileStore) -> dict:
    """对话功能现在走哪条路、能不能用（给页面和启动信息看）。mode：off / custom / managed / demo。"""
    if settings.fake_brain:
        return {"ready": True, "mode": "demo", "missing": [], "ignored_env": []}
    ignored = list(settings.ignored_env)
    profile = profiles.get()
    if profile is not None:
        return {"ready": True, "mode": "custom", "missing": [], "ignored_env": ignored,
                "provider": profile.provider_name, "model": profile.model}
    managed = settings.managed_status()
    if managed["ready"]:
        return {"ready": True, "mode": "managed", "missing": [], "ignored_env": ignored}
    status = {"ready": False, "mode": "off", "missing": ["api"], "ignored_env": ignored}
    if settings.agent_id and settings.environment_id:
        status["managed_missing"] = managed["missing"]         # .env 那条路配过，但现在缺东西
    return status


class SwitchBrain:
    """按当前的接入情况选后端。每一轮开始时现查，所以在设置页保存或断开后不用重启服务。"""

    def __init__(self, settings: Settings, ctx: ToolContext, profiles: ProfileStore) -> None:
        from .direct import DirectBrain
        from .managed import ManagedBrain
        self.settings = settings
        self.profiles = profiles
        self.direct = DirectBrain(ctx, profiles)
        self.managed = ManagedBrain(settings, ctx)

    def run_turn(self, conversation: dict, text: str, sink: TurnSink, stop: threading.Event) -> None:
        if self.profiles.get() is not None:
            self.direct.run_turn(conversation, text, sink, stop)
        elif self.settings.managed_status()["ready"]:
            self.managed.run_turn(conversation, text, sink, stop)
        else:
            from .direct import NOT_CONNECTED
            sink.error(NOT_CONNECTED)

    def interrupt(self, conversation: dict) -> None:
        self.direct.interrupt(conversation)
        if conversation.get("session_id"):                     # 有远端会话的才需要通知托管那一边
            self.managed.interrupt(conversation)

    def forget(self, conversation: dict) -> None:
        if conversation.get("session_id"):
            self.managed.forget(conversation)


def create_brain(settings: Settings, ctx: ToolContext, profiles: ProfileStore) -> Brain:
    if settings.fake_brain:
        from .fake import FakeBrain
        return FakeBrain(ctx)
    return SwitchBrain(settings, ctx, profiles)
