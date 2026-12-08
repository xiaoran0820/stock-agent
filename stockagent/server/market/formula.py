"""选股公式：在原有选股（stockagent/screen.py）的股票池、字段、剔除项上，用一行公式写条件。2026-12-08 起。

原有的选股一点没改：这里只借用它的股票池（screen._load_pool）、字段表（screen.FIELDS）、剔除项和结果里的字段格式。

公式的写法（TalyxTerminal 的公式选股也是这几样：比较可以连写、between、rank 百分位、缺数据按不符合）：
- 字段用英文名或中文名：`pe_ttm`、`市盈率`、`近20日涨跌幅`、`5日主力净流入`……（见 meta 里的字段表）；
- 数可以带单位：`100亿`、`5000万`；百分比字段本来就是百分数，`5%` 和 `5` 一样；
- 算术 `+ - * /`，比较 `> >= < <= == !=`，比较可以连写：`0 < pe_ttm < 20`；
- 逻辑 `and or not`（也可以写 `&& || !`）；
- 函数：abs、sqrt、log（自然对数）、min、max、between(x, 下限, 上限)（含两头）、
  rank(x)：x 在这个股票池（剔除以后）里的百分位，最大的是 100、最小的是 0。
缺数据：缺了的字段参与的比较算"不知道"，最后是"不知道"的按不符合处理（和原有选股一样），并说明有几只缺数据。
除以 0、负数开方、非正数取对数也算缺数据。

安全：自己写的词法分析和语法分析，只认上面这些记号，不用 eval，也不碰 Python 的语法树；长度、节点数、嵌套层数都有上限。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
from dataclasses import dataclass
from datetime import datetime

from ... import screen
from ...markets import CN_TZ, MARKET_TZ, market_status

MAX_LEN = 500
MAX_NODES = 200
MAX_DEPTH = 40
DEFAULT_LIMIT = 30
MAX_LIMIT = 100

FUNCS = {   # 名字: (最少参数, 最多参数, 返回类型, 说明)
    "abs": (1, 1, "num", "绝对值"),
    "sqrt": (1, 1, "num", "平方根（负数算缺数据）"),
    "log": (1, 1, "num", "自然对数（0 和负数算缺数据）"),
    "min": (2, 8, "num", "几个数里最小的"),
    "max": (2, 8, "num", "几个数里最大的"),
    "between": (3, 3, "bool", "between(x, 下限, 上限)：x 在两者之间（含两头）"),
    "rank": (1, 1, "num", "在这个股票池（剔除以后）里的百分位：最大 100，最小 0"),
}
UNITS = {"万": 1e4, "亿": 1e8, "%": 1.0}
CMP = ("<", "<=", ">", ">=", "==", "!=")
LIMITATIONS = ["自己写的公式没有经过任何检验；同一段行情上反复改公式、挑结果最好看的那个，等于事后挑选。",
               "公式只用这个股票池快照里就有的数据；要逐只查的（距 52 周高低点、技术条件）请用原来的条件选股。"]
EXAMPLES = [
    {"formula": "0 < 市盈率 < 20 and 市净率 < 2 and 总市值 > 100亿", "help": "低估值的大中盘股"},
    {"formula": "近20日涨跌幅 > 10 and between(换手率, 2, 10)", "help": "近一个月涨了一成以上、换手率在 2%~10% 的"},
    {"formula": "rank(近60日涨跌幅) > 90 and 成交额 > 5亿", "help": "近 60 日涨幅排在池子前 10%、成交活跃的"},
    {"formula": "abs(涨跌幅) < 1 and 量比 > 2", "help": "今天放量但价格没怎么动的"},
    {"formula": "主力净流入 / 成交额 > 0.1 and 涨跌幅 > 0", "help": "主力净流入占成交额一成以上、今天收涨的"},
]


class FormulaError(ValueError):
    def __init__(self, message: str, pos: int | None = None) -> None:
        super().__init__(message)
        self.pos = pos


# ------------------------------------------------------------ 字段名 ----

def _aliases() -> dict[str, str]:
    """中文名 -> 字段。"市盈率(TTM)" 这种带括号的再给一个去掉括号的名字。"""
    out: dict[str, str] = {}
    for key, f in screen.FIELDS.items():
        out[key.lower()] = key
        label = f.label.replace(" ", "")
        out[label] = key
        short = re.sub(r"[（(].*?[)）]", "", label)
        if short and short != label:
            out.setdefault(short, key)
    return out


ALIASES = _aliases()
# 带括号的中文名（"市盈率(TTM)"）在词法上会被拆成函数调用，先整个认出来；长的先比
_PAREN_NAMES = sorted((a for a in ALIASES if "(" in a), key=len, reverse=True)

# ------------------------------------------------------------ 词法 ----

_FULLWIDTH = str.maketrans({"（": "(", "）": ")", "，": ",", "＞": ">", "＜": "<", "＝": "=", "！": "!", "＋": "+",
                            "－": "-", "＊": "*", "／": "/", "％": "%", "　": " "})
_CJK = "一-鿿"
_RE_NUM = re.compile(r"\d+(?:\.\d+)?(?:[eE][+-]?\d+)?")
_RE_IDENT = re.compile(rf"[A-Za-z_{_CJK}][A-Za-z0-9_{_CJK}]*")
_RE_DIGIT_IDENT = re.compile(rf"\d+[{_CJK}][A-Za-z0-9_{_CJK}]*")
_OPS = ["<=", ">=", "==", "!=", "<>", "&&", "||", "<", ">", "=", "+", "-", "*", "/", "(", ")", ",", "!"]


@dataclass
class Tok:
    kind: str          # num | ident | op | end
    value: object
    pos: int


def tokenize(text: str) -> list[Tok]:
    raw = str(text or "")
    if len(raw) > MAX_LEN:
        raise FormulaError(f"公式最长 {MAX_LEN} 个字符")
    src = raw.replace("≥", ">=").replace("≤", "<=").translate(_FULLWIDTH)
    out: list[Tok] = []
    i = 0
    while i < len(src):
        c = src[i]
        if c.isspace():
            i += 1
            continue
        whole = next((a for a in _PAREN_NAMES if src.startswith(a, i)), None)
        if whole:
            out.append(Tok("ident", whole, i))
            i += len(whole)
            continue
        m = _RE_DIGIT_IDENT.match(src, i)
        if m and m.group(0).lstrip("0123456789")[:1] not in UNITS:          # 5日主力净流入是字段，100亿是数
            out.append(Tok("ident", m.group(0), i))
            i = m.end()
            continue
        m = _RE_NUM.match(src, i)
        if m:
            value = float(m.group(0))
            if not math.isfinite(value) or value > 1e18:
                raise FormulaError("数太大了", i)
            j = m.end()
            if j < len(src) and src[j] in UNITS:
                value *= UNITS[src[j]]
                j += 1
            out.append(Tok("num", value, i))
            i = j
            continue
        if c == "." and i + 1 < len(src) and src[i + 1].isdigit():
            raise FormulaError("小数前面要写 0，比如 0.5", i)
        m = _RE_IDENT.match(src, i)
        if m:
            word = m.group(0)
            low = word.lower()
            if low in ("and", "or", "not"):
                out.append(Tok("op", low, i))
            else:
                out.append(Tok("ident", word, i))
            i = m.end()
            continue
        for op in _OPS:
            if src.startswith(op, i):
                norm = {"<>": "!=", "=": "==", "&&": "and", "||": "or", "!": "not"}.get(op, op)
                out.append(Tok("op", norm, i))
                i += len(op)
                break
        else:
            raise FormulaError(f"认不出「{c}」", i)
    out.append(Tok("end", None, len(src)))
    return out


# ------------------------------------------------------------ 语法 ----
# 节点：("num", v) ("field", key) ("neg", x) ("bin", op, a, b) ("cmp", [ops], [xs]) ("and", a, b) ("or", a, b)
#       ("not", x) ("call", name, [args])；每个节点最后再带一个位置。

_BP = {"or": 10, "and": 20, **{op: 40 for op in CMP}, "+": 50, "-": 50, "*": 60, "/": 60}


class _Parser:
    def __init__(self, toks: list[Tok]) -> None:
        self.toks = toks
        self.i = 0
        self.nodes = 0
        self.depth = 0

    def peek(self) -> Tok:
        return self.toks[self.i]

    def take(self) -> Tok:
        t = self.toks[self.i]
        self.i += 1
        return t

    def node(self, *parts):
        self.nodes += 1
        if self.nodes > MAX_NODES:
            raise FormulaError(f"公式太长了（最多 {MAX_NODES} 个部分）")
        return parts

    def expect(self, op: str) -> Tok:
        t = self.take()
        if t.kind != "op" or t.value != op:
            raise FormulaError(f"这里应该是「{op}」", t.pos)
        return t

    def parse(self):
        if self.peek().kind == "end":
            raise FormulaError("公式是空的", 0)
        tree = self.expr(0)
        t = self.peek()
        if t.kind != "end":
            raise FormulaError("这里多了东西（是不是少了 and / or？）", t.pos)
        return tree

    def expr(self, rbp: int):
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise FormulaError(f"嵌套太深了（最多 {MAX_DEPTH} 层）")
        left = self.nud(self.take())
        while True:
            t = self.peek()
            bp = _BP.get(t.value, 0) if t.kind == "op" else 0
            if bp <= rbp:
                break
            self.take()
            left = self.led(t, left)
        self.depth -= 1
        return left

    def nud(self, t: Tok):
        if t.kind == "num":
            return self.node("num", t.value, t.pos)
        if t.kind == "ident":
            name = str(t.value)
            if self.peek().kind == "op" and self.peek().value == "(":
                fn = name.lower()
                if fn not in FUNCS:
                    raise FormulaError(f"没有「{name}」这个函数，能用的有：{'、'.join(FUNCS)}", t.pos)
                self.take()
                args = []
                if not (self.peek().kind == "op" and self.peek().value == ")"):
                    while True:
                        args.append(self.expr(0))
                        if self.peek().kind == "op" and self.peek().value == ",":
                            self.take()
                            continue
                        break
                self.expect(")")
                lo, hi = FUNCS[fn][:2]
                if not lo <= len(args) <= hi:
                    want = f"{lo}" if lo == hi else f"{lo}~{hi}"
                    raise FormulaError(f"{fn} 要 {want} 个参数，给了 {len(args)} 个", t.pos)
                return self.node("call", fn, args, t.pos)
            key = ALIASES.get(name) or ALIASES.get(name.lower())
            if key is None:
                raise FormulaError(f"没有「{name}」这个字段", t.pos)
            return self.node("field", key, t.pos)
        if t.kind == "op":
            if t.value == "(":
                inner = self.expr(0)
                self.expect(")")
                return inner
            if t.value == "-":
                return self.node("neg", self.expr(70), t.pos)
            if t.value == "+":
                return self.expr(70)
            if t.value == "not":
                return self.node("not", self.expr(30), t.pos)
        if t.kind == "end":
            raise FormulaError("公式没写完", t.pos)
        raise FormulaError(f"这里不该是「{t.value}」", t.pos)

    def led(self, t: Tok, left):
        op = t.value
        if op in ("and", "or"):
            return self.node(op, left, self.expr(_BP[op]), t.pos)
        if op in CMP:
            ops, xs = [op], [left, self.expr(_BP[op])]
            while self.peek().kind == "op" and self.peek().value in CMP:
                ops.append(self.take().value)
                xs.append(self.expr(_BP[op]))
            return self.node("cmp", ops, xs, t.pos)
        return self.node("bin", op, left, self.expr(_BP[op]), t.pos)


def _type(n) -> str:
    """检查类型：数（num）还是条件（bool）。对不上就报错，指出位置。"""
    tag = n[0]
    if tag in ("num", "field"):
        return "num"
    if tag == "neg":
        _need(n[1], "num", "负号后面要是数")
        return "num"
    if tag == "bin":
        _need(n[2], "num", f"「{n[1]}」两边要是数")
        _need(n[3], "num", f"「{n[1]}」两边要是数")
        return "num"
    if tag == "cmp":
        for x in n[2]:
            _need(x, "num", "比较的两边要是数（条件和条件之间用 and / or 连）")
        return "bool"
    if tag in ("and", "or"):
        _need(n[1], "bool", f"「{tag}」两边要是条件（比如 市盈率 < 20）")
        _need(n[2], "bool", f"「{tag}」两边要是条件（比如 市盈率 < 20）")
        return "bool"
    if tag == "not":
        _need(n[1], "bool", "not 后面要是条件")
        return "bool"
    if tag == "call":
        for x in n[2]:
            _need(x, "num", f"{n[1]} 的参数要是数")
        return FUNCS[n[1]][2]
    raise FormulaError("公式认不出来")  # pragma: no cover


def _need(n, kind: str, message: str) -> None:
    if _type(n) != kind:
        raise FormulaError(message, n[-1])


def _fields(n, out: list[str]) -> list[str]:
    if n[0] == "field":
        if n[1] not in out:
            out.append(n[1])
    elif n[0] in ("neg", "not"):
        _fields(n[1], out)
    elif n[0] == "bin":
        _fields(n[2], out)
        _fields(n[3], out)
    elif n[0] in ("and", "or"):
        _fields(n[1], out)
        _fields(n[2], out)
    elif n[0] in ("cmp", "call"):
        for x in n[2]:
            _fields(x, out)
    return out


@dataclass
class Formula:
    text: str
    tree: tuple
    fields: list[str]


def parse(text: str) -> Formula:
    text = str(text or "").strip()
    tree = _Parser(tokenize(text)).parse()
    if _type(tree) != "bool":
        raise FormulaError("公式最后要是一个条件（比如 市盈率 < 20），不能只是一个数", 0)
    return Formula(text, tree, _fields(tree, []))


# ------------------------------------------------------------ 求值 ----

def _finite(v):
    if v is None or isinstance(v, bool):
        return v
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _arith(op: str, a, b):
    if a is None or b is None:
        return None
    if op == "+":
        r = a + b
    elif op == "-":
        r = a - b
    elif op == "*":
        r = a * b
    else:
        if b == 0:
            return None
        r = a / b
    return r if math.isfinite(r) else None


def _compare(op: str, a, b):
    if a is None or b is None:
        return None
    return {"<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b, "==": a == b, "!=": a != b}[op]


def _and(a, b):
    if a is False or b is False:
        return False
    if a is None or b is None:
        return None
    return True


def _or(a, b):
    if a is True or b is True:
        return True
    if a is None or b is None:
        return None
    return False


def _rank(values: list) -> list:
    known = sorted((v, i) for i, v in enumerate(values) if v is not None)
    out: list = [None] * len(values)
    m = len(known)
    j = 0
    while j < m:
        k = j
        while k + 1 < m and known[k + 1][0] == known[j][0]:
            k += 1
        avg = (j + k) / 2                                   # 并列的取平均名次
        pct = 100.0 if m == 1 else avg / (m - 1) * 100
        for t in range(j, k + 1):
            out[known[t][1]] = pct
        j = k + 1
    return out


def _call(name: str, args: list[list], n: int) -> list:
    if name == "rank":
        return _rank(args[0])
    out = []
    for i in range(n):
        xs = [a[i] for a in args]
        if any(x is None for x in xs):
            out.append(None)
            continue
        if name == "abs":
            out.append(abs(xs[0]))
        elif name == "sqrt":
            out.append(math.sqrt(xs[0]) if xs[0] >= 0 else None)
        elif name == "log":
            out.append(math.log(xs[0]) if xs[0] > 0 else None)
        elif name == "min":
            out.append(min(xs))
        elif name == "max":
            out.append(max(xs))
        elif name == "between":
            out.append(xs[1] <= xs[0] <= xs[2])
    return out


def evaluate(f: Formula | str, rows: list[dict]) -> list:
    """对一批行逐个求值，返回 True / False / None（缺数据）的列表。rank 在这批行里算百分位。"""
    if isinstance(f, str):
        f = parse(f)
    n = len(rows)

    def ev(node) -> list:
        tag = node[0]
        if tag == "num":
            return [node[1]] * n
        if tag == "field":
            return [_finite(r.get(node[1])) for r in rows]
        if tag == "neg":
            return [None if x is None else -x for x in ev(node[1])]
        if tag == "bin":
            a, b = ev(node[2]), ev(node[3])
            return [_arith(node[1], x, y) for x, y in zip(a, b)]
        if tag == "cmp":
            cols = [ev(x) for x in node[2]]
            out = []
            for i in range(n):
                res = True
                for k, op in enumerate(node[1]):
                    res = _and(res, _compare(op, cols[k][i], cols[k + 1][i]))
                out.append(res)
            return out
        if tag == "and":
            return [_and(x, y) for x, y in zip(ev(node[1]), ev(node[2]))]
        if tag == "or":
            return [_or(x, y) for x, y in zip(ev(node[1]), ev(node[2]))]
        if tag == "not":
            return [None if x is None else not x for x in ev(node[1])]
        if tag == "call":
            return _call(node[1], [ev(x) for x in node[2]], n)
        raise FormulaError("公式认不出来")  # pragma: no cover

    return ev(f.tree)


# ------------------------------------------------------------ 跑一次 ----

def check(text: str, universe: str | None = None) -> dict:
    """页面边写边查：能不能用、用到了哪些字段。"""
    try:
        f = parse(text)
    except FormulaError as exc:
        return {"ok": False, "error": str(exc), "pos": exc.pos}
    out = {"ok": True, "fields": [{"key": k, "label": screen.FIELDS[k].label} for k in f.fields]}
    if universe:
        u = screen.UNIVERSES.get(universe)
        if u is None:
            return {"ok": False, "error": f"没有名为 {universe!r} 的股票池", "pos": None}
        try:
            _check_fields(u, f)
        except FormulaError as exc:
            return {"ok": False, "error": str(exc), "pos": exc.pos}
    return out


def _check_fields(u, f: Formula) -> None:
    for key in f.fields:
        stage = screen._stage(u, key)
        if stage == 0:
            raise FormulaError(f"{u.name}没有「{screen.FIELDS[key].label}」这个数据")
        if stage == 2:
            raise FormulaError(f"「{screen.FIELDS[key].label}」要逐只查，公式里不能用；请用原来的条件选股")


def meta() -> dict:
    fields = []
    for key, f in screen.FIELDS.items():
        names = [a for a, k in ALIASES.items() if k == key and a != key.lower()]
        fields.append({**f.public(), "names": names})
    return {"fields": fields, "functions": [{"name": k, "help": v[3]} for k, v in FUNCS.items()],
            "operators": ["+", "-", "*", "/", ">", ">=", "<", "<=", "==", "!=", "and", "or", "not"],
            "units": {"万": 1e4, "亿": 1e8},
            "universes": [{"id": u.id, "name": u.name, "market": u.market,
                           "fields": [k for k in screen.FIELDS if screen._stage(u, k) == 1]}
                          for u in screen.UNIVERSES.values()],
            "exclusions": screen.EXCLUSIONS, "examples": EXAMPLES, "limits": {"max_len": MAX_LEN, "max_limit": MAX_LIMIT},
            "limitations": LIMITATIONS, "disclaimer": screen.DISCLAIMER}


def run_key(result: dict) -> str:
    """记录的去重键：数据日期 + 请求（股票池、公式、排序、剔除项、只数）。"""
    req = {k: result.get(k) for k in ("formula", "sort", "exclude", "limit")}
    req["universe"] = (result.get("universe") or {}).get("id")
    req["list"] = (result.get("universe") or {}).get("list_id")
    digest = hashlib.sha1(json.dumps(req, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]
    day = str(result.get("as_of") or result.get("fetched_at") or "")[:10]
    return f"{day}|{digest}"


def run(universe: str, text: str, sort: dict | None = None, limit: int = DEFAULT_LIMIT,
        exclude: list | None = None, watchlist: list[dict] | None = None, list_info: dict | None = None) -> dict:
    """跑一次公式选股。请求不合法抛 FormulaError（400），数据源出问题抛 DataError（502）。"""
    started = time.time()
    u = screen.UNIVERSES.get(str(universe or ""))
    if u is None:
        raise FormulaError(f"没有名为 {universe!r} 的股票池，可用：{'、'.join(screen.UNIVERSES)}")
    f = parse(text)
    _check_fields(u, f)
    sort = sort or {"field": "market_cap", "direction": "desc"}
    sort_field, direction = str(sort.get("field") or "market_cap"), str(sort.get("direction") or "desc")
    if sort_field not in screen.FIELDS or direction not in screen.DIRECTIONS:
        raise FormulaError("排序的字段或方向不对")
    if screen._stage(u, sort_field) != 1:
        raise FormulaError(f"{u.name}不能按「{screen.FIELDS[sort_field].label}」排序")
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        raise FormulaError("只数应为整数") from None
    if not 1 <= limit <= MAX_LIMIT:
        raise FormulaError(f"只数应在 1 ~ {MAX_LIMIT} 之间")
    if exclude is None:
        excl = {e["id"] for e in screen.EXCLUSIONS if e["default"]}
    else:
        if not isinstance(exclude, list) or any(str(x) not in screen.EXCLUSION_IDS for x in exclude):
            raise FormulaError(f"剔除项只能从这些里选：{'、'.join(screen.EXCLUSION_IDS)}")
        excl = {str(x) for x in exclude}

    try:
        pool = screen._load_pool(u, watchlist)
    except screen.ScreenError as exc:
        raise FormulaError(str(exc)) from None
    notes = list(pool.notes)
    suspended = sum(1 for r in pool.rows if r.get("suspended"))
    ignore_suspended = "suspended" in excl and suspended > len(pool.rows) * 0.5
    if ignore_suspended:
        notes.append("现在多数股票的成交量还是 0（多半是开盘前），这次没有按停牌剔除")
    excluded: dict[str, int] = {}
    kept = []
    for r in pool.rows:
        why = screen._excluded_by(r, excl, ignore_suspended)
        if why:
            excluded[why] = excluded.get(why, 0) + 1
        else:
            kept.append(r)
    results = evaluate(f, kept)
    matched = [r for r, ok in zip(kept, results) if ok is True]
    unknown = sum(1 for ok in results if ok is None)
    if unknown:
        notes.append(f"{unknown} 只缺少公式里用到的数据（或者除以 0 之类算不出来），按不符合处理")
    matched.sort(key=screen._sort_key(sort_field, direction))
    columns = [k for k in f.fields if k not in ("price", "change_pct")]
    if sort_field not in columns and sort_field not in ("price", "change_pct"):
        columns.append(sort_field)
    columns = columns[:6]
    items = [screen._item(r, columns) for r in matched[:limit]]
    bench = screen._benchmarks({r["market"] for r in pool.rows} or {u.market}, u)
    if pool.intraday:
        notes.insert(0, "今天的数据还没定下来（交易时段、午休，或者刚收盘、收盘价和成交量还在更新时取的），之后还会变")
    notes.append("数据来自腾讯财经的排行榜和行情接口（没有公开文档，可能延迟、改版或限流）；近 N 日涨跌幅是含分红的复权口径。")
    labels = {e["id"]: e["label"] for e in screen.EXCLUSIONS}
    name = (list_info or {}).get("name") if u.id == "watchlist" else None
    uname = f"自选表「{name}」" if name else u.name
    rules = [f"股票池：{uname}（{pool.size} 只）"]
    if excl:
        rules.append("剔除：" + "、".join(labels[e] for e in screen.EXCLUSION_IDS if e in excl))
    rules.append(f"公式：{f.text}")
    rules.append(f"按{screen.FIELDS[sort_field].label}{screen.DIRECTIONS[direction]}排，取前 {limit} 只")
    as_of = next((b["time"] for b in bench.values() if b.get("time")), None)
    return {
        "type": "formula",
        "title": f"{uname} · 公式选股",
        "universe": {"id": u.id, "name": uname, "market": u.market, "size": pool.size,
                     "list_id": (list_info or {}).get("id") if u.id == "watchlist" else None},
        "formula": f.text,
        "fields_used": [screen.FIELDS[k].public() for k in f.fields],
        "sort": {"field": sort_field, "direction": direction},
        "exclude": sorted(excl),
        "limit": limit,
        "rules": rules,
        "columns": [screen.FIELDS[k].public() for k in columns],
        "items": items,
        "counts": {"pool": pool.size, "scanned": len(kept), "excluded": excluded, "unknown": unknown,
                   "matched": len(matched), "shown": len(items)},
        "as_of": as_of,
        "fetched_at": datetime.fromtimestamp(pool.fetched_at or time.time(), CN_TZ).isoformat(timespec="seconds"),
        "intraday": pool.intraday,
        "market_status": [market_status(m) for m in sorted({r["market"] for r in pool.rows} or {u.market})
                          if m in MARKET_TZ],
        "benchmarks": bench,
        "limitations": list(LIMITATIONS),
        "notes": notes,
        "disclaimer": screen.DISCLAIMER,
        "elapsed_ms": int((time.time() - started) * 1000),
    }
