"""iPhone 版用的纯 Python jiter 替身（packaging/ios/jiter-shim）：拿真的 jiter 逐个前缀对照。

流式接收工具参数时，anthropic SDK 每收到一段就用 from_json(..., partial_mode=...) 解析一次"写了一半"的 JSON；
替身要在每一个前缀上和 jiter 给出一样的结果，否则 iPhone 上调用工具的参数会不对。
"""

from __future__ import annotations

import importlib.util
import json

import jiter
import pytest

from stockagent.config import BASE_DIR

_spec = importlib.util.spec_from_file_location("jiter_shim", BASE_DIR / "packaging" / "ios" / "jiter-shim" / "jiter" / "__init__.py")
shim = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(shim)

DOCS = [
    {"symbol": "600519.SH", "strategy": "ma_cross", "params": {"fast": 5, "slow": 20}, "start": "2023-01-01"},
    {"query": "贵州茅台 最新 新闻", "limit": 10, "markets": ["CN", "HK"]},
    {"variants": [{"strategy": "macd"}, {"strategy": "rsi", "params": {"period": 14, "upper": 70.5}}],
     "symbols": ["AAPL.US", "NVDA.US"], "years": 3},
    {"text": 'line1\nline2 "quoted" \\ back é 😀 \t end', "x": -1.5e-3, "big": 12345678901234567890,
     "flag": True, "off": False, "none": None, "empty": [], "obj": {}, "neg": -7, "zero": 0},
    [1, 2.5, -3, True, False, None, "s", [], {}, [[1, [2]], {"a": [3]}]],
    "just a string",
    -42.125,
]


def outcome(fn, data, mode):
    try:
        return ("ok", fn(data, partial_mode=mode))
    except ValueError:
        return ("error", None)


@pytest.mark.parametrize("mode", [True, "trailing-strings"])
@pytest.mark.parametrize("dumps", [lambda d: json.dumps(d, ensure_ascii=False), json.dumps,
                                   lambda d: json.dumps(d, ensure_ascii=False, indent=2)])
def test_every_prefix_matches_jiter(mode, dumps):
    for doc in DOCS:
        text = dumps(doc)
        for k in range(len(text) + 1):
            data = text[:k].encode("utf-8")              # SDK 拼的是一段段完整字符的 UTF-8
            assert outcome(shim.from_json, data, mode) == outcome(jiter.from_json, data, mode), (mode, text[:k])


def test_complete_documents_and_modes():
    for doc in DOCS:
        data = json.dumps(doc, ensure_ascii=False).encode("utf-8")
        assert shim.from_json(data) == jiter.from_json(data) == doc
        assert shim.from_json(data, partial_mode="off") == doc
    assert shim.from_json('{"a": 1}') == {"a": 1}                   # str 也收
    with pytest.raises(ValueError):
        shim.from_json(b'{"a": 1', partial_mode=False)              # 不允许断开时，没写完就是错
    with pytest.raises(ValueError):
        shim.from_json(b"{}", partial_mode="sometimes")


@pytest.mark.parametrize("bad", [b'{"a" 1}', b'{"a": x}', b'{a: 1}', b'{"a": "x\\q"}', b'{"a": "x\x01"}',
                                 b'{"a": 01, "b": 2}', b'', b'  '])
def test_invalid_json_is_an_error_like_jiter(bad):
    with pytest.raises(ValueError):
        jiter.from_json(bad, partial_mode=True)
    with pytest.raises(ValueError):
        shim.from_json(bad, partial_mode=True)
