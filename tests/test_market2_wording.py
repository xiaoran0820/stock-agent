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


# 看板页（js/market2/）里写给人看的字：把脚本里的字符串（引号、模板字符串的固定部分）逐个取出来检查，注释不算。
JS_FILES = sorted((ROOT / "web" / "js" / "market2").glob("*.js"))


def js_strings(src: str) -> list[str]:
    """脚本里的字符串字面量。跳过 // 和 /* */ 注释；模板字符串里 ${…} 的表达式换成一个占位符，不算进字里。"""
    out, i, n = [], 0, len(src)
    while i < n:
        if src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j < 0 else j
            continue
        if src.startswith("/*", i):
            j = src.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        quote = src[i]
        if quote in "\"'`":
            j, buf = i + 1, []
            while j < n and src[j] != quote:
                if src[j] == "\\":
                    buf.append(src[j:j + 2])
                    j += 2
                elif quote == "`" and src.startswith("${", j):
                    depth, j = 1, j + 2
                    while j < n and depth:
                        depth += {"{": 1, "}": -1}.get(src[j], 0)
                        j += 1
                    buf.append("\x00")
                else:
                    buf.append(src[j])
                    j += 1
            out.append("".join(buf))
            i = j + 1
            continue
        i += 1
    return out


def test_js_string_reader_sees_strings_not_comments():
    src = ('// 注释里的 "建议买入" 不算\nconst a = "看板";\n/* "目标价" 也不算 */\n'
           'const b = `共 ${n} 只，${x ? "{" : "}"}不是推荐`;\nconst u = "http://www.w3.org/2000/svg";\n')
    assert js_strings(src) == ["看板", "共 \x00 只，\x00不是推荐", "http://www.w3.org/2000/svg"]


@pytest.mark.parametrize("path", JS_FILES, ids=lambda p: p.name)
def test_board_page_has_no_recommending_words(path):
    strings = js_strings(path.read_text(encoding="utf-8"))
    assert strings, path
    for s in strings:
        no_recommending(s)
