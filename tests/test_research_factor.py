"""因子：公式的安全解析和求值（只能往回看、停牌跳过）、秩相关 IC、Newey–West t、分层、换手、衰减。手算核对的样例 + 合成数据。"""

from __future__ import annotations

import math

import numpy as np
import pytest

from stockagent.server.research import factor as fa
from stockagent.server.research import formula as fm
from stockagent.server.research.common import ResearchError
from stockagent.server.research.synthetic import synthetic_panel
from stockagent.server.research.warehouse import Panel


def tiny_panel(close, opens=None) -> Panel:
    close = np.asarray(close, dtype=float)
    t, n = close.shape
    opens = close.copy() if opens is None else np.asarray(opens, dtype=float)
    dates = np.arange(np.datetime64("2024-01-01"), np.datetime64("2024-01-01") + np.timedelta64(t, "D"))
    z = np.zeros((t, n), dtype=bool)
    return Panel("t", "US", [f"S{j}.US" for j in range(n)], [""] * n, np.ones(n, dtype=int), dates, opens,
                 np.fmax(opens, close), np.fmin(opens, close), close, np.full((t, n), 100.0), np.ones((t, n)),
                 z, z.copy(), z.copy(), z.copy(), [], "v")


# ---------------------------------------------------------------- 公式 ----

def test_time_series_ops_by_hand():
    p = tiny_panel([[10, 1], [11, 2], [12, 3], [13, 4], [14, 5]])
    np.testing.assert_allclose(fm.evaluate(p, "mean(close, 3)")[:, 0], [np.nan, np.nan, 11, 12, 13])
    np.testing.assert_allclose(fm.evaluate(p, "ref(close, 2)")[:, 1], [np.nan, np.nan, 1, 2, 3])
    np.testing.assert_allclose(fm.evaluate(p, "pct_change(close, 1)")[:, 1], [np.nan, 1.0, 0.5, 1 / 3, 0.25])
    np.testing.assert_allclose(fm.evaluate(p, "delta(close, 2)")[:, 0], [np.nan, np.nan, 2, 2, 2])
    np.testing.assert_allclose(fm.evaluate(p, "ts_rank(close, 3)")[:, 0], [np.nan, np.nan, 1, 1, 1])
    np.testing.assert_allclose(fm.evaluate(p, "slope(close, 3)")[:, 1], [np.nan, np.nan, 1, 1, 1])
    np.testing.assert_allclose(fm.evaluate(p, "std(close, 3)")[2:, 0], [1, 1, 1])
    np.testing.assert_allclose(fm.evaluate(p, "(close > 11) + 0")[:, 0], [0, 0, 1, 1, 1])
    np.testing.assert_allclose(fm.evaluate(p, "where(close > 11, close, -close)")[:, 0], [-10, -11, 12, 13, 14])


def test_suspended_days_are_skipped_not_treated_as_flat():
    # 第 1 只第 2 天停牌：它的 ref(close,1) 在第 3 天是第 1 天的收盘，不是空
    p = tiny_panel([[10, 1], [11, np.nan], [12, 3], [13, 4], [14, 5]])
    r = fm.evaluate(p, "ref(close, 1)")
    np.testing.assert_allclose(r[:, 1], [np.nan, np.nan, 1, 3, 4])
    np.testing.assert_allclose(fm.evaluate(p, "mean(close, 2)")[:, 1], [np.nan, np.nan, 2, 3.5, 4.5])
    assert np.isnan(fm.evaluate(p, "close")[1, 1])                       # 停牌那天没有值


def test_cross_section_ops_by_hand():
    close = np.array([[1.0, 2, 3, 4, 5, 6], [6, 5, 4, 3, 2, 1]])
    p = tiny_panel(close)
    np.testing.assert_allclose(fm.evaluate(p, "cs_rank(close)")[0], [0, 0.2, 0.4, 0.6, 0.8, 1.0])
    z = fm.evaluate(p, "cs_zscore(close)")[1]
    sd = np.std([6, 5, 4, 3, 2, 1], ddof=1)
    np.testing.assert_allclose(z, (np.array([6, 5, 4, 3, 2, 1]) - 3.5) / sd)
    np.testing.assert_allclose(fm.evaluate(p, "cs_demean(close)")[0], [-2.5, -1.5, -0.5, 0.5, 1.5, 2.5])
    few = tiny_panel([[1.0, 2, 3]])
    assert np.isnan(fm.evaluate(few, "cs_rank(close)")).all()           # 不到 5 只不排


@pytest.mark.parametrize("bad, why", [
    ("__import__('os').system('ls')", "只能调用"),
    ("close.__class__", "不支持的写法"),
    ("ref(close, 0)", "1 到"),
    ("ref(close, -1)", "1 到"),
    ("mean(close, 2.5)", "整数"),
    ("'abc'", "数字"),
    ("nonsense", "不认识的名字"),
    ("foo(close)", "不认识的函数"),
    ("3", "随股票和日期变化"),
    ("close / 0", "除数不能为 0"),
    ("x" * 700, "太长"),
    ("mean(close, {n})", "没给值"),
])
def test_formula_refuses(bad, why):
    p = tiny_panel([[10, 1], [11, 2], [12, 3]])
    with pytest.raises(ResearchError, match=why):
        fm.evaluate(p, bad)


def test_placeholders():
    assert fm.placeholders("-pct_change(close, {n}) / std(ret, {m})") == ["n", "m"]
    assert fm.fill_params("mean(close, {n})", {"n": 20}) == "mean(close, 20)"
    with pytest.raises(ResearchError, match="要是数"):
        fm.fill_params("mean(close, {n})", {"n": "20; import os"})
    assert fm.check("mean(close, {n}) - ref(close, 60)", {"n": 5})["longest_window"] == 60


def test_formula_never_reads_the_future():
    """把某天以后的数据改掉，那天及以前算出来的值一模一样（各种运算都在里面）。"""
    panel, _ = synthetic_panel(20, signal=0.0, seed=3)
    formula = ("cs_rank(-pct_change(close, 20)) + cs_zscore(volume / mean(volume, 60)) - ts_rank(close, 10) "
               "+ corr(close, volume, 15) + rsi(14) / 100 + atr(14) / close + slope(close, 20) + ema(ret, 5) "
               "+ skew(ret, 30) + where(close > highest(close, 30), 1, 0) + cs_demean(std(ret, 20))")
    full = fm.evaluate(panel, formula)
    cut = 600
    assert np.isfinite(full[:cut + 1]).mean() > 0.8                     # 比的是真算出来的数，不是一片空
    changed = Panel(panel.pool, panel.market, panel.symbols, panel.names, panel.lots, panel.dates,
                    panel.open.copy(), panel.high.copy(), panel.low.copy(), panel.close.copy(), panel.volume.copy(),
                    panel.factor, panel.up_open, panel.dn_open, panel.up_close, panel.dn_close)
    rng = np.random.default_rng(0)
    for name in ("open", "high", "low", "close", "volume"):
        getattr(changed, name)[cut + 1:] *= rng.uniform(0.5, 1.5, getattr(changed, name)[cut + 1:].shape)
    again = fm.evaluate(changed, formula)
    np.testing.assert_array_equal(full[:cut + 1], again[:cut + 1])
    assert not np.allclose(np.nan_to_num(full[cut + 1:]), np.nan_to_num(again[cut + 1:]))
    short = fm.evaluate(panel.slice(0, cut), formula)                   # 截短的面板，也一样
    np.testing.assert_array_equal(full[:cut + 1], short)


# ---------------------------------------------------------------- IC、t、分层 ----

def test_rank_ic_by_hand():
    score = np.array([[1.0, 2, 3, 4, 5, 6]] * 3)
    ret = np.array([[0.01, 0.02, 0.03, 0.04, 0.05, 0.06],
                    [0.06, 0.05, 0.04, 0.03, 0.02, 0.01],
                    [0.03, 0.01, 0.02, 0.06, 0.04, 0.05]])
    ic = fa.rank_ic(score, ret)
    # 第三天：收益的排名 [3,1,2,6,4,5]，差 [-2,1,1,-2,1,1]，1 - 6×12/(6×35) = 0.657143
    np.testing.assert_allclose(ic, [1.0, -1.0, 1 - 6 * 12 / 210])
    ret_nan = ret.copy()
    ret_nan[0, 5] = np.nan                                               # 少一只就按 5 只算
    assert fa.rank_ic(score, ret_nan)[0] == pytest.approx(1.0)


def test_newey_west_t_by_hand():
    # 平均 2.5；去均值 [-1.5,-0.5,0.5,1.5]，方差 5/4；滞后 1 的协方差 1.25/4，权重 2×(1-1/2)：总方差 1.5625
    assert fa.newey_west_t([1, 2, 3, 4], 1) == pytest.approx(2.5 / math.sqrt(1.5625 / 4))   # = 4.0
    assert fa.newey_west_t([1, 2, 3, 4], 0) == pytest.approx(2.5 / math.sqrt(1.25 / 4))
    assert fa.newey_west_t([1, np.nan, 3], 0) is None                                     # 少于 3 个


def test_forward_returns_by_hand():
    opens = np.array([[10.0], [11], [12], [13], [14], [15]])
    p = tiny_panel(opens, opens)
    r = fa.forward_returns(p, 2)
    np.testing.assert_allclose(r[:, 0], [13 / 11 - 1, 14 / 12 - 1, 15 / 13 - 1, np.nan, np.nan, np.nan])
    gap = opens.copy()
    gap[3] = np.nan                                                      # 第 3 天停牌
    r2 = fa.forward_returns(tiny_panel(gap, gap), 2)
    assert r2[0, 0] == pytest.approx(12 / 11 - 1)                       # 卖出那天停牌：按之前最后的价格
    assert np.isnan(r2[2, 0])                                            # 买入那天停牌：不算
    rc = fa.forward_returns(p, 1, "close")
    np.testing.assert_allclose(rc[:2, 0], [11 / 10 - 1, 12 / 11 - 1])


def test_layered_groups_and_turnover_by_hand():
    score = np.array([[1.0, 2, 3, 4], [4, 3, 2, 1], [4, 3, 1, 2]])
    ret = np.array([[0.01, 0.02, 0.03, 0.04], [0.04, 0.03, 0.02, 0.01], [0.0, 0.1, 0.2, 0.3]])
    rows = fa.layered(score, ret, horizon=1, groups=2, first=0)["rows"]
    assert [r["returns"] for r in rows] == [pytest.approx([0.015, 0.035]), pytest.approx([0.015, 0.035]),
                                           pytest.approx([0.25, 0.05])]
    assert [r["turnover"] for r in rows] == [[1.0, 1.0], [1.0, 1.0], [0.0, 0.0]]
    assert fa.assign_groups(np.array([5.0, np.nan, 1, 3]), 3).tolist() == [2, -1, 0, 1]


def test_planted_signal_is_found_and_noise_is_not():
    panel, score = synthetic_panel(60, signal=0.004, horizon=5, seed=11)
    res = fa.evaluate(panel, score, horizon=5, groups=5)
    s = res["summary"]
    assert s["ic_mean"] > 0.02 and s["t"] > 3
    assert res["groups"]["mean_return"][4] > res["groups"]["mean_return"][0]
    assert next(c for c in res["checks"] if c["id"] == "significance")["passed"] is True
    assert next(c for c in res["checks"] if c["id"] == "group_size")["passed"] is False      # 60 只分 5 层只有 12 只
    assert [d["horizon"] for d in res["decay"]] == [1, 2, 3, 5, 10, 20]
    assert any("策略是纪律" in n for n in res["notes"])

    noise = np.random.default_rng(99).normal(0, 1, score.shape)
    res2 = fa.evaluate(panel, noise, horizon=5, groups=5)
    assert abs(res2["summary"]["t"]) < 3
    assert next(c for c in res2["checks"] if c["id"] == "significance")["passed"] is False


def test_evaluate_refuses_bad_settings():
    panel, score = synthetic_panel(10, seed=2)
    with pytest.raises(ResearchError):
        fa.evaluate(panel, score, horizon=0)
    with pytest.raises(ResearchError):
        fa.evaluate(panel, score, groups=1)
    with pytest.raises(ResearchError, match="20 天"):
        fa.evaluate(panel.slice(0, 15), score[:16], horizon=5)


def test_snapshot_lists_names_by_score():
    panel, score = synthetic_panel(8, seed=4)
    snap = fa.snapshot(panel, score, "2019-06-03", horizon=5)
    assert snap["count"] == 8 and snap["rows"][0]["rank"] == 1.0 and snap["rows"][-1]["rank"] == 0.0
    vals = [r["value"] for r in snap["rows"]]
    assert vals == sorted(vals, reverse=True)


# ---------------------------------------------------------------- 服务和接口 ----

def test_factor_job_respects_holdout(tmp_path):
    from .test_research_warehouse import make_research, run_download
    r = make_research(tmp_path)
    codes = [f"{600000 + k:06d}" for k in range(12)]
    pool = run_download(r, symbols=codes, start="2016-01-01").result["pool"]
    spec = {"pool": pool, "formula": "-pct_change(close, {n})", "params": {"n": 20}, "horizon": 5, "groups": 3}
    out = r.start_signal(spec, "factor")
    job = r.jobs.get(out["job"]["id"])
    assert job.wait(30) and job.state == "done", job.error
    res = job.result
    assert res["settings"]["end"] == "2020-12-31" and res["holdout"] == {"set": False}
    assert res["spec"]["params"] == {"n": 20}

    r.holdouts.set(pool, "2020-01-01")
    job2 = r.jobs.get(r.start_signal(spec, "factor")["job"]["id"])
    assert job2.wait(30) and job2.state == "done", job2.error
    res2 = job2.result
    assert res2["settings"]["end"] < "2020-01-01"                       # 留出期的数据没进来
    assert any("留出期从 2020-01-01 起" in n for n in res2["notes"])
    assert res2["holdout"]["set"] and res2["holdout"]["pool_looks"] == 0
    # 收益算到样本的最后一天为止：最后 horizon+1 天没有之后的收益（不会借留出期的价格）
    assert res2["ic"]["dates"][-1] < "2019-12-31"

    with pytest.raises(ResearchError, match="没给值"):
        r.start_signal({"pool": pool, "formula": "-pct_change(close, {n})"}, "factor")
    with pytest.raises(ResearchError, match="没有这个股票池"):
        r.start_signal({"pool": "nope", "formula": "close"}, "factor")
    snap = r.snapshot(spec, "2018-06-01")
    assert snap["count"] == 12


def test_factor_routes(tmp_path):
    from fastapi.testclient import TestClient
    from .test_research_warehouse import FakeSource
    from stockagent.config import Settings
    from stockagent.server import registry
    from fastapi import FastAPI
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path, agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=False)
    app = FastAPI()
    registry.register_all(registry.Deps(app=app, settings=settings, store=None, ctx=None, profiles=None, brain=None,
                                        chat=None), [("research", "量化研究", "stockagent.server.research")])
    with TestClient(app) as client:
        ok = client.post("/api/research/factor/check", json={"formula": "mean(close, {n}) / close", "params": {"n": 5}})
        assert ok.status_code == 200 and ok.json()["longest_window"] == 5 and "cs_rank" in ok.json()["doc"]
        bad = client.post("/api/research/factor/check", json={"formula": "ref(close, -1)"})
        assert bad.status_code == 400 and "1 到" in bad.json()["detail"]
        none = client.post("/api/research/factor/evaluate", json={"spec": {"pool": "hs300", "formula": "close"}})
        assert none.status_code == 400 and "下载" in none.json()["detail"]
