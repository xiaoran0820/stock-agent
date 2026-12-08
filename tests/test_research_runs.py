"""研究模块的运行记录：做完的任务记成一次运行（规格、代码、数据指纹、摘要），重启以后还在、能导出；
数据指纹跟着数据变；多了删最旧的，成果库引用着的不删；失败的任务不记。不联网。"""

from __future__ import annotations

import numpy as np
import pytest

from stockagent.server.research.common import ResearchError
from stockagent.server.research.runs import Runs, fingerprint
from stockagent.server.research.service import Research

from .test_research_warehouse import FakeSource, make_research, run_download


def test_backtest_is_recorded_and_survives_restart(tmp_path):
    r = make_research(tmp_path)
    codes = [f"{600000 + k:06d}" for k in range(6)]
    pool = run_download(r, symbols=codes, start="2016-01-01").result["pool"]
    body = {"pool": pool, "signal": {"formula": "-pct_change(close, {n})", "params": {"n": 20}}, "hold": 3, "rebalance": 10}
    job = r.jobs.get(r.start_backtest(body)["job"]["id"])
    assert job.wait(60) and job.state == "done", job.error
    runs = r.runs.list()
    assert len(runs) == 1
    run = runs[0]
    assert run["id"] == job.id and run["kind"] == "backtest" and run["place"] == "local" and run["pool"] == pool
    assert run["code"] == "-pct_change(close, {n})" and run["spec"]["hold"] == 3
    assert run["summary"]["sharpe"] == job.result["summary"]["strategy"]["sharpe"]
    assert run["data"] == job.result["data"] and len(run["data"]["digest"]) == 16 and run["data"]["symbols"] == 6
    assert run["strategy_key"]
    r.close()
    # 重启以后：任务没了，运行记录还在，能导出
    again = Research(tmp_path, fetch=FakeSource(), quotes=lambda syms: {}, pause=0.0, retry_waits=(0.0,))
    assert again.jobs.get(job.id) is None
    kept = again.runs.get(job.id)
    assert kept["result"]["summary"] == job.result["summary"]
    text, name = again.export_job(job.id, "equity")
    assert text.splitlines()[0] == "date,strategy,buy_hold,equal_weight" and name.startswith("backtest-")
    again.close()


def test_failed_job_is_not_recorded(tmp_path):
    r = make_research(tmp_path)
    codes = [f"{600000 + k:06d}" for k in range(6)]
    pool = run_download(r, symbols=codes, start="2020-06-01").result["pool"]
    body = {"pool": pool, "signal": {"formula": "-pct_change(close, {n})", "params": {"n": 20}}, "hold": 3, "rebalance": 250}
    job = r.jobs.get(r.start_backtest(body)["job"]["id"])
    assert job.wait(60) and job.state == "failed"                           # 区间太短，调不了两次仓
    assert r.runs.list() == []
    r.close()


def test_fingerprint_follows_the_data(tmp_path):
    from datetime import date

    from stockagent.server.research.synthetic import synthetic_panel
    panel, _ = synthetic_panel(5, date(2020, 1, 1), date(2020, 6, 30), seed=1)
    a = fingerprint(panel)
    assert fingerprint(panel) == a
    panel.close[10, 2] *= 1.0001
    assert fingerprint(panel)["digest"] != a["digest"]
    assert a["days"] == len(panel.dates) and a["first"] == str(panel.dates[0])[:10]


def test_prune_keeps_pinned_and_checks_ids(tmp_path):
    from stockagent.server.research.db import ResearchDB
    db = ResearchDB(tmp_path / "r.db")
    runs = Runs(db, tmp_path, keep=2)
    for k, rid in enumerate(["aa01", "aa02", "aa03"]):
        runs.save(rid, "backtest", f"第 {k} 次", {"spec": {"pool": "p"}, "summary": {}}, pinned={"aa01"})
    assert sorted(r["id"] for r in runs.list()) == ["aa01", "aa02", "aa03"]   # aa01 被引用着，不删；只多一次
    runs.save("aa04", "backtest", "第 4 次", {"spec": {}}, pinned=set())
    ids = sorted(r["id"] for r in runs.list())
    assert ids == ["aa03", "aa04"] and not (tmp_path / "runs" / "aa01.json.gz").exists()
    with pytest.raises(ResearchError, match="编号不对"):
        runs.get("../etc")
    with pytest.raises(ResearchError, match="只能是"):
        runs.save("aa05", "backtest", "x", {}, place="moon")
    assert runs.get("ffff") is None
    db.close()


def test_run_routes(tmp_path):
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
        spec = {"pool": pool, "formula": "-pct_change(close, 20)"}
        jid = client.post("/api/research/factor/evaluate", json={"spec": spec}).json()["job"]["id"]
        assert r.jobs.get(jid).wait(60)
        listed = client.get("/api/research/runs", params={"kind": "factor"}).json()["runs"]
        assert [x["id"] for x in listed] == [jid] and listed[0]["summary"]["ic_mean"] is not None
        one = client.get(f"/api/research/runs/{jid}").json()
        assert one["result"]["summary"]["ic_mean"] == listed[0]["summary"]["ic_mean"]
        assert client.get("/api/research/runs/0123abcd").status_code == 404
        assert client.get("/api/research/runs/zz").status_code == 400
        assert np.isfinite(one["result"]["summary"]["ic_mean"])
