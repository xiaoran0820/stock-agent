"""工具目录（终端版方案 5.8）：助手和外部 AI 用的是同一份工具，每个带副作用标签。

来源两处：
1. 共用的 16 个助手工具（`stockagent/tools.py` 的 TOOLS，和 iPhone 版共用，标签写在下面的 LEGACY_EFFECTS）；
2. 各功能模块报给注册表的工具（`server/registry.py`），标签由模块自己报；没报的按 write 算（宁可少开放）。

副作用标签（`EFFECTS`）：read（只读）、write（改用户的数据）、delete（删用户的数据）、code（跑代码）、
external（往本机以外发东西，比如发通知）、funds（动用资金：只留着定义，没有工具用它——这个项目没有任何交易能力，
Talyx 自己也不下真实订单，方案 8.6）。模块没报标签的按 write 算；报了认不出的标签，加一个 delete
（和助手的判定表一样：认不出的每次都问）。
回测、寻优、强化学习、选股这几个工具会顺手存一份结果（回测结果卡片、选股记录），不改用户自己的东西，
标成 read，另记 `saves_result`；外部 AI 调用时不存（见 `ReadOnlyStore`），免得把用户自己的记录挤出上限。

对外（MCP）：标签正好是 ["read"]、而且是共用工具或自带模块（注册表里 `builtin` 为 True）的直接能调；带 write / delete /
code / external 的如实列出来，调用前要经批准（`mcp.set_approver`，批准由助手模块做），没批准的一律不执行；带 funds 的不列。
用户从文件装的模块（`builtin` 为 False）报的标签是它自己写的、核对不了：不管报什么都要批准（方案 8.10 最后一条），
不问用户的那条路（`tools.extra_tools()`）也不给（`api.provider` 只取自带模块的）。目录里照样列着，助手模块靠它"先问"。

给助手模块的进程内接口：`entries(registry)` 列出全部工具；`run(registry, name, args, ctx)` 按名字执行并记一条调用记录；
模块工具在 dict 里带 `undo(args, result)` / `redo(args, result)` 的，`Entry.undo` / `Entry.redo` 原样给出。

做法参考了 TalyxTerminal 的 docs/architecture.md（工具目录带副作用标签、给 AI 的回答有字符上限、超了报错而不截断、
调用都留记录），代码是按这个项目自己的结构写的；参考了什么记在 docs/terminal-server-notes.md。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable

from ... import tools as legacy

MAX_CHARS = 20_000          # 给 AI 的每个回答最多这么多字符（紧凑 JSON），超了报错，不悄悄截断
EFFECTS = ("read", "write", "delete", "code", "external", "funds")
EFFECT_NAMES = {"read": "只读", "write": "改数据", "delete": "删数据", "code": "跑代码", "external": "往外发送",
                "funds": "动用资金"}
# 给人看的说明（「工具和调用记录」页、设置页取 GET /api/tools 的 labels，页面上不另写一份）
EFFECT_NOTES = {
    "read": "查行情、算指标、跑回测这类，不改你的数据。回测、选股会顺手存一份结果（回测卡片、选股记录），外部 AI 调的时候不存",
    "write": "改你的东西，比如把股票加进或移出自选、建一条警报",
    "delete": "删了就回不来的。模块报了认不出的标签，也按这个算",
    "code": "运行你或模型写的 Python（运行环境、笔记本、Python 写的指标）",
    "external": "往这台电脑以外发东西，比如发通知到手机",
    "funds": "只留着定义，没有工具用它：这个软件不下单",
}
ACCESS = ("open", "approval", "closed")
ACCESS_NAMES = {"open": "外部 AI 直接能调", "approval": "调用前要批准", "closed": "不对外"}
ACCESS_NOTES = {
    "open": "只读的自带工具：外部 AI 经 MCP 直接能调，不存结果、不改数据",
    "approval": "会改东西的，或者你从文件装的模块的：外部 AI 调用前要你在 QPan金融终端里批准，没批准不执行",
    "closed": "动用资金的：不对外列出，也不执行",
}
SOURCE_SHARED = "共用工具"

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
    """模块报的标签，按 EFFECTS 的顺序排好。没报（或者不是列表）按 write 算；有认不出的，丢掉它、加一个 delete
    （和助手的判定表一样：认不出的每次都问，也不能整段对话放行）。"""
    items = [str(x) for x in raw] if isinstance(raw, (list, tuple)) else []
    if not items:
        return ["write"]
    keep = {x for x in items if x in EFFECTS}
    if len(keep) < len(set(items)):
        keep.add("delete")
    return [x for x in EFFECTS if x in keep]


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
    undo: Callable[[dict, Any], Any] | None = None      # 模块工具自己带的撤销 / 重做钩子（助手的"撤销这一轮"用）
    redo: Callable[[dict, Any], Any] | None = None
    builtin: bool = True                    # 共用工具、自带模块的；用户从文件装的模块是 False（标签核对不了）
    source_name: str = ""                   # 给人看的来源：共用工具 / 模块的名字（价格行为、行情……）

    @property
    def read_only(self) -> bool:
        return self.effects == ["read"]

    @property
    def external_ok(self) -> bool:
        """外部 AI（MCP）不经批准就能调：只读的、而且不是用户从文件装的模块的（那种标签是它自己报的，核对不了）。"""
        return self.read_only and self.builtin

    @property
    def mcp_access(self) -> str:
        """open：MCP 直接能调；approval：列出来，调用前要批准；closed：不列（funds）。"""
        if "funds" in self.effects:
            return "closed"
        return "open" if self.external_ok else "approval"

    def public(self) -> dict:
        return {"name": self.name, "title": self.title, "description": self.description, "effects": list(self.effects),
                "input_schema": self.input_schema, "source": self.source, "saves_result": self.saves_result,
                "undoable": self.undo is not None, "mcp": self.mcp_access, "builtin": self.builtin,
                "source_name": self.source_name or self.source}


def labels() -> dict:
    """标签、来源、结果的名字和说明（GET /api/tools 的 labels）：页面照这里显示，不另写一份。"""
    from . import calls                                 # calls 不依赖这里，放在函数里免得以后成环
    return {
        "effects": [{"id": e, "name": EFFECT_NAMES[e], "note": EFFECT_NOTES[e]} for e in EFFECTS],
        "access": [{"id": a, "name": ACCESS_NAMES[a], "note": ACCESS_NOTES[a]} for a in ACCESS],
        "origins": [{"id": o, "name": calls.ORIGIN_NAMES[o]} for o in calls.ORIGINS],
        "states": [{"id": s, "name": calls.STATE_NAMES[s], "note": calls.STATE_NOTES[s]} for s in calls.STATES],
        "saves_result": "会顺手存一份结果（回测卡片、选股记录）；外部 AI 调用时不存",
        "undoable": "助手的「撤销这一轮」能把它做的改动撤回",
        "installed": "你从文件装的模块：标签是它自己报的，核对不了。外部 AI 调用前一律要你批准，不问你的那条路也不给它",
        "assistant": "助手调这些工具之前要不要先问你，看助手设置里的权限档",
    }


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
                            "shared", t.name in SAVES_RESULT, _legacy_run(t.name), source_name=SOURCE_SHARED)
    for state in getattr(registry, "states", None) or []:
        if not getattr(state, "ok", False):
            continue
        for spec in getattr(state, "tools", None) or []:
            name = str(spec.get("name") or "")
            if not name or name in out or not callable(spec.get("handler")):
                continue
            undo, redo = spec.get("undo"), spec.get("redo")
            out[name] = Entry(name, str(spec.get("title") or name), str(spec.get("description") or ""),
                              spec.get("input_schema") or {"type": "object", "properties": {}},
                              clean_effects(spec.get("effects")), f"module:{state.id}",
                              bool(spec.get("saves_result")), _module_run(spec),
                              undo if callable(undo) else None, redo if callable(redo) else None,
                              builtin=getattr(state, "builtin", True) is not False,
                              source_name=str(getattr(state, "name", "") or state.id))
    return list(out.values())


def find(registry: Any, name: str) -> Entry | None:
    return next((e for e in entries(registry) if e.name == name), None)


def run(registry: Any, name: str, args: dict, ctx: legacy.ToolContext, *, origin: str = "assistant",
        client: str = "") -> legacy.ToolResult:
    """按名字执行一个工具并记一条调用记录（给助手模块用；批准、计划模式这些判定在调用之前由助手做完）。
    没有这个工具时返回出错的结果，不抛异常；工具自己抛的异常照常抛出（记录里记成失败）。"""
    from . import calls                                 # calls 不依赖这里，放在函数里免得以后成环
    entry = find(registry, name)
    if entry is None:
        result = legacy.ToolResult({"error": f"没有这个工具：{str(name)[:60]}"}, is_error=True)
        calls.record(origin=origin, tool=str(name)[:80], effects=["write"], args=args, result=result, ms=0.0,
                     client=client)
        return result
    return calls.record_run(origin, entry.name, entry.effects, args, lambda: entry.run(args, ctx), client=client)


def compact(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=str)


def too_long(text: str) -> str | None:
    if len(text) > MAX_CHARS:
        return f"结果太长（{len(text)} 字符，上限 {MAX_CHARS}），请缩小范围（少要几只、缩短日期、减少条数）或分几次取"
    return None


# 外部 AI 调用时给工具的库：读照常，写一律不做 -------------------------------------------

# 工具顺手存的结果、回测记的"试过几组"（server/quant/records.py）：外部调用时不存，返回 None
_SKIP_WRITES = {"save_artifact", "save_screen_run", "save_tries"}


class ReadOnlyStore:
    """包一层原来的库：读照常；_SKIP_WRITES 里那几个顺手存结果、记账的方法变成不存；别的写方法一律报错（标成只读的工具不该调到）。"""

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
