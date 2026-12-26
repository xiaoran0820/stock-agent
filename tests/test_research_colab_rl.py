"""强化学习调参放到 Colab 上跑（方案 8.9，colab_rl.py、colab_jobs.py）。合成行情、缩小的设置，不联网。
**没有在真的 Colab 上跑过。**

- 行情打成 npz 再还原，rl_tune 算出来的数一模一样；
- Colab 上的入口（分小段存进度，再交给 rl_tune.search 汇总）和直接调 rl_tune 的结果一样；断了重跑不再算；
- 导出的笔记本在本机一个干净的进程里一格一格跑（google.colab 用替身，stockagent 只许从导出的源码 import），导回以后
  记成一次运行，成绩和本机直接调 rl_tune 的一样；
- 挑选用到了测试期的数据（故意做一个偷看未来的特征）查得出来，照样记下但标明没过；
- 结果被改过（冠军不是第一名、取的档不对、测试期缺股票……）就拒收；复权没取到的不导出；
- 导出的文件里没有任何密钥。
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from stockagent.backtest import rl, rl_tune, runner
from stockagent.data.service import History
from stockagent.markets import parse_symbol
from stockagent.server.research import colab_rl
from stockagent.server.research.colab_jobs import ColabJobs
from stockagent.server.research.common import ResearchError
from stockagent.server.runtime.colab import Colab, Imported
from stockagent.server.runtime.process import RuntimeProblem

from .test_research_colab import colab_run, exported, plain, run_notebook
from .test_research_warehouse import make_research
from .test_rl import regime_frame, walk_frame
from .test_runtime_colab import ENV, FAKE, _everything, _store_fake_secrets

# 缩小的一次调参：两只股票（一只调参、一只检验），两个旋钮各三档，两段验证，一个种子
TINY = rl_tune.Round(9, "2022-06-30", "cyber", ("600000",), ("600001",), folds=((0.4, 0.55), (0.55, 0.7)),
                     seeds=(3,), test_seeds=(3,), sweep={"cost_mult": (1.0, 4.0, 8.0), "miss": (0.0, 0.1, 0.5)})
SMALL = {"episodes": 12, "monkeys": 1}
EVENT = {"date": "2018-06-01", "ratio": np.float64(0.98), "text": "10派2元"}


@pytest.fixture
def market(monkeypatch):
    """合成行情（不联网）：600000 涨跌交替，600001 随机游走；degraded 里的代码当复权没取到。"""
    frames = {"600000.SH": regime_frame(1), "600001.SH": walk_frame(2)}
    degraded: set = set()

    def hist(sym, *a, **k):
        return History(sym, frames[sym.canonical], "total_return", "", [dict(EVENT)],
                       degraded=sym.canonical in degraded)

    monkeypatch.setattr(runner.ds, "resolve", lambda s: parse_symbol(s) if isinstance(s, str) else s)
    monkeypatch.setattr(runner.ds, "get_quote", lambda s: {"name": "测试" + s.code[-2:], "lot_size": 100})
    monkeypatch.setattr(runner.ds, "get_history", hist)
    return {"frames": frames, "degraded": degraded}


def load(rd=TINY) -> dict:
    return rl_tune.load(list(rd.tune) + list(rd.holdout), rd.end)


@pytest.fixture
def setup(tmp_path, market):
    r = make_research(tmp_path)
    col = Colab(tmp_path / "runtime" / "colab", files_dir=tmp_path / "runtime" / "files", settings_dir=tmp_path)
    jobs = ColabJobs(r)
    jobs.attach(col)
    return r, col, jobs


class Store:
    """本机直接跑入口函数时用的进度：存在内存里，再跑一遍时算过的直接拿。"""

    def __init__(self) -> None:
        self.saved, self.computed, self.reused = {}, 0, 0

    def step(self, key, fn, *args, **kwargs):
        k = json.dumps(key)
        if k in self.saved:
            self.reused += 1
            return self.saved[k]
        self.saved[k] = fn(*args, **kwargs)
        self.computed += 1
        return self.saved[k]


def entry(tmp_path, data: dict, progress=None, name="side") -> dict:
    """在本进程里直接跑 Colab 上的入口（不经笔记本）。"""
    work = tmp_path / name
    (work / "data").mkdir(parents=True, exist_ok=True)
    (work / "out").mkdir(exist_ok=True)
    (work / "data" / colab_rl.BASKET_FILE).write_bytes(colab_rl.pack_basket(data))
    params = colab_rl.tune_params(TINY, workers=1, **SMALL)
    return colab_rl.run_tune(json.loads(json.dumps(params)), work / "data", work / "out", progress or Store())


_RESULT: dict = {}


def tiny_result(tmp_path, data: dict) -> dict:
    """入口跑出的结果（JSON 往返过一次，和导回时拿到的一样）。几个拒收的测试共用一份，各自拿一份副本去改。"""
    if "json" not in _RESULT:
        _RESULT["json"] = json.dumps(entry(tmp_path, data))
    return json.loads(_RESULT["json"])


def direct(data: dict, monkeypatch) -> dict:
    """本机直接调 rl_tune（和命令行同样的几步），给入口和导回的结果对照。"""
    tune = {s: data[s] for s in TINY.tune}
    res = rl_tune.search(tune, 1, base=TINY.base, sweep=TINY.sweep, folds=TINY.folds, seeds=TINY.seeds, **SMALL)
    cands = {"default": rl_tune.base_reward(TINY.base), "first_best": res["first_best"], "best": res["best"]}
    with monkeypatch.context() as m:
        m.setattr(rl_tune, "EPISODES", SMALL["episodes"])
        m.setattr(rl_tune, "MONKEYS", SMALL["monkeys"])
        tests = rl_tune.final_test(data, cands, 1, TINY.test_seeds)
    return colab_rl.clean({"table": res["table"], "best": res["best"], "first_best": res["first_best"],
                           "levels": res["levels"], "default": rl_tune.summarize(res["evaluation"], cands["default"]),
                           "vs_default": res["vs_default"], "test": tests})


def imported(jobs: ColabJobs, exp: dict, result: dict, info=None) -> Imported:
    rec = jobs.colab.get(exp["job_id"])
    return Imported(job_id=exp["job_id"], kind="rl_tune", title=rec["title"], meta=rec["meta"], result=result, files={},
                    info=info or {"colab": True, "python": "3.12.0", "seconds": 600.0})


# ---------------------------------------------------------------- 数据 ----

def test_the_basket_survives_the_trip_through_npz(market):
    data = load()
    back = colab_rl.unpack_basket(colab_rl.pack_basket(data))
    assert list(back) == list(data) == ["600000", "600001"]
    for code, (bt, p) in data.items():
        bt2, p2 = back[code]
        assert bt2 == bt and isinstance(bt2.end, type(bt.end))
        pd.testing.assert_frame_equal(p2.hist.df, p.hist.df, check_exact=True)
        assert (p2.sym, p2.name, p2.i0, p2.i1, p2.cfg, p2.capital_auto, p2.notes) == \
               (p.sym, p.name, p.i0, p.i1, p.cfg, p.capital_auto, p.notes)
        h, h2 = p.hist, p2.hist
        assert (h2.symbol, h2.quality, h2.note, h2.events, h2.fetched_at, h2.exhausted, h2.degraded) == \
               (h.symbol, h.quality, h.note, h.events, h.fetched_at, h.exhausted, h.degraded)
    tune = {s: data[s] for s in TINY.tune}
    again = {s: back[s] for s in TINY.tune}
    kw = dict(base=TINY.base, sweep=TINY.sweep, folds=TINY.folds, seeds=TINY.seeds, **SMALL)
    first, second = rl_tune.search(tune, 1, **kw), rl_tune.search(again, 1, **kw)
    assert first["table"] == second["table"] and first["evaluation"]["bh"] == second["evaluation"]["bh"]
    page = rl.run_prepared(data["600001"][1], data["600001"][0], rl.PRESETS["calm"], 12, 1, 3, 0.7)
    page2 = rl.run_prepared(back["600001"][1], back["600001"][0], rl.PRESETS["calm"], 12, 1, 3, 0.7)
    assert page2["vote"] == page["vote"] and page2["random"] == page["random"] and page2["notes"] == page["notes"]


def test_columns_that_are_not_numbers_are_refused(market):
    data = load()
    bt, prep = data["600000"]
    df = prep.hist.df.copy()
    df["memo"] = "x"
    bad = {"600000": (bt, dataclasses.replace(prep, hist=dataclasses.replace(prep.hist, df=df)))}
    with pytest.raises(ResearchError, match="不是数字或日期"):
        colab_rl.pack_basket(bad)


# ---------------------------------------------------------------- Colab 上的入口 ----

def test_the_colab_entry_gives_what_rl_tune_gives_and_resumes(tmp_path, market, monkeypatch):
    data = load()
    store = Store()
    got = entry(tmp_path, data, store)
    want = direct(data, monkeypatch)
    for key in ("table", "best", "first_best", "levels", "default", "vs_default", "test"):
        assert got[key] == want[key], key
    assert (rl_tune.EPISODES, rl_tune.MONKEYS) == (150, 5)                 # 测试用的小设置算完就改回去
    assert got["tried"]["first"] + got["tried"]["second"] >= len(got["table"])
    assert got["check"]["symbol"] == "600000" and got["check"]["rows"]
    assert all(r["before"] == r["after"] for r in got["check"]["rows"] + got["check"]["bh"])
    assert store.computed > 3

    monkeypatch.setattr(rl_tune, "score_window", lambda *a, **k: pytest.fail("算过的不该再算"))
    monkeypatch.setattr(rl, "run_prepared", lambda *a, **k: pytest.fail("检验过的不该再算"))
    again = entry(tmp_path, data, store)                                    # 断了重跑：每一段都拿存下的
    assert again == got and store.reused == store.computed

    res = colab_rl.read_result(json.loads(json.dumps(got)), {"params": colab_rl.tune_params(TINY, workers=1, **SMALL)})
    assert res["check"]["ok"] is True and "一模一样" in res["check"]["text"]
    assert res["test_summary"]["holdout"]["best"]["stocks"] == 1 and res["test_vs_default"]["tune"]["best"]["stocks"] == 1


# ---------------------------------------------------------------- 一整圈 ----

def test_a_tune_round_on_colab_comes_back_with_the_same_numbers(tmp_path, setup, monkeypatch):
    r, col, jobs = setup
    data = load()
    exp = jobs.export_tune(TINY, data, workers=1, **SMALL)
    job_id = exp["job_id"]
    assert exp["kind"] == "rl_tune" and exp["title"] == "Colab 训练｜强化学习调参第 9 次"
    assert any("调参用：600000；检验用：600001" in d for d in exp["describe"])
    assert any("不带任何密钥" in d for d in exp["describe"]) and any("这是重跑" in d for d in exp["describe"])
    assert colab_rl.long_run_note() in exp["describe"] and colab_rl.rerun_note(TINY) in exp["describe"]   # 和导出前的同一份
    nb, uploads = exported(col, exp)
    cells = json.loads(nb.read_text(encoding="utf-8"))["cells"]
    assert any("stockagent/backtest/rl_tune.py" in c["source"] for c in cells)

    out = run_notebook(tmp_path, nb, uploads=uploads)
    assert out["ok"], out["stderr"][-3000:]
    assert "单项搜索" in out["stdout"] and "组合搜索" in out["stdout"] and "测试期检验" in out["stdout"]
    info = col.import_result(Path(out["downloads"][0]).read_bytes())
    assert info["again"] is False and info["text"] == "记成了一次运行：强化学习调参第 9 次（Colab）"

    run = colab_run(r, "rl_tune")
    assert run["kind_name"] == "强化学习调参" and run["place_name"] == "Colab"
    got = r.runs.result(run["id"])
    rec = r.runs.get(run["id"], with_result=False)      # 导出笔记本时是哪个程序：记进了这次运行（2026-12-26）
    assert isinstance(got["colab"]["program"], dict) and rec["program"]["colab"] == got["colab"]["program"]
    assert "在 Colab 上跑的代码是导出笔记本时的那一份" in rec["program_text"]
    want = plain(direct(data, monkeypatch))                 # 运行记录里的数按研究模块的规矩存（plain 一样处理）
    for key in ("table", "best", "first_best", "levels", "default", "vs_default"):
        assert got["tune"][key] == want[key], key
    assert got["tune"]["test"] == plain({c: {t: colab_rl._test_row(v) for t, v in rows.items()}
                                         for c, rows in direct(data, monkeypatch)["test"].items()})
    assert got["lookahead"]["ok"] is True and got["tries"] == len(want["table"])
    assert got["notes"][0].startswith("这次调参是在 Colab 上跑的") and got["notes"][1].startswith("查过了")
    assert any(n.startswith("一共试了") and "样本外" in n for n in got["notes"])
    assert any("检验用的 1 只股票在测试期上" in n and "买入持有" in n for n in got["notes"])
    assert "策略是纪律，不是预测" in got["notes"][-2] and "没有一种稳定跑赢买入持有" in got["notes"][-1]
    assert run["summary"]["tries"] == got["tries"] and run["summary"]["lookahead_ok"] is True
    assert col.import_result(Path(out["downloads"][0]).read_bytes())["again"] is True
    with pytest.raises(ResearchError, match="只能存成「结果」"):
        r.library.save_request({"name": "调参", "run": run["id"], "kind": "strategy"})
    assert r.library.save_request({"name": "调参", "run": run["id"]})["kind"] == "result"


# ---------------------------------------------------------------- 查测试期 ----

def test_a_selection_that_peeks_at_the_test_period_is_caught(tmp_path, setup, monkeypatch):
    r, col, jobs = setup
    data = load()
    exp = jobs.export_tune(TINY, data, workers=1, **SMALL)
    real = rl._features

    def peeking(df):                    # 故意偷看：第一个特征换成 300 天以后的涨跌
        feats = real(df).copy()
        close = df["close"].to_numpy(dtype=float)
        feats[:, 0] = np.concatenate([close[300:] / close[:-300] - 1, np.zeros(300)])
        return feats

    monkeypatch.setattr(rl, "_features", peeking)
    result = entry(tmp_path, data)
    monkeypatch.setattr(rl, "_features", real)
    out = jobs.import_tune(imported(jobs, exp, json.loads(json.dumps(result))))
    assert out["lookahead_ok"] is False and "不能信" in out["text"]
    got = r.runs.result(out["run_id"])
    assert got["lookahead"]["ok"] is False and got["notes"][1].startswith("没过查测试期的检查")
    assert "处变了" in got["notes"][1]


# ---------------------------------------------------------------- 拒收 ----

def _swap_best(res):
    res["best"] = res["table"][1]["reward"]


def _reorder(res):
    res["table"].reverse()


def _drop_row(res):                     # 去掉组合搜索才有的一组
    first = {rl_tune._key(r) for r in rl_tune.sweep_rewards(rl_tune.base_reward("cyber"), TINY.sweep)}
    res["table"] = [r for r in res["table"] if rl_tune._key(r["reward"]) in first] + \
                   [r for r in res["table"] if rl_tune._key(r["reward"]) not in first][1:]
    res["table"].sort(key=lambda r: -r["score"])


def _first_best(res):
    keys = {rl_tune._key(r) for r in rl_tune.sweep_rewards(rl_tune.base_reward("cyber"), TINY.sweep)}
    res["first_best"] = next(r["reward"] for r in res["table"] if rl_tune._key(r["reward"]) in keys
                             and rl_tune._key(r["reward"]) != rl_tune._key(res["first_best"]))


def _levels(res):
    res["levels"]["miss"] = [0.0, 0.5] if res["levels"]["miss"] != [0.0, 0.5] else [0.1, 0.5]


def _no_test(res):
    del res["test"]["600001"]


def _extra_knob(res):
    res["table"][0]["reward"]["bonus"] = 1.0


def _default(res):
    res["default"]["score"] = 9.9


def _round(res):
    res["round"] = 1


@pytest.mark.parametrize("damage, match", [
    (_swap_best, "组合冠军不是成绩表的第一名"),
    (_reorder, "没有按验证期的平均夏普从高到低排"),
    (_drop_row, "成绩表里的奖惩和搜索的规矩对不上"),
    (_first_best, "单项冠军不是单项搜索里分数最高的那组"),
    (_levels, "组合搜索取的档和单项搜索的成绩对不上"),
    (_no_test, "测试期的成绩缺了 600001"),
    (_extra_knob, "旋钮和这份代码对不上"),
    (_default, "基准方案的成绩"),
    (_round, "哪一次调参"),
])
def test_tampered_results_are_refused(tmp_path, setup, damage, match):
    r, col, jobs = setup
    data = load()
    exp = jobs.export_tune(TINY, data, workers=1, **SMALL)
    result = tiny_result(tmp_path, data)
    damage(result)
    with pytest.raises(RuntimeProblem, match=match):
        jobs.import_tune(imported(jobs, exp, result))
    assert not r.runs.list(kind="rl_tune")


def test_a_check_with_missing_rows_is_recorded_as_not_passing(tmp_path, setup):
    r, col, jobs = setup
    data = load()
    exp = jobs.export_tune(TINY, data, workers=1, **SMALL)
    result = tiny_result(tmp_path, data)
    result["check"]["rows"] = result["check"]["rows"][:1]
    out = jobs.import_tune(imported(jobs, exp, result))
    assert out["lookahead_ok"] is False
    assert "记录不全" in r.runs.result(out["run_id"])["lookahead"]["text"]


# ---------------------------------------------------------------- 导出 ----

def test_the_export_job_fetches_the_round_and_refuses_unadjusted_prices(tmp_path, setup, market, monkeypatch):
    r, col, jobs = setup
    monkeypatch.setattr(rl_tune, "ROUNDS", {9: TINY})
    with pytest.raises(ResearchError, match="没有这一次"):
        jobs.export({"what": "rl_tune", "spec": {"round": 2}})
    start = jobs.export({"what": "rl_tune", "spec": {"round": 9}})
    job = r.jobs.get(start["job"]["id"])
    assert job.wait(60) and job.state == "done", job.error
    exp = job.result
    assert exp["kind"] == "rl_tune" and exp["downloads"][0]["url"].endswith(".ipynb")
    meta = col.get(exp["job_id"])["meta"]
    assert meta["params"]["episodes"] == rl_tune.EPISODES and meta["params"]["monkeys"] == rl_tune.MONKEYS
    assert meta["params"]["workers"] == 0 and set(meta["stocks"]) == {"600000", "600001"}
    assert meta["stocks"]["600000"]["name"] == "测试00"

    market["degraded"].add("600001.SH")
    start = jobs.export({"what": "rl_tune", "spec": {"round": 9}})
    job = r.jobs.get(start["job"]["id"])
    assert job.wait(60) and job.state == "failed" and "复权数据暂时没取到：600001" in job.error


def test_what_can_go_to_colab_lists_the_tune_rounds(setup):
    r, col, jobs = setup
    view = jobs.what_view()
    assert {"id": "rl_tune", "name": "强化学习调参（重跑 rl_tune 的一次）"} in view["what"]
    rounds = {x["round"]: x for x in view["rl_tune_rounds"]}
    assert set(rounds) == set(rl_tune.ROUNDS) and rounds[2]["holdout"] == 16 and rounds[2]["seeds"] == 3
    for no, rd in rl_tune.ROUNDS.items():                    # 点导出之前就看得到：要联网取多少、要跑多久、是重跑
        notes = rounds[no]["notes"]
        n = len(set(rd.tune) | set(rd.holdout))
        assert len(notes) == 3 and all(isinstance(x, str) and x.endswith("。") for x in notes)
        assert f"联网取这 {n} 只股票截止 {rd.end} 的 10 年日线" in notes[0] and "A 股复权接口取得太密会暂时拒绝" in notes[0]
        assert notes[1] == colab_rl.long_run_note() and "Colab 免费版" in notes[1]
        assert notes[2] == colab_rl.rerun_note(rd) and f"第 {no} 次" in notes[2] and "不是新的检验" in notes[2]
    a_shares = sum(parse_symbol(c).exchange in ("SH", "SZ", "BJ") for c in set(rl_tune.ROUNDS[2].tune) | set(rl_tune.ROUNDS[2].holdout))
    assert f"其中 {a_shares} 只是 A 股" in rounds[2]["notes"][0]
    only_us = rl_tune.Round(8, "2022-06-30", "cyber", ("AAPL",), ("MSFT",), folds=((0.4, 0.55),), seeds=(1,),
                            test_seeds=(1,), sweep={})
    assert "A 股" not in colab_rl.round_notes(only_us)[0]    # 没有 A 股就不提复权接口


def test_tune_exports_carry_no_secrets(tmp_path, setup, monkeypatch):
    r, col, jobs = setup
    _store_fake_secrets(tmp_path, monkeypatch)
    assert FAKE["ai"] in col.known_secrets()
    exp = jobs.export_tune(TINY, load(), workers=1, **SMALL)
    secrets = [v.encode() for v in list(FAKE.values()) + list(ENV.values())]
    blobs = _everything(col, exp["job_id"])
    assert blobs and not any(s in b for s in secrets for b in blobs)
    assert not any(s.decode() in json.dumps(exp, ensure_ascii=False) for s in secrets)
