"""自己写指标的公式语言（stockagent/server/chart/formula.py）：写法、函数的值、出错时指到哪、不能做的事。"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from stockagent.server.chart import formula as f
from stockagent.server.chart import library as lib

from .conftest import make_frame

C = [10.0, 11.0, 10.5, 12.0, 12.0, 11.0, 13.0]


@pytest.fixture
def df() -> pd.DataFrame:
    d = make_frame(C, opens=[9.5, 10.5, 11.0, 11.0, 12.5, 11.5, 12.0], highs=[10.5, 11.5, 11.2, 12.4, 12.8, 11.9, 13.2],
                   lows=[9.4, 10.2, 10.1, 10.9, 11.7, 10.8, 11.9])
    d["volume"] = [100.0, 200.0, 150.0, 300.0, 250.0, 120.0, 400.0]
    return d


def vals(code, df, params=None, i=0):
    return f.run(code, df, params)[i]["values"]


def same(a, b):
    np.testing.assert_allclose(np.asarray(a, dtype=float), np.asarray(b, dtype=float), equal_nan=True)


def test_macd_written_as_formula_equals_library(random_frame):
    code = """
    DIF: EMA(CLOSE,SHORT) - EMA(CLOSE,LONG);
    DEA: EMA(DIF,MID);
    MACD: (DIF-DEA)*2, COLORSTICK;
    """
    lines = f.run(code, random_frame, {"SHORT": 12, "LONG": 26, "MID": 9})
    lib_out = lib.compute("macd", {}, random_frame)["outputs"]
    assert [x["name"] for x in lines] == ["DIF", "DEA", "MACD"]
    for line, key in zip(lines, ("dif", "dea", "macd")):
        np.testing.assert_allclose(line["values"], lib_out[key], rtol=0, atol=1e-12)
    assert lines[2]["style"] == "hist"


def test_kdj_written_as_formula_equals_library(random_frame):
    code = """RSV:=(C-LLV(L,N))/(HHV(H,N)-LLV(L,N))*100;
K:SMA(RSV,M1,1); D:SMA(K,M2,1); J:3*K-2*D"""
    lines = f.run(code, random_frame, {"N": 9, "M1": 3, "M2": 3})
    out = lib.compute("kdj", {}, random_frame)["outputs"]
    # 库里的 KDJ 前 N−1 根用已有的几根算 RSV（通达信的做法），公式里 LLV 不够 N 根是无效；之后一样
    for line, key in zip(lines, "kdj"):
        np.testing.assert_allclose(line["values"][60:], out[key][60:], rtol=0, atol=1e-6)


def test_series_and_arithmetic(df):
    same(vals("C", df), C)
    same(vals("(H+L)/2", df), (df["high"] + df["low"]) / 2)
    same(vals("-C + 1", df), [1 - x for x in C])
    same(vals("VOL/100", df), df["volume"] / 100)
    assert np.isnan(vals("C/0", df)).all()                       # 除以 0 是无效，不报错
    assert vals("2*3+1", df).tolist() == [7.0] * 7               # 常数铺满


def test_reference_and_windows(df):
    same(vals("REF(C,1)", df), [np.nan] + C[:-1])
    same(vals("HHV(H,3)", df)[2:], [11.5, 12.4, 12.8, 12.8, 13.2])
    same(vals("LLV(L,0)", df), np.minimum.accumulate(df["low"]))         # 0 = 从头算
    same(vals("SUM(C,2)", df)[1:], [C[i] + C[i - 1] for i in range(1, 7)])
    same(vals("SUM(C,0)", df), np.cumsum(C))
    same(vals("COUNT(C>REF(C,1),3)", df)[3:], [2, 1, 1, 1])
    same(vals("EVERY(C>=10.5,2)", df)[1:], [0, 1, 1, 1, 1, 1])
    same(vals("EXIST(C>12.5,3)", df)[2:], [0, 0, 0, 0, 1])
    same(vals("HHVBARS(C,3)", df)[2:], [1, 0, 0, 1, 0])          # 最高在几根以前（一样高取最近的）
    same(vals("LLVBARS(C,3)", df)[2:], [2, 1, 2, 0, 1])


def test_statistics(df):
    same(vals("STD(C,3)", df)[2], np.std(C[:3], ddof=1))
    same(vals("STDP(C,3)", df)[2], np.std(C[:3]))
    same(vals("AVEDEV(C,3)", df)[2], np.mean(np.abs(np.array(C[:3]) - np.mean(C[:3]))))
    same(vals("SLOPE(C,3)", df)[2], np.polyfit([0, 1, 2], C[:3], 1)[0])
    same(vals("MA(C,2)", df)[1], 10.5)
    same(vals("SMA(C,3,1)", df)[1], (11 + 2 * 10) / 3)            # Y = (M·X + (N−M)·Y′)/N，从第一根起
    same(vals("WMA(C,2)", df)[1], (10 + 2 * 11) / 3)
    same(vals("DMA(C,0.5)", df)[1], 10.5)


def test_logic_and_conditions(df):
    same(vals("C>11", df), [0, 0, 0, 1, 1, 0, 1])
    same(vals("C=12", df), [0, 0, 0, 1, 1, 0, 0])
    same(vals("C<>12", df), [1, 1, 1, 0, 0, 1, 1])
    same(vals("C>10.5 AND C<12", df), [0, 1, 0, 0, 0, 1, 0])
    same(vals("C<10.5 || C>12", df), [1, 0, 0, 0, 0, 0, 1])
    same(vals("NOT(C>11)", df), [1, 1, 1, 0, 0, 1, 0])
    same(vals("IF(C>11,1,-1)", df), [-1, -1, -1, 1, 1, -1, 1])
    same(vals("BETWEEN(C,11,12)", df), [0, 1, 0, 1, 1, 1, 0])
    same(vals("CROSS(C,11.5)", df), [np.nan, 0, 0, 1, 0, 0, 1])
    same(vals("CROSS_BELOW(C,11.5)", df), [np.nan, 0, 0, 0, 0, 1, 0])
    same(vals("BARSLAST(C>11.5)", df), [np.nan, np.nan, np.nan, 0, 0, 1, 0])
    same(vals("BARSCOUNT(MA(C,3))", df), [np.nan, np.nan, 1, 2, 3, 4, 5])


def test_nan_logic_is_three_valued(df):
    m = "MA(C,3)"
    same(vals(f"{m}>0 AND 0", df), [0] * 7)                       # 假 AND 无效 = 假
    same(vals(f"{m}>0 OR 1", df), [1] * 7)                        # 真 OR 无效 = 真
    v = vals(f"{m}>0 AND 1", df)
    assert np.isnan(v[:2]).all() and (v[2:] == 1).all()
    cond = f.condition(f"{m}>11", df)
    assert cond.dtype == bool and not cond[:2].any()


def test_math_functions(df):
    same(vals("ABS(-C)", df), C)
    same(vals("MAX(C,11)", df), np.maximum(C, 11))
    same(vals("MIN(C,11)", df), np.minimum(C, 11))
    same(vals("POW(C,2)", df), np.square(C))
    same(vals("SQRT(C)", df), np.sqrt(C))
    same(vals("LN(C)", df), np.log(C))
    same(vals("LOG(100)", df), [2] * 7)
    same(vals("ROUND(C/3,2)", df), np.round(np.array(C) / 3, 2))
    same(vals("FLOOR(C/4)+CEILING(C/4)+SIGN(C-11)", df),
         np.floor(np.array(C) / 4) + np.ceil(np.array(C) / 4) + np.sign(np.array(C) - 11))
    assert np.isnan(vals("SQRT(-C)", df)).all()
    same(vals("PCT_CHANGE(C,1)", df)[1], 0.1)


def test_builtin_indicators_match_library(random_frame):
    out = lib.compute("boll", {"n": 20, "k": 2.0}, random_frame)["outputs"]
    same(vals("BOLL_UPPER(20,2)", random_frame), out["upper"])
    same(vals("RSI(14)", random_frame), lib.compute_rsi(random_frame["close"], 14))
    same(vals("RSI(H,6)", random_frame), lib.compute_rsi(random_frame["high"], 6))
    same(vals("ATR(14)", random_frame), lib.compute("atr", {"n": 14}, random_frame)["outputs"]["atr"])
    same(vals("KDJ_J", random_frame), lib.compute("kdj", {}, random_frame)["outputs"]["j"])
    same(vals("MACD_HIST(6,13,5)", random_frame),
         lib.compute("macd", {"fast": 6, "slow": 13, "signal": 5}, random_frame)["outputs"]["macd"])


def test_outputs_variables_and_styles(df):
    code = "N:=2; 均线: MA(C,N), LINETHICK3, COLORRED; 差: C-均线, NODRAW\nC>均线"
    lines = f.run(code, df)
    assert [x["name"] for x in lines] == ["均线", "差", "线1"]
    assert lines[0]["width"] == 3 and lines[0]["color"] == "red" and lines[1]["style"] == "hidden"
    comp = f.compile_formula(code)
    assert comp.outputs == ["均线", "差", "线1"]
    assert f.condition(code, df).tolist() == [False, True, False, True, False, False, True]


def test_comments_and_case(df):
    code = "{ 注释\n可以跨行 }\nma5: ma(close, 2) // 行尾注释\n"
    same(f.run(code, df)[0]["values"][1], 10.5)
    assert f.run(code, df)[0]["name"] == "ma5"


def test_newlines_inside_parentheses_do_not_split(df):
    same(vals("MA(C,\n2)", df)[1], 10.5)


@pytest.mark.parametrize("code, message", [
    ("MA(C,", "第 1 行第 6 列"),
    ("MA(C 2)", "这里应该是「)」"),
    ("FOO(C)", "没有函数「FOO」"),
    ("MA(C)", "MA 要 2 个参数，写了 1 个"),
    ("C+'1'", "看不懂的字符「'」"),
    ("X+1", "不认识的名字「X」"),
    ("MA(C,C)", "周期要是常数"),
    ("MA(C,2.5)", "周期要是整数"),
    ("MA(C,99999)", "周期要在"),
    ("C: 1", "是内置的名字"),
    ("A: C, PURPLE", "不认识的画法"),
    ("A: C B: C", "这一句后面多了"),
    ("{ 没配对", "大括号没有配对"),
    ("1e999", "数字太大了"),
    ("N := 3", "没有输出"),
    ("", "公式是空的"),
    ("SMA(C,3,5)", "权重 M 不能大于周期 N"),
    ("DMA(C,1.5)", "DMA 的系数要在 0 和 1 之间"),
    ("MACD_DIF(26,12)", "快线周期要小于慢线周期"),
])
def test_errors_point_at_the_problem(code, message, df):
    with pytest.raises(f.FormulaError) as e:
        f.run(code, df)
    assert message in str(e.value)


def test_error_line_and_column(df):
    with pytest.raises(f.FormulaError) as e:
        f.run("A: C;\nB: MA(C, 3) + ?", df)
    assert (e.value.line, e.value.col) == (2, 15) and e.value.message == "看不懂的字符「?」"


def test_cannot_reach_python():
    """没有 eval，也不借 Python 的语法：属性、下标、字符串、导入一律过不了。"""
    for code in ("__import__('os')", "C.__class__", "C[0]", "open('x')", "exec(1)", "lambda x: x", "import os",
                 "().__class__.__bases__", "\"x\""):
        with pytest.raises(f.FormulaError):
            f.compile_formula(code)
    with pytest.raises(f.FormulaError, match="没有函数「__IMPORT__」"):
        f.compile_formula("__import__(1)")


def test_size_limits(df):
    with pytest.raises(f.FormulaError, match="太长"):
        f.compile_formula("C+" * 3000 + "C")
    with pytest.raises(f.FormulaError, match="嵌套太深"):
        f.compile_formula("(" * 80 + "C" + ")" * 80)
    with pytest.raises(f.FormulaError, match="嵌套太深"):
        f.compile_formula("-" * 500 + "C")
    with pytest.raises(f.FormulaError, match="拆成几句"):
        f.compile_formula("+".join(["C"] * 150))
    with pytest.raises(f.FormulaError, match="最多 12 条"):
        f.compile_formula(";".join(f"A{i}: C" for i in range(13)))
    with pytest.raises(f.FormulaError, match="最多 60 句"):
        f.compile_formula(";".join(f"A{i} := C" for i in range(70)) + "; C")
    assert len(f.run("+".join(["C"] * 90), df)) == 1


def test_params_checks(df):
    same(vals("MA(C,N)", df, {"n": 2})[1], 10.5)                  # 参数名不分大小写
    for bad, msg in (({"C": 1}, "内置"), ({"MA": 1}, "内置"), ({"1N": 1}, "不行"), ({"N": "2"}, "要是数字"),
                     ({"N": math.inf}, "要是数字"), ({f"P{i}": 1 for i in range(17)}, "最多 16 个")):
        with pytest.raises(f.FormulaError, match=msg):
            f.check_params(bad)


def test_doc_lists_every_function():
    for name in f.FUNCS:
        assert name in f.DOC
