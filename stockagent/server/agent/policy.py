"""权限档：一次工具调用是直接做、先问用户，还是不许做。

按工具目录里的副作用标签（effects）判定，判定顺序参考 TalyxTerminal 的 Agent（Apache-2.0，
`modules/agent/backend/service.py` 的 decision 和 `permissions.py`；只取做法，没有搬代码），跑代码那一条不照它（见 7）：

1. 只读的（effects 里只有 read）：直接做；
2. 动用资金（funds）：一律不做，哪一档都一样——这个项目没有任何交易能力，目录里留着这个标签的定义，没有工具用它
   （Talyx 自己也不下真实订单，方案 8.6）；
3. 计划模式：凡是会改东西、删东西、跑代码、往外发的，一律不许做（计划模式只查不改）；
4. 完全：直接做，包括不问就跑代码、不问就删除；
5. 用户在这段对话里点过"这次对话都允许"的同一种操作：直接做——**删除和跑代码除外**，这两样每次都问；
6. 只读档：先问（改动、删除、运行代码、向外发送之前都问）；
7. 自动档：跑代码（code）每次都问；删除要问（这段对话自己刚建的东西除外）；其余直接做，包括向外发送。
   跑代码这一条是 leader 12-09 定的（方案 8.10）：助手会读快讯、网页、文件，默认档里不问就跑，等于外来的一段文字
   就能以用户的身份在这台电脑上跑任意代码，没有沙箱。Talyx 的自动档是直接跑的；想要那样，用户自己切到"完全"档。

认不出的副作用标签按删除对待（每次都问）：宁可多问一句。
"""

from __future__ import annotations

from typing import Iterable

LEVELS = ("read_only", "auto", "full")
DEFAULT_LEVEL = "auto"          # 和以前一样：改自选股不用先问；删除要问
LEVEL_INFO = {
    "read_only": {"label": "只读", "hint": "改动本机数据、删除、运行代码、向外发送之前都先问你"},
    "auto": {"label": "自动", "hint": "运行代码、删除之前先问你（删这段对话自己刚建的东西不问），其余直接做，包括向外发送"},
    "full": {"label": "完全", "hint": "什么都不问，包括不问就运行代码、不问就删除。只在你清楚它要做什么的时候用"},
}
EFFECTS = ("read", "write", "delete", "code", "external", "funds")     # 和工具目录（server/agent_api/catalog.py）一致
EFFECT_INFO = {
    "read": "只读",
    "write": "改动本机数据",
    "delete": "删除",
    "code": "运行代码",
    "external": "向外发送",
    "funds": "动用资金",
}
ASKED_EVERY_TIME = {"delete", "funds", "code"}   # "这次对话都允许"不覆盖它们
FUNDS_REFUSED = "这个软件没有任何交易能力，动用资金的操作一律不做。"


def risks(effects: Iterable[str]) -> list[str]:
    """除了读以外的副作用，排好序。认不出的标签原样留着（按删除对待）。"""
    return sorted({str(e) for e in effects or ()} - {"read"})


def rememberable(risk: Iterable[str]) -> bool:
    """能不能"这次对话都允许"：带删除、跑代码（或认不出的标签）的不行。"""
    found = set(risk)
    return not (found & ASKED_EVERY_TIME) and found <= set(EFFECTS)


def decide(level: str, plan_mode: bool, effects: Iterable[str], *, allowed: bool = False,
           created_here: bool = False) -> str:
    """返回 run / ask / refuse。allowed：这段对话里对这种操作点过"都允许"；created_here：要删的东西是这段对话自己建的。"""
    risk = risks(effects)
    if not risk:
        return "run"
    if "funds" in risk or plan_mode:
        return "refuse"
    if level == "full":
        return "run"
    if allowed and rememberable(risk):
        return "run"
    if level not in ("auto",):           # 只读档，以及认不出的档位：先问
        return "ask"
    if "code" in risk:                   # 自动档跑代码也每次问，"这段对话自己建的"那条例外不适用（方案 8.10）
        return "ask"
    unknown = set(risk) - set(EFFECTS)
    if unknown or "delete" in risk:
        return "run" if created_here and not unknown else "ask"
    return "run"


def normalize_level(value: object) -> str:
    return value if value in LEVELS else DEFAULT_LEVEL


def stricter(new: str, old: str) -> bool:
    return LEVELS.index(normalize_level(new)) < LEVELS.index(normalize_level(old))


def describe_risks(risk: Iterable[str]) -> str:
    return "、".join(EFFECT_INFO.get(r, r) for r in risk) or "只读"
