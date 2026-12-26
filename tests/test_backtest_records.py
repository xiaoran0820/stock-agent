"""实验记录（docs/qpan-records-notes.md）：程序版本、回测的数据指纹、「试过几组」的账和折算夏普、研究运行记录的程序版本。

不联网：行情用合成的；git 只在本机的临时目录里跑（机器上没装 git 的跳过那一条）。
"""

import gzip
import json
import os
import shutil
import sqlite3
import subprocess
from dataclasses import replace

import numpy as np
import pytest
from fastapi.testclient import TestClient

from stockagent import program, tools
from stockagent.config import Settings
from stockagent.data.service import History
from stockagent.markets import parse_symbol
from stockagent.server import app as app_module
from stockagent.server.agent_api import catalog
from stockagent.server.app import create_app
from stockagent.server.quant import deflate, records, runner
from stockagent.server.research import robust
from stockagent.server.research.db import ResearchDB
from stockagent.server.research.runs import NO_COLAB_PROGRAM, NO_PROGRAM, Runs
from stockagent.store import MAX_ARTIFACTS, Store

from .conftest import make_frame
from .test_tools_screen_signals import _no_recommending

GIT = shutil.which("git")


# ------------------------------------------------------------ 程序版本 ----

def _package(tmp_path):
    pkg = tmp_path / "repo" / "stockagent"
    (pkg / "server").mkdir(parents=True)
    (pkg / "web").mkdir()
    (pkg / "__init__.py").write_text("__version__ = 'x'\n", encoding="utf-8")
    (pkg / "server" / "a.py").write_text("A = 1\n", encoding="utf-8")
    (pkg / "web" / "page.py").write_text("ignored = True\n", encoding="utf-8")
    (tmp_path / "repo" / "README.md").write_text("doc\n", encoding="utf-8")
    return pkg


def _git(repo, *args):
    # PATH 照旧（Windows 上找得到 git）；作者是测试用的假名字，不签名、不读全局设置
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@example.invalid", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    subprocess.run(["git", "-C", str(repo), "-c", "commit.gpgsign=false", *args], check=True, capture_output=True, env=env)


def test_code_digest_ignores_line_endings_web_and_caches(tmp_path):
    pkg = _package(tmp_path)
    first, n = program.code_digest(pkg)
    assert n == 2                                                   # web/ 里的不算
    (pkg / "server" / "a.py").write_bytes(b"A = 1\r\n")            # Windows 上签出来是 CRLF：同一份代码
    (pkg / "web" / "page.py").write_text("changed\n", encoding="utf-8")
    (pkg / "server" / "__pycache__").mkdir()
    (pkg / "server" / "__pycache__" / "a.py").write_text("junk\n", encoding="utf-8")
    assert program.code_digest(pkg) == (first, 2)
    (pkg / "server" / "a.py").write_text("A = 2\n", encoding="utf-8")
    assert program.code_digest(pkg)[0] != first


def test_without_git_nothing_breaks(tmp_path, monkeypatch):
    pkg = _package(tmp_path)
    p = program.snapshot(pkg, frozen=False, git=lambda *a: None)
    assert p["source"] == "source" and p["commit"] is None and p["dirty"] is None and p["code"]
    assert "取不到 git" in program.describe(p)

    def boom(*a, **k):
        raise FileNotFoundError("git")
    monkeypatch.setattr(program.subprocess, "run", boom)          # 没装 git
    assert program._git(pkg.parent, "rev-parse", "HEAD") is None

    def slow(*a, **k):
        raise subprocess.TimeoutExpired("git", program.GIT_TIMEOUT)
    monkeypatch.setattr(program.subprocess, "run", slow)          # 卡住的 git：超时，不等下去
    assert program._git(pkg.parent, "status") is None
    p = program.snapshot(pkg, frozen=False)
    assert p["commit"] is None and p["dirty"] is None


def test_bundle_has_no_git_but_says_which_code(tmp_path):
    pkg = _package(tmp_path)
    called = []
    p = program.snapshot(pkg, frozen=True, git=lambda *a: called.append(a))
    assert p == {"version": program.__version__, "code": program.code_digest(pkg)[0], "files": 2, "source": "bundle"}
    assert not called and program.describe(p).endswith(f"（安装包；代码摘要 {p['code']}）")


@pytest.mark.skipif(GIT is None, reason="这台机器上没装 git")
def test_commit_and_uncommitted_changes(tmp_path):
    pkg = _package(tmp_path)
    repo = pkg.parent
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "one")
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True,
                          env=dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")).stdout.strip()
    clean = program.snapshot(pkg, frozen=False)
    assert clean["commit"] == head and clean["dirty"] is False and "changes" not in clean
    assert "没有没提交的改动" in program.describe(clean)

    (repo / "README.md").write_text("doc 2\n", encoding="utf-8")            # 包外面、web/ 里的改动不算
    (pkg / "web" / "page.py").write_text("changed\n", encoding="utf-8")
    assert program.snapshot(pkg, frozen=False)["dirty"] is False

    (pkg / "server" / "a.py").write_text("A = 2\n", encoding="utf-8")
    (pkg / "server" / "new.py").write_text("B = 1\n", encoding="utf-8")       # 没加进 git 的新文件也算
    dirty = program.snapshot(pkg, frozen=False)
    assert dirty["dirty"] is True and dirty["changes"]["files"] == ["stockagent/server/a.py", "stockagent/server/new.py"]
    assert dirty["changes"]["count"] == 2 and dirty["code"] != clean["code"]
    assert "另有 2 个文件没提交：server/a.py、server/new.py" in program.describe(dirty)
    (pkg / "server" / "a.py").write_text("A = 3\n", encoding="utf-8")
    again = program.snapshot(pkg, frozen=False)
    assert again["changes"]["digest"] != dirty["changes"]["digest"]           # 改动的摘要跟着内容变（不存改动的全文）
    assert "A = 3" not in json.dumps(again)


def test_info_is_taken_once_per_process(monkeypatch):
    calls = []
    monkeypatch.setattr(program, "_cached", None)
    monkeypatch.setattr(program, "snapshot", lambda: calls.append(1) or {"version": "v", "code": "c"})
    first = program.info()
    first["version"] = "改了副本"
    assert program.info() == {"version": "v", "code": "c"} and len(calls) == 1


def test_describe_iphone_and_missing():
    assert program.describe(None) == "没有记录" and program.describe({}) == "没有记录"
    assert program.describe({"source": "app", "version": "0.2.0", "app_version": "0.3", "build": "7"}) == \
        "QPan金融终端 iPhone 版 0.3（构建 7），后端版本 0.2.0"


# ------------------------------------------------------------ 数据指纹 ----

class Prep:
    def __init__(self, df, quality="total_return", symbol="600000"):
        self.sym = parse_symbol(symbol)
        self.hist = History(self.sym, df, quality, "", [])
        self.i0, self.i1 = 5, len(df) - 1
        self.name = "测试股份"


def test_fingerprint_same_data_same_digest_and_any_change_shows(random_frame):
    fp = records.fingerprint(Prep(random_frame))
    assert fp == {**fp, "symbol": "600000.SH", "source": "tencent_day", "adjust": "total_return", "bars": len(random_frame) - 5,
                  "first": random_frame["date"].iloc[5].strftime("%Y-%m-%d")}
    assert records.fingerprint(Prep(random_frame.copy())) == fp
    raw = random_frame.copy()
    raw.loc[100, "raw_close"] += 0.01                              # 数据源改了历史上的一个数
    assert records.fingerprint(Prep(raw))["digest"] != fp["digest"]
    later = random_frame.copy()
    later["factor"] = later["factor"] * 0.98                       # 后来分红：前复权的因子整体变了
    assert records.fingerprint(Prep(later))["digest"] != fp["digest"]
    vol = random_frame.copy()
    vol.loc[200, "volume"] += 1
    assert records.fingerprint(Prep(vol))["digest"] != fp["digest"]
    tiny = random_frame.copy()
    tiny["factor"] = tiny["factor"] * (1 + 4e-16)                  # 浮点末位的差别（两边运算顺序不同）不算变了
    assert records.fingerprint(Prep(tiny))["digest"] == fp["digest"]
    warm = random_frame.copy()
    warm.loc[2, "raw_close"] += 1                                  # 预热用的更早几根不算在内
    assert records.fingerprint(Prep(warm))["digest"] == fp["digest"]
    assert records.fingerprint(Prep(random_frame, "raw"))["digest"] != fp["digest"]


def test_keys_treat_5_and_5_0_alike_and_dates_alike():
    assert records.digest({"a": 5, "b": [1.0, True]}) == records.digest({"b": [1, True], "a": 5.0})
    assert records.digest({"a": True}) != records.digest({"a": 1})
    spec = runner.BacktestSpec("600000", start="20240102", stop_loss_pct=0, slippage_pct=0.05)
    same = runner.BacktestSpec("600000", start="2024-01-02", stop_loss_pct=None)
    assert records.settings_key(spec) == records.settings_key(same)


# ---------------------------------------------------------------- 折算 ----

@pytest.mark.parametrize("args", [
    (0.08, 500, -0.3, 5.0, 1, None), (0.08, 500, -0.3, 5.0, 40, 0.002), (0.02, 250, 0.1, 3.2, 12, None),
    (None, 10, None, None, 3, None), (0.05, 2, 0.0, 3.0, 5, None)])
def test_deflated_sharpe_is_the_research_algorithm(args):
    # 两页用的是同一份函数（研究页的 robust.py 从 server/quant/deflate.py 拿），不是各写一份
    for name in ("moments", "probabilistic_sharpe", "expected_max_sharpe", "deflated_sharpe", "tries_variance"):
        assert getattr(robust, name) is getattr(deflate, name), name
    assert deflate.deflated_sharpe(*args) == robust.deflated_sharpe(*args)
    r = np.random.default_rng(3).normal(0.001, 0.02, 300)
    assert deflate.moments(r) == robust.moments(r)
    assert deflate.tries_variance([1.2, 0.3, -0.5], 244) == robust.tries_variance([1.2, 0.3, -0.5], 244)


# ---------------------------------------------------------------- 账 ----

def _trial(key, symbol="600000.SH", skey="s1", sharpe=1.0):
    return {"try_key": key, "strategy_key": skey, "symbol": symbol, "strategy": "ma_cross", "sharpe": sharpe}


def test_ledger_counts_each_group_once_and_survives_artifact_cleanup(tmp_path):
    store = Store(tmp_path / "s.db")
    assert store.tries_since() is None
    assert store.save_tries([_trial("a"), _trial("b"), _trial("c", skey="s2")]) == 3
    assert store.save_tries([_trial("a", sharpe=None), _trial("b", sharpe=2.0)]) == 0       # 重复算不重复记
    assert store.tries_count(strategy_key="s1") == 2 and store.tries_count(symbol="600000.SH") == 3
    assert sorted(store.tries_sharpes("600000.SH")) == [1.0, 1.0, 2.0]                         # 没夏普的不盖掉旧的
    assert store.tries_known(["a", "x"]) == {"a"} and store.tries_since()
    for k in range(MAX_ARTIFACTS + 5):
        store.save_artifact("backtest", f"t{k}", {"k": k})
    assert len(store.list_artifacts(limit=1000)) == MAX_ARTIFACTS
    assert store.tries_count(symbol="600000.SH") == 3


def test_old_database_gets_the_ledger(tmp_path):
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.executescript("CREATE TABLE artifacts (id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, "
                     "created_at REAL NOT NULL, payload TEXT NOT NULL);"
                     "INSERT INTO artifacts VALUES ('old1', 'backtest', '旧的', 1.0, '{\"name\": \"x\"}');")
    db.close()
    store = Store(path)
    assert store.get_artifact("old1")["payload"] == {"name": "x"}
    assert store.save_tries([_trial("a")]) == 1 and store.tries_count(symbol="600000.SH") == 1


# ------------------------------------------------------------ 接口 ----

@pytest.fixture
def client(tmp_path, monkeypatch, random_frame):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path / "no-anthropic-profile"))
    sym = parse_symbol("600000")
    quote = {"symbol": "600000.SH", "name": "测试股份", "market": "CN", "kind": "stock", "price": 10.5, "lot_size": 100}
    long = make_frame(np.r_[random_frame["close"].to_numpy(), random_frame["close"].to_numpy()[::-1] * 1.01,
                            random_frame["close"].to_numpy() * 0.98, random_frame["close"].to_numpy()[::-1]][:1500],
                      start="2019-01-02")
    long["volume"] = np.linspace(1e6, 3e6, len(long))
    state = {"hist": History(sym, long, "total_return", "", [])}
    for target in (app_module.ds, app_module.runner.ds):
        monkeypatch.setattr(target, "resolve", lambda s: sym)
        monkeypatch.setattr(target, "get_quote", lambda s: dict(quote))
        monkeypatch.setattr(target, "get_history", lambda *a, **k: state["hist"])
    monkeypatch.setattr(program, "_cached", {"version": "9.9.9", "code": "c0de", "files": 1, "source": "bundle"})
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path / "data", agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=False)
    c = TestClient(create_app(settings), base_url="http://localhost:8000", client=("127.0.0.1", 50000),
                   headers={"X-Requested-With": "stockagent"})
    c.state = state
    yield c
    c.close()


def _tries(r):
    return {(it["strategy"], it["same_strategy"], it["same_symbol"], it["added"]) for it in r["provenance"]["tries"]["items"]}


def test_backtest_results_carry_program_data_and_tries(client):
    one = client.post("/api/backtest", json={"symbol": "600000", "strategy": "ma_cross", "start": "2021-01-04",
                                             "end": "2024-06-28"}).json()
    prov = one["provenance"]
    assert prov["program"] == {"version": "9.9.9", "code": "c0de", "files": 1, "source": "bundle"}
    assert [d["symbol"] for d in prov["data"]] == ["600000.SH"] and prov["data"][0]["first"] == one["period"]["start"]
    assert prov["data"][0]["bars"] == one["period"]["bars"]
    assert _tries(one) == {("ma_cross", 1, 1, 1)} and prov["tries"]["recorded"] is True
    assert "trials" not in prov and "targets" not in prov
    ds = prov["deflated"][0]
    assert ds["tries"] == 1 and ds["sharpe"] == one["metrics"]["sharpe"] and 0 <= ds["probability"] <= 1
    assert prov["lines"][0].startswith("程序：QPan金融终端 9.9.9（安装包")
    assert any(x.startswith("行情：600000.SH，腾讯财经日 K") for x in prov["lines"])
    assert "试过几组：测试股份的「双均线交叉」到现在试过 1 组，这只股票上各种策略一共试过 1 组（这次新添了 1 组）" in prov["lines"]
    _no_recommending(json.dumps(prov, ensure_ascii=False))

    again = client.post("/api/backtest", json={"symbol": "600000", "strategy": "ma_cross", "start": "2021-01-04",
                                               "end": "2024-06-28"}).json()
    assert _tries(again) == {("ma_cross", 1, 1, 0)}                                # 同一组再算：不重复记
    assert again["provenance"]["data"] == prov["data"]                            # 同一份行情，同一个摘要
    other = client.post("/api/backtest", json={"symbol": "600000", "strategy": "ma_cross", "start": "2021-01-04",
                                               "end": "2024-06-28", "params": {"fast": 10}}).json()
    assert _tries(other) == {("ma_cross", 2, 2, 1)}
    window = client.post("/api/backtest", json={"symbol": "600000", "strategy": "ma_cross", "start": "2022-01-04",
                                                "end": "2024-06-28"}).json()
    assert _tries(window) == {("ma_cross", 3, 3, 1)}                               # 换一段区间看也算多试了一组
    macd = client.post("/api/backtest", json={"symbol": "600000", "strategy": "macd", "start": "2021-01-04",
                                              "end": "2024-06-28"}).json()
    assert _tries(macd) == {("macd", 1, 4, 1)}
    assert macd["provenance"]["deflated"][0]["tries"] == 4                         # 折算按这只股票上各种策略的总组数
    custom = {"buy_when": "close > ma(close, 20)", "sell_when": "close < ma(close, 20)"}
    c1 = client.post("/api/backtest", json={"symbol": "600000", "strategy": "custom", "params": custom}).json()
    c2 = client.post("/api/backtest", json={"symbol": "600000", "strategy": "custom",
                                            "params": dict(custom, buy_when="close > ma(close, 30)")}).json()
    assert _tries(c1) == {("custom", 1, 5, 1)} and _tries(c2) == {("custom", 1, 6, 1)}   # 改了表达式是另一个策略

    client.state["hist"] = replace(client.state["hist"], df=client.state["hist"].df.assign(
        factor=lambda d: d["factor"] * 0.97))                                      # 后来除权：同样的请求，行情摘要变了
    later = client.post("/api/backtest", json={"symbol": "600000", "strategy": "ma_cross", "start": "2021-01-04",
                                               "end": "2024-06-28"}).json()
    assert later["provenance"]["data"][0]["digest"] != prov["data"][0]["digest"]

    reopened = client.get(f"/api/artifacts/{one['id']}").json()
    assert reopened["provenance"] == prov


def test_every_grid_cell_counts_and_compare_and_rl(client):
    opt = client.post("/api/backtest/optimize", json={"symbol": "600000", "strategy": "ma_cross", "start": "2020-01-02",
                                                      "grid": {"fast": [3, 5, 8, 10], "slow": [20, 30, 60]}, "top_n": 2}).json()
    assert len(opt["top"]) == 2
    (item,) = opt["provenance"]["tries"]["items"]
    assert item["added"] == 12 + 2 and item["same_strategy"] == 14                 # 样本内 12 组全算，样本外又看了 2 组
    assert opt["provenance"]["deflated"][0]["label"] == "样本内排第一的那组"
    assert opt["provenance"]["deflated"][0]["tries"] == 14
    redo = client.post("/api/backtest/optimize", json={"symbol": "600000", "strategy": "ma_cross", "start": "2020-01-02",
                                                       "grid": {"fast": [3, 5, 8, 10], "slow": [20, 30, 60]},
                                                       "objective": "return", "top_n": 2}).json()
    assert redo["provenance"]["tries"]["items"][0]["same_strategy"] <= 16          # 换个排序指标：算的还是那 12 组

    cmp_ = client.post("/api/backtest/compare", json={"symbols": ["600000"], "start": "2020-01-02", "variants": [
        {"strategy": "buy_hold"}, {"strategy": "macd"}, {"strategy": "rsi"}]}).json()
    prov = cmp_["provenance"]
    assert len(prov["data"]) == 1 and sum(it["added"] for it in prov["tries"]["items"]) == 3
    assert [d["label"] for d in prov["deflated"]] == [r["label"] for r in cmp_["rows"]]
    assert any(x.startswith("折算夏普（按各自那只股票上试过的组数折算以后") for x in prov["lines"])

    body = {"symbol": "600000", "start": "2019-01-02", "episodes": 10, "monkeys": 1}
    rl1 = client.post("/api/backtest/rl", json=body).json()
    assert _tries(rl1) == {("rl", 1, rl1["provenance"]["tries"]["items"][0]["same_symbol"], 1)}
    assert client.post("/api/backtest/rl", json=body).json()["provenance"]["tries"]["items"][0]["added"] == 0
    rl3 = client.post("/api/backtest/rl", json=dict(body, preset="cyber")).json()
    rl4 = client.post("/api/backtest/rl", json=dict(body, seed=8)).json()
    assert [r["provenance"]["tries"]["items"][0]["same_strategy"] for r in (rl3, rl4)] == [2, 3]
    assert rl4["provenance"]["deflated"][0]["label"] == "猴群在测试期的"


def test_old_results_say_no_record(client):
    store = client.app.state.store
    for kind in records.KINDS:
        aid = store.save_artifact(kind, "以前的", {"type": kind, "name": "x"})
        got = client.get(f"/api/artifacts/{aid}").json()
        assert got["provenance"] == records.missing() and "没有记录" in got["provenance"]["lines"][0]


def test_assistant_tools_record_and_external_calls_do_not(client):
    store = client.app.state.store
    ctx = tools.ToolContext(store)
    out = tools.execute("run_backtest", {"symbol": "600000", "strategy": "rsi"}, ctx)
    assert not out.is_error and out.data["recorded"] is True
    assert out.data["tries"] == [{"symbol": "600000.SH", "strategy": "rsi", "same_strategy": 1, "same_symbol": 1, "added": 1}]
    assert out.data["deflated_sharpe"][0]["tries"] == 1
    assert store.tries_count(symbol="600000.SH") == 1

    ro = tools.ToolContext(catalog.ReadOnlyStore(store))                 # 外部 AI 经 MCP：只读
    ext = tools.execute("run_backtest", {"symbol": "600000", "strategy": "macd"}, ro)
    assert not ext.is_error and ext.data["recorded"] is False and "没有记进本机的账" in ext.data["note"]
    assert ext.data["tries"][0]["same_symbol"] == 2 and ext.data["tries"][0]["same_strategy"] == 1
    assert store.tries_count(symbol="600000.SH") == 1                     # 账没动
    for name, args in (("optimize_strategy", {"symbol": "600000", "strategy": "ma_cross", "grid": {"fast": [5, 10]}}),
                       ("compare_backtests", {"symbols": ["600000"], "variants": [{"strategy": "macd"}]}),
                       ("run_rl_experiment", {"symbol": "600000", "episodes": 10, "monkeys": 1, "start": "2019-01-02"})):
        r = tools.execute(name, args, ro)
        assert not r.is_error and r.data["recorded"] is False, r.data
    assert store.tries_count(symbol="600000.SH") == 1


def test_texts_keep_the_wording_rules():
    _no_recommending(json.dumps(records.TEXTS, ensure_ascii=False))
    assert records.notes({"tries": {"recorded": False, "since": None}})[-1] == records.TEXTS["readonly"]


# ------------------------------------------------------ 研究运行记录 ----

OLD_RUNS = """CREATE TABLE runs (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, created_at TEXT NOT NULL, place TEXT NOT NULL,
    pool TEXT NOT NULL DEFAULT '', strategy_key TEXT NOT NULL DEFAULT '', spec TEXT NOT NULL DEFAULT '{}',
    code TEXT NOT NULL DEFAULT '', data TEXT NOT NULL DEFAULT '{}', summary TEXT NOT NULL DEFAULT '{}', size INTEGER DEFAULT 0);
INSERT INTO runs (id, kind, title, created_at, place) VALUES ('abc', 'factor', '旧的一次', '2026-12-01T10:00:00', 'local');"""


def test_old_research_db_opens_and_gets_the_program_column(tmp_path, monkeypatch):
    root = tmp_path / "research"
    root.mkdir()
    raw = sqlite3.connect(root / "research.db")
    raw.executescript(OLD_RUNS)
    raw.close()
    (root / "runs").mkdir()
    (root / "runs" / "abc.json.gz").write_bytes(gzip.compress(b'{"spec": {}}'))
    monkeypatch.setattr(program, "_cached", {"version": "9.9.9", "code": "c0de", "source": "bundle"})
    db = ResearchDB(root / "research.db")
    runs = Runs(db, root)
    Runs(db, root)                                                       # 再开一次（笔记本内核也开着这个库）
    old = runs.get("abc", with_result=False)
    assert old["program"] == {} and old["program_text"] == NO_PROGRAM
    runs.save("def", "factor", "新的一次", {"spec": {"kind": "factor", "pool": "p"}})
    new = runs.get("def", with_result=False)
    assert new["program"] == {"version": "9.9.9", "code": "c0de", "source": "bundle"}
    assert new["program_text"] == "QPan金融终端 9.9.9（安装包；代码摘要 c0de）"
    exported = {"version": "9.9.8", "code": "beef", "source": "source", "commit": "1234567890abc", "dirty": False}
    runs.save("aaa", "backtest", "Colab 的", {"spec": {}, "colab": {"job_id": "j", "program": exported}}, place="colab")
    runs.save("bbb", "backtest", "Colab 的", {"spec": {}, "colab": {"job_id": "j"}}, place="colab")
    got = {r["id"]: r for r in runs.list()}
    assert got["aaa"]["program"]["colab"] == exported and "导出笔记本时的那一份：QPan金融终端 9.9.8（从源码跑的，提交 1234567890" \
        in got["aaa"]["program_text"]
    assert got["bbb"]["program"]["colab"] is None and NO_COLAB_PROGRAM in got["bbb"]["program_text"]
    db.close()


# ------------------------------------------------------------ Colab ----

def test_colab_import_hands_over_the_program_that_exported(tmp_path, monkeypatch):
    """导出时的程序只记在本机的导出记录里（不进笔记本），导回时交给处理函数（Imported.exported_by）；
    这一项加上以前导出的任务导回时是 None。"""
    from .test_runtime_colab import exported, make_colab, run_harness, toy_job
    marker = {"version": "9.9.9", "code": "feedc0de1234abcd", "source": "bundle"}
    monkeypatch.setattr(program, "_cached", dict(marker))
    col = make_colab(tmp_path)
    job_id = col.export_job(toy_job())["job_id"]
    nb_path, data_zip = exported(col, job_id)
    assert marker["code"] not in nb_path.read_text(encoding="utf-8")
    assert json.loads((col.root / job_id / "export.json").read_text(encoding="utf-8"))["program"] == marker
    out = run_harness(tmp_path, nb_path, uploads=[data_zip] if data_zip else [])
    assert out["ok"], out["stderr"]
    blob = (tmp_path / "run" / "downloads" / f"{job_id}-result.zip").read_bytes()
    seen = []
    col.on_import("toy", lambda imp: seen.append(imp.exported_by) or {"text": "收到"})
    col.import_result(blob)
    assert seen == [marker]

    record = json.loads((col.root / job_id / "export.json").read_text(encoding="utf-8"))
    del record["program"]                                            # 像这一项加上以前导出的
    (col.root / job_id / "export.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    (col.root / job_id / "import.json").unlink()
    col.import_result(blob)
    assert seen == [marker, None]


def _research_panel(member=None):
    from stockagent.server.research.warehouse import Panel
    rng = np.random.default_rng(11)
    dates = np.arange(np.datetime64("2024-01-02"), np.datetime64("2024-01-12"))
    close = np.round(10 + rng.normal(0, 1, (len(dates), 3)).cumsum(axis=0), 2)
    flags = np.zeros(close.shape, dtype=bool)
    return Panel("p", "CN", ["600000.SH", "600004.SH", "600006.SH"], ["甲", "乙", "丙"], np.full(3, 100), dates, close, close,
                 close, close, np.ones_like(close), np.ones_like(close), flags, flags, flags, flags, member=member)


def test_research_fingerprint_counts_the_member_list_only_when_there_is_one():
    """「按当时的成分股」的池（panel.member）：名单不同摘要就不同；没有名单的池摘要和加名单以前一模一样。"""
    from stockagent.server.research.runs import fingerprint
    plain = fingerprint(_research_panel())
    assert plain["digest"] == "012352e81d10b716"                  # 改之前的算法算的（日期、代码、收盘价、因子），已有的记录对得上
    member = np.ones((10, 3), dtype=bool)
    member[:5, 2] = False                                          # 第三只前五天不在名单里
    other = member.copy()
    other[3, 0] = False
    with_list = fingerprint(_research_panel(member))
    assert with_list["digest"] != plain["digest"]
    assert fingerprint(_research_panel(member.copy()))["digest"] == with_list["digest"]
    assert fingerprint(_research_panel(other))["digest"] != with_list["digest"]
    assert fingerprint(_research_panel(member.astype(np.uint8)))["digest"] == with_list["digest"]   # 按真假算，和存成什么类型无关
    assert {k: v for k, v in with_list.items() if k != "digest"} == {k: v for k, v in plain.items() if k != "digest"}
    sliced = _research_panel(member).slice(0, 4)                   # 截一段：名单跟着截
    assert fingerprint(sliced)["digest"] != fingerprint(_research_panel().slice(0, 4))["digest"]
