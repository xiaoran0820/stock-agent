"""研究模块公用的：错误类型、给人看的固定文字、数字和日期的小工具。"""

from __future__ import annotations

import hashlib
import json
import math
from datetime import date, datetime, timezone

import numpy as np


class ResearchError(ValueError):
    """输入不对、数据不够：接口回 400，原因写给人看。"""


# 用到选股、信号、回测结果的地方都要让人看到这两句（CLAUDE.md「不下单、不荐股」）。
DISCLAIMER = "策略是纪律，不是预测。这里的结果都是按写明的规则在历史数据上机械算出来的，不是推荐，也不代表以后。"
CONCLUSION = ("这个项目自己的结论：35 种强化学习练法、38 个找规律的检验、三个自有策略的评估，"
              "没有一种稳定跑赢买入持有。")


def only_members(panel, x: np.ndarray) -> np.ndarray:
    """有名单的面板（「按当时的成分股」的池）：不在当天名单里的格子换成 NaN——排名、分组、选股只在当天的成分股里做。
    别的面板原样返回。按时间算的（滚动窗口、收益）不要过这个函数：进名单以前的行情也是当时看得到的。"""
    member = getattr(panel, "member", None)
    return x if member is None else np.where(member, x, np.nan)


def listed_count(panel) -> int | None:
    """有名单的面板：每天名单里大约几只（中位数）。别的面板返回 None——它们的"几只"就是面板里的列数。"""
    member = getattr(panel, "member", None)
    if member is None:
        return None
    per_day = member.sum(axis=1)
    per_day = per_day[per_day > 0]
    return int(np.median(per_day)) if len(per_day) else 0


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def digest(obj, length: int = 12) -> str:
    """一个规格的摘要：同样的内容得到同样的值（键排序后的 JSON 的 sha1）。"""
    text = json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:length]


def num(x, digits: int = 4):
    """能放进 JSON 的数：NaN、无穷、None 都给 None。"""
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v):
        return None
    return round(v, digits)


def pct(x, digits: int = 2):
    """小数换成百分数（0.123 → 12.3）。"""
    v = num(x, 12)
    return None if v is None else round(v * 100, digits)


def nums(values, digits: int = 4) -> list:
    return [num(v, digits) for v in np.asarray(values, dtype=float).tolist()]


def day_str(d) -> str:
    """np.datetime64 / date / 字符串 → 'YYYY-MM-DD'。"""
    if isinstance(d, str):
        return d[:10]
    if isinstance(d, (date, datetime)):
        return d.isoformat()[:10]
    return str(np.datetime64(d, "D"))


def parse_day(text, name: str = "日期") -> date:
    if isinstance(text, date):
        return text
    try:
        return date.fromisoformat(str(text).strip()[:10])
    except ValueError:
        raise ResearchError(f"{name}要写成 2020-01-31 这样的格式") from None


def jsonable(x):
    """把 numpy 的数和数组、NaN 换成 JSON 认得的东西（递归）。"""
    if isinstance(x, dict):
        return {str(k): jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [jsonable(v) for v in x]
    if isinstance(x, np.ndarray):
        return jsonable(x.tolist())
    if isinstance(x, (np.bool_, bool)):
        return bool(x)
    if isinstance(x, (np.integer,)):
        return int(x)
    if isinstance(x, (float, np.floating)):
        return num(x, 10)
    if isinstance(x, np.datetime64):
        return day_str(x)
    return x
