"""价格行为模块第二阶段输出：决策结构（Decision）、硬规则校验与降级机制。

字段与硬规则严格遵循《启动包 P0 规格》第二节、第三节：
- action 为 trade 时 evidence_ids 不许为空，且引用的证据必须存在并达标（sample_size >= 30 且 out_of_sample == True）；
- 证据存在但不达标时自动降级为 observe；
- 任一必填字段缺失或证据引用无效时，校验失败、触发重试；连续失败降级为纯数据播报（data_broadcast）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable, Collection, Mapping, Sequence

from ..quant.evidence import (
    DEFAULT_THRESHOLD,
    Evidence,
    EvidenceThreshold,
    EvidenceValidationError,
    validate_evidence,
)

VALID_ACTIONS: frozenset[str] = frozenset({"trade", "observe", "skip"})
VALID_ORDER_TYPES: frozenset[str] = frozenset({"limit", "breakout", "market", "none"})
VALID_DIRECTIONS: frozenset[str] = frozenset({"long", "short", "none"})

REQUIRED_DECISION_FIELDS: tuple[str, ...] = (
    "action",
    "order_type",
    "direction",
    "entry",
    "stop_loss",
    "take_profit",
    "rr_ratio",
    "position_size_pct",
    "confidence",
    "evidence_ids",
    "diagnosis_ref",
    "notes",
)


class DecisionValidationError(ValueError):
    """Decision schema 或证据引用校验失败。"""

    def __init__(self, errors: Sequence[str]):
        self.errors = list(errors)
        super().__init__("; ".join(self.errors))


def _is_number(val: object) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


@dataclass(frozen=True)
class Decision:
    """价格行为第二阶段决策输出。"""

    action: str
    order_type: str
    direction: str
    entry: float
    stop_loss: float
    take_profit: float
    rr_ratio: float
    position_size_pct: float
    confidence: float
    evidence_ids: tuple[str, ...]
    diagnosis_ref: str
    notes: str

    def to_dict(self) -> dict:
        return {
            "action": self.action,
            "order_type": self.order_type,
            "direction": self.direction,
            "entry": self.entry,
            "stop_loss": self.stop_loss,
            "take_profit": self.take_profit,
            "rr_ratio": self.rr_ratio,
            "position_size_pct": self.position_size_pct,
            "confidence": self.confidence,
            "evidence_ids": list(self.evidence_ids),
            "diagnosis_ref": self.diagnosis_ref,
            "notes": self.notes,
        }


@dataclass(frozen=True)
class DecisionValidationResult:
    """决策校验结果（包含是否发生证据不达标降级）。"""

    decision: Decision
    downgraded: bool
    downgrade_reasons: tuple[str, ...]
    resolved_evidences: tuple[Evidence, ...]


@dataclass(frozen=True)
class RetryOutcome:
    """带重试与纯数据播报兜底的校验结果。"""

    mode: str  # "decision" | "data_broadcast"
    result: DecisionValidationResult | None
    attempts: int
    errors: tuple[str, ...]


def validate_decision(
    data: Mapping[str, object] | Decision,
    *,
    evidence_store: Mapping[str, Evidence | Mapping[str, object]] | None = None,
    diagnosis_refs: Collection[str] | None = None,
    threshold: EvidenceThreshold = DEFAULT_THRESHOLD,
    evidence_context: Mapping[str, Mapping[str, object]] | None = None,
) -> DecisionValidationResult:
    """校验 Decision 结构与证据引用，按硬规则处理 trade 降级。

    evidence_context：证据 id → 对照（`baseline_avg_return_pct` 等），门槛里"不低于对照"的开关要用（见 EvidenceThreshold）。
    """
    if isinstance(data, Decision):
        raw: Mapping[str, object] = data.to_dict()
    elif isinstance(data, Mapping):
        raw = data
    else:
        raise DecisionValidationError(["Decision 必须是字典或 Decision 实例"])

    errors: list[str] = []
    for key in REQUIRED_DECISION_FIELDS:
        if key not in raw or raw[key] is None:
            errors.append(f"缺少必填字段: {key}")
    if errors:
        raise DecisionValidationError(errors)

    action = raw["action"]
    if not isinstance(action, str) or action not in VALID_ACTIONS:
        errors.append(f"action 必须属于 {sorted(VALID_ACTIONS)}，收到 {action!r}")

    order_type = raw["order_type"]
    if not isinstance(order_type, str) or order_type not in VALID_ORDER_TYPES:
        errors.append(f"order_type 必须属于 {sorted(VALID_ORDER_TYPES)}，收到 {order_type!r}")

    direction = raw["direction"]
    if not isinstance(direction, str) or direction not in VALID_DIRECTIONS:
        errors.append(f"direction 必须属于 {sorted(VALID_DIRECTIONS)}，收到 {direction!r}")

    for num_field in ("entry", "stop_loss", "take_profit", "rr_ratio"):
        v = raw[num_field]
        if not _is_number(v) or float(v) < 0.0:
            errors.append(f"{num_field} 必须为非负有限数字，收到 {v!r}")

    pos_pct = raw["position_size_pct"]
    if not _is_number(pos_pct) or not (0.0 <= float(pos_pct) <= 100.0):
        errors.append(f"position_size_pct 必须在 [0.0, 100.0] 之间，收到 {pos_pct!r}")

    confidence = raw["confidence"]
    if not _is_number(confidence) or not (0.0 <= float(confidence) <= 1.0):
        errors.append(f"confidence 必须在 [0.0, 1.0] 之间，收到 {confidence!r}")

    evidence_ids_raw = raw["evidence_ids"]
    evidence_ids: list[str] = []
    if not isinstance(evidence_ids_raw, (list, tuple)):
        errors.append("evidence_ids 必须为字符串列表")
    else:
        for i, eid in enumerate(evidence_ids_raw):
            if not isinstance(eid, str) or not eid.strip():
                errors.append(f"evidence_ids[{i}] 必须为非空字符串")
            else:
                evidence_ids.append(eid.strip())

    diagnosis_ref = raw["diagnosis_ref"]
    if not isinstance(diagnosis_ref, str) or not diagnosis_ref.strip():
        errors.append("diagnosis_ref 必须为非空字符串")
    elif diagnosis_refs is not None and diagnosis_ref.strip() not in diagnosis_refs:
        errors.append(f"diagnosis_ref 引用不存在: {diagnosis_ref!r}")

    notes = raw["notes"]
    if not isinstance(notes, str):
        errors.append("notes 必须为字符串")

    # 业务字段一致性检查
    if action == "trade":
        if not evidence_ids:
            errors.append("硬规则：action 为 trade 时 evidence_ids 不许为空")
        if order_type == "none":
            errors.append("action 为 trade 时 order_type 不能为 none")
        if direction == "none":
            errors.append("action 为 trade 时 direction 不能为 none")

    if errors:
        raise DecisionValidationError(errors)

    # 校验并解析所有引用的证据
    resolved: list[Evidence] = []
    if evidence_ids:
        if evidence_store is None:
            raise DecisionValidationError(["提供了 evidence_ids 但未传入 evidence_store，无法校验引用"])
        ref_errors: list[str] = []
        for eid in evidence_ids:
            if eid not in evidence_store:
                ref_errors.append(f"证据引用无效（不存在）: {eid}")
                continue
            try:
                ev = validate_evidence(evidence_store[eid])
            except EvidenceValidationError as exc:
                ref_errors.append(f"证据 {eid} 结构无效: {exc}")
                continue
            if ev.evidence_id != eid:
                ref_errors.append(f"证据引用键 {eid} 与对象 evidence_id={ev.evidence_id} 不一致")
                continue
            resolved.append(ev)
        if ref_errors:
            raise DecisionValidationError(ref_errors)

    # 达标门槛检查：action 为 trade 且引用证据未全部达标 -> 自动降级为 observe
    downgrade_reasons: list[str] = []
    final_action = str(action)
    final_order_type = str(order_type)
    final_pos_pct = float(pos_pct)
    final_notes = str(notes)
    downgraded = False

    if final_action == "trade":
        for ev in resolved:
            reason = ev.threshold_failure_reason(threshold, (evidence_context or {}).get(ev.evidence_id))
            if reason is not None:
                downgrade_reasons.append(reason)
        if downgrade_reasons:
            downgraded = True
            final_action = "observe"
            final_order_type = "none"
            final_pos_pct = 0.0
            suffix = "；".join(downgrade_reasons)
            prefix = f"{final_notes} | " if final_notes else ""
            final_notes = f"{prefix}[自动降级为 observe] {suffix}"

    decision = Decision(
        action=final_action,
        order_type=final_order_type,
        direction=str(direction),
        entry=float(raw["entry"]),
        stop_loss=float(raw["stop_loss"]),
        take_profit=float(raw["take_profit"]),
        rr_ratio=float(raw["rr_ratio"]),
        position_size_pct=final_pos_pct,
        confidence=float(confidence),
        evidence_ids=tuple(evidence_ids),
        diagnosis_ref=str(diagnosis_ref).strip(),
        notes=final_notes,
    )
    return DecisionValidationResult(
        decision=decision,
        downgraded=downgraded,
        downgrade_reasons=tuple(downgrade_reasons),
        resolved_evidences=tuple(resolved),
    )


def validate_decision_with_retry(
    producer: Callable[[int, tuple[str, ...]], Mapping[str, object] | Decision],
    *,
    evidence_store: Mapping[str, Evidence | Mapping[str, object]] | None = None,
    diagnosis_refs: Collection[str] | None = None,
    threshold: EvidenceThreshold = DEFAULT_THRESHOLD,
    max_retries: int = 2,
    evidence_context: Mapping[str, Mapping[str, object]] | None = None,
) -> RetryOutcome:
    """校验失败自动重试；连续失败降级为纯数据播报（data_broadcast）。"""
    if max_retries < 0:
        raise ValueError("max_retries 不能为负数")
    last_errors: tuple[str, ...] = ()
    total_attempts = max_retries + 1
    for attempt in range(1, total_attempts + 1):
        candidate = producer(attempt, last_errors)
        try:
            res = validate_decision(
                candidate,
                evidence_store=evidence_store,
                diagnosis_refs=diagnosis_refs,
                threshold=threshold,
                evidence_context=evidence_context,
            )
            return RetryOutcome(
                mode="decision",
                result=res,
                attempts=attempt,
                errors=(),
            )
        except DecisionValidationError as exc:
            last_errors = tuple(exc.errors)
    return RetryOutcome(
        mode="data_broadcast",
        result=None,
        attempts=total_attempts,
        errors=last_errors,
    )
