"""研究模块的模型：岭回归、逻辑回归的手算例子，滚动向前的训练日程，不看未来，能学到埋进去的信号。不联网。"""

from __future__ import annotations

import math
from datetime import date

import numpy as np
import pytest

from stockagent.server.research import factor as factor_mod
from stockagent.server.research import model as model_mod
from stockagent.server.research import specs
from stockagent.server.research.common import ResearchError
from stockagent.server.research.formula import cs_rank
from stockagent.server.research.synthetic import synthetic_panel


# ---------------------------------------------------------------- 两种回归 ----

def test_ridge_by_hand():
    # x = -1, 0, 1；y = -1, 0, 2。x 的均值是 0，所以截距 = y 的均值 = 1/3；
    # 斜率 w 满足 (Σx²/n + λ) w = Σxy/n，即 (2/3 + λ) w = 1：λ=0 时 1.5，λ=1/3 时 1。
    x = np.array([[-1.0], [0.0], [1.0]])
    y = np.array([-1.0, 0.0, 2.0])
    b, w = model_mod.fit_ridge(x, y, 0.0)
    assert b == pytest.approx(1 / 3) and w == pytest.approx(1.5)
    b, w = model_mod.fit_ridge(x, y, 1 / 3)
    assert b == pytest.approx(1 / 3) and w == pytest.approx(1.0)


def test_logistic_by_hand():
    # x=+1 的四个里三个是 1，x=-1 的四个里一个是 1：σ(b+w)=3/4，σ(b-w)=1/4，所以 b=0，w=ln3。
    x = np.array([[1.0]] * 4 + [[-1.0]] * 4)
    y = np.array([1, 1, 1, 0, 1, 0, 0, 0], dtype=float)
    (b, w), ok = model_mod.fit_logistic(x, y, 0.0)
    assert ok and b == pytest.approx(0.0, abs=1e-9) and w == pytest.approx(math.log(3), abs=1e-9)
    # 加了正则：解满足"平均的 (p − y) = 0，平均的 x(p − y) + λw = 0"（截距不罚）
    lam = 0.1
    (b, w), ok = model_mod.fit_logistic(x, y, lam)
    p = 1 / (1 + np.exp(-(b + w * x[:, 0])))
    assert ok and np.mean(p - y) == pytest.approx(0.0, abs=1e-10)
    assert np.mean(x[:, 0] * (p - y)) + lam * w == pytest.approx(0.0, abs=1e-10)
    assert 0 < w < math.log(3)


# ---------------------------------------------------------------- 训练日程 ----

def _schedule_data(t_len=12, n=20):
    row = np.linspace(-0.5, 0.5, n)                       # 每行的和是 0
    x = np.tile(row, (t_len, 1))[:, :, None]
    y = np.tile(row * -1.0, (t_len, 1))                   # 第 3 行起 y = -x
    y[:3] = 2 * row                                       # 第 0~2 行 y = 2x
    return x, y


def test_rolling_schedule_by_hand():
    # lag=2、train_days=3、每 4 天训练：第一次在第 0+2+3-1=4 行，用第 0~2 行（y=2x，所以 w=2）；
    # 第二次在第 8 行，用第 4~6 行（y=-x，w=-1）。第 3 行（y=-x）的收益在第 4 行还不知道，混进来的话 w 就不是 2 了。
    x, y = _schedule_data()
    out = model_mod.walk_forward(x, y, kind="ridge", window="rolling", train_days=3, retrain_every=4, l2=0.0, lag=2)
    assert out["first"] == 4
    assert [(r["index"], r["from"], r["to"]) for r in out["refits"]] == [(4, 0, 2), (8, 4, 6)]
    assert out["refits"][0]["weights"][0] == pytest.approx(2.0) and out["refits"][1]["weights"][0] == pytest.approx(-1.0)
    s = out["score"]
    assert np.isnan(s[:4]).all()
    assert np.allclose(s[4:8], 2 * x[4:8, :, 0]) and np.allclose(s[8:], -x[8:, :, 0])


def test_expanding_schedule_by_hand():
    # 第 8 行用第 0~6 行：3 行 y=2x、4 行 y=-x，每行 Σx² 一样，所以 w = (3×2 − 4×1) / 7 = 2/7。
    x, y = _schedule_data()
    out = model_mod.walk_forward(x, y, kind="ridge", window="expanding", train_days=3, retrain_every=4, l2=0.0, lag=2)
    assert [(r["from"], r["to"]) for r in out["refits"]] == [(0, 2), (0, 6)]
    assert out["refits"][1]["weights"][0] == pytest.approx(2 / 7)


def test_too_few_days_and_bad_kinds():
    x, y = _schedule_data()
    with pytest.raises(ResearchError, match="数据不够训练"):
        model_mod.walk_forward(x, y, train_days=20, lag=2)
    with pytest.raises(ResearchError, match="模型只能是"):
        model_mod.walk_forward(x, y, kind="tree")
    with pytest.raises(ResearchError, match="窗口只能是"):
        model_mod.walk_forward(x, y, window="all")


# ---------------------------------------------------------------- 不看未来 ----

def _spec(**kw) -> dict:
    body = {"pool": "p", "features": ["-pct_change(close, {n})", "cs_rank(volume)", "std(ret, 10)"], "params": {"n": 5},
            "train_days": 120, "retrain_every": 15, "horizon": 3}
    body.update(kw)
    return specs.model_spec(body)


@pytest.mark.parametrize("kind,window", [("ridge", "rolling"), ("ridge", "expanding"), ("logistic", "rolling"),
                                         ("logistic", "expanding")])
def test_scores_do_not_look_ahead(kind, window):
    panel, _ = synthetic_panel(14, date(2018, 1, 1), date(2019, 12, 31), seed=3)
    spec = _spec(model=kind, window=window)
    base = model_mod.run(panel, spec)["score"]
    cut = 380
    changed = panel.slice(0, len(panel.dates) - 1)
    rng = np.random.default_rng(9)
    for name in ("open", "high", "low", "close", "volume"):
        arr = getattr(changed, name).copy()
        arr[cut + 1:] *= rng.uniform(0.5, 1.5, arr[cut + 1:].shape)
        setattr(changed, name, arr)
    other = model_mod.run(changed, spec)["score"]
    short = model_mod.run(panel.slice(0, cut), spec)["score"]
    assert np.isfinite(base[:cut + 1]).sum() > 1000
    np.testing.assert_array_equal(base[:cut + 1], other[:cut + 1])
    np.testing.assert_array_equal(base[:cut + 1], short)
    assert not np.array_equal(base[cut + 30:], other[cut + 30:], equal_nan=True)


# ---------------------------------------------------------------- 学得到、学不到 ----

def _planted(signal: float, seed: int = 5):
    panel, planted = synthetic_panel(40, date(2016, 1, 1), date(2020, 12, 31), signal=signal, horizon=5, seed=seed)
    good = cs_rank(planted) - 0.5
    noise = cs_rank(np.random.default_rng(seed + 100).normal(size=planted.shape)) - 0.5
    return panel, np.stack([good, noise], axis=2)


@pytest.mark.parametrize("kind", ["ridge", "logistic"])
def test_model_learns_planted_signal_out_of_sample(kind):
    panel, x = _planted(0.004)
    y = model_mod.targets(panel, 5, "next_open", kind)
    rank = model_mod.targets(panel, 5, "next_open", "ridge")
    out = model_mod.walk_forward(x, y, kind=kind, train_days=250, retrain_every=20, l2=0.01, lag=6, rank_target=rank)
    w = np.array([r["weights"] for r in out["refits"]])
    assert (w[:, 0] > 0).all() and np.abs(w[:, 0]).mean() > 5 * np.abs(w[:, 1]).mean()
    ic = factor_mod.rank_ic(out["score"], factor_mod.forward_returns(panel, 5))
    assert np.nanmean(ic[out["first"]:]) > 0.05


def test_model_on_noise_finds_nothing():
    panel, x = _planted(0.0)
    y = model_mod.targets(panel, 5, "next_open", "ridge")
    out = model_mod.walk_forward(x, y, kind="ridge", train_days=250, retrain_every=20, l2=0.01, lag=6, rank_target=y)
    ic = factor_mod.rank_ic(out["score"], factor_mod.forward_returns(panel, 5))
    oos = ic[out["first"]:]
    t = factor_mod.newey_west_t(oos, 4)
    assert abs(t) < 3
    train = np.mean([r["train_ic"] for r in out["refits"]])
    assert train > np.nanmean(oos)                          # 训练期内总是看起来好一点


# ---------------------------------------------------------------- 规格 ----

def test_model_spec_defaults_and_refusals():
    s = _spec()
    assert s["kind"] == "model" and s["model"] == "ridge" and s["window"] == "rolling" and s["l2"] == 0.01
    assert specs.signal_spec({"pool": "p", "features": ["close"]})["kind"] == "model"
    assert specs.signal_spec({"pool": "p", "formula": "close"})["kind"] == "factor"
    for body, words in [({"features": []}, "至少要有一个特征"), ({"features": ["close"] * 2}, "重复"),
                        ({"features": [f"ref(close,{i})" for i in range(1, 12)]}, "最多"),
                        ({"features": ["close"], "model": "tree"}, "模型只能是"),
                        ({"features": ["close"], "train_days": 10}, "训练用的天数"),
                        ({"features": ["mean(close,{n})"]}, "没给值"), ({"kind": "x"}, "只能来自")]:
        with pytest.raises(ResearchError, match=words):
            specs.signal_spec(dict({"pool": "p"}, **body))
    # 区间不算进规格的摘要；别的设置都算
    assert specs.spec_key(_spec(start="2018-01-01")) == specs.spec_key(_spec())
    assert specs.spec_key(_spec(l2=0.1)) != specs.spec_key(_spec())


# ---------------------------------------------------------------- 服务和接口 ----

def test_model_job_through_service(tmp_path):
    from .test_research_warehouse import make_research, run_download
    r = make_research(tmp_path)
    codes = [f"{600000 + k:06d}" for k in range(12)]
    pool = run_download(r, symbols=codes, start="2016-01-01").result["pool"]
    body = {"pool": pool, "features": ["-pct_change(close, 20)", "std(ret, 20)"], "train_days": 250,
            "retrain_every": 20, "model": "logistic"}
    job = r.jobs.get(r.start_signal(body, "model")["job"]["id"])
    assert job.wait(60) and job.state == "done", job.error
    res = job.result
    m = res["model"]
    assert m["kind"] == "logistic" and len(m["refits"]) >= 10 and m["train_ic"] is not None
    assert res["settings"]["start"] >= m["refits"][0]["date"]          # 评估从第一次训练以后算起
    assert any("样本外" in t for t in m["explain"])
    snap = r.snapshot(dict(body, kind="model"), "2019-06-03")
    assert snap["count"] == 12
