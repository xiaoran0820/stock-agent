"""自定义策略用的条件表达式：只允许指标函数、价格序列和算术/比较/逻辑运算。

表达式会来自大模型或用户输入，所以不用 eval：先解析成语法树，逐个节点按白名单求值。
不支持属性访问、下标、导入、赋值、任意函数调用，也就无法执行任意代码。

示例：
    cross_above(ma(close, 5), ma(close, 20)) and volume > 1.5 * ma(volume, 20)
    rsi(14) < 30 or close < boll_lower(20, 2)
"""

from __future__ import annotations

import ast

import numpy as np
import pandas as pd

from ... import indicators as ind

MAX_LEN = 600
MAX_NODES = 300
MAX_WINDOW = 2000

SERIES_NAMES = {
    "open": "open", "high": "high", "low": "low", "close": "close", "volume": "volume",
    "o": "open", "h": "high", "l": "low", "c": "close", "v": "volume", "vol": "volume",
}

DOC = """可用序列：open high low close volume（可简写 O H L C V）
可用函数（N 为正整数周期）：
  ma(x,N) / sma(x,N) 简单均线    ema(x,N) 指数均线    std(x,N) 标准差
  highest(x,N) / hhv(x,N) N 日最高    lowest(x,N) / llv(x,N) N 日最低
  ref(x,N) N 日前的值    pct_change(x,N) N 日涨跌幅(小数)
  rsi(N)    atr(N)
  macd_dif(快,慢) macd_dea(快,慢,信号) macd_hist(快,慢,信号)，参数可省略(12,26,9)
  kdj_k(N,M1,M2) kdj_d(...) kdj_j(...)，参数可省略(9,3,3)
  boll_upper(N,K) boll_mid(N) boll_lower(N,K)，参数可省略(20,2)
  cross_above(a,b) / cross(a,b) a 上穿 b    cross_below(a,b) a 下穿 b
  abs(x) max(a,b) min(a,b)
运算符：+ - * /  > >= < <= == !=  and or not（也可用 & |），可加括号"""


class ExprError(ValueError):
    """表达式不合法。"""


def _int(v, name: str) -> int:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or int(v) != v:
        raise ExprError(f"{name} 的周期参数必须是整数")
    n = int(v)
    if not 1 <= n <= MAX_WINDOW:
        raise ExprError(f"{name} 的周期必须在 1 到 {MAX_WINDOW} 之间")
    return n


def _num(v, name: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ExprError(f"{name} 的参数必须是数字")
    return float(v)


def _series(v, name: str) -> pd.Series:
    if not isinstance(v, pd.Series):
        raise ExprError(f"{name} 的第一个参数必须是序列，例如 close")
    return v


class _Evaluator:
    def __init__(self, df: pd.DataFrame) -> None:
        self.df = df
        self.count = 0

    # -- 函数表 -------------------------------------------------------------
    def call(self, name: str, a: list):
        df = self.df
        c, h, l = df["close"], df["high"], df["low"]

        def need(lo: int, hi: int | None = None):
            hi = lo if hi is None else hi
            if not lo <= len(a) <= hi:
                want = str(lo) if lo == hi else f"{lo}~{hi}"
                raise ExprError(f"{name} 需要 {want} 个参数，实际给了 {len(a)} 个")

        if name in ("ma", "sma"):
            need(2)
            return ind.sma(_series(a[0], name), _int(a[1], name))
        if name == "ema":
            need(2)
            return ind.ema(_series(a[0], name), _int(a[1], name))
        if name == "std":
            need(2)
            return ind.std(_series(a[0], name), _int(a[1], name))
        if name in ("highest", "hhv"):
            need(2)
            return ind.highest(_series(a[0], name), _int(a[1], name))
        if name in ("lowest", "llv"):
            need(2)
            return ind.lowest(_series(a[0], name), _int(a[1], name))
        if name == "ref":
            need(2)
            return _series(a[0], name).shift(_int(a[1], name))
        if name == "pct_change":
            need(2)
            return _series(a[0], name).pct_change(_int(a[1], name))
        if name == "rsi":
            need(1, 2)
            if len(a) == 2:
                return ind.rsi(_series(a[0], name), _int(a[1], name))
            return ind.rsi(c, _int(a[0], name))
        if name == "atr":
            need(1)
            return ind.atr(h, l, c, _int(a[0], name))
        if name in ("macd_dif", "macd_dea", "macd_hist"):
            need(0, 3)
            p = [_int(x, name) for x in a] + [12, 26, 9][len(a):]
            if p[0] >= p[1]:
                raise ExprError(f"{name} 的快线周期必须小于慢线周期")
            dif, dea, hist = ind.macd(c, p[0], p[1], p[2])
            return {"macd_dif": dif, "macd_dea": dea, "macd_hist": hist}[name]
        if name in ("kdj_k", "kdj_d", "kdj_j"):
            need(0, 3)
            p = [_int(x, name) for x in a] + [9, 3, 3][len(a):]
            k, d, j = ind.kdj(h, l, c, p[0], p[1], p[2])
            return {"kdj_k": k, "kdj_d": d, "kdj_j": j}[name]
        if name in ("boll_upper", "boll_mid", "boll_lower"):
            need(0, 2)
            n = _int(a[0], name) if a else 20
            k = _num(a[1], name) if len(a) > 1 else 2.0
            up, mid, low = ind.boll(c, n, k)
            return {"boll_upper": up, "boll_mid": mid, "boll_lower": low}[name]
        if name in ("cross_above", "cross"):
            need(2)
            return self._cross(a[0], a[1], above=True)
        if name == "cross_below":
            need(2)
            return self._cross(a[0], a[1], above=False)
        if name == "abs":
            need(1)
            return abs(a[0])
        if name in ("max", "min"):
            need(2)
            x, y = a
            if isinstance(x, pd.Series) or isinstance(y, pd.Series):
                x = x if isinstance(x, pd.Series) else pd.Series(float(x), index=df.index)
                fn = np.maximum if name == "max" else np.minimum
                return pd.Series(fn(x, y), index=df.index)
            return max(x, y) if name == "max" else min(x, y)
        raise ExprError(f"不支持的函数：{name}")

    def _cross(self, x, y, above: bool) -> pd.Series:
        if not isinstance(x, pd.Series) and not isinstance(y, pd.Series):
            raise ExprError("cross_above / cross_below 至少要有一个参数是序列")
        idx = self.df.index
        x = x if isinstance(x, pd.Series) else pd.Series(float(x), index=idx)
        y = y if isinstance(y, pd.Series) else pd.Series(float(y), index=idx)
        return ind.cross_above(x, y) if above else ind.cross_below(x, y)

    # -- 语法树求值 -----------------------------------------------------------
    def ev(self, node: ast.AST):
        self.count += 1
        if self.count > MAX_NODES:
            raise ExprError("表达式过于复杂")
        if isinstance(node, ast.Expression):
            return self.ev(node.body)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool) or isinstance(node.value, (int, float)):
                return node.value
            raise ExprError("表达式里只能出现数字")
        if isinstance(node, ast.Name):
            key = node.id.lower()
            if key in SERIES_NAMES:
                return self.df[SERIES_NAMES[key]]
            if key in ("true", "false"):
                return key == "true"
            raise ExprError(f"不认识的名称：{node.id}")
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.keywords:
                raise ExprError("只能调用白名单里的指标函数，且不支持关键字参数")
            return self.call(node.func.id.lower(), [self.ev(x) for x in node.args])
        if isinstance(node, ast.UnaryOp):
            v = self.ev(node.operand)
            if isinstance(node.op, ast.USub):
                return -v
            if isinstance(node.op, ast.UAdd):
                return v
            if isinstance(node.op, (ast.Not, ast.Invert)):
                return ~_bool(v, self.df.index) if isinstance(v, pd.Series) else (not v)
            raise ExprError("不支持的运算符")
        if isinstance(node, ast.BinOp):
            x, y = self.ev(node.left), self.ev(node.right)
            if isinstance(node.op, ast.Add):
                return x + y
            if isinstance(node.op, ast.Sub):
                return x - y
            if isinstance(node.op, ast.Mult):
                return x * y
            if isinstance(node.op, ast.Div):
                if not isinstance(y, pd.Series) and y == 0:
                    raise ExprError("除数不能为 0")
                return x / (y.replace(0, np.nan) if isinstance(y, pd.Series) else y)
            if isinstance(node.op, ast.BitAnd):
                return _logic(x, y, self.df.index, True)
            if isinstance(node.op, ast.BitOr):
                return _logic(x, y, self.df.index, False)
            raise ExprError("不支持的运算符（只支持 + - * /）")
        if isinstance(node, ast.BoolOp):
            vals = [self.ev(v) for v in node.values]
            out = vals[0]
            for v in vals[1:]:
                out = _logic(out, v, self.df.index, isinstance(node.op, ast.And))
            return out
        if isinstance(node, ast.Compare):
            left = self.ev(node.left)
            out = None
            for op, comp in zip(node.ops, node.comparators):
                right = self.ev(comp)
                if isinstance(op, ast.Gt):
                    cur = left > right
                elif isinstance(op, ast.GtE):
                    cur = left >= right
                elif isinstance(op, ast.Lt):
                    cur = left < right
                elif isinstance(op, ast.LtE):
                    cur = left <= right
                elif isinstance(op, ast.Eq):
                    cur = left == right
                elif isinstance(op, ast.NotEq):
                    cur = left != right
                else:
                    raise ExprError("不支持的比较运算符")
                out = cur if out is None else _logic(out, cur, self.df.index, True)
                left = right
            return out
        raise ExprError(f"表达式里有不支持的写法：{type(node).__name__}")


def _bool(v, index) -> pd.Series:
    if isinstance(v, pd.Series):
        return v.fillna(False).astype(bool)
    return pd.Series(bool(v), index=index)


def _logic(x, y, index, is_and: bool):
    a, b = _bool(x, index), _bool(y, index)
    return (a & b) if is_and else (a | b)


def _parse(expr: str) -> ast.Expression:
    if not isinstance(expr, str) or not expr.strip():
        raise ExprError("条件表达式不能为空")
    if len(expr) > MAX_LEN:
        raise ExprError(f"表达式太长（上限 {MAX_LEN} 字符）")
    text = expr.strip().replace("&&", " and ").replace("||", " or ").replace("，", ",")
    text = text.replace("（", "(").replace("）", ")")
    try:
        return ast.parse(text, mode="eval")
    except SyntaxError as exc:
        raise ExprError(f"表达式语法错误：{exc.msg}") from None


def evaluate(expr: str, df: pd.DataFrame) -> pd.Series:
    """对整段行情求值，返回逐日的布尔序列（指标未就绪的日子为 False）。"""
    tree = _parse(expr)
    try:
        value = _Evaluator(df).ev(tree)
    except ExprError:
        raise
    except OverflowError:                 # 几百位的整数、int(inf) 这类
        raise ExprError("表达式里的数字太大，算不了") from None
    except (TypeError, ValueError) as exc:
        raise ExprError(f"表达式无法计算：{exc}") from None
    if isinstance(value, pd.Series) and value.dtype != bool and not pd.api.types.is_bool_dtype(value):
        raise ExprError("表达式的结果必须是条件（真/假），例如 close > ma(close, 20)")
    if not isinstance(value, pd.Series) and not isinstance(value, (bool, np.bool_)):
        raise ExprError("表达式的结果必须是条件（真/假），例如 close > ma(close, 20)")
    return _bool(value, df.index)


def max_window(expr: str) -> int:
    """表达式里出现的最大整数周期，用于估算需要多少预热数据。"""
    tree = _parse(expr)
    biggest = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) \
                and not isinstance(node.value, bool) and 1 < node.value <= MAX_WINDOW:
            biggest = max(biggest, int(node.value))
    return biggest
