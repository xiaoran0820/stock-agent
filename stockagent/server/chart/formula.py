"""自己写指标用的公式语言：照通达信公式的写法，自己做词法和语法分析，逐个节点按白名单求值。

为什么不直接用 `server/quant/expr.py`：那个只给回测的买卖条件用，结果必须是真 / 假，也没有中间变量和多条输出线。
这里的公式要画成线（数值），要能写好几行。两者都不用 eval，也不借 Python 的语法树：
自己的分析器只认下面列出的写法，函数、名字都查白名单，属性、下标、导入、赋值给内置名字一律报错。

写法（大小写都行）：
    DIF: EMA(CLOSE,12) - EMA(CLOSE,26);      输出一条线，名字叫 DIF
    DEA: EMA(DIF,9);
    MACD: (DIF-DEA)*2, COLORSTICK;           逗号后面是画法
    N := 20;                                 中间变量，不画
    MA(C,N);                                 没名字的输出
    { 大括号里是注释 }  // 到行尾也是注释
条件（警报、扫一遍用）：最后一条输出的值，非 0 为真，比如 CROSS(MA(C,5),MA(C,20))。

真假用 1 / 0 表示（和通达信一样）；指标还没算出来的位置是"无效"（NaN），比较、运算碰到无效结果也是无效，
条件里的无效按"不成立"算。参数（N、M……）在页面上填，公式里直接用名字。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from . import library as lib
from .library import ChartError

MAX_LEN = 4000          # 公式最长多少字符
MAX_STATEMENTS = 60
MAX_NODES = 1500
MAX_OUTPUTS = 12
MAX_DEPTH = 60          # 括号、函数嵌套最深多少层
MAX_WINDOW = 5000
MAX_TREE = 100          # 一句的语法树最深多少层（C+C+C+… 连写也算），求值是递归的，不能碰到 Python 的递归上限


class FormulaError(ChartError):
    """公式写得不对。line、col 是出错的位置（从 1 数），没有位置时为 0。"""

    def __init__(self, message: str, line: int = 0, col: int = 0) -> None:
        where = f"第 {line} 行第 {col} 列：" if line else ""
        super().__init__(where + message)
        self.message, self.line, self.col = message, line, col


# ------------------------------------------------------------------ 词法 ----

_TOKEN = re.compile(r"""
    (?P<ws>[ \t\r\f\v]+)
  | (?P<nl>\n)
  | (?P<comment>//[^\n]*|\{[^}]*\})
  | (?P<num>(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)
  | (?P<name>[^\W\d]\w*)
  | (?P<op>:=|<=|>=|<>|!=|==|&&|\|\||[-+*/(),;:<>=])
""", re.VERBOSE | re.UNICODE)


@dataclass
class Tok:
    kind: str           # num | name | op | sep（语句分隔：分号或换行） | end
    text: str
    line: int
    col: int


def tokenize(src: str) -> list[Tok]:
    toks: list[Tok] = []
    line, line_start, pos = 1, 0, 0
    depth = 0
    while pos < len(src):
        m = _TOKEN.match(src, pos)
        if not m:
            if src[pos] == "{":
                raise FormulaError("注释的大括号没有配对", line, pos - line_start + 1)
            raise FormulaError(f"看不懂的字符「{src[pos]}」", line, pos - line_start + 1)
        kind = m.lastgroup
        text = m.group()
        col = pos - line_start + 1
        if kind == "nl":
            if depth == 0:
                toks.append(Tok("sep", "\n", line, col))
            line, line_start = line + 1, m.end()
        elif kind == "comment":
            newlines = text.count("\n")
            if newlines:
                line += newlines
                line_start = pos + text.rfind("\n") + 1
        elif kind == "ws":
            pass
        elif kind == "op" and text == ";":
            toks.append(Tok("sep", ";", line, col))
        else:
            if text == "(":
                depth += 1
            elif text == ")":
                depth = max(0, depth - 1)
            toks.append(Tok(kind, text, line, col))
        pos = m.end()
    if src.count("{") != src.count("}"):
        raise FormulaError("注释的大括号没有配对", line, 1)
    toks.append(Tok("end", "", line, pos - line_start + 1))
    return toks


# ------------------------------------------------------------------ 语法 ----

@dataclass
class Node:
    kind: str           # num | name | call | neg | not | bin
    value: object = None
    args: list = field(default_factory=list)
    line: int = 0
    col: int = 0


@dataclass
class Statement:
    kind: str           # var（:=）| out（: 或没名字）
    name: str | None
    expr: Node
    styles: list[str]
    line: int


STYLE_WORDS = {
    "COLORSTICK": ("style", "hist"), "STICK": ("style", "stick"), "VOLSTICK": ("style", "volume"),
    "DOTLINE": ("style", "dash"), "POINTDOT": ("style", "dots"), "CIRCLEDOT": ("style", "dots"),
    "CROSSDOT": ("style", "dots"), "NODRAW": ("style", "hidden"), "STEPLINE": ("style", "step"),
    "COLORRED": ("color", "red"), "COLORGREEN": ("color", "green"), "COLORBLUE": ("color", "blue"),
    "COLORYELLOW": ("color", "yellow"), "COLORWHITE": ("color", "white"), "COLORGRAY": ("color", "gray"),
    "COLORMAGENTA": ("color", "magenta"), "COLORCYAN": ("color", "cyan"), "COLORBLACK": ("color", "black"),
    "COLORLIGRAY": ("color", "gray"), "COLORBROWN": ("color", "brown"),
}
for _w in range(1, 10):
    STYLE_WORDS[f"LINETHICK{_w}"] = ("width", _w)

SERIES = {"OPEN": "open", "O": "open", "HIGH": "high", "H": "high", "LOW": "low", "L": "low",
          "CLOSE": "close", "C": "close", "VOL": "volume", "VOLUME": "volume", "V": "volume"}

_CMP = ("<", ">", "<=", ">=", "=", "==", "<>", "!=")


class _Parser:
    def __init__(self, toks: list[Tok]) -> None:
        self.toks, self.i, self.nodes, self.depth = toks, 0, 0, 0

    @property
    def tok(self) -> Tok:
        return self.toks[self.i]

    def take(self) -> Tok:
        t = self.toks[self.i]
        self.i += 1
        return t

    def expect(self, text: str) -> Tok:
        t = self.tok
        if t.kind != "op" or t.text != text:
            raise FormulaError(f"这里应该是「{text}」，写的是「{t.text or '结尾'}」", t.line, t.col)
        return self.take()

    def node(self, kind: str, tok: Tok, value=None, args=None) -> Node:
        self.nodes += 1
        if self.nodes > MAX_NODES:
            raise FormulaError("公式太复杂了", tok.line, tok.col)
        return Node(kind, value, args or [], tok.line, tok.col)

    def program(self) -> list[Statement]:
        out: list[Statement] = []
        while self.tok.kind != "end":
            if self.tok.kind == "sep":
                self.take()
                continue
            out.append(self.statement())
            if len(out) > MAX_STATEMENTS:
                raise FormulaError(f"最多 {MAX_STATEMENTS} 句", self.tok.line, self.tok.col)
            if self.tok.kind not in ("sep", "end"):
                t = self.tok
                raise FormulaError(f"这一句后面多了「{t.text}」，句子之间用分号或换行隔开", t.line, t.col)
        if not out:
            raise FormulaError("公式是空的")
        return out

    def statement(self) -> Statement:
        t = self.tok
        nxt = self.toks[self.i + 1] if self.i + 1 < len(self.toks) else None
        if t.kind == "name" and nxt is not None and nxt.kind == "op" and nxt.text in (":=", ":"):
            self.take()
            op = self.take().text
            expr = self.expr()
            styles = self.styles() if op == ":" else []
            return Statement("var" if op == ":=" else "out", t.text, expr, styles, t.line)
        expr = self.expr()
        return Statement("out", None, expr, self.styles(), t.line)

    def styles(self) -> list[str]:
        words = []
        while self.tok.kind == "op" and self.tok.text == ",":
            self.take()
            t = self.take()
            if t.kind != "name" or t.text.upper() not in STYLE_WORDS:
                raise FormulaError(f"不认识的画法「{t.text}」（可用：COLORSTICK、STICK、DOTLINE、POINTDOT、NODRAW、"
                                   "LINETHICK1~9、COLORRED 等）", t.line, t.col)
            words.append(t.text.upper())
        return words

    def _enter(self, tok: Tok) -> None:
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise FormulaError("括号、函数或正负号、NOT 嵌套太深了", tok.line, tok.col)

    def expr(self) -> Node:
        self._enter(self.tok)
        try:
            return self.or_expr()
        finally:
            self.depth -= 1

    def _word(self, *words: str) -> bool:
        t = self.tok
        return (t.kind == "name" and t.text.upper() in words) or (t.kind == "op" and t.text in words)

    def or_expr(self) -> Node:
        left = self.and_expr()
        while self._word("OR", "||"):
            t = self.take()
            left = self.node("bin", t, "or", [left, self.and_expr()])
        return left

    def and_expr(self) -> Node:
        left = self.not_expr()
        while self._word("AND", "&&"):
            t = self.take()
            left = self.node("bin", t, "and", [left, self.not_expr()])
        return left

    def not_expr(self) -> Node:
        if self._word("NOT"):
            t = self.take()
            self._enter(t)
            try:
                inner = self.not_expr()
            finally:
                self.depth -= 1
            return self.node("not", t, None, [inner])
        return self.cmp_expr()

    def cmp_expr(self) -> Node:
        left = self.add_expr()
        while self.tok.kind == "op" and self.tok.text in _CMP:
            t = self.take()
            op = {"=": "==", "<>": "!="}.get(t.text, t.text)
            left = self.node("bin", t, op, [left, self.add_expr()])
        return left

    def add_expr(self) -> Node:
        left = self.mul_expr()
        while self.tok.kind == "op" and self.tok.text in ("+", "-"):
            t = self.take()
            left = self.node("bin", t, t.text, [left, self.mul_expr()])
        return left

    def mul_expr(self) -> Node:
        left = self.unary()
        while self.tok.kind == "op" and self.tok.text in ("*", "/"):
            t = self.take()
            left = self.node("bin", t, t.text, [left, self.unary()])
        return left

    def unary(self) -> Node:
        if self.tok.kind == "op" and self.tok.text in ("-", "+"):
            t = self.take()
            self._enter(t)
            try:
                inner = self.unary()
            finally:
                self.depth -= 1
            return inner if t.text == "+" else self.node("neg", t, None, [inner])
        return self.primary()

    def primary(self) -> Node:
        t = self.tok
        if t.kind == "num":
            self.take()
            try:
                value = float(t.text)
            except ValueError:
                raise FormulaError(f"数字「{t.text}」写得不对", t.line, t.col) from None
            if not math.isfinite(value):
                raise FormulaError("数字太大了", t.line, t.col)
            return self.node("num", t, value)
        if t.kind == "name":
            self.take()
            if self.tok.kind == "op" and self.tok.text == "(":
                self.take()
                args: list[Node] = []
                if not (self.tok.kind == "op" and self.tok.text == ")"):
                    args.append(self.expr())
                    while self.tok.kind == "op" and self.tok.text == ",":
                        self.take()
                        args.append(self.expr())
                self.expect(")")
                return self.node("call", t, t.text.upper(), args)
            if t.text.upper() in FUNCS and FUNCS[t.text.upper()][0] == 0:      # 不带参数的函数可以不写括号：KDJ_J
                return self.node("call", t, t.text.upper(), [])
            return self.node("name", t, t.text.upper())
        if t.kind == "op" and t.text == "(":
            self.take()
            inner = self.expr()
            self.expect(")")
            return inner
        raise FormulaError(f"这里缺一个值，写的是「{t.text or '结尾'}」", t.line, t.col)


# ------------------------------------------------------------------ 函数表 ----
# 名字: (最少参数, 最多参数, 说明)。周期类参数（N）必须是常数。

FUNCS: dict[str, tuple[int, int, str]] = {
    "MA": (2, 2, "MA(X,N) N 日简单平均"),
    "SMA": (2, 3, "SMA(X,N,M) 通达信的平滑平均 Y=(M·X+(N−M)·Y′)/N；只给两个参数时等于 MA"),
    "EMA": (2, 2, "EMA(X,N) 指数平均（从第一根起算）"),
    "EXPMA": (2, 2, "EXPMA(X,N) 同 EMA"),
    "WMA": (2, 2, "WMA(X,N) 线性加权平均"),
    "RMA": (2, 2, "RMA(X,N) Wilder 平滑（先取 N 根简单平均起头）"),
    "DMA": (2, 2, "DMA(X,A) 动态平均 Y=A·X+(1−A)·Y′，0<A<1"),
    "REF": (2, 2, "REF(X,N) N 根以前的值"),
    "HHV": (2, 2, "HHV(X,N) N 根里的最大值（N=0 从第一根起）"),
    "LLV": (2, 2, "LLV(X,N) N 根里的最小值（N=0 从第一根起）"),
    "HHVBARS": (2, 2, "HHVBARS(X,N) N 根里最大值在几根以前"),
    "LLVBARS": (2, 2, "LLVBARS(X,N) N 根里最小值在几根以前"),
    "SUM": (2, 2, "SUM(X,N) N 根之和（N=0 从第一根累加）"),
    "COUNT": (2, 2, "COUNT(条件,N) N 根里条件成立的根数（N=0 从第一根起）"),
    "EVERY": (2, 2, "EVERY(条件,N) N 根里一直成立"),
    "EXIST": (2, 2, "EXIST(条件,N) N 根里成立过"),
    "STD": (2, 2, "STD(X,N) 样本标准差"),
    "STDP": (2, 2, "STDP(X,N) 总体标准差"),
    "AVEDEV": (2, 2, "AVEDEV(X,N) 平均绝对偏差"),
    "SLOPE": (2, 2, "SLOPE(X,N) N 根线性回归的斜率"),
    "CROSS": (2, 2, "CROSS(A,B) A 上穿 B"),
    "BARSLAST": (1, 1, "BARSLAST(条件) 上一次成立到现在几根（当根成立为 0）"),
    "BARSCOUNT": (1, 1, "BARSCOUNT(X) 从第一根有效值到现在第几根（第一根为 1）"),
    "BETWEEN": (3, 3, "BETWEEN(A,B,C) A 在 B、C 之间（含两端）"),
    "IF": (3, 3, "IF(条件,A,B) 成立取 A，否则取 B"),
    "IFF": (3, 3, "IFF(条件,A,B) 同 IF"),
    "ABS": (1, 1, "ABS(X) 绝对值"),
    "MAX": (2, 2, "MAX(A,B) 较大的"),
    "MIN": (2, 2, "MIN(A,B) 较小的"),
    "SQRT": (1, 1, "SQRT(X) 平方根"),
    "POW": (2, 2, "POW(X,Y) X 的 Y 次方"),
    "LN": (1, 1, "LN(X) 自然对数"),
    "LOG": (1, 1, "LOG(X) 以 10 为底的对数"),
    "EXP": (1, 1, "EXP(X) e 的 X 次方"),
    "SIGN": (1, 1, "SIGN(X) 正 1、负 −1、零 0"),
    "FLOOR": (1, 1, "FLOOR(X) 向下取整"),
    "CEILING": (1, 1, "CEILING(X) 向上取整"),
    "ROUND": (1, 2, "ROUND(X,位数) 四舍五入"),
    # 指标库里的（和回测的条件表达式同名，写过的条件可以直接搬过来）
    "RSI": (1, 2, "RSI(N) 或 RSI(X,N) 相对强弱（通达信口径）"),
    "ATR": (1, 1, "ATR(N) 真实波幅的 N 日均值（通达信口径）"),
    "TR": (0, 0, "TR() 真实波幅"),
    "MACD_DIF": (0, 3, "MACD_DIF(快,慢,信号) 参数可省略（12,26,9）"),
    "MACD_DEA": (0, 3, "MACD_DEA(快,慢,信号)"),
    "MACD_HIST": (0, 3, "MACD_HIST(快,慢,信号) 柱 = 2×(DIF−DEA)"),
    "KDJ_K": (0, 3, "KDJ_K(N,M1,M2) 参数可省略（9,3,3）"),
    "KDJ_D": (0, 3, "KDJ_D(N,M1,M2)"),
    "KDJ_J": (0, 3, "KDJ_J(N,M1,M2)"),
    "BOLL_UPPER": (0, 2, "BOLL_UPPER(N,K) 参数可省略（20,2）"),
    "BOLL_MID": (0, 1, "BOLL_MID(N)"),
    "BOLL_LOWER": (0, 2, "BOLL_LOWER(N,K)"),
    "HIGHEST": (2, 2, "HIGHEST(X,N) 同 HHV"),
    "LOWEST": (2, 2, "LOWEST(X,N) 同 LLV"),
    "PCT_CHANGE": (2, 2, "PCT_CHANGE(X,N) N 根涨跌幅（小数）"),
    "CROSS_ABOVE": (2, 2, "CROSS_ABOVE(A,B) 同 CROSS"),
    "CROSS_BELOW": (2, 2, "CROSS_BELOW(A,B) A 下穿 B"),
}

DOC = ("序列：OPEN/O 开盘、HIGH/H 最高、LOW/L 最低、CLOSE/C 收盘、VOL/V 成交量（股）。\n"
       "写法：「名字: 式子;」输出一条线，「名字 := 式子;」是中间变量，句子用分号或换行隔开；"
       "输出后面可以加画法：COLORSTICK（正负两色柱）、STICK（柱）、DOTLINE（虚线）、POINTDOT（点）、NODRAW（不画）、"
       "LINETHICK1~9（粗细）、COLORRED 等颜色。\n"
       "运算：+ − × ÷，比较 > >= < <= = <>，逻辑 AND OR NOT（也可以写 && ||）。真为 1、假为 0。\n"
       "函数：\n" + "\n".join(f"  {v[2]}" for v in FUNCS.values()))


# ------------------------------------------------------------------ 求值 ----

def _arr(x, n: int) -> np.ndarray:
    if isinstance(x, np.ndarray):
        return x
    return np.full(n, float(x))


def _logic(x) -> np.ndarray:
    """数值变成 0/1，无效（NaN）保留。"""
    x = np.asarray(x, dtype=float)
    out = (x != 0).astype(float)
    out[np.isnan(x)] = np.nan
    return out


class _Eval:
    def __init__(self, df: pd.DataFrame, params: dict[str, float]) -> None:
        self.df = df
        self.n = len(df)
        self.vars: dict[str, object] = {k.upper(): float(v) for k, v in params.items()}

    def const(self, node: Node, what: str, lo: float = 0, hi: float = MAX_WINDOW) -> int:
        v = self.ev(node)
        if isinstance(v, np.ndarray):
            raise FormulaError(f"{what}要是常数（数字或参数），不能是序列", node.line, node.col)
        if not math.isfinite(v) or int(v) != v:
            raise FormulaError(f"{what}要是整数", node.line, node.col)
        if not lo <= v <= hi:
            raise FormulaError(f"{what}要在 {lo:g} 到 {hi:g} 之间", node.line, node.col)
        return int(v)

    def scalar(self, node: Node, what: str) -> float:
        v = self.ev(node)
        if isinstance(v, np.ndarray):
            raise FormulaError(f"{what}要是常数", node.line, node.col)
        return float(v)

    def series(self, node: Node) -> np.ndarray:
        return _arr(self.ev(node), self.n)

    def ev(self, node: Node):
        k = node.kind
        if k == "num":
            return node.value
        if k == "name":
            name = node.value
            if name in self.vars:
                return self.vars[name]
            if name in SERIES:
                if SERIES[name] not in self.df:
                    raise FormulaError(f"这张图没有{name}", node.line, node.col)
                return self.df[SERIES[name]].to_numpy(dtype=float)
            raise FormulaError(f"不认识的名字「{name}」（参数要先在页面上加，变量要先定义再用）", node.line, node.col)
        if k == "neg":
            v = self.ev(node.args[0])
            return -v
        if k == "not":
            v = self.ev(node.args[0])
            if isinstance(v, np.ndarray):
                out = (v == 0).astype(float)
                out[np.isnan(v)] = np.nan
                return out
            return float(v == 0) if not math.isnan(v) else math.nan
        if k == "bin":
            return self.binary(node)
        if k == "call":
            return self.call(node)
        raise FormulaError("不支持的写法", node.line, node.col)

    def binary(self, node: Node):
        op = node.value
        a, b = self.ev(node.args[0]), self.ev(node.args[1])
        both_scalar = not isinstance(a, np.ndarray) and not isinstance(b, np.ndarray)
        A, B = (np.float64(a), np.float64(b)) if both_scalar else (_arr(a, self.n), _arr(b, self.n))
        with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
            if op == "+":
                out = A + B
            elif op == "-":
                out = A - B
            elif op == "*":
                out = A * B
            elif op == "/":
                out = np.where(B == 0, np.nan, A / np.where(B == 0, 1, B))
            elif op in ("and", "or"):
                la, lb = _logic(A), _logic(B)
                if op == "and":
                    out = np.where((la == 0) | (lb == 0), 0.0, np.where(np.isnan(la) | np.isnan(lb), np.nan, 1.0))
                else:
                    out = np.where((la == 1) | (lb == 1), 1.0, np.where(np.isnan(la) | np.isnan(lb), np.nan, 0.0))
            else:
                cmp = {"<": np.less, ">": np.greater, "<=": np.less_equal, ">=": np.greater_equal,
                       "==": np.equal, "!=": np.not_equal}[op]
                out = cmp(A, B).astype(float)
                out = np.where(np.isnan(A) | np.isnan(B), np.nan, out)
        if both_scalar:
            v = float(out)
            return v if math.isfinite(v) or math.isnan(v) else math.nan
        out = np.asarray(out, dtype=float)
        out[np.isinf(out)] = np.nan
        return out

    def call(self, node: Node):
        name, args = node.value, node.args
        if name not in FUNCS:
            raise FormulaError(f"没有函数「{name}」", node.line, node.col)
        lo, hi, _ = FUNCS[name]
        if not lo <= len(args) <= hi:
            want = str(lo) if lo == hi else f"{lo}~{hi}"
            raise FormulaError(f"{name} 要 {want} 个参数，写了 {len(args)} 个", node.line, node.col)
        n, df = self.n, self.df
        S, K = self.series, self.const

        def col(key):
            return df[key].to_numpy(dtype=float)

        if name == "MA" or (name == "SMA" and len(args) == 2):
            return lib.sma(S(args[0]), K(args[1], "周期", 1))
        if name == "SMA":
            nn, m = K(args[1], "周期", 1), K(args[2], "权重", 1)
            if m > nn:
                raise FormulaError("SMA 的权重 M 不能大于周期 N", node.line, node.col)
            return lib.sma_tdx(S(args[0]), nn, m)
        if name in ("EMA", "EXPMA"):
            return lib.ema(S(args[0]), K(args[1], "周期", 1))
        if name == "WMA":
            return lib.wma(S(args[0]), K(args[1], "周期", 1))
        if name == "RMA":
            return lib.rma(S(args[0]), K(args[1], "周期", 1))
        if name == "DMA":
            a = self.scalar(args[1], "DMA 的系数")
            if not 0 < a < 1:
                raise FormulaError("DMA 的系数要在 0 和 1 之间", node.line, node.col)
            return pd.Series(S(args[0])).ewm(alpha=a, adjust=False).mean().to_numpy()
        if name == "REF":
            return lib.ref(S(args[0]), K(args[1], "根数"))
        if name in ("HHV", "LLV", "HIGHEST", "LOWEST"):
            x, w = S(args[0]), K(args[1], "周期")
            high = name in ("HHV", "HIGHEST")
            if w == 0:
                return (pd.Series(x).cummax() if high else pd.Series(x).cummin()).to_numpy()
            return lib.hhv(x, w) if high else lib.llv(x, w)
        if name in ("HHVBARS", "LLVBARS"):
            x, w = S(args[0]), K(args[1], "周期", 1)
            fn = np.nanargmax if name == "HHVBARS" else np.nanargmin
            out = np.full(n, np.nan)
            if n >= w:
                win = np.lib.stride_tricks.sliding_window_view(x, w)
                ok = ~np.isnan(win).all(axis=1)
                idx = np.full(len(win), np.nan)
                if ok.any():                  # 倒过来找：一样高（低）的取最近的那一根
                    back = win[ok][:, ::-1]
                    idx[ok] = fn(np.where(np.isnan(back), -np.inf if name == "HHVBARS" else np.inf, back), axis=1)
                out[w - 1:] = idx
            return out
        if name in ("SUM", "COUNT"):
            x, w = S(args[0]), K(args[1], "周期")
            if name == "COUNT":
                x = np.where(np.isnan(x), 0.0, (x != 0).astype(float))
            if w == 0:
                s = pd.Series(x)
                return s.cumsum().where(s.notna().cummax()).to_numpy()
            return lib.rsum(x, w)
        if name in ("EVERY", "EXIST"):
            x, w = S(args[0]), K(args[1], "周期", 1)
            cnt = lib.rsum(np.where(np.isnan(x), 0.0, (x != 0).astype(float)), w)
            with np.errstate(invalid="ignore"):
                out = (cnt >= w).astype(float) if name == "EVERY" else (cnt > 0).astype(float)
            out[np.isnan(cnt)] = np.nan
            return out
        if name == "STD":
            return lib.stdev(S(args[0]), K(args[1], "周期", 2), 1)
        if name == "STDP":
            return lib.stdev(S(args[0]), K(args[1], "周期", 1), 0)
        if name == "AVEDEV":
            return lib.avedev(S(args[0]), K(args[1], "周期", 1))
        if name == "SLOPE":
            x, w = S(args[0]), K(args[1], "周期", 2)
            out = np.full(n, np.nan)
            if n >= w:
                t = np.arange(w, dtype=float) - (w - 1) / 2
                win = np.lib.stride_tricks.sliding_window_view(x, w)
                out[w - 1:] = (win - win.mean(axis=1, keepdims=True)) @ t / (t @ t)
            return out
        if name in ("CROSS", "CROSS_ABOVE"):
            a, b = S(args[0]), S(args[1])
            return _cross(a, b, True)
        if name == "CROSS_BELOW":
            return _cross(S(args[0]), S(args[1]), False)
        if name == "BARSLAST":
            x = S(args[0])
            out = np.full(n, np.nan)
            last = None
            for i in range(n):
                if not np.isnan(x[i]) and x[i] != 0:
                    last = i
                if last is not None:
                    out[i] = i - last
            return out
        if name == "BARSCOUNT":
            x = S(args[0])
            valid = ~np.isnan(x)
            first = int(np.argmax(valid)) if valid.any() else n
            out = np.full(n, np.nan)
            out[first:] = np.arange(1, n - first + 1)
            return out
        if name == "BETWEEN":
            a, b, c = S(args[0]), S(args[1]), S(args[2])
            with np.errstate(invalid="ignore"):
                out = ((a >= np.fmin(b, c)) & (a <= np.fmax(b, c))).astype(float)
            out[np.isnan(a) | np.isnan(b) | np.isnan(c)] = np.nan
            return out
        if name in ("IF", "IFF"):
            cond, a, b = _logic(S(args[0])), S(args[1]), S(args[2])
            out = np.where(cond == 1, a, b)
            out[np.isnan(cond)] = np.nan
            return out
        if name in ("ABS", "SQRT", "LN", "LOG", "EXP", "SIGN", "FLOOR", "CEILING"):
            v = self.ev(args[0])
            fn = {"ABS": np.abs, "SQRT": np.sqrt, "LN": np.log, "LOG": np.log10, "EXP": np.exp, "SIGN": np.sign,
                  "FLOOR": np.floor, "CEILING": np.ceil}[name]
            with np.errstate(invalid="ignore", divide="ignore", over="ignore"):
                out = fn(np.asarray(v, dtype=float))
            if isinstance(v, np.ndarray):
                out[~np.isfinite(out)] = np.nan
                return out
            out = float(out)
            return out if math.isfinite(out) else math.nan
        if name == "ROUND":
            digits = K(args[1], "位数", 0, 10) if len(args) > 1 else 0
            v = self.ev(args[0])
            return np.round(v, digits) if isinstance(v, np.ndarray) else round(float(v), digits)
        if name in ("MAX", "MIN"):
            a, b = self.ev(args[0]), self.ev(args[1])
            if not isinstance(a, np.ndarray) and not isinstance(b, np.ndarray):
                return max(a, b) if name == "MAX" else min(a, b)
            fn = np.maximum if name == "MAX" else np.minimum
            return fn(_arr(a, n), _arr(b, n))
        if name == "POW":
            a, b = self.ev(args[0]), self.ev(args[1])
            with np.errstate(invalid="ignore", over="ignore", divide="ignore"):
                out = np.power(np.asarray(a, dtype=float), np.asarray(b, dtype=float))
            if isinstance(out, np.ndarray) and out.ndim:
                out = _arr(out, n).astype(float)
                out[~np.isfinite(out)] = np.nan
                return out
            out = float(out)
            return out if math.isfinite(out) else math.nan
        if name == "RSI":
            if len(args) == 2:
                return lib.compute_rsi(S(args[0]), K(args[1], "周期", 1))
            return lib.compute_rsi(col("close"), K(args[0], "周期", 1))
        if name == "ATR":
            w = K(args[0], "周期", 1)
            return lib.ind.atr(pd.Series(col("high")), pd.Series(col("low")), pd.Series(col("close")), w).to_numpy()
        if name == "TR":
            return lib.true_range(col("high"), col("low"), col("close"))
        if name.startswith("MACD_"):
            p = [K(a, "周期", 1) for a in args] + [12, 26, 9][len(args):]
            if p[0] >= p[1]:
                raise FormulaError("MACD 的快线周期要小于慢线周期", node.line, node.col)
            out = lib.compute("macd", {"fast": p[0], "slow": p[1], "signal": p[2]}, df)["outputs"]
            return out[{"MACD_DIF": "dif", "MACD_DEA": "dea", "MACD_HIST": "macd"}[name]]
        if name.startswith("KDJ_"):
            p = [K(a, "周期", 1) for a in args] + [9, 3, 3][len(args):]
            out = lib.compute("kdj", {"n": p[0], "m1": p[1], "m2": p[2]}, df)["outputs"]
            return out[name[-1].lower()]
        if name.startswith("BOLL_"):
            w = K(args[0], "周期", 2) if args else 20
            kk = self.scalar(args[1], "倍数") if len(args) > 1 else 2.0
            if not 0 < kk <= 10:
                raise FormulaError("布林线的倍数要在 0 到 10 之间", node.line, node.col)
            out = lib.compute("boll", {"n": w, "k": kk}, df)["outputs"]
            return out[{"BOLL_UPPER": "upper", "BOLL_MID": "mid", "BOLL_LOWER": "lower"}[name]]
        if name == "PCT_CHANGE":
            x, w = S(args[0]), K(args[1], "根数", 1)
            return lib.div(x, lib.ref(x, w)) - 1
        raise FormulaError(f"没有函数「{name}」", node.line, node.col)


def _cross(a: np.ndarray, b: np.ndarray, up: bool) -> np.ndarray:
    pa, pb = lib.ref(a, 1), lib.ref(b, 1)
    with np.errstate(invalid="ignore"):
        out = ((pa <= pb) & (a > b)) if up else ((pa >= pb) & (a < b))
    out = out.astype(float)
    out[np.isnan(a) | np.isnan(b) | np.isnan(pa) | np.isnan(pb)] = np.nan
    return out


# ------------------------------------------------------------------ 对外 ----

@dataclass
class Compiled:
    statements: list[Statement]
    outputs: list[str]                  # 输出线的名字（没名字的按顺序叫"线1""线2"）
    params: dict[str, float]


NAME_OK = re.compile(r"^[^\W\d]\w{0,19}$", re.UNICODE)


def check_params(params: dict | None) -> dict[str, float]:
    out: dict[str, float] = {}
    for k, v in (params or {}).items():
        key = str(k).upper()
        if not NAME_OK.match(key):
            raise FormulaError(f"参数名「{str(k)[:20]}」不行：要以字母或汉字开头，最长 20 个字")
        if key in SERIES or key in FUNCS or key in STYLE_WORDS or key in ("AND", "OR", "NOT"):
            raise FormulaError(f"参数名「{k}」和内置的名字重了")
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            raise FormulaError(f"参数「{k}」要是数字")
        out[key] = float(v)
        if len(out) > 16:
            raise FormulaError("参数最多 16 个")
    return out


def compile_formula(code: str, params: dict | None = None) -> Compiled:
    """只做分析和名字检查，不算。名字用之前要定义；函数和参数个数照白名单。"""
    if not isinstance(code, str) or not code.strip():
        raise FormulaError("公式是空的")
    if len(code) > MAX_LEN:
        raise FormulaError(f"公式太长（最多 {MAX_LEN} 个字符）")
    p = check_params(params)
    stmts = _Parser(tokenize(code)).program()
    known = set(p) | set(SERIES)
    outputs: list[str] = []
    unnamed = 0
    for st in stmts:
        if _tree_depth(st.expr) > MAX_TREE:
            raise FormulaError("这一句太长或嵌套太深了，拆成几句中间变量（名字 := 式子）", st.line, 1)
        _check_names(st.expr, known)
        if st.name is not None:
            up = st.name.upper()
            if up in SERIES or up in FUNCS or up in STYLE_WORDS or up in ("AND", "OR", "NOT"):
                raise FormulaError(f"「{st.name}」是内置的名字，换一个", st.line, 1)
            known.add(up)
        if st.kind == "out":
            if st.name is None:
                unnamed += 1
                outputs.append(f"线{unnamed}")
            else:
                outputs.append(st.name)
    if not outputs:
        raise FormulaError("没有输出：至少要有一句「名字: 式子」或者单独一个式子")
    if len(outputs) > MAX_OUTPUTS:
        raise FormulaError(f"最多 {MAX_OUTPUTS} 条输出线")
    return Compiled(stmts, outputs, p)


def _tree_depth(node: Node) -> int:
    deepest, stack = 0, [(node, 1)]
    while stack:
        n, d = stack.pop()
        deepest = max(deepest, d)
        stack.extend((a, d + 1) for a in n.args)
    return deepest


def _check_names(node: Node, known: set) -> None:
    if node.kind == "name" and node.value not in known:
        raise FormulaError(f"不认识的名字「{node.value}」（参数要先在页面上加，变量要先定义再用）", node.line, node.col)
    if node.kind == "call":
        if node.value not in FUNCS:
            raise FormulaError(f"没有函数「{node.value}」", node.line, node.col)
        lo, hi, _ = FUNCS[node.value]
        if not lo <= len(node.args) <= hi:
            want = str(lo) if lo == hi else f"{lo}~{hi}"
            raise FormulaError(f"{node.value} 要 {want} 个参数，写了 {len(node.args)} 个", node.line, node.col)
    for a in node.args:
        _check_names(a, known)


def run(code: str, df: pd.DataFrame, params: dict | None = None) -> list[dict]:
    """算公式，返回输出线：[{name, values, style, color, width}]。"""
    comp = compile_formula(code, params)
    ev = _Eval(df, comp.params)
    out: list[dict] = []
    unnamed = 0
    for st in comp.statements:
        try:
            value = ev.ev(st.expr)
        except FormulaError:
            raise
        except (OverflowError, ValueError, TypeError, ZeroDivisionError, MemoryError, RecursionError) as exc:
            raise FormulaError(f"算不了：{type(exc).__name__}", st.line, 1) from None
        arr = _arr(value, ev.n).astype(float)
        if st.name is not None:
            ev.vars[st.name.upper()] = value
        if st.kind == "out":
            if st.name is None:
                unnamed += 1
            style = {"style": "line", "color": None, "width": 1}
            for w in st.styles:
                k, v = STYLE_WORDS[w]
                style[k] = v
            out.append({"name": st.name or f"线{unnamed}", "values": arr, **style})
    return out


def condition(code: str, df: pd.DataFrame, params: dict | None = None) -> np.ndarray:
    """当条件用：最后一条输出，非 0 为真；无效（NaN）按不成立。返回 bool 数组。"""
    lines = run(code, df, params)
    v = np.asarray(lines[-1]["values"], dtype=float)
    return np.where(np.isnan(v), False, v != 0)
