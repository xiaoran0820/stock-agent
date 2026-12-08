"""工具接口模块（终端版方案 5.8）：把各功能模块报的工具接到助手上。

第一部分只做这一件事：`tools.set_extra_tools` 登记"现在有哪些模块工具"的取法，电脑版的助手
（`tools.assistant_tools()` / `tools.execute()`）就能调到价格行为等模块的工具。工具目录、调用记录、MCP 在第二部分加。
"""

from __future__ import annotations

from ... import tools


def register(deps) -> dict:
    registry = deps.registry

    def provider() -> list[tools.Tool]:
        return [tools.module_tool(spec) for spec in (registry.tools() if registry is not None else [])]

    tools.set_extra_tools(provider)
    return {"close": lambda: tools.set_extra_tools(None) if tools._extra_provider is provider else None}
