"""挂到直连大脑（brain/direct.py 的 DirectBrain.hooks）上的那几处：每一步都交给 AgentService 决定。

没有这个模块（测试里、iPhone 版的 Swift 后端）时，DirectBrain 用 TurnHooks 本身，行为和以前完全一样。"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from ...brain.direct import TurnHooks, TurnInfo
from ...brain.wire import ToolCall
from ...tools import ToolResult


class AgentHooks(TurnHooks):
    def __init__(self, service: Any) -> None:
        self.service = service

    def begin(self, conversation: dict, profile):
        svc = self.service
        settings = svc.convs.get(str(conversation["id"]))
        if settings["model"] and settings["model"] != profile.model:
            profile = replace(profile, model=settings["model"])        # 这段对话单独选的模型：同一个接口、同一个密钥
        refusal = ""
        guard = getattr(svc, "turn_refusal", None)
        if callable(guard):
            refusal = guard(conversation, profile) or ""
        return profile, refusal

    def system_prompt(self, info: TurnInfo) -> str:
        return self.service.system_prompt(info)

    def tools(self, info: TurnInfo):
        return self.service.offered_tools(info)

    def execute(self, info: TurnInfo, tool_id: str, call: ToolCall, args: dict) -> ToolResult:
        return self.service.run_tool(info, tool_id, call.name, args)

    def usage(self, info: TurnInfo, used: tuple[int, int]) -> None:
        fn = getattr(self.service, "record_usage", None)
        if callable(fn):
            fn(info, used)

    def finish(self, info: TurnInfo, outcome: str) -> None:
        self.service.finish(info, outcome)
