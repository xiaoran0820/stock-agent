"""研究模块的参数扫描和滚动验证：轴的校验、组合的顺序、热力图和直接回测一致、切段手算、效率按 Talyx 的算法。不联网。"""

from __future__ import annotations

from datetime import date

import numpy as np
import pytest

from stockagent.server.research import strategy as st
from stockagent.server.research import sweep as sw
from stockagent.server.research import factor as factor_mod
from stockagent.server.research.common import ResearchError
from stockagent.server.research.synthetic import synthetic_panel

BASE = {"pool": "p", "signal": {"kind": "factor", "formula": "ref(close, {n})", "params": {"n": 1}}, "hold": 6,
        "rebalance": 5}


@pytest.fixture(scope="module")
def planted():
    panel, good = synthetic_panel(30, date(2015, 1, 1), date(2019, 12, 31), signal=0.004, horizon=5, seed=31)
    noise = np.random.default_rng(32).normal(size=good.shape)
    return panel, good, noise


def compute_for(good, noise):
    """假的打分：公式参数 n=1 用埋了信号的打分，别的用噪声（不经过公式，扫描只管把参数传对）。"""
    return lambda signal: ((good if signal["params"].get("n") == 1 else noise), 0, None)


# ---------------------------------------------------------------- 规格 ----

def test_axes_are_checked_and_sorted():
    axes = sw.parse_axes([{"name": "hold", "values": [10, 5, 5, 8]}, {"name": "params.n", "values": [2, 1]}])
    assert [a["values"] for a in axes] == [[5, 8, 10], [1, 2]] and axes[1]["label"] == "公式里的 {n}"
    for raw, words in [([{"name": "capital", "values": [1]}], "能扫的参数"), ([{"name": "hold", "values": []}], "1 到"),
                       ([{"name": "hold", "values": ["a"]}], "要是数"), ([{"name": "hold", "values": [1]}] * 2, "同一个"),
                       ([{"name": "hold", "values": [1]}] * 3, "最多两个")]:
        with pytest.raises(ResearchError, match=words):
            sw.parse_axes(raw)


def test_with_value_and_combo_order():
    b = sw.with_value(dict(BASE, keep=6), "hold", 10)
    assert (b["hold"], b["keep"]) == (10, 10)                          # 留下的名次跟着抬
    assert sw.with_value(BASE, "params.n", 3)["signal"]["params"] == {"n": 3}
    assert sw.with_value(BASE, "signal.l2", 0.5)["signal"]["l2"] == 0.5
    assert BASE["signal"]["params"] == {"n": 1}                         # 原样没被改
    spec = sw.sweep_spec({"base": BASE, "axes": [{"name": "hold", "values": [4, 8, 12]}, {"name": "rebalance", "values": [5, 10]}]})
    assert [c["pos"] for c in spec["combos"]] == [(0, 0), (1, 0), (2, 0), (0, 1), (1, 1), (2, 1)]   # 先横轴后纵轴
    assert spec["combos"][4]["spec"]["hold"] == 8 and spec["combos"][4]["spec"]["rebalance"] == 10
    with pytest.raises(ResearchError, match="持有只数=0 这一组不行"):
        sw.sweep_spec({"base": BASE, "axes": [{"name": "hold", "values": [0, 4]}]})
    with pytest.raises(ResearchError, match="组合太多"):
        sw.sweep_spec({"base": BASE, "axes": [{"name": "hold", "values": list(range(1, 16))},
                                               {"name": "rebalance", "values": list(range(1, 16))}]})
    with pytest.raises(ResearchError, match="至少要有一个参数"):
        sw.sweep_spec({"base": BASE})


# ---------------------------------------------------------------- 扫描 ----

def test_sweep_grid_matches_direct_backtests(planted):
    panel, good, noise = planted
    spec = sw.sweep_spec({"base": BASE, "axes": [{"name": "hold", "values": [4, 8, 12]}, {"name": "params.n", "values": [1, 2]}]})
    seen = []
    out = sw.run_sweep(panel, spec, compute_for(good, noise), record=lambda s, sharpe: seen.append((s["hold"], sharpe)))
    assert np.array(out["grid"]).shape == (2, 3) and len(seen) == 6
    # 第二行第一格（hold=4、n=2）和直接回测一样
    direct = st.simulate(panel, noise, 0, spec["combos"][3]["spec"])
    ppy = factor_mod.periods_per_year(panel.market)
    assert out["grid"][1][0] == pytest.approx(sw.measure(direct, ppy)["sharpe"], abs=1e-3)
    # 埋了信号的那一行整行都比噪声那一行好，最好的一格在第一行
    assert min(out["grid"][0]) > max(out["grid"][1])
    assert out["best"]["values"]["params.n"] == 1 and out["best"]["value"] == max(out["grid"][0])


def test_one_axis_sweep_is_one_row(planted):
    panel, good, noise = planted
    spec = sw.sweep_spec({"base": BASE, "axes": [{"name": "rebalance", "values": [5, 10, 20]}], "metric": "max_drawdown"})
    out = sw.run_sweep(panel, spec, compute_for(good, noise))
    assert len(out["grid"]) == 1 and len(out["grid"][0]) == 3 and out["metric_name"].startswith("最大回撤")


def test_no_trades_counts_as_zero_sharpe():
    panel, good = synthetic_panel(6, date(2019, 1, 1), date(2019, 12, 31), seed=3, market="CN", lots=100)
    panel.close *= 400                                                   # 一手要 2 万多，资金一万买不起
    panel.open *= 400
    spec = sw.sweep_spec({"base": dict(BASE, capital=10_000, hold=2), "axes": [{"name": "rebalance", "values": [5]}]})
    out = sw.run_sweep(panel, spec, lambda s: (good, 0, None))
    assert out["cells"][0]["metrics"]["orders"] == 0 and out["grid"][0][0] == 0.0


# ---------------------------------------------------------------- 滚动验证 ----

def test_walk_forward_folds_by_hand(planted):
    panel, good, noise = planted
    spec = sw.sweep_spec({"base": BASE, "axes": [{"name": "params.n", "values": [1, 2]}], "train_days": 250,
                          "test_days": 120}, walk=True)
    out = sw.run_walk(panel, spec, compute_for(good, noise))
    t_len = len(panel.dates)
    # 打分从第 0 行就有：第 k 段训练 [120k, 120k+249]，检验到 120k+369，最后一段不能超过最后一行
    n = (t_len - 1 - 249) // 120
    assert len(out["folds"]) == n
    d = lambda i: str(panel.dates[i])[:10]
    assert out["folds"][0]["train"] == [d(0), d(249)] and out["folds"][0]["test"] == [d(249), d(369)]
    assert out["folds"][1]["train"] == [d(120), d(369)]
    assert all(f["picked"] == {"params.n": 1} for f in out["folds"])       # 每段都挑中埋了信号的那组
    eff = np.mean([f["sharpe_oos"] for f in out["folds"]]) / np.mean([f["sharpe_picked"] for f in out["folds"]])
    assert out["efficiency"] == pytest.approx(eff, abs=1e-3) and out["efficiency"] > 0.5
    assert len(out["oos"]["dates"]) == len(out["oos"]["strategy"]) == n * 120 + 1
    assert out["oos_summary"]["total_return"] > out["bench_summary"]["total_return"]


def test_walk_forward_anchored_and_noise(planted):
    panel, good, noise = planted
    spec = sw.sweep_spec({"base": BASE, "train_days": 250, "test_days": 120, "anchored": True}, walk=True)
    out = sw.run_walk(panel, spec, lambda s: (noise, 0, None))
    assert {tuple(f["train"])[0] for f in out["folds"]} == {str(panel.dates[0])[:10]}   # 起点不动
    assert out["efficiency"] is None or out["efficiency"] < 0.5 or out["picked_fail"]
    with pytest.raises(ResearchError, match="至少要能调两次仓"):
        sw.run_walk(panel, sw.sweep_spec({"base": dict(BASE, rebalance=100), "test_days": 120}, walk=True),
                    lambda s: (noise, 0, None))
    with pytest.raises(ResearchError, match="切出两段"):
        sw.run_walk(panel, sw.sweep_spec({"base": BASE, "train_days": 1200, "test_days": 120}, walk=True),
                    lambda s: (noise, 0, None))


# ---------------------------------------------------------------- 服务 ----

def test_sweep_and_walk_jobs_record_tries(tmp_path):
    from .test_research_warehouse import make_research, run_download
    r = make_research(tmp_path)
    codes = [f"{600000 + k:06d}" for k in range(8)]
    pool = run_download(r, symbols=codes, start="2016-01-01").result["pool"]
    base = {"pool": pool, "signal": {"formula": "-pct_change(close, {n})", "params": {"n": 20}}, "hold": 3, "rebalance": 10}
    job = r.jobs.get(r.start_sweep({"base": base, "axes": [{"name": "params.n", "values": [5, 20]},
                                                         {"name": "hold", "values": [2, 3]}]})["job"]["id"])
    assert job.wait(60) and job.state == "done", job.error
    assert job.result["tries"] == 4 and len(job.result["cells"]) == 4
    walk = r.jobs.get(r.start_sweep({"base": base, "axes": [{"name": "params.n", "values": [5, 20, 60]}],
                                     "train_days": 250, "test_days": 60}, walk=True)["job"]["id"])
    assert walk.wait(60) and walk.state == "done", walk.error
    assert walk.result["tries"] == 5                                   # n=60、hold=3 是新的一组；另外两组扫描时记过
    assert walk.result["folds"] and "efficiency" in walk.result
