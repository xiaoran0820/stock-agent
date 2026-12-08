"""测试服务端目录骨架、quant 迁移兼容性、以及三套核心策略的 Evidence 产出与校验。"""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from stockagent.backtest import engine as bt_engine
from stockagent.backtest import metrics as bt_metrics
from stockagent.backtest import runner as bt_runner
from stockagent.backtest import signals as bt_signals
from stockagent.backtest import strategies as bt_strategies
from stockagent.data.service import History
from stockagent.markets import parse_symbol
from stockagent.server import agent_api, features, market, pa, quant, records, rl
from stockagent.server.quant.evidence import (
    CORE_STRATEGIES,
    DEFAULT_THRESHOLD,
    REQUIRED_EVIDENCE_FIELDS,
    EvidenceThreshold,
    EvidenceValidationError,
    build_core_strategy_evidences,
    compute_signal_stat_evidence,
    evidence_from_backtest_result,
    validate_evidence,
)


def _oscillating_frame(seed: int, n: int = 1200, start: date = date(2020, 1, 2)) -> pd.DataFrame:
    """生成带多轮趋势与回撤的合成日线，保证三套核心策略都能触发多次开平仓。"""
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range(start, periods=n)
    t = np.arange(n, dtype=float)
    # 周期性趋势波 + 噪声，便于产生多个完整交易样本
    wave = 0.25 * np.sin(2 * np.pi * t / 140.0 + seed) + 0.12 * np.sin(2 * np.pi * t / 55.0)
    drift = 0.0002 * t + rng.normal(0, 0.015, size=n).cumsum()
    close = 50.0 * np.exp(wave + 0.3 * drift)
    close = np.maximum(close, 2.0)
    open_ = close * (1 + rng.normal(0, 0.005, size=n))
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.012, size=n)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.012, size=n)))
    volume = rng.integers(500_000, 3_000_000, size=n).astype(float)
    return pd.DataFrame({
        "date": dates,
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "raw_close": close,
        "volume": volume,
        "factor": 1.0,
        "up_open": False,
        "dn_open": False,
        "up_close": False,
        "dn_close": False,
    })


def test_server_skeleton_and_quant_single_source_of_truth():
    for pkg in (market, features, quant, pa, rl, agent_api, records):
        assert pkg.__name__.startswith("stockagent.server.")
    # 逻辑只写服务端一份：backtest 兼容入口与 server.quant 指向同一模块对象
    assert bt_strategies is quant.strategies
    assert bt_signals is quant.signals
    assert bt_runner is quant.runner
    assert bt_engine is quant.engine
    assert bt_metrics is quant.metrics


def test_build_core_strategy_evidences_covers_three_strategies():
    frames = [_oscillating_frame(seed=s, n=1200) for s in (11, 22, 33, 44)]
    evidences = build_core_strategy_evidences(
        frames,
        market="CN",
        out_of_sample=True,
        oos_ratio=0.4,
        computed_at="2026-12-07T15:00:00+09:00",
        data_source="backtest:synthetic_basket",
    )
    assert tuple(evidences.keys()) == CORE_STRATEGIES

    for idx, name in enumerate(CORE_STRATEGIES, start=1):
        ev = evidences[name]
        payload = ev.to_dict()
        assert tuple(payload.keys()) == REQUIRED_EVIDENCE_FIELDS
        assert ev.evidence_id == f"ev_20261207_{idx:03d}"
        assert ev.kind == "signal_stat"
        assert ev.subject == name
        assert ev.symbol_scope == "market"
        assert ev.out_of_sample is True
        assert ev.sample_size >= 0
        assert 0.0 <= ev.win_rate <= 1.0
        assert ev.computed_at == "2026-12-07T15:00:00+09:00"
        assert ev.data_source == "backtest:synthetic_basket"
        # 重新校验可幂等通过
        assert validate_evidence(payload) == ev


def test_evidence_threshold_rules():
    base = {
        "evidence_id": "ev_20261207_001",
        "kind": "signal_stat",
        "subject": "chandelier",
        "symbol_scope": "market",
        "sample_size": 30,
        "win_rate": 0.45,
        "avg_return_pct": 2.1,
        "annualized_pct": 8.5,
        "max_drawdown_pct": -14.2,
        "out_of_sample": True,
        "computed_at": "2026-12-07T15:00:00+09:00",
        "data_source": "backtest:tencent",
    }
    ev_pass = validate_evidence(base)
    ctx = {"baseline_avg_return_pct": 1.0, "buy_hold_pct": 12.0, "holding_days": 9}
    assert ev_pass.meets_trade_threshold(DEFAULT_THRESHOLD, ctx) is True
    assert ev_pass.max_supported_action(DEFAULT_THRESHOLD, ctx) == "trade"
    # 不低于对照的开关默认开：没给对照、低于对照都不达标
    assert ev_pass.meets_trade_threshold(DEFAULT_THRESHOLD) is False
    assert "缺少对照" in ev_pass.threshold_failure_reason(DEFAULT_THRESHOLD)
    assert "低于对照" in ev_pass.threshold_failure_reason(DEFAULT_THRESHOLD, {"baseline_avg_return_pct": 2.5})
    p0 = EvidenceThreshold(require_beat_baseline=False)
    assert ev_pass.meets_trade_threshold(p0) is True

    ev_no_oos = validate_evidence({**base, "out_of_sample": False})
    assert ev_no_oos.meets_trade_threshold(DEFAULT_THRESHOLD, ctx) is False
    assert ev_no_oos.max_supported_action(DEFAULT_THRESHOLD) == "observe"

    ev_small = validate_evidence({**base, "sample_size": 29})
    assert ev_small.meets_trade_threshold(DEFAULT_THRESHOLD, ctx) is False
    assert ev_small.max_supported_action(DEFAULT_THRESHOLD) == "observe"

    # 可调门槛
    relaxed = EvidenceThreshold(min_sample_size=20, require_out_of_sample=False, require_beat_baseline=False)
    assert ev_no_oos.meets_trade_threshold(relaxed) is True


def test_validate_evidence_rejects_missing_or_invalid_fields():
    with pytest.raises(EvidenceValidationError):
        validate_evidence({"evidence_id": "ev_1"})

    bad = {
        "evidence_id": "ev_20261207_001",
        "kind": "invalid_kind",
        "subject": "chandelier",
        "symbol_scope": "single",
        "sample_size": -1,
        "win_rate": 1.5,
        "avg_return_pct": float("nan"),
        "annualized_pct": 5.0,
        "max_drawdown_pct": -10.0,
        "out_of_sample": "yes",
        "computed_at": "not-a-timestamp",
        "data_source": "",
    }
    with pytest.raises(EvidenceValidationError) as exc_info:
        validate_evidence(bad)
    assert len(exc_info.value.errors) >= 6


def test_evidence_from_existing_backtest_runner(monkeypatch):
    df = _oscillating_frame(seed=7, n=900, start=date(2021, 1, 4))
    sym = parse_symbol("600519")
    hist = History(sym, df, "total_return", "", [])
    monkeypatch.setattr(quant.runner.ds, "resolve", lambda s: sym)
    monkeypatch.setattr(quant.runner.ds, "get_history", lambda *a, **k: hist)
    monkeypatch.setattr(quant.runner.ds, "get_quote", lambda s: {"name": "贵州茅台", "lot_size": 100})

    spec = quant.runner.BacktestSpec(
        symbol="600519",
        strategy="chandelier",
        start=date(2022, 6, 1),
        end=date(2024, 6, 1),
    )
    bt_result = quant.runner.run_backtest(spec)
    ev = evidence_from_backtest_result(
        bt_result,
        evidence_id="ev_20261207_101",
        kind="backtest_report",
        symbol_scope="single",
        out_of_sample=False,
        computed_at="2026-12-07T15:00:00+09:00",
        data_source="backtest:local_runner",
    )
    assert ev.subject == "chandelier"
    assert ev.kind == "backtest_report"
    assert ev.sample_size == bt_result["metrics"]["closed_trades"]
    assert ev.out_of_sample is False


def test_compute_signal_stat_evidence_in_sample_vs_oos():
    df = _oscillating_frame(seed=99, n=1000)
    ev_in = compute_signal_stat_evidence(
        "trend_vote",
        df,
        out_of_sample=False,
        computed_at="2026-12-07T15:00:00+09:00",
    )
    ev_oos = compute_signal_stat_evidence(
        "trend_vote",
        df,
        out_of_sample=True,
        oos_ratio=0.3,
        computed_at="2026-12-07T15:00:00+09:00",
    )
    assert ev_in.out_of_sample is False
    assert ev_oos.out_of_sample is True
    assert ev_in.symbol_scope == "single"
    assert ev_oos.symbol_scope == "single"
