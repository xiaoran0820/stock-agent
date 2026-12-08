"""研究模块里用 Python 写的因子和策略（server/research/pycode.py）。

大部分在当前进程里跑（pycode.LocalRuntime，和运行环境的会话同样的用法），查约定、结果和公式写的一样、偷看未来、
出错指到行、weights() 直接给仓位、扫描、缓存；最后几条起真的工作进程（运行环境的 RuntimeService）：
真进程里结果一样、行号对、任务叫停时代码停下，以及网页接口的门槛（开关、来源、口令）。不联网。
"""

from __future__ import annotations

import threading
import time

import numpy as np
import pytest

from stockagent.server.research import formula as formula_mod
from stockagent.server.research import pycode, specs
from stockagent.server.research import robust as robust_mod
from stockagent.server.research import strategy as strategy_mod
from stockagent.server.research.common import ResearchError

from .test_research_warehouse import make_research, run_download

SCORE = '''def score(bars, params):
    print("算了", params["n"])
    return -bars.close.pct_change(params["n"], fill_method=None)
'''
PEEK = '''def score(bars, params):
    return bars.close.shift(-1) / bars.close - 1        # 用了明天的收盘价
'''
BROKEN = '''import numpy as np

def score(bars, params):
    c = bars.close
    bad = c["没有这只"]
    return c
'''


class Counting(pycode.LocalRuntime):
    """数一数代码真的跑了几次。"""

    def __init__(self) -> None:
        self.runs = 0

    def session(self, label: str = "", **_):
        outer = self
        s = pycode.LocalSession()
        real = s.execute

        def execute(code, **kw):
            outer.runs += 1
            return real(code, **kw)
        s.execute = execute
        return s


def setup(tmp_path, runtime=None):
    rt = runtime or Counting()
    r = make_research(tmp_path, runtime=lambda: rt)
    codes = [f"{600000 + k:06d}" for k in range(8)]
    pool = run_download(r, symbols=codes, start="2016-01-01").result["pool"]
    return r, pool, rt


def finish(r, out, state: str = "done"):
    job = r.jobs.get(out["job"]["id"])
    assert job.wait(180) and job.state == state, job.error
    return job


# ---------------------------------------------------------------- 写法 ----

def test_entry_params_and_syntax_errors_point_to_the_line():
    assert pycode.entry_of(SCORE) == "score"
    assert pycode.entry_of(pycode.TEMPLATES["weights"]) == "weights"
    with pytest.raises(ResearchError, match="只能在组合回测里用"):
        pycode.entry_of(pycode.TEMPLATES["weights"], ("score",))
    with pytest.raises(ResearchError, match="score 和 weights 只能定义一个"):
        pycode.entry_of(SCORE + pycode.TEMPLATES["weights"])
    with pytest.raises(ResearchError, match="要定义 score"):
        pycode.entry_of("x = 1\n")
    with pytest.raises(ResearchError, match="async def"):
        pycode.entry_of("async def score(bars, params):\n    return 1\n")
    with pytest.raises(pycode.CodeError) as e:
        pycode.entry_of("def score(bars, params):\n    return (bars.close\n\nx = 1\n")
    assert e.value.detail["ename"] == "SyntaxError" and "行写法不对" in str(e.value) and e.value.detail["line"]
    assert pycode.code_params({"n": 20.0, "w": 0.5, "on": True, "name": "甲"}) == {"n": 20, "name": "甲", "on": True, "w": 0.5}
    for bad in ({"1n": 1}, {"n": float("nan")}, {"n": [1]}, {"n": "x" * 201}, "n=1"):
        with pytest.raises(ResearchError):
            pycode.code_params(bad)
    with pytest.raises(ResearchError, match="只能给一个"):
        specs.factor_spec({"pool": "p", "formula": "close", "code": SCORE})
    s = specs.backtest_spec({"pool": "p", "signal": {"kind": "factor", "code": SCORE, "params": {"n": 5}}})
    assert s["signal"]["entry"] == "score" and specs.signal_text(s["signal"]) == "Python 代码 score()（打分）"
    formula_spec = specs.backtest_spec({"pool": "p", "signal": {"kind": "factor", "formula": "close"}})
    assert specs.strategy_key(s) != specs.strategy_key(dict(s, signal=dict(s["signal"], code=SCORE + "#")))
    assert "code" not in formula_spec["signal"]                    # 公式写的策略的规格、摘要都不变


# ---------------------------------------------------------------- 和公式一样 ----

def test_code_factor_and_backtest_equal_the_formula(tmp_path):
    r, pool, rt = setup(tmp_path)
    panel, _ = r.sample(pool)
    code_sig = specs.signal_spec({"pool": pool, "code": SCORE, "params": {"n": 20}})
    table, _, _ = r.signal_scores(code_sig, panel)
    want = formula_mod.evaluate(panel, "-pct_change(close, {n})", {"n": 20})
    np.testing.assert_allclose(table, want, equal_nan=True, rtol=1e-12)

    job = finish(r, r.start_signal({"pool": pool, "code": SCORE, "params": {"n": 20}}, "factor"))
    out = job.result
    ref = r.run_signal(None, specs.signal_spec({"pool": pool, "formula": "-pct_change(close, {n})", "params": {"n": 20}}))
    assert out["summary"]["ic_mean"] == pytest.approx(ref["summary"]["ic_mean"], rel=1e-9)
    assert out["lookahead"]["ok"] and out["notes"][0].startswith("Python 代码：偷看未来的检查过了")
    assert out["code_run"]["entry"] == "score" and "算了 20" in out["code_run"]["stdout"]
    assert job.title.startswith("因子评估：Python 代码 score()")
    run = r.runs.get(job.id, with_result=False)
    assert run["code"] == SCORE                                   # 运行记录里冻住了代码全文、参数、数据指纹
    assert run["spec"]["params"] == {"n": 20} and run["data"]["digest"] == ref["data"]["digest"]

    base = {"pool": pool, "hold": 3, "rebalance": 10}
    got = r.run_backtest(None, specs.backtest_spec(dict(base, signal={"kind": "factor", "code": SCORE, "params": {"n": 20}})))
    ref = r.run_backtest(None, specs.backtest_spec(dict(base, signal={"kind": "factor", "formula": "-pct_change(close, {n})",
                                                                       "params": {"n": 20}})))
    assert got["summary"]["strategy"]["sharpe"] == pytest.approx(ref["summary"]["strategy"]["sharpe"], rel=1e-9)
    assert got["summary"]["strategy"]["orders"] == ref["summary"]["strategy"]["orders"]
    assert got["settings"]["signal"]["kind"] == "code" and got["settings"]["signal"]["code"] == SCORE
    assert got["lookahead"]["ok"]


def test_same_code_params_and_data_run_once(tmp_path):
    r, pool, rt = setup(tmp_path)
    spec = specs.backtest_spec({"pool": pool, "hold": 3, "rebalance": 10,
                                "signal": {"kind": "factor", "code": SCORE, "params": {"n": 20}}})
    r.run_backtest(None, spec)
    assert rt.runs == 4                                            # 整段一次 + 偷看未来的检查截三刀
    r.run_backtest(None, spec)
    assert rt.runs == 4                                            # 同样的代码、参数、数据：不重算
    r.run_backtest(None, specs.backtest_spec(dict(spec, signal={"kind": "factor", "code": SCORE, "params": {"n": 10}})))
    assert rt.runs == 8


# ---------------------------------------------------------------- 偷看未来 ----

def test_peeking_code_is_flagged_and_cannot_be_saved(tmp_path):
    r, pool, _ = setup(tmp_path)
    out = finish(r, r.start_signal({"pool": pool, "code": PEEK}, "factor")).result
    chk = out["lookahead"]
    assert chk["ok"] is False and chk["point"] == 0.55 and chk["symbol"] in r.warehouse.panel(pool).symbols
    assert out["notes"][0].startswith("Python 代码没过偷看未来的检查") and "存不进成果库" in out["notes"][0]
    bt = r.run_backtest(None, specs.backtest_spec({"pool": pool, "hold": 3, "signal": {"kind": "factor", "code": PEEK}}))
    assert bt["lookahead"]["ok"] is False and bt["notes"][0].startswith("Python 代码没过")
    res = finish(r, r.library.start_save({"kind": "factor", "name": "偷看", "spec": {"pool": pool, "code": PEEK}})).result
    assert res["saved"] is False and res["check"]["ok"] is False
    res = finish(r, r.library.start_save({"kind": "factor", "name": "反转", "spec": {"pool": pool, "code": SCORE,
                                                                                    "params": {"n": 20}}})).result
    assert res["saved"] and res["item"]["check"]["ok"]
    snap = r.snapshot({"pool": pool, "code": PEEK}, "")
    assert snap["lookahead"]["ok"] is False


# ---------------------------------------------------------------- 出错 ----

def test_errors_point_to_the_users_line(tmp_path):
    r, pool, _ = setup(tmp_path)
    job = finish(r, r.start_signal({"pool": pool, "code": BROKEN}, "factor"), "failed")
    assert job.error.startswith("Python 代码第 5 行出错：KeyError")
    d = job.public()["error_detail"]
    assert d["line"] == 5 and d["source"] == 'bad = c["没有这只"]' and d["ename"] == "KeyError"

    job = finish(r, r.start_signal({"pool": pool, "code": "def score(bars, params):\n    return 1\n"}, "factor"), "failed")
    assert job.error.startswith("Python 代码的结果不对：score() 要返回日期 × 股票的表")
    job = finish(r, r.start_signal({"pool": pool, "code": "def score(bars, params):\n    return bars.close.iloc[:, 0]\n"},
                                   "factor"), "failed")
    assert "拿到的是一列（Series）" in job.error
    with pytest.raises(pycode.CodeError, match="第 2 行写法不对"):
        r.start_signal({"pool": pool, "code": "def score(bars, params):\n    return bars.close +\n"}, "factor")


def test_without_a_runtime_it_says_why(tmp_path):
    r, pool, _ = setup(tmp_path)
    r.runtime = lambda: None
    job = finish(r, r.start_signal({"pool": pool, "code": SCORE, "params": {"n": 5}}, "factor"), "failed")
    assert "运行环境模块没起来" in job.error

    class Off(pycode.LocalRuntime):
        def why_not(self):
            return "运行环境没有打开"
    r.runtime = Off
    job = finish(r, r.start_signal({"pool": pool, "code": SCORE, "params": {"n": 5}}, "factor"), "failed")
    assert job.error == "跑不了 Python 代码：运行环境没有打开"


# ---------------------------------------------------------------- weights() ----

def test_weights_give_the_targets_directly(tmp_path):
    r, pool, _ = setup(tmp_path)
    params = {"n": 20, "every": 20}
    spec = specs.backtest_spec({"pool": pool, "signal": {"kind": "factor", "code": pycode.TEMPLATES["weights"], "params": params}})
    panel, _ = r.sample(pool)
    table, _, _ = r.signal_scores(spec["signal"], panel)
    days, decisions, notes = strategy_mod.plan(panel, table, 0, spec)
    assert days == [t for t in range(len(panel.dates) - 1) if t % 20 == 0] and "weights() 直接给的" in notes[0]
    up = (panel.close[20:] / panel.close[:-20] - 1) > 0
    for t in days[1:6]:
        w = decisions[t]
        k = int(up[t - 20].sum())
        assert w.sum() == pytest.approx(1.0 if k else 0.0)
        assert np.allclose(w[up[t - 20]], 1 / k) and np.all(w[~up[t - 20]] == 0)
    out = r.run_backtest(None, spec)
    assert out["lookahead"]["ok"] and out["summary"]["strategy"]["orders"] > 0

    for code, words in (("def weights(bars, params):\n    return bars.close * 0 - 0.1\n", "不能是负的"),
                        ("def weights(bars, params):\n    return bars.close * 0 + 0.5\n", "超过了 1")):
        bad = specs.backtest_spec({"pool": pool, "signal": {"kind": "factor", "code": code}})
        with pytest.raises(ResearchError, match=words):
            r.run_backtest(None, bad)
    with pytest.raises(ResearchError, match="这里要的是打分"):
        specs.signal_spec({"pool": pool, "code": pycode.TEMPLATES["weights"]})


def test_sweeps_vary_code_params_and_refuse_unused_axes(tmp_path):
    r, pool, _ = setup(tmp_path)
    base = {"pool": pool, "hold": 3, "rebalance": 10, "signal": {"kind": "factor", "code": SCORE, "params": {"n": 20}}}
    out = finish(r, r.start_sweep({"base": base, "axes": [{"name": "params.n", "values": [10, 20]}]})).result
    assert out["axes"][0]["label"] == "参数 n" and len(out["cells"]) == 2
    assert out["lookahead"]["ok"] and "只查了底的那组参数" in out["notes"][0]

    with pytest.raises(ResearchError, match="代码的参数里没有 m"):
        r.start_sweep({"base": base, "axes": [{"name": "params.m", "values": [1, 2]}]})

    wbase = {"pool": pool, "signal": {"kind": "factor", "code": pycode.TEMPLATES["weights"], "params": {"n": 20, "every": 20}}}
    with pytest.raises(ResearchError, match="持有只数 不起作用"):
        r.start_sweep({"base": wbase, "axes": [{"name": "hold", "values": [3, 5]}]})
    assert [a["name"] for a in robust_mod.default_axes(specs.backtest_spec(wbase))] == ["params.every", "params.n"]

    plain = {"pool": pool, "signal": {"kind": "factor", "code": pycode.TEMPLATES["weights"].replace(
        'params.get("n", 20)', "20").replace('params.get("every", 20)', "20")}}
    res = finish(r, r.start_robust({"base": plain})).result
    near = next(c for c in res["checks"] if c["id"] == "neighbours")
    assert near["state"] == "notrun" and "没有能扫的参数" in near["detail"] and res["lookahead"]["ok"]


def test_templates_and_the_check_endpoint_logic(tmp_path):
    r, pool, _ = setup(tmp_path)
    for k, use in (("score", "factor"), ("weights", "backtest")):
        out = r.check_code({"code": pycode.TEMPLATES[k], "params": {"n": 20}, "use": use}, run=True)
        assert out["ok"] and out["entry"] == k and out["ran"] and out["lookahead"]["ok"], out
        assert "合成数据" in out["note"] and 0 < out["filled"] <= 1
    out = r.check_code({"code": PEEK, "use": "factor"}, run=True)
    assert out["ran"] and out["lookahead"]["ok"] is False
    assert r.check_code({"code": SCORE, "params": {"n": 3}}) == {"ok": True, "entry": "score", "entry_name": "打分",
                                                                   "params": {"n": 3}, "ran": False}
    meta = r.meta()["code"]
    assert set(meta["templates"]) == {"score", "weights"} and meta["timeout"] == pycode.TIMEOUT


# ---------------------------------------------------------------- 真的工作进程 ----

@pytest.fixture
def real(tmp_path):
    from stockagent.server.runtime.service import RuntimeService
    svc = RuntimeService(tmp_path / "rt", no_network=True, spare=False)
    svc.set_settings(enabled=True)
    yield svc
    svc.close()


def test_real_worker_same_numbers_line_numbers_and_stop(tmp_path, real):
    r, pool, _ = setup(tmp_path, runtime=real)
    base = {"pool": pool, "hold": 3, "rebalance": 10}
    got = finish(r, r.start_backtest(dict(base, signal={"kind": "factor", "code": SCORE, "params": {"n": 20}}))).result
    ref = r.run_backtest(None, specs.backtest_spec(dict(base, signal={"kind": "factor", "formula": "-pct_change(close, {n})",
                                                                       "params": {"n": 20}})))
    assert got["summary"]["strategy"]["sharpe"] == pytest.approx(ref["summary"]["strategy"]["sharpe"], rel=1e-9)
    assert got["lookahead"]["ok"] and "算了 20" in got["code_run"]["stdout"]

    job = finish(r, r.start_signal({"pool": pool, "code": BROKEN}, "factor"), "failed")
    assert job.error.startswith("Python 代码第 5 行出错：KeyError") and job.public()["error_detail"]["line"] == 5

    slow = "import time\n\ndef score(bars, params):\n    time.sleep(60)\n    return bars.close\n"
    out = r.start_signal({"pool": pool, "code": slow}, "factor")
    job = r.jobs.get(out["job"]["id"])

    def busy() -> list:
        return [s for s in real.status()["sessions"] if s["label"] == "quant.code" and s["state"] == "busy"]
    deadline = time.monotonic() + 30
    while not busy() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert busy(), "工作进程没跑起来"
    time.sleep(0.5)                                                # 让它睡进 time.sleep(60) 里
    t0 = time.monotonic()
    r.jobs.cancel(job.id)
    assert job.wait(15) and job.state == "cancelled"
    assert time.monotonic() - t0 < 10                             # 没等那 60 秒
    deadline = time.monotonic() + 5
    while real.status()["sessions"] and time.monotonic() < deadline:
        time.sleep(0.05)
    assert real.status()["sessions"] == []                         # 会话关了，进程没留下


# ---------------------------------------------------------------- 网页接口的门槛 ----

def test_routes_with_code_go_through_the_runtime_gate(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from stockagent.config import Settings
    from stockagent.server.app import create_app
    from stockagent.server.runtime.gate import TOKEN_HEADER

    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path / "no-anthropic-profile"))
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path / "data", agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=True)
    local = "http://localhost:8000"
    with TestClient(create_app(settings), base_url=local, client=("127.0.0.1", 50000),
                    headers={"X-Requested-With": "stockagent"}) as client:
        code_spec = {"spec": {"pool": "nope", "code": SCORE, "params": {"n": 5}}}
        backtest = {"spec": {"pool": "nope", "signal": {"kind": "factor", "code": SCORE}}}
        sweep = {"spec": {"base": backtest["spec"], "axes": [{"name": "hold", "values": [3, 5]}]}}

        def code(resp):
            return resp.status_code, resp.json().get("code")

        assert code(client.post("/api/research/factor/evaluate", json=code_spec)) == (403, "off")
        tok = client.get("/api/runtime/token").json()["token"]
        full = {"Origin": local, TOKEN_HEADER: tok}
        assert client.post("/api/runtime/settings", json={"enabled": True}, headers=full).status_code == 200
        for path, body in (("/api/research/factor/evaluate", code_spec), ("/api/research/backtest/run", backtest),
                           ("/api/research/sweep/run", sweep), ("/api/research/walk/run", sweep),
                           ("/api/research/robust/run", {"spec": {"base": backtest["spec"]}}),
                           ("/api/research/snapshot", code_spec),
                           ("/api/research/validate", {"kind": "factor", "spec": code_spec["spec"], "purpose": "看看"}),
                           ("/api/research/library", {"kind": "factor", "name": "甲", "spec": code_spec["spec"]})):
            assert code(client.post(path, json=body)) == (403, "origin"), path
            assert code(client.post(path, json=body, headers={"Origin": "http://evil.example", TOKEN_HEADER: tok})) == \
                (403, "origin"), path
            assert code(client.post(path, json=body, headers={"Origin": local})) == (403, "token"), path
            resp = client.post(path, json=body, headers=full)          # 门槛过了：接着才是数据没下载之类的问题
            assert resp.status_code == 400, (path, resp.text)
        formula = {"spec": {"pool": "nope", "formula": "close"}}
        assert client.post("/api/research/factor/evaluate", json=formula).status_code == 400    # 公式不用门槛

        got = client.post("/api/research/code/check", json={"code": "def score(bars, params):\n    return (\n"}).json()
        assert got["ok"] is False and got["error_detail"]["line"] and "写法不对" in got["error"]
        got = client.post("/api/research/code/check", json={"code": SCORE, "params": {"n": 3}}).json()
        assert got["ok"] and got["ran"] is False                       # 只解析，不执行：不用门槛
        assert code(client.post("/api/research/code/check", json={"code": SCORE, "run": True})) == (403, "origin")
        got = client.post("/api/research/code/check", json={"code": SCORE, "params": {"n": 3}, "run": True,
                                                            "use": "factor"}, headers=full).json()
        assert got["ok"] and got["ran"] and got["lookahead"]["ok"] and "算了 3" in got["stdout"]   # 真的工作进程
        got = client.post("/api/research/code/check", json={"code": BROKEN, "run": True}, headers=full).json()
        assert got["ok"] is False and got["error_detail"]["line"] == 5
