"""笔记本里的入口 `q`（研究模块的 qapi.py）：import 时不做重活；数据不给留出期以后的；回测记成这个策略的一次运行
（标"笔记本"），数和研究页一样；自己给的打分表能回测、但只能存成「结果」；在留出期验证照样登记；成果库能存能读；
「在笔记本中打开」生成的 .ipynb 一格一格跑得通。不联网。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from stockagent.server.research import formula as formula_mod
from stockagent.server.research import qapi as q
from stockagent.server.research import specs
from stockagent.server.research.common import ResearchError, day_str

from .test_research_warehouse import make_research, run_download

ROOT = Path(__file__).resolve().parents[1]
REVERSAL = {"formula": "-pct_change(close, {n})", "params": {"n": 20}}


@pytest.fixture
def qenv(tmp_path, monkeypatch):
    """一个下载好 8 只、最后 250 天设成留出期的数据目录；q 指向它。"""
    r = make_research(tmp_path)
    codes = [f"{600000 + k:06d}" for k in range(8)]
    pool = run_download(r, symbols=codes, start="2016-01-01").result["pool"]
    start = day_str(r.warehouse.panel(pool).dates[-250])
    r.set_holdout(pool, start, "最后一年不看")
    r.close()
    monkeypatch.setenv("STOCKAGENT_DATA_DIR", str(tmp_path))
    q._reset()
    yield pool, start
    q._reset()


def test_import_is_light_and_needs_the_data_dir(monkeypatch):
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import stockagent.server.research.qapi; "
            "heavy = ('numpy', 'pandas', 'fastapi', 'stockagent.config', 'stockagent.server.research.service'); "
            "print(','.join(m for m in heavy if m in sys.modules))")
    env = {k: v for k, v in os.environ.items() if k != "STOCKAGENT_DATA_DIR"}
    out = subprocess.run([sys.executable, "-I", "-c", code, str(ROOT)], capture_output=True, text=True, timeout=120, env=env)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == ""                      # import 时没有拉进 numpy、pandas、服务和配置
    monkeypatch.delenv("STOCKAGENT_DATA_DIR", raising=False)
    q._reset()
    with pytest.raises(RuntimeError, match="STOCKAGENT_DATA_DIR"):
        q.pools()


def test_data_stops_before_the_holdout(qenv):
    pool, start = qenv
    bars = q.data(pool=pool)
    panel, _ = q._r().sample(pool)
    assert day_str(bars.close.index[-1]) < start and any("留出期从" in n for n in bars.notes)
    assert bars.close.shape == (len(panel.dates), 8) and bars.market == "CN" and bars.annualization == 244
    assert np.array_equal(bars.close.to_numpy(), panel.close, equal_nan=True)
    assert np.allclose(bars.raw_close.to_numpy() * bars.factor.to_numpy(), bars.close.to_numpy(), equal_nan=True)
    long = bars.long()
    assert list(long.columns) == ["date", "symbol", "open", "high", "low", "close", "volume"]
    assert len(long) == int(np.isfinite(panel.close).sum())
    one = q.data(pool=pool, symbols=["600003"], start="2018-01-01", end="2019-06-30")
    assert list(one.close.columns) == ["600003.SH"]
    assert day_str(one.close.index[0]) >= "2018-01-01" and day_str(one.close.index[-1]) <= "2019-06-30"
    # 直接给代码：它们在设了留出期的池里，照样只给留出期以前的
    loose = q.data(symbols=["600001", "600002"])
    assert day_str(loose.close.index[-1]) < start and any(pool in n for n in loose.notes)
    same = bars.close[["600001.SH", "600002.SH"]].loc[loose.close.index]
    assert np.array_equal(loose.close.to_numpy(), same.to_numpy(), equal_nan=True)
    listed = q.pools()
    assert list(listed["id"]) == [pool] and listed["holdout"][0] == start and listed["members"][0] == 8
    with pytest.raises(ResearchError, match="要给 pool"):
        q.data()
    with pytest.raises(ResearchError, match="这个股票池里没有"):
        q.data(pool=pool, symbols=["600999"])
    with pytest.raises(ResearchError, match="没有这个股票池"):
        q.data(pool="nope")
    with pytest.raises(ResearchError, match="以后没有数据"):
        q.data(pool=pool, start="2030-01-01")


def test_backtest_is_a_notebook_run_of_the_strategy(qenv):
    pool, start = qenv
    body = {"pool": pool, "signal": dict(REVERSAL), "hold": 3, "rebalance": 10}
    rv = q.backtest(pool=pool, formula=REVERSAL["formula"], params=REVERSAL["params"], hold=3, rebalance=10)
    r = q._r()
    spec = specs.backtest_spec(body)
    direct = r.run_backtest(None, spec)                              # 研究页走的就是这一条
    assert rv.result["summary"]["strategy"]["sharpe"] == pytest.approx(direct["summary"]["strategy"]["sharpe"], abs=1e-9)
    assert rv.kind == "backtest" and rv.place == "notebook"
    row = r.runs.get(rv.id, with_result=False)
    assert row["place"] == "notebook" and row["strategy_key"] == specs.strategy_key(spec) and row["code"] == REVERSAL["formula"]
    assert day_str(rv.equity.index[-1]) < start and list(rv.equity.columns) == ["strategy", "buy_hold", "equal_weight"]
    assert len(rv.trades) > 0 and len(rv.orders) > 0
    assert "sharpe" in rv.summary.columns and rv.summary.index[0] == "策略" and len(rv.summary) == 3
    text = repr(rv)
    assert all(w in text for w in ("夏普", "买入持有", "试过", "笔记本", "样本内：留出期", "策略是纪律，不是预测"))
    again = q.backtest(body)                                         # 规格写法；同一组参数不多算一组
    assert again.result["tries"] == rv.result["tries"] == 1
    assert q.run(rv.id).result["summary"] == rv.result["summary"]
    from stockagent import program                             # 是哪个程序算的：显示出来多一行（2026-12-26）
    assert program.info()["version"] in rv.program and rv.program == q.run(rv.id).program
    assert f"\n程序：{rv.program}\n" in repr(rv)
    listed = q.runs()
    assert {rv.id, again.id} <= set(listed["id"]) and set(listed["place"]) == {"笔记本"}
    with pytest.raises(ResearchError, match="编号不对"):
        q.run("../x")
    with pytest.raises(ResearchError, match="没有运行"):
        q.run("abcdef")
    with pytest.raises(ResearchError, match="要给 formula"):
        q.backtest(pool=pool, hold=3)


def test_factor_run(qenv):
    pool, _ = qenv
    rv = q.factor("-pct_change(close, 20)", pool=pool, horizon=5)
    assert rv.kind == "factor" and rv.summary["ic_mean"][0] == rv.result["summary"]["ic_mean"]
    assert list(rv.ic.columns) == ["ic", "cumulative"] and "long_short" in rv.groups.columns
    assert "平均 IC" in repr(rv)
    with pytest.raises(AttributeError, match="没有净值"):
        rv.equity


def test_score_table_backtest(qenv):
    pool, _ = qenv
    panel, _ = q._r().sample(pool)
    raw = formula_mod.evaluate(panel, "-pct_change(close, 20)", {})
    table = pd.DataFrame(raw, index=pd.DatetimeIndex(panel.dates), columns=panel.symbols)
    rv = q.backtest(pool=pool, score=table, name="反转", hold=3, rebalance=10)
    ref = q.backtest(pool=pool, formula="-pct_change(close, 20)", hold=3, rebalance=10)
    assert rv.result["summary"]["strategy"]["sharpe"] == pytest.approx(ref.result["summary"]["strategy"]["sharpe"], abs=1e-12)
    assert any("没法查偷看未来" in n for n in rv.notes)
    assert rv.spec["signal"]["source"] == q.TABLE_SOURCE
    assert rv.result["settings"]["signal"]["text"] == "笔记本里给的打分表「反转」"
    other = q.backtest(pool=pool, score=table, name="反转", hold=4, rebalance=10)   # 同一个名字算同一个策略
    assert other.result["tries"] == 2 and any("一共试过 2 组参数" in n for n in other.result["notes"])
    saved = q.library.save("打分表的一次回测", run=rv.id)                          # 只能钉住这次运行
    assert saved["saved"] and saved["item"]["kind"] == "result"
    with pytest.raises(ResearchError, match="只能存成「结果」"):
        q.library.save("打分表当策略", run=rv.id, kind="strategy")
    with pytest.raises(ResearchError, match="DataFrame"):
        q.backtest(pool=pool, score=raw, hold=3)
    with pytest.raises(ResearchError, match="一个都不是"):
        q.backtest(pool=pool, score=table.rename(columns=lambda c: c[:6]), hold=3)
    part = q.backtest(pool=pool, score=table.iloc[300:, :6].copy(), hold=3, rebalance=10)  # 对不上的格子是 NaN
    assert part.result["equity"]["dates"][0] >= day_str(table.index[300])


CODE = '''def score(bars, params):
    return -bars.close.pct_change(params["n"], fill_method=None)
'''


def test_python_code_from_the_notebook(qenv):
    """规格里的 Python 代码在内核这个进程里跑（pycode.LocalRuntime），照样查偷看未来、出错指到行、记成笔记本的运行。"""
    pool, _ = qenv
    rv = q.backtest(pool=pool, code=CODE, params={"n": 20}, hold=3, rebalance=10)
    ref = q.backtest(pool=pool, formula=REVERSAL["formula"], params=REVERSAL["params"], hold=3, rebalance=10)
    assert rv.result["summary"]["strategy"]["sharpe"] == pytest.approx(ref.result["summary"]["strategy"]["sharpe"], abs=1e-9)
    assert rv.result["lookahead"]["ok"] and rv.place == "notebook"
    row = q._r().runs.get(rv.id, with_result=False)
    assert row["code"] == CODE and row["title"] == "笔记本：Python 代码 score()（打分），持有 3 只"
    fac = q.factor(code=CODE, pool=pool, params={"n": 20})
    assert fac.kind == "factor" and fac.result["lookahead"]["ok"]
    peek = q.factor(code="def score(bars, params):\n    return bars.close.shift(-1)\n", pool=pool)
    assert peek.result["lookahead"]["ok"] is False and peek.notes[0].startswith("Python 代码没过偷看未来的检查")
    with pytest.raises(ResearchError, match="第 2 行出错：ZeroDivisionError"):
        q.factor(code="def score(bars, params):\n    return 1 / 0\n", pool=pool)


def test_validate_is_logged_like_the_page(qenv):
    pool, start = qenv
    spec = {"pool": pool, "signal": dict(REVERSAL), "hold": 3, "rebalance": 10}
    with pytest.raises(ResearchError, match="为了什么"):
        q.validate(spec, purpose=" ")
    first = q.validate(spec, purpose="参数定了，看一次")
    assert first.kind == "holdout" and first.result["look"]["recorded"] and first.result["look"]["number"] == 1
    assert first.result["equity"]["dates"][0] >= start and "样本外：这是这个股票池第 1 次看留出期" in repr(first)
    again = q.validate(spec, purpose="再看一眼")
    assert not again.result["look"]["recorded"] and again.result["look"]["number"] == 1
    fac = q.validate({"pool": pool, "formula": "-pct_change(close, 20)"}, purpose="因子也看一次", kind="factor")
    assert fac.result["look"]["number"] == 2 and fac.result["summary"]["ic_mean"] is not None
    assert q._r().holdouts.counts(pool)["pool_looks"] == 2


def test_library_from_the_notebook(qenv):
    pool, start = qenv
    out = q.library.save("反转因子", spec={"pool": pool, "formula": "-pct_change(close, 20)"}, kind="factor", note="笔记本里存的")
    assert out["saved"], out
    listed = q.library.list()
    assert list(listed["name"]) == ["反转因子"] and bool(listed["check"][0]) is True
    v = q.library.read("反转因子")
    stored = q._r().library.values(out["item"]["id"])
    assert np.array_equal(v.to_numpy(), stored["score"], equal_nan=True) and day_str(v.index[-1]) < start
    assert v.attrs["check"]["ok"] is True and v.attrs["kind"] == "factor" and v.attrs["data"]["last"] < start
    sub = q.library.read("反转因子", start="2018-01-01", end="2018-12-31", symbols=["600001.SH"])
    assert list(sub.columns) == ["600001.SH"] and day_str(sub.index[0]) >= "2018-01-01" and day_str(sub.index[-1]) <= "2018-12-31"
    bt = q.backtest(pool=pool, formula="-pct_change(close, 20)", hold=3, rebalance=10)
    st = q.library.save("反转组合", run=bt.id)
    assert st["saved"] and st["item"]["kind"] == "strategy"
    w = q.library.read("反转组合")
    assert len(w) > 20 and np.allclose(w.sum(axis=1), 1.0)            # 每个调仓日的目标权重加起来是 1
    assert q.library.read("反转组合", value="score").shape == v.shape
    pinned = q.library.save("一次回测", run=bt.id, kind="result")
    assert q.library.read("一次回测").attrs["run"] == bt.id
    assert pinned["saved"]
    with pytest.raises(ResearchError, match="没有叫「不存在」的"):
        q.library.read("不存在")
    with pytest.raises(ResearchError, match="只有"):
        q.library.read("反转因子", value="weights")


def _run_cells(nb: dict) -> dict:
    """照运行环境的内核那样：q 已经 import 好，一格一格跑。"""
    ns = {"q": q}
    for cell in nb["cells"]:
        assert isinstance(cell["source"], str) and cell["metadata"] == {}
        if cell["cell_type"] == "code":
            assert cell["outputs"] == [] and cell["execution_count"] is None
            exec(compile(cell["source"], f"<{cell['id']}>", "exec"), ns)
    return ns


def test_open_in_notebook(qenv, tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from stockagent.config import Settings
    from stockagent.server import registry
    pool, _ = qenv
    rv = q.backtest(pool=pool, formula="-pct_change(close, 20)", hold=3, rebalance=10)
    fac = q.factor("-pct_change(close, 20)", pool=pool)
    item = q.library.save("反转因子", spec={"pool": pool, "formula": "-pct_change(close, 20)"}, kind="factor")["item"]
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path, agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=False)
    app = FastAPI()
    registry.register_all(registry.Deps(app=app, settings=settings, store=None, ctx=None, profiles=None, brain=None,
                                        chat=None), [("research", "量化研究", "stockagent.server.research")])
    with TestClient(app) as client:
        for run_id, var in ((rv.id, "r"), (fac.id, "r")):
            got = client.get(f"/api/research/runs/{run_id}/notebook").json()
            nb = got["notebook"]
            assert nb["nbformat"] == 4 and nb["nbformat_minor"] == 5 and nb["metadata"]["kanpan"]["run"] == run_id
            assert got["name"] == nb["metadata"]["kanpan"]["name"] and run_id in got["name"]
            assert len({c["id"] for c in nb["cells"]}) == len(nb["cells"])
            json.loads(json.dumps(nb, ensure_ascii=False))
            assert _run_cells(nb)[var].id == run_id
        got = client.get(f"/api/research/library/{item['id']}/notebook").json()
        assert _run_cells(got["notebook"])["v"].attrs["name"] == "反转因子"
        assert client.get("/api/research/runs/0123abcd/notebook").status_code == 404
        assert client.get("/api/research/runs/zz/notebook").status_code == 400
        assert client.get("/api/research/library/nope/notebook").status_code == 400
