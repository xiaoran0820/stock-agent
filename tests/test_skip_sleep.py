"""跳过重试前的等待（tests/conftest.py 的 skip_sleep）：只有点了名的模块不等，别处照常；没有测试再把 sleep 整个换掉。

来历在 conftest 那一节：以前六处测试把全进程的 time.sleep 换成了空操作，2026-12-20 在 Windows 上因此挂过一条。
"""

from __future__ import annotations

import re
import time
import types
from pathlib import Path

import pytest

from .conftest import skip_sleep

NAP = "import time\n\n\ndef nap(seconds):\n    time.sleep(seconds)\n"


def module(name: str) -> types.ModuleType:
    """现造一个模块，里面有个会调 time.sleep 的函数。"""
    made = types.ModuleType(name)
    exec(NAP, made.__dict__)
    return made


def took(call) -> float:
    start = time.perf_counter()
    call()
    return time.perf_counter() - start


def test_only_the_named_modules_skip_their_sleep(monkeypatch):
    named, inner, other, lookalike = module("pkg"), module("pkg.inner"), module("elsewhere"), module("pkgs")
    skip_sleep(monkeypatch, named)
    assert took(lambda: named.nap(5)) < 1 and took(lambda: inner.nap(5)) < 1     # 点了名的和它的子模块：不等
    assert took(lambda: other.nap(0.05)) >= 0.04                                 # 别的模块照常等
    assert took(lambda: lookalike.nap(0.05)) >= 0.04                             # 名字只是开头一样的不算
    assert took(lambda: time.sleep(0.05)) >= 0.04                                # 测试自己的等待也照常


def test_a_second_call_adds_to_the_first(monkeypatch):
    first, second = module("first"), module("second")
    skip_sleep(monkeypatch, first)
    skip_sleep(monkeypatch, second)
    assert took(lambda: first.nap(5)) < 1 and took(lambda: second.nap(5)) < 1
    assert took(lambda: time.sleep(0.05)) >= 0.04


def test_sleep_is_put_back_afterwards():
    before = time.sleep
    with pytest.MonkeyPatch.context() as patch:
        skip_sleep(patch, module("pkg"))
        assert time.sleep is not before
    assert time.sleep is before


def test_no_test_replaces_sleep_for_everyone():
    """monkeypatch.setattr(某模块.time, "sleep", ...) 换掉的是全进程的 time.sleep：等待循环变成空转，该等的测试不等了。"""
    direct = re.compile(r"""\btime\s*,\s*["']sleep["']|["'][\w.]*\btime\.sleep["']""")
    found = []
    for path in sorted(Path(__file__).parent.glob("*.py")):
        if path.name in ("conftest.py", Path(__file__).name):
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if direct.search(line):
                found.append(f"{path.name}:{number}")
    assert not found, f"这些地方直接换掉了 time.sleep，改用 tests/conftest.py 的 skip_sleep：{'、'.join(found)}"
