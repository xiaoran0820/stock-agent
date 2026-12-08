"""值怎么过进程边界：一行 JSON 的头 + 若干段原始字节。服务和工作进程用同一份。

为什么不用 pickle：服务这边解 pickle，等于在服务进程里执行工作进程给的代码——用户代码返回一个带 `__reduce__`
的对象，就能在服务进程里做任何事，"工作进程崩了不连累服务"也就不成立了。这里的解码只构造数据（数、字符串、
日期、numpy 数组、pandas 表），不调用任何用户定义的东西；numpy 数组只接受不含 Python 对象的 dtype
（object 数组的原始字节里是指针，从字节还原等于让对方决定指针指向哪里），object 数组逐个元素编码。

帧：`{"type": …, …, "bufs": [n1, n2, …]}\n` 后面紧跟 n1 + n2 + … 个字节。编码后的值里 `{"b": i}` 指第 i 段字节。
编码后的值里只有 JSON 的基本类型；凡是 JSON 对象都带 `"$t"`（类型标签），解码按标签来，不认识的标签报错。

只用标准库；numpy、pandas 在真碰到这类值时才 import（工作进程启动要快，一次性跑一段代码的开销主要在这里）。
支持哪些类型，见 docs/tx-runtime-notes.md 第 3 节。
"""

from __future__ import annotations

import datetime
import decimal
import json
import math

MAX_FRAME = 256 * 1024 * 1024          # 一帧里原始字节的总量
MAX_HEADER = 64 * 1024 * 1024          # 一帧的 JSON 头
MAX_ITEMS = 100_000                    # object 数组、MultiIndex 逐个编码时最多几个
MAX_DEPTH = 64
REPR_LIMIT = 2000

# numpy 的 dtype 种类里，按原始字节传是安全的：布尔、整数、无符号整数、浮点、复数、时间差、日期时间、定长字节串、定长字符串
SAFE_KINDS = frozenset("biufcmMSU")


class CodecError(ValueError):
    """编不了或者解不了。消息是给人看的中文。"""


class Unrepresentable:
    """过不了进程边界的对象：只带回类型名和 repr 的前一段，知道是什么，拿不回对象本身。"""

    __slots__ = ("type", "text")

    def __init__(self, type_name: str, text: str) -> None:
        self.type = type_name
        self.text = text

    def __repr__(self) -> str:
        return f"<{self.type}: {self.text}>"

    def __eq__(self, other) -> bool:
        return isinstance(other, Unrepresentable) and (self.type, self.text) == (other.type, other.text)

    def __hash__(self) -> int:
        return hash((self.type, self.text))


def type_name(value) -> str:
    t = type(value)
    module = t.__module__ or ""
    return t.__qualname__ if module in ("builtins", "__main__") else f"{module}.{t.__qualname__}"


def safe_repr(value, limit: int = REPR_LIMIT) -> str:
    """repr 的前 limit 个字；repr 自己出错时说明出了什么错，不往外抛。"""
    try:
        text = repr(value)
    except Exception as exc:                                    # noqa: BLE001 —— 用户对象的 __repr__ 什么都可能抛
        text = f"<repr 出错：{type(exc).__name__}: {exc}>"
    if not isinstance(text, str):
        text = str(text)
    return text if len(text) <= limit else text[:limit] + "…"


def _nonfinite(x: float) -> str:
    return "nan" if math.isnan(x) else ("inf" if x > 0 else "-inf")


# ------------------------------------------------------------------ 编码 ----
class _Encoder:
    def __init__(self, bufs: list, strict: bool) -> None:
        self.bufs = bufs
        self.size = sum(len(b) for b in bufs)
        self.strict = strict

    def buf(self, data) -> int:
        self.size += len(data)
        if self.size > MAX_FRAME:
            raise CodecError(f"数据太大：一次最多传 {MAX_FRAME // 2 ** 20} MB")
        self.bufs.append(data)
        return len(self.bufs) - 1

    def other(self, value):
        if self.strict:
            raise CodecError(f"这个类型过不了进程边界：{type_name(value)}（能传的类型见 docs/tx-runtime-notes.md 第 3 节）")
        return {"$t": "repr", "type": type_name(value), "v": safe_repr(value)}

    def enc(self, v, depth: int = 0):
        if depth > MAX_DEPTH:
            raise CodecError(f"嵌套太深（超过 {MAX_DEPTH} 层）")
        if v is None or v is True or v is False:
            return v
        t = type(v)
        if t is str or t is int:
            return v
        if t is float:
            return v if math.isfinite(v) else {"$t": "float", "v": _nonfinite(v)}
        module = t.__module__ or ""
        if module.startswith("numpy"):
            return self.numpy(v, depth)
        if module.startswith("pandas"):
            return self.pandas(v, depth)
        if isinstance(v, bool):
            return bool(v)
        if isinstance(v, str):
            return str(v)
        if isinstance(v, int):
            return int(v)
        if isinstance(v, float):
            return self.enc(float(v), depth)
        if isinstance(v, complex):
            return {"$t": "complex", "v": [self.enc(float(v.real)), self.enc(float(v.imag))]}
        if isinstance(v, (bytes, bytearray, memoryview)):
            return {"$t": "bytes", "b": self.buf(bytes(v))}
        if isinstance(v, list):
            return [self.enc(x, depth + 1) for x in v]
        if isinstance(v, tuple):
            return {"$t": "tuple", "v": [self.enc(x, depth + 1) for x in v]}
        if isinstance(v, (set, frozenset)):
            return {"$t": "frozenset" if isinstance(v, frozenset) else "set", "v": [self.enc(x, depth + 1) for x in v]}
        if isinstance(v, dict):
            keys, values = [], []
            for key, value in v.items():
                keys.append(self.enc(key, depth + 1))
                values.append(self.enc(value, depth + 1))
            return {"$t": "dict", "k": keys, "v": values}
        if isinstance(v, datetime.datetime):
            return {"$t": "datetime", "v": v.isoformat()}
        if isinstance(v, datetime.date):
            return {"$t": "date", "v": v.isoformat()}
        if isinstance(v, datetime.time):
            return {"$t": "time", "v": v.isoformat()}
        if isinstance(v, datetime.timedelta):
            return {"$t": "timedelta", "v": [v.days, v.seconds, v.microseconds]}
        if isinstance(v, decimal.Decimal):
            return {"$t": "decimal", "v": str(v)}
        if isinstance(v, Unrepresentable):
            return {"$t": "repr", "type": v.type, "v": v.text}
        return self.other(v)

    # numpy ------------------------------------------------------------------
    def numpy(self, v, depth: int):
        import numpy as np

        if isinstance(v, np.ndarray):
            return self.array(v, depth)
        if isinstance(v, (np.datetime64, np.timedelta64)):
            return {"$t": "npscalar", "a": self.array(np.asarray(v), depth)}
        if isinstance(v, (np.bool_, np.integer, np.floating, np.complexfloating, np.str_, np.bytes_)):
            return self.enc(v.item(), depth)
        return self.other(v)

    def array(self, a, depth: int):
        import numpy as np

        dt = a.dtype
        if dt.kind in SAFE_KINDS and dt.fields is None and dt.subdtype is None and not dt.hasobject:
            arr = a if a.flags["C_CONTIGUOUS"] else np.ascontiguousarray(a)    # ascontiguousarray 会把 0 维的变成 1 维
            return {"$t": "nd", "d": arr.dtype.str, "s": [int(n) for n in a.shape], "b": self.buf(arr.tobytes())}
        if dt.kind == "O":
            if a.size > MAX_ITEMS:
                if self.strict:
                    raise CodecError(f"object 数组太大：最多 {MAX_ITEMS} 个元素（数值数组没有这个限制）")
                return self.other(a)
            return {"$t": "ndo", "s": [int(n) for n in a.shape], "v": [self.enc(x, depth + 1) for x in a.ravel(order="C")]}
        return self.other(a)

    # pandas -----------------------------------------------------------------
    def pandas(self, v, depth: int):
        import pandas as pd

        if isinstance(v, pd.DataFrame):
            return {"$t": "frame", "index": self.index(v.index, depth), "columns": self.index(v.columns, depth),
                    "data": [self.column(v.iloc[:, i], depth) for i in range(v.shape[1])]}
        if isinstance(v, pd.Series):
            return {"$t": "series", "name": self.enc(v.name, depth + 1), "index": self.index(v.index, depth),
                    **self.column(v, depth)}
        if isinstance(v, pd.Index):
            return self.index(v, depth)
        if v is pd.NaT:
            return {"$t": "nat"}
        if v is pd.NA:
            return {"$t": "na"}
        if isinstance(v, pd.Timestamp):
            return {"$t": "ts", "v": v.isoformat(), "tz": str(v.tz) if v.tz is not None else None}
        if isinstance(v, pd.Timedelta):
            return {"$t": "td", "v": int(v.value)}
        return self.other(v)

    def column(self, s, depth: int) -> dict:
        """一列（Series 的值）：普通 dtype 按原始字节；带时区的日期时间存成 UTC + 时区名；可空整数、字符串、分类按元素。"""
        import numpy as np
        import pandas as pd

        dtype = s.dtype
        out: dict = {}
        if isinstance(dtype, pd.DatetimeTZDtype):
            values = s.dt.tz_convert("UTC").dt.tz_localize(None).to_numpy()
            out["tz"] = str(dtype.tz)
        elif isinstance(dtype, np.dtype) and dtype.kind in SAFE_KINDS:
            values = s.to_numpy()
        else:
            values = s.to_numpy(dtype=object)
        out["values"] = self.array(values, depth + 1)
        return out

    def index(self, idx, depth: int):
        import numpy as np
        import pandas as pd

        if isinstance(idx, pd.RangeIndex):
            return {"$t": "range", "start": int(idx.start), "stop": int(idx.stop), "step": int(idx.step),
                    "name": self.enc(idx.name, depth + 1)}
        if isinstance(idx, pd.MultiIndex):
            if len(idx) > MAX_ITEMS:
                raise CodecError(f"MultiIndex 太长：最多 {MAX_ITEMS} 行")
            return {"$t": "multi", "names": [self.enc(n, depth + 1) for n in idx.names],
                    "v": [self.enc(tuple(t), depth + 1) for t in idx]}
        out = {"$t": "index", "name": self.enc(idx.name, depth + 1)}
        if isinstance(idx, pd.DatetimeIndex) and idx.tz is not None:
            out["tz"] = str(idx.tz)
            values = idx.tz_convert("UTC").tz_localize(None).to_numpy()
        elif isinstance(idx.dtype, np.dtype) and idx.dtype.kind in SAFE_KINDS:
            values = idx.to_numpy()
        else:
            values = idx.to_numpy(dtype=object)
        out["values"] = self.array(values, depth + 1)
        return out


def encode(value, bufs: list | None = None, *, strict: bool = False):
    """返回 (可以 JSON 化的结构, 原始字节的列表)。传了 bufs 就往里追加（一帧里放好几个值时共用）。

    strict=True：遇到不认识的类型就报错（服务把输入交给工作进程时用，调用方该知道）；
    否则换成 Unrepresentable（工作进程交回结果时用，知道是什么总比整个失败强）。"""
    bufs = [] if bufs is None else bufs
    return _Encoder(bufs, strict).enc(value), bufs


# ------------------------------------------------------------------ 解码 ----
class _Decoder:
    def __init__(self, bufs) -> None:
        self.bufs = bufs

    def buf(self, i):
        if not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < len(self.bufs):
            raise CodecError("数据里引用了不存在的字节段")
        return self.bufs[i]

    def dec(self, o, depth: int = 0):
        if depth > MAX_DEPTH:
            raise CodecError(f"嵌套太深（超过 {MAX_DEPTH} 层）")
        if o is None or isinstance(o, (bool, int, float, str)):
            return o
        if isinstance(o, list):
            return [self.dec(x, depth + 1) for x in o]
        if not isinstance(o, dict):
            raise CodecError("数据格式不对")
        tag = o.get("$t")
        handler = _HANDLERS.get(tag) if isinstance(tag, str) else None
        if handler is None:
            raise CodecError(f"不认识的类型标签：{str(tag)[:40]}")
        try:
            return handler(self, o, depth)
        except CodecError:
            raise
        except (KeyError, TypeError, ValueError, OverflowError, IndexError) as exc:
            raise CodecError(f"数据格式不对（{tag}）：{exc}") from None

    def items(self, o, depth):
        v = o["v"]
        if not isinstance(v, list):
            raise CodecError("数据格式不对")
        return [self.dec(x, depth + 1) for x in v]

    # 各类型 -----------------------------------------------------------------
    def t_float(self, o, depth):
        return {"nan": math.nan, "inf": math.inf, "-inf": -math.inf}[o["v"]]

    def t_complex(self, o, depth):
        re_, im = self.items(o, depth)
        return complex(float(re_), float(im))

    def t_bytes(self, o, depth):
        return bytes(self.buf(o["b"]))

    def t_tuple(self, o, depth):
        return tuple(self.items(o, depth))

    def t_set(self, o, depth):
        return set(self.items(o, depth))

    def t_frozenset(self, o, depth):
        return frozenset(self.items(o, depth))

    def t_dict(self, o, depth):
        keys, values = o["k"], o["v"]
        if not (isinstance(keys, list) and isinstance(values, list) and len(keys) == len(values)):
            raise CodecError("数据格式不对（dict）")
        return {self.dec(k, depth + 1): self.dec(v, depth + 1) for k, v in zip(keys, values)}

    def t_datetime(self, o, depth):
        return datetime.datetime.fromisoformat(str(o["v"]))

    def t_date(self, o, depth):
        return datetime.date.fromisoformat(str(o["v"]))

    def t_time(self, o, depth):
        return datetime.time.fromisoformat(str(o["v"]))

    def t_timedelta(self, o, depth):
        days, seconds, micro = (int(x) for x in o["v"])
        return datetime.timedelta(days=days, seconds=seconds, microseconds=micro)

    def t_decimal(self, o, depth):
        return decimal.Decimal(str(o["v"]))

    def t_repr(self, o, depth):
        return Unrepresentable(str(o["type"])[:200], str(o["v"])[:REPR_LIMIT + 1])

    def t_nd(self, o, depth):
        import numpy as np

        try:
            dt = np.dtype(str(o["d"]))
        except TypeError:
            raise CodecError("不认识的数组类型") from None
        if dt.kind not in SAFE_KINDS or dt.hasobject or dt.fields is not None or dt.subdtype is not None:
            raise CodecError(f"不接受这种数组类型：{dt}")
        shape = tuple(int(n) for n in o["s"])
        if any(n < 0 for n in shape):
            raise CodecError("数组的形状不对")
        count = math.prod(shape)
        raw = self.buf(o["b"])
        if len(raw) != count * dt.itemsize:
            raise CodecError("数组的字节数和形状对不上")
        if dt.itemsize == 0 or count == 0:
            return np.zeros(shape, dtype=dt)
        if isinstance(raw, bytearray):                          # 读帧时给的是 bytearray：直接用，不再复制，数组可写
            return np.frombuffer(raw, dtype=dt).reshape(shape)
        return np.frombuffer(raw, dtype=dt).reshape(shape).copy()

    def t_ndo(self, o, depth):
        import numpy as np

        shape = tuple(int(n) for n in o["s"])
        values = o["v"]
        if any(n < 0 for n in shape) or not isinstance(values, list) or len(values) != math.prod(shape):
            raise CodecError("object 数组的形状不对")
        if len(values) > MAX_ITEMS:
            raise CodecError(f"object 数组太大：最多 {MAX_ITEMS} 个元素")
        out = np.empty(len(values), dtype=object)
        for i, item in enumerate(values):
            out[i] = self.dec(item, depth + 1)
        return out.reshape(shape)

    def t_npscalar(self, o, depth):
        arr = self.dec(o["a"], depth + 1)
        if getattr(arr, "shape", None) != ():
            raise CodecError("数据格式不对（numpy 标量）")
        return arr[()]

    def column(self, o, depth):
        import pandas as pd

        values = self.dec(o["values"], depth + 1)
        if o.get("tz"):
            return pd.DatetimeIndex(values).tz_localize("UTC").tz_convert(str(o["tz"]))
        return values

    def t_series(self, o, depth):
        import pandas as pd

        index = self.dec(o["index"], depth + 1)
        values = self.column(o, depth)
        return pd.Series(values, index=index, name=self.dec(o.get("name"), depth + 1))

    def t_frame(self, o, depth):
        import pandas as pd

        index = self.dec(o["index"], depth + 1)
        columns = self.dec(o["columns"], depth + 1)
        data = o["data"]
        if not isinstance(data, list) or len(data) != len(columns):
            raise CodecError("表的列数对不上")
        if not data:
            return pd.DataFrame(index=index, columns=columns)
        frame = pd.DataFrame({i: self.column(c, depth) for i, c in enumerate(data)}, index=index)
        frame.columns = columns
        return frame

    def t_index(self, o, depth):
        import pandas as pd

        values = self.dec(o["values"], depth + 1)
        name = self.dec(o.get("name"), depth + 1)
        if o.get("tz"):
            return pd.DatetimeIndex(values, name=name).tz_localize("UTC").tz_convert(str(o["tz"]))
        return pd.Index(values, name=name)

    def t_range(self, o, depth):
        import pandas as pd

        return pd.RangeIndex(int(o["start"]), int(o["stop"]), int(o["step"]), name=self.dec(o.get("name"), depth + 1))

    def t_multi(self, o, depth):
        import pandas as pd

        names = [self.dec(n, depth + 1) for n in o["names"]]
        tuples = self.items(o, depth)
        if not tuples:
            return pd.MultiIndex.from_arrays([[] for _ in names], names=names)
        return pd.MultiIndex.from_tuples(tuples, names=names)

    def t_nat(self, o, depth):
        import pandas as pd

        return pd.NaT

    def t_na(self, o, depth):
        import pandas as pd

        return pd.NA

    def t_ts(self, o, depth):
        import pandas as pd

        stamp = pd.Timestamp(str(o["v"]))
        tz = o.get("tz")
        return stamp.tz_convert(str(tz)) if tz and stamp.tz is not None else stamp

    def t_td(self, o, depth):
        import pandas as pd

        return pd.Timedelta(int(o["v"]), unit="ns")


_HANDLERS = {name[2:]: getattr(_Decoder, name) for name in dir(_Decoder) if name.startswith("t_")}


def decode(obj, bufs=()):
    """encode 的反过程。只构造数据，不执行任何代码；格式不对抛 CodecError。"""
    return _Decoder(list(bufs)).dec(obj)


# ------------------------------------------------------------------ 帧 ----
def write_frame(stream, header: dict, bufs=()) -> None:
    head = dict(header)
    head["bufs"] = [len(b) for b in bufs]
    data = json.dumps(head, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(data) > MAX_HEADER:
        raise CodecError("消息头太大")
    stream.write(data + b"\n")
    for b in bufs:
        stream.write(b)
    stream.flush()


def read_frame(stream):
    """读一帧，返回 (头, [bytearray…])；对方关了管道返回 None。"""
    line = stream.readline(MAX_HEADER + 1)
    if not line:
        return None
    if not line.endswith(b"\n"):
        raise CodecError("消息头太长或者被截断")
    try:
        head = json.loads(line)
    except ValueError:
        raise CodecError("消息头不是 JSON") from None
    if not isinstance(head, dict):
        raise CodecError("消息头不对")
    sizes = head.pop("bufs", [])
    if not isinstance(sizes, list) or not all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in sizes):
        raise CodecError("消息头里的长度不对")
    if sum(sizes) > MAX_FRAME:
        raise CodecError("数据太大")
    return head, [_read_exact(stream, n) for n in sizes]


def _read_exact(stream, n: int) -> bytearray:
    out = bytearray(n)
    view = memoryview(out)
    got = 0
    while got < n:
        k = stream.readinto(view[got:])
        if not k:
            raise CodecError("消息被截断（对方退出了？）")
        got += k
    return out
