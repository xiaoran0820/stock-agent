"""助手在对话里能用的工具，每个带副作用标签（read / write / delete / code / external / funds）。

两个来源：
1. 工具目录（`server/agent_api/catalog.py`，后端会话做的）：共用的 16 个工具（`tools.TOOLS`）加上各模块报给注册表的，
   副作用标签、撤销钩子（模块工具 dict 里的 undo / redo）都以目录为准。改 / 删某一样东西的模块工具可以在 dict 里另带
   `target`（参数里哪一项是那样东西的 id）和 `object_kind`（那样东西是哪一类），这里从注册表里原样取。
   跑代码的模块工具（effects 带 code）还可以带 `code_for(args) -> str`：这次要跑的代码全文（参数里没有代码的，
   比如"跑笔记本的某一格"，由它给出那一格的源码），批准卡片上原样给用户看；不给时取参数里的 code / source。
   目录导入不了时（不该发生），退回只用共用的 16 个，只有 `update_watchlist` 算 write。
2. 助手模块自己的工具（记忆、知识库、技能、通知……），由各部分用 `add_own` 登记进来。
用户从文件装上的模块（注册表里 builtin 是 False）的工具标成 installed：它报的标签核对不了，判定时多一个风险（policy 第 8 条），
计划模式不给，Bot 群组的角色、定时任务也不用（那几处靠"它是只读的"放行）。
名字重复时前面的为准。执行和调用记录在 `service.py`（经目录的 `calls.record_run`）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable

from ... import tools as legacy
from ...tools import Tool, ToolContext, ToolResult

try:                                                # 工具目录是后端会话的模块；它是进程内的接口，按约定直接用
    from ..agent_api import catalog as api_catalog
except Exception:                                   # noqa: BLE001 —— 导入出错时退回下面的保守做法
    api_catalog = None

FALLBACK_EFFECTS = {"update_watchlist": ["write"]}
MAX_RESULT_CHARS = 20_000       # 方案 5.8：给 AI 的回答最多这么长，超了报错让它缩小范围，不悄悄截断


@dataclass
class Entry:
    name: str
    title: str
    description: str
    input_schema: dict
    effects: list[str]
    run: Callable[[dict, ToolContext], ToolResult]
    source: str = "legacy"                  # legacy（共用的 16 个）/ module:<id> / agent
    undo: Callable[[dict, Any], Any] | None = None
    redo: Callable[[dict, Any], Any] | None = None
    target: str = ""                        # 改 / 删某一样东西的工具：参数里哪一项是那样东西的 id
    object_kind: str = ""                   # 那样东西是哪一类（memory、note……），和建它的工具记的 objects 前缀一致；空 = 工具名
    describe: Callable[[dict], str] | None = None
    saves_result: bool = False              # 顺手存一份结果（回测卡片、选股记录），不算改动用户的数据
    extra: dict = field(default_factory=dict)
    code_for: Callable[[dict], str] | None = None   # 跑代码的工具：这次要跑的代码全文（批准卡片上给人看）
    installed: bool = False                 # 用户从文件装上的模块的工具：标签是它自己报的，核对不了
    changes_nothing: bool = False           # 只是往外问一下、什么都不改（联网搜索）：不记进改动，撤销里不出现

    def obj(self, args: dict) -> str | None:
        """这次调用动的是哪一样东西：`类别:id`。参数里没给 id 时为 None。"""
        value = args.get(self.target) if self.target and isinstance(args, dict) else None
        return f"{self.object_kind or self.name}:{value}" if value not in (None, "") else None

    def tool(self) -> Tool:
        """给模型看的工具定义（handler 不会被直接调用：执行走 AgentService.run_tool）。"""
        return Tool(self.name, self.title, self.description, self.input_schema, self.run)

    @property
    def trusted_read(self) -> bool:
        """能当成只读放行的：标签正好是 read，而且不是装上的模块报的。"""
        return list(self.effects) == ["read"] and not self.installed

    @property
    def undoable(self) -> bool:
        return self.undo is not None or self.name == "update_watchlist" or bool(self.extra.get("undoable"))

    def public(self) -> dict:
        return {"name": self.name, "title": self.title, "effects": list(self.effects), "source": self.source,
                "undoable": self.undoable, "saves_result": self.saves_result, "installed": self.installed}

    def title_for(self, args: dict) -> str:
        if self.describe is not None:
            try:
                return str(self.describe(args))[:200]
            except Exception:                                  # noqa: BLE001 —— 说明文字出错不该挡住调用
                return self.title
        if self.source != "agent":
            return legacy.describe_call(self.name, args)
        return self.title


def own_runner(handler: Callable[[dict], Any]) -> Callable[[dict, ToolContext], ToolResult]:
    """助手自己的工具：handler(args) 返回能转成 JSON 的 dict（可带 card、_change）。出错转成给模型看的错误。"""
    def run(args: dict, ctx: ToolContext) -> ToolResult:
        try:
            value = handler(args)
        except (ValueError, LookupError, TypeError, legacy.ToolError) as exc:
            return ToolResult({"error": str(exc)[:500] or type(exc).__name__}, is_error=True)
        if isinstance(value, ToolResult):
            return value
        data = value if isinstance(value, dict) else {"result": value}
        try:
            text = json.dumps({k: v for k, v in data.items() if k != "_change"}, ensure_ascii=False,
                              separators=(",", ":"), default=str)
        except (TypeError, ValueError):
            return ToolResult({"error": "工具的结果不能转成 JSON"}, is_error=True)
        if len(text) > MAX_RESULT_CHARS:
            return ToolResult({"error": f"结果太长（{len(text)} 字符，上限 {MAX_RESULT_CHARS}），请缩小范围或分页再取"},
                              is_error=True)
        card = data.get("card") if isinstance(data.get("card"), dict) else None
        return ToolResult({k: v for k, v in data.items() if k != "card"} if card else data, card)
    return run


def _installed(registry: Any, source: str) -> bool:
    """这个来源是不是用户从文件装上的模块（注册表里 builtin 是 False）。查不出来按自带的算（自带的是软件自己的代码）。"""
    if not source.startswith("module:") or registry is None or not callable(getattr(registry, "get", None)):
        return False
    state = registry.get(source[len("module:"):])
    return state is not None and getattr(state, "builtin", True) is False


def _legacy_runner(name: str) -> Callable[[dict, ToolContext], ToolResult]:
    def run(args: dict, ctx: ToolContext) -> ToolResult:
        return legacy.execute(name, args, ctx)                 # 每次现查：测试里会把 legacy.execute 换成替身
    return run


class Catalog:
    def __init__(self, registry: Callable[[], Any] | None = None) -> None:
        self._registry = registry or (lambda: None)
        self._own: list[Entry] = []

    def add_own(self, entry: Entry) -> None:
        entry.source = "agent"
        self._own = [e for e in self._own if e.name != entry.name] + [entry]

    def _shared(self) -> list[Entry]:
        registry = self._registry()
        if api_catalog is None:
            return [Entry(t.name, t.title, t.description, t.input_schema, list(FALLBACK_EFFECTS.get(t.name, ["read"])),
                          _legacy_runner(t.name)) for t in legacy.TOOLS]
        specs = {str(t.get("name")): t for t in (registry.tools() if registry is not None else [])}
        out = []
        for e in api_catalog.entries(registry):
            if e.source.startswith("module:agent"):
                continue                                       # 助手模块自己的工具在下面另加
            spec = specs.get(e.name) or {}
            out.append(Entry(e.name, e.title, e.description, e.input_schema, list(e.effects), e.run,
                             source="legacy" if e.source == "shared" else e.source, undo=e.undo, redo=e.redo,
                             target=str(spec.get("target") or ""), object_kind=str(spec.get("object_kind") or ""),
                             saves_result=bool(e.saves_result),
                             code_for=spec.get("code_for") if callable(spec.get("code_for")) else None,
                             installed=_installed(registry, e.source)))
        return out

    def entries(self) -> list[Entry]:
        out: dict[str, Entry] = {}
        for entry in self._shared():
            out.setdefault(entry.name, entry)
        for entry in self._own:
            out.setdefault(entry.name, entry)
        return list(out.values())

    def get(self, name: str) -> Entry | None:
        return next((e for e in self.entries() if e.name == name), None)

    def offered(self, plan_mode: bool, hidden: set[str] | None = None) -> list[Entry]:
        """这一轮给模型看哪些工具：计划模式下只给只读的（它看不到就不会去调）；动用资金的哪一档都不给。"""
        hidden = hidden or set()
        return [e for e in self.entries()
                if e.name not in hidden and "funds" not in e.effects
                and (not plan_mode or (not [x for x in e.effects if x != "read"] and not e.installed))]
