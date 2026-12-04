"""选股：在一个股票池里按写明的条件筛，列出此刻符合条件的股票，以及每只凭哪几个数字入选。

这是按规则机械地算出来的结果，不是投资建议，也不预测涨跌。每个内置的选股策略都写了规则、逻辑和局限，
局限里引用了这个项目自己的检验结论（README「先找有没有可学的规律」：沪深300+中证500 现有 800 只成分股、
2006~2023 年训练、2023-12~2026-11 留出，38 个检验没有一个过关）。

两段式，对数据源克制：
1. 快照：把股票池的排行榜整池取回来（全部 A 股 28 页、港股主板 120 多页），在内存里筛。快照有缓存，
   交易时段约 1 分钟，休市时到下一段开盘（见 data/service.get_board）。指数池的排行榜只有基本字段，
   所以只取成分股名单，数据从全部 A 股的快照里对。
2. 补充：要用到快照里没有的数时，只对第一段排在前面的若干只去补，并在结果里说明只查了前几只：
   - 52 周最高 / 最低价：批量行情（一次 60 只），最多 QUOTE_LIMIT 只；
   - 技术条件（和回测页"自定义条件"同一套表达式）：逐只顺序取日 K（复权接口取得太密会被封一个多小时），
     最多 TECH_LIMIT 只，按最近一根完整的日 K 判断。
"""

from __future__ import annotations

import hashlib
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Callable

import numpy as np
import pandas as pd

from .backtest import expr as expr_mod
from .backtest.strategies import Param
from .data import service as ds
from .data.http import DataError
from .markets import CURRENCY, MARKET_NAMES, MARKET_TZ, SymbolError, day_bar_pending, market_status, parse_symbol

DEFAULT_LIMIT = 30
MAX_LIMIT = 100
MAX_CONDITIONS = 10
QUOTE_LIMIT = 300          # 第二段（52 周高低点）最多查几只：5 次批量行情
TECH_LIMIT = 30            # 技术条件最多查几只：每只要取一次日 K

DISCLAIMER = ("这是按写明的规则机械地算出来的结果，不是投资建议，也不预测涨跌。"
              "这个项目自己做过的研究里（35 种强化学习练法、38 个找规律的检验），没有一种办法稳定地跑赢一直拿着（买入持有）："
              "策略是纪律，不是预测。")
SMALL_SAMPLE = "次数少的时候，跑赢还是跑输都说明不了什么。"


class ScreenError(ValueError):
    """选股的请求不合法（提示可以直接给用户看）。"""


# ---------------------------------------------------------------- 字段 ----

@dataclass(frozen=True)
class Field:
    key: str
    label: str
    unit: str                    # 元 / 股 / % / 倍
    kind: str                    # price | pct | money | ratio | volume
    markets: tuple[str, ...]     # CN / HK：排行榜快照里有；QUOTE：批量行情里有（自选股池、第二段）
    help: str
    digits: int = 2

    def public(self) -> dict:
        return {"key": self.key, "label": self.label, "unit": self.unit, "kind": self.kind,
                "markets": list(self.markets), "help": self.help, "digits": self.digits}


FIELDS: dict[str, Field] = {f.key: f for f in [
    Field("price", "最新价", "元", "price", ("CN", "HK", "QUOTE"),
          "最新成交价（港股是港元）；盘中是现价，休市时是最近一个交易日的收盘价。", 3),
    Field("change_pct", "涨跌幅", "%", "pct", ("CN", "HK", "QUOTE"), "今天相对昨天收盘价的涨跌。"),
    Field("chg_5d_pct", "近5日涨跌幅", "%", "pct", ("CN",),
          "最近 5 个交易日的涨跌（含今天）。按复权价算，分红除息不算下跌。"),
    Field("chg_10d_pct", "近10日涨跌幅", "%", "pct", ("CN",), "最近 10 个交易日的涨跌（含今天，复权口径）。"),
    Field("chg_20d_pct", "近20日涨跌幅", "%", "pct", ("CN",), "最近 20 个交易日（约一个月）的涨跌（含今天，复权口径）。"),
    Field("chg_60d_pct", "近60日涨跌幅", "%", "pct", ("CN",), "最近 60 个交易日（约一个季度）的涨跌（含今天，复权口径）。"),
    Field("chg_ytd_pct", "年初至今涨跌幅", "%", "pct", ("CN",), "从今年第一个交易日之前的收盘价算起的涨跌（复权口径）。"),
    Field("chg_52w_pct", "近52周涨跌幅", "%", "pct", ("CN",), "最近 52 周（约一年）的涨跌（复权口径）。"),
    Field("turnover_pct", "换手率", "%", "pct", ("CN", "HK", "QUOTE"),
          "今天的成交股数占流通股的比例。越高说明交易越活跃；长期很低说明没什么人买卖。"),
    Field("volume_ratio", "量比", "倍", "ratio", ("CN", "HK", "QUOTE"),
          "今天开盘以来平均每分钟的成交量 ÷ 过去 5 个交易日平均每分钟的成交量。大于 1 是放量，小于 1 是缩量。"
          "美股、港股的单只行情里没有这个数。"),
    Field("amplitude_pct", "振幅", "%", "pct", ("CN", "HK", "QUOTE"), "（今天最高价 − 最低价）÷ 昨天收盘价。"),
    Field("amount", "成交额", "元", "money", ("CN", "HK", "QUOTE"), "今天成交的金额（港股是港元）。", 0),
    Field("market_cap", "总市值", "元", "money", ("CN", "HK", "QUOTE"),
          "股价 × 总股本（港股是港元）。A 股只算 A 股和其他股份按同一价格折算，和各家软件可能略有差别。", 0),
    Field("float_market_cap", "流通市值", "元", "money", ("CN", "HK", "QUOTE"), "股价 × 可以在市场上买卖的股数。", 0),
    Field("pe_ttm", "市盈率(TTM)", "倍", "ratio", ("CN", "HK", "QUOTE"),
          "股价 ÷ 最近四个季度的每股收益。亏损的公司是负数，所以筛低市盈率要写成 0 < 市盈率 < 15，而不是 < 15。"),
    Field("pb", "市净率", "倍", "ratio", ("CN", "HK", "QUOTE"), "股价 ÷ 每股净资产。净资产为负时是负数。"),
    Field("main_net_inflow", "主力净流入", "元", "money", ("CN",),
          "大单买入减大单卖出的金额（腾讯的口径，按单笔成交金额划分）。大单不等于机构，各家软件的划分不同。", 0),
    Field("main_net_ratio_pct", "主力净流入占比", "%", "pct", ("CN",), "主力净流入 ÷ 成交额。"),
    Field("main_net_inflow_5d", "5日主力净流入", "元", "money", ("CN",), "最近 5 个交易日的主力净流入合计（腾讯口径）。", 0),
    Field("pct_from_high_52w", "距52周最高", "%", "pct", ("QUOTE",),
          "最新价比 52 周最高价低多少：0 就是在最高点，−10 是比最高价低 10%。用的是不复权的价格，"
          "一年内有过送转、拆股的股票不可比。"),
    Field("pct_from_low_52w", "距52周最低", "%", "pct", ("QUOTE",),
          "最新价比 52 周最低价高多少：0 就是在最低点，50 是比最低价高 50%（不复权价）。"),
]}

OPS = {">": "大于", ">=": "不低于", "<": "小于", "<=": "不高于", "between": "在"}
DIRECTIONS = {"asc": "从低到高", "desc": "从高到低"}


# ---------------------------------------------------------------- 股票池 ----

@dataclass(frozen=True)
class Universe:
    id: str
    name: str
    market: str                  # CN / HK / MIXED（自选股，各市场都有）
    help: str
    benchmark: str               # 基准指数的统一代码（自选股按每只股票所在市场取，见 BENCHMARKS）
    board: str = ""              # 排行榜快照
    index: str = ""              # 指数成分（排行榜的 board_code）
    segment: str = ""            # 从全部 A 股里按板块挑
    nominal: int = 0             # 大约多少只（页面在没取数之前显示用；真实只数以接口返回为准）
    min_total: int = 1           # 起码该有的只数，少于这个说明接口改了


BENCHMARKS = {"CN": ("000300.SH", "沪深300"), "HK": ("HSI.HK", "恒生指数"), "US": ("INX.US", "标普500")}

UNIVERSES: dict[str, Universe] = {u.id: u for u in [
    Universe("hs300", "沪深300", "CN", "沪深两市市值大、流动性好的 300 只股票。", "000300.SH",
             board="aStock", index="sh000300", nominal=300, min_total=280),
    Universe("zz500", "中证500", "CN", "沪深300 之后的 500 只中盘股。", "000905.SH",
             board="aStock", index="sh000905", nominal=500, min_total=470),
    Universe("zz1000", "中证1000", "CN", "中证500 之后的 1000 只小盘股。", "000852.SH",
             board="aStock", index="sh000852", nominal=1000, min_total=950),
    Universe("sz50", "上证50", "CN", "上海市场市值最大、流动性最好的 50 只。", "000016.SH",
             board="aStock", index="sh000016", nominal=50, min_total=45),
    Universe("cyb_index", "创业板指", "CN", "创业板里市值大、流动性好的 100 只。", "399006.SZ",
             board="aStock", index="sz399006", nominal=100, min_total=95),
    Universe("kc50", "科创50", "CN", "科创板里市值大、流动性好的 50 只。", "000688.SH",
             board="aStock", index="sh000688", nominal=50, min_total=45),
    Universe("a_all", "全部 A 股", "CN", "沪深京三个交易所的全部 A 股（默认剔除北交所，见剔除项）。", "000300.SH",
             board="aStock", nominal=5500, min_total=4000),
    Universe("star", "科创板", "CN", "上交所科创板的全部股票。", "000688.SH",
             board="aStock", segment="科创板", nominal=600),
    Universe("chinext", "创业板", "CN", "深交所创业板的全部股票。", "399006.SZ",
             board="aStock", segment="创业板", nominal=1400),
    Universe("hk_main", "港股主板", "HK",
             "香港交易所主板的全部股票（约 2400 只；排行榜一页只给 20 只，第一次取要翻 120 多页，十来秒）。"
             "港股的排行榜没有近 N 日涨跌幅和资金流向。", "HSI.HK",
             board="main", nominal=2400, min_total=1500),
    Universe("watchlist", "自选股", "MIXED",
             "你的自选股（任意市场，指数不参加）。数据来自逐只的行情，没有近 N 日涨跌幅和资金流向。", ""),
]}


# ---------------------------------------------------------------- 剔除项 ----

EXCLUSIONS = [
    {"id": "st", "label": "ST / *ST 和退市整理", "default": True,
     "help": "名字里带 ST 或「退」的 A 股：被实施了风险警示或者正在退市整理，有退市风险。"
             "港股、美股没有这个标记，不受影响。"},
    {"id": "suspended", "label": "停牌", "default": True,
     "help": "停牌或者今天一笔都没成交的股票：价格不会动，也买卖不了。"},
    {"id": "new", "label": "上市头几天的新股", "default": True,
     "help": "名字以 N 或 C 开头的 A 股（上市首日、注册制新股的头 5 天）：没有涨跌幅限制，价格和平时不可比。"},
    {"id": "bj", "label": "北交所", "default": True,
     "help": "北交所要单独开通权限（前 20 个交易日日均资产 50 万元以上、两年交易经验），涨跌幅限制是 ±30%，"
             "流动性也和沪深不同，默认不放在一起比。"},
]
EXCLUSION_IDS = [e["id"] for e in EXCLUSIONS]


def _excluded_by(row: dict, which: set[str], ignore_suspended: bool) -> str | None:
    name = row.get("name") or ""
    if "st" in which and row.get("market") == "CN" and ("ST" in name.upper() or "退" in name):
        return "st"                        # 只有 A 股有 ST 标记；港股、美股的名字里带 ST 是别的意思
    if "suspended" in which and row.get("suspended") and not ignore_suspended:
        return "suspended"
    if "new" in which and row.get("market") == "CN" and name[:1] in ("N", "C"):
        return "new"
    if "bj" in which and str(row.get("symbol", "")).endswith(".BJ"):
        return "bj"
    return None


# ---------------------------------------------------------------- 条件 ----

@dataclass(frozen=True)
class Condition:
    field: str
    op: str
    value: float | tuple[float, float]
    note: str = ""

    def check(self, row: dict) -> bool | None:
        """符合返回 True，不符合 False，缺数据 None。"""
        v = row.get(self.field)
        if v is None or (isinstance(v, float) and not math.isfinite(v)):
            return None
        if self.op == "between":
            lo, hi = self.value  # type: ignore[misc]
            return lo <= v <= hi
        x = float(self.value)  # type: ignore[arg-type]
        return {">": v > x, ">=": v >= x, "<": v < x, "<=": v <= x}[self.op]

    def text(self, market: str) -> str:
        f = FIELDS[self.field]
        if self.op == "between":
            lo, hi = self.value  # type: ignore[misc]
            body = f"{f.label} 在 {_fmt(f, lo, market)} ~ {_fmt(f, hi, market)} 之间"
        else:
            body = f"{f.label} {OPS[self.op]} {_fmt(f, float(self.value), market)}"  # type: ignore[arg-type]
        return body + (f"（{self.note}）" if self.note else "")

    def public(self) -> dict:
        v = list(self.value) if isinstance(self.value, tuple) else self.value
        return {"field": self.field, "op": self.op, "value": v}


@dataclass(frozen=True)
class Sort:
    field: str
    direction: str = "desc"

    def text(self) -> str:
        return f"按「{FIELDS[self.field].label}」{DIRECTIONS[self.direction]}排"


def _fmt(f: Field, v: float, market: str) -> str:
    if f.kind == "money":
        unit = {"CN": "亿元", "HK": "亿港元"}.get(market, "亿（本币）")
        return f"{v / 1e8:g} {unit}"
    if f.unit == "%":
        return f"{v:g}%"
    if f.unit == "倍":
        return f"{v:g} 倍"
    if f.kind == "price":
        return f"{v:g} {'港元' if market == 'HK' else '元' if market == 'CN' else ''}".strip()
    return f"{v:g}"


def _number(v, what: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        raise ScreenError(f"{what} 应为数字")
    try:
        x = float(v)
    except ValueError:
        raise ScreenError(f"{what} 应为数字，收到 {str(v)[:20]!r}") from None
    if not math.isfinite(x):
        raise ScreenError(f"{what} 不是有效数字")
    return x


def parse_conditions(items) -> list[Condition]:
    """校验页面 / 助手给的条件：[{field, op, value}]，value 在 op 为 between 时是 [下限, 上限]。"""
    if not isinstance(items, list):
        raise ScreenError("conditions 应为条件列表，例如 [{\"field\": \"pe_ttm\", \"op\": \"<\", \"value\": 15}]")
    if not items:
        raise ScreenError("至少要有一个条件")
    if len(items) > MAX_CONDITIONS:
        raise ScreenError(f"条件最多 {MAX_CONDITIONS} 个")
    out = []
    for i, it in enumerate(items, 1):
        if not isinstance(it, dict):
            raise ScreenError(f"第 {i} 个条件应为对象：{{field, op, value}}")
        key, op = str(it.get("field") or "")[:40], str(it.get("op") or "")[:10]
        if key not in FIELDS:
            raise ScreenError(f"第 {i} 个条件的字段 {key!r} 不认识，可用：{'、'.join(FIELDS)}")
        if op not in OPS:
            raise ScreenError(f"第 {i} 个条件的比较符 {op!r} 不认识，可用：{'、'.join(OPS)}")
        label = f"第 {i} 个条件（{FIELDS[key].label}）的数值"
        if op == "between":
            v = it.get("value")
            if not isinstance(v, (list, tuple)) or len(v) != 2:
                raise ScreenError(f"{label}应为 [下限, 上限]")
            lo, hi = _number(v[0], label), _number(v[1], label)
            if lo > hi:
                raise ScreenError(f"{label}的下限大于上限")
            out.append(Condition(key, op, (lo, hi)))
        else:
            out.append(Condition(key, op, _number(it.get("value"), label)))
    return out


def parse_sort(spec) -> Sort | None:
    if spec in (None, {}, ""):
        return None
    if not isinstance(spec, dict):
        raise ScreenError("sort 应为对象：{field, direction}")
    key = str(spec.get("field") or "")[:40]
    direction = str(spec.get("direction") or "desc").lower()[:10]
    if key not in FIELDS:
        raise ScreenError(f"排序字段 {key!r} 不认识")
    if direction not in DIRECTIONS:
        raise ScreenError("排序方向只能是 asc（从低到高）或 desc（从高到低）")
    return Sort(key, direction)


# ---------------------------------------------------------------- 内置策略 ----

@dataclass
class Plan:
    conditions: list[Condition]
    sort: Sort
    pre_sort: Sort | None = None          # 排序字段要到第二段才有时，第一段先按这个排


@dataclass(frozen=True)
class Preset:
    id: str
    title: str
    summary: str
    logic: str
    limitations: tuple[str, ...]
    params: tuple[Param, ...]
    build: Callable[[dict, str], Plan] = field(repr=False, compare=False)
    columns: tuple[str, ...]
    markets: tuple[str, ...]              # 哪种股票池能用：CN / HK / MIXED（自选股）

    def defaults(self) -> dict:
        return {p.name: p.default for p in self.params}

    def public(self) -> dict:
        plans = {}
        for m in self.markets:                # 默认参数下的条件；同一个策略在不同市场可能不一样（港股没有近 60 日涨跌幅）
            plan = self.build(self.defaults(), m)
            plans[m] = {"conditions": [c.public() for c in plan.conditions],
                        "sort": {"field": plan.sort.field, "direction": plan.sort.direction},
                        "rules": [c.text(m) for c in plan.conditions] + [plan.sort.text()]}
        return {
            "id": self.id, "title": self.title, "summary": self.summary, "logic": self.logic,
            "limitations": list(self.limitations), "columns": list(self.columns), "markets": list(self.markets),
            "params": [{k: v for k, v in {"name": p.name, "label": p.label, "type": p.type, "default": p.default,
                                          "min": p.min, "max": p.max, "help": p.help or None}.items()
                        if v is not None} for p in self.params],
            "plans": plans,
        }


_EVIDENCE_SCOPE = "沪深300+中证500 现有的 800 只成分股，训练期 2006~2023 年、留出期 2023-12~2026-11"


def _value(p, market):
    conds = [Condition("pe_ttm", ">", 0, "排除亏损股"), Condition("pe_ttm", "<=", p["pe_max"]),
             Condition("pb", ">", 0), Condition("pb", "<=", p["pb_max"])]
    if p["cap_min_yi"] > 0:
        conds.append(Condition("market_cap", ">=", p["cap_min_yi"] * 1e8))
    return Plan(conds, Sort("pe_ttm", "asc"))


def _momentum(p, market):
    return Plan([Condition("chg_60d_pct", ">=", p["d60_min"]), Condition("chg_20d_pct", ">", 0),
                 Condition("chg_5d_pct", "<=", p["d5_max"], "最近一周没有过热")],
                Sort("chg_60d_pct", "desc"))


def _volume_surge(p, market):
    return Plan([Condition("change_pct", ">=", p["change_min"]), Condition("volume_ratio", ">=", p["vr_min"]),
                 Condition("turnover_pct", "between", (p["turnover_min"], p["turnover_max"]))],
                Sort("volume_ratio", "desc"))


def _oversold(p, market):
    return Plan([Condition("chg_60d_pct", "<=", p["d60_max"]), Condition("chg_5d_pct", ">", p["d5_min"], "开始回升"),
                 Condition("pe_ttm", ">", 0, "排除亏损股")],
                Sort("chg_60d_pct", "asc"))


def _money_flow(p, market):
    return Plan([Condition("main_net_ratio_pct", ">=", p["ratio_min"]), Condition("change_pct", ">", 0),
                 Condition("amount", ">=", p["amount_min_yi"] * 1e8, "成交太少的不算")],
                Sort("main_net_ratio_pct", "desc"))


def _small_cap(p, market):
    return Plan([Condition("float_market_cap", "<=", p["cap_max_yi"] * 1e8),
                 Condition("pe_ttm", ">", 0, "排除亏损股")],
                Sort("float_market_cap", "asc"))


def _reversal(p, market):
    return Plan([Condition("chg_20d_pct", "<=", p["d20_max"]), Condition("volume_ratio", "<=", p["vr_max"], "没有放量")],
                Sort("chg_20d_pct", "asc"))


def _near_high(p, market):
    conds = [Condition("chg_60d_pct", ">", 0, "近一个季度在涨")] if market == "CN" else []
    conds.append(Condition("pct_from_high_52w", ">=", -p["within_pct"]))
    pre = Sort("chg_52w_pct", "desc") if market == "CN" else Sort("market_cap", "desc")
    return Plan(conds, Sort("pct_from_high_52w", "desc"), pre_sort=pre)


PRESETS: dict[str, Preset] = {s.id: s for s in [
    Preset(
        "value", "低估值",
        "市盈率、市净率都低（而且是正数），市值不太小；按市盈率从低到高排。",
        "价格相对盈利和净资产便宜的公司，如果盈利能维持，估值有回到平均水平的可能——这是价值投资最朴素的做法。",
        ("便宜往往有原因：行业在萎缩、利润正处在周期高点（周期股利润最高的时候市盈率反而最低）、资产质量存疑。"
         "筛出来的常常扎堆在银行、地产、钢铁煤炭这几个行业。",
         "市盈率用的是最近四个季度已经公布的利润，看不到之后利润的变化。",
         f"这个项目自己检验过（{_EVIDENCE_SCOPE}）：账面市值比、盈利市值比高的股票，下个月只是略强"
         "（IC +0.020、+0.008，t 1.3、0.6），都不显著。也就是说在这段历史上，「便宜」本身没有带来稳定的超额收益。"),
        (Param("pe_max", "市盈率上限", "float", 15.0, 1, 100),
         Param("pb_max", "市净率上限", "float", 1.5, 0.1, 20),
         Param("cap_min_yi", "总市值下限(亿)", "float", 100.0, 0, 10000, help="0 表示不限")),
        _value, ("pe_ttm", "pb", "market_cap", "chg_ytd_pct"), ("CN", "HK", "MIXED")),
    Preset(
        "momentum", "趋势动量",
        "近 60 日涨得多、近 20 日也在涨，但最近 5 日没有暴涨；按近 60 日涨幅从高到低排。",
        "一些研究认为涨势会延续一段时间（动量效应）：近一个季度走强、最近又没有过热的股票，可能还会延续。",
        (f"这个项目自己的检验没有支持这个思路（{_EVIDENCE_SCOPE}）：12 个月动量和下个月收益的 IC 是 +0.008（t 0.6），"
         "等于没有；美股也是 0。反而「上个月涨得多的，下个月偏弱」（短期反转）在训练期显著（IC −0.038，t −3.2），"
         "留出期方向相同但不显著（t −0.6）。这个筛选要求近 20 日也在涨，正好落在短期反转不利的一边。",
         "趋势掉头的时候，前面涨得最多的往往跌得也最快。"),
        (Param("d60_min", "近60日涨幅下限(%)", "float", 15.0, -50, 500),
         Param("d5_max", "近5日涨幅上限(%)", "float", 15.0, -20, 100, help="去掉最近一周已经暴涨的")),
        _momentum, ("chg_60d_pct", "chg_20d_pct", "chg_5d_pct", "turnover_pct"), ("CN",)),
    Preset(
        "volume_surge", "放量上攻",
        "今天上涨、量比高、换手率在合理范围；按量比从高到低排。",
        "当天放量上涨说明有资金在积极买入，短线交易者常用它找「启动」的股票。",
        (f"这个项目自己的检验里（{_EVIDENCE_SCOPE}），「成交量放大的股票，下个月偏弱」在训练期很显著"
         "（20 日均量 ÷ 120 日均量，IC −0.041，t −4.1），留出期方向相同但不显著（t −0.9）。量比是只看一天的放量，"
         "口径不完全一样，但方向上这个筛选正好选在了检验里偏弱的那一边。",
         "量比、涨跌幅在盘中一直在变，收盘时可能已经不符合了；涨停的股票当天也买不进。"),
        (Param("change_min", "涨幅下限(%)", "float", 2.0, -10, 30),
         Param("vr_min", "量比下限", "float", 2.0, 0.5, 50),
         Param("turnover_min", "换手率下限(%)", "float", 3.0, 0, 100),
         Param("turnover_max", "换手率上限(%)", "float", 15.0, 0.1, 100, help="换手太高往往是炒作，去掉")),
        _volume_surge, ("change_pct", "volume_ratio", "turnover_pct", "amount"), ("CN", "HK", "MIXED")),
    Preset(
        "oversold", "超跌回升",
        "近 60 日跌得多、近 5 日开始回升，剔除亏损股；按近 60 日跌幅从大到小排。",
        "跌得多的股票，一旦开始回升，可能会有一段修复性的反弹。",
        ("下跌常常有基本面的原因（业绩变差、行业出事），跌得多不等于便宜；「开始回升」只看了近 5 日，"
         "很可能只是下跌途中的反弹。",
         f"这个项目自己的检验里（{_EVIDENCE_SCOPE}），120 日涨跌和下个月收益在截面上没有显著关系"
         "（IC −0.014，t −1.1）；更短的「上个月跌得多的下个月偏强」训练期显著、留出期不显著（t −0.6）。"),
        (Param("d60_max", "近60日涨跌幅上限(%)", "float", -25.0, -90, 0, help="例如 -25 表示近 60 日至少跌了 25%"),
         Param("d5_min", "近5日涨幅下限(%)", "float", 0.0, -20, 50)),
        _oversold, ("chg_60d_pct", "chg_5d_pct", "pe_ttm", "pb"), ("CN",)),
    Preset(
        "money_flow", "资金流入",
        "主力净流入占成交额的比例高、今天上涨、成交额不太小；按主力净流入占比从高到低排。",
        "大单净买入多，说明当天有大资金在买。",
        ("「主力」是按单笔成交金额划出来的大单（腾讯的口径），不等于机构；大资金也可以拆成小单买卖。"
         "各家软件的划分不同，数字对不上是正常的。",
         "这是今天（盘中就是到此刻）的数，盘中会变。这个项目没有检验过资金流向和之后涨跌的关系。"),
        (Param("ratio_min", "主力净流入占比下限(%)", "float", 10.0, 0, 100),
         Param("amount_min_yi", "成交额下限(亿)", "float", 1.0, 0, 1000)),
        _money_flow, ("main_net_ratio_pct", "main_net_inflow", "change_pct", "amount"), ("CN",)),
    Preset(
        "small_cap", "小市值",
        "流通市值最小的一批，剔除亏损股（ST 默认已剔除）；按流通市值从小到大排。",
        "小公司成长空间大、关注的人少，一些市场的历史上有过「小市值溢价」。",
        ("流动性差：成交额小、买卖价差大，资金稍多一点进出就会影响价格。",
         "退市风险更高（市值、财务、面值退市），A 股注册制以后小市值公司越来越多。",
         "这个项目没有检验过市值因子；做过检验的 800 只股票都是沪深300、中证500 的大中盘股，覆盖不到这里。"),
        (Param("cap_max_yi", "流通市值上限(亿)", "float", 50.0, 1, 10000),),
        _small_cap, ("float_market_cap", "market_cap", "pe_ttm", "turnover_pct"), ("CN", "HK", "MIXED")),
    Preset(
        "reversal", "短期反转（缩量回调）",
        "近 20 日（约一个月）跌得多、今天没有放量；按近 20 日跌幅从大到小排。",
        "上个月跌得多、而且没有放量的股票，下跌更可能是情绪造成的，之后有回补的倾向（短期反转）。",
        (f"这是这几个选法里唯一和这个项目自己的检验方向一致的（{_EVIDENCE_SCOPE}）：训练期里，上个月跌得多的"
         "下个月偏强（IC −0.038，t −3.2），成交量放大的下个月偏弱（IC −0.041，t −4.1）。但留出期两条都只剩一半左右的强度、"
         "不显著（t −0.6、−0.9）；训练期里按这两个特征分五组，最好和最差的两组每月只差 0.6%~0.8%，还没扣交易成本。",
         "检验用的是上个月的涨跌和按月调整；拿来做更短的交易没有依据。检验用的是今天的成分股，有幸存者偏差。",
         "量比只看今天一天，和检验里的「20 日均量 ÷ 120 日均量」口径不同。"),
        (Param("d20_max", "近20日涨跌幅上限(%)", "float", -10.0, -80, 0, help="例如 -10 表示近 20 日至少跌了 10%"),
         Param("vr_max", "量比上限", "float", 1.0, 0.1, 5)),
        _reversal, ("chg_20d_pct", "volume_ratio", "chg_60d_pct", "pe_ttm"), ("CN",)),
    Preset(
        "near_high", "接近一年高点",
        "最新价离 52 周最高价不远；A 股另外要求近 60 日在涨。按离最高价的距离从近到远排。",
        "股价接近过去一年的最高价，说明市场愿意在高位接手。有研究认为投资者对「接近新高」反应不足，"
        "这类股票之后偏强（52 周高点效应）。",
        ("这个项目没有检验过 52 周高点效应。",
         "52 周最高价是不复权的价格：一年内有过送转、拆股或大额分红的股票，最高价不可比，会被漏掉或排错。",
         f"52 周最高价要逐只查行情，所以只查第一段排在前面的 {QUOTE_LIMIT} 只（A 股按近 52 周涨幅、港股按总市值排），"
         "排在后面的没有查。"),
        (Param("within_pct", "距最高价(%)", "float", 5.0, 0, 50, help="5 表示最新价不低于 52 周最高价的 95%"),),
        _near_high, ("pct_from_high_52w", "chg_52w_pct", "chg_60d_pct", "market_cap"), ("CN", "HK", "MIXED")),
]}


def _normalize(preset: Preset, params: dict | None) -> dict:
    params = dict(params or {})
    known = {p.name for p in preset.params}
    unknown = [k for k in params if k not in known]
    if unknown:
        raise ScreenError(f"选股策略「{preset.title}」没有参数 {unknown}，可用：{sorted(known)}")
    out = {}
    for p in preset.params:
        v = _number(params.get(p.name, p.default), f"参数 {p.name}（{p.label}）")
        if (p.min is not None and v < p.min) or (p.max is not None and v > p.max):
            raise ScreenError(f"参数 {p.name}（{p.label}）应在 {p.min:g} ~ {p.max:g} 之间，收到 {v:g}")
        out[p.name] = v
    if preset.id == "volume_surge" and out["turnover_min"] > out["turnover_max"]:
        raise ScreenError("换手率下限不能大于上限")
    return out


# ---------------------------------------------------------------- 取数 ----

def _quote_row(q: dict) -> dict:
    """批量行情 -> 和排行榜一样的字段。"""
    row = {k: q.get(k) for k in ("symbol", "name", "market", "kind", "price", "change", "change_pct",
                                 "amplitude_pct", "turnover_pct", "volume_ratio", "amount", "market_cap",
                                 "float_market_cap", "pe_ttm", "pb", "volume")}
    row.update(_from_52w(q))
    row["suspended"] = q.get("volume") == 0
    row["board"] = MARKET_NAMES.get(q.get("market") or "", "")
    return row


def _from_52w(q: dict) -> dict:
    price, hi, lo = q.get("price"), q.get("high_52w"), q.get("low_52w")
    return {"pct_from_high_52w": (price / hi - 1) * 100 if price and hi else None,
            "pct_from_low_52w": (price / lo - 1) * 100 if price and lo else None}


@dataclass
class _Pool:
    rows: list[dict]
    size: int
    fetched_at: float | None = None
    intraday: bool = False
    notes: list[str] = field(default_factory=list)


def _load_pool(u: Universe, watchlist: list[dict] | None) -> _Pool:
    if u.id == "watchlist":
        items = [w for w in (watchlist or []) if w.get("kind") != "index"]
        skipped = len(watchlist or []) - len(items)
        quotes = ds.get_quotes([w["symbol"] for w in items]) if items else []
        rows = [_quote_row(q) for q in quotes if not q.get("error")]
        notes = []
        if skipped:
            notes.append(f"自选股里有 {skipped} 个指数，不参加选股")
        bad = [q["symbol"] for q in quotes if q.get("error")]
        if bad:
            notes.append(f"{len(bad)} 只没有取到行情：{'、'.join(bad[:5])}")
        if not rows:
            raise ScreenError("自选股里没有可以参加选股的股票" if not items else "自选股的行情都没有取到，请稍后再试")
        pending = any(day_bar_pending(m) for m in {r["market"] for r in rows})    # 和排行榜那条路一样，含午休
        return _Pool(rows, len(items), time.time(), pending, notes)
    snap = ds.get_board(u.market, u.board, UNIVERSES["a_all"].min_total if u.market == "CN" else u.min_total)
    rows, notes = snap.rows, []
    size = snap.total
    # 翻页时漏掉的股票，要说清是哪一份名单里的。快照漏的是全部 A 股（或港股主板）里的，不一定在这个池里：
    # 整池就是快照的，照实说；按板块分出来的说不准，写"可能有"；指数池逐只对过成分股，一只不缺就和它无关，
    # 不提（盘中选沪深300 时出过"股票池里有 1 只没有取到"，其实 300 只都在），缺了才提一句可能的原因。
    # 指数池自己的名单漏了，另说一条。
    if u.index:
        members = ds.get_index_members(u.index, u.min_total)
        by_symbol = {r["symbol"]: r for r in rows}
        rows = [by_symbol[s] for s in members.symbols if s in by_symbol]
        lost = len(members.symbols) - len(rows)
        if members.missing:
            notes.append(f"翻页期间排名有变动，成分股名单里有 {members.missing} 只没有取到")
        if lost:
            notes.append(f"成分股里有 {lost} 只在全部 A 股的快照里没有找到，没有参加筛选")
            if snap.missing:
                notes.append(f"翻页期间排名有变动，全部 A 股里有 {snap.missing} 只没有取到，缺的成分股可能就在其中")
        size = len(members.symbols)
    elif u.segment:
        rows = [r for r in rows if r.get("board") == u.segment]
        size = len(rows)
        if snap.missing:
            notes.append(f"翻页期间排名有变动，全部 A 股里有 {snap.missing} 只没有取到，其中可能有{u.segment}的股票")
    elif snap.missing:
        notes.append(f"翻页期间排名有变动，股票池里有 {snap.missing} 只没有取到")
    return _Pool(rows, size, snap.fetched_at, snap.intraday, notes)


def _benchmarks(markets: set[str], u: Universe) -> dict[str, dict]:
    """各市场基准指数此刻的点位和行情时间（也用作"数据时间"）。取不到不影响选股。"""
    wanted = {m: (u.benchmark, _bench_name(u)) if u.benchmark else BENCHMARKS[m] for m in markets if m in BENCHMARKS}
    out: dict[str, dict] = {}
    try:
        quotes = ds.get_quotes([s for s, _ in wanted.values()])
    except DataError:
        return out
    for (m, (sym, name)), q in zip(wanted.items(), quotes):
        if not q.get("error") and q.get("price"):
            out[m] = {"symbol": sym, "name": q.get("name") or name, "price": q["price"], "time": q.get("time")}
    return out


def _bench_name(u: Universe) -> str:
    return {"000300.SH": "沪深300", "000905.SH": "中证500", "000852.SH": "中证1000", "000016.SH": "上证50",
            "399006.SZ": "创业板指", "000688.SH": "科创50", "HSI.HK": "恒生指数"}.get(u.benchmark, u.benchmark)


# ---------------------------------------------------------------- 运行 ----

@dataclass
class ScreenRequest:
    universe: str
    preset: str | None = None
    params: dict | None = None
    conditions: list | None = None
    tech: str | None = None
    sort: dict | None = None
    limit: int = DEFAULT_LIMIT
    exclude: list | None = None


def _sort_key(f: str, direction: str):
    def key(row):
        v = row.get(f)
        if v is None or (isinstance(v, float) and not math.isfinite(v)):
            return (1, 0.0)
        return (0, v if direction == "asc" else -v)
    return key


def _stage(u: Universe, key: str) -> int:
    """字段在这个池里第几段才有：1 快照里就有；2 要逐只查批量行情；0 这个池没有。"""
    markets = FIELDS[key].markets
    if u.market == "MIXED":
        return 1 if "QUOTE" in markets else 0
    if u.market in markets:
        return 1
    return 2 if "QUOTE" in markets else 0


def _validate_tech(text: str) -> str:
    text = str(text or "").strip()
    if not text:
        return ""
    probe = pd.DataFrame({"date": pd.bdate_range("2024-01-02", periods=40), "open": 10.0, "high": 10.5,
                          "low": 9.5, "close": np.linspace(9.0, 11.0, 40), "volume": 1e6})
    try:
        expr_mod.evaluate(text, probe)
    except expr_mod.ExprError as exc:
        raise ScreenError(f"技术条件有误：{exc}") from None
    return text


def run(req: ScreenRequest, watchlist: list[dict] | None = None) -> dict:
    """跑一次选股。请求不合法抛 ScreenError（400），数据源出问题抛 DataError（502）。"""
    started = time.time()
    u = UNIVERSES.get(str(req.universe or ""))
    if u is None:
        raise ScreenError(f"没有名为 {req.universe!r} 的股票池，可用：{'、'.join(UNIVERSES)}")
    market = u.market
    if (req.preset is None) == (req.conditions is None):
        raise ScreenError("preset（内置选股策略）和 conditions（自己搭的条件）要给一个，而且只能给一个")
    preset = None
    params: dict = {}
    if req.preset is not None:
        preset = PRESETS.get(str(req.preset))
        if preset is None:
            raise ScreenError(f"没有名为 {req.preset!r} 的选股策略，可用：{'、'.join(PRESETS)}")
        if market not in preset.markets:
            raise ScreenError(f"「{preset.title}」要用到{u.name}没有的数据，可以用在："
                              + "、".join(x.name for x in UNIVERSES.values() if x.market in preset.markets))
        params = _normalize(preset, req.params)
        plan = preset.build(params, market)
        sort = plan.sort
        pre_sort = plan.pre_sort
        if req.sort:
            raise ScreenError("内置选股策略的排序是规则的一部分，不能改；要换排序请用自己搭的条件")
    else:
        if req.params:
            raise ScreenError("params 只用于内置选股策略；自己搭条件时请直接写在 conditions 里")
        conds = parse_conditions(req.conditions)
        sort = parse_sort(req.sort) or Sort("market_cap", "desc")
        plan = Plan(conds, sort)
        pre_sort = None
    for c in plan.conditions + [sort]:
        if _stage(u, c.field) == 0:
            raise ScreenError(f"{u.name}没有「{FIELDS[c.field].label}」这个数据")
    try:
        limit = int(req.limit if req.limit is not None else DEFAULT_LIMIT)
    except (TypeError, ValueError):
        raise ScreenError("limit 应为整数") from None
    if not 1 <= limit <= MAX_LIMIT:
        raise ScreenError(f"limit 应在 1 ~ {MAX_LIMIT} 之间")
    if req.exclude is None:
        exclude = {e["id"] for e in EXCLUSIONS if e["default"]}
    else:
        if not isinstance(req.exclude, list) or any(str(x) not in EXCLUSION_IDS for x in req.exclude):
            raise ScreenError(f"exclude 只能从这些里选：{'、'.join(EXCLUSION_IDS)}")
        exclude = {str(x) for x in req.exclude}
    tech = _validate_tech(req.tech) if req.tech else ""

    pool = _load_pool(u, watchlist)
    notes = list(pool.notes)
    # 开盘前（集合竞价时）成交量都还是 0，看起来像全部停牌：这时不按停牌剔除
    suspended = sum(1 for r in pool.rows if r.get("suspended"))
    ignore_suspended = "suspended" in exclude and suspended > len(pool.rows) * 0.5
    if ignore_suspended:
        notes.append("现在多数股票的成交量还是 0（多半是开盘前），这次没有按停牌剔除")
    excluded: dict[str, int] = {}
    kept = []
    for r in pool.rows:
        why = _excluded_by(r, exclude, ignore_suspended)
        if why:
            excluded[why] = excluded.get(why, 0) + 1
        else:
            kept.append(r)

    first = [c for c in plan.conditions if _stage(u, c.field) == 1]
    second = [c for c in plan.conditions if _stage(u, c.field) == 2]
    lacking: dict[str, int] = {}
    matched = []
    for r in kept:
        ok = True
        for c in first:
            res = c.check(r)
            if res is None:
                lacking[c.field] = lacking.get(c.field, 0) + 1
            if not res:
                ok = False
                break
        if ok:
            matched.append(r)
    stage1_count = len(matched)

    order = sort if _stage(u, sort.field) == 1 else (pre_sort or Sort("market_cap", "desc"))
    matched.sort(key=_sort_key(order.field, order.direction))
    checked_quotes = None
    if second or _stage(u, sort.field) == 2:
        head = matched[:QUOTE_LIMIT]
        if len(matched) > QUOTE_LIMIT:
            notes.append(f"第一段符合的有 {len(matched)} 只，52 周高低点只查了{order.text()}的前 {QUOTE_LIMIT} 只")
        quotes = {q["symbol"]: q for q in ds.get_quotes([r["symbol"] for r in head]) if not q.get("error")}
        enriched = []
        for r in head:
            q = quotes.get(r["symbol"])
            r = {**r, **(_from_52w({**q, "price": r.get("price") or q.get("price")}) if q else
                        {"pct_from_high_52w": None, "pct_from_low_52w": None})}
            res = [c.check(r) for c in second]
            for c, x in zip(second, res):
                if x is None:
                    lacking[c.field] = lacking.get(c.field, 0) + 1
            if all(res):
                enriched.append(r)
        matched = enriched
        checked_quotes = len(head)
        matched.sort(key=_sort_key(sort.field, sort.direction))
    elif order is not sort:
        matched.sort(key=_sort_key(sort.field, sort.direction))

    tech_info = None
    if tech:
        matched, tech_info, tech_notes = _apply_tech(matched, tech)
        notes += tech_notes

    for key, n in lacking.items():
        notes.append(f"{n} 只缺少「{FIELDS[key].label}」的数据，按不符合处理")
    bench = _benchmarks({r["market"] for r in pool.rows} or {market}, u)
    if pool.intraday:
        notes.insert(0, "今天的数据还没定下来（交易时段、午休，或者刚收盘、收盘价和成交量还在更新时取的），之后还会变")
    notes.append("数据来自腾讯财经的排行榜和行情接口（没有公开文档，可能延迟、改版或限流）；"
                 "近 N 日涨跌幅是含分红的复权口径。")
    columns = _columns(preset, plan, u)
    items = [_item(r, columns) for r in matched[:limit]]
    rules = _rules(u, pool.size, exclude, plan, sort, pre_sort, limit, tech, checked_quotes, market)
    title = f"{u.name} · {preset.title if preset else '自定义条件'}"
    as_of = next((b["time"] for b in bench.values() if b.get("time")), None)
    return {
        "type": "screen",
        "id": None,
        "title": title,
        "universe": {"id": u.id, "name": u.name, "market": market, "size": pool.size},
        "preset": {"id": preset.id, "title": preset.title, "params": params} if preset else None,
        "conditions": [c.public() for c in plan.conditions],
        "sort": {"field": sort.field, "direction": sort.direction},
        "tech": tech or None,
        "exclude": sorted(exclude),
        "limit": limit,
        "rules": rules,
        "columns": [FIELDS[k].public() for k in columns],
        "items": items,
        "counts": {"pool": pool.size, "scanned": len(kept), "excluded": excluded, "matched_first_stage": stage1_count,
                   "checked_quotes": checked_quotes, "checked_tech": tech_info, "matched": len(matched),
                   "shown": len(items)},
        "as_of": as_of,
        "fetched_at": datetime.fromtimestamp(pool.fetched_at or time.time(), MARKET_TZ["CN"]).isoformat(timespec="seconds"),
        "intraday": pool.intraday,
        "market_status": [market_status(m) for m in sorted({r["market"] for r in pool.rows} or {market})
                          if m in MARKET_TZ],
        "benchmarks": bench,
        "logic": preset.logic if preset else None,
        "limitations": list(preset.limitations) if preset else [
            "自己搭的条件没有经过任何检验；同一段行情上反复调条件、挑结果最好看的那组，等于事后挑选。"],
        "notes": notes,
        "disclaimer": DISCLAIMER,
        "elapsed_ms": int((time.time() - started) * 1000),
    }


def record_key(result: dict) -> str:
    """选股记录的去重键：同一个数据日期、同样的请求（股票池、选股策略和参数或者条件、排序、技术条件、剔除项、只数）
    算同一条记录，反复跑只更新那一条。数据日期取基准指数的行情时间，取不到就用取数的时间。"""
    req = {"universe": (result.get("universe") or {}).get("id"), "preset": result.get("preset"),
           **{k: result.get(k) for k in ("conditions", "sort", "tech", "exclude", "limit")}}
    day = str(result.get("as_of") or result.get("fetched_at") or "")[:10]
    digest = hashlib.sha1(json.dumps(req, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:20]
    return f"{day}/{digest}"


def _apply_tech(rows: list[dict], tech: str) -> tuple[list[dict], dict, list[str]]:
    """技术条件：只对前 TECH_LIMIT 只逐只取日 K（顺序，不并发），按最近一根完整的日 K 判断。"""
    need = int(min(max(60, expr_mod.max_window(tech) * 3 + 5), 1600))
    head = rows[:TECH_LIMIT]
    kept, failed, notes_seen = [], [], []
    intraday_dropped = False
    for r in head:
        try:
            sym = parse_symbol(r["symbol"])
            today = datetime.now(MARKET_TZ[sym.market]).date()
            hist = ds.get_history(sym, today - timedelta(days=10), warmup_days=need)
            df, dropped = ds.complete_bars(hist.df, sym.market)
            intraday_dropped |= dropped
            if len(df) < 2:
                raise DataError("K 线太少")
            ok = bool(expr_mod.evaluate(tech, df).iloc[-1])
        except (DataError, ValueError) as exc:
            failed.append(f"{r['name']}（{exc}）" if isinstance(exc, DataError) else r["name"])
            continue
        if hist.note and hist.note not in notes_seen:
            notes_seen.append(hist.note)
        if ok:
            kept.append({**r, "tech_as_of": df["date"].iloc[-1].strftime("%Y-%m-%d")})
    notes = []
    if len(rows) > TECH_LIMIT:
        notes.append(f"技术条件只检查了排在前面的 {TECH_LIMIT} 只（共 {len(rows)} 只符合前面的条件），后面的没有检查")
    if intraday_dropped:
        notes.append("技术条件按上一个交易日收盘的日 K 判断（今天的日 K 还没定下来）")
    if failed:
        notes.append(f"{len(failed)} 只没取到日 K，没有判断技术条件：{'、'.join(failed[:3])}")
    notes += [f"技术条件：{n}" for n in notes_seen]
    return kept, {"checked": len(head), "passed": len(kept), "failed": len(failed)}, notes


def _columns(preset: Preset | None, plan: Plan, u: Universe) -> list[str]:
    keys = list(preset.columns) if preset else []
    keys += [c.field for c in plan.conditions] + [plan.sort.field]
    out = []
    for k in keys:
        if k in ("price", "change_pct") or k in out or _stage(u, k) == 0:
            continue
        out.append(k)
    return out[:6]


def _round(key: str, v):
    if v is None or (isinstance(v, float) and not math.isfinite(v)):
        return None
    f = FIELDS.get(key)
    digits = f.digits if f else 2
    return round(float(v)) if digits == 0 else round(float(v), digits)


def _item(r: dict, columns: list[str]) -> dict:
    out = {"symbol": r["symbol"], "name": r["name"], "market": r["market"], "board": r.get("board"),
           "currency": CURRENCY.get(r["market"]), "price": _round("price", r.get("price")),
           "change_pct": _round("change_pct", r.get("change_pct")),
           "values": {k: _round(k, r.get(k)) for k in columns}}
    if r.get("tech_as_of"):
        out["tech_as_of"] = r["tech_as_of"]
    return out


def _rules(u, size, exclude, plan, sort, pre_sort, limit, tech, checked_quotes, market) -> list[str]:
    labels = {e["id"]: e["label"] for e in EXCLUSIONS}
    out = [f"股票池：{u.name}（{size} 只）"]
    if exclude:
        out.append("剔除：" + "、".join(labels[e] for e in EXCLUSION_IDS if e in exclude))
    out += [c.text(market) for c in plan.conditions]
    if tech:
        out.append(f"技术条件（按最近一根完整的日 K）：{tech}")
    if checked_quotes is not None and pre_sort is not None:
        out.append(f"52 周高低点要逐只查：先{pre_sort.text()}，只查前 {QUOTE_LIMIT} 只")
    out.append(f"{sort.text()}，取前 {limit} 只")
    return out


def meta() -> dict:
    """页面要的全部说明：股票池、可筛字段、比较符、剔除项、内置选股策略。"""
    universes = []
    for u in UNIVERSES.values():
        bench = BENCHMARKS if u.market == "MIXED" else None
        universes.append({
            "id": u.id, "name": u.name, "market": u.market, "help": u.help, "approx_size": u.nominal or None,
            "benchmark": ({"symbol": u.benchmark, "name": _bench_name(u)} if not bench else
                          {m: {"symbol": s, "name": n} for m, (s, n) in bench.items()}),
            "presets": [p.id for p in PRESETS.values() if u.market in p.markets],
            "fields": [k for k in FIELDS if _stage(u, k)],
        })
    return {
        "universes": universes,
        "fields": [f.public() for f in FIELDS.values()],
        "ops": [{"op": k, "label": v} for k, v in OPS.items()],
        "directions": [{"direction": k, "label": v} for k, v in DIRECTIONS.items()],
        "exclusions": EXCLUSIONS,
        "presets": [p.public() for p in PRESETS.values()],
        "limits": {"max_conditions": MAX_CONDITIONS, "default_limit": DEFAULT_LIMIT, "max_limit": MAX_LIMIT,
                   "quote_limit": QUOTE_LIMIT, "tech_limit": TECH_LIMIT, "tech_max_len": expr_mod.MAX_LEN},
        "expression_help": expr_mod.DOC,
        "disclaimer": DISCLAIMER,
    }


# ------------------------------------------------------------ 事后跟踪 ----

TRACK_PRICE_NOTE = ("涨跌是现在的价格比记录时的价格。记录以后有除权除息（分红、送转、拆股）的股票，逐只看过腾讯日 K 上的"
                    "除权标注，按复权口径（分红再投入）算，不然除权那天价格掉下来会被当成亏损；基准指数是价格指数，不含分红，"
                    "所以有分红的股票和指数比稍占便宜。")
MAX_ADJUSTED = 20          # 一次跟踪最多给几只按复权修正：每只要取一次复权日 K，腾讯的复权接口取得密了会被封
ACTION_WORKERS = 4         # 核对除权除息（不复权的 K 线接口，不受限流）的并发数
TRACK_SAMPLE_NOTE = ("这只是某一天按一条规则选出的一批股票，涨跌里运气占很大一部分。" + SMALL_SAMPLE
                     + "要看一个选法好不好，得攒很多次、很长时间的记录再比。")
TRACK_WEIGHT_NOTE = "平均涨跌是等权的：每只股票算一份，不考虑手数、费用和买不买得进（涨停、停牌）。"


def _iso_date(text) -> date | None:
    try:
        return datetime.fromisoformat(str(text)).date()
    except (TypeError, ValueError):
        return None


def _chg_pct(then, now) -> float | None:
    if not then or now is None or not math.isfinite(float(then)) or not math.isfinite(float(now)):
        return None
    return round((float(now) / float(then) - 1) * 100, 2)


def _adjusted_change(symbol: str, day_then: date, price_then, price_now) -> float | None:
    """复权口径（分红再投入）的涨跌：现价 × 现在的复权因子 ÷（记录时的价格 × 记录那天的复权因子）。取不到复权数据返回 None。"""
    hist = ds.get_history(symbol, start=day_then)
    if hist.degraded or not price_then or price_now is None:
        return None
    df = hist.df
    then = df[df["date"] <= pd.Timestamp(day_then)]
    if not len(then):
        return None
    return _chg_pct(float(price_then) * float(then["factor"].iloc[-1]), float(price_now) * float(df["factor"].iloc[-1]))


def _apply_actions(rows: list[dict], by_market: dict[str, dict]) -> list[str]:
    """记录以后有除权除息的，改用复权口径的涨跌；有除权、但取不到复权数据的不算进平均。返回要写进 notes 的话。

    先用不复权的 K 线接口逐只看有没有除权标注（不受限流），只给有的那几只取复权日 K（最多 MAX_ADJUSTED 只）。
    """
    todo = [r for r in rows if r["raw_change_pct"] is not None]
    if not todo:
        return []

    def since(r):
        return date.fromisoformat(by_market[r["market"]]["data_date_then"])

    def look(r):
        try:
            return ds.get_corporate_actions(r["symbol"], since(r))
        except (DataError, SymbolError, ValueError):
            return None
    with ThreadPoolExecutor(max_workers=ACTION_WORKERS, thread_name_prefix="actions") as pool:
        found = list(pool.map(look, todo))
    unchecked, left_out, budget = [], [], MAX_ADJUSTED
    for r, acts in zip(todo, found):
        r["actions"] = acts
        if acts is None:
            unchecked.append(r["name"])            # 没核对成：照旧按不复权的价格算，在 notes 里说
            continue
        if not acts:
            continue
        chg = None
        if budget > 0:
            budget -= 1
            try:
                chg = _adjusted_change(r["symbol"], since(r), r["price_then"], r["price_now"])
            except (DataError, SymbolError, ValueError):
                chg = None
        r["change_pct"], r["adjusted"] = chg, chg is not None
        if chg is None:
            left_out.append(r["name"])
    notes = []
    adjusted = [r["name"] for r in todo if r["adjusted"]]
    if adjusted:
        notes.append(f"{len(adjusted)} 只在记录以后有除权除息（分红、送转、拆股），涨跌按复权口径算：" + "、".join(adjusted[:5])
                     + ("等" if len(adjusted) > 5 else ""))
    if left_out:
        notes.append(f"{len(left_out)} 只在记录以后有除权除息，但没取到复权数据（一次最多修正 {MAX_ADJUSTED} 只），"
                     "不知道真实的涨跌，没有算进平均：" + "、".join(left_out[:5]) + ("等" if len(left_out) > 5 else ""))
    if unchecked:
        notes.append(f"{len(unchecked)} 只没能核对记录以后有没有除权除息，按不复权的价格算（有送转、拆股的话会显示成大跌）："
                     + "、".join(unchecked[:5]) + ("等" if len(unchecked) > 5 else ""))
    return notes


def track(record: dict) -> dict:
    """一条选股记录的事后跟踪：这批股票现在的价格、各自的涨跌、等权平均，和同期基准指数比。

    每个市场分开算：记录时的数据日期（基准指数的行情时间）和现在是同一天，就是"还没有可比的数据"。
    记录以后有除权除息的，涨跌按复权口径算（见 _apply_actions）。
    """
    started = time.time()
    items = list(record.get("items") or [])
    benches = dict(record.get("benchmarks") or {})
    wanted = [i["symbol"] for i in items] + [b["symbol"] for b in benches.values()]
    quotes = {q["symbol"]: q for q in ds.get_quotes(list(dict.fromkeys(wanted)))} if wanted else {}

    def price(sym):
        q = quotes.get(sym) or {}
        return (None, q.get("error")) if q.get("error") or q.get("price") is None else (q["price"], None)

    then_day = _iso_date(record.get("fetched_at"))
    markets = list(dict.fromkeys([i["market"] for i in items] + list(benches)))
    by_market: dict[str, dict] = {}
    for m in markets:
        b = benches.get(m)
        q = quotes.get(b["symbol"]) if b else None
        day_then = _iso_date(b.get("time")) if b else None
        day_now = _iso_date(q.get("time")) if q and not q.get("error") else None
        if day_now is None:                    # 基准取不到时，看这个市场里随便一只股票的行情时间
            day_now = next((_iso_date(quotes[i["symbol"]].get("time")) for i in items
                            if i["market"] == m and i["symbol"] in quotes and quotes[i["symbol"]].get("time")), None)
        day_then = day_then or then_day
        comparable = bool(day_then and day_now and day_now > day_then)
        bench = None
        if b:
            now, _ = price(b["symbol"])
            bench = {"symbol": b["symbol"], "name": b.get("name"), "price_then": b.get("price"), "price_now": now,
                     "change_pct": _chg_pct(b.get("price"), now) if comparable else None}
        by_market[m] = {"market": m, "name": MARKET_NAMES.get(m, m), "comparable": comparable,
                        "data_date_then": day_then.isoformat() if day_then else None,
                        "data_date_now": day_now.isoformat() if day_now else None, "benchmark": bench}

    rows, missing = [], []
    for it in items:
        now, err = price(it["symbol"])
        chg = _chg_pct(it.get("price"), now) if by_market[it["market"]]["comparable"] else None
        rows.append({"symbol": it["symbol"], "name": it["name"], "market": it["market"], "currency": it.get("currency"),
                     "price_then": it.get("price"), "price_now": now, "change_pct": chg, "raw_change_pct": chg,
                     "actions": None, "adjusted": False, "beat_benchmark": None, "error": err})
        if err:
            missing.append(it["name"])
    action_notes = _apply_actions(rows, by_market)
    for r in rows:
        bench_chg = (by_market[r["market"]]["benchmark"] or {}).get("change_pct")
        if r["change_pct"] is not None and bench_chg is not None:
            r["beat_benchmark"] = r["change_pct"] > bench_chg

    summary = []
    for m, g in by_market.items():
        vals = [r["change_pct"] for r in rows if r["market"] == m and r["change_pct"] is not None]
        if not any(r["market"] == m for r in rows):
            continue
        bench_chg = (g["benchmark"] or {}).get("change_pct")
        avg = round(float(np.mean(vals)), 2) if vals else None
        summary.append({**g, "count": len(vals),
                        "adjusted": sum(1 for r in rows if r["market"] == m and r["adjusted"]),
                        "left_out": sum(1 for r in rows if r["market"] == m and r["raw_change_pct"] is not None
                                        and r["change_pct"] is None),
                        "avg_change_pct": avg,
                        "median_change_pct": round(float(np.median(vals)), 2) if vals else None,
                        "up": sum(1 for v in vals if v > 0), "down": sum(1 for v in vals if v < 0),
                        "beat": sum(1 for r in rows if r["market"] == m and r["beat_benchmark"]),
                        "excess_pct": round(avg - bench_chg, 2) if avg is not None and bench_chg is not None else None})

    comparable = any(g["comparable"] for g in summary)
    notes = []
    if not comparable:
        notes.append("这条记录和现在还是同一个交易日的数据，还没有可比的数据；过一个交易日以后再来看。")
    elif not all(g["comparable"] for g in summary):
        notes.append("有的市场和记录时还是同一个交易日，那部分还没有可比的数据。")
    if missing:
        notes.append(f"{len(missing)} 只取不到现在的价格（可能停牌、退市或者代码变了），没有算进去："
                     + "、".join(missing[:5]))
    notes += action_notes + [TRACK_PRICE_NOTE, TRACK_WEIGHT_NOTE, TRACK_SAMPLE_NOTE]
    created = record.get("created_at")
    return {
        "type": "screen_track",
        "id": record.get("id"),
        "title": record.get("title"),
        "created_at": created,
        "as_of": record.get("as_of"),
        "days": int((time.time() - created) // 86400) if isinstance(created, (int, float)) else None,
        "comparable": comparable,
        "items": rows,
        "summary": summary,
        "notes": notes,
        "disclaimer": DISCLAIMER,
        "elapsed_ms": int((time.time() - started) * 1000),
    }
