"""工具目录（终端版方案 5.8）：助手和外部 AI 用的是同一份工具，每个带副作用标签。

来源两处：
1. 共用的 16 个助手工具（`stockagent/tools.py` 的 TOOLS，和 iPhone 版共用，标签写在下面的 LEGACY_EFFECTS）；
2. 各功能模块报给注册表的工具（`server/registry.py`），标签由模块自己报；没报的按 write 算（宁可少开放）。

副作用标签：read（只读）、write（改用户的数据）、delete（删用户的数据）、external（往本机以外发东西，比如发通知）。
回测、寻优、强化学习、选股这几个工具会顺手存一份结果（回测结果卡片、选股记录），不改用户自己的东西，
标成 read，另记 `saves_result`；外部 AI 调用时不存（见 `ReadOnlyStore`），免得把用户自己的记录挤出上限。

对外（MCP）只开放标签正好是 ["read"] 的。

做法参考了 TalyxTerminal 的 docs/architecture.md（工具目录带副作用标签、给 AI 的回答有字符上限、超了报错而不截断、
调用都留记录），代码是按这个项目自己的结构写的；参考了什么记在 docs/terminal-server-notes.md。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable

from ... import tools as legacy

MAX_CHARS = 20_000          # 给 AI 的每个回答最多这么多字符（紧凑 JSON），超了报错，不悄悄截断
EFFECTS = ("read", "write", "delete", "external")

LEGACY_EFFECTS: dict[str, list[str]] = {
    "search_stock": ["read"], "get_quotes": ["read"], "get_market_overview": ["read"],
    "get_price_history": ["read"], "get_technical_indicators": ["read"], "get_stock_news": ["read"],
    "get_market_news": ["read"], "read_news_article": ["read"],
    "run_backtest": ["read"], "compare_backtests": ["read"], "optimize_strategy": ["read"],
    "run_rl_experiment": ["read"], "screen_stocks": ["read"], "get_strategy_signals": ["read"],
    "get_watchlist": ["read"], "update_watchlist": ["write"],
}
# 自选股的"移出"也算 write 而不是 delete：随时能加回来，助手模块还能撤销这一轮的改动；delete 留给删了就回不来的。
SAVES_RESULT = {"run_backtest", "compare_backtests", "optimize_strategy", "run_rl_experiment", "screen_stocks"}


def legacy_effects() -> dict[str, list[str]]:
    """共用工具的副作用标签（助手模块 server/agent 的工具目录取这个）。"""
    return {k: list(v) for k, v in LEGACY_EFFECTS.items()}


def clean_effects(raw: Any) -> list[str]:
    """模块报的标签：只认上面四种；没报或者报得不对，按 write 算。"""
    items = [str(x) for x in raw] if isinstance(raw, (list, tuple)) else []
    out = [x for x in EFFECTS if x in items]
    return out if out and len(out) == len(set(items)) else ["write"]


@dataclass
class Entry:
    name: str
    title: str
    description: str
    input_schema: dict
    effects: list[str]
    source: str                             # shared / module:<id>
    saves_result: bool
    run: Callable[[dict, legacy.ToolContext], legacy.ToolResult]

    @property
    def external_ok(self) -> bool:
        """能不能开放给外部 AI（MCP）：只读的才行。"""
        return self.effects == ["read"]

    def public(self) -> dict:
        return {"name": self.name, "title": self.title, "description": self.description, "effects": list(self.effects),
                "input_schema": self.input_schema, "source": self.source, "saves_result": self.saves_result,
                "mcp": self.external_ok}


def _legacy_run(name: str) -> Callable[[dict, legacy.ToolContext], legacy.ToolResult]:
    def run(args: dict, ctx: legacy.ToolContext) -> legacy.ToolResult:
        return legacy.execute(name, args, ctx)      # 每次现查：测试会把 legacy.execute 换掉
    return run


def _module_run(spec: dict) -> Callable[[dict, legacy.ToolContext], legacy.ToolResult]:
    tool = legacy.module_tool(spec)

    def run(args: dict, ctx: legacy.ToolContext) -> legacy.ToolResult:
        try:
            return tool.handler(args, ctx)
        except legacy.ToolError as exc:
            return legacy.ToolResult({"error": str(exc)}, is_error=True)
        except Exception as exc:  # noqa: BLE001 - 工具出错不能打断调用方
            return legacy.ToolResult({"error": f"工具内部错误（{type(exc).__name__}），请换个参数再试"}, is_error=True)
    return run


def entries(registry: Any = None) -> list[Entry]:
    """现在的全部工具：共用的 16 个在前，各模块的按注册顺序在后；名字重复时前面的为准。"""
    out: dict[str, Entry] = {}
    for t in legacy.TOOLS:
        out[t.name] = Entry(t.name, t.title, t.description, t.input_schema, list(LEGACY_EFFECTS.get(t.name, ["write"])),
                            "shared", t.name in SAVES_RESULT, _legacy_run(t.name))
    for state in getattr(registry, "states", None) or []:
        if not getattr(state, "ok", False):
            continue
        for spec in getattr(state, "tools", None) or []:
            name = str(spec.get("name") or "")
            if not name or name in out or not callable(spec.get("handler")):
                continue
            out[name] = Entry(name, str(spec.get("title") or name), str(spec.get("description") or ""),
                              spec.get("input_schema") or {"type": "object", "properties": {}},
                              clean_effects(spec.get("effects")), f"module:{state.id}",
                              bool(spec.get("saves_result")), _module_run(spec))
    return list(out.values())


def find(registry: Any, name: str) -> Entry | None:
    return next((e for e in entries(registry) if e.name == name), None)


def compact(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=str)


def too_long(text: str) -> str | None:
    if len(text) > MAX_CHARS:
        return f"结果太长（{len(text)} 字符，上限 {MAX_CHARS}），请缩小范围（少要几只、缩短日期、减少条数）或分几次取"
    return None


# 外部 AI 调用时给工具的库：读照常，写一律不做 -------------------------------------------

_SKIP_WRITES = {"save_artifact", "save_screen_run"}     # 工具顺手存的结果：外部调用时不存，返回 None


class ReadOnlyStore:
    """包一层原来的库：读照常；工具顺手存结果的两个方法变成不存；别的写方法一律报错（标成只读的工具不该调到）。"""

    _WRITE_PREFIXES = ("save_", "add_", "delete_", "remove_", "update_", "set_", "clear_", "put_", "insert_",
                       "watchlist_add", "watchlist_remove", "rename_", "create_", "append_")

    def __init__(self, store: Any) -> None:
        self._store = store

    def __getattr__(self, name: str):
        if name in _SKIP_WRITES:
            return lambda *a, **k: None
        if name.startswith(self._WRITE_PREFIXES):
            def refuse(*a, **k):
                raise legacy.ToolError("外部调用是只读的，不能改这里的数据")
            return refuse
        return getattr(self._store, name)
