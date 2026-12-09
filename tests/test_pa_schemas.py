"""测试 PA 模块的数据结构校验器、证据引用硬规则、自动降级与自研决策树 v0（不接 LLM）。"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pytest

from stockagent.server.pa import (
    ALL_NODES,
    DECISION_NODES,
    DIAGNOSIS_NODES,
    DecisionTreeError,
    DecisionValidationError,
    DiagnosisValidationError,
    evaluate_decision_tree,
    validate_decision,
    validate_decision_with_retry,
    validate_diagnosis,
)
from stockagent.server.pa.decision import REQUIRED_DECISION_FIELDS
from stockagent.server.pa.diagnosis import REQUIRED_DIAGNOSIS_FIELDS
from stockagent.server.quant.evidence import (
    Evidence,
    EvidenceThreshold,
    build_core_strategy_evidences,
    validate_evidence,
)


def _sample_diagnosis_dict(**overrides) -> dict:
    base = {
        "symbol": "600519",
        "market": "A",
        "timeframe": "1d",
        "as_of": "2026-12-07T15:00:00+09:00",
        "trend": "up",
        "cycle_position": "pullback",
        "key_levels": [
            {"price": 1500.0, "kind": "round", "distance_pct": -0.8},
            {"price": 1485.0, "kind": "ma", "distance_pct": -1.8},
        ],
        "volume_state": "expanding",
        "volatility_state": "normal",
        "last_bar_signal": {"quality": "strong", "pattern": "pullback_bull_close"},
        "risk_events": [],
        "confidence": 0.72,
    }
    base.update(overrides)
    return base


def _sample_decision_dict(**overrides) -> dict:
    base = {
        "action": "trade",
        "order_type": "limit",
        "direction": "long",
        "entry": 1502.0,
        "stop_loss": 1472.0,
        "take_profit": 1570.0,
        "rr_ratio": 2.27,
        "position_size_pct": 10.0,
        "confidence": 0.70,
        "evidence_ids": ["ev_20261207_001"],
        "diagnosis_ref": "diag_20261207_001",
        "notes": "回踩整数关口未破，按限价计划。",
    }
    base.update(overrides)
    return base


def _make_evidence(
    evidence_id: str = "ev_20261207_001",
    *,
    subject: str = "chandelier",
    sample_size: int = 36,
    out_of_sample: bool = True,
) -> Evidence:
    return validate_evidence({
        "evidence_id": evidence_id,
        "kind": "signal_stat",
        "subject": subject,
        "symbol_scope": "market",
        "sample_size": sample_size,
        "win_rate": 0.44,
        "avg_return_pct": 2.4,
        "annualized_pct": 7.8,
        "max_drawdown_pct": -15.3,
        "out_of_sample": out_of_sample,
        "computed_at": "2026-12-07T15:00:00+09:00",
        "data_source": "backtest:local",
    })


def _synthetic_frames() -> list[pd.DataFrame]:
    frames = []
    for seed in (1, 2, 3, 4, 5, 6):
        rng = np.random.default_rng(seed)
        n = 1100
        t = np.arange(n, dtype=float)
        wave = 0.28 * np.sin(2 * np.pi * t / 120.0 + seed)
        close = np.maximum(30.0 * np.exp(wave + 0.00015 * t + rng.normal(0, 0.012, n).cumsum() * 0.25), 2.0)
        open_ = close * (1 + rng.normal(0, 0.004, n))
        high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.01, n)))
        low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.01, n)))
        volume = rng.integers(300_000, 2_000_000, n).astype(float)
        frames.append(pd.DataFrame({
            "date": pd.bdate_range(date(2020, 1, 2), periods=n),
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
        }))
    return frames


# ------------------------------------------------------------ Diagnosis 校验 ----


def test_diagnosis_schema_valid_roundtrip():
    raw = _sample_diagnosis_dict()
    diag = validate_diagnosis(raw)
    assert tuple(diag.to_dict().keys()) == REQUIRED_DIAGNOSIS_FIELDS
    assert diag.symbol == "600519"
    assert diag.trend == "up"
    assert len(diag.key_levels) == 2
    assert diag.last_bar_signal.quality == "strong"


def test_diagnosis_schema_rejects_missing_and_invalid():
    with pytest.raises(DiagnosisValidationError):
        validate_diagnosis({"symbol": "600519"})

    bad = _sample_diagnosis_dict(
        trend="sideways",
        volume_state="huge",
        confidence=1.2,
        key_levels=[{"price": -10, "kind": "unknown", "distance_pct": 0.5}],
        last_bar_signal={"quality": "super", "pattern": ""},
    )
    with pytest.raises(DiagnosisValidationError) as exc_info:
        validate_diagnosis(bad)
    assert len(exc_info.value.errors) >= 5


# ------------------------------------------------------------ Decision 校验 ----


def test_decision_valid_trade_with_qualified_evidence():
    ev = _make_evidence("ev_20261207_001", sample_size=42, out_of_sample=True)
    res = validate_decision(
        _sample_decision_dict(),
        evidence_store={ev.evidence_id: ev},
        diagnosis_refs={"diag_20261207_001"},
        evidence_context={ev.evidence_id: {"baseline_avg_return_pct": 0.8}},     # 平均 2.4% 不低于对照 0.8%
    )
    assert res.downgraded is False
    assert res.downgrade_reasons == ()
    assert res.decision.action == "trade"
    assert tuple(res.decision.to_dict().keys()) == REQUIRED_DECISION_FIELDS


def test_decision_downgrades_when_evidence_below_baseline_or_without_one():
    """终端版方案 5.6：门槛里新加的"不低于对照"开关默认开着；没给对照也算不达标。关掉开关就是 P0 的门槛。"""
    ev = _make_evidence("ev_20261207_001", sample_size=42, out_of_sample=True)
    store = {ev.evidence_id: ev}
    below = validate_decision(_sample_decision_dict(), evidence_store=store,
                              evidence_context={ev.evidence_id: {"baseline_avg_return_pct": 3.1}})
    assert below.downgraded and below.decision.action == "observe"
    assert any("低于对照" in r for r in below.downgrade_reasons)
    missing = validate_decision(_sample_decision_dict(), evidence_store=store)
    assert missing.downgraded and any("缺少对照" in r for r in missing.downgrade_reasons)
    p0 = validate_decision(_sample_decision_dict(), evidence_store=store,
                           threshold=EvidenceThreshold(require_beat_baseline=False))
    assert not p0.downgraded and p0.decision.action == "trade"


def test_decision_trade_requires_nonempty_and_existing_evidence():
    ev = _make_evidence("ev_20261207_001")
    # evidence_ids 为空 -> 硬规则校验失败
    with pytest.raises(DecisionValidationError, match="evidence_ids 不许为空"):
        validate_decision(_sample_decision_dict(evidence_ids=[]), evidence_store={ev.evidence_id: ev})

    # evidence_id 不存在 -> 引用无效校验失败
    with pytest.raises(DecisionValidationError, match="证据引用无效"):
        validate_decision(
            _sample_decision_dict(evidence_ids=["ev_missing_999"]),
            evidence_store={ev.evidence_id: ev},
        )

    # diagnosis_ref 不存在 -> 校验失败
    with pytest.raises(DecisionValidationError, match="diagnosis_ref"):
        validate_decision(
            _sample_decision_dict(diagnosis_ref="diag_missing"),
            evidence_store={ev.evidence_id: ev},
            diagnosis_refs={"diag_20261207_001"},
        )


def test_decision_trade_auto_downgrades_when_evidence_below_threshold():
    # 案例 1：样本数不足 30
    ev_small = _make_evidence("ev_small", sample_size=18, out_of_sample=True)
    res_small = validate_decision(
        _sample_decision_dict(evidence_ids=["ev_small"]),
        evidence_store={"ev_small": ev_small},
    )
    assert res_small.downgraded is True
    assert res_small.decision.action == "observe"
    assert res_small.decision.order_type == "none"
    assert res_small.decision.position_size_pct == 0.0
    assert "自动降成观察" in res_small.decision.notes and "observe" not in res_small.decision.notes

    # 案例 2：样本数达标但缺少样本外验证
    ev_in_sample = _make_evidence("ev_insample", sample_size=50, out_of_sample=False)
    res_in = validate_decision(
        _sample_decision_dict(evidence_ids=["ev_insample"]),
        evidence_store={"ev_insample": ev_in_sample},
    )
    assert res_in.downgraded is True
    assert res_in.decision.action == "observe"
    assert any("样本外" in r for r in res_in.downgrade_reasons)


def test_decision_integrated_with_real_backtest_evidences():
    """用现有三套策略真实回测产出的 Evidence 驱动 Decision 校验器。"""
    frames = _synthetic_frames()
    evidences = build_core_strategy_evidences(
        frames,
        out_of_sample=True,
        oos_ratio=0.4,
        computed_at="2026-12-07T15:00:00+09:00",
        data_source="backtest:synthetic_6",
    )
    store = {ev.evidence_id: ev for ev in evidences.values()}

    for ev in evidences.values():
        res = validate_decision(
            _sample_decision_dict(evidence_ids=[ev.evidence_id]),
            evidence_store=store,
            diagnosis_refs={"diag_20261207_001"},
        )
        if ev.meets_trade_threshold():
            assert res.downgraded is False
            assert res.decision.action == "trade"
        else:
            assert res.downgraded is True
            assert res.decision.action == "observe"


def test_validate_decision_with_retry_and_data_broadcast_fallback():
    ev = _make_evidence("ev_20261207_001", sample_size=40, out_of_sample=True)
    store = {ev.evidence_id: ev}

    # 第一次缺字段，第二次修复 -> 成功
    def flaky_producer(attempt: int, last_errors: tuple[str, ...]) -> dict:
        if attempt == 1:
            return {"action": "trade"}
        assert last_errors
        return _sample_decision_dict()

    ok = validate_decision_with_retry(flaky_producer, evidence_store=store, max_retries=2,
                                      evidence_context={ev.evidence_id: {"baseline_avg_return_pct": 0.0}})
    assert ok.mode == "decision"
    assert ok.attempts == 2
    assert ok.result is not None
    assert ok.result.decision.action == "trade"

    # 连续失败 -> 降级为纯数据播报
    bad = validate_decision_with_retry(
        lambda attempt, errs: {"action": "trade", "evidence_ids": []},
        evidence_store=store,
        max_retries=2,
    )
    assert bad.mode == "data_broadcast"
    assert bad.result is None
    assert bad.attempts == 3
    assert len(bad.errors) > 0


# ------------------------------------------------------------ 自研决策树 v0 ----


def _full_diagnosis_answers(**overrides) -> dict:
    base = {
        "q1_trend_structure": "up",
        "q2_range_position": "middle",
        "q3_last_bar_strength": True,
        "q4_volume_state": "expanding",
        "q5_near_key_level": True,
        "q6_volatility_state": "normal",
    }
    base.update(overrides)
    return base


def test_decision_tree_v0_structure_and_gates():
    assert len(DIAGNOSIS_NODES) == 6
    assert len(DECISION_NODES) == 5
    assert len(ALL_NODES) == 11

    # 诊断段未答完禁止进入决策段
    incomplete = _full_diagnosis_answers()
    incomplete.pop("q6_volatility_state")
    with pytest.raises(DecisionTreeError, match="诊断段未答完"):
        evaluate_decision_tree(
            incomplete,
            proposed_direction="long",
            rr_ratio=2.5,
            evidence_qualified=True,
            within_risk_budget=True,
            entry_setup="pullback_hold",
        )

    # 闸门一不过：逆势 -> observe 并立即停止
    t1 = evaluate_decision_tree(
        _full_diagnosis_answers(q1_trend_structure="down"),
        proposed_direction="long",
        rr_ratio=2.5,
        evidence_qualified=True,
        within_risk_budget=True,
        entry_setup="pullback_hold",
    )
    assert t1.stopped_at == "g1_trend_alignment"
    assert t1.final_action == "observe"
    assert len(t1.nodes) == 7

    # 闸门二不过：盈亏比 < 2 -> observe
    t2 = evaluate_decision_tree(
        _full_diagnosis_answers(),
        proposed_direction="long",
        rr_ratio=1.5,
        evidence_qualified=True,
        within_risk_budget=True,
        entry_setup="pullback_hold",
    )
    assert t2.stopped_at == "g2_rr_ratio"
    assert t2.final_action == "observe"
    assert len(t2.nodes) == 8

    # 闸门三不过：证据未达标 -> observe
    t3 = evaluate_decision_tree(
        _full_diagnosis_answers(),
        proposed_direction="long",
        rr_ratio=2.2,
        evidence_qualified=False,
        within_risk_budget=True,
        entry_setup="pullback_hold",
    )
    assert t3.stopped_at == "g3_evidence_threshold"
    assert t3.final_action == "observe"
    assert len(t3.nodes) == 9

    # 闸门四不过：超额且未缩放 -> skip
    t4 = evaluate_decision_tree(
        _full_diagnosis_answers(),
        proposed_direction="long",
        rr_ratio=2.2,
        evidence_qualified=True,
        within_risk_budget=False,
        scaled_to_budget=False,
        entry_setup="pullback_hold",
    )
    assert t4.stopped_at == "g4_risk_budget"
    assert t4.final_action == "skip"
    assert len(t4.nodes) == 10

    # 全部通过 -> 按入场方式选单
    t5 = evaluate_decision_tree(
        _full_diagnosis_answers(),
        proposed_direction="long",
        rr_ratio=2.4,
        evidence_qualified=True,
        within_risk_budget=True,
        entry_setup="volume_breakout",
    )
    assert t5.stopped_at is None
    assert t5.final_action == "trade"
    assert t5.final_order_type == "breakout"
    assert len(t5.nodes) == 11
    d = t5.to_dict()
    assert len(d["nodes"]) == 11
