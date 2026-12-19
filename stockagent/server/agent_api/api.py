"""工具接口模块（终端版方案 5.8）：工具目录、调用记录、MCP，以及把各模块的工具接到助手上。

- `GET /api/tools`：一份工具目录（助手和外部 AI 用的是同一份），每个工具带副作用标签、外部 AI 能不能直接调；
  另给 MCP 的地址和接入命令（设置页显示）。
- `GET /api/calls?limit=&origin=&tool=&state=&before=`：助手和外部 AI 的调用记录（留 30 天，存在 `data/agent_api.db`）；
  `more` 说还有没有更早的，下一页把这一页最后一条的 id 放进 `before`。
- `GET /api/calls/summary`：这 30 天里的计数（一共、各种结果、助手和外部 AI、每个工具）。
- `POST /mcp`：给外部 AI 的 MCP 接口（见 `mcp.py`）。
- `tools.set_extra_tools`：电脑版的助手（`tools.assistant_tools()` / `tools.execute()`）调得到各模块的工具；
  `tools.set_call_observer`：助手每调一次工具记一条。
"""

from __future__ import annotations

from fastapi import Query, Request

from ... import tools
from . import calls, catalog, mcp

FEATURE = "tools"
FILE_NAME = "agent_api.db"


def mcp_info(request: Request, settings) -> dict:
    url = str(request.base_url).rstrip("/") + "/mcp"
    needs_token = bool(getattr(settings, "app_password", ""))
    command = f"claude mcp add --transport http qpan {url}"
    if needs_token:
        command += ' --header "Authorization: Bearer <你的访问口令>"'
    return {"url": url, "command": command, "auth": "bearer" if needs_token else "local",
            "protocol_versions": list(mcp.PROTOCOL_VERSIONS),
            "notes": ["只读的工具外部 AI 直接能调（回测、选股这类不会顺手存结果）；会改数据、删数据、跑代码、往外发送的，"
                      "要你在 QPan金融终端里批准，没批准不会执行。",
                      "你自己从文件装的模块的工具，标签是它自己报的、核对不了，不管报的什么都要你批准。",
                      "没设访问口令时只有这台电脑上的程序能连；设了口令要在请求头里带上它（不要放进网址）。",
                      f"每个回答最多 {catalog.MAX_CHARS} 字符，超了会报错让对方缩小范围，不会悄悄截断。"]}


def register(deps) -> dict:
    log = calls.CallLog(deps.settings.data_dir / FILE_NAME)

    def provider() -> list[tools.Tool]:
        """不问用户的那条路（`tools.extra_tools()` / `find_tool()`）的模块工具：只取自带模块的。用户从文件装的模块
        （注册表里 builtin 为 False）报的标签是它自己写的、核对不了，不管报什么都不给这条路（方案 8.10 最后一条）；
        它们照样在工具目录里（`catalog.entries`），助手模块先问用户再调，MCP 要批准。"""
        states = getattr(deps.registry, "states", None) or []
        return [tools.module_tool(spec) for state in states
                if getattr(state, "ok", False) and getattr(state, "builtin", True) is not False
                for spec in (getattr(state, "tools", None) or [])]

    def effects_of(name: str) -> list[str]:
        entry = catalog.find(deps.registry, name)
        return list(entry.effects) if entry else ["write"]

    tools.set_extra_tools(provider)
    calls.install(log, effects_of)
    tools.set_call_observer(calls.observe_assistant)

    app = deps.app

    @app.get("/api/tools")
    def tool_catalog(request: Request):
        return {"limit_chars": catalog.MAX_CHARS, "tools": [e.public() for e in catalog.entries(deps.registry)],
                "labels": catalog.labels(), "mcp": mcp_info(request, deps.settings)}

    @app.get("/api/calls")
    def call_records(limit: int = Query(100, ge=1, le=500), origin: str | None = Query(None, max_length=20),
                     tool: str | None = Query(None, max_length=80), state: str | None = Query(None, max_length=20),
                     before: str | None = Query(None, max_length=40)):
        rows = log.list(limit + 1, origin or None, tool or None, state if state in calls.STATES else None, before or None)
        return {"calls": rows[:limit], "more": len(rows) > limit, "retention_days": calls.RETENTION_DAYS}

    @app.get("/api/calls/summary")
    def call_summary():
        return {**log.summary(), "retention_days": calls.RETENTION_DAYS}

    mcp.mount(app, deps)

    def close() -> None:
        if tools._extra_provider is provider:
            tools.set_extra_tools(None)
        if tools._call_observer is calls.observe_assistant:
            tools.set_call_observer(None)
        if calls.current() is log:
            calls.install(None)
        log.close()

    return {"features": [FEATURE], "close": close}
