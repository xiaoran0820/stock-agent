"""各种研究对象的规格：接口收到的 JSON 在这里补默认值、检查范围，变成一份规整的 dict。

规整以后的规格能算摘要（`common.digest`）：同样的规格得到同样的摘要，留出期按它数"这个规格看了几次"，
折算夏普按它数"这个策略试过几组参数"（`strategy_key` 不含可扫描的参数，`combo_key` 含）。
"""

from __future__ import annotations

from . import pycode
from .allocation import MAX_ASSETS, METHODS, SHRINK
from .common import ResearchError, digest, parse_day
from .formula import placeholders
from .model import KINDS, MAX_FEATURES, WINDOWS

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


def _evaluation(body: dict) -> dict:
    """因子、模型共用的评估设置。"""
    out = {
        "horizon": _int(body.get("horizon"), "持有天数", 1, 60, 5),
        "groups": _int(body.get("groups"), "分层数", 2, 20, 5),
        "execution": _choice(body.get("execution"), "成交方式", ("next_open", "close"), "next_open"),
        "cost_bps": _float(body.get("cost_bps"), "成本（基点）", 0, 500, 5.0),
        "start": _day(body.get("start"), "开始日期"),
        "end": _day(body.get("end"), "结束日期"),
    }
    if out["start"] and out["end"] and out["start"] >= out["end"]:
        raise ResearchError("开始日期要早于结束日期")
    return out


def factor_spec(body: dict, entries: tuple[str, ...] = ("score",)) -> dict:
    """因子：公式，或者 Python 代码（pycode.py 的约定；code 和 formula 只能给一个）。"""
    pool = _text(body.get("pool"), "股票池", 60)
    if body.get("code") not in (None, ""):
        if body.get("formula"):
            raise ResearchError("公式和 Python 代码只能给一个")
        code = pycode.check_text(body.get("code"))
        spec = {"kind": "factor", "pool": pool, "formula": "", "code": code, "entry": pycode.entry_of(code, entries),
                "params": pycode.code_params(body.get("params"))}
    else:
        formula = _text(body.get("formula"), "公式", MAX_FORMULA)
        spec = {"kind": "factor", "pool": pool, "formula": formula, "params": _params(formula, body.get("params"))}
    spec.update(_evaluation(body))
    return spec


def model_spec(body: dict) -> dict:
    feats = body.get("features")
    if not isinstance(feats, list) or not feats:
        raise ResearchError("模型至少要有一个特征（因子公式）")
    if len(feats) > MAX_FEATURES:
        raise ResearchError(f"特征最多 {MAX_FEATURES} 个")
    if body.get("model") == "mlp":
        raise ResearchError("深度学习模板（多层感知机）只在 Colab 上跑：「在哪儿跑」选 Colab，导出笔记本到 Colab 上训练")
    feats = [_text(f, f"第 {i + 1} 个特征", MAX_FORMULA) for i, f in enumerate(feats)]
    if len(set(feats)) < len(feats):
        raise ResearchError("特征有重复的")
    spec = {
        "kind": "model", "pool": _text(body.get("pool"), "股票池", 60), "features": feats,
        "params": _params("\n".join(feats), body.get("params")),
        "model": _choice(body.get("model"), "模型", KINDS, "ridge"),
        "window": _choice(body.get("window"), "训练窗口", WINDOWS, "rolling"),
        "train_days": _int(body.get("train_days"), "训练用的天数", 60, 3000, 500),
        "retrain_every": _int(body.get("retrain_every"), "多少天重新训练一次", 1, 250, 20),
        "l2": _float(body.get("l2"), "正则强度", 0, 100, 0.01),
    }
    spec.update(_evaluation(body))
    return spec


def _symbols(v, limit: int) -> list[str]:
    if v is None or v == "":
        return []
    if not isinstance(v, list) or not all(isinstance(x, str) and x.strip() for x in v):
        raise ResearchError("股票要写成代码的列表")
    out = [x.strip().upper() for x in v]
    if len(out) > limit:
        raise ResearchError(f"最多 {limit} 只")
    if len(set(out)) < len(out):
        raise ResearchError("股票有重复的")
    return out


def allocation_spec(body: dict) -> dict:
    methods = body.get("methods") or list(METHODS)
    if not isinstance(methods, list) or any(m not in METHODS for m in methods):
        raise ResearchError("配置办法只能是 " + " / ".join(METHODS))
    spec = {
        "kind": "allocation", "pool": _text(body.get("pool"), "股票池", 60),
        "symbols": _symbols(body.get("symbols"), MAX_ASSETS),
        "methods": [m for m in METHODS if m in methods],
        "lookback": _int(body.get("lookback"), "回看天数", 20, 750, 120),
        "rebalance": _int(body.get("rebalance"), "多少天调整一次", 1, 250, 20),
        "max_weight": _float(body.get("max_weight"), "单只上限", 0.01, 1, 1.0),
        "risk_aversion": _float(body.get("risk_aversion"), "风险厌恶系数", 0.1, 100, 5.0),
        "shrink": _choice(body.get("shrink"), "协方差收缩", SHRINK, "ledoit_wolf"),
        "start": _day(body.get("start"), "开始日期"),
        "end": _day(body.get("end"), "结束日期"),
    }
    if spec["start"] and spec["end"] and spec["start"] >= spec["end"]:
        raise ResearchError("开始日期要早于结束日期")
    return spec


def signal_spec(body: dict, entries: tuple[str, ...] = ("score",)) -> dict:
    """因子或模型：看 kind（没写时有 features 就当模型）。entries：Python 代码能定义哪些函数（回测还能直接给目标仓位）。"""
    if not isinstance(body, dict):
        raise ResearchError("规格要是一个对象")
    kind = body.get("kind") or ("model" if "features" in body else "factor")
    if kind == "factor":
        return factor_spec(body, entries)
    if kind == "model":
        return model_spec(body)
    raise ResearchError("打分只能来自因子（factor）或模型（model）")


EXECUTIONS = ("next_open", "close")


def backtest_spec(body: dict) -> dict:
    """组合回测：打分（因子或模型）+ 挑几只、留几名、多久调一次、怎么分权重 + 撮合设置。"""
    pool = _text(body.get("pool"), "股票池", 60)
    sig = body.get("signal")
    if not isinstance(sig, dict):
        raise ResearchError("要给打分：因子公式（kind=factor）或模型（kind=model）")
    signal = signal_spec(dict(sig, pool=pool), tuple(pycode.ENTRIES))
    for k in ("groups", "cost_bps", "start", "end"):          # 只在单独评估打分时有用
        signal.pop(k, None)
    if signal["kind"] == "factor":
        signal.pop("horizon", None)
        signal.pop("execution", None)
    hold = _int(body.get("hold"), "持有只数", 1, 200, 20)
    spec = {
        "kind": "backtest", "pool": pool, "signal": signal, "hold": hold,
        "keep": _int(body.get("keep"), "留下的名次", hold, 1000, hold),
        "rebalance": _int(body.get("rebalance"), "多少天调仓一次", 1, 250, 20),
        "weighting": _choice(body.get("weighting"), "权重办法", tuple(METHODS), "equal"),
        "lookback": _int(body.get("lookback"), "回看天数", 20, 750, 120),
        "max_weight": _float(body.get("max_weight"), "单只上限", 0.01, 1, 1.0),
        "risk_aversion": _float(body.get("risk_aversion"), "风险厌恶系数", 0.1, 100, 5.0),
        "execution": _choice(body.get("execution"), "成交方式", EXECUTIONS, "next_open"),
        "capital": _float(body.get("capital"), "初始资金", 1e4, 1e10, 1e6),
        "slippage_bps": _float(body.get("slippage_bps"), "滑点（基点）", 0, 200, 5.0),
        "cost_multiple": _float(body.get("cost_multiple"), "成本倍数", 0, 10, 1.0),
        "min_trade": _float(body.get("min_trade"), "最小调整比例", 0, 0.05, 0.001),
        "start": _day(body.get("start"), "开始日期"),
        "end": _day(body.get("end"), "结束日期"),
    }
    if spec["start"] and spec["end"] and spec["start"] >= spec["end"]:
        raise ResearchError("开始日期要早于结束日期")
    return spec


def strategy_key(spec: dict) -> str:
    """策略本身（不含可调的数）：同一个 strategy_key 下换参数算"多试了一组"。Python 代码算策略本身（改了代码是另一个策略）。"""
    sig = spec["signal"]
    core = {"pool": spec["pool"], "weighting": spec["weighting"], "execution": spec["execution"],
            "signal": {k: sig.get(k) for k in ("kind", "formula", "features", "model", "window")}}
    if sig.get("code"):                      # 只在有代码时加：公式写的策略的摘要和以前一样
        core["signal"].update(code=sig["code"], entry=sig.get("entry"))
    return digest(core)


def is_code(sig: dict | None) -> bool:
    return bool(isinstance(sig, dict) and sig.get("code"))


def signal_text(sig: dict) -> str:
    """给人看的打分来源：公式原文、"Python 代码 score()"、"几个特征的模型"。"""
    if is_code(sig):
        return f"Python 代码 {sig.get('entry', 'score')}()（{pycode.ENTRIES.get(sig.get('entry'), '打分')}）"
    if sig.get("kind") == "model":
        return f"{len(sig.get('features') or [])} 个特征的模型"
    return str(sig.get("formula") or "")


def try_key(spec: dict) -> str:
    """"试过几组"里的一组：整份规格，含区间（照 Talyx：换一段区间看也是多试了一次）。"""
    return digest(spec)


def spec_key(spec: dict) -> str:
    """整份规格的摘要（区间不算在内：同一个规格换个区间看，仍然是同一个东西）。"""
    return digest({k: v for k, v in spec.items() if k not in ("start", "end")})
