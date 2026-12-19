"""图表的警报：1~5 个条件同时满足就提醒（记日志、页面弹提示和声音、发 `chart.alert_fired` 事件）。只提醒，不下单。

做法参考了 Talyx 的警报（`modules/chart` 的说明和 `alert_rules.py`），代码是这里自己写的：
- 条件 = 左边 运算 右边：左右可以是价格、数值、画的线、指标的某条线、公式、涨跌幅、成交量、量比；
  运算有穿过 / 上穿 / 下穿、大于 / 小于、进入 / 离开 / 在通道里 / 在通道外、N 根里涨（跌）了多少。
- "穿过"要有上一次的值才算得出来：盘中按"上一次检查 → 这一次"比，刚建好（或者软件刚打开）的第一次检查只记下当时的值，
  不提醒（和 Talyx 一样）。价格的穿过还看这根 K 线的最高最低有没有在两次检查之间越过去，30 秒查一次也不会漏掉
  一下冲过去又回来的那种。"K 线收盘时"按最近两根定下来的 K 线的收盘比（和"按条件扫一遍"一样）。
- 频率：只提醒一次（提醒后停用）、每根 K 线最多一次、K 线收盘时、每次满足（最多每分钟一次）。到期后停用。
- 取数（`Feed`）：定下来的日 K 每只股票每个交易日只取一次（收盘定下来以后再取一次拿到当天这根），盘中这根用批量行情拼上；
  周线、月线由日线合成。每轮检查只发一次批量行情请求。分钟周期的警报要逐只取分钟 K 线，一分钟最多一次。
- 只在数据变了的时候判断（行情变了，或者多了一根定下来的 K 线）：休市时不会对着不动的价格反复提醒。
- 足迹图连续失衡、Delta、CVD 要行情模块录下来的分笔：经注册表调它登记的只读工具取（`orderflow.Recorded`，方案 8.7），
  和图上用同一份数。没录到的 K 线 Delta、CVD 按更小周期推算，触发记录里写明是推算的；足迹图的条件那一根不算，
  记成"没判断成"并说明原因，不当成没触发。建警报不会替用户开始录。
- 先写日志、再通知。软件关着的时候不判断，打开后也不补。
- Python 指标也能当条件（方案 8.10 的四条，leader 12-09 定的）：只有用户在页面上建的才行，助手的工具不收；
  运行环境关着时不判断，"没判断成"那一行写明原因；每根 K 线收盘算一次（docs/tx-runtime-notes.md 9.2），
  每次最多 `PY_TIMEOUT` 秒，超时、出错都算这根没判断，不再重试，下一根收盘再判断；别的设备建的照运行环境的
  「允许别的设备使用」走，那个开关关了就不判断。
"""

from __future__ import annotations

import bisect
import logging
import math
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from ...data import service as ds
from ...data.http import DataError
from ...markets import SymbolError, day_bar_final
from ..registry import ToolUnavailable
from . import bars as bars_mod
from . import cnday
from . import derivs as derivs_mod
from . import formula as fm
from . import library as lib
from . import orderflow as of
from . import series as series_mod
from .library import ChartError

log = logging.getLogger(__name__)

OPS = {
    "crossing": "穿过", "crossing_up": "上穿", "crossing_down": "下穿", "greater": "大于", "less": "小于",
    "entering_channel": "进入通道", "exiting_channel": "离开通道", "inside_channel": "在通道里",
    "outside_channel": "在通道外", "moving_up": "上涨至少", "moving_down": "下跌至少",
    "moving_up_pct": "上涨至少（%）", "moving_down_pct": "下跌至少（%）",
}
CROSS_OPS = {"crossing", "crossing_up", "crossing_down", "entering_channel", "exiting_channel"}
CHANNEL_OPS = {"entering_channel", "exiting_channel", "inside_channel", "outside_channel"}
MOVING_OPS = {"moving_up", "moving_down", "moving_up_pct", "moving_down_pct"}
FREQUENCIES = {"once": "只提醒一次", "once_per_bar": "每根 K 线最多一次", "once_per_bar_close": "K 线收盘时（每根一次）",
               "every": "每次满足（最多每分钟一次）"}
OPERANDS = {"price": "价格", "value": "数值", "drawing": "画的线", "indicator": "指标", "formula": "公式",
            "change_pct": "涨跌幅（%）", "volume": "成交量", "volume_ratio": "量比", "footprint": "足迹图连续失衡（段数）",
            "python": "Python 指标"}
LINE_KINDS = {"trendline", "ray", "extended", "hline", "hray", "channel", "rect", "fib"}
MAX_CONDITIONS = 5
CRYPTO_GAP = 25           # 加密货币的警报多少秒取一次币安 K 线（每 30 秒查一次，几个警报看同一个交易对时只取一次）
CHECK_SECONDS = 30
EVERY_GAP = 60
# Python 指标当条件（模块说明最后一条）
PY_TIMEOUT = 10           # 每次判断最多跑几秒（一次性运行，预热好的进程几十毫秒就起来，见 docs/tx-runtime-notes.md 9.2）
PY_FREQUENCY = "once_per_bar_close"
PY_PAGE_ONLY = "Python 指标的条件只能在页面上建：它会跑代码，助手不能建这样的警报，也不能拿它扫一遍"
PY_OFF = "运行环境关着（到「运行环境 → 设置」里打开以后，每根 K 线收盘时判断）"
PY_REMOTE_OFF = ("这条警报是别的设备建的，运行环境现在不允许别的设备使用（在这台电脑的「运行环境 → 设置」里打开，"
                 "或者在这台电脑上把这条警报重新存一次）")
DAILY_DAYS = 900          # 定下来的日 K 往前取多少天（指标预热够用）
SERIES_BARS = 400         # 判断时最多用最近多少根


# ------------------------------------------------------------------ 检查 ----

def _num(v, what: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ChartError(f"{what}要是数字")
    return float(v)


def _int(v, what: str, lo: int, hi: int) -> int:
    x = _num(v, what)
    if int(x) != x or not lo <= x <= hi:
        raise ChartError(f"{what}要是 {lo} 到 {hi} 的整数")
    return int(x)


def check_operand(raw, what: str, formulas: dict | None = None, python_ok: bool = False) -> dict:
    if not isinstance(raw, dict) or raw.get("kind") not in OPERANDS:
        raise ChartError(f"{what}只能是：{'、'.join(OPERANDS.values())}")
    kind = raw["kind"]
    if kind in ("price", "change_pct", "volume"):
        return {"kind": kind}
    if kind == "value":
        return {"kind": kind, "value": _num(raw.get("value"), f"{what}的数值")}
    if kind == "volume_ratio":
        return {"kind": kind, "n": _int(raw.get("n", 5), "量比的天数", 1, 250)}
    if kind == "footprint":
        side = raw.get("side") or "buy"
        if side not in ("buy", "sell"):
            raise ChartError("足迹图的失衡要选主动买（buy）或主动卖（sell）")
        ratio = _num(raw.get("ratio", of.RATIO_DEFAULT), "失衡倍数")
        if not 1.01 <= ratio <= 100:
            raise ChartError("失衡倍数要在 1.01 到 100 之间")
        out = {"kind": kind, "side": side, "ratio": ratio, "run": _int(raw.get("run", of.RUN_DEFAULT), "连续格数", 1, 20)}
        if raw.get("step") is not None:          # 价位步长；不给就和图上一样自动取（orderflow.auto_step）
            step = _num(raw["step"], "价位步长")
            if not 0 < step <= 1000:
                raise ChartError("价位步长要大于 0、不超过 1000")
            out["step"] = step
        return out
    if kind == "drawing":
        did = raw.get("id")
        if not isinstance(did, str) or not did or len(did) > 40:
            raise ChartError("要选一条画的线")
        return {"kind": kind, "id": did, "line": _int(raw.get("line", 0), "线的序号", 0, 15)}
    if kind == "indicator":
        spec, params = lib.normalize(raw.get("id"), raw.get("params"))
        if spec.profile:
            raise ChartError(f"{spec.name}不能当条件")
        keys = [o.key for o in spec.outputs]
        out = raw.get("output") or keys[0]
        if out not in keys:
            raise ChartError(f"{spec.name}没有「{str(out)[:20]}」这条线")
        return {"kind": kind, "id": spec.id, "params": params, "output": out}
    if kind == "python":
        return _check_python(raw, formulas, python_ok)
    # 公式：存一份代码（之后改了公式，已经建好的警报不跟着变）
    code, params, fid = raw.get("code"), raw.get("params") or {}, raw.get("formula_id")
    if fid and formulas is not None:
        saved = formulas.get(fid)
        if saved is None:
            raise ChartError("选的公式不在了")
        if saved.get("lang") == "python":
            raise ChartError(f"「{str(saved.get('name') or '')[:30]}」是 Python 指标：{what}要选「Python 指标」")
        code, params = saved.get("code"), {**(saved.get("params") or {}), **params}
    comp = fm.compile_formula(code, params)
    out = raw.get("output") or comp.outputs[-1]
    if out not in comp.outputs:
        raise ChartError(f"公式里没有「{str(out)[:20]}」这条输出")
    return {"kind": "formula", "code": code, "params": comp.params, "output": out,
            **({"formula_id": fid} if fid else {})}


def _check_python(raw: dict, formulas: dict | None, python_ok: bool) -> dict:
    """Python 指标：和公式一样存一份代码（之后改了，已经建好的警报不跟着变）。output 是 result 里那条线的名字，
    不给就用第一条（result 是一个序列时只有一条）。"""
    if not python_ok:
        raise ChartError(PY_PAGE_ONLY)
    code, params, name, fid = raw.get("code"), raw.get("params") or {}, raw.get("name"), raw.get("formula_id")
    if fid and formulas is not None:
        saved = formulas.get(fid)
        if saved is None:
            raise ChartError("选的 Python 指标不在了")
        if saved.get("lang") != "python":
            raise ChartError("选的不是 Python 指标")
        code, name = saved.get("code"), saved.get("name")
        params = {**(saved.get("params") or {}), **(params if isinstance(params, dict) else {})}
    out = raw.get("output")
    if out is not None and (not isinstance(out, str) or len(out) > 20):
        raise ChartError("线的名字最长 20 个字")
    return {"kind": "python", "code": series_mod.check_python(code), "params": series_mod.check_py_params(params),
            "name": str(name or "Python 指标")[:30], "output": (out or "").strip() or None,
            **({"formula_id": fid} if fid else {})}


def wants_python(raw_conditions) -> bool:
    """前端发来的条件里有没有 Python 指标（检查之前先看一眼，好先过运行环境的门槛）。"""
    if not isinstance(raw_conditions, list):
        return False
    return any(isinstance(o, dict) and o.get("kind") == "python"
               for c in raw_conditions if isinstance(c, dict) for o in (c.get("left"), c.get("right"), c.get("right2")))


def uses_python(alert_or_conds) -> bool:
    return uses(alert_or_conds, lambda o: o.get("kind") == "python")


def check_condition(raw, formulas: dict | None = None, python_ok: bool = False) -> dict:
    if not isinstance(raw, dict):
        raise ChartError("每个条件要是一个对象")
    op = raw.get("op")
    if op not in OPS:
        raise ChartError(f"条件的运算只能是：{'、'.join(OPS.values())}")
    out = {"left": check_operand(raw.get("left"), "左边", formulas, python_ok), "op": op}
    if op in MOVING_OPS:
        out["amount"] = _num(raw.get("amount"), "涨跌的幅度")
        if out["amount"] <= 0:
            raise ChartError("涨跌的幅度要大于 0")
        out["bars"] = _int(raw.get("bars", 1), "根数", 1, 500)
        return out
    out["right"] = check_operand(raw.get("right"), "右边", formulas, python_ok)
    if op in CHANNEL_OPS:
        if raw.get("right2") is not None:
            out["right2"] = check_operand(raw.get("right2"), "通道的另一边", formulas, python_ok)
        elif out["right"]["kind"] == "drawing":
            out["right2"] = {**out["right"], "line": 1}           # 通道、矩形：第二条线当另一边
        else:
            raise ChartError("通道要两条边：右边选通道或矩形，或者再填一条边")
    if out["left"] == out["right"]:
        raise ChartError("左右两边一样，条件没有意义")
    return out


def uses(alert_or_conds, test) -> bool:
    """条件里有没有满足 test(操作数) 的。"""
    conds = alert_or_conds.get("conditions") if isinstance(alert_or_conds, dict) else alert_or_conds
    return any(test(o) for c in conds or [] for o in (c.get("left"), c.get("right"), c.get("right2")) if o)


def is_flow(o: dict) -> bool:
    """Delta、CVD 这两个指标（要分笔，没有就推算）。"""
    return o.get("kind") == "indicator" and o.get("id") in ("cvd", "delta")


def check_alert(raw: dict, formulas: dict | None = None, now: float | None = None, trades_ok: bool | None = None,
                python_ok: bool = False) -> dict:
    """检查前端（或助手）发来的警报定义，返回整理过的。formulas：{id: 保存的公式}，用公式 id 时要。
    trades_ok：后台取得到行情模块录的分笔不（`orderflow.Recorded.available`）；False 时足迹图的条件建不了。
    python_ok：收不收 Python 指标的条件——页面上建的、过了运行环境的门槛才给 True，助手的工具一律 False。"""
    if not isinstance(raw, dict):
        raise ChartError("警报要是一个对象")
    try:
        sym = bars_mod.resolve(str(raw.get("symbol") or ""))
    except (SymbolError, DataError) as exc:
        raise ChartError(f"股票代码不对：{exc}") from None
    period = bars_mod.check_period(raw.get("period") or "day")
    conds = raw.get("conditions")
    if not isinstance(conds, list) or not 1 <= len(conds) <= MAX_CONDITIONS:
        raise ChartError(f"条件要 1 到 {MAX_CONDITIONS} 个（同时满足才提醒）")
    conditions = [check_condition(c, formulas, python_ok) for c in conds]
    if uses(conditions, lambda o: o.get("kind") == "footprint"):
        why = of.footprint_support(sym, period)
        if why:
            raise ChartError(why)
        if sym.market not in of.RECORDED_MARKETS:
            raise ChartError("足迹图的条件只有 A 股和加密货币能用：分笔由行情模块录在本机，只录这两种")
        if trades_ok is False:
            raise ChartError(of.NO_ALERT_TRADES)
    freq = raw.get("frequency") or "once"
    if freq not in FREQUENCIES:
        raise ChartError(f"频率只能是：{'、'.join(FREQUENCIES.values())}")
    if freq != PY_FREQUENCY and uses_python(conditions):
        raise ChartError(f"用了 Python 指标的警报只能选「{FREQUENCIES[PY_FREQUENCY]}」：每根 K 线收盘算一次，"
                         "不跟着每次行情跳动跑")
    expires = raw.get("expires_at")
    if expires is not None:
        expires = _num(expires, "到期时间")
        if expires <= (now or time.time()):
            raise ChartError("到期时间要在以后")
    adjust = raw.get("adjust") or "qfq"
    if adjust not in ("qfq", "none"):
        raise ChartError("复权只能是 qfq 或 none")
    name = raw.get("name") or ""
    message = raw.get("message") or ""
    if not isinstance(name, str) or len(name) > 40 or not isinstance(message, str) or len(message) > 200:
        raise ChartError("名字最长 40 个字、提醒的话最长 200 个字")
    return {"symbol": sym.canonical, "market": sym.market, "period": period, "adjust": adjust,
            "conditions": conditions, "frequency": freq, "expires_at": expires, "name": name.strip(),
            "message": message.strip(), "sound": bool(raw.get("sound", True))}


def describe_operand(o: dict) -> str:
    k = o["kind"]
    if k == "value":
        return f"{o['value']:g}"
    if k == "indicator":
        spec = lib.BY_ID[o["id"]]
        out = next(x for x in spec.outputs if x.key == o["output"])
        lab = lib.label(out.label, o["params"])
        return lab if lab.startswith(spec.short) else f"{spec.short} {lab}"      # "RSI6"，不写成 "RSI RSI6"
    if k == "formula":
        return f"公式「{o['output']}」"
    if k == "python":
        return f"Python 指标「{o['name']}」" + (f"的「{o['output']}」" if o.get("output") else "")
    if k == "drawing":
        return "画的线" + (f"（第 {o['line'] + 1} 条）" if o.get("line") else "")
    if k == "volume_ratio":
        return f"量比（{o['n']} 根）"
    if k == "footprint":
        side = "主动买" if o["side"] == "buy" else "主动卖"
        step = f"、价位步长 {o['step']:g}" if o.get("step") else ""
        return f"足迹图{side}连续失衡（{o['ratio']:g} 倍、连续 {o['run']} 格{step}，段数）"
    return OPERANDS[k]


def describe(cond: dict) -> str:
    left = describe_operand(cond["left"])
    if cond["op"] in MOVING_OPS:
        unit = "%" if cond["op"].endswith("_pct") else ""
        return f"{left} {cond['bars']} 根里{OPS[cond['op']].replace('（%）', '')} {cond['amount']:g}{unit}"
    right = describe_operand(cond["right"])
    if cond["op"] in CHANNEL_OPS and cond["right"]["kind"] != "drawing":
        right = f"{right} ~ {describe_operand(cond['right2'])}"
    return f"{left} {OPS[cond['op']]} {right}"


# ------------------------------------------------------------------ 画的线 ----

def _parse_t(t: str) -> datetime:
    return datetime.strptime(t, "%Y-%m-%d %H:%M" if len(t) > 10 else "%Y-%m-%d")


def bar_index(t: str, dates: list[str], period: str) -> float:
    """时间 → 第几根（可以是小数，也可以在最后一根以后：按工作日 / 周 / 月 / 分钟往后数）。"""
    if not dates:
        return math.nan
    pos = bisect.bisect_left(dates, t)
    if pos < len(dates) and dates[pos] == t:
        return float(pos)
    if 0 < pos < len(dates):
        a, b, x = _parse_t(dates[pos - 1]), _parse_t(dates[pos]), _parse_t(t)
        return pos - 1 + (x - a) / (b - a)
    edge = 0 if pos == 0 else len(dates) - 1
    a, x = _parse_t(dates[edge]), _parse_t(t)
    if period == "day":
        steps = float(np.busday_count(a.date(), x.date())) if x >= a else -float(np.busday_count(x.date(), a.date()))
    elif period == "week":
        steps = (x - a).days / 7
    elif period == "month":
        steps = (x.year - a.year) * 12 + (x.month - a.month)
    else:
        steps = (x - a).total_seconds() / 60 / bars_mod.MINUTES.get(period, 1)
    return edge + steps


def line_values(item: dict, dates: list[str], period: str) -> dict[int, np.ndarray]:
    """一条画的线在每根 K 线上的价位：{线的序号: 值}（通道、矩形有两条，斐波那契每个档位一条）。"""
    n = len(dates)
    idx = np.arange(n, dtype=float)
    pts = [(bar_index(p["t"], dates, period), float(p["p"])) for p in item["points"]]
    style = item.get("style") or {}
    kind = item["kind"]

    def segment(a, b, left_open=False, right_open=False):
        (i1, p1), (i2, p2) = a, b
        if i1 == i2:
            return np.full(n, np.nan)
        v = p1 + (p2 - p1) / (i2 - i1) * (idx - i1)
        lo, hi = min(i1, i2), max(i1, i2)
        mask = np.ones(n, dtype=bool)
        if not left_open:
            mask &= idx >= lo - 1e-9
        if not right_open:
            mask &= idx <= hi + 1e-9
        return np.where(mask, v, np.nan)

    el, er = bool(style.get("extend_left")), bool(style.get("extend_right"))
    if kind == "trendline":
        return {0: segment(pts[0], pts[1], el, er)}
    if kind == "ray":
        forward = pts[1][0] >= pts[0][0]
        return {0: segment(pts[0], pts[1], not forward or el, forward or er)}
    if kind == "extended":
        return {0: segment(pts[0], pts[1], True, True)}
    if kind in ("hline", "hray"):
        v = np.full(n, pts[0][1])
        if kind == "hray":
            v[idx < pts[0][0] - 1e-9] = np.nan
        return {0: v}
    if kind == "channel":
        base = segment(pts[0], pts[1], el, er)
        (i1, p1), (i2, p2), (i3, p3) = pts
        shift = p3 - (p1 + (p2 - p1) / (i2 - i1) * (i3 - i1)) if i1 != i2 else math.nan
        return {0: base, 1: base + shift}
    if kind == "rect":
        (i1, p1), (i2, p2) = pts
        inside = (idx >= min(i1, i2) - 1e-9) & (idx <= max(i1, i2) + 1e-9)
        if er:
            inside |= idx >= min(i1, i2)
        return {0: np.where(inside, max(p1, p2), np.nan), 1: np.where(inside, min(p1, p2), np.nan)}
    if kind == "fib":
        (i1, p1), (i2, p2) = pts
        levels = style.get("levels") or list(_FIB)
        start = min(i1, i2)
        return {k: np.where(idx >= start - 1e-9, p2 + (p1 - p2) * lv, np.nan) for k, lv in enumerate(levels)}
    raise ChartError("这种线（竖线、文字、量尺等）不能当警报的条件")


_FIB = (0.0, 0.236, 0.382, 0.5, 0.618, 0.786, 1.0)


# ------------------------------------------------------------------ 取数 ----

def live_bar(q: dict, market: str, today: date) -> dict | None:
    """批量行情拼成今天这根（还没定下来）。行情里的日期不是今天（还没开盘、节假日）就没有。"""
    t = q.get("time")
    price, open_ = q.get("price"), q.get("open")
    if not t or not price or not open_:
        return None
    try:
        day = datetime.fromisoformat(t).astimezone(bars_mod.tz_of(market)).date()
    except ValueError:
        return None
    if day != today:
        return None
    high = max(x for x in (q.get("high"), price, open_) if x)
    low = min(x for x in (q.get("low"), price, open_) if x)
    return {"date": pd.Timestamp(today), "open": float(open_), "high": float(high), "low": float(low),
            "close": float(price), "volume": float(q.get("volume") or 0.0)}


@dataclass
class _Daily:
    stamp: tuple
    df: pd.DataFrame
    fetched: float
    degraded: bool


@dataclass
class Frame:
    """判断用的一张表：定下来的 K 线 + 盘中这根（forming 时）。"""
    df: pd.DataFrame
    period: str
    forming: bool
    quote: dict | None = None
    dates: list[str] = field(default_factory=list)
    sym: object = None                  # 订单流（Delta、CVD、足迹图）要用
    recorded: object = None             # orderflow.Recorded：经注册表取行情模块录的分笔
    python: object = None               # Python 指标怎么跑：(code, df, params) -> 几条线；警报引擎、扫一遍按需填上
    derivs: object = None               # 注册表的 read：衍生品指标（资金费率等）找行情模块取数（derivs.py）
    now: datetime | None = None         # 这一轮判断的时刻（衍生品取数截到这里）
    adjust: str = "qfq"                 # 价格的口径（涨跌停价位线按它换算，见 cnday.py）；分钟线都不复权

    def trades(self, step: float | None = None, levels: bool = False) -> dict | None:
        """这张表对应的录下来的分笔（orderflow.Recorded.get）；没接上来源、不是 A 股时 None。
        工具调不了抛 ToolUnavailable。"""
        if self.recorded is None or self.sym is None:
            return None
        return self.recorded.get(self.sym, self.period, len(self.df), step, levels)


class Feed:
    """警报和"按条件扫一遍"取 K 线：定下来的日 K 每只股票每个交易日只取一次；取失败了 5 分钟内不再试。"""

    def __init__(self, recorded: "of.Recorded | None" = None, derivs=None) -> None:
        self.recorded = recorded            # 足迹图、Delta、CVD 的条件取录下来的分笔（见 orderflow.Recorded）
        self.derivs = derivs                # 注册表的 read：资金费率、未平仓合约量、基差（见 derivs.py）
        self._daily: dict[tuple, _Daily] = {}
        self._failed: dict[tuple, float] = {}
        self._minutes: dict[tuple, tuple[float, object]] = {}
        self._lock = threading.Lock()

    def daily(self, sym, adjust: str, now: datetime) -> pd.DataFrame:
        tz = bars_mod.tz_of(sym.market)
        local = now.astimezone(tz)
        stamp = (local.date(), day_bar_final(sym.market, local))
        key = (sym.canonical, adjust)
        with self._lock:
            hit = self._daily.get(key)
            if hit and hit.stamp == stamp and not (hit.degraded and time.time() - hit.fetched > 600):
                return hit.df
            if time.time() - self._failed.get(key, 0) < 300:
                if hit:
                    return hit.df
                raise ChartError("日 K 暂时没取到，5 分钟后再试")
        try:
            hist = ds.get_history(sym, local.date() - timedelta(days=DAILY_DAYS))
        except DataError as exc:
            with self._lock:
                self._failed[key] = time.time()
            if hit:
                return hit.df
            raise ChartError(f"日 K 没取到：{exc}") from None
        raw, _ = ds.complete_bars(hist.df, sym.market, local)
        cols = ("open", "high", "low", "close") if adjust == "qfq" else ("raw_open", "raw_high", "raw_low", "raw_close")
        df = pd.DataFrame({"date": raw["date"], "open": raw[cols[0]], "high": raw[cols[1]], "low": raw[cols[2]],
                           "close": raw[cols[3]], "volume": raw["volume"]}).reset_index(drop=True)
        with self._lock:
            self._daily[key] = _Daily(stamp, df, time.time(), bool(getattr(hist, "degraded", False)))
            self._failed.pop(key, None)
        return df

    def frame(self, sym, period: str, adjust: str, quote: dict | None, now: datetime, live: bool = True) -> Frame:
        """live=False：只要定下来的 K 线（K 线收盘时的警报、按条件扫一遍）。
        加密货币：币安 K 线的最后一根就是盘中这根（天天交易，没有批量行情那一步），和分钟线一样 60 秒内取一次。"""
        if bars_mod.is_minute(period) or sym.market == "CRYPTO":
            return self._minute_frame(sym, period, now, live)
        daily = self.daily(sym, adjust, now)
        local = now.astimezone(bars_mod.tz_of(sym.market))
        extra = live_bar(quote, sym.market, local.date()) if (live and quote) else None
        if extra is not None and len(daily) and daily["date"].iloc[-1].date() >= local.date():
            extra = None                                  # 今天这根已经定下来、在日 K 里了
        df = pd.concat([daily, pd.DataFrame([extra])], ignore_index=True) if extra else daily
        forming = extra is not None
        if period != "day":
            df = bars_mod.resample(df, period)
            if not live and len(df) and bars_mod.period_forming(df["date"].iloc[-1].date(), period, sym.market, now):
                df = df.iloc[:-1]                         # 这一周（月）还没走完
            forming = bool(len(df)) and live and bars_mod.period_forming(df["date"].iloc[-1].date(), period,
                                                                       sym.market, now)
        df = df.iloc[-SERIES_BARS - 300:].reset_index(drop=True)
        return Frame(df, period, forming, quote, bars_mod.frame_dates(df, period), sym, self.recorded, derivs=self.derivs, now=now,
                     adjust=adjust)

    def _minute_frame(self, sym, period: str, now: datetime, live: bool) -> Frame:
        key = (sym.canonical, period)
        with self._lock:
            hit = self._minutes.get(key)
        if hit is None or time.time() - hit[0] > (CRYPTO_GAP if sym.market == "CRYPTO" else 60):
            b = bars_mod.load(sym, period, count=bars_mod.MAX_COUNT[period], now=now, with_name=False)
            hit = (time.time(), b)
            with self._lock:
                self._minutes[key] = hit
        b = hit[1]
        df = b.df
        forming = b.forming
        if forming and not live:
            df, forming = df.iloc[:-1].reset_index(drop=True), False
        return Frame(df, period, forming, None, bars_mod.frame_dates(df, period), sym, self.recorded, derivs=self.derivs, now=now,
                     adjust="none")


# ------------------------------------------------------------------ 判断 ----

def operand_series(o: dict, fr: Frame, drawings: dict[str, dict] | None = None,
                   notes: list[str] | None = None) -> np.ndarray:
    """操作数在每根上的值。notes：要写进结果的说明（比如最后一根的 Delta 是推算的）往这里加。"""
    df, n = fr.df, len(fr.df)
    k = o["kind"]
    if k == "price":
        return df["close"].to_numpy(dtype=float)
    if k == "value":
        return np.full(n, o["value"])
    if k == "volume":
        return df["volume"].to_numpy(dtype=float)
    if k == "change_pct":
        c = df["close"].to_numpy(dtype=float)
        out = lib.div(c, lib.ref(c, 1)) * 100 - 100
        q = fr.quote
        if fr.forming and fr.period == "day" and q and q.get("change_pct") is not None and n:
            out[-1] = float(q["change_pct"])               # 今天这根用行情里的（昨收按交易所的口径）
        return out
    if k == "volume_ratio":
        v = df["volume"].to_numpy(dtype=float)
        return lib.div(v, lib.ref(lib.sma(v, o["n"]), 1))
    if k == "indicator":
        ctx = {"period": fr.period, "derivs": derivs_mod.loader(fr.sym, fr.period, fr.derivs, fr.now),
               "cn": cnday.loader(fr.sym, fr.period, fr.adjust)}
        why = ""
        if is_flow(o) and fr.sym is not None:
            try:
                trades = fr.trades()
            except ToolUnavailable:
                trades, why = None, "行情模块没起来，拿不到录的分笔"
            if trades and trades.get("error"):
                why = f"分笔没取到：{trades['error']}"
            ctx["orderflow"] = lambda mode: of.delta_series(df, fr.sym, fr.period, mode, trades=trades)
        outs = lib.compute(o["id"], o["params"], df, ctx)["outputs"]
        if is_flow(o) and notes is not None and n:
            note = flow_note(o, outs.get("est"), fr)
            if note:
                notes.append(note + (f"（{why}）" if why else ""))
        return outs[o["output"]]
    if k == "footprint":
        if fr.sym is None:
            raise ChartError("足迹图的条件要知道是哪只股票")
        try:
            trades = fr.trades(o.get("step"), levels=True)
        except ToolUnavailable:
            raise ChartError(of.NO_ALERT_TRADES) from None
        vals = of.stacked_series(df, fr.sym, fr.period, o["side"], o["ratio"], o["run"], trades, o.get("step"))
        if n and np.isnan(vals[-1]):
            raise ChartError(of.LAST_NOT_RECORDED.format(sym=fr.sym.canonical))
        return vals
    if k == "formula":
        lines = fm.run(o["code"], df, o.get("params"))
        return next(x["values"] for x in lines if x["name"] == o["output"])
    if k == "python":
        if fr.python is None:
            raise NotJudged("这里跑不了 Python 指标")
        return python_line(fr.python(o["code"], df, o.get("params") or {}), o)
    if k == "drawing":
        item = (drawings or {}).get(o["id"])
        if item is None:
            raise MissingDrawing()
        values = line_values(item, fr.dates, fr.period)
        if o.get("line", 0) not in values:
            raise ChartError("这条线没有第 %d 条" % (o.get("line", 0) + 1))
        return values[o.get("line", 0)]
    raise ChartError(f"不认识的条件：{k}")


def flow_note(o: dict, est, fr: Frame) -> str:
    """Delta、CVD 用到了推算的数时，说一句（警报上标明是推算的，方案 8.7）。Delta 看最新这根；CVD 看累加的那一段
    （按天归零的看今天，不归零的看整张表）里有几根是推算的。"""
    if est is None or not len(est):
        return ""
    est = np.asarray(est, dtype=float)
    if o["id"] == "delta":
        last = est[-1]
        return f"Delta 最新这根没有录到分笔，{of.ESTIMATED[int(last)]}" if last in of.ESTIMATED else ""
    reset = (o.get("params") or {}).get("reset") or "auto"
    if reset == "auto":
        reset = "session" if bars_mod.is_minute(fr.period) else "none"
    window = est
    if reset == "session":
        days = pd.to_datetime(fr.df["date"]).dt.normalize().to_numpy()
        window = est[days == days[-1]]
    guessed = int(np.isin(window, list(of.ESTIMATED)).sum())
    if not guessed:
        return ""
    total = int((~np.isnan(window)).sum())
    return f"CVD 累加的 {total} 根里有 {guessed} 根没有录到分笔，是推算的"


class NotJudged(ChartError):
    """这一次没判断（运行环境关着、Python 指标没算完或出错……）：状态里写明原因，不当成没触发。
    skip_bar：这根 K 线不再试，下一根收盘再判断（超时、代码出错，再跑一遍还是一样）；False 是下一轮（30 秒后）再看。"""

    def __init__(self, text: str, skip_bar: bool = False) -> None:
        super().__init__(text)
        self.skip_bar = skip_bar
        self.bar: str | None = None


def python_line(lines: list[dict], o: dict) -> np.ndarray:
    """Python 指标算出的几条线里取条件要的那条：给了名字按名字，没给用第一条。"""
    if not o.get("output"):
        return lines[0]["values"]
    for x in lines:
        if x["name"] == o["output"]:
            return x["values"]
    names = "、".join(x["name"] for x in lines)
    raise NotJudged(f"Python 指标「{o['name']}」没有「{o['output']}」这条线（有：{names}）", skip_bar=True)


class MissingDrawing(ChartError):
    def __init__(self) -> None:
        super().__init__("警报用到的画线已经删了")


def _finite(*xs) -> bool:
    return all(x is not None and math.isfinite(x) for x in xs)


def _inside(x, a, b) -> bool:
    return min(a, b) <= x <= max(a, b)


def evaluate(conditions: list[dict], fr: Frame, drawings: dict | None = None, mode: str = "bar",
             baselines: dict | None = None) -> tuple[bool, list[dict], dict]:
    """在表的最后一根上判断。mode="bar"：穿过按最后两根比；mode="live"：按 baselines（上一次检查记下的值）比。
    返回 (都满足, 每个条件的值, 新的 baselines)。"""
    n = len(fr.df)
    if n == 0:
        return False, [], baselines or {}
    hi = float(fr.df["high"].iloc[-1])
    lo = float(fr.df["low"].iloc[-1])
    bar = fr.dates[-1] if fr.dates else ""
    new_base: dict = {}
    details: list[dict] = []
    all_ok = True
    for k, c in enumerate(conditions):
        notes: list[str] = []
        L = operand_series(c["left"], fr, drawings, notes)
        R = operand_series(c["right"], fr, drawings, notes) if "right" in c else None
        R2 = operand_series(c["right2"], fr, drawings, notes) if "right2" in c else None
        cur = (L[-1], R[-1] if R is not None else None, R2[-1] if R2 is not None else None)
        ok = False
        op = c["op"]
        if op in CROSS_OPS:
            if mode == "bar":
                prev = (L[-2], R[-2], R2[-2] if R2 is not None else None) if n >= 2 else None
                ok = prev is not None and _crossed(op, prev, cur, None)
            else:
                b = (baselines or {}).get(str(k))
                new_base[str(k)] = {"bar": bar, "l": _f(cur[0]), "r": _f(cur[1]), "r2": _f(cur[2]), "hi": hi, "lo": lo}
                if b is not None:
                    path = None
                    if c["left"]["kind"] == "price":
                        same = b.get("bar") == bar
                        path = (hi if (not same or hi > (b.get("hi") or -math.inf)) else None,
                                lo if (not same or lo < (b.get("lo") or math.inf)) else None)
                    ok = _crossed(op, (b.get("l"), b.get("r"), b.get("r2")), cur, path)
        elif op == "greater":
            ok = _finite(cur[0], cur[1]) and cur[0] > cur[1]
        elif op == "less":
            ok = _finite(cur[0], cur[1]) and cur[0] < cur[1]
        elif op in ("inside_channel", "outside_channel"):
            ok = _finite(*cur) and (_inside(cur[0], cur[1], cur[2]) == (op == "inside_channel"))
        elif op in MOVING_OPS:
            m = c["bars"]
            if n > m and _finite(L[-1], L[-1 - m]):
                base = L[-1 - m]
                change = L[-1] - base if not op.endswith("_pct") else (L[-1] / base - 1) * 100 if base else math.nan
                change = change if op.startswith("moving_up") else -change
                ok = math.isfinite(change) and change >= c["amount"]
        details.append({"text": describe(c), "ok": bool(ok), "left": _f(cur[0]), "right": _f(cur[1]),
                        **({"right2": _f(cur[2])} if cur[2] is not None else {}),
                        **({"note": "；".join(dict.fromkeys(notes))} if notes else {})})
        all_ok = all_ok and bool(ok)
    return all_ok, details, new_base


def _f(x):
    return None if x is None or not math.isfinite(float(x)) else float(x)


def _crossed(op: str, prev: tuple, cur: tuple, path: tuple | None) -> bool:
    pl, pr, pr2 = prev
    cl, cr, cr2 = cur
    if op in ("entering_channel", "exiting_channel"):
        if not _finite(pl, pr, pr2, cl, cr, cr2):
            return False
        was, now = _inside(pl, pr, pr2), _inside(cl, cr, cr2)
        return (not was and now) if op == "entering_channel" else (was and not now)
    if not _finite(pl, pr, cl, cr):
        return False
    hi = path[0] if path else None
    lo = path[1] if path else None
    up = pl <= pr and (cl > cr or (hi is not None and hi > cr))
    down = pl >= pr and (cl < cr or (lo is not None and lo < cr))
    if op == "crossing_up":
        return up
    if op == "crossing_down":
        return down
    return up or down


# ------------------------------------------------------------------ 定时检查 ----

class AlertEngine:
    """每 30 秒由 `deps.scheduler` 调一次 `check()`。publish(topic, payload) 发事件。
    python：Python 指标怎么跑，有 why_not(remote) -> 原因或 None、run(code, df, params, timeout) -> 几条线
    （跑不成抛 NotJudged）；不给就是没有运行环境，用了 Python 指标的警报一律不判断。"""

    def __init__(self, store, publish=None, feed: Feed | None = None, python=None) -> None:
        self.store = store
        self.publish = publish or (lambda topic, payload: None)
        self.feed = feed or Feed()
        self.python = python
        self.baselines: dict[str, dict] = {}         # 警报 id → 上一次检查记下的值（只在内存里）
        self.seen: dict[str, tuple] = {}             # 警报 id → 上一次判断时的数据签名
        self._lock = threading.Lock()
        self.last_run: dict = {}

    def reset(self, aid: str) -> None:
        """警报改过、重新启用：重新记起点。"""
        with self._lock:
            self.baselines.pop(aid, None)
            self.seen.pop(aid, None)

    def check(self, now: datetime | None = None) -> list[dict]:
        if not self._lock.acquire(blocking=False):
            return []                                 # 上一轮还没完
        try:
            return self._check(now)
        finally:
            self._lock.release()

    def _check(self, now: datetime | None) -> list[dict]:
        wall = time.time() if now is None else now.timestamp()
        now = now or datetime.now().astimezone()
        active = self.store.alerts("active")
        fired: list[dict] = []
        todo = []
        for a in active:
            if a.get("expires_at") and a["expires_at"] <= wall:
                self.store.update_alert(a["id"], status="expired")
                continue
            todo.append(a)
        if not todo:
            self.last_run = {"at": wall, "alerts": 0}
            return []
        symbols = sorted({a["symbol"] for a in todo if bars_mod.crypto_symbol(a["symbol"]) is None})
        try:
            quotes = {q["symbol"]: q for q in ds.get_quotes(symbols) if not q.get("error")} if symbols else {}
        except DataError as exc:
            self.last_run = {"at": wall, "alerts": len(todo), "error": f"行情没取到：{exc}"}
            return []
        errors = 0
        for a in todo:
            try:
                entry = self._one(a, quotes.get(a["symbol"]), now, wall)
            except MissingDrawing as exc:
                self.store.update_alert(a["id"], status="paused", state={**a["state"], "reason": str(exc)})
                continue
            except NotJudged as exc:                  # 没判断：写明原因；这根不再试的，记下已经看过这根
                errors += 1
                state = {**a["state"], "error": str(exc)[:150]}
                if exc.bar:
                    state["error"] += f"（{exc.bar} 这根不再试，下一根收盘再判断）"
                    state["checked_bar"] = exc.bar
                self.store.update_alert(a["id"], state=state)
                continue
            except ChartError as exc:
                errors += 1
                self.store.update_alert(a["id"], state={**a["state"], "error": str(exc)[:200]})
                continue
            except Exception:                         # noqa: BLE001 一个警报出错不拖累别的
                errors += 1
                log.exception("警报 %s 判断出错", a["id"])
                continue
            if entry:
                fired.append(entry)
        self.last_run = {"at": wall, "alerts": len(todo), "fired": len(fired), "errors": errors}
        return fired

    def _one(self, a: dict, quote: dict | None, now: datetime, wall: float) -> dict | None:
        sym = bars_mod.resolve(a["symbol"])
        state = dict(a.get("state") or {})
        state.pop("error", None)
        freq = a["frequency"]
        conds = a["conditions"]
        drawings = None
        if any(o.get("kind") == "drawing" for c in conds for o in (c["left"], c.get("right"), c.get("right2")) if o):
            layer = a["period"]
            drawings = {x["id"]: x for x in self.store.drawings(a["symbol"], layer)["items"]}
        py = uses_python(conds)
        if py:                                         # 现在跑不了就不判断，也不去取数
            why = (self.python.why_not(bool(a.get("remote"))) if self.python is not None
                   else "运行环境模块没起来，跑不了 Python 指标")
            if why:
                raise NotJudged(why)
        if freq == "once_per_bar_close":
            fr = self.feed.frame(sym, a["period"], a.get("adjust", "qfq"), None, now, live=False)
            if not len(fr.df):
                return None
            last = fr.dates[-1]
            if state.get("checked_bar") == last:
                return None
            if py:
                fr.python = lambda code, df, params: self.python.run(code, df, params, PY_TIMEOUT)
            try:
                ok, details, _ = evaluate(conds, fr, drawings, "bar")
            except NotJudged as exc:
                if exc.skip_bar:
                    exc.bar = last
                raise
            state["checked_bar"] = last
            if not ok:
                self.store.update_alert(a["id"], state=state)
                return None
            return self._fire(a, state, fr, details, wall, last)
        sig = (quote or {}).get("price"), (quote or {}).get("volume"), (quote or {}).get("time")
        if quote is not None and self.seen.get(a["id"]) == sig:
            return None                                # 行情没变，不判断
        fr = self.feed.frame(sym, a["period"], a.get("adjust", "qfq"), quote, now, live=True)
        if not len(fr.df):
            return None
        ok, details, base = evaluate(conds, fr, drawings, "live", self.baselines.get(a["id"]))
        self.baselines[a["id"]] = base
        self.seen[a["id"]] = sig
        bar = fr.dates[-1]
        if not ok:
            if "error" in (a.get("state") or {}):
                self.store.update_alert(a["id"], state=state)      # 这次判断成了：清掉上次没判断成的原因
            return None
        if freq == "once_per_bar" and state.get("fired_bar") == bar:
            return None
        if freq == "every" and wall - float(state.get("fired_at") or 0) < EVERY_GAP:
            return None
        return self._fire(a, state, fr, details, wall, bar)

    def _fire(self, a: dict, state: dict, fr: Frame, details: list[dict], wall: float, bar: str) -> dict:
        price = float(fr.df["close"].iloc[-1])
        name = (fr.quote or {}).get("name") or a["symbol"]
        text = a.get("message") or "；".join(d["text"] for d in details)
        payload = {"symbol": a["symbol"], "stock": name, "alert": a.get("name") or "", "message": text,
                   "price": price, "bar": bar, "period": a["period"], "frequency": a["frequency"],
                   "conditions": details, "sound": a.get("sound", True)}
        notes = [d["note"] for d in details if d.get("note")]
        if notes:
            payload["notes"] = notes              # 比如 Delta 是推算的：触发记录和弹出的提示里写明
        entry = self.store.log_fire(a["id"], payload, at=wall)          # 先写日志，再通知
        state.update({"fired": int(state.get("fired") or 0) + 1, "fired_at": wall, "fired_bar": bar})
        self.store.update_alert(a["id"], status="triggered" if a["frequency"] == "once" else None, state=state)
        try:
            self.publish("chart.alert_fired", entry)
        except Exception:                             # noqa: BLE001 听的人出错不影响警报
            log.exception("chart.alert_fired 事件发送失败")
        return entry
