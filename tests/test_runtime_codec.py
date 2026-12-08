"""运行环境：值怎么过进程边界（server/runtime/codec.py）。

编码再解码要原样回来（经过真的帧，不只是内存里转一圈）；解码只构造数据、不执行任何代码：
不认识的标签、object 数组的原始字节、字节数对不上、引用不存在的字节段，一律报错。
"""

from __future__ import annotations

import datetime as dt
import decimal
import io
import json
import math

import numpy as np
import pandas as pd
import pytest

from stockagent.server.runtime import codec


def roundtrip(value, strict: bool = False):
    obj, bufs = codec.encode(value, strict=strict)
    stream = io.BytesIO()
    codec.write_frame(stream, {"type": "t", "v": obj}, bufs)
    stream.seek(0)
    head, got = codec.read_frame(stream)
    assert codec.read_frame(stream) is None                      # 读完了就是结尾
    return codec.decode(head["v"], got)


SHANGHAI = dt.timezone(dt.timedelta(hours=8))


@pytest.mark.parametrize("value", [
    None, True, False, 0, -5, 2 ** 70, 1.5, "中文 text", b"\x00\xff", bytearray(b"ab"),
    [1, [2, "a"], {"k": None}], (1, (2, 3)), {1, 2}, frozenset({3}), {"a": 1, (1, 2): "tuple key", 3: None},
    dt.date(2026, 12, 8), dt.datetime(2026, 12, 8, 9, 30, tzinfo=SHANGHAI), dt.datetime(2026, 12, 8, 9, 30, 1, 5),
    dt.time(9, 30), dt.timedelta(days=-1, seconds=3, microseconds=7), decimal.Decimal("1.10"), complex(1, -2),
])
def test_plain_values_come_back_the_same(value):
    back = roundtrip(value)
    assert back == value
    assert type(back) is (bytes if isinstance(value, bytearray) else type(value))


def test_non_finite_floats():
    back = roundtrip([math.nan, math.inf, -math.inf, 0.1])
    assert math.isnan(back[0]) and back[1] == math.inf and back[2] == -math.inf and back[3] == 0.1


@pytest.mark.parametrize("array", [
    np.arange(10, dtype=np.int64), np.linspace(0, 1, 7, dtype=np.float32), np.array([True, False]),
    np.array(["2026-01-01", "NaT"], dtype="datetime64[ns]"), np.array([1, 2], dtype="timedelta64[s]"),
    np.array(["ab", "中文"]), np.array([b"x", b"yz"]), np.zeros((0, 3)), np.array(5),
    np.arange(12, dtype=">i4").reshape(3, 4)[:, ::2],            # 大端、不连续的切片
    np.array([1 + 2j, 3j]), np.arange(24, dtype=np.uint8).reshape(2, 3, 4),
])
def test_numpy_arrays_keep_dtype_and_shape(array):
    back = roundtrip(array)
    assert back.dtype == array.dtype and back.shape == array.shape
    np.testing.assert_array_equal(back, array)


def test_numpy_scalars_become_python_values_but_dates_stay_numpy():
    assert type(roundtrip(np.int64(3))) is int and type(roundtrip(np.float32(1.5))) is float
    assert type(roundtrip(np.bool_(True))) is bool
    assert roundtrip(np.datetime64("2026-01-02")) == np.datetime64("2026-01-02")
    assert roundtrip(np.timedelta64(5, "m")) == np.timedelta64(5, "m")


def test_object_arrays_go_element_by_element():
    back = roundtrip(np.array([1, "a", None, dt.date(2026, 1, 1)], dtype=object))
    assert back.dtype == object and list(back) == [1, "a", None, dt.date(2026, 1, 1)]


def test_dataframe_with_every_kind_of_column():
    df = pd.DataFrame({
        "i": [1, 2, 3], "f": [1.5, np.nan, 3.0], "s": ["a", "中", None], "b": [True, False, True],
        "d": pd.to_datetime(["2026-01-01", None, "2026-01-03"]),
        "dz": pd.date_range("2026-01-01", periods=3, tz="Asia/Shanghai"),
        "c": pd.Categorical(["x", "y", "x"]), "n": pd.array([1, None, 3], dtype="Int64"),
    }, index=pd.date_range("2026-01-01", periods=3, tz="America/New_York", name="t"))
    back = roundtrip(df)
    assert back.index.equals(df.index) and back.index.name == "t" and str(back.index.tz) == "America/New_York"
    assert list(back.columns) == list(df.columns)
    for col in ("i", "f", "b", "d", "dz"):
        pd.testing.assert_series_equal(back[col], df[col], check_freq=False)       # 索引的 freq 是附注，不传
    assert list(back["s"].fillna("缺")) == ["a", "中", "缺"]
    assert list(back["c"]) == ["x", "y", "x"]                     # 分类按普通值传
    assert back["n"].iloc[0] == 1 and back["n"].iloc[1] is pd.NA


def test_series_index_kinds_and_pandas_scalars():
    s = pd.Series([1.0, 2.0], index=pd.RangeIndex(10, 14, 2, name="r"), name=("x", 1))
    back = roundtrip(s)
    assert back.equals(s) and back.name == ("x", 1) and isinstance(back.index, pd.RangeIndex) and back.index.step == 2
    mi = pd.DataFrame({"v": [1, 2]}, index=pd.MultiIndex.from_tuples([("a", 1), ("b", 2)], names=["k", "n"]))
    assert roundtrip(mi).equals(mi)
    dup = pd.DataFrame([[1, 2]], columns=["a", "a"])
    assert roundtrip(dup).columns.tolist() == ["a", "a"]
    assert roundtrip(pd.DataFrame(index=[1, 2])).shape == (2, 0)
    stamp = pd.Timestamp("2026-01-01 09:30", tz="Asia/Shanghai")
    assert roundtrip(stamp) == stamp and str(roundtrip(stamp).tz) == "Asia/Shanghai"
    assert roundtrip(pd.NaT) is pd.NaT and roundtrip(pd.NA) is pd.NA
    assert roundtrip(pd.Timedelta("1D 2h")) == pd.Timedelta("1D 2h")


def test_other_objects_come_back_as_a_description_never_as_the_object():
    class Sneaky:
        def __reduce__(self):                                    # pickle 会调它；这里根本不碰
            raise AssertionError("不该被调用")

        def __repr__(self):
            return "<sneaky>"

    back = roundtrip({"x": Sneaky()})
    assert isinstance(back["x"], codec.Unrepresentable) and back["x"].text == "<sneaky>"
    assert back["x"].type.endswith("Sneaky")
    with pytest.raises(codec.CodecError, match="过不了进程边界"):
        codec.encode(Sneaky(), strict=True)                     # 服务交给工作进程的输入：不认识就直说


@pytest.mark.parametrize("obj, bufs, message", [
    ({"$t": "pickle", "v": "x"}, [], "不认识的类型标签"),
    ({"v": 1}, [], "不认识的类型标签"),
    ({"$t": "nd", "d": "|O", "s": [1], "b": 0}, [bytearray(8)], "不接受这种数组类型"),      # 指针不能从字节还原
    ({"$t": "nd", "d": "<i8", "s": [2], "b": 0}, [bytearray(8)], "字节数和形状对不上"),
    ({"$t": "nd", "d": "<i8", "s": [1], "b": 3}, [bytearray(8)], "不存在的字节段"),
    ({"$t": "nd", "d": "<i8", "s": [-1], "b": 0}, [bytearray(8)], "形状不对"),
    ({"$t": "nd", "d": "[('a', '<i8')]", "s": [1], "b": 0}, [bytearray(8)], "数组类型"),
    ({"$t": "dict", "k": [1], "v": []}, [], "数据格式不对"),
    ({"$t": "float", "v": "huge"}, [], "数据格式不对"),
])
def test_decoding_refuses_anything_it_does_not_know(obj, bufs, message):
    with pytest.raises(codec.CodecError, match=message):
        codec.decode(obj, bufs)


def test_nesting_and_size_limits(monkeypatch):
    deep: list = []
    for _ in range(codec.MAX_DEPTH + 5):
        deep = [deep]
    with pytest.raises(codec.CodecError, match="嵌套太深"):
        codec.encode(deep)
    monkeypatch.setattr(codec, "MAX_FRAME", 1000)
    with pytest.raises(codec.CodecError, match="数据太大"):
        codec.encode(np.zeros(1000))


def test_frames_that_are_cut_or_malformed():
    stream = io.BytesIO()
    codec.write_frame(stream, {"type": "x"}, [b"12345"])
    data = stream.getvalue()
    with pytest.raises(codec.CodecError, match="截断"):
        codec.read_frame(io.BytesIO(data[:-2]))                 # 字节段少了
    with pytest.raises(codec.CodecError, match="截断"):
        codec.read_frame(io.BytesIO(data[:5]))                  # 头没有换行
    with pytest.raises(codec.CodecError, match="不是 JSON"):
        codec.read_frame(io.BytesIO(b"{oops\n"))
    with pytest.raises(codec.CodecError, match="长度不对"):
        codec.read_frame(io.BytesIO(json.dumps({"bufs": [-1]}).encode() + b"\n"))
    assert codec.read_frame(io.BytesIO(b"")) is None
