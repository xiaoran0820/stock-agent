"""因子公式：在一个股票池的面板上算出每天每只股票的一个数。

和回测的条件表达式（`server/quant/expr.py`）一样不用 eval：先解析成语法树（解析用 expr.py 的 `_parse`，
同样的长度限制和中文标点处理），再逐个节点按白名单求值，不能访问属性、下标、导入，也就执行不了任意代码。
不同的是这里的值是"日期 × 股票"的表，结果是数而不是真假，还多了按天跨股票的运算（排名、标准化）。

只能往回看：所有按时间的运算都只用当天及以前的数据（`ref` 的天数至少 1，窗口都是往前数），
所以任何一天的值不会用到以后的数据。测试里把某天以后的数据改掉，那天及以前的值必须一模一样。

按时间的运算在每只股票**自己的交易日**上算（停牌的日子跳过，不当成没涨没跌）：20 日均线就是它最近 20 个
有行情的日子。停牌那天没有值，不进当天的截面。

参数：公式里可以写 `{n}` 这样的占位，取值另给（参数扫描就是换着值算）。
"""

from __future__ import annotations

import ast
import re
from datetime import date

import numpy as np
import pandas as pd

from ..quant.expr import ExprError, _parse
from .common import ResearchError
from .synthetic import synthetic_panel

MAX_WINDOW = 1000
MAX_NODES = 300
MIN_NAMES = 5               # 一天至少几只有值，排名、标准化才有意义

FIELDS = {
    "open": "开盘价（复权）", "high": "最高价（复权）", "low": "最低价（复权）", "close": "收盘价（复权）",
    "volume": "成交量（股）", "amount": "成交额（当时的真实股价 × 成交量）",
    "vwap": "均价，(最高 + 最低 + 收盘) / 3", "ret": "当天涨跌幅（复权，小数）",
}

DOC = """字段：open high low close（复权价） volume（股） amount（成交额） vwap（(H+L+C)/3） ret（当天涨跌幅）
按时间（每只股票自己的交易日，N 是往前数的天数，至少 1）：
  ref(x,N) N 天前的值    delta(x,N) x 减 N 天前    pct_change(x,N) N 天涨跌幅
  mean(x,N) / ma(x,N) 均值    ema(x,N) 指数均线    std(x,N) 标准差    sum(x,N) 求和
  highest(x,N) lowest(x,N) 最高 / 最低    ts_rank(x,N) 今天在最近 N 天里的位置（0~1）
  corr(x,y,N) cov(x,y,N) 相关系数 / 协方差    skew(x,N) kurt(x,N) 偏度 / 峰度    slope(x,N) 最近 N 天的直线斜率
  rsi(N) atr(N)
按天跨股票：cs_rank(x) 当天的排名（0~1）    cs_zscore(x) 当天标准化    cs_demean(x) 减去当天平均
逐个：abs(x) log(x) sqrt(x) sign(x) max(a,b) min(a,b) where(条件,a,b) clip(x,下限,上限)
运算符：+ - * /、比较（成立是 1，否则 0）、and or not；可以写 {n} 这样的参数占位"""

_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]{0,30})\}")


def fill_params(formula: str, params: dict | None) -> str:
    """把 {n} 换成给定的数。没给值的占位、不是数的值都报错。"""
    params = params or {}
    names = _PLACEHOLDER.findall(formula or "")
    missing = sorted({n for n in names if n not in params})
    if missing:
        raise ResearchError("公式里的参数没给值：" + "、".join(missing))

    def sub(m: re.Match) -> str:
        v = params[m.group(1)]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not np.isfinite(v):
            raise ResearchError(f"参数 {m.group(1)} 的值要是数")
        return repr(int(v)) if float(v).is_integer() else repr(float(v))

    return _PLACEHOLDER.sub(sub, formula)


def placeholders(formula: str) -> list[str]:
    return list(dict.fromkeys(_PLACEHOLDER.findall(formula or "")))


# ---------------------------------------------------------------- 按时间的运算 ----

def _gappy(valid: np.ndarray) -> np.ndarray:
    """哪些列中间有停牌（第一个有值的日子和最后一个之间有空）。"""
    t = valid.shape[0]
    any_ = valid.any(axis=0)
    first = np.where(any_, valid.argmax(axis=0), t)
    last = np.where(any_, t - 1 - valid[::-1].argmax(axis=0), -1)
    span = np.maximum(last - first + 1, 0)
    return valid.sum(axis=0) < span


def ts_apply(valid: np.ndarray, fn, *xs: np.ndarray) -> np.ndarray:
    """在每只股票自己的交易日上算 fn（fn 收几张 DataFrame，按列算，返回 DataFrame）。
    没有停牌空档的列一起算（开头没上市的那段是 NaN，滚动窗口自然跳过，结果和单独算一样）；有空档的逐列压紧了算。"""
    out = np.asarray(fn(*[pd.DataFrame(x) for x in xs]), dtype=float).copy()
    for j in np.flatnonzero(_gappy(valid)):
        rows = valid[:, j]
        part = fn(*[pd.DataFrame(x[rows, j]) for x in xs])
        out[:, j] = np.nan
        out[rows, j] = np.asarray(part, dtype=float)[:, 0]
    out[~valid] = np.nan
    return out


def _count(valid: np.ndarray) -> np.ndarray:
    """每只股票到今天为止有几天行情（今天算在内）。"""
    return np.cumsum(valid, axis=0)


def _rsi(close: np.ndarray, valid: np.ndarray, n: int) -> np.ndarray:
    def fn(c: pd.DataFrame) -> pd.DataFrame:
        d = c.diff()
        up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
        total = d.abs().ewm(alpha=1 / n, adjust=False).mean()
        return 100 * up / total.replace(0, np.nan)
    out = ts_apply(valid, fn, close)
    out[_count(valid) <= n] = np.nan             # 前 n 天还没算稳
    return out


def _atr(high, low, close, valid, n: int) -> np.ndarray:
    def fn(h: pd.DataFrame, lo: pd.DataFrame, c: pd.DataFrame) -> pd.DataFrame:
        prev = c.shift(1)
        tr = np.maximum(np.maximum(h - lo, (h - prev).abs()), (lo - prev).abs())
        return pd.DataFrame(tr).rolling(n, min_periods=n).mean()
    return ts_apply(valid, fn, high, low, close)


def _slope(x: pd.DataFrame, n: int) -> pd.DataFrame:
    t = pd.DataFrame(np.repeat(np.arange(len(x), dtype=float)[:, None], x.shape[1], axis=1), index=x.index,
                     columns=x.columns)
    t = t.where(x.notna())
    return x.rolling(n, min_periods=n).cov(t) / t.rolling(n, min_periods=n).var()


# ---------------------------------------------------------------- 跨股票的运算 ----

def cs_rank(x: np.ndarray) -> np.ndarray:
    """当天的排名，换成 0~1（最小 0、最大 1，并列取平均）。当天有值的不到 MIN_NAMES 只就没有排名。"""
    df = pd.DataFrame(x)
    cnt = df.notna().sum(axis=1).to_numpy()
    r = df.rank(axis=1, method="average").to_numpy()
    with np.errstate(invalid="ignore", divide="ignore"):
        out = (r - 1) / (cnt[:, None] - 1)
    out[cnt < MIN_NAMES] = np.nan
    return out


def _row_stats(x: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """每天（每行）有值的只数、平均、样本标准差；没有值的行是 NaN（不出"空切片"的警告）。"""
    ok = np.isfinite(x)
    cnt = ok.sum(axis=1)
    z = np.where(ok, x, 0.0)
    with np.errstate(invalid="ignore", divide="ignore"):
        mu = z.sum(axis=1) / cnt
        var = (np.where(ok, (x - mu[:, None]) ** 2, 0.0)).sum(axis=1) / (cnt - 1)
    return cnt, mu, np.sqrt(var)


def cs_zscore(x: np.ndarray) -> np.ndarray:
    """当天减平均再除以标准差。当天有值的不到 MIN_NAMES 只、或者都一样（标准差是 0）就没有值。"""
    cnt, mu, sd = _row_stats(x)
    with np.errstate(invalid="ignore", divide="ignore"):
        out = (x - mu[:, None]) / sd[:, None]
    out[(cnt < MIN_NAMES) | ~(sd > 0)] = np.nan
    out[~np.isfinite(out)] = np.nan
    return out


def cs_demean(x: np.ndarray) -> np.ndarray:
    cnt, mu, _ = _row_stats(x)
    out = x - mu[:, None]
    out[cnt < MIN_NAMES] = np.nan
    return out


# ---------------------------------------------------------------- 求值 ----

def _int(v, name: str) -> int:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or int(v) != v:
        raise ResearchError(f"{name} 的天数必须是整数")
    n = int(v)
    if not 1 <= n <= MAX_WINDOW:
        raise ResearchError(f"{name} 的天数要在 1 到 {MAX_WINDOW} 之间（只能往回看）")
    return n


def _arr(v, name: str) -> np.ndarray:
    if not isinstance(v, np.ndarray):
        raise ResearchError(f"{name} 的第一个参数要是字段或算出来的表，例如 close")
    return v


class _Evaluator:
    def __init__(self, panel) -> None:
        self.p = panel
        self.valid = panel.valid
        self.member = getattr(panel, "member", None)      # 有名单的池：截面运算只在当天的成分股里做
        self.count = 0
        self.windows: list[int] = []

    def field(self, name: str) -> np.ndarray:
        p = self.p
        if name == "vwap":
            return (p.high + p.low + p.close) / 3
        if name == "ret":
            return ts_apply(self.valid, lambda c: c / c.shift(1) - 1, p.close)
        return np.array(p.field(name), dtype=float)

    def call(self, name: str, a: list):
        def need(lo: int, hi: int | None = None) -> None:
            hi = lo if hi is None else hi
            if not lo <= len(a) <= hi:
                want = str(lo) if lo == hi else f"{lo}~{hi}"
                raise ResearchError(f"{name} 需要 {want} 个参数，给了 {len(a)} 个")

        v = self.valid
        rolling = {"mean": "mean", "ma": "mean", "sum": "sum", "std": "std", "highest": "max", "lowest": "min",
                   "skew": "skew", "kurt": "kurt"}
        if name in rolling:
            need(2)
            x, n = _arr(a[0], name), _int(a[1], name)
            self.windows.append(n)
            method = rolling[name]
            return ts_apply(v, lambda d: getattr(d.rolling(n, min_periods=n), method)(), x)
        if name == "ema":
            need(2)
            x, n = _arr(a[0], name), _int(a[1], name)
            self.windows.append(n)
            return ts_apply(v, lambda d: d.ewm(span=n, adjust=False).mean(), x)
        if name in ("ref", "delta", "pct_change"):
            need(2)
            x, n = _arr(a[0], name), _int(a[1], name)
            self.windows.append(n)
            if name == "ref":
                return ts_apply(v, lambda d: d.shift(n), x)
            if name == "delta":
                return ts_apply(v, lambda d: d - d.shift(n), x)
            return ts_apply(v, lambda d: d / d.shift(n) - 1, x)
        if name == "ts_rank":
            need(2)
            x, n = _arr(a[0], name), _int(a[1], name)
            self.windows.append(n)
            return ts_apply(v, lambda d: (d.rolling(n, min_periods=n).rank() - 1) / max(n - 1, 1), x)
        if name in ("corr", "cov"):
            need(3)
            x, y, n = _arr(a[0], name), _arr(a[1], name), _int(a[2], name)
            self.windows.append(n)
            if name == "corr":
                return ts_apply(v, lambda d, e: d.rolling(n, min_periods=n).corr(e), x, y)
            return ts_apply(v, lambda d, e: d.rolling(n, min_periods=n).cov(e), x, y)
        if name == "slope":
            need(2)
            x, n = _arr(a[0], name), _int(a[1], name)
            self.windows.append(n)
            return ts_apply(v, lambda d: _slope(d, n), x)
        if name == "rsi":
            need(1)
            n = _int(a[0], name)
            self.windows.append(n)
            return _rsi(self.p.close, v, n)
        if name == "atr":
            need(1)
            n = _int(a[0], name)
            self.windows.append(n)
            return _atr(self.p.high, self.p.low, self.p.close, v, n)
        if name in ("cs_rank", "cs_zscore", "cs_demean"):
            need(1)
            x = _arr(a[0], name)
            if self.member is not None:
                x = np.where(self.member, x, np.nan)
            return {"cs_rank": cs_rank, "cs_zscore": cs_zscore, "cs_demean": cs_demean}[name](x)
        if name in ("abs", "log", "sqrt", "sign"):
            need(1)
            x = a[0]
            with np.errstate(invalid="ignore", divide="ignore"):
                if name == "abs":
                    return np.abs(x)
                if name == "sign":
                    return np.sign(x)
                if name == "log":
                    return np.where(np.asarray(x) > 0, np.log(np.where(np.asarray(x) > 0, x, 1.0)), np.nan)
                return np.where(np.asarray(x) >= 0, np.sqrt(np.abs(x)), np.nan)
        if name in ("max", "min"):
            need(2)
            fn = np.fmax if name == "max" else np.fmin
            return fn(a[0], a[1])
        if name == "where":
            need(3)
            c = np.asarray(a[0], dtype=float)
            out = np.where(c > 0.5, a[1], a[2])
            return np.where(np.isfinite(c), out, np.nan) if isinstance(out, np.ndarray) else out
        if name == "clip":
            need(3)
            lo, hi = a[1], a[2]
            if not all(isinstance(z, (int, float)) and not isinstance(z, bool) for z in (lo, hi)) or lo > hi:
                raise ResearchError("clip 的下限、上限要是数，且下限不大于上限")
            return np.clip(a[0], lo, hi)
        raise ResearchError(f"不认识的函数：{name}。能用的见公式说明")

    def ev(self, node: ast.AST):
        self.count += 1
        if self.count > MAX_NODES:
            raise ResearchError("公式太复杂了")
        if isinstance(node, ast.Expression):
            return self.ev(node.body)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
                return node.value
            raise ResearchError("公式里只能出现数字、字段和函数")
        if isinstance(node, ast.Name):
            key = node.id.lower()
            if key in FIELDS:
                return self.field(key)
            raise ResearchError(f"不认识的名字：{node.id}（字段有 {' '.join(FIELDS)}）")
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.keywords:
                raise ResearchError("只能调用说明里列出的函数，不支持关键字参数")
            return self.call(node.func.id.lower(), [self.ev(x) for x in node.args])
        if isinstance(node, ast.UnaryOp):
            x = self.ev(node.operand)
            if isinstance(node.op, ast.USub):
                return -x
            if isinstance(node.op, ast.UAdd):
                return x
            if isinstance(node.op, (ast.Not, ast.Invert)):
                return _not(x)
            raise ResearchError("不支持的运算符")
        if isinstance(node, ast.BinOp):
            x, y = self.ev(node.left), self.ev(node.right)
            with np.errstate(invalid="ignore", divide="ignore", over="ignore"):
                if isinstance(node.op, ast.Add):
                    return x + y
                if isinstance(node.op, ast.Sub):
                    return x - y
                if isinstance(node.op, ast.Mult):
                    return x * y
                if isinstance(node.op, ast.Div):
                    if not isinstance(y, np.ndarray) and y == 0:
                        raise ResearchError("除数不能为 0")
                    out = np.true_divide(x, y)
                    return np.where(np.isfinite(out), out, np.nan) if isinstance(out, np.ndarray) else out
                if isinstance(node.op, ast.BitAnd):
                    return _logic(x, y, True)
                if isinstance(node.op, ast.BitOr):
                    return _logic(x, y, False)
            raise ResearchError("不支持的运算符（只有 + - * /）")
        if isinstance(node, ast.BoolOp):
            vals = [self.ev(z) for z in node.values]
            out = vals[0]
            for z in vals[1:]:
                out = _logic(out, z, isinstance(node.op, ast.And))
            return out
        if isinstance(node, ast.Compare):
            left = self.ev(node.left)
            out = None
            for op, comp in zip(node.ops, node.comparators):
                right = self.ev(comp)
                ops = {ast.Gt: np.greater, ast.GtE: np.greater_equal, ast.Lt: np.less, ast.LtE: np.less_equal,
                       ast.Eq: np.equal, ast.NotEq: np.not_equal}
                fn = ops.get(type(op))
                if fn is None:
                    raise ResearchError("不支持的比较")
                with np.errstate(invalid="ignore"):
                    cur = _num_bool(fn(left, right), left, right)
                out = cur if out is None else _logic(out, cur, True)
                left = right
            return out
        raise ResearchError(f"公式里有不支持的写法：{type(node).__name__}")


def _num_bool(result, *inputs):
    """比较的结果：成立 1、不成立 0，两边有一个是空就是空。"""
    out = np.asarray(result, dtype=float)
    for z in inputs:
        if isinstance(z, np.ndarray):
            out = np.where(np.isfinite(z), out, np.nan)
    return out


def _logic(x, y, is_and: bool):
    a, b = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    with np.errstate(invalid="ignore"):
        out = np.where((a > 0.5) & (b > 0.5), 1.0, 0.0) if is_and else np.where((a > 0.5) | (b > 0.5), 1.0, 0.0)
    return np.where(np.isfinite(a) & np.isfinite(b), out, np.nan)


def _not(x):
    a = np.asarray(x, dtype=float)
    return np.where(np.isfinite(a), np.where(a > 0.5, 0.0, 1.0), np.nan)


def parse(formula: str, params: dict | None = None) -> ast.Expression:
    text = fill_params(formula, params)
    try:
        return _parse(text)
    except ExprError as exc:
        raise ResearchError(str(exc).replace("条件表达式", "公式").replace("表达式", "公式")) from None


def evaluate(panel, formula: str, params: dict | None = None) -> np.ndarray:
    """在面板上算公式，返回"日期 × 股票"的数（没有行情、没算出来的格子是 NaN）。"""
    return _run(panel, formula, params)[0]


def _run(panel, formula: str, params: dict | None) -> tuple[np.ndarray, "_Evaluator"]:
    tree = parse(formula, params)
    ev = _Evaluator(panel)
    try:
        value = ev.ev(tree)
    except ResearchError:
        raise
    except (OverflowError, MemoryError):
        raise ResearchError("公式里的数太大，算不了") from None
    except (TypeError, ValueError) as exc:
        raise ResearchError(f"公式算不了：{exc}") from None
    if not isinstance(value, np.ndarray) or value.shape != panel.close.shape:
        raise ResearchError("公式的结果要随股票和日期变化，例如 -pct_change(close, 20)，不能只是一个数")
    out = np.asarray(value, dtype=float).copy()
    out[~np.isfinite(out)] = np.nan
    out[~panel.valid] = np.nan
    member = getattr(panel, "member", None)
    if member is not None:                               # 不在当天名单里的不出值（进名单以前的行情照样用来算窗口）
        out[~member] = np.nan
    return out, ev


def check(formula: str, params: dict | None = None) -> dict:
    """检查写法：在一份很小的模拟数据上试算一遍（天数写错、参数个数不对、结果不随股票变这类问题当场报出来），
    返回用到的最长窗口（要预热多少天）和参数占位。"""
    panel, _ = synthetic_panel(MIN_NAMES + 1, date(2020, 1, 1), date(2020, 2, 28), seed=0)
    _, ev = _run(panel, formula, params)
    return {"ok": True, "longest_window": max(ev.windows, default=0), "params": placeholders(formula)}
