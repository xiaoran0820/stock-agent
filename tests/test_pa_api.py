"""价格行为的接口（/api/pa/*、/api/evidence）、给助手的两个工具、逐字检查。行情换成合成的，不联网。"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from .pa_helpers import frame, patch_loader
from .test_pa_pipeline import CONTRACT_KEYS, fake_pattern
from .test_tools_screen_signals import _no_recommending
from stockagent import tools
from stockagent.brain import prompts
from stockagent.config import Settings
from stockagent.server.app import create_app
from stockagent.server.pa import api as pa_api
from stockagent.server.pa import pipeline as pl
from stockagent.server.pa import texts

CSRF = {"X-Requested-With": "stockagent"}          # 写请求要带（和页面一样）


@pytest.fixture()
def client(tmp_path, monkeypatch):
    frames = {"600519": frame(2).iloc[:1700].reset_index(drop=True),
              "00700.HK": frame(1).iloc[:1700].reset_index(drop=True)}
    patch_loader(monkeypatch, frames)
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path / "data", agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=False)
    with TestClient(create_app(settings), base_url="http://localhost:8000", client=("127.0.0.1", 50000),
                    headers=CSRF) as c:
        yield c


def test_status_and_module(client):
    assert "pa" in client.get("/api/status").json()["features"]
    mod = next(m for m in client.get("/api/modules").json()["modules"] if m["id"] == "pa")
    assert mod["ok"] and mod["tools"] == ["analyze_price_action", "get_evidence"]


def test_meta(client):
    meta = client.get("/api/pa/meta").json()
    assert {"tree", "labels", "fields", "limits", "disclaimer", "risk_pct", "ai_available", "stances"} <= set(meta)
    assert meta["ai_available"] is False
    assert meta["risk_pct"] == {"default": 1.0, "min": 0.1, "max": 5.0}
    assert [s["id"] for s in meta["stances"]] == ["conservative", "balanced", "aggressive", "extreme"]
    assert [n["order"] for n in meta["tree"]] == sorted(n["order"] for n in meta["tree"])
    assert {"node_id", "order", "stage", "question"} <= set(meta["tree"][0])


def test_analyze_runs_track_delete(client):
    r = client.post("/api/pa/analyze", json={"symbol": "600519"})
    assert r.status_code == 200, r.text
    res = r.json()
    assert CONTRACT_KEYS <= set(res) and res["record_id"] and res["mode"] == "program"
    rid = res["record_id"]

    again = client.post("/api/pa/analyze", json={"symbol": "600519"}).json()
    assert again["record_id"] == rid                              # 同一天同样的请求是同一条记录

    runs = client.get("/api/pa/runs", params={"symbol": "600519"}).json()["runs"]
    assert [x["id"] for x in runs] == [rid]
    assert {"id", "symbol", "name", "as_of", "created_at", "mode", "action", "order_type", "trend", "cycle_position",
            "outcome"} <= set(runs[0])
    stored = client.get(f"/api/pa/runs/{rid}").json()
    assert stored["record_id"] == rid and stored["decision"] == res["decision"]

    tr = client.get(f"/api/pa/runs/{rid}/track").json()
    assert {"status", "bars_since", "entry_date", "exit", "r_multiple", "notes"} <= set(tr)

    exp = client.get("/api/pa/experience").json()
    assert [b["cycle_position"] for b in exp["buckets"]] == ["impulse", "pullback", "consolidation", "reversal_watch"]
    assert {"buckets", "cases"} <= set(exp)

    ps = client.get("/api/pa/predictions/stats", params={"symbol": "600519"}).json()
    assert ps["recorded"] == 2 and set(ps["next_bar"]["baseline"]) >= {"hit_rate", "brier"}

    assert client.delete(f"/api/pa/runs/{rid}").json() == {"ok": True}
    assert client.get(f"/api/pa/runs/{rid}").status_code == 404
    assert client.delete(f"/api/pa/runs/{rid}").status_code == 404


def test_bad_requests(client):
    assert client.post("/api/pa/analyze", json={"symbol": "600519", "risk_pct": 9}).status_code == 400
    for tf in ("1m", "2h"):                                     # 1 分钟线不做（只取得到一天多）
        r = client.post("/api/pa/analyze", json={"symbol": "600519", "timeframe": tf})
        assert r.status_code == 400 and "5、15、30、60 分钟" in str(r.json())
    assert client.post("/api/pa/analyze", json={"symbol": "600519", "mode": "magic"}).status_code == 400
    assert client.get("/api/pa/runs/nope/track").status_code == 404


def test_ai_mode_degrades_and_is_stored_that_way(client):
    """没接模型时要 AI 模式：不发请求，降级成程序的结果并写明原因（接上以后的流程在 test_pa_ai.py）。"""
    res = client.post("/api/pa/analyze", json={"symbol": "600519", "mode": "ai"}).json()
    assert res["mode"] == "ai_degraded" and any(n.startswith("AI 模式没用上：") for n in res["notes"])
    assert res["usage"] is None and res["ai"]["reason"]
    assert client.get(f"/api/pa/runs/{res['record_id']}").json()["mode"] == "ai_degraded"
    assert client.get("/api/pa/runs").json()["runs"][0]["mode"] == "ai_degraded"


def test_stance_and_timeframe_round_trip(client):
    res = client.post("/api/pa/analyze", json={"symbol": "00700.HK", "stance": "extreme", "timeframe": "1w"}).json()
    assert res["stance"]["id"] == "extreme" and res["stance"]["effects"] and res["timeframe"] == "1w"
    assert client.get("/api/pa/runs").json()["runs"][0]["stance"] == "extreme"


def test_evidence_endpoint(client):
    ev = client.get("/api/evidence", params={"symbol": "00700.HK"}).json()
    assert {"as_of", "evidence", "notes"} <= set(ev)
    assert sum(1 for e in ev["evidence"] if e["kind"] == "pattern_stat") == 2       # 港股：做多、做空各一份


def test_tools_reach_the_assistant(client):
    names = [t.name for t in tools.assistant_tools()]
    assert names[:16] == [t.name for t in tools.TOOLS] and len(tools.TOOLS) == 16      # 共用的那份不动
    assert {"analyze_price_action", "get_evidence"} <= set(names[16:])
    ctx = tools.ToolContext(store=None)
    out = tools.execute("analyze_price_action", {"symbol": "600519"}, ctx)
    assert not out.is_error, out.data
    assert {"conclusion", "gates", "evidence", "next_bar", "disclaimer"} <= set(out.data)
    assert client.get("/api/pa/runs").json()["runs"] == []          # 工具只读，不存记录
    bad = tools.execute("analyze_price_action", {"symbol": "600519", "risk_pct": 50}, ctx)
    assert bad.is_error and "单笔风险额度" in bad.data["error"]
    ev = tools.execute("get_evidence", {"symbol": "00700.HK"}, ctx)
    assert not ev.is_error and len(ev.data["evidence"]) >= 2
    assert tools.describe_call("analyze_price_action", {"symbol": "600519"}) == "价格行为分析：600519"


def test_tools_are_gone_after_shutdown(tmp_path, monkeypatch):
    patch_loader(monkeypatch)
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path / "data", agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=False)
    with TestClient(create_app(settings), base_url="http://localhost:8000", client=("127.0.0.1", 50000)):
        assert tools.find_tool("get_evidence") is not None
    assert tools.find_tool("get_evidence") is None


def test_agent_definitions_include_module_tools():
    names = [d["name"] for d in tools.agent_tool_definitions()]
    assert {"analyze_price_action", "get_evidence"} <= set(names[16:])
    assert "策略是纪律，不是预测" in prompts.assistant_prompt()
    assert prompts.assistant_prompt().startswith(prompts.SYSTEM_PROMPT[:200])


# -------------------------------------------------------------- 逐字检查 ----

def _walk_text(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)


def test_words(monkeypatch):
    _no_recommending(_walk_text(texts.meta(False)))
    _no_recommending(prompts.PA_SECTION)
    for spec in pa_api.TOOLS:
        _no_recommending(spec["description"] + _walk_text(spec["input_schema"]))
    from .test_pa_pipeline import down_bars, up_bars
    outs = [pl.analyze("600519", bars=up_bars(), stance=s, save=False) for s in ("conservative", "extreme")]
    outs.append(pl.analyze("00700.HK", bars=down_bars("00700.HK"), stance="extreme", save=False))
    outs.append(pl.analyze("000300.SH", bars=up_bars("000300.SH"), save=False))
    fake_pattern(monkeypatch)
    outs.append(pl.analyze("600519", bars=up_bars(), stance="extreme", save=False))       # 按规则成立的那种
    assert outs[-1]["decision"]["action"] == "trade"
    for r in outs:
        _no_recommending(_walk_text(r))
        _no_recommending(_walk_text(pa_api.brief(r)))
    _no_recommending(_walk_text(pl.evidence_for("00700.HK", bars=up_bars("00700.HK"))))
    assert "策略是纪律，不是预测" in texts.DISCLAIMER and "35 种强化学习" in texts.DISCLAIMER
    assert "38 个找规律" in texts.DISCLAIMER and "三个自有买卖策略" in texts.DISCLAIMER
