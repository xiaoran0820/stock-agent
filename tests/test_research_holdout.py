"""研究模块的留出期：设起点的规矩、平时的计算碰不到它、单独去看时每看一次都登记（同样的东西再看不重复记）、
留出期以前的对比和平时的回测一致、经接口走一遍。不联网。"""

from __future__ import annotations

import pytest

from stockagent.server.research import specs
from stockagent.server.research.common import CONCLUSION, DISCLAIMER, ResearchError, day_str
from stockagent.server.research.service import NO_HOLDOUT_NOTE

from .test_research_warehouse import FakeSource, make_research, run_download


def setup(tmp_path):
    r = make_research(tmp_path)
    codes = [f"{600000 + k:06d}" for k in range(8)]
    pool = run_download(r, symbols=codes, start="2016-01-01").result["pool"]
    return r, pool


def base(pool: str, **kw) -> dict:
    return dict({"pool": pool, "signal": {"formula": "-pct_change(close, {n})", "params": {"n": 20}}, "hold": 3,
                 "rebalance": 10}, **kw)


def validate(r, body):
    job = r.jobs.get(r.start_validate(body)["job"]["id"])
    assert job.wait(60) and job.state == "done", job.error
    return job.result


def test_setting_the_holdout(tmp_path):
    r, pool = setup(tmp_path)
    panel = r.warehouse.panel(pool)
    with pytest.raises(ResearchError, match="至少要留 60 天"):
        r.set_holdout(pool, day_str(panel.dates[-10]))
    with pytest.raises(ResearchError, match="至少要留 250 个交易日"):
        r.set_holdout(pool, day_str(panel.dates[100]))
    with pytest.raises(ResearchError, match="还没设留出期"):
        r.start_validate({"spec": base(pool), "purpose": "看看"})
    # 没设留出期：说明里写明是样本内；同一个策略换参数再试，写明一共试了几组（放在纪律那两句前面）
    res = r.run_backtest(None, specs.backtest_spec(base(pool)))
    assert NO_HOLDOUT_NOTE in res["notes"] and res["tries"] == 1 and not any("一共试过" in n for n in res["notes"])
    res = r.run_backtest(None, specs.backtest_spec(base(pool, hold=4)))
    assert res["tries"] == 2 and res["notes"][-3].startswith("这个策略在这个股票池上一共试过 2 组参数")
    assert res["notes"][-2:] == [DISCLAIMER, CONCLUSION]
    start = day_str(panel.dates[-250])
    info = r.set_holdout(pool, start, "最后一年不看")
    assert info["holdout"]["start"] == start and info["holdout"]["history"][0]["reason"] == "最后一年不看"
    assert info["data"]["last"] == day_str(panel.dates[-1]) and info["looks"] == []
    # 平时的回测只用留出期以前的数据，并且写明
    res = r.run_backtest(None, specs.backtest_spec(base(pool)))
    assert res["equity"]["dates"][-1] < start and any(n.startswith("样本内：留出期从") for n in res["notes"])
    assert NO_HOLDOUT_NOTE not in res["notes"]
    assert res["holdout"]["set"] and res["holdout"]["pool_looks"] == 0
    # 改起点也记下来
    moved = r.set_holdout(pool, day_str(panel.dates[-300]), "往前挪")
    assert [h["reason"] for h in moved["holdout"]["history"]] == ["最后一年不看", "往前挪"]
    assert r.holdouts.counts(pool)["changes"] == 1
    r.close()


def test_each_look_is_recorded_once(tmp_path):
    r, pool = setup(tmp_path)
    panel = r.warehouse.panel(pool)
    start = day_str(panel.dates[-250])
    r.set_holdout(pool, start)
    with pytest.raises(ResearchError, match="为了什么"):
        r.start_validate({"spec": base(pool), "purpose": "  "})
    first = r.start_validate({"spec": base(pool), "purpose": "参数定了，看一次"})
    assert first["before"]["pool_looks"] == 0
    job = r.jobs.get(first["job"]["id"])
    assert job.wait(60) and job.state == "done", job.error
    res = job.result
    assert res["equity"]["dates"][0] >= start                           # 报告只覆盖留出期
    assert res["look"]["recorded"] and res["look"]["number"] == 1
    assert res["holdout"]["pool_looks"] == 1 and res["holdout"]["spec_looks"] == 1
    s = res["look"]["summary"]
    assert s["buy_hold_return"] == res["summary"]["buy_hold"]["total_return"] and s["data_end"] == day_str(panel.dates[-1])
    assert any("第 1 次看留出期" in n for n in res["notes"]) and any("同期买入持有" in n for n in res["notes"])
    # 留出期以前的夏普和平时的回测一样（打分只用当天及以前的数据，截一段就等于在那一段上算）
    ins = r.run_backtest(None, specs.backtest_spec(base(pool)))
    assert s["sharpe_insample"] == pytest.approx(ins["summary"]["strategy"]["sharpe"], abs=1e-3)
    # 同一组参数、同样的数据再看：结果一样，不另记
    again = validate(r, {"spec": base(pool), "purpose": "再看一眼"})
    assert not again["look"]["recorded"] and again["look"]["number"] == 1
    assert again["look"]["summary"]["sharpe"] == s["sharpe"] and r.holdouts.counts(pool)["pool_looks"] == 1
    # 换一组参数再看：记第 2 次
    other = validate(r, {"spec": base(pool, hold=4), "purpose": "换了持有只数"})
    assert other["look"]["recorded"] and other["look"]["number"] == 2 and other["holdout"]["spec_looks"] == 1
    assert [x["purpose"] for x in r.holdout_info(pool)["looks"]] == ["换了持有只数", "参数定了，看一次"]
    # 稳健性检查读到这一次
    assert r.last_look(specs.backtest_spec(base(pool)))["number"] == 1
    r.close()


def test_factor_on_holdout(tmp_path):
    r, pool = setup(tmp_path)
    panel = r.warehouse.panel(pool)
    start = day_str(panel.dates[-250])
    r.set_holdout(pool, start)
    res = validate(r, {"kind": "factor", "spec": {"pool": pool, "formula": "-pct_change(close, 20)"}, "purpose": "因子看一次"})
    assert res["ic"]["dates"][0] >= start and res["look"]["summary"]["ic_mean"] == res["summary"]["ic_mean"]
    assert res["look"]["summary"]["ic_mean_insample"] is not None
    assert r.holdout_info(pool)["looks"][0]["kind"] == "factor"
    with pytest.raises(ResearchError, match="能在留出期验证的"):
        r.start_validate({"kind": "allocation", "spec": {"pool": pool}, "purpose": "x"})
    r.close()


def test_holdout_routes(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from stockagent.config import Settings
    from stockagent.server import registry
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path, agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=False)
    app = FastAPI()
    registry.register_all(registry.Deps(app=app, settings=settings, store=None, ctx=None, profiles=None, brain=None,
                                        chat=None), [("research", "量化研究", "stockagent.server.research")])
    r = app.state.research
    r.warehouse.fetch, r.warehouse.pause, r.warehouse.retry_waits = FakeSource(), 0.0, (0.0,)
    r.warehouse.quotes = lambda syms: {}
    with TestClient(app) as client:
        out = client.post("/api/research/pools/download", json={"symbols": ["600000", "600001", "600002", "600003",
                                                                             "600004", "600005"], "start": "2016-01-01"}).json()
        assert r.jobs.get(out["job"]["id"]).wait(20)
        pool = out["pool"]["id"]
        assert client.get(f"/api/research/holdouts/{pool}").json()["holdout"] is None
        bad = client.post(f"/api/research/holdouts/{pool}", json={"start": "2020-12-01"})
        assert bad.status_code == 400 and "60 天" in bad.json()["detail"]
        ok = client.post(f"/api/research/holdouts/{pool}", json={"start": "2020-01-02", "reason": "2020 年不看"}).json()
        assert ok["holdout"]["start"] == "2020-01-02"
        assert client.post("/api/research/validate", json={"spec": base(pool), "purpose": ""}).status_code == 400
        jid = client.post("/api/research/validate", json={"spec": base(pool), "purpose": "看一次"}).json()["job"]["id"]
        assert r.jobs.get(jid).wait(60)
        view = client.get(f"/api/research/jobs/{jid}").json()
        assert view["state"] == "done", view
        assert view["result"]["look"]["number"] == 1
        looks = client.get(f"/api/research/holdouts/{pool}").json()["looks"]
        assert len(looks) == 1 and looks[0]["purpose"] == "看一次"
