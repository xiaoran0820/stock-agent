"""研究模块的资产配置：五种分法、Ledoit–Wolf 收缩、上限、投影都有手算的例子；历史模拟的漂移和换手手算核对。不联网。"""

from __future__ import annotations

import math
from datetime import date

import numpy as np
import pytest

from stockagent.server.research import allocation as al
from stockagent.server.research import specs
from stockagent.server.research.common import ResearchError
from stockagent.server.research.synthetic import synthetic_panel
from stockagent.server.research.warehouse import Panel

from .test_research_factor import tiny_panel


# ---------------------------------------------------------------- 协方差 ----

def test_ledoit_wolf_by_hand():
    # 四天、两只，均值已经是 0。S = diag(2, 0.5)，m = 1.25，d² = ‖diag(0.75, −0.75)‖² = 0.5625；
    # Σ‖xₖ‖⁴ = 16+16+1+1 = 34，n‖S‖²_F = 4 × 4.25 = 17，b̄² = (34 − 17) / 2 / 16 = 0.53125；
    # 收缩比例 = 0.53125 / 0.5625 = 17/18，结果 = 17/18 × 1.25 I + 1/18 × S = diag(31/24, 29/24)。
    x = np.array([[2.0, 0], [-2, 0], [0, 1], [0, -1]])
    cov, rho = al.ledoit_wolf(x)
    assert rho == pytest.approx(17 / 18)
    np.testing.assert_allclose(cov, np.diag([31 / 24, 29 / 24]), atol=1e-12)
    np.testing.assert_allclose(al.sample_cov(x), np.diag([2.0, 0.5]))


def test_ledoit_wolf_makes_a_singular_sample_usable():
    x = np.random.default_rng(1).normal(0, 0.02, (30, 60))         # 30 天、60 只：样本协方差是奇异的
    assert np.linalg.matrix_rank(al.sample_cov(x)) < 60
    cov, rho = al.ledoit_wolf(x)
    assert 0 < rho < 1 and np.linalg.eigvalsh(cov)[0] > 0


# ---------------------------------------------------------------- 权重 ----

def test_cap_and_projection_by_hand():
    np.testing.assert_allclose(al.cap_weights(np.array([0.7, 0.2, 0.1]), 0.5), [0.5, 1 / 3, 1 / 6])
    np.testing.assert_allclose(al.project_capped_simplex(np.array([0.5, 0.3, 0.2]), 1.0), [0.5, 0.3, 0.2])
    # τ = −0.25：clip(1.25, 0, 0.5) + 0.25 + 0.25 = 1
    np.testing.assert_allclose(al.project_capped_simplex(np.array([1.0, 0, 0]), 0.5), [0.5, 0.25, 0.25])


def test_equal_and_inverse_vol_by_hand():
    cov = np.diag([0.1, 0.2, 0.4]) ** 2
    np.testing.assert_allclose(al.weights("equal", cov), [1 / 3] * 3)
    np.testing.assert_allclose(al.weights("inverse_vol", cov), [4 / 7, 2 / 7, 1 / 7])     # ∝ 10 : 5 : 2.5
    np.testing.assert_allclose(al.weights("inverse_vol", cov, cap=0.5), [0.5, 1 / 3, 1 / 6])


def test_min_variance_by_hand():
    np.testing.assert_allclose(al.weights("min_variance", np.diag([1.0, 4.0])), [0.8, 0.2], atol=1e-8)   # ∝ 1/σ²
    # 方差 1、4，协方差 1.5：不限多空时 w₁ = (4 − 1.5) / (1 + 4 − 3) = 1.25，只做多就全在第一只；上限 0.7 时 0.7 / 0.3
    cov = np.array([[1.0, 1.5], [1.5, 4.0]])
    np.testing.assert_allclose(al.weights("min_variance", cov), [1.0, 0.0], atol=1e-8)
    np.testing.assert_allclose(al.weights("min_variance", cov, cap=0.7), [0.7, 0.3], atol=1e-8)


def test_mean_variance_by_hand():
    # 两只不相关、方差都是 0.04，γ = 5：w₁ − w₂ = (0.10 − 0.05) / (5 × 0.04) = 0.25，所以 0.625 / 0.375
    cov, mu = np.diag([0.04, 0.04]), np.array([0.10, 0.05])
    np.testing.assert_allclose(al.weights("mean_variance", cov, mu, gamma=5), [0.625, 0.375], atol=1e-8)
    np.testing.assert_allclose(al.weights("mean_variance", cov, mu, cap=0.6, gamma=5), [0.6, 0.4], atol=1e-8)
    # 风险厌恶很小时全压在均值高的那只上
    np.testing.assert_allclose(al.weights("mean_variance", cov, mu, gamma=0.1), [1.0, 0.0], atol=1e-8)


def test_risk_parity():
    # 两只的时候风险平价就是波动率倒数，和相关性无关：σ = 0.1、0.2 → 2/3、1/3
    vol, rho = np.array([0.1, 0.2]), 0.5
    cov = np.outer(vol, vol) * np.array([[1, rho], [rho, 1]])
    np.testing.assert_allclose(al.weights("risk_parity", cov), [2 / 3, 1 / 3], atol=1e-10)
    # 五只、相关性各不相同：每只的风险贡献都是 1/5
    a = np.random.default_rng(4).normal(size=(5, 5))
    cov = a @ a.T + 0.5 * np.eye(5)
    w = al.weights("risk_parity", cov)
    np.testing.assert_allclose(al.risk_shares(w, cov), [0.2] * 5, atol=1e-10)
    assert w.sum() == pytest.approx(1.0) and (w > 0).all()


def test_warm_start_gives_the_same_answer():
    a = np.random.default_rng(7).normal(size=(12, 12))
    cov = a @ a.T / 12 + 0.1 * np.eye(12)
    cold = al.weights("min_variance", cov, cap=0.3)
    warm = al.weights("min_variance", cov, cap=0.3, start=np.random.default_rng(8).uniform(size=12))
    np.testing.assert_allclose(cold, warm, atol=1e-7)
    assert cold.max() <= 0.3 + 1e-12


# ---------------------------------------------------------------- 历史模拟 ----

def _spec(**kw) -> dict:
    """默认规格上直接改（手算的例子要用 3 天回看，比接口允许的短）。"""
    return dict(specs.allocation_spec({"pool": "p"}), **dict({"lookback": 3, "rebalance": 100}, **kw))


def _two_stocks(days: int = 30) -> Panel:
    ra = np.tile([0.02, 0.0], days)[:days - 1]          # A：+2%、0、+2%、0……
    rb = np.tile([-0.01, 0.01], days)[:days - 1]        # B：−1%、+1%……
    close = 100 * np.cumprod(np.vstack([np.ones(2), 1 + np.column_stack([ra, rb])]), axis=0)
    return tiny_panel(close)


def test_buy_and_drift_by_hand():
    """只在第 3 天分一次（等权），之后不调：净值 = ½·A 的累计 + ½·B 的累计。"""
    panel = _two_stocks()
    out = al.simulate(panel, _spec(methods=["equal"]), None)
    eq = np.array(out["methods"][0]["equity"])
    c = panel.close
    hand = 0.5 * c[3:, 0] / c[3, 0] + 0.5 * c[3:, 1] / c[3, 1]
    np.testing.assert_allclose(eq, hand, atol=1e-4)
    assert out["dates"][0] == "2024-01-04"


def test_daily_rebalance_and_turnover_by_hand():
    """每天调回等权：每天的收益 = 两只的平均；换手 = 昨天漂出去的那一点 = |0.5 − ½(1+rA)/(1+r)|。"""
    panel = _two_stocks()
    out = al.simulate(panel, _spec(methods=["equal"], rebalance=1), None)
    r = np.diff(panel.close, axis=0) / panel.close[:-1]
    port = r[3:].mean(axis=1)
    np.testing.assert_allclose(out["methods"][0]["equity"], np.concatenate([[1], np.cumprod(1 + port)]), atol=1e-4)
    drift = np.abs(0.5 - 0.5 * (1 + r[3:-1, 0]) / (1 + port[:-1]))
    assert out["methods"][0]["summary"]["turnover"] == pytest.approx(drift.mean(), abs=1e-4)


def _mixed_vol_panel() -> Panel:
    calm, _ = synthetic_panel(5, date(2018, 1, 1), date(2020, 12, 31), seed=11, vol=0.008)
    wild, _ = synthetic_panel(5, date(2018, 1, 1), date(2020, 12, 31), seed=12, vol=0.03)
    cat = lambda name: np.hstack([getattr(calm, name), getattr(wild, name)])
    syms = [f"C{j}.US" for j in range(5)] + [f"W{j}.US" for j in range(5)]
    return Panel("m", "US", syms, syms, np.ones(10, dtype=int), calm.dates, cat("open"), cat("high"), cat("low"),
                 cat("close"), cat("volume"), cat("factor"), cat("up_open"), cat("dn_open"), cat("up_close"),
                 cat("dn_close"), [], "v")


def test_low_risk_methods_lean_to_calm_stocks():
    out = al.simulate(_mixed_vol_panel(), _spec(lookback=120, rebalance=20, max_weight=0.3), None)
    by = {m["id"]: m for m in out["methods"]}
    assert set(by) == set(al.METHODS)
    vol = {k: v["summary"]["annual_vol"] for k, v in by.items()}
    for m in ("inverse_vol", "risk_parity", "min_variance"):
        assert vol[m] < 0.75 * vol["equal"], (m, vol)          # 理论上约 0.58 倍（波动 0.8% 和 3% 各五只）
    assert vol["min_variance"] <= vol["inverse_vol"] + 0.005
    rows = out["latest"]["rows"]
    calm = sum(r["min_variance"]["weight"] for r in rows if r["symbol"].startswith("C"))
    assert calm > 0.9
    assert all(r["min_variance"]["weight"] <= 0.3 + 1e-6 for r in rows)
    assert len(out["latest"]["correlation"]) == 10
    assert any("Ledoit" in n for n in out["notes"])


def test_allocation_spec_refusals():
    s = specs.allocation_spec({"pool": "p"})
    assert s["methods"] == list(al.METHODS) and s["shrink"] == "ledoit_wolf" and s["max_weight"] == 1.0
    assert s["lookback"] == 120 and s["rebalance"] == 20
    for body, words in [({"methods": ["magic"]}, "配置办法"), ({"symbols": ["A.US", "a.us"]}, "重复"),
                        ({"symbols": [f"S{j}.US" for j in range(101)]}, "最多"), ({"lookback": 5}, "回看天数"),
                        ({"max_weight": 0}, "单只上限"), ({"shrink": "oas"}, "协方差收缩")]:
        with pytest.raises(ResearchError, match=words):
            specs.allocation_spec(dict({"pool": "p"}, **body))
    panel = _two_stocks()
    with pytest.raises(ResearchError, match="不在股票池里"):
        al.simulate(panel, _spec(symbols=["X.US"]), None)
    with pytest.raises(ResearchError, match="数据不够"):
        al.simulate(panel, _spec(lookback=20), None)


def test_allocation_job_through_service(tmp_path):
    from .test_research_warehouse import make_research, run_download
    r = make_research(tmp_path)
    codes = [f"{600000 + k:06d}" for k in range(6)]
    pool = run_download(r, symbols=codes, start="2018-01-01").result["pool"]
    job = r.jobs.get(r.start_allocation({"pool": pool, "max_weight": 0.4})["job"]["id"])
    assert job.wait(60) and job.state == "done", job.error
    res = job.result
    assert len(res["methods"]) == 5 and res["holdout"] == {"set": False} and res["spec"]["max_weight"] == 0.4
    assert math.isclose(sum(row["risk_parity"]["weight"] for row in res["latest"]["rows"]), 1.0, abs_tol=1e-3)
    with pytest.raises(ResearchError, match="不在股票池里"):
        r.start_allocation({"pool": pool, "symbols": ["AAPL.US"]})
