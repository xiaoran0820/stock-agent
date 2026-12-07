"""价格行为模块第一阶段输出：诊断结构（Diagnosis）与校验器。

字段严格遵循《启动包 P0 规格》第一节。本模块只做数据结构与 schema 校验，不接 LLM。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Mapping, Sequence

VALID_MARKETS: frozenset[str] = frozenset({"A", "CN", "HK", "US"})
VALID_TRENDS: frozenset[str] = frozenset({"up", "down", "range"})
VALID_CYCLE_POSITIONS: frozenset[str] = frozenset(
    {"impulse", "pullback", "consolidation", "reversal_watch"}
)
VALID_KEY_LEVEL_KINDS: frozenset[str] = frozenset({"prev_high", "prev_low", "round", "ma"})
VALID_VOLUME_STATES: frozenset[str] = frozenset({"expanding", "normal", "shrinking"})
VALID_VOLATILITY_STATES: frozenset[str] = frozenset({"expanding", "normal", "contracting"})
VALID_SIGNAL_QUALITIES: frozenset[str] = frozenset({"strong", "medium", "weak"})

REQUIRED_DIAGNOSIS_FIELDS: tuple[str, ...] = (
    "symbol",
    "market",
    "timeframe",
    "as_of",
    "trend",
    "cycle_position",
    "key_levels",
    "volume_state",
    "volatility_state",
    "last_bar_signal",
    "risk_events",
    "confidence",
)


class DiagnosisValidationError(ValueError):
    """Diagnosis 结构校验失败。"""

    def __init__(self, errors: Sequence[str]):
        self.errors = list(errors)
        super().__init__("; ".join(self.errors))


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


@dataclass(frozen=True)
class KeyLevel:
    price: float
    kind: str
    distance_pct: float

    def to_dict(self) -> dict:
        return {
            "price": self.price,
            "kind": self.kind,
            "distance_pct": self.distance_pct,
        }


@dataclass(frozen=True)
class LastBarSignal:
    quality: str
    pattern: str

    def to_dict(self) -> dict:
        return {
            "quality": self.quality,
            "pattern": self.pattern,
        }


@dataclass(frozen=True)
class Diagnosis:
    """价格行为第一阶段诊断输出。"""

    symbol: str
    market: str
    timeframe: str
    as_of: str
    trend: str
    cycle_position: str
    key_levels: tuple[KeyLevel, ...]
    volume_state: str
    volatility_state: str
    last_bar_signal: LastBarSignal
    risk_events: tuple[str, ...]
    confidence: float

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol,
            "market": self.market,
            "timeframe": self.timeframe,
            "as_of": self.as_of,
            "trend": self.trend,
            "cycle_position": self.cycle_position,
            "key_levels": [lv.to_dict() for lv in self.key_levels],
            "volume_state": self.volume_state,
            "volatility_state": self.volatility_state,
            "last_bar_signal": self.last_bar_signal.to_dict(),
            "risk_events": list(self.risk_events),
            "confidence": self.confidence,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> "Diagnosis":
        return validate_diagnosis(data)


def validate_diagnosis(data: Mapping[str, object] | Diagnosis) -> Diagnosis:
    """严格校验 Diagnosis 字段完整性、枚举值与数值范围。"""
    if isinstance(data, Diagnosis):
        raw: Mapping[str, object] = data.to_dict()
    elif isinstance(data, Mapping):
        raw = data
    else:
        raise DiagnosisValidationError(["Diagnosis 必须是字典或 Diagnosis 实例"])

    errors: list[str] = []
    for key in REQUIRED_DIAGNOSIS_FIELDS:
        if key not in raw or raw[key] is None:
            errors.append(f"缺少必填字段: {key}")
    if errors:
        raise DiagnosisValidationError(errors)

    symbol = raw["symbol"]
    if not isinstance(symbol, str) or not symbol.strip():
        errors.append("symbol 必须为非空字符串")

    market = raw["market"]
    if not isinstance(market, str) or market not in VALID_MARKETS:
        errors.append(f"market 必须属于 {sorted(VALID_MARKETS)}，收到 {market!r}")

    timeframe = raw["timeframe"]
    if not isinstance(timeframe, str) or not timeframe.strip():
        errors.append("timeframe 必须为非空字符串")

    as_of = raw["as_of"]
    if not _is_valid_iso_datetime(as_of):
        errors.append(f"as_of 必须为 ISO-8601 时间字符串，收到 {as_of!r}")

    trend = raw["trend"]
    if not isinstance(trend, str) or trend not in VALID_TRENDS:
        errors.append(f"trend 必须属于 {sorted(VALID_TRENDS)}，收到 {trend!r}")

    cycle_position = raw["cycle_position"]
    if not isinstance(cycle_position, str) or cycle_position not in VALID_CYCLE_POSITIONS:
        errors.append(
            f"cycle_position 必须属于 {sorted(VALID_CYCLE_POSITIONS)}，收到 {cycle_position!r}"
        )

    volume_state = raw["volume_state"]
    if not isinstance(volume_state, str) or volume_state not in VALID_VOLUME_STATES:
        errors.append(f"volume_state 必须属于 {sorted(VALID_VOLUME_STATES)}，收到 {volume_state!r}")

    volatility_state = raw["volatility_state"]
    if not isinstance(volatility_state, str) or volatility_state not in VALID_VOLATILITY_STATES:
        errors.append(
            f"volatility_state 必须属于 {sorted(VALID_VOLATILITY_STATES)}，收到 {volatility_state!r}"
        )

    parsed_levels: list[KeyLevel] = []
    key_levels = raw["key_levels"]
    if not isinstance(key_levels, list):
        errors.append("key_levels 必须为列表")
    else:
        for i, item in enumerate(key_levels):
            if isinstance(item, KeyLevel):
                item_map: Mapping[str, object] = item.to_dict()
            elif isinstance(item, Mapping):
                item_map = item
            else:
                errors.append(f"key_levels[{i}] 必须为对象")
                continue
            price = item_map.get("price")
            kind = item_map.get("kind")
            distance_pct = item_map.get("distance_pct")
            item_ok = True
            if not _is_number(price) or float(price) <= 0:
                errors.append(f"key_levels[{i}].price 必须为大于 0 的有限数字")
                item_ok = False
            if not isinstance(kind, str) or kind not in VALID_KEY_LEVEL_KINDS:
                errors.append(
                    f"key_levels[{i}].kind 必须属于 {sorted(VALID_KEY_LEVEL_KINDS)}，收到 {kind!r}"
                )
                item_ok = False
            if not _is_number(distance_pct):
                errors.append(f"key_levels[{i}].distance_pct 必须为有限数字")
                item_ok = False
            if item_ok:
                parsed_levels.append(
                    KeyLevel(
                        price=float(price),
                        kind=str(kind),
                        distance_pct=float(distance_pct),
                    )
                )

    parsed_signal: LastBarSignal | None = None
    last_bar_signal = raw["last_bar_signal"]
    if isinstance(last_bar_signal, LastBarSignal):
        sig_map: Mapping[str, object] = last_bar_signal.to_dict()
    elif isinstance(last_bar_signal, Mapping):
        sig_map = last_bar_signal
    else:
        sig_map = {}
        errors.append("last_bar_signal 必须为对象")

    if sig_map or isinstance(last_bar_signal, (Mapping, LastBarSignal)):
        quality = sig_map.get("quality")
        pattern = sig_map.get("pattern")
        sig_ok = True
        if not isinstance(quality, str) or quality not in VALID_SIGNAL_QUALITIES:
            errors.append(
                f"last_bar_signal.quality 必须属于 {sorted(VALID_SIGNAL_QUALITIES)}，收到 {quality!r}"
            )
            sig_ok = False
        if not isinstance(pattern, str) or not pattern.strip():
            errors.append("last_bar_signal.pattern 必须为非空字符串")
            sig_ok = False
        if sig_ok:
            parsed_signal = LastBarSignal(quality=str(quality), pattern=str(pattern).strip())

    parsed_events: list[str] = []
    risk_events = raw["risk_events"]
    if not isinstance(risk_events, list):
        errors.append("risk_events 必须为字符串列表")
    else:
        for i, ev in enumerate(risk_events):
            if not isinstance(ev, str):
                errors.append(f"risk_events[{i}] 必须为字符串")
            else:
                parsed_events.append(ev)

    confidence = raw["confidence"]
    if not _is_number(confidence) or not (0.0 <= float(confidence) <= 1.0):
        errors.append(f"confidence 必须在 [0.0, 1.0] 之间，收到 {confidence!r}")

    if errors or parsed_signal is None:
        raise DiagnosisValidationError(errors)

    return Diagnosis(
        symbol=str(symbol).strip(),
        market=str(market),
        timeframe=str(timeframe).strip(),
        as_of=str(as_of).strip(),
        trend=str(trend),
        cycle_position=str(cycle_position),
        key_levels=tuple(parsed_levels),
        volume_state=str(volume_state),
        volatility_state=str(volatility_state),
        last_bar_signal=parsed_signal,
        risk_events=tuple(parsed_events),
        confidence=float(confidence),
    )
