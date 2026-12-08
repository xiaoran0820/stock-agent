"""股票池的形态统计（终端版方案 5.6）：只读研究模块的数据仓、每只各自不重叠、样本外按同一个日期切、不偷看截止日以后、
在后台算好再用、分析时不等。数据仓用研究模块真的 Warehouse（合成日线存在临时目录）；算的那几条由测试自己挂事件订阅，
走应用的那条用研究模块自己的订阅（拿到的是只读外壳 WarehouseReader，面板写不了）。不联网。"""

from __future__ import annotations

import json
import time
from datetime import date

import numpy as np
import pytest

from .pa_helpers import bars_for, frame
from stockagent.markets import default_rules, parse_symbol
from stockagent.server.features.kline import KlineFeatures
from stockagent.server.pa import pipeline as pl
from stockagent.server.pa import pool as pool_mod
from stockagent.server.pa import stats
from stockagent.server.pa.db import PaStore
from stockagent.server.pa.stance import get as get_stance
from stockagent.server.registry import EventBus
from stockagent.server.research.db import ResearchDB
from stockagent.server.research.warehouse import Bars as WBars
from stockagent.server.research.warehouse import Warehouse, frozen_view

CODES = ["600000.SH", "600004.SH", "600009.SH", "600010.SH"]
N = 1200


def save_stock(wh: Warehouse, code: str, seed: int, n: int = N, scale: float = 1.0) -> None:
    df = frame(seed=seed, n=n)
    wh.save_bars(WBars(symbol=code, market="CN", dates=df["date"].to_numpy().astype("datetime64[D]"),
                       open=df["open"].to_numpy() * scale, high=df["high"].to_numpy() * scale,
                       low=df["low"].to_numpy() * scale, close=df["close"].to_numpy() * scale,
                       volume=df["volume"].to_numpy(), factor=np.ones(n), source="合成", name=code[:6]),
                 date(2010, 1, 1))


def fill(wh: Warehouse, codes=CODES, kind="custom") -> Warehouse:
    """往数据仓里存合成日线和「测试池」的名单。"""
    for k, code in enumerate(codes):
        save_stock(wh, code, 20 + k)
    wh.save_pool({"id": "custom-t", "name": "测试池", "market": "CN", "kind": kind, "members": list(codes),
                  "start": "2010-01-01"})
    return wh


def make_warehouse(tmp_path, codes=CODES, kind="custom") -> Warehouse:
    return fill(Warehouse(tmp_path / "research", ResearchDB(tmp_path / "research" / "research.db")), codes, kind)


@pytest.fixture()
def wh(tmp_path):
    return make_warehouse(tmp_path)


def last_day(wh: Warehouse) -> str:
    return str(wh.panel("custom-t").dates[-1])


def run(panel, until, stance="extreme", timeframe="1d", direction="long"):
    return pool_mod.compute(panel, market="CN", timeframe=timeframe, direction=direction, stance=get_stance(stance),
                            risk_pct=1.0, until=until, years=pl.YEARS[timeframe])


# ------------------------------------------------------------------ 计算 ----

def test_each_stock_counts_its_own_independent_trades(wh):
    panel = wh.panel("custom-t")
    until = last_day(wh)
    out = run(panel, until)
    split = out["detail"]["window"]["start"]

    # 照规矩自己算一遍：每只各自逐日扫描，样本外（按同一个日期切）里取不重叠的，合起来
    solo, daily = [], []
    for code in panel.symbols:
        df = pool_mod._stock_frame(panel, panel.symbols.index(code), 0, len(panel.dates) - 1)
        feats = KlineFeatures(df)
        scan = stats.scan_trades(feats, "long", get_stance("extreme"), 0.01, 1.0, default_rules(parse_symbol(code)))
        oos = [t for t in scan.trades if feats.dates[t.signal_idx] >= split]
        daily += oos
        solo += scan.independent(oos)
    assert out["sample_size"] == len(solo) > 0
    assert out["detail"]["daily"]["sample_size"] == len(daily) > len(solo)
    assert out["win_rate"] == round(sum(1 for t in solo if t.ret_pct > 0) / len(solo), 4)
    assert out["avg_return_pct"] == round(float(np.mean([t.ret_pct for t in solo])), 2)
    assert out["context"]["holding_days"] == stats.mean_hold(solo)
    assert out["context"]["baseline_avg_return_pct"] is not None
    assert out["detail"]["stocks"] == {"in_panel": 4, "used": 4, "in_window": 4,
                                       "with_samples": out["detail"]["stocks"]["with_samples"]}
    assert 0 < out["detail"]["distinct_weeks"] <= out["sample_size"]
    assert out["detail"]["counting"] == "independent" and out["detail"]["window"]["end"] == until
    assert pool_mod.SURVIVOR_NOTE in out["detail"]["notes"] and pool_mod.CORRELATED_NOTE in out["detail"]["notes"]
    assert sum(x["sample_size"] for x in out["detail"]["top_stocks"]) <= out["sample_size"]


def test_compute_only_reads_the_panel(wh):
    """研究模块交过来的面板是只读视图（warehouse.frozen_view）：照样算得出来，和可写的那份算的一模一样，说明这边不往里写。"""
    panel, until = wh.panel("custom-t"), last_day(wh)
    plain = run(panel, until)
    frozen = run(frozen_view(panel), until)
    assert "error" not in frozen
    assert json.dumps(frozen, sort_keys=True, default=str) == json.dumps(plain, sort_keys=True, default=str)


def test_never_looks_past_the_cutoff(wh):
    """截止日以后的数据改成什么样、删不删，结果都一样（同样的截断测试，方案 5.6）。"""
    panel = wh.panel("custom-t")
    cut = str(panel.dates[N - 300])
    base = run(panel, cut)
    assert base["detail"]["window"]["end"] <= cut

    tail = panel.dates > np.datetime64(cut)
    noisy = panel.slice(0, len(panel.dates) - 1)
    rng = np.random.default_rng(5)
    for k in ("open", "high", "low", "close"):
        arr = getattr(noisy, k).copy()
        arr[tail] = arr[tail] * rng.uniform(0.5, 1.5, size=arr[tail].shape)
        setattr(noisy, k, arr)
    assert run(noisy, cut) == base
    assert run(panel.until(cut), cut) == base


def test_weekly_drops_the_unfinished_week(wh):
    panel = wh.panel("custom-t")
    days = [str(d) for d in panel.dates]
    wednesday = next(d for d in reversed(days[:-10]) if date.fromisoformat(d).weekday() == 2)
    out = run(panel, wednesday, stance="aggressive", timeframe="1w")
    end = date.fromisoformat(out["detail"]["window"]["end"])
    assert end < date.fromisoformat(wednesday) and end.isocalendar()[:2] != date.fromisoformat(wednesday).isocalendar()[:2]


def test_short_side_and_bad_direction(wh):
    out = run(wh.panel("custom-t"), last_day(wh), direction="short")
    assert out["sample_size"] >= 0
    with pytest.raises(ValueError):
        run(wh.panel("custom-t"), last_day(wh), direction="none")


# ------------------------------------------------------------ 查和后台算 ----

def stats_for(wh, *, background=False, store=None):
    bus = EventBus()
    if wh is not None:
        bus.subscribe(pool_mod.TOPIC, lambda p: p["reply"](wh))
    store = store or PaStore(":memory:")
    return pool_mod.PoolStats(store, lambda: pool_mod.warehouse_from(bus), years=pl.YEARS, risk_pct=1.0,
                              background=background), store


def ask(ps, symbol=CODES[0], as_of="2099-01-01", stance="extreme", timeframe="1d"):
    return ps.lookup(symbol=symbol, market="CN", timeframe=timeframe, stance=get_stance(stance), direction="long",
                     as_of=as_of)


def test_lookup_queues_then_reads_what_is_stored(wh, tmp_path):
    ps, store = stats_for(wh)
    raw, note = ask(ps)
    assert raw is None and "正在后台算" in note and "测试池" in note and ps.pending() == 1
    assert ask(ps)[0] is None and ps.pending() == 1                 # 同一件不排两次
    assert ps.run_pending() == 1 and ps.pending() == 0
    raw, note = ask(ps)
    assert note is None and raw["pool"]["name"] == "测试池" and raw["symbol_scope"] == "sector"
    assert raw["sample_size"] > 0 and "研究模块的数据仓" in raw["data_source"]
    assert raw["detail"]["window"]["end"] == last_day(wh)           # 截止日 = min(分析日期, 池里最后一天)

    # 别的倾向、别的截止日是另一条
    assert ask(ps, stance="conservative")[0] is None and ps.pending() == 1
    early = str(wh.panel("custom-t").dates[N - 200])
    assert ask(ps, as_of=early)[0] is None and ps.pending() == 2
    ps.run_pending()
    raw_early, _ = ask(ps, as_of=early)
    assert raw_early["detail"]["window"]["end"] <= early

    # 数据仓重新下载（数据版本变了）就重算
    time.sleep(0.01)
    save_stock(wh, CODES[1], 99)
    raw, note = ask(ps)
    assert raw is None and "正在后台算" in note


def test_lookup_without_the_pool_or_the_research_module(wh):
    ps, _ = stats_for(None)
    assert ask(ps) == (None, None)                                  # 没装研究模块：什么都不说
    ps, _ = stats_for(wh)
    raw, note = ask(ps, symbol="601318.SH")
    assert raw is None and "先在研究页的数据仓里下载" in note
    assert ps.lookup(symbol=CODES[0], market="CN", timeframe="1d", stance=get_stance("extreme"), direction="none",
                     as_of="2099-01-01") == (None, None)
    assert ask(ps, timeframe="5m") == (None, None) and ps.pending() == 0     # 分钟周期没有股票池统计，也不排进后台


def test_index_pools_are_market_scope(tmp_path):
    wh = make_warehouse(tmp_path, kind="index")
    ps, _ = stats_for(wh)
    ask(ps)
    ps.run_pending()
    assert ask(ps)[0]["symbol_scope"] == "market"


def test_errors_are_stored_not_raised(wh):
    class Broken:
        def __getattr__(self, name):
            return getattr(wh, name)

        def panel(self, pool_id):
            raise RuntimeError("坏了")

    ps, _ = stats_for(Broken())
    ask(ps)
    ps.run_pending()
    raw, note = ask(ps)
    assert raw is None and "没算出来" in note and "坏了" in note


def test_background_thread_computes_it(wh):
    ps, _ = stats_for(wh, background=True)
    assert ask(ps)[0] is None
    for _ in range(300):
        if ps.pending() == 0:
            break
        time.sleep(0.05)
    assert ask(ps)[0] is not None
    ps.close()


# ------------------------------------------------------------------ 接进分析 ----

def test_analysis_shows_the_pool_evidence(wh):
    save_stock(wh, CODES[0], 6)                                      # 这份合成行情最后是上升趋势，出做多方向
    ps, _ = stats_for(wh)
    bars = bars_for(frame(seed=6, n=N), CODES[0])                     # 和池里第一只一样的行情
    r = pl.analyze(CODES[0], bars=bars, save=False, stance="extreme", pool_lookup=ps.lookup)
    assert r["decision"]["direction"] == "long"
    assert any("正在后台算" in n for n in r["notes"])
    assert [e["symbol_scope"] for e in r["evidence"] if e["kind"] == "pattern_stat"] == ["single"]
    ps.run_pending()
    r = pl.analyze(CODES[0], bars=bars, save=False, stance="extreme", pool_lookup=ps.lookup)
    pats = [e for e in r["evidence"] if e["kind"] == "pattern_stat"]
    assert [e["symbol_scope"] for e in pats] == ["single", "sector"]
    pool_ev = pats[1]
    assert "股票池「测试池」的形态统计" in pool_ev["label"] and pool_ev["detail"]["pool"]["id"] == "custom-t"
    assert pool_ev["evidence_id"] != pats[0]["evidence_id"] and pool_ev["out_of_sample"] is True
    assert isinstance(pool_ev["qualified"], bool) and "baseline_avg_return_pct" in pool_ev["context"]
    if r["decision"]["action"] != "trade":
        assert r["decision"]["evidence_ids"] == [e["evidence_id"] for e in pats]
    assert not any("正在后台算" in n for n in r["notes"])

    ev = pl.evidence_for(CODES[0], bars=bars, stance="extreme", pool_lookup=ps.lookup)
    assert "股票池" in " ".join(ev["notes"])


def test_pool_texts_keep_the_wording_rules(wh):
    """股票池那条证据（标签、说明、局限、数据来源）和几种提示（在后台算、没下载、读出错、没算出来）都过逐字检查（方案第 3 节）。"""
    from .test_tools_screen_signals import _no_recommending
    from stockagent.server.pa import api as pa_api

    save_stock(wh, CODES[0], 6)
    ps, _ = stats_for(wh)
    bars = bars_for(frame(seed=6, n=N), CODES[0])
    said: list = [pl.analyze(CODES[0], bars=bars, save=False, stance="extreme", pool_lookup=ps.lookup)]  # 还在后台算
    ps.run_pending()
    r = pl.analyze(CODES[0], bars=bars, save=False, stance="extreme", pool_lookup=ps.lookup)
    assert [e["symbol_scope"] for e in r["evidence"] if e["kind"] == "pattern_stat"] == ["single", "sector"]
    said += [r, pa_api.brief(r), pl.evidence_for(CODES[0], bars=bars, stance="extreme", pool_lookup=ps.lookup)]
    said.append(ask(ps, symbol="601318.SH")[1])                          # 没下载包含它的池

    class Broken:
        def __getattr__(self, name):
            return getattr(wh, name)

        def panel(self, pool_id):
            raise RuntimeError("坏了")

    class Unreadable:
        def pools(self):
            raise RuntimeError("读不了")

    bad, _ = stats_for(Broken())
    ask(bad)
    bad.run_pending()
    said += [ask(bad)[1], ask(stats_for(Unreadable())[0])[1]]           # 没算出来、读出错
    assert all(isinstance(x, (dict, str)) and x for x in said)
    for x in said:
        _no_recommending(json.dumps(x, ensure_ascii=False, default=str))


def test_routes_and_tools_use_the_pool(tmp_path, monkeypatch):
    """走真实的应用，不替换取数据仓的那一步：数据仓经研究模块自己的事件订阅拿到（只读外壳，面板写不了，照样算得出来）；
    接口和助手工具都带上股票池的统计；分析的请求里不等它（排进后台，测试里手动跑）。"""
    from fastapi.testclient import TestClient

    from .pa_helpers import patch_loader
    from stockagent import tools
    from stockagent.config import Settings
    from stockagent.server.app import create_app
    from stockagent.server.research.warehouse import WarehouseReader
    from stockagent.store import Store

    patch_loader(monkeypatch, {CODES[0]: frame(seed=6, n=N)})
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path / "data", agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=False)
    with TestClient(create_app(settings), base_url="http://localhost:8000", client=("127.0.0.1", 50000),
                    headers={"X-Requested-With": "stockagent"}) as c:
        own = c.app.state.research.warehouse                         # 研究模块自己的数据仓（临时的 data 目录下）
        fill(own)
        save_stock(own, CODES[0], 6)                                 # 和单只分析用的是同一份行情
        lent = c.app.state.pa_pool_stats.source()                    # 价格行为模块经事件要到的
        assert isinstance(lent, WarehouseReader)
        assert not lent.panel("custom-t").close.flags.writeable
        body = {"symbol": CODES[0], "stance": "extreme"}
        r = c.post("/api/pa/analyze", json=body).json()
        assert any("正在后台算" in n for n in r["notes"])
        assert c.app.state.pa_pool_stats.run_pending() == 1
        r = c.post("/api/pa/analyze", json=body).json()
        assert [e["symbol_scope"] for e in r["evidence"] if e["kind"] == "pattern_stat"] == ["single", "sector"]
        ev = c.get("/api/evidence", params=body).json()
        assert [e["symbol_scope"] for e in ev["evidence"] if e["kind"] == "pattern_stat"] == ["single", "sector"]
        out = tools.execute("get_evidence", body, tools.ToolContext(Store(":memory:")))
        assert not out.is_error and any("股票池「测试池」" in e["label"] for e in out.data["evidence"])
    from stockagent.server.pa import api as pa_api
    assert pa_api._pool_stats is None                                # 关服务时摘掉
