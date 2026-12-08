"""研究模块的本地数据仓：下载能续、能停、失败会重试并记下原话；读成面板；涨跌停标记；导出。全部用合成数据，不联网。"""

from __future__ import annotations

import threading
import time
from datetime import date, datetime

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from stockagent.data.http import DataError
from stockagent.markets import CN_TZ, parse_symbol
from stockagent.server import registry
from stockagent.server.research import warehouse as wh
from stockagent.server.research.common import ResearchError
from stockagent.server.research.jobs import Cancelled, Job
from stockagent.server.research.service import Research
from stockagent.server.research.synthetic import synthetic_bars

CODES = ["600000", "600036", "000001", "300750"]


class FakeSource:
    """假的数据源：记下取了哪些；可以让某只先失败几次，或者一直失败。"""

    def __init__(self, flaky: dict[str, int] | None = None, broken: dict[str, str] | None = None,
                 gate: threading.Event | None = None) -> None:
        self.calls: list[str] = []
        self.flaky = dict(flaky or {})
        self.broken = dict(broken or {})
        self.gate = gate

    def __call__(self, symbol: str, start: date) -> wh.Bars:
        self.calls.append(symbol)
        if self.gate is not None:
            self.gate.wait(5)
        if symbol in self.broken:
            raise DataError(self.broken[symbol])
        if self.flaky.get(symbol, 0) > 0:
            self.flaky[symbol] -= 1
            raise DataError("数据源 web.ifzq.gtimg.cn 返回 HTTP 502")
        listed = date(2019, 3, 4) if symbol.startswith("300750") else None
        return synthetic_bars(symbol, start, date(2020, 12, 31), listed=listed)


def make_research(tmp_path, source=None, **kw) -> Research:
    return Research(tmp_path, fetch=source or FakeSource(), quotes=lambda syms: {s: {"name": "名字" + s[:3], "lot": 0} for s in syms},
                    members=lambda pdef: (["600000.SH", "600036.SH"], 0, "测试名单"), pause=0.0,
                    retry_waits=(0.0, 0.0), **kw)


def run_download(r: Research, pool: str = "", **kw) -> Job:
    out = r.start_download(pool, **kw)
    job = r.jobs.get(out["job"]["id"])
    assert job.wait(20)
    return job


def test_download_custom_pool_then_resume_skips_fresh(tmp_path):
    src = FakeSource()
    r = make_research(tmp_path, src)
    job = run_download(r, symbols=CODES, name="四只", start="2018-01-01")
    assert job.state == "done", job.error
    res = job.result
    assert res["fetched"] == 4 and res["failed"] == {} and res["skipped"] == 0
    assert any("幸存者偏差" in n for n in res["notes"])
    stored = {p["id"]: p for p in r.warehouse.status()}
    pool_id = res["pool"]
    assert stored[pool_id]["stored"] == 4 and stored[pool_id]["fresh"] == 4 and not stored[pool_id]["needs_update"]
    assert len(src.calls) == 4

    again = run_download(r, pool_id)                      # 再点一次：都是最新的，一只也不取
    assert again.state == "done" and again.result["fetched"] == 0 and again.result["skipped"] == 4
    assert len(src.calls) == 4

    # 一只变旧（取的时间早于最近一次日 K 定下来）：只取它
    r.db.execute("UPDATE symbols SET fetched_at=0 WHERE symbol='600036.SH'")
    third = run_download(r, pool_id)
    assert third.result["fetched"] == 1 and src.calls[-1] == "600036.SH"


def test_flaky_symbol_is_retried_and_broken_one_keeps_the_sources_words(tmp_path):
    src = FakeSource(flaky={"600036.SH": 2}, broken={"000001.SZ": "数据源 finance.sina.com.cn 返回 HTTP 403"})
    r = make_research(tmp_path, src)
    job = run_download(r, symbols=CODES)
    assert job.state == "done"
    assert job.result["failed"] == {"000001.SZ": "数据源 finance.sina.com.cn 返回 HTTP 403"}
    assert src.calls.count("600036.SH") == 3                # 失败两次，第三次取到
    assert src.calls.count("000001.SZ") == 3                # 重试用完
    view = r.warehouse.symbols_view(job.result["pool"])
    row = next(s for s in view["symbols"] if s["symbol"] == "000001.SZ")
    assert "HTTP 403" in row["error"] and row["bars"] == 0
    # 再点一次只取没取到的那只
    src.broken.clear()
    again = run_download(r, job.result["pool"])
    assert again.result["fetched"] == 1 and again.result["failed"] == {}


def test_missing_code_is_not_retried(tmp_path):
    src = FakeSource(broken={"600036.SH": "找不到 600036.SH 的 K 线"})
    r = make_research(tmp_path, src)
    job = run_download(r, symbols=CODES)
    assert src.calls.count("600036.SH") == 1


def test_download_can_be_stopped_and_resumed(tmp_path):
    gate = threading.Event()
    src = FakeSource(gate=gate)
    r = make_research(tmp_path, src)
    out = r.start_download("", symbols=CODES)
    job = r.jobs.get(out["job"]["id"])
    while not src.calls:                                  # 第一只正在取
        time.sleep(0.01)
    assert r.jobs.cancel(job.id)
    gate.set()
    assert job.wait(10)
    assert job.state == "cancelled"
    done = r.warehouse.status()[0]["stored"]
    assert done == 1                                      # 取完的那只落盘了，后面的没取
    again = run_download(r, out["pool"]["id"])
    assert again.state == "done" and again.result["fetched"] == 3 and again.result["skipped"] == 1


def test_same_download_is_not_queued_twice(tmp_path):
    gate = threading.Event()
    r = make_research(tmp_path, FakeSource(gate=gate))
    first = r.start_download("", symbols=CODES)
    second = r.start_download(first["pool"]["id"])
    assert first["job"]["id"] == second["job"]["id"]
    gate.set()
    assert r.jobs.get(first["job"]["id"]).wait(10)


def test_index_pool_takes_todays_members(tmp_path):
    r = make_research(tmp_path)
    job = run_download(r, "sz50")
    assert job.state == "done", job.error
    pool = r.warehouse.pool("sz50")
    assert pool["members"] == ["600000.SH", "600036.SH"] and pool["members_source"] == "测试名单"
    assert pool["names"]["600000.SH"] == "名字600"


def test_bad_inputs(tmp_path):
    r = make_research(tmp_path)
    with pytest.raises(ResearchError, match="没有这个股票池"):
        r.start_download("no-such-pool")
    with pytest.raises(ResearchError, match="同一个市场"):
        r.start_download("", symbols=["600000", "AAPL"])
    with pytest.raises(ResearchError, match="认不出来"):
        r.start_download("", symbols=["600000", "这不是代码"])
    with pytest.raises(ResearchError, match="指数"):
        r.start_download("", symbols=["000300.SH"])
    with pytest.raises(ResearchError, match="起始日期"):
        r.start_download("", symbols=["600000"], start="1990-01-01")


def test_panel_union_of_dates_and_adjusted_prices(tmp_path):
    r = make_research(tmp_path)
    job = run_download(r, symbols=CODES, start="2018-01-01")
    p = r.warehouse.panel(job.result["pool"])
    assert p.symbols == ["600000.SH", "600036.SH", "000001.SZ", "300750.SZ"]
    assert p.dates[0] == np.datetime64("2018-01-01") and p.dates[-1] == np.datetime64("2020-12-31")
    j = p.symbols.index("300750.SZ")
    first = int(np.flatnonzero(np.isfinite(p.close[:, j]))[0])
    assert p.dates[first] == np.datetime64("2019-03-04")             # 上市以前是空的
    assert np.isnan(p.close[:first, j]).all()
    bars = synthetic_bars("600000.SH", date(2018, 1, 1), date(2020, 12, 31))
    np.testing.assert_allclose(p.close[:, 0], bars.close * bars.factor)
    np.testing.assert_allclose(p.raw_close[:, 0], bars.close)
    assert r.warehouse.panel(job.result["pool"]) is p                 # 没变就用缓存
    assert p.lots.tolist() == [100, 100, 100, 100]


def test_split_keeps_adjusted_prices_continuous(tmp_path):
    def src(symbol, start):
        return synthetic_bars(symbol, start, date(2020, 12, 31), actions=(("2019-06-03", 0.5),), drift=0.0, vol=0.0)
    r = make_research(tmp_path, src)
    job = run_download(r, symbols=["600000"], start="2019-01-01")
    p = r.warehouse.panel(job.result["pool"])
    k = int(np.searchsorted(p.dates, np.datetime64("2019-06-03")))
    assert p.raw_close[k, 0] == pytest.approx(p.raw_close[k - 1, 0] * 0.5, rel=1e-3)   # 原价腰斩
    assert p.close[k, 0] == pytest.approx(p.close[k - 1, 0], rel=1e-3)                 # 复权价不动
    assert not p.dn_open[k, 0] and not p.dn_close[k, 0]                                # 除权不算跌停


def test_limit_flags_follow_board_and_chinext_reform():
    dates = np.array(["2020-08-20", "2020-08-21", "2020-08-24", "2020-08-25"], dtype="datetime64[D]")
    raw_close = np.array([10.0, 11.0, 13.2, 12.0])
    raw_open = np.array([10.0, 10.5, 13.2, 10.56])
    f = np.ones(4)
    up_o, dn_o, up_c, dn_c = wh.limit_flags(parse_symbol("300750"), raw_open, raw_close, f, dates)
    assert up_c.tolist() == [False, True, True, False]        # 8-21 涨 10% 是涨停；8-24 起 20%：13.2 = 11 × 1.2 涨停
    assert up_o.tolist() == [False, False, True, False]
    assert dn_o.tolist() == [False, False, False, True]       # 13.2 × 0.8 = 10.56
    main = wh.limit_flags(parse_symbol("600000"), raw_open, raw_close, f, dates)
    assert main[2].tolist() == [False, True, True, False] and main[1].tolist() == [False, False, False, True]  # 主板 10%：13.2 × 0.9 = 11.88 以下算跌停
    us = wh.limit_flags(parse_symbol("AAPL"), raw_open, raw_close, f, dates)
    assert not any(a.any() for a in us)


def test_unsettled_bar_is_dropped_and_cutoff_skips_weekends():
    bars = synthetic_bars("600000.SH", date(2026, 12, 1), date(2026, 12, 8), actions=(("2026-12-08", 0.9),))
    during = datetime(2026, 12, 8, 14, 0, tzinfo=CN_TZ)
    cut = wh.drop_unsettled(bars, during)
    assert cut.dates[-1] == np.datetime64("2026-12-07") and cut.factor[-1] == pytest.approx(1.0)
    after = wh.drop_unsettled(bars, datetime(2026, 12, 8, 16, 0, tzinfo=CN_TZ))
    assert after.dates[-1] == np.datetime64("2026-12-08")
    saturday = datetime(2026, 12, 12, 10, 0, tzinfo=CN_TZ)
    assert wh.settled_cutoff("CN", saturday) == datetime(2026, 12, 11, 15, 35, tzinfo=CN_TZ)
    monday_noon = datetime(2026, 12, 14, 12, 0, tzinfo=CN_TZ)
    assert wh.settled_cutoff("CN", monday_noon) == datetime(2026, 12, 11, 15, 35, tzinfo=CN_TZ)


def test_delete_keeps_files_other_pools_use(tmp_path):
    r = make_research(tmp_path)
    a = run_download(r, symbols=["600000", "600036"], name="甲").result["pool"]
    b = run_download(r, symbols=["600000", "000001"], name="乙").result["pool"]
    out = r.warehouse.delete_pool(a)
    assert out["removed_files"] == 1                                       # 600000 乙还在用
    assert r.warehouse.load_bars("600000.SH") is not None and r.warehouse.load_bars("600036.SH") is None
    assert [p["id"] for p in r.warehouse.status()] == [b]


def test_export_csv(tmp_path):
    r = make_research(tmp_path)
    pool = run_download(r, symbols=["600000", "600036"], start="2020-01-01").result["pool"]
    text = r.warehouse.export_symbol_csv("600000.SH")
    lines = text.splitlines()
    assert lines[1].startswith("date,open,high,low,close,volume,factor")
    first = lines[2].split(",")
    assert first[0] == "2020-01-01" and len(first) == 11
    panel_csv = r.warehouse.export_panel_csv(pool, "close").splitlines()
    assert panel_csv[1] == "date,600000.SH,600036.SH"
    with pytest.raises(ResearchError):
        r.warehouse.export_panel_csv(pool, "secret")


def test_api_routes(tmp_path):
    from stockagent.config import Settings
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path, agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=False)
    app = FastAPI()
    deps = registry.Deps(app=app, settings=settings, store=None, ctx=None, profiles=None, brain=None, chat=None)
    reg = registry.register_all(deps, [("research", "量化研究", "stockagent.server.research")])
    assert reg.features() == ["research"]
    r: Research = app.state.research
    r.warehouse.fetch, r.warehouse.pause, r.warehouse.retry_waits = FakeSource(), 0.0, (0.0,)
    r.warehouse.quotes = lambda syms: {}
    with TestClient(app) as client:
        meta = client.get("/api/research/meta").json()
        assert "策略是纪律，不是预测" in meta["disclaimer"] and any(p["id"] == "hs300" for p in meta["pools"])
        out = client.post("/api/research/pools/download", json={"symbols": ["600000", "600036"], "name": "两只"}).json()
        assert out["estimate"]["symbols"] == 2
        job_id = out["job"]["id"]
        assert r.jobs.get(job_id).wait(10)
        view = client.get(f"/api/research/jobs/{job_id}").json()
        assert view["state"] == "done" and view["result"]["fetched"] == 2
        pools = client.get("/api/research/pools").json()
        assert pools["stored"][0]["stored"] == 2
        pid = pools["stored"][0]["id"]
        assert len(client.get(f"/api/research/pools/{pid}/symbols").json()["symbols"]) == 2
        csv = client.get("/api/research/export/panel", params={"pool": pid, "field": "close"})
        assert csv.status_code == 200 and csv.headers["content-type"].startswith("text/csv")
        assert client.post("/api/research/pools/download", json={"pool": "nope"}).status_code == 400
        got: list = []                                    # 别的模块经事件拿只读的数据仓（价格行为，方案 5.6）
        assert deps.events.publish("research.warehouse", {"reply": got.append}) == 1
        reader = got[0]
        assert [p["id"] for p in reader.pools()] == [pid] and reader.data_version(reader.pools()[0])
        assert set(reader.symbol_rows(["600000.SH", "600036.SH"])) == {"600000.SH", "600036.SH"}
        panel = reader.panel(pid)
        assert panel.symbols == ["600000.SH", "600036.SH"] and np.isfinite(panel.close).any()
        with pytest.raises(ValueError):
            panel.close[0, 0] = 1.0                       # 只读：改不坏研究模块缓存的那份
        panel.symbols.append("X")
        assert r.warehouse.panel(pid).symbols == ["600000.SH", "600036.SH"]
        assert not any(hasattr(reader, k) for k in ("start_download", "delete_pool", "save_pool", "download"))
        with pytest.raises(ResearchError, match="没有这个股票池"):
            reader.panel("nope")
        assert client.get("/api/research/jobs/zzz").status_code == 404
        assert client.delete(f"/api/research/pools/{pid}").json()["removed_files"] == 2


def test_job_runner_cancel_and_errors():
    from stockagent.server.research.jobs import JobRunner
    runner = JobRunner({"compute": 1})

    def slow(job):
        for _ in range(200):
            job.sleep(0.01)
        return "完了"

    def bad(job):
        raise ResearchError("参数不对")

    a = runner.submit("t", "慢的", slow)
    b = runner.submit("t", "坏的", bad)
    assert runner.cancel(a.id)
    assert a.wait(5) and b.wait(5)
    assert a.state == "cancelled" and b.state == "failed" and b.error == "参数不对"
    assert not runner.cancel(a.id)
    runner.close()
    with pytest.raises(Cancelled):
        j = Job("t", "x", "compute")
        j._cancel.set()
        j.check()
