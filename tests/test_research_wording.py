"""量化研究模块里所有写给人看的字（说明、提示、报错、笔记本里的显示）都守"不荐股"的用词规矩：逐个字符串检查源码。
规矩和 tests/test_tools_screen_signals.py 一样：不出现这几个词；"推荐"前面只能是"不是""不当"。"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / "stockagent"
FILES = sorted((ROOT / "server" / "research").glob("*.py"))
BANNED = ("建议买入", "建议卖出", "目标价", "必涨", "稳赚")


def no_recommending(text: str) -> None:
    assert not [w for w in BANNED if w in text], text
    assert all(m.start() >= 2 and text[m.start() - 2:m.start()] in ("不是", "不当") for m in re.finditer("推荐", text)), text


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_no_recommending_words(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            no_recommending(node.value)
        elif isinstance(node, ast.JoinedStr):
            no_recommending("".join(v.value for v in node.values if isinstance(v, ast.Constant)))


def test_the_rule_itself():
    no_recommending("不是推荐，也不代表以后")
    with pytest.raises(AssertionError):
        no_recommending("值得推荐")
    with pytest.raises(AssertionError):
        no_recommending("目标价 10 元")
