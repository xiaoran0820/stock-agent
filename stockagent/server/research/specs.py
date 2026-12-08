"""各种研究对象的规格：接口收到的 JSON 在这里补默认值、检查范围，变成一份规整的 dict。

规整以后的规格能算摘要（`common.digest`）：同样的规格得到同样的摘要，留出期按它数"这个规格看了几次"，
折算夏普按它数"这个策略试过几组参数"（`strategy_key` 不含可扫描的参数，`combo_key` 含）。
"""

from __future__ import annotations

from .common import ResearchError, digest, parse_day
from .formula import placeholders

MAX_FORMULA = 600


def _text(v, name: str, limit: int) -> str:
    if not isinstance(v, str) or not v.strip():
        raise ResearchError(f"{name}不能为空")
    if len(v) > limit:
        raise ResearchError(f"{name}太长（上限 {limit} 字）")
    return v.strip()


def _int(v, name: str, lo: int, hi: int, default: int) -> int:
    if v is None or v == "":
        return default
    if isinstance(v, bool) or not isinstance(v, (int, float)) or int(v) != v:
        raise ResearchError(f"{name}要是整数")
    if not lo <= int(v) <= hi:
        raise ResearchError(f"{name}要在 {lo} 到 {hi} 之间")
    return int(v)


def _float(v, name: str, lo: float, hi: float, default: float) -> float:
    if v is None or v == "":
        return default
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ResearchError(f"{name}要是数")
    if not lo <= float(v) <= hi:
        raise ResearchError(f"{name}要在 {lo:g} 到 {hi:g} 之间")
    return float(v)


def _choice(v, name: str, options: tuple[str, ...], default: str) -> str:
    if v is None or v == "":
        return default
    if v not in options:
        raise ResearchError(f"{name}只能是 " + " / ".join(options))
    return v


def _day(v, name: str) -> str | None:
    if v is None or v == "":
        return None
    return parse_day(v, name).isoformat()


def _params(formula: str, params) -> dict:
    params = dict(params or {})
    names = placeholders(formula)
    extra = sorted(set(params) - set(names))
    if extra:
        raise ResearchError("公式里没有这些参数：" + "、".join(extra))
    out = {}
    for k in names:
        if k not in params:
            raise ResearchError(f"公式里的参数 {{{k}}} 没给值")
        v = params[k]
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ResearchError(f"参数 {k} 要是数")
        out[k] = int(v) if float(v).is_integer() else float(v)
    return out


def factor_spec(body: dict) -> dict:
    formula = _text(body.get("formula"), "公式", MAX_FORMULA)
    spec = {
        "kind": "factor",
        "pool": _text(body.get("pool"), "股票池", 60),
        "formula": formula,
        "params": _params(formula, body.get("params")),
        "horizon": _int(body.get("horizon"), "持有天数", 1, 60, 5),
        "groups": _int(body.get("groups"), "分层数", 2, 20, 5),
        "execution": _choice(body.get("execution"), "成交方式", ("next_open", "close"), "next_open"),
        "cost_bps": _float(body.get("cost_bps"), "成本（基点）", 0, 500, 5.0),
        "start": _day(body.get("start"), "开始日期"),
        "end": _day(body.get("end"), "结束日期"),
    }
    if spec["start"] and spec["end"] and spec["start"] >= spec["end"]:
        raise ResearchError("开始日期要早于结束日期")
    return spec


def spec_key(spec: dict) -> str:
    """整份规格的摘要（区间不算在内：同一个规格换个区间看，仍然是同一个东西）。"""
    return digest({k: v for k, v in spec.items() if k not in ("start", "end")})
