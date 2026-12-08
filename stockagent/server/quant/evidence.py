"""量化证据（Evidence）数据结构、校验与三套核心策略信号统计产出。

字段严格遵循《启动包 P0 规格》第三节，全产品（量化 / 价格行为 / 强化学习）共用。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable, Mapping, Sequence

import numpy as np
import pandas as pd

from ...markets import Symbol, default_rules, parse_symbol
from . import engine, metrics
from .strategies import STRATEGIES, compute_target, normalize_params, warmup_bars

JST = timezone(timedelta(hours=9))
_DEFAULT_MARKET_SYMBOLS = {
    "A": "600519",
    "CN": "600519",
    "HK": "00700.HK",
    "US": "AAPL",
}

CORE_STRATEGIES: tuple[str, ...] = ("chandelier", "vol_target", "trend_vote")
VALID_KINDS: frozenset[str] = frozenset({"signal_stat", "pattern_stat", "backtest_report"})
VALID_SYMBOL_SCOPES: frozenset[str] = frozenset({"single", "sector", "market"})

REQUIRED_EVIDENCE_FIELDS: tuple[str, ...] = (
    "evidence_id",
    "kind",
    "subject",
    "symbol_scope",
    "sample_size",
    "win_rate",
    "avg_return_pct",
    "annualized_pct",
    "max_drawdown_pct",
    "out_of_sample",
    "computed_at",
    "data_source",
)


class EvidenceValidationError(ValueError):
    """Evidence 结构校验失败。"""

    def __init__(self, errors: Sequence[str]):
        self.errors = list(errors)
        super().__init__("; ".join(self.errors))


@dataclass(frozen=True)
class EvidenceThreshold:
    """证据达标门槛（可调）。

    require_beat_baseline（终端版方案 5.6，默认开）：平均每笔收益不能低于对照（同一段里每天都进场、持有同样天数的平均收益）。
    开着的时候必须给出对照（context），没给就算不达标——宁可多一个"观察"，也不能因为漏传对照而放过。
    """

    min_sample_size: int = 30
    require_out_of_sample: bool = True
    require_beat_baseline: bool = True


DEFAULT_THRESHOLD = EvidenceThreshold()


def _is_number(val: object) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def _is_valid_iso_datetime(val: object) -> bool:
    if not isinstance(val, str) or not val.strip():
        return False
    s = val.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        datetime.fromisoformat(s)
    except ValueError:
        return False
    return "T" in s or " " in s


def _now_iso(now: datetime | None = None) -> str:
    dt = now or datetime.now(JST)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=JST)
    return dt.replace(microsecond=0).isoformat()


@dataclass(frozen=True)
class Evidence:
    """量化模块产出的标准化证据。"""

    evidence_id: str
    kind: str
    subject: str
    symbol_scope: str
    sample_size: int
    win_rate: float
    avg_return_pct: float
    annualized_pct: float
    max_drawdown_pct: float
    out_of_sample: bool
    computed_at: str
    data_source: str

    def to_dict(self) -> dict:
        return {
            "evidence_id": self.evidence_id,
            "kind": self.kind,
            "subject": self.subject,
            "symbol_scope": self.symbol_scope,
            "sample_size": self.sample_size,
            "win_rate": self.win_rate,
            "avg_return_pct": self.avg_return_pct,
            "annualized_pct": self.annualized_pct,
            "max_drawdown_pct": self.max_drawdown_pct,
            "out_of_sample": self.out_of_sample,
            "computed_at": self.computed_at,
            "data_source": self.data_source,
        }

    def _failures(self, threshold: EvidenceThreshold, context: Mapping[str, object] | None) -> list[str]:
        reasons: list[str] = []
        if self.sample_size < threshold.min_sample_size:
            reasons.append(f"sample_size={self.sample_size} < {threshold.min_sample_size}")
        if threshold.require_out_of_sample and not self.out_of_sample:
            reasons.append("out_of_sample=False（缺少样本外验证）")
        if threshold.require_beat_baseline:
            base = (context or {}).get("baseline_avg_return_pct")
            if not _is_number(base):
                reasons.append("缺少对照（每天都进场、持有同样天数的平均收益），无法确认不低于对照")
            elif self.avg_return_pct < float(base):  # type: ignore[arg-type]
                reasons.append(f"平均每笔 {self.avg_return_pct:.2f}% 低于对照 {float(base):.2f}%")  # type: ignore[arg-type]
        return reasons

    def meets_trade_threshold(self, threshold: EvidenceThreshold = DEFAULT_THRESHOLD,
                              context: Mapping[str, object] | None = None) -> bool:
        """是否满足支撑 trade 结论的达标门槛。context 是这条证据的对照（见 EvidenceThreshold）。"""
        return not self._failures(threshold, context)

    def max_supported_action(self, threshold: EvidenceThreshold = DEFAULT_THRESHOLD,
                             context: Mapping[str, object] | None = None) -> str:
        """返回该证据最高可支撑的动作级别：trade 或 observe。"""
        return "trade" if self.meets_trade_threshold(threshold, context) else "observe"

    def threshold_failure_reason(self, threshold: EvidenceThreshold = DEFAULT_THRESHOLD,
                                 context: Mapping[str, object] | None = None) -> str | None:
        reasons = self._failures(threshold, context)
        if not reasons:
            return None
        return f"{self.evidence_id} 未达标: " + "，".join(reasons)

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> "Evidence":
        return validate_evidence(data)


def validate_evidence(data: Mapping[str, object] | Evidence) -> Evidence:
    """严格校验 Evidence 字段类型、取值范围与必填项。"""
    if isinstance(data, Evidence):
        raw: Mapping[str, object] = data.to_dict()
    elif isinstance(data, Mapping):
        raw = data
    else:
        raise EvidenceValidationError(["Evidence 必须是字典或 Evidence 实例"])

    errors: list[str] = []
    for key in REQUIRED_EVIDENCE_FIELDS:
        if key not in raw or raw[key] is None:
            errors.append(f"缺少必填字段: {key}")
    if errors:
        raise EvidenceValidationError(errors)

    evidence_id = raw["evidence_id"]
    if not isinstance(evidence_id, str) or not evidence_id.strip():
        errors.append("evidence_id 必须为非空字符串")

    kind = raw["kind"]
    if not isinstance(kind, str) or kind not in VALID_KINDS:
        errors.append(f"kind 必须属于 {sorted(VALID_KINDS)}，收到 {kind!r}")

    subject = raw["subject"]
    if not isinstance(subject, str) or not subject.strip():
        errors.append("subject 必须为非空字符串")

    symbol_scope = raw["symbol_scope"]
    if not isinstance(symbol_scope, str) or symbol_scope not in VALID_SYMBOL_SCOPES:
        errors.append(f"symbol_scope 必须属于 {sorted(VALID_SYMBOL_SCOPES)}，收到 {symbol_scope!r}")

    sample_size = raw["sample_size"]
    if isinstance(sample_size, bool) or not isinstance(sample_size, int) or sample_size < 0:
        errors.append(f"sample_size 必须为非负整数，收到 {sample_size!r}")

    win_rate = raw["win_rate"]
    if not _is_number(win_rate) or not (0.0 <= float(win_rate) <= 1.0):
        errors.append(f"win_rate 必须在 [0.0, 1.0] 之间，收到 {win_rate!r}")

    avg_return_pct = raw["avg_return_pct"]
    if not _is_number(avg_return_pct):
        errors.append(f"avg_return_pct 必须为有限数字，收到 {avg_return_pct!r}")

    annualized_pct = raw["annualized_pct"]
    if not _is_number(annualized_pct):
        errors.append(f"annualized_pct 必须为有限数字，收到 {annualized_pct!r}")

    max_drawdown_pct = raw["max_drawdown_pct"]
    if not _is_number(max_drawdown_pct):
        errors.append(f"max_drawdown_pct 必须为有限数字，收到 {max_drawdown_pct!r}")

    out_of_sample = raw["out_of_sample"]
    if not isinstance(out_of_sample, bool):
        errors.append(f"out_of_sample 必须为布尔值，收到 {out_of_sample!r}")

    computed_at = raw["computed_at"]
    if not _is_valid_iso_datetime(computed_at):
        errors.append(f"computed_at 必须为 ISO-8601 时间字符串，收到 {computed_at!r}")

    data_source = raw["data_source"]
    if not isinstance(data_source, str) or not data_source.strip():
        errors.append("data_source 必须为非空字符串")

    if errors:
        raise EvidenceValidationError(errors)

    return Evidence(
        evidence_id=str(evidence_id).strip(),
        kind=str(kind),
        subject=str(subject).strip(),
        symbol_scope=str(symbol_scope),
        sample_size=int(sample_size),
        win_rate=round(float(win_rate), 4),
        avg_return_pct=round(float(avg_return_pct), 2),
        annualized_pct=round(float(annualized_pct), 2),
        max_drawdown_pct=round(float(max_drawdown_pct), 2),
        out_of_sample=bool(out_of_sample),
        computed_at=str(computed_at).strip(),
        data_source=str(data_source).strip(),
    )


def _summarize_trades(trades: Sequence[Mapping[str, object]]) -> tuple[int, float, float]:
    closed = [t for t in trades if not t.get("open")]
    if not closed:
        return 0, 0.0, 0.0
    wins = sum(1 for t in closed if float(t.get("pnl", 0.0)) > 0)
    returns = [float(t["return_pct"]) for t in closed if t.get("return_pct") is not None]
    win_rate = round(wins / len(closed), 4)
    avg_return_pct = round(float(np.mean(returns)), 2) if returns else 0.0
    return len(closed), win_rate, avg_return_pct


def evidence_from_backtest_result(
    result: Mapping[str, object],
    *,
    evidence_id: str,
    kind: str = "signal_stat",
    symbol_scope: str = "single",
    out_of_sample: bool = False,
    computed_at: str | None = None,
    data_source: str = "backtest:stockagent",
) -> Evidence:
    """将单次回测结果字典（runner.run_backtest 的返回）转换为标准 Evidence。"""
    strategy_info = result.get("strategy")
    if isinstance(strategy_info, Mapping) and strategy_info.get("name"):
        subject = str(strategy_info["name"])
    elif isinstance(strategy_info, str) and strategy_info.strip():
        subject = strategy_info.strip()
    else:
        subject = str(result.get("subject") or "unknown")

    trades = result.get("trades") or []
    metrics_dict = result.get("metrics") or {}
    sample_size, win_rate, avg_return_pct = _summarize_trades(trades)  # type: ignore[arg-type]

    ann = metrics_dict.get("annual_return_pct")  # type: ignore[union-attr]
    mdd = metrics_dict.get("max_drawdown_pct")  # type: ignore[union-attr]

    return validate_evidence({
        "evidence_id": evidence_id,
        "kind": kind,
        "subject": subject,
        "symbol_scope": symbol_scope,
        "sample_size": sample_size,
        "win_rate": win_rate,
        "avg_return_pct": avg_return_pct,
        "annualized_pct": 0.0 if ann is None else float(ann),
        "max_drawdown_pct": 0.0 if mdd is None else float(mdd),
        "out_of_sample": out_of_sample,
        "computed_at": computed_at or _now_iso(),
        "data_source": data_source,
    })


def _rules_for_market(market: str | Symbol):
    if isinstance(market, Symbol):
        return default_rules(market)
    key = str(market).upper()
    if key not in _DEFAULT_MARKET_SYMBOLS:
        raise ValueError(f"不支持的市场: {market!r}")
    return default_rules(parse_symbol(_DEFAULT_MARKET_SYMBOLS[key]))


def _ensure_engine_columns(df: pd.DataFrame) -> pd.DataFrame:
    needed = ("factor", "up_open", "dn_open", "up_close", "dn_close")
    if all(col in df.columns for col in needed):
        return df
    out = df.copy()
    if "factor" not in out.columns:
        out["factor"] = 1.0
    for col in ("up_open", "dn_open", "up_close", "dn_close"):
        if col not in out.columns:
            out[col] = False
    return out


def _run_frame_for_evidence(
    df: pd.DataFrame,
    strategy: str,
    params: dict,
    *,
    market: str | Symbol,
    out_of_sample: bool,
    oos_ratio: float,
    initial_capital: float,
    execution: str,
) -> tuple[list[dict], dict, int, int]:
    if len(df) < 30:
        raise ValueError(f"行情长度不足，至少需要 30 根 K 线，收到 {len(df)}")
    if not (0.0 < oos_ratio < 1.0):
        raise ValueError(f"oos_ratio 必须在 (0, 1) 之间，收到 {oos_ratio}")

    df_ready = _ensure_engine_columns(df)
    warm = warmup_bars(strategy, params)
    if out_of_sample:
        # 严格按时间顺序切分：仅在样本外尾部区间撮合统计，前段作为历史预热（无未来函数）
        split_idx = int(len(df_ready) * (1.0 - oos_ratio))
        i0 = max(min(warm, len(df_ready) - 20), split_idx)
        i0 = min(i0, len(df_ready) - 20)
    else:
        i0 = min(warm, len(df_ready) - 20)
    i1 = len(df_ready) - 1

    target = compute_target(strategy, params, df_ready, i0)
    cfg = engine.EngineConfig(
        rules=_rules_for_market(market),
        initial_capital=initial_capital,
        execution=execution,
    )
    res = engine.run(df_ready, target, cfg, i0, i1)
    m = metrics.compute(
        res.dates,
        res.equity,
        res.benchmark,
        res.position,
        res.trades,
        initial_capital,
        cfg.rules.periods_per_year,
    )
    return res.trades, m, i0, i1


def compute_signal_stat_evidence(
    strategy: str,
    frames: pd.DataFrame | Sequence[pd.DataFrame],
    *,
    market: str = "CN",
    params: dict | None = None,
    out_of_sample: bool = True,
    oos_ratio: float = 0.3,
    symbol_scope: str | None = None,
    evidence_id: str | None = None,
    computed_at: str | None = None,
    data_source: str = "backtest:stockagent",
    initial_capital: float = 100_000.0,
    execution: str = "next_open",
    details: dict | None = None,
) -> Evidence:
    """对单个策略在单只或多只历史 K 线上计算 signal_stat 类型的 Evidence。

    initial_capital 要够买一手：贵的股票（比如一手十几万的）用 10 万本金一笔都成交不了，调用方按
    `runner._nice_capital(最高价 × 每手股数 × 10)` 给。details 不是 None 时，填进每只的成交记录和撮合区间
    （`frames: [{trades, i0, i1}]`），算对照用。
    """
    if strategy not in STRATEGIES:
        raise ValueError(f"未知策略: {strategy!r}")

    frame_list = [frames] if isinstance(frames, pd.DataFrame) else list(frames)
    if not frame_list:
        raise ValueError("frames 不能为空")

    norm_params = normalize_params(strategy, params)
    all_trades: list[dict] = []
    ann_vals: list[float] = []
    mdd_vals: list[float] = []

    for df in frame_list:
        trades, m, i0, i1 = _run_frame_for_evidence(
            df,
            strategy,
            norm_params,
            market=market,
            out_of_sample=out_of_sample,
            oos_ratio=oos_ratio,
            initial_capital=initial_capital,
            execution=execution,
        )
        all_trades.extend(trades)
        if details is not None:
            details.setdefault("frames", []).append({"trades": trades, "i0": i0, "i1": i1})
        if m.get("annual_return_pct") is not None:
            ann_vals.append(float(m["annual_return_pct"]))
        if m.get("max_drawdown_pct") is not None:
            mdd_vals.append(float(m["max_drawdown_pct"]))

    sample_size, win_rate, avg_return_pct = _summarize_trades(all_trades)
    annualized_pct = round(float(np.mean(ann_vals)), 2) if ann_vals else 0.0
    max_drawdown_pct = round(float(np.mean(mdd_vals)), 2) if mdd_vals else 0.0

    scope = symbol_scope or ("single" if len(frame_list) == 1 else "market")
    ts = computed_at or _now_iso()
    date_tag = ts[:10].replace("-", "")
    ev_id = evidence_id or f"ev_{date_tag}_{strategy}"

    return validate_evidence({
        "evidence_id": ev_id,
        "kind": "signal_stat",
        "subject": strategy,
        "symbol_scope": scope,
        "sample_size": sample_size,
        "win_rate": win_rate,
        "avg_return_pct": avg_return_pct,
        "annualized_pct": annualized_pct,
        "max_drawdown_pct": max_drawdown_pct,
        "out_of_sample": out_of_sample,
        "computed_at": ts,
        "data_source": data_source,
    })


def build_core_strategy_evidences(
    frames: pd.DataFrame | Sequence[pd.DataFrame],
    *,
    strategies_list: Iterable[str] = CORE_STRATEGIES,
    market: str = "CN",
    out_of_sample: bool = True,
    oos_ratio: float = 0.3,
    symbol_scope: str | None = None,
    computed_at: str | None = None,
    data_source: str = "backtest:stockagent",
    id_prefix: str | None = None,
    initial_capital: float = 100_000.0,
    details: dict | None = None,
) -> dict[str, Evidence]:
    """批量产出三套核心策略（chandelier / vol_target / trend_vote）的信号统计 Evidence。

    details 不是 None 时按策略名填进各自的成交记录（见 compute_signal_stat_evidence）。
    """
    ts = computed_at or _now_iso()
    prefix = id_prefix or f"ev_{ts[:10].replace('-', '')}"
    out: dict[str, Evidence] = {}
    for idx, name in enumerate(strategies_list, start=1):
        out[name] = compute_signal_stat_evidence(
            name,
            frames,
            market=market,
            out_of_sample=out_of_sample,
            oos_ratio=oos_ratio,
            symbol_scope=symbol_scope,
            evidence_id=f"{prefix}_{idx:03d}",
            computed_at=ts,
            data_source=data_source,
            initial_capital=initial_capital,
            details=None if details is None else details.setdefault(name, {}),
        )
    return out
