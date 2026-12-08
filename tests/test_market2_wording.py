"""行情模块里所有写给人看的字（说明、提示、工具描述、报错）都守"不荐股"的用词规矩：逐个字符串检查源码。"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from .test_market2_fakes import no_recommending

ROOT = Path(__file__).resolve().parents[1] / "stockagent"
FILES = sorted((ROOT / "server" / "market").glob("*.py")) + \
    [ROOT / "data" / f"{n}.py" for n in ("health", "sina", "eastmoney", "nasdaq", "wscn", "crypto")]


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_no_recommending_words(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            no_recommending(node.value)
        elif isinstance(node, ast.JoinedStr):
            no_recommending("".join(v.value for v in node.values if isinstance(v, ast.Constant)))
