"""研究模块的成果库：偷看未来的检查（照 Talyx：截在 55% / 75% / 92% 重算，误差 1e-6 / 1e-9，指出哪只、哪天、截在哪天），
存因子 / 模型 / 策略 / 结果、拒绝偷看未来的、一键更新、自动更新、改名删除、导出 CSV 和 JSON、接口。不联网。"""

from __future__ import annotations

import json
from datetime import date

import numpy as np
import pytest

from stockagent.server.research import formula as formula_mod
from stockagent.server.research import library as lib_mod
from stockagent.server.research.common import ResearchError
from stockagent.server.research.synthetic import synthetic_panel

from .test_research_warehouse import FakeSource, make_research, run_download


@pytest.fixture(scope="module")
def panel():
    p, _ = synthetic_panel(6, date(2018, 1, 1), date(2019, 12, 31), seed=5)
    return p


def check_of(panel, fn):
    return lib_mod.lookahead(panel, {"score": (fn(panel), 0)}, lambda p: {"score": (fn(p), 0)})


# ---------------------------------------------------------------- 检查本身 ----

def test_causal_values_pass(panel):
    out = check_of(panel, lambda p: formula_mod.evaluate(p, "mean(close, 5) / close", {}))
    assert out["ok"] and [x["point"] for x in out["points"]] == [0.55, 0.75, 0.92]
    t_len = len(panel.dates)
    assert [x["cutoff"] for x in out["points"]] == [str(panel.dates[int(f * (t_len - 1))])[:10] for f in (0.55, 0.75, 0.92)]
    assert all(x["compared"] > 0 for x in out["points"]) and (out["rtol"], out["atol"]) == (1e-6, 1e-9)


def test_tomorrow_close_is_caught_at_the_cut(panel):
    def leak(p):                                                         # 今天的打分用了明天的收盘价
        out = np.full(p.close.shape, np.nan)
        out[:-1] = p.close[1:]
        return out
    out = check_of(panel, leak)
    c = int(0.55 * (len(panel.dates) - 1))
    assert not out["ok"] and out["point"] == 0.55 and out["cutoff"] == str(panel.dates[c])[:10]
    assert out["date"] == out["cutoff"] and out["symbol"] == panel.symbols[0] and out["cut"] is None
    assert out["count"] == len(panel.symbols) and out["full"] == pytest.approx(panel.close[c + 1, 0])
    assert panel.symbols[0] in out["text"] and "用到了它以后的数据" in out["text"]


def test_whole_period_normalisation_is_caught_early(panel):
    out = check_of(panel, lambda p: p.close / np.nanmax(p.close, axis=0))   # 除以整段的最高价
    assert not out["ok"] and out["date"] <= out["cutoff"]


def test_tolerance_and_cuts_that_cannot_compute(panel):
    base = lambda p: formula_mod.evaluate(p, "close / ref(close, 1)", {})   # noqa: E731
    full = base(panel)
    wobble = lib_mod.lookahead(panel, {"score": (full, 0)}, lambda p: {"score": (base(p) * (1 + 1e-9), 0)})
    assert wobble["ok"]                                                   # 1e-9 的相对差在容许范围里
    drift = lib_mod.lookahead(panel, {"score": (full, 0)}, lambda p: {"score": (base(p) * (1 + 1e-4), 0)})
    assert not drift["ok"]

    def broken(p):
        raise ResearchError("没有能训练的样本")
    out = lib_mod.lookahead(panel, {"score": (full, 0)}, broken)
    assert not out["ok"] and "算不出来" in out["text"]
    empty = np.full(full.shape, np.nan)
    empty[-5:] = 1.0                                                      # 截断点以前本来就没有值：没得比，不算变
    skipped = lib_mod.lookahead(panel, {"score": (empty, 0)}, broken)
    assert skipped["ok"] and all(x.get("skipped") for x in skipped["points"])


def test_tail_rows_are_not_compared(panel):
    def decided(p):                                                       # 最后一天定不了（第二天开盘成交），截短以后它是空的
        out = formula_mod.evaluate(p, "close", {})
        out[-1] = np.nan
        return out
    full = formula_mod.evaluate(panel, "close", {})
    assert lib_mod.lookahead(panel, {"w": (full, 1)}, lambda p: {"w": (decided(p), 1)})["ok"]
    assert not lib_mod.lookahead(panel, {"w": (full, 0)}, lambda p: {"w": (decided(p), 0)})["ok"]


# ---------------------------------------------------------------- 服务 ----

def setup(tmp_path):
    r = make_research(tmp_path)
    codes = [f"{600000 + k:06d}" for k in range(8)]
    pool = run_download(r, symbols=codes, start="2016-01-01").result["pool"]
    return r, pool


def finish(r, out):
    job = r.jobs.get(out["job"]["id"])
    assert job.wait(120) and job.state == "done", job.error
    return job.result


def test_save_factor_update_export_and_delete(tmp_path):
    r, pool = setup(tmp_path)
    spec = {"pool": pool, "formula": "-pct_change(close, {n})", "params": {"n": 20}}
    res = finish(r, r.library.start_save({"kind": "factor", "name": "20 日反转", "note": "试试", "spec": spec}))
    assert res["saved"] and res["item"]["check"]["ok"]
    item = res["item"]
    assert item["kind"] == "factor" and item["has_values"] and len(item["history"]) == 1
    # 关键数和平时的因子评估一样
    ev = finish(r, r.start_signal(spec, "factor"))
    assert item["latest"]["figures"]["ic_mean"] == ev["summary"]["ic_mean"]
    assert item["latest"]["data"]["digest"] == ev["data"]["digest"]
    v = r.library.values(item["id"])
    panel = r.warehouse.panel(pool)
    assert v["score"].shape == (len(panel.dates), len(panel.symbols)) and v["symbols"] == panel.symbols
    assert np.allclose(v["score"], formula_mod.evaluate(panel, "-pct_change(close, 20)", {}), equal_nan=True)
    with pytest.raises(ResearchError, match="已经有叫"):
        r.library.start_save({"kind": "factor", "name": "20 日反转", "spec": spec})
    # 一键更新：数据没变，值和关键数一样，历史多一行
    up = finish(r, r.library.start_update(item["id"]))
    assert up["updated"] and "数据没有变" in up["notes"][0] and len(up["item"]["history"]) == 2
    assert up["item"]["latest"]["figures"]["ic_mean"] == item["latest"]["figures"]["ic_mean"]
    # 导出
    text, name, media = r.library.export(item["id"], "csv")
    lines = text.splitlines()
    assert lines[0] == "date,symbol,score" and name == "20 日反转.csv" and media.startswith("text/csv")
    assert len(lines) - 1 == int(np.isfinite(v["score"]).sum())
    body, _, _ = r.library.export(item["id"], "json")
    data = json.loads(body)
    assert data["item"]["name"] == "20 日反转" and len(data["score"]) == len(data["dates"])
    # 改名、自动更新、删除
    edited = r.library.edit(item["id"], name="反转", auto_update=True)
    assert edited["name"] == "反转" and edited["auto_update"]
    started = r.library.refresh_auto(wait=True)
    assert len(started) == 1 and r.jobs.get(started[0]).wait(120)
    assert len(r.library.get(item["id"])["history"]) == 3
    r.library.delete(item["id"])
    assert r.library.items() == [] and not (r.library.dir / f"{item['id']}.npz").exists()
    r.close()


def test_leaky_scores_are_refused(tmp_path, monkeypatch):
    r, pool = setup(tmp_path)
    real = r.signal_scores

    def leaky(spec, panel, job=None, **_):                                # 假装公式偷看了明天的收盘价
        score, first, fit = real(spec, panel, job)
        out = np.full(score.shape, np.nan)
        out[:-1] = panel.close[1:]
        return out, first, fit
    monkeypatch.setattr(r, "signal_scores", leaky)
    res = finish(r, r.library.start_save({"kind": "factor", "name": "偷看", "spec": {"pool": pool, "formula": "close"}}))
    assert not res["saved"] and not res["check"]["ok"] and res["check"]["symbol"] in r.warehouse.panel(pool).symbols
    assert "没有存进成果库" in res["notes"][0] and r.library.items() == []
    r.close()


def test_strategy_and_result_from_runs(tmp_path):
    r, pool = setup(tmp_path)
    body = {"pool": pool, "signal": {"formula": "-pct_change(close, {n})", "params": {"n": 20}}, "hold": 3, "rebalance": 10}
    bt = r.jobs.get(r.start_backtest(body)["job"]["id"])
    assert bt.wait(60) and bt.state == "done", bt.error
    res = finish(r, r.library.start_save({"run": bt.id, "name": "反转组合"}))
    item = res["item"]
    assert res["saved"] and item["kind"] == "strategy" and item["latest"]["run"] == bt.id
    assert item["latest"]["figures"]["sharpe"] == bt.result["summary"]["strategy"]["sharpe"]
    v = r.library.values(item["id"])
    rows = np.flatnonzero(np.isfinite(v["weights"]).any(axis=1))
    assert len(rows) > 50 and np.allclose(np.nansum(v["weights"][rows], axis=1), 1.0)   # 每个调仓日的目标权重加起来是 1
    assert bt.id in r.library.pinned()
    sweep = r.jobs.get(r.start_sweep({"base": body, "axes": [{"name": "hold", "values": [2, 3]}]})["job"]["id"])
    assert sweep.wait(60) and sweep.state == "done", sweep.error
    pinned = finish(r, r.library.start_save({"run": sweep.id, "name": "扫描结果"}))
    assert pinned["item"]["kind"] == "result" and pinned["item"]["check"]["ok"] is None
    run = r.runs.get(sweep.id, with_result=False)                   # 页面不用再去运行记录里按编号找
    listed = {x["id"]: x for x in r.library.items()}[pinned["item"]["id"]]["latest"]
    for latest in (pinned["item"]["latest"], listed):
        assert latest["run_kind"] == "sweep" and latest["run_kind_name"] == "参数扫描" == run["kind_name"]
        assert latest["run_title"] == run["title"] and latest["figures"] == run["summary"] and run["summary"]["tries"] >= 1
    assert "run_kind_name" not in item["latest"] and "run_title" not in item["latest"]   # 策略不是「结果」，不加
    exported = json.loads(r.library.export(pinned["item"]["id"])[0])
    assert exported["run"]["id"] == sweep.id and exported["run"]["result"]["grid"]
    with pytest.raises(ResearchError, match="不能更新"):
        r.library.start_update(pinned["item"]["id"])
    with pytest.raises(ResearchError, match="没有这次运行"):
        r.library.start_save({"run": "abcdef", "name": "x"})
    r.close()


def test_model_item(tmp_path):
    r, pool = setup(tmp_path)
    spec = {"pool": pool, "features": ["-pct_change(close, 20)", "mean(volume, 5) / mean(volume, 20)"], "model": "ridge",
            "train_days": 120, "retrain_every": 20}
    res = finish(r, r.library.start_save({"kind": "model", "name": "两因子岭回归", "spec": spec}))
    assert res["saved"] and res["item"]["check"]["ok"], res
    assert res["item"]["latest"]["figures"]["ic_mean"] is not None
    r.close()


def test_library_routes(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from stockagent.config import Settings
    from stockagent.server import registry
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path, agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=False)
    app = FastAPI()
    deps = registry.Deps(app=app, settings=settings, store=None, ctx=None, profiles=None, brain=None, chat=None)
    registry.register_all(deps, [("research", "量化研究", "stockagent.server.research")])
    assert any("成果库" in j["name"] for j in deps.scheduler.jobs())     # 登记了每天一次的自动更新（只在真正启动时跑）
    r = app.state.research
    r.warehouse.fetch, r.warehouse.pause, r.warehouse.retry_waits = FakeSource(), 0.0, (0.0,)
    r.warehouse.quotes = lambda syms: {}
    with TestClient(app) as client:
        out = client.post("/api/research/pools/download", json={"symbols": ["600000", "600001", "600002", "600003",
                                                                             "600004", "600005"], "start": "2016-01-01"}).json()
        assert r.jobs.get(out["job"]["id"]).wait(20)
        pool = out["pool"]["id"]
        bad = client.post("/api/research/library", json={"kind": "factor", "name": "", "spec": {"pool": pool, "formula": "close"}})
        assert bad.status_code == 400 and "名字" in bad.json()["detail"]
        jid = client.post("/api/research/library", json={"kind": "factor", "name": "收盘价",
                                                          "spec": {"pool": pool, "formula": "close"}}).json()["job"]["id"]
        assert r.jobs.get(jid).wait(60)
        item = client.get(f"/api/research/jobs/{jid}").json()["result"]["item"]
        assert [x["name"] for x in client.get("/api/research/library").json()["items"]] == ["收盘价"]
        csv = client.get(f"/api/research/library/{item['id']}/export", params={"format": "csv"})
        assert csv.status_code == 200 and csv.text.startswith("date,symbol,score")
        assert "filename*=UTF-8''" in csv.headers["content-disposition"]
        edited = client.post(f"/api/research/library/{item['id']}/edit", json={"note": "只是试试"}).json()
        assert edited["note"] == "只是试试"
        assert client.delete(f"/api/research/library/{item['id']}").json() == {"deleted": item["id"]}
        assert client.get(f"/api/research/library/{item['id']}").status_code == 400
