"""jiter.from_json 的纯 Python 实现（只给 iPhone 版用，见同目录上一级的 pyproject.toml）。

partial_mode 的含义和 jiter 一致：
  False / "off"        必须是完整的 JSON（交给标准库 json）
  True / "on"          允许在任意位置断开：没写完的字符串、数字、true/false/null 整个丢掉，已经完整的部分照常返回
  "trailing-strings"   同上，但没写完的字符串保留已经收到的部分
在 JSON 中途遇到不合法的字符时抛 ValueError（和 jiter 一样，anthropic SDK 靠它报"模型给的参数不是合法 JSON"）。
"""

from __future__ import annotations

import json
import re

__all__ = ["from_json"]
__version__ = "0.19.0+purepython"

_NUMBER = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?")
_NUMBERISH = re.compile(r"[-+0-9.eE]*")
_ESCAPES = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}
_NOTHING = object()


class _Cut(Exception):
    """输入在一个值的中途结束了。value 是这个值目前能用的部分（_NOTHING 表示一点都不能用）。"""

    def __init__(self, value=_NOTHING):
        super().__init__()
        self.value = value


class _Parser:
    def __init__(self, text: str, keep_strings: bool) -> None:
        self.s = text
        self.i = 0
        self.keep_strings = keep_strings

    def fail(self, what: str):
        raise ValueError(f"{what} at position {self.i}")

    def ws(self) -> bool:
        """跳过空白；返回是否已经到头。"""
        s, i = self.s, self.i
        while i < len(s) and s[i] in " \t\r\n":
            i += 1
        self.i = i
        return i >= len(s)

    def value(self):
        if self.ws():
            raise _Cut()
        c = self.s[self.i]
        if c == "{":
            return self.obj()
        if c == "[":
            return self.arr()
        if c == '"':
            return self.string()
        if c == "-" or c.isdigit():
            return self.number()
        for word, val in (("true", True), ("false", False), ("null", None)):
            if c == word[0]:
                rest = self.s[self.i:self.i + len(word)]
                if rest == word:
                    self.i += len(word)
                    return val
                if word.startswith(rest) and self.i + len(rest) == len(self.s):
                    raise _Cut()
                break
        self.fail("expected value")

    def number(self):
        m = _NUMBER.match(self.s, self.i)
        tail = _NUMBERISH.match(self.s, m.end() if m else self.i)
        if tail.end() == len(self.s) and (not m or tail.end() > m.end()):
            raise _Cut()                         # 比如 "1." "-" "1e"：数字还没写完
        if not m:
            self.fail("invalid number")
        self.i = m.end()
        text = m.group()
        return int(text) if text.lstrip("-").isdigit() else float(text)

    def string(self):
        s, i = self.s, self.i + 1
        out: list[str] = []
        while True:
            j = i
            while j < len(s) and s[j] not in '"\\' and s[j] >= " ":
                j += 1
            out.append(s[i:j])
            if j >= len(s):
                break
            c = s[j]
            if c == '"':
                self.i = j + 1
                return "".join(out)
            if c < " ":
                self.i = j
                self.fail("control character in string")
            if j + 1 >= len(s):
                break                            # 反斜杠后面断了
            e = s[j + 1]
            if e in _ESCAPES:
                out.append(_ESCAPES[e])
                i = j + 2
                continue
            if e != "u":
                self.i = j
                self.fail("invalid escape")
            code = s[j + 2:j + 6]
            if len(code) < 4:
                break                            # \u 后面断了
            if not re.fullmatch(r"[0-9a-fA-F]{4}", code):
                self.i = j
                self.fail("invalid unicode escape")
            n, i = int(code, 16), j + 6
            if 0xD800 <= n < 0xDC00:             # 代理对：后半个也要等到
                low = s[i:i + 6]
                if len(low) < 6 and "\\u".startswith(low[:2]):
                    break
                if re.fullmatch(r"\\u[dD][c-fC-F][0-9a-fA-F]{2}", low):
                    n = 0x10000 + ((n - 0xD800) << 10) + (int(low[2:], 16) - 0xDC00)
                    i += 6
            out.append(chr(n))
        raise _Cut("".join(out) if self.keep_strings else _NOTHING)

    def obj(self):
        self.i += 1
        result: dict = {}
        if self.ws():
            raise _Cut(result)
        if self.s[self.i] == "}":
            self.i += 1
            return result
        while True:
            if self.s[self.i] != '"':
                self.fail("key must be a string")
            try:
                key = self.string()
            except _Cut:
                raise _Cut(result) from None     # 键没写完：整个键值对都不要
            if self.ws():
                raise _Cut(result)
            if self.s[self.i] != ":":
                self.fail("expected `:`")
            self.i += 1
            try:
                result[key] = self.value()
            except _Cut as cut:
                if cut.value is not _NOTHING:
                    result[key] = cut.value
                raise _Cut(result) from None
            if self.ws():
                raise _Cut(result)
            c = self.s[self.i]
            self.i += 1
            if c == "}":
                return result
            if c != ",":
                self.i -= 1
                self.fail("expected `,` or `}`")
            if self.ws():
                raise _Cut(result)

    def arr(self):
        self.i += 1
        result: list = []
        if self.ws():
            raise _Cut(result)
        if self.s[self.i] == "]":
            self.i += 1
            return result
        while True:
            try:
                result.append(self.value())
            except _Cut as cut:
                if cut.value is not _NOTHING:
                    result.append(cut.value)
                raise _Cut(result) from None
            if self.ws():
                raise _Cut(result)
            c = self.s[self.i]
            self.i += 1
            if c == "]":
                return result
            if c != ",":
                self.i -= 1
                self.fail("expected `,` or `]`")
            if self.ws():
                raise _Cut(result)


def from_json(json_data, partial_mode=False, **_options):
    """把 JSON（bytes 或 str）解析成 Python 对象。其余参数（cache_mode 等）只影响性能，这里不需要，忽略。"""
    text = bytes(json_data).decode("utf-8") if isinstance(json_data, (bytes, bytearray, memoryview)) else str(json_data)
    mode = {False: "off", True: "on"}.get(partial_mode, partial_mode)
    if mode not in ("off", "on", "trailing-strings"):
        raise ValueError(f"Invalid partial mode: {partial_mode!r}")
    if mode == "off":
        return json.loads(text)
    parser = _Parser(text, keep_strings=mode == "trailing-strings")
    try:
        return parser.value()                    # 完整的值后面多出来的内容不管（jiter 也是这样）
    except _Cut as cut:
        if cut.value is _NOTHING:
            raise ValueError("EOF while parsing a value") from None
        return cut.value
