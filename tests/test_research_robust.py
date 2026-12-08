"""研究模块的稳健性检查：每一项的算法手算核对、及格线、和 Talyx 一致的几条规矩（边上的格子、零交易、组合按股票算），
以及整套检查在合成数据上跑通、记尝试。不联网。"""

from __future__ import annotations

import math
from datetime import date

import numpy as np
import pytest

from stockagent.server.research import factor as factor_mod
from stockagent.server.research import robust as rb
from stockagent.server.research import specs
from stockagent.server.research import strategy as st
from stockagent.server.research import sweep as sw
from stockagent.server.research.common import ResearchError
from stockagent.server.research.synthetic import synthetic_panel

BASE = {"pool": "p", "signal": {"kind": "factor", "formula": "ref(close, {n})", "params": {"n": 1}}, "hold": 6,
        "rebalance": 5}


def phi(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


# ---------------------------------------------------------------- 及格线 ----

def test_pass_lines_are_talyx_and_judged_at_the_line():
    assert {k: (v["op"], v["value"]) for k, v in rb.CHECKS.items()} == {
        "heldout": (">=", 0.5), "walk": (">=", 0.5), "neighbours": (">=", 0.8), "edge": ("<=", 0.0),
        "costs": (">=", 0.5), "shuffle": ("<=", 2.0), "top": ("<=", 0.5), "tries": (">=", 0.95)}
    assert (rb.SHUFFLES, rb.SHUFFLE_SEED) == (1000, 7)
    assert rb.judge("walk", 0.5) == "pass" and rb.judge("walk", 0.4999) == "fail"
    assert rb.judge("shuffle", 2.0) == "pass" and rb.judge("shuffle", 2.0001) == "fail"
    assert rb.judge("edge", 0.0) == "pass" and rb.judge("edge", 1.0) == "fail"
    assert rb.judge("tries", None) == "notrun" and rb.judge("tries", float("nan")) == "notrun"


# ---------------------------------------------------------------- 折算夏普 ----

def test_moments_by_hand():
    # 均值 0.005，离差 ±0.005、±0.025：样本方差 0.0013/3；三次方相互抵消，偏度 0；
    # 四次方的平均 (2×0.005⁴ + 2×0.025⁴)/4 = 1.95625e-7，除以方差的平方 → 1.04179
    m = rb.moments([0.01, -0.02, 0.03, 0.0])
    assert m["observations"] == 4
    assert m["per_period"] == pytest.approx(0.005 / math.sqrt(0.0013 / 3), rel=1e-12)
    assert m["skew"] == pytest.approx(0.0, abs=1e-12)
    assert m["kurtosis"] == pytest.approx(1.95625e-7 / (0.0013 / 3) ** 2, rel=1e-9) and m["kurtosis"] == pytest.approx(1.04179, abs=1e-5)
    assert rb.moments([0.01, 0.01, 0.01])["per_period"] is None          # 没有波动
    assert rb.moments([0.01, np.nan])["per_period"] is None              # 不到 3 个


def test_probabilistic_and_deflated_sharpe_by_hand():
    # 每期夏普 0.1、101 天、偏度 0、峰度 3：方差项 1 + (3-1)/4×0.01 = 1.005，z = 0.1×10/√1.005 = 0.99751，Φ = 0.84074
    psr = rb.probabilistic_sharpe(0.1, 101, 0.0, 3.0)
    assert psr == pytest.approx(phi(1 / math.sqrt(1.005)), abs=1e-12) and psr == pytest.approx(0.84074, abs=1e-4)
    # 试 10 次、方差 1 时碰巧最好的期望：(1-γ)Φ⁻¹(0.9) + γΦ⁻¹(1-1/(10e)) = 0.42278×1.28155 + 0.57722×1.78925 ≈ 1.5746
    assert rb.expected_max_sharpe(10, 1.0) == pytest.approx(1.5746, abs=1e-3)
    # 方差 0.0004（标准差 0.02）：门槛 0.031492，z = (0.1-0.031492)×10/√1.005 = 0.68337，Φ ≈ 0.7528
    ds = rb.deflated_sharpe(0.1, 101, 0.0, 3.0, tries=10, variance=0.0004)
    assert ds["expected_max"] == pytest.approx(0.02 * 1.5746, abs=1e-4)
    assert ds["probability"] == pytest.approx(0.7528, abs=1e-3)
    # 只试了一次就是概率夏普；没给方差时用 1/n
    assert rb.deflated_sharpe(0.1, 101, 0.0, 3.0, tries=1)["probability"] == pytest.approx(psr)
    assert rb.deflated_sharpe(0.1, 101, 0.0, 3.0, tries=10)["expected_max"] == pytest.approx(math.sqrt(1 / 101) * 1.5746, abs=1e-3)
    # 试得越多折得越多
    assert rb.deflated_sharpe(0.1, 101, 0, 3, 100, 0.0004)["probability"] < ds["probability"] < psr
    assert rb.probabilistic_sharpe(2.0, 50, 3.0, 3.0) is None             # 方差项不是正的
    assert rb.deflated_sharpe(None, 10, 0, 3, 5)["probability"] is None


def test_tries_variance_by_hand():
    # 年化夏普 1、2、3，一年 4 期：每期 0.5、1、1.5，样本方差 0.25；没有夏普的组不参加
    assert rb.tries_variance([1.0, 2.0, 3.0], 4) == pytest.approx(0.25)
    assert rb.tries_variance([1.0, 2.0, 3.0, None], 4) == pytest.approx(0.25)
    assert rb.tries_variance([1.0, None], 4) is None


# ---------------------------------------------------------------- 交易 ----

def test_path_drawdown_by_hand():
    # 1 → 1.1 → 0.88 → 0.924 → 0.8316：高点 1.1，最深 0.8316/1.1-1
    assert rb.path_drawdown([0.10, -0.20, 0.05, -0.10]) == pytest.approx(0.8316 / 1.1 - 1)
    assert rb.path_drawdown([-0.05, 0.10]) == pytest.approx(-0.05)        # 起点也算高点
    assert rb.path_drawdown([0.05, 0.05]) == 0.0


def test_shuffled_drawdown():
    # 五笔一样的亏损：怎么排都是 0.9^5 - 1，倍数 1
    same = rb.shuffled_drawdown([-0.1] * 5)
    assert same["actual"] == pytest.approx(0.9 ** 5 - 1) and same["p95"] == pytest.approx(0.9 ** 5 - 1)
    assert same["times"] == pytest.approx(1.0)
    assert rb.shuffled_drawdown([0.1] * 5)["times"] is None              # 没有回撤
    fr = [0.10, -0.20, 0.05, -0.10, 0.30, -0.15, 0.08, -0.04]
    a, b = rb.shuffled_drawdown(fr), rb.shuffled_drawdown(fr)
    assert a == b                                                        # 种子固定，同样的交易同样的答案
    worst = 0.8 * 0.9 * 0.85 * 0.96 - 1                                  # 最坏的排法：亏损连在一起
    assert worst - 1e-12 <= a["p95"] <= 0 and a["times"] == pytest.approx(a["p95"] / a["actual"])
    assert a["shuffles"] == 1000 and a["seed"] == 7


def test_trade_fractions_use_the_capital_before_the_entry():
    dates = ["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05"]
    equity = [100.0, 120.0, 150.0, 140.0]
    trades = [{"entry_date": "2024-01-02", "pnl": 10.0},                  # 第一天开仓：用起始资金
              {"entry_date": "2024-01-04", "pnl": -30.0},                 # 前一天收盘的资金 120
              {"entry_date": "2023-12-29", "pnl": 5.0}]                   # 不在回测的日子里：退回起始资金
    assert rb.trade_fractions(trades, dates, equity, 100.0).tolist() == pytest.approx([0.1, -0.25, 0.05])


def test_shuffling_is_not_fooled_by_a_growing_account():
    """资金先涨了 14 倍、最后三笔各亏 5%：按金额加在起始资金上打乱（Talyx 的算法），那三笔大额亏损被排到前面、本金还小的
    时候，回撤放大到 6 倍多，"没过"；按比例复利累计，最坏也就是三笔连着亏，和实际一样。"""
    fr = np.r_[[0.10] * 30, [-0.05] * 3]
    equity = np.cumprod(1 + fr)
    pnls = fr * np.r_[1.0, equity[:-1]]                                   # 同样的交易，换成金额（起始资金 1）

    def money_drawdown(p):
        path = 1.0 + np.cumsum(p)
        return float((path / np.fmax.accumulate(np.r_[1.0, path])[1:] - 1).min(initial=0.0))

    rng = np.random.default_rng(rb.SHUFFLE_SEED)
    shuffled = np.quantile([money_drawdown(rng.permutation(pnls)) for _ in range(rb.SHUFFLES)], 0.05)
    assert shuffled / money_drawdown(pnls) > 6                            # 按金额：远超及格线（2 倍）
    got = rb.shuffled_drawdown(fr)
    assert got["actual"] == pytest.approx(0.95 ** 3 - 1) and got["times"] <= 1 + 1e-9


def test_top_five_by_name_and_by_trade():
    trades = [{"symbol": s, "pnl": p} for s, p in [("A", 60), ("A", 20), ("B", 10), ("C", -30), ("D", 5), ("E", 5), ("F", 30)]]
    # 按股票：A 80、F 30、B 10、D 5、E 5，合计 130；净利润 100
    assert rb.top_share(rb.by_name(trades)) == pytest.approx(1.3)
    # 按单笔：60、30、20、10、5 = 125
    assert rb.top_share([t["pnl"] for t in trades]) == pytest.approx(1.25)
    assert rb.top_share([5, -10]) is None                                # 没有净利润


# ---------------------------------------------------------------- 扫描格子 ----

def grid_out(values_x, values_y, sharpe):
    axes = sw.parse_axes([{"name": "hold", "values": values_x}, {"name": "rebalance", "values": values_y}])
    cells = [{"pos": [i, j], "metrics": None if sharpe(i, j) is None else {"sharpe": sharpe(i, j)}}
             for j in range(len(values_y)) for i in range(len(values_x))]
    return {"axes": axes, "cells": cells}


def test_neighbours_and_edges_on_a_hand_grid():
    out = grid_out([1, 2, 3], [10, 20], lambda i, j: (i + 1) + 10 * j)    # 1 2 3 / 11 12 13
    near = rb.neighbours(out, [1, 0])
    assert near == {"total": 5, "ran": 5, "mean": pytest.approx((1 + 3 + 11 + 12 + 13) / 5)}
    holes = grid_out([1, 2, 3], [10, 20], lambda i, j: None if (i, j) == (2, 1) else (i + 1) + 10 * j)
    assert rb.neighbours(holes, [1, 0]) == {"total": 5, "ran": 4, "mean": pytest.approx(27 / 4)}
    three = grid_out([1, 2, 3], [1, 2, 3], lambda i, j: 1.0)
    assert rb.neighbours(three, [1, 1])["total"] == 8 and rb.neighbours(three, [0, 0])["total"] == 3   # 中间 8 格，角上 3 格
    e = rb.edges(out["axes"], [1, 0])
    assert [(x["name"], x["end"], x["value"]) for x in e] == [("rebalance", "最小", 10)]
    assert rb.edges(three["axes"], [1, 1]) == []
    one = sw.parse_axes([{"name": "hold", "values": [5]}])
    assert rb.edges(one, [0]) == []                                      # 只有一个值的轴没有边


def test_default_axes_and_spec_checks():
    spec = specs.backtest_spec(dict(BASE, hold=20, rebalance=20))
    assert [a["values"] for a in rb.default_axes(spec)] == [[13, 20, 30], [13, 20, 30]]
    tiny = specs.backtest_spec(dict(BASE, hold=1, rebalance=250))
    assert [a["values"] for a in rb.default_axes(tiny)] == [[1, 2], [167, 250]]
    rs = rb.robust_spec({"base": dict(BASE, rebalance=100)})
    assert rs["given_axes"] is False and rs["pos"] == [1, 1] and rs["test_days"] == 300    # 调仓最长 150 天，检验段至少两次
    assert len(rs["sweep"]["combos"]) == 9 and len(rs["walk"]["combos"]) == 9
    with pytest.raises(ResearchError, match="要包含当前这组参数"):
        rb.robust_spec({"base": BASE, "axes": [{"name": "hold", "values": [4, 8]}]})
    with pytest.raises(ResearchError, match="扫描范围太大"):
        rb.robust_spec({"base": BASE, "axes": [{"name": "hold", "values": list(range(1, 9))},
                                               {"name": "rebalance", "values": list(range(5, 12))}]})
    with pytest.raises(ResearchError, match="回测规格"):
        rb.robust_spec({})


# ---------------------------------------------------------------- 整套 ----

@pytest.fixture(scope="module")
def planted():
    panel, good = synthetic_panel(30, date(2015, 1, 1), date(2019, 12, 31), signal=0.004, horizon=5, seed=31)
    noise = np.random.default_rng(32).normal(size=good.shape)
    return panel, good, noise


class Ledger:
    """替身的"试过几组"：和 Tries 一样按 try_key 去重，没有夏普的不覆盖。"""

    def __init__(self) -> None:
        self.rows: dict[str, float | None] = {}

    def record(self, spec, sharpe):
        key = specs.try_key(spec)
        self.rows[key] = sharpe if sharpe is not None else self.rows.get(key)

    def tries_of(self):
        return len(self.rows), [v for v in self.rows.values() if v is not None]


def compute_for(good, noise):
    return lambda signal: ((good if signal["params"].get("n") == 1 else noise), 0, None)


def test_full_check_on_planted_signal(planted):
    panel, good, noise = planted
    rs = rb.robust_spec({"base": BASE, "axes": [{"name": "params.n", "values": [1, 2]}, {"name": "hold", "values": [4, 6, 8]}],
                         "train_days": 250, "test_days": 120})
    ledger = Ledger()
    out = rb.run(panel, rs, compute_for(good, noise), tries_of=ledger.tries_of, record=ledger.record)
    rows = {r["id"]: r for r in out["checks"]}
    assert [r["id"] for r in out["checks"]] == list(rb.CHECKS)
    assert rows["heldout"]["state"] == "notrun"                           # 没在留出期验证过
    # n=1 是扫描范围里最小的：不在边上没过，邻近参数也按规矩算没过（照 Talyx）
    assert rows["edge"]["state"] == "fail" and rows["edge"]["value"] == 1.0
    assert rows["neighbours"]["state"] == "fail" and "边上" in rows["neighbours"]["detail"]
    # 成本翻倍和直接用两倍成本回测一样
    ppy = factor_mod.periods_per_year(panel.market)
    direct = sw.measure(st.simulate(panel, good, 0, rs["spec"], cost_multiple=2.0), ppy)
    assert out["costs"]["doubled"] == pytest.approx(direct["sharpe"], abs=1e-3)
    assert out["costs"]["doubled"] < out["costs"]["base"]
    assert rows["costs"]["value"] == pytest.approx(out["costs"]["doubled"] / out["costs"]["base"], abs=1e-3)
    # 滚动验证每段都挑中埋了信号的 n=1
    assert all(f["picked"]["params.n"] == 1 for f in out["walk"]["folds"])
    assert rows["walk"]["state"] in ("pass", "fail") and rows["walk"]["value"] == pytest.approx(out["walk"]["efficiency"], abs=1e-3)
    assert rows["shuffle"]["state"] in ("pass", "fail") and out["shuffle"]["trades"] >= 5
    assert rows["top"]["value"] == pytest.approx(out["top"]["by_name"], abs=1e-4)
    # 6 组扫描都记成尝试（原样回测就是其中一格），滚动验证的组合和扫描是同一批，不重复数
    assert out["deflated"]["tries"] == 6 and len(ledger.rows) == 6
    assert rows["tries"]["state"] in ("pass", "fail") and 0 <= rows["tries"]["value"] <= 1
    assert sum(out["tally"].values()) == 8


def test_default_axes_and_heldout_row(planted):
    panel, good, noise = planted
    rs = rb.robust_spec({"base": BASE, "train_days": 250, "test_days": 120})
    ledger = Ledger()
    base_sharpe = sw.measure(st.simulate(panel, good, 0, rs["spec"]), factor_mod.periods_per_year(panel.market))["sharpe"]
    assert base_sharpe > 0
    out = rb.run(panel, rs, compute_for(good, noise), tries_of=ledger.tries_of, record=ledger.record,
                 heldout={"sharpe": base_sharpe * 0.6, "at": "2026-12-08T10:00:00", "number": 2})
    rows = {r["id"]: r for r in out["checks"]}
    assert rows["edge"]["state"] == "notrun"                              # 默认范围以当前值为中心，这一项不算
    assert rows["neighbours"]["state"] in ("pass", "fail") and "边上" not in rows["neighbours"]["detail"]
    assert rows["heldout"]["state"] == "pass" and rows["heldout"]["value"] == pytest.approx(0.6, abs=1e-3)
    assert "第 2 次" in rows["heldout"]["detail"]
    worse = rb.run(panel, rs, compute_for(good, noise), tries_of=ledger.tries_of, record=ledger.record,
                   heldout={"sharpe": base_sharpe * 0.4, "at": "2026-12-08T10:00:00", "number": 3})
    assert next(r for r in worse["checks"] if r["id"] == "heldout")["state"] == "fail"


def test_no_trades_and_negative_sharpe_are_not_run():
    panel, good = synthetic_panel(6, date(2018, 1, 1), date(2019, 12, 31), seed=3, market="CN", lots=100)
    panel.close *= 400                                                     # 一手要 2 万多，资金一万买不起
    panel.open *= 400
    rs = rb.robust_spec({"base": dict(BASE, capital=10_000, hold=2), "train_days": 120, "test_days": 40})
    ledger = Ledger()
    out = rb.run(panel, rs, lambda s: (good, 0, None), tries_of=ledger.tries_of, record=ledger.record)
    rows = {r["id"]: r for r in out["checks"]}
    assert out["base"]["orders"] == 0 and out["base"]["sharpe"] == 0.0    # 一笔没成交，夏普算 0
    for k in ("neighbours", "costs", "shuffle", "top"):
        assert rows[k]["state"] == "notrun", k
    assert rows["walk"]["state"] == "fail"                                # 挑的时候夏普都是 0：样本外没有能保住的东西


# ---------------------------------------------------------------- 服务 ----

def test_robust_job_records_tries_and_reads_holdout_look(tmp_path):
    from .test_research_warehouse import make_research, run_download
    r = make_research(tmp_path)
    codes = [f"{600000 + k:06d}" for k in range(8)]
    pool = run_download(r, symbols=codes, start="2016-01-01").result["pool"]
    base = {"pool": pool, "signal": {"formula": "-pct_change(close, {n})", "params": {"n": 20}}, "hold": 3, "rebalance": 10}
    job = r.jobs.get(r.start_robust({"base": base, "train_days": 250, "test_days": 60})["job"]["id"])
    assert job.wait(120) and job.state == "done", job.error
    res = job.result
    assert [c["id"] for c in res["checks"]] == list(rb.CHECKS) and res["tries"] == 9   # 默认 3 × 3
    assert res["holdout"] == {"set": False}
    assert r.meta()["robust_checks"]["tries"]["value"] == 0.95
    # 设了留出期、登记一次看过以后，同一组参数的检查读这一次
    panel = r.warehouse.panel(pool)
    start = str(panel.dates[-200])[:10]
    r.holdouts.set(pool, start, date.fromisoformat(str(panel.dates[-1])[:10]), "测试")
    spec = specs.backtest_spec(base)
    r.holdouts.record_look(pool, start, "看一眼", "backtest", specs.spec_key(spec), {"sharpe": 0.5})
    again = r.jobs.get(r.start_robust({"base": base, "train_days": 250, "test_days": 60})["job"]["id"])
    assert again.wait(120) and again.state == "done", again.error
    held = next(c for c in again.result["checks"] if c["id"] == "heldout")
    assert ("第 1 次看留出期" in held["detail"]) or ("不大于 0" in held["detail"])
    assert again.result["holdout"]["pool_looks"] == 1
    r.close()
