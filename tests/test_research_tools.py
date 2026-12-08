"""研究模块给助手的工具（research/tools.py，方案 8.10 的标签）。合成数据，不联网。

- 标签：只读的正好是 ["read"]；按公式、模型算的评估和回测是 ["read"] 加 saves_result；跑 Python 代码的带 code
  （和运行环境的「跑一段 Python」一样还带 write、delete、external），助手每次都先问；
- 算完记成一次运行（和页面上一样），返回给模型的是精简版：关键的数、说明、提醒，不超过工具回答的字数上限；
- 公式的工具不收代码，深度学习模板不收（只在 Colab 上跑）；算得久的先回"还在算"，做完照样记下、按编号能读；
- 说明和返回都过逐字检查。真实应用里"没有把关的那条路只有只读的"和工具目录的逐字检查在 tests/test_agent_api.py。
"""

from __future__ import annotations

import json

import pytest

from stockagent.server.agent_api import catalog
from stockagent.server.research import jobs as jobs_mod
from stockagent.server.research import tools as tools_mod
from stockagent.server.research.common import ResearchError
from stockagent.server.research.service import NO_HOLDOUT_NOTE
from stockagent.server.research.warehouse import CUSTOM_SURVIVOR_NOTE, SURVIVOR_NOTE

from .test_research_warehouse import make_research, run_download
from .test_research_wording import no_recommending

FORMULA = "-pct_change(close, 20)"


@pytest.fixture
def setup(tmp_path):
    r = make_research(tmp_path)
    pool = run_download(r, symbols=[f"{600000 + k:06d}" for k in range(12)], start="2018-01-01").result["pool"]
    return r, pool, {t["name"]: t for t in tools_mod.make_tools(r)}


def call(tools: dict, name: str, args: dict) -> dict:
    out = tools[name]["handler"](args)
    text = json.dumps(out, ensure_ascii=False, default=str)
    assert len(text) <= catalog.MAX_CHARS, (name, len(text))          # 给模型的回答有字数上限
    no_recommending(text)
    return out


def test_effects_follow_the_plan(setup):
    _, _, tools = setup
    effects = {n: catalog.clean_effects(t["effects"]) for n, t in tools.items()}
    for name in ("research_pools", "research_runs", "research_run", "research_library"):
        assert effects[name] == ["read"] and not tools[name].get("saves_result")
    for name in ("research_factor", "research_model", "research_backtest"):
        assert effects[name] == ["read"] and tools[name]["saves_result"] is True
    assert effects["research_code"] == ["write", "delete", "code", "external"]
    for t in tools.values():
        no_recommending(json.dumps({k: t[k] for k in ("name", "title", "description", "input_schema")}, ensure_ascii=False))
        assert set(t["input_schema"].get("required", [])) <= set(t["input_schema"]["properties"])
    assert "不是预测" in tools["research_backtest"]["description"] and "没有沙箱" in tools["research_code"]["description"]


def test_factor_model_and_backtest_are_recorded_like_the_page(setup):
    r, pool, tools = setup
    pools = call(tools, "research_pools", {})["pools"]
    assert [p["id"] for p in pools] == [pool] and pools[0]["stored"] == 12 and pools[0]["holdout_from"] is None

    out = call(tools, "research_factor", {"pool": pool, "formula": FORMULA, "horizon": 5})
    assert out["kind"] == "因子评估" and out["summary"]["days"] > 100 and "ic_mean" in out["figures"]
    assert out["data"]["pool"] == pool and out["notes"] and "策略是纪律，不是预测" in out["reminder"]
    # 说明里写明是样本内；自己列的池说"现在列的"，不说"今天的成分股"
    assert NO_HOLDOUT_NOTE in out["notes"] and CUSTOM_SURVIVOR_NOTE in out["notes"] and SURVIVOR_NOTE not in out["notes"]
    runs = r.runs.list(kind="factor")
    assert [x["id"] for x in runs] == [out["run"]]                          # 和页面上一样记成一次运行

    out = call(tools, "research_model", {"pool": pool, "features": [FORMULA, "std(ret, 20)"], "train_days": 250})
    assert out["kind"] == "模型评估" and "refits" not in out["model"] and out["model"]

    out = call(tools, "research_backtest", {"pool": pool, "signal": {"kind": "factor", "formula": FORMULA}, "hold": 3})
    assert out["kind"] == "组合回测" and out["tries"] == 1 and set(out["summary"]) >= {"strategy", "buy_hold"}
    assert out["yearly"] and "total" in out["costs"]
    again = call(tools, "research_backtest", {"pool": pool, "signal": {"kind": "factor", "formula": FORMULA}, "hold": 4})
    assert again["tries"] == 2                                              # 换参数再试：照样数进去
    assert any("一共试过 2 组参数" in n for n in again["notes"])

    listed = call(tools, "research_runs", {"limit": 5})["runs"]
    assert sorted(x["kind_name"] for x in listed) == sorted(["因子评估", "模型评估", "组合回测", "组合回测"])
    one = call(tools, "research_run", {"run": out["run"]})
    assert one["run"] == out["run"] and one["summary"] == out["summary"]
    assert call(tools, "research_library", {})["items"] == []


def test_the_formula_tools_refuse_code_and_deep_models(setup):
    _, pool, tools = setup
    with pytest.raises(ResearchError, match="research_code"):
        tools["research_factor"]["handler"]({"pool": pool, "formula": "", "code": "def score(b, p): return b.close"})
    with pytest.raises(ResearchError, match="research_code"):
        tools["research_backtest"]["handler"]({"pool": pool, "signal": {"kind": "factor", "code": "x = 1"}})
    with pytest.raises(ResearchError, match="只在 Colab 上跑"):
        tools["research_model"]["handler"]({"pool": pool, "features": [FORMULA], "model": "mlp"})
    with pytest.raises(ResearchError, match="没有这个股票池"):
        tools["research_factor"]["handler"]({"pool": "nope", "formula": FORMULA})
    with pytest.raises(ResearchError, match="没有这次运行"):
        tools["research_run"]["handler"]({"run": "../etc"})


def test_code_without_the_runtime_says_why(setup):
    _, pool, tools = setup
    with pytest.raises(ResearchError, match="运行环境"):
        tools["research_code"]["handler"]({"pool": pool, "code": "def score(bars, params):\n    return bars.close\n"})


def test_a_slow_run_answers_still_running_and_is_readable_later(setup, monkeypatch):
    r, pool, tools = setup
    monkeypatch.setattr(jobs_mod.Job, "wait", lambda self, timeout=None: False)
    out = call(tools, "research_factor", {"pool": pool, "formula": FORMULA})
    assert "还在算" in out["text"] and out["run"]
    monkeypatch.undo()
    job = r.jobs.get(out["run"])
    assert job.wait(60) and job.state == "done"
    got = call(tools, "research_run", {"run": out["run"]})
    assert got["kind"] == "因子评估" and got["summary"]["days"] > 100
