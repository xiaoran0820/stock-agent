"""研究模块「按当时的成分股」的股票池：名单按日期算、面板带「那天在不在名单里」、排名和选股只在当天的成分股里做、
基准、配置、Python 代码、Colab 打包都认它；留出期和原来的池共用；退市的持仓怎么了结。全部用替身和合成数据，不联网。"""

from __future__ import annotations

import dataclasses
import time
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from stockagent.data import bs_client, index_history as ih
from stockagent.data.http import DataError
from stockagent.markets import CN_TZ
from stockagent.server.pa import pool as pa_pool
from stockagent.server.research import allocation, colab_entry, formula, library, model, pycode, qapi, report, service, specs
from stockagent.server.research import portfolio as pf
from stockagent.server.research import warehouse as wh
from stockagent.server.research.common import ResearchError, digest, only_members
from stockagent.server.research.jobs import Cancelled, Job
from stockagent.server.research.service import Research
from stockagent.server.research.synthetic import synthetic_bars, synthetic_panel
from tests.fake_baostock import canon, codes, fetcher
from tests.test_research_portfolio import make_panel, run

A = codes(0, 50)                                             # 600000 … 600049
B = A[3:] + ["sh.600100", "sh.600101", "sh.600102"]          # 2019-01-07：600000、600001、600002 调出
C = B[2:] + ["sh.600103", "sh.600000"]                       # 2020-01-06：600003、600004 调出，600000 又回来
TIMELINE = {"sz50": [["2006-01-02", A], ["2019-01-07", B], ["2020-01-06", C]]}
END = date(2020, 12, 31)


def bars_source(symbol: str, start: date) -> wh.Bars:
    """合成日线：600001 调出后不久退市（行情到 2019-03-29 为止），600002 数据源里没有，600103 2019 年才上市。"""
    if symbol == "600002.SH":
        raise DataError("没有取到 600002.SH 的日线")
    if symbol == "600001.SH":
        return synthetic_bars(symbol, start, date(2019, 3, 29))
    return synthetic_bars(symbol, start, END, listed=date(2019, 6, 3) if symbol == "600103.SH" else None)


def history_from(timeline=TIMELINE, until: date = date(2020, 12, 30), fail: Exception | None = None, calls=None):
    """`Warehouse(history=…)` 的替身：照剧本建历史成分股，和真的一样每查完一格存一次。"""
    def history(index, old, root, job):
        if calls is not None:
            calls.append(index)
        if fail is not None:
            raise fail
        return ih.build(fetcher(timeline), index, old=old, until=until, source="替身名单",
                        checkpoint=lambda h: ih.save(root / "members", h))
    return history


def make(tmp_path, history=None, quotes=None, members=None) -> Research:
    return Research(tmp_path, fetch=bars_source, quotes=quotes or (lambda syms: {s: {"name": "行情" + s[:6], "lot": 0} for s in syms}),
                    members=members or (lambda pdef: ([canon(c) for c in C], 0, "测试名单")), pause=0.0, retry_waits=(0.0,),
                    history=history or history_from())


def download(r: Research, pool: str, start: str = "2018-01-01") -> Job:
    job = r.jobs.get(r.start_download(pool, start=start)["job"]["id"])
    assert job.wait(60)
    return job


def on_day(panel, day: str) -> set[str]:
    i = panel.index_of(day)
    return {s for s, m in zip(panel.symbols, panel.member[i]) if m}


# ---------------------------------------------------------------- 数据仓 ----

def test_the_three_pools_are_listed_and_say_when_they_cannot_be_fetched(tmp_path, monkeypatch):
    ids = {p.id: p for p in wh.catalog()}
    assert {"sz50_hist", "hs300_hist", "zz500_hist"} <= set(ids) and ids["hs300_hist"].kind == "history"
    assert "按当时的成分股" in ids["hs300_hist"].name and "Baostock" in ids["hs300_hist"].help
    assert wh.history_index("hs300_hist") == "hs300" and wh.history_index("hs300") is None
    assert wh.history_index("zz1000_hist") is None           # Baostock 没有这个指数的历史名单
    r = make(tmp_path)
    monkeypatch.setattr(bs_client, "available", lambda: (False, bs_client.INSTALL_HINT))
    blocked = {p["id"]: p["help"] for p in r.meta()["pools"]}
    assert "现在取不了名单" in blocked["sz50_hist"] and "pip install baostock" in blocked["sz50_hist"]
    assert "现在取不了名单" not in blocked["sz50"]
    monkeypatch.setattr(bs_client, "available", lambda: (True, ""))
    assert "现在取不了名单" not in {p["id"]: p["help"] for p in r.meta()["pools"]}["sz50_hist"]


def test_download_takes_everyone_who_was_ever_listed(tmp_path):
    asked: list = []
    r = make(tmp_path, quotes=lambda syms: asked.append(syms) or {})
    job = download(r, "sz50_hist")
    assert job.state == "done", job.error
    pool = r.warehouse.pool("sz50_hist")
    assert pool["kind"] == "history" and len(pool["members"]) == 54          # 50 + 3 + 1，回来的那只不重复算
    assert pool["history"] == {"first": "2006-01-02", "checked_to": "2020-12-28", "changes": 2, "ever": 54, "now": 50,
                               "index": "sz50", "digest": r.warehouse.history_of("sz50_hist").digest()}
    assert "替身名单" in pool["members_source"] and "2006-01-02" in pool["members_source"]
    assert pool["names"]["600001.SH"] == "名字0001" and asked == []            # 名字名单里带着，不去问行情接口
    assert list(job.result["failed"]) == ["600002.SH"] and job.result["fetched"] == 53
    assert any("按当时的成分股" in n for n in job.result["notes"])
    assert not any("今天的成分股" in n for n in job.result["notes"])
    status = {p["id"]: p for p in r.warehouse.status()}["sz50_hist"]
    assert status["history"]["changes"] == 2 and status["members"] == 54 and status["stored"] == 53
    rows = {s["symbol"]: s for s in r.warehouse.symbols_view("sz50_hist")["symbols"]}
    assert rows["600001.SH"]["ended"] and rows["600001.SH"]["last"] == "2019-03-29"      # 退市的：页面上写"已没有行情"
    assert not rows["600002.SH"]["ended"]              # 没取到的不算（合成行情都停在 2020 年，别的几只这里也都是 ended）


def test_panel_knows_who_was_listed_each_day(tmp_path):
    r = make(tmp_path)
    assert download(r, "sz50_hist").state == "done"
    panel = r.warehouse.panel("sz50_hist")
    assert panel.member is not None and panel.member.shape == panel.close.shape and panel.member.dtype == bool
    assert "600002.SH" not in panel.symbols and len(panel.symbols) == 53
    sets = {when: {canon(c) for c in members} - {"600002.SH"} for when, members in TIMELINE["sz50"]}
    assert on_day(panel, "2018-06-01") == on_day(panel, "2019-01-04") == sets["2006-01-02"]
    assert on_day(panel, "2019-01-07") == on_day(panel, "2020-01-03") == sets["2019-01-07"]
    assert on_day(panel, "2020-01-06") == on_day(panel, "2020-12-31") == sets["2020-01-06"]
    j = panel.symbols.index("600001.SH")                     # 调出以后才退市：在名单里的日子都有行情
    assert np.isfinite(panel.close[panel.member[:, j], j]).all() and not np.isfinite(panel.close[-1, j])
    k = panel.symbols.index("600103.SH")                     # 2019-06 上市、2020-01 进名单：进名单以前的行情也在
    first_in = int(np.argmax(panel.member[:, k]))
    assert np.isfinite(panel.close[first_in - 100:first_in, k]).all() and not panel.eligible[first_in - 1, k]
    assert (panel.eligible == (panel.valid & panel.member)).all()
    text = "".join(panel.notes)
    assert "替身名单" in text and "第一份是 2006-01-02" in text and "查到 2020-12-28" in text and "2 次调整" in text
    assert "进过名单的 54 只里，面板里有 53 只" in text and "没有存下日线的 1 只" in text and "约 50 只" in text
    assert "按最后一个收盘价了结" in text and "缺着的那几只" in text and "今天的成分股：" not in text
    whole, _, usable = wh.history_member(r.warehouse.history_of("sz50_hist"), panel.dates, panel.symbols + ["600002.SH"])
    assert usable == len(panel.dates)                         # 名单查到 2020-12-28，日线到 12-31：没有过期的日子
    assert whole.shape[1] == 54
    full_notes = "".join(wh.history_member(r.warehouse.history_of("sz50_hist"), panel.dates, panel.symbols + ["600002.SH"])[1])
    assert "进过名单的股票都有日线" in full_notes and "缺着的那几只" not in full_notes and "没有存下日线" not in full_notes
    assert "只查到" not in text                              # 名单是新的：没有"过期"那一句
    cut = panel.until("2019-06-28")                          # 切片、只读视图都带着名单
    assert cut.member.shape == cut.close.shape and (cut.member == panel.member[:len(cut.dates)]).all()
    view = wh.frozen_view(panel)
    assert (view.member == panel.member).all() and not view.member.flags.writeable
    assert r.warehouse.panel("sz50_hist") is panel           # 缓存着，数据没变不重读
    csv = r.warehouse.export_panel_csv("sz50_hist", "member").splitlines()
    assert csv[1].startswith("date,") and csv[2].split(",")[1] in ("0", "1")


def test_a_list_that_is_out_of_date_is_not_stretched(tmp_path):
    r = make(tmp_path, history=history_from(until=date(2019, 6, 5)))        # 名单只查到 2019-06-03
    assert download(r, "sz50_hist").state == "done"
    panel = r.warehouse.panel("sz50_hist")
    last_ok = np.datetime64("2019-06-03") + np.timedelta64(wh.STALE_DAYS, "D")
    stored = r.warehouse.load_bars("600010.SH")[1]["dates"]
    assert stored[-1] > last_ok                                               # 日线存到了 2020 年底
    # 面板只到名单还管用的最后一天：过期的日子不在里面，谁也算不到那里去
    assert panel.dates[-1] <= last_ok < panel.dates[-1] + np.timedelta64(5, "D")
    assert panel.member.any(axis=1).all() and panel.close.shape[0] == panel.member.shape[0] == len(panel.dates)
    assert panel.up_open.shape[0] == len(panel.dates)
    assert any("名单只查到 2019-06-03" in n and "没放进面板" in n and "再点一次下载" in n for n in panel.notes)
    # 以前（2026-12-26 复查时发现）回测、两个基准、资产配置会拿着最后一次调仓的持仓一直算到 2020 年底
    spec = specs.backtest_spec({"pool": "sz50_hist", "hold": 5, "rebalance": 20,
                                "signal": {"kind": "factor", "formula": "-pct_change(close, 20)"}})
    out = r.run_backtest(None, spec)
    assert out["equity"]["dates"][-1] == str(panel.dates[-1]) and out["settings"]["last_decision"] > "2019-06-03"
    days = np.asarray(stored).astype("datetime64[D]")
    _, notes, usable = wh.history_member(r.warehouse.history_of("sz50_hist"), days, ["600010.SH"])
    assert usable == int((days <= last_ok).sum()) and any(f"{len(days) - usable} 个交易日没有名单" in n for n in notes)
    # 日线都在名单过期以后：没有一天能算
    late_only = history_from(until=date(2017, 6, 7))
    other = make(tmp_path / "late", history=late_only)
    assert download(other, "sz50_hist").state == "done"
    with pytest.raises(ResearchError, match="存下的日线都在那以后"):
        other.warehouse.panel("sz50_hist")


def test_a_second_look_after_the_list_changed_is_a_new_look(tmp_path):
    """留出期的登记认名单：名单续上以后结果会变，不能当成"同样的数据、结果一样，不另记"。"""
    until = {"day": date(2020, 6, 3)}

    def history(index, old, root, job):
        return ih.build(fetcher(TIMELINE), index, old=old, until=until["day"], source="替身名单",
                        checkpoint=lambda h: ih.save(root / "members", h))
    r = make(tmp_path, history=history)
    assert download(r, "sz50_hist").state == "done"                            # 名单只查到 2020-06-01
    r.set_holdout("sz50_hist", "2020-03-02", "留着")
    body = {"kind": "backtest", "purpose": "看一眼", "spec": {"pool": "sz50_hist", "hold": 5, "rebalance": 20,
                                                          "signal": {"kind": "factor", "formula": "-pct_change(close, 20)"}}}
    first = r.run_validate(None, r.validate_spec(body))
    again = r.run_validate(None, r.validate_spec(body))
    assert first["look"]["recorded"] and not again["look"]["recorded"]          # 同样的数据、同样的名单：不另记
    assert first["look"]["summary"]["listing"] == again["look"]["summary"]["listing"]
    until["day"] = date(2020, 12, 30)
    assert download(r, "sz50_hist").state == "done"                            # 名单续上了；日线当天取过，没有重取
    third = r.run_validate(None, r.validate_spec(body))
    assert third["look"]["recorded"] and third["look"]["number"] == 2 and len(r.holdouts.looks("sz50_hist")) == 2
    assert third["equity"]["dates"][-1] > first["equity"]["dates"][-1]
    assert third["look"]["summary"]["listing"] != first["look"]["summary"]["listing"]
    # 数据的最后一天一样、只有名单不一样，也认得出来；没有名单的池不带这一项
    panel = r.warehouse.panel("sz50_hist")
    moved = panel.member.copy()
    moved[-1, 0] = not moved[-1, 0]
    assert service._listing_mark(panel) != service._listing_mark(dataclasses.replace(panel, member=moved))
    assert service._listing_mark(dataclasses.replace(panel, member=None)) is None


def test_a_later_start_from_another_pool_does_not_shorten_the_stored_bars(tmp_path):
    """同一只股票的日线几个池共用一个文件。今天名单的池起点晚、后更新，不能把文件改短：
    不然「按当时的成分股」的池早年只剩后来被调出的那些有行情（幸存者偏差反过来）。"""
    asked: list[tuple[str, str]] = []
    r = make(tmp_path)
    r.warehouse.fetch = lambda symbol, start: asked.append((symbol, start.isoformat())) or bars_source(symbol, start)
    assert download(r, "sz50_hist", start="2018-01-01").state == "done"
    r.db.execute("UPDATE symbols SET fetched_at = fetched_at - 60 * 86400")     # 过了两个月
    asked.clear()
    assert download(r, "sz50", start="2019-06-03").state == "done"             # 今天的名单，起点晚一年半
    assert len(asked) == 50 and {start for _, start in asked} == {"2018-01-01"}
    rows = r.warehouse.symbol_rows(["600010.SH", "600103.SH"])
    assert rows["600010.SH"]["first"] < "2018-01-10" and rows["600010.SH"]["start"] == "2018-01-01"
    panel = r.warehouse.panel("sz50_hist")
    i = panel.index_of("2018-06-01")
    assert np.isfinite(panel.close[i][panel.member[i]]).all()                  # 那天名单里的都还有行情
    assert not any("开头那段日子缺着" in n for n in panel.notes)
    # 真被取短了的（以前的版本留下的文件）：说明里要说出来，覆盖只数照实数
    has = np.isfinite(panel.close)
    j = panel.symbols.index("600010.SH")
    has[:100, j] = False
    _, notes, _ = wh.history_member(r.warehouse.history_of("sz50_hist"), panel.dates, panel.symbols, has)
    text = "".join(notes)
    assert "有 1 只存下的日线开始得比它进名单晚" in text and "开头那段日子缺着" in text
    assert "没有存下日线的 1 只" in text and "最少的一天 96.0%" in text      # 50 只里缺 600002 和它：48 / 50


def test_moving_the_start_earlier_asks_again_for_stocks_the_source_did_not_have(tmp_path):
    asked: list[str] = []

    def source(symbol, start):
        asked.append(symbol)
        if symbol == "600001.SH" and start > date(2019, 3, 29):
            raise DataError("没有取到 600001.SH 的日线")             # 起始日以后一根都没有：数据源说的也是这句话
        return bars_source(symbol, start)
    r = make(tmp_path)
    r.warehouse.fetch = source
    first = download(r, "sz50_hist", start="2019-06-03")
    assert first.state == "done" and set(first.result["failed"]) == {"600001.SH", "600002.SH"}
    row = r.warehouse.symbol_rows(["600001.SH"])["600001.SH"]
    assert row["start"] == "2019-06-03" and r.warehouse.known_absent(row, "history", start=date(2019, 6, 3))
    assert r.warehouse.known_absent(row, "history", start=date(2019, 9, 2))      # 起点往后挪：还是没有，不用问
    assert not r.warehouse.known_absent(row, "history", start=date(2018, 1, 1))  # 起点改早：早年也许有，再问一次
    assert not r.warehouse.known_absent(dict(row, start=None), "history", start=date(2019, 6, 3))   # 没记从哪天问的
    asked.clear()
    again = download(r, "sz50_hist", start="2018-01-01")
    assert again.state == "done" and "600001.SH" in asked and set(again.result["failed"]) == {"600002.SH"}
    panel = r.warehouse.panel("sz50_hist")
    j = panel.symbols.index("600001.SH")
    assert panel.member[panel.index_of("2018-06-01"), j] and np.isfinite(panel.close[panel.index_of("2018-06-01"), j])
    kept = r.warehouse.symbol_rows(["600010.SH"])["600010.SH"]                   # 存着日线的：出一次错不改它的起点
    r.warehouse.note_error("600010.SH", "CN", "超时", date(2020, 1, 1))
    assert r.warehouse.symbol_rows(["600010.SH"])["600010.SH"]["start"] == kept["start"] == "2018-01-01"


def test_a_list_file_that_cannot_be_read_is_set_aside_and_fetched_again(tmp_path):
    calls: list[str] = []
    r = make(tmp_path, history=history_from(calls=calls))
    assert download(r, "sz50_hist").state == "done"
    path = r.warehouse.members_dir / "sz50.json"
    path.write_text(path.read_text(encoding="utf-8").replace('"format": 1', '"format": 99'), encoding="utf-8")
    with pytest.raises(ResearchError, match="再点一次下载会把名单从头取一遍"):
        r.warehouse.history_of("sz50_hist")
    job = download(r, "sz50_hist")
    assert job.state == "done", job.error
    assert any("读不了" in n and "sz50.json.bad" in n and "从头取了一遍" in n for n in job.result["notes"])
    assert (r.warehouse.members_dir / "sz50.json.bad").exists() and len(calls) == 2
    assert r.warehouse.history_of("sz50_hist").checked_to == "2020-12-28" and r.warehouse.panel("sz50_hist").member is not None


def test_a_refresh_that_fails_keeps_the_stored_list_and_says_so(tmp_path):
    with_none = make(tmp_path / "a", history=history_from(fail=bs_client.BaostockError(bs_client.INSTALL_HINT, "unavailable")))
    job = download(with_none, "sz50_hist")
    assert job.state == "failed" and "历史成分股没取到" in job.error and "pip install baostock" in job.error
    r = make(tmp_path / "b")
    assert download(r, "sz50_hist").state == "done"
    r.warehouse.history = history_from(fail=bs_client.BaostockError("Baostock 把这台电脑的 IP 列进了黑名单", bs_client.BLACKLISTED))
    again = download(r, "sz50_hist")
    assert again.state == "done"
    assert any("没更新完" in n and "黑名单" in n and "查到 2020-12-28" in n for n in again.result["notes"])
    assert r.warehouse.panel("sz50_hist").member is not None


def test_stopping_while_the_list_is_fetched_stops_the_job(tmp_path):
    def history(index, old, root, job):
        raise Cancelled()
    r = make(tmp_path, history=history)
    assert download(r, "sz50_hist").state == "cancelled"


def test_data_version_follows_the_list_and_old_pools_keep_theirs(tmp_path):
    r = make(tmp_path)
    assert download(r, "sz50_hist").state == "done" and download(r, "sz50").state == "done"
    plain = r.warehouse.pool("sz50")
    rows = r.warehouse.symbol_rows(plain["members"])
    old_way = digest(sorted((s, x.get("fetched_at"), x.get("last")) for s, x in rows.items() if x.get("bars")))
    assert r.warehouse.data_version(plain) == old_way        # 没有名单的池：和加这个功能以前算出来的一样
    pool = r.warehouse.pool("sz50_hist")
    before = r.warehouse.data_version(pool)
    hist = r.warehouse.history_of("sz50_hist")
    time.sleep(0.01)
    ih.save(r.warehouse.members_dir, hist)
    assert r.warehouse.data_version(pool) == before          # 原样重存一遍：内容没变，不算数据变了
    hist.changes.append({"date": "2020-06-01", "added": ["600200.SH"], "removed": ["600010.SH"]})
    time.sleep(0.01)
    ih.save(r.warehouse.members_dir, hist)
    assert r.warehouse.data_version(pool) != before          # 名单变了，面板要重读
    assert "600010.SH" not in on_day(r.warehouse.panel("sz50_hist"), "2020-06-01")


def test_long_gone_stocks_are_not_refetched_every_day():
    w = wh.Warehouse.__new__(wh.Warehouse)
    now = datetime(2026, 12, 23, 20, 0, tzinfo=CN_TZ)        # 周三晚上
    stamp = lambda days: (now - timedelta(days=days)).timestamp()        # noqa: E731
    gone = {"bars": 300, "exhausted": 1, "start": "2018-01-01", "last": "2019-03-29"}
    live = dict(gone, last="2026-12-18")
    assert not w.is_fresh(dict(live, fetched_at=stamp(2)), date(2018, 1, 1), "CN", now)      # 平常的股票：两天前取的要更新
    assert w.is_fresh(dict(gone, fetched_at=stamp(2)), date(2018, 1, 1), "CN", now)          # 退市多年的：不用天天重取
    assert not w.is_fresh(dict(gone, fetched_at=stamp(40)), date(2018, 1, 1), "CN", now)     # 隔一个月再看一次
    assert w.ended(dict(gone, fetched_at=stamp(2))) and not w.ended(dict(live, fetched_at=stamp(2)))
    assert not w.ended(None) and not w.ended({"bars": 0, "last": None, "fetched_at": stamp(2)})


def test_stocks_the_source_does_not_have_are_not_asked_again_for_a_month(tmp_path):
    asked: list[str] = []
    r = make(tmp_path)
    r.warehouse.fetch = lambda symbol, start: asked.append(symbol) or bars_source(symbol, start)
    assert download(r, "sz50_hist").state == "done" and asked.count("600002.SH") == 1
    status = {p["id"]: p for p in r.warehouse.status()}["sz50_hist"]
    assert status["absent"] == 1 and status["stored"] == 53 and not status["needs_update"]
    again = download(r, "sz50_hist")
    assert again.state == "done" and asked.count("600002.SH") == 1 and again.result["failed"] == {}
    assert any("1 只数据源里没有日线" in n and "30 天后" in n for n in again.result["notes"])
    row = r.warehouse.symbol_rows(["600002.SH"])["600002.SH"]
    assert not r.warehouse.known_absent(row, "history", now=row["error_at"] + wh.RECHECK_GONE + 1)      # 过了一个月再试
    assert not r.warehouse.known_absent(row, "index")        # 今天名单的池照旧：每次都重试


def test_without_the_client_nothing_is_started(monkeypatch, tmp_path):
    monkeypatch.setattr(bs_client, "available", lambda: (False, bs_client.INSTALL_HINT))
    with pytest.raises(bs_client.BaostockError, match="pip install baostock") as err:
        wh.fetch_history("sz50", None, tmp_path)
    assert err.value.code == "unavailable" and not (tmp_path / "baostock_usage.json").exists()


def test_the_real_fetch_reports_progress_saves_as_it_goes_and_can_be_stopped(monkeypatch, tmp_path):
    opened = []

    class Session:                                           # 连接的替身：真的那个在测试里不许连
        def __init__(self, usage=None, **kw):
            opened.append(usage)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        members = staticmethod(fetcher(TIMELINE))

    monkeypatch.setattr(bs_client, "available", lambda: (True, ""))
    monkeypatch.setattr(bs_client, "Session", Session)
    job = Job("download", "取名单", "download")
    hist = wh.fetch_history("sz50", None, tmp_path, job)
    assert hist.first == "2006-01-02" and len(hist.changes) == 2 and hist.source == bs_client.SOURCE
    assert job.stage == "名单" and job.total > 200 and job.done == job.total and "上证50" in job.message
    assert ih.load(tmp_path / "members", "sz50").digest() == hist.digest()         # 边取边存
    assert opened[0].path == tmp_path / "baostock_usage.json"
    stopped = Job("download", "取名单", "download")
    stopped.cancel() if hasattr(stopped, "cancel") else stopped._cancel.set()
    with pytest.raises(Cancelled):
        wh.fetch_history("sz50", None, tmp_path / "other", stopped)


def test_holdout_is_shared_with_the_plain_pool(tmp_path):
    r = make(tmp_path)
    assert download(r, "sz50_hist").state == "done" and download(r, "sz50").state == "done"
    r.set_holdout("sz50_hist", "2020-06-01", "留半年")
    assert r.holdouts.start("sz50") == r.holdouts.start("sz50_hist") == date(2020, 6, 1)
    for pool in ("sz50", "sz50_hist"):
        panel, _ = r.sample(pool)
        assert str(panel.dates[-1]) < "2020-06-01"
    r.holdouts.record_look("sz50", "2020-06-01", "看一眼", "factor", "k1", {})
    assert r.holdouts.counts("sz50_hist")["pool_looks"] == 1 and r.holdouts.get("sz50_hist")["pool"] == "sz50_hist"
    assert wh.holdout_pool("custom-abc") == "custom-abc"


# ---------------------------------------------------------------- 排名、打分只在当天的成分股里 ----

def member_panel(n=12, seed=3):
    """合成面板加一张名单：前 8 只一直在；第 8、9 只后一半才进；第 10、11 只前一半在、后一半调出。"""
    panel, score = synthetic_panel(n, date(2019, 1, 1), date(2021, 12, 31), seed=seed, market="CN", lots=100)
    t = len(panel.dates)
    member = np.zeros((t, n), dtype=bool)
    member[:, :8] = True
    member[t // 2:, 8:10] = True
    member[:t // 2, 10:] = True
    return dataclasses.replace(panel, member=member), score


def test_formulas_rank_among_the_days_members_but_look_back_through_all_prices():
    panel, _ = member_panel()
    plain = dataclasses.replace(panel, member=None)
    t, half = len(panel.dates), len(panel.dates) // 2
    mom = formula.evaluate(panel, "pct_change(close, 60)")
    full = formula.evaluate(plain, "pct_change(close, 60)")
    assert not np.isfinite(mom[~panel.member]).any()
    np.testing.assert_allclose(mom[panel.member], full[panel.member], equal_nan=True)
    assert np.isfinite(mom[half, 8])                         # 进名单的第一天就有值：窗口用的是进名单以前的行情
    rank = formula.evaluate(panel, "cs_rank(pct_change(close, 60))")
    want = formula.cs_rank(np.where(panel.member, full, np.nan))
    np.testing.assert_allclose(rank, want, equal_nan=True)
    row = rank[half + 5]
    assert np.nanmin(row) == 0 and np.nanmax(row) == 1 and np.isfinite(row).sum() == 10     # 只有当天名单里的 10 只
    smooth = formula.evaluate(panel, "mean(cs_rank(close), 20)")
    assert not np.isfinite(smooth[half:half + 19, 8]).any() and np.isfinite(smooth[half + 19, 8])   # 进名单后攒够窗口才有值
    assert (only_members(plain, full) is full) and not np.isfinite(only_members(panel, full)[~panel.member]).any()


def test_model_targets_rank_among_members():
    panel, _ = member_panel()
    y = model.targets(panel, 5, "next_open", "ridge")
    from stockagent.server.research import factor
    fwd = factor.forward_returns(panel, 5, "next_open")
    np.testing.assert_allclose(y, formula.cs_rank(np.where(panel.member, fwd, np.nan)) - 0.5, equal_nan=True)
    assert not np.isfinite(y[~panel.member]).any()
    x = model.features(panel, ["pct_change(close, 20)", "std(ret, 20)"])
    assert not np.isfinite(x[~panel.member]).any()


def wide_member_panel(n=40, listed=14, seed=7):
    """进过名单的有 n 只，每天名单里只有 listed 只，而且隔一阵换一批（像真的历史池：列多、每天用到的少）。"""
    panel, _ = synthetic_panel(n, date(2018, 1, 1), date(2019, 12, 31), seed=seed)
    t = panel.close.shape[0]
    member = np.zeros(panel.close.shape, dtype=bool)
    for i in range(t):
        first = (i // 60) * 3 % n                             # 每 60 天名单往后挪 3 只
        member[i, [(first + k * 2) % n for k in range(listed)]] = True
    return dataclasses.replace(panel, member=member)


def test_packing_puts_each_days_members_first_and_back_again():
    panel = wide_member_panel()
    cols = model.packing(panel)
    assert cols.shape == (panel.close.shape[0], 14) and model.width(panel) == 14
    assert model.packing(dataclasses.replace(panel, member=None)) is None
    assert model.width(dataclasses.replace(panel, member=None)) == 40
    for i in (0, 77, 300):                                    # 每天：就是当天名单里的那几列，先后照原来的
        assert list(cols[i]) == list(np.flatnonzero(panel.member[i]))
    table = np.arange(panel.close.size, dtype=float).reshape(panel.close.shape)
    packed = model.pack(table, cols)
    np.testing.assert_array_equal(packed[5], table[5, panel.member[5]])
    np.testing.assert_array_equal(model.unpack(packed, cols, 40), np.where(panel.member, table, np.nan))
    assert model.pack(table, None) is table and model.unpack(table, None, 40) is table
    uneven = panel.member.copy()
    uneven[10, np.flatnonzero(uneven[10])[:4]] = False        # 有一天名单里少 4 只：空位是 −1，挤紧以后是 NaN
    cols = model.packing(dataclasses.replace(panel, member=uneven))
    assert list(cols[10][-4:]) == [-1] * 4 and np.isnan(model.pack(table, cols)[10, -4:]).all()
    np.testing.assert_array_equal(model.unpack(model.pack(table, cols), cols, 40), np.where(uneven, table, np.nan))


@pytest.mark.parametrize("kind", ["ridge", "logistic"])
def test_models_train_on_the_days_members_only_and_get_the_same_scores(kind, monkeypatch):
    """挤紧了训练和不挤紧算出来一样（只差浮点的末位）；打分放回原来的列，名单以外没有值。"""
    from stockagent.server.research import specs
    panel = wide_member_panel()
    spec = specs.model_spec({"pool": "p", "features": ["-pct_change(close, 5)", "cs_rank(volume)", "std(ret, 10)"],
                             "train_days": 120, "retrain_every": 15, "horizon": 3, "model": kind})
    packed = model.run(panel, spec)
    assert packed["score"].shape == panel.close.shape and not np.isfinite(packed["score"][~panel.member]).any()
    assert np.isfinite(packed["score"]).sum() > 1000
    monkeypatch.setattr(model, "packing", lambda panel: None)
    plain = model.run(panel, spec)
    np.testing.assert_allclose(packed["score"], plain["score"], rtol=1e-7, atol=1e-10, equal_nan=True)
    assert [r["rows"] for r in packed["refits"]] == [r["rows"] for r in plain["refits"]]
    assert packed["first"] == plain["first"]


def test_the_deep_template_packs_the_same_way(monkeypatch):
    """深度学习模板（numpy 的实现）：送进去训练的行一模一样，所以打分逐位相同。"""
    from stockagent.server.research import deep
    panel = wide_member_panel()
    spec = deep.signal_spec({"pool": "p", "features": ["-pct_change(close, 5)", "std(ret, 10)"], "train_days": 120,
                             "retrain_every": 30, "horizon": 3,
                             "net": {"hidden": [8], "epochs": 2, "batch": 256, "engine": "numpy", "seed": 7}})
    packed = deep.run(panel, spec)
    assert packed["score"].shape == panel.close.shape and not np.isfinite(packed["score"][~panel.member]).any()
    assert np.isfinite(packed["score"]).sum() > 1000
    monkeypatch.setattr(model, "packing", lambda panel: None)
    plain = deep.run(panel, spec)
    np.testing.assert_allclose(packed["score"], plain["score"], rtol=1e-9, atol=1e-12, equal_nan=True)
    assert [r["train_ic"] for r in packed["refits"]] == [r["train_ic"] for r in plain["refits"]]


def test_a_model_on_a_wide_history_pool_is_sized_by_the_days_members(monkeypatch):
    from stockagent.server.research import specs
    from stockagent.server.research.colab_jobs import ColabJobs
    panel = wide_member_panel()
    t = panel.close.shape[0]
    spec = specs.model_spec({"pool": "p", "features": ["-pct_change(close, 5)", "std(ret, 10)"], "train_days": 120,
                             "retrain_every": 15, "horizon": 3})
    monkeypatch.setattr(model, "MAX_CELLS", t * 14 * 2)        # 按每天名单里的 14 只算刚好够，按 40 列算就超了
    assert np.isfinite(model.run(panel, spec)["score"]).any()
    ColabJobs._precheck(panel, spec)
    with pytest.raises(ResearchError, match="数据太多"):
        model.run(dataclasses.replace(panel, member=None), spec)
    with pytest.raises(ResearchError, match="数据太多"):
        ColabJobs._precheck(dataclasses.replace(panel, member=None), spec)


def test_the_model_lookahead_check_passes_when_the_list_size_changes_over_time():
    """截短的面板里一天最多的只数可能比完整的少（挤紧以后宽度不一样），查偷看未来不能因此误报。"""
    from stockagent.server.research import specs
    panel = wide_member_panel()
    member = panel.member.copy()
    late = member[400:].copy()
    late[:, 30] = True                                        # 后来名单多了一只：完整面板宽 15，截短的宽 14
    member[400:] = late
    panel = dataclasses.replace(panel, member=member)
    assert model.width(panel) == 15 and model.width(panel.slice(0, 380)) == 14
    spec = specs.model_spec({"pool": "p", "features": ["-pct_change(close, 5)", "cs_rank(volume)", "std(ret, 10)"],
                             "train_days": 120, "retrain_every": 15, "horizon": 3})
    fit = model.run(panel, spec)
    res = library.lookahead(panel, {"score": (fit["score"], fit["first"])},
                            lambda cut: {"score": (model.run(cut, spec)["score"], fit["first"])})
    assert res["ok"], res


def test_factor_evaluation_counts_only_members_even_for_a_score_nobody_filtered():
    from stockagent.server.research import factor
    panel, score = member_panel(n=30, seed=5)
    member = np.zeros(panel.close.shape, dtype=bool)
    member[:, :20] = True                                     # 后 10 只从来不在名单里
    panel = dataclasses.replace(panel, member=member)
    raw = factor.evaluate(panel, score)                       # 打分表没筛过（比如外面导进来的）
    masked = factor.evaluate(panel, np.where(member, score, np.nan))
    assert raw["summary"] == masked["summary"] and raw["settings"]["symbols"] == 30 and raw["settings"]["listed"] == 20
    plain = factor.evaluate(dataclasses.replace(panel, member=None), score)
    assert "listed" not in plain["settings"] and plain["summary"] != raw["summary"]
    day = str(panel.dates[100])[:10]
    assert factor.snapshot(panel, score, day)["count"] == 20 and factor.snapshot(dataclasses.replace(panel, member=None), score, day)["count"] == 30


def test_lookahead_check_still_passes_with_a_member_table():
    panel, _ = member_panel()
    f = "cs_rank(pct_change(close, 20))"
    res = library.lookahead(panel, {"score": (formula.evaluate(panel, f), 0)},
                            lambda cut: {"score": (formula.evaluate(cut, f), 0)})
    assert res["ok"], res


# ---------------------------------------------------------------- 回测、基准、配置 ----

def with_member(panel, member):
    return dataclasses.replace(panel, member=np.array(member, dtype=bool).reshape(panel.close.shape))


def test_benchmarks_only_buy_what_was_listed_when_decided():
    closes = [[10, 20, 30], [10, 20, 30], [11, 22, 60], [12, 20, 90]]
    listed = [[1, 1, 0], [1, 1, 0], [1, 1, 1], [1, 1, 1]]            # 第三只第 2 天才进名单
    p = with_member(make_panel(closes, symbols=("A.US", "B.US", "C.US"), market="US"), listed)
    hold = pf.frictionless(p, [1], 0, 3, "next_open", rebalance=False)
    np.testing.assert_allclose(hold, [1, 1, 1.1, 1.1])               # 只买了 A、B，各一半：C 涨了两倍也不算
    free = pf.frictionless(dataclasses.replace(p, member=None), [1], 0, 3, "next_open", rebalance=False)
    assert free[-1] == pytest.approx((1.2 + 1.0 + 3.0) / 3)          # 没有名单的池照旧：三只平分
    again = pf.frictionless(p, [1, 3], 0, 3, "next_open", rebalance=True)
    # 第 3 天重新分平：按第 2 天收盘后的名单（三只都在），当天开盘价 = 收盘价
    assert again[-1] == pytest.approx(0.5 * 12 / 10 + 0.5 * 20 / 20)
    same_day = pf.frictionless(p, [1], 0, 3, "close", rebalance=False)          # 收盘成交：看当天的名单
    np.testing.assert_allclose(same_day, [1, 1, 1.1, 1.1])


def test_the_equal_weight_benchmark_sells_a_dropped_stock_at_the_price_it_trades_at():
    closes = [[10, 10], [10, 10], [10, 10], [20, 10], [20, 10]]
    opens = [[10, 10], [10, 10], [10, 10], [10, 10], [20, 10]]
    listed = [[1, 1], [1, 1], [0, 1], [0, 1], [0, 1]]                 # A 第 2 天收盘后已经不在名单里；第 3 天开盘 10、收盘 20
    p = with_member(make_panel(closes, opens=opens, symbols=("A.US", "B.US"), market="US"), listed)
    eq = pf.frictionless(p, [1, 3], 0, 4, "next_open", rebalance=True)
    np.testing.assert_allclose(eq, [1, 1, 1, 1, 1])                   # 第 3 天按开盘价 10 卖掉 A：它当天涨到 20 和这条线无关
    free = pf.frictionless(dataclasses.replace(p, member=None), [1, 3], 0, 4, "next_open", rebalance=True)
    np.testing.assert_allclose(free, [1, 1, 1, 1.5, 1.5])             # 没有名单：A、B 一直各一半，和以前一样


def test_a_holding_dropped_from_the_list_with_no_bars_for_a_year_is_settled_at_its_last_close(monkeypatch):
    monkeypatch.setattr(pf, "GONE_AFTER", 5)
    nan = np.nan
    closes = [[10, 50], [10, 50], [12, 50], [nan, 50], [nan, 50], [nan, 50], [nan, 50], [nan, 50], [nan, 55], [nan, 55]]
    gone = [[1, 1]] * 3 + [[0, 1]] * 7                               # A 没行情的那天起就不在名单里了（退市的当即调出）
    panel = lambda rows, listed: with_member(make_panel(rows, symbols=("A.US", "B.US"), market="US"), listed)  # noqa: E731
    plan = {0: [0.5, 0.5], 8: [0.0, 1.0]}
    res = run(panel(closes, gone), plan, capital=1000, multiple=0)
    assert [(o["date"], o["symbol"], o["side"], o["shares"], o["reason"]) for o in res.orders[:3]] == [
        ("2024-01-03", "A.US", "buy", 50, "调仓"), ("2024-01-03", "B.US", "buy", 10, "调仓"),
        ("2024-01-09", "A.US", "sell", 50, pf.REASON_GONE)]            # 连着 5 天没有行情：按最后的收盘价 12 了结
    order = res.orders[2]
    assert order["price"] == 12 and order["amount"] == 600 and order["fee"] == 0
    assert res.settled == [{"date": "2024-01-09", "symbol": "A.US", "last_bar": "2024-01-04", "amount": 600.0}]
    assert res.cash[7] == pytest.approx(600) and res.holdings[7] == 1 and res.idle_end == []
    trade = next(t for t in res.trades if t["symbol"] == "A.US")
    assert trade["reason"] == pf.REASON_GONE and trade["pnl"] == pytest.approx(100) and not trade["open"]
    assert res.orders[3]["symbol"] == "B.US" and res.orders[3]["side"] == "buy"      # 第 9 天的调仓用上了拿回来的钱
    assert res.equity[-1] == pytest.approx(1000 + 100 + 10 * 5)
    # 了结的那一笔不是真的卖出：不算补单，也不算进换手
    section = report.orders_section(res.orders, res.blocked, res.blocked_events)
    assert section["settled"] == 1 and section["retries"] == 0 and section["sells"] == 1 and section["count"] == 4
    traded = sum(o["amount"] for o in res.orders if o["reason"] == "调仓")
    turnover = report.costs_section(res, 1000, 252)["turnover_annual"]
    assert turnover == pytest.approx(traded / 2 / float(np.mean(res.equity)) / (9 / 252), abs=6e-4)

    # 只看过去：后来又有行情也好、再也没有也好，了结以前的每一天都一样
    back = [row[:] for row in closes]
    back[9][0] = 20.0
    other = run(panel(back, gone), plan, capital=1000, multiple=0)
    np.testing.assert_allclose(other.equity[:9], res.equity[:9])
    assert other.settled == res.settled

    short = [[10, 50], [10, 50], [12, 50], [nan, 50], [nan, 50], [nan, 50], [14, 50], [14, 50], [14, 50], [14, 50]]
    kept = run(panel(short, gone), {0: [0.5, 0.5]}, capital=1000, multiple=0)
    assert kept.settled == [] and kept.holdings[-1] == 2 and kept.idle_end == []     # 停牌三天又回来的：不动


def test_a_long_suspension_is_held_while_the_stock_is_still_listed_or_there_is_no_list(monkeypatch):
    """长期停牌和退市，光看行情分不出来：有名单的池看那天还在不在名单里，没有名单的池不了结（长江电力 2008 ~ 2009 年
    停了 251 个交易日，一直在上证50 里；照「一年没有行情就了结」会在复牌前两天把它按停牌前的价钱了结）。"""
    monkeypatch.setattr(pf, "GONE_AFTER", 5)
    nan = np.nan
    closes = [[10, 50], [10, 50], [12, 50], [nan, 50], [nan, 50], [nan, 50], [nan, 50], [nan, 50], [nan, 55], [nan, 55], [6, 55],
              [6, 55]]
    symbols = ("A.US", "B.US")
    plan = {0: [0.5, 0.5], 8: [0.0, 1.0]}
    stuck = {"symbol": "A.US", "last_bar": "2024-01-04", "days": 7, "amount": 600.0}

    plain = make_panel(closes[:10], symbols=symbols, market="US")                     # 没有名单的池：不了结
    res = run(plain, plan, capital=1000, multiple=0)
    assert res.settled == [] and res.holdings[-1] == 2 and res.idle_end == [stuck]
    assert res.blocked["suspended"] == 1                                              # 最后一天想卖，停着牌卖不掉
    assert res.equity[-1] == pytest.approx(600 + 10 * 55)                             # A 按最后的收盘价 12 算着

    listed = with_member(plain, [[1, 1]] * 10)                                        # 一直在名单里：不了结
    res = run(listed, plan, capital=1000, multiple=0)
    assert res.settled == [] and res.idle_end == [stuck]

    resumed = with_member(make_panel(closes, symbols=symbols, market="US"), [[1, 1]] * 12)
    res = run(resumed, plan, capital=1000, multiple=0)                                # 复牌那天按真的价钱卖掉：亏的照实算
    assert res.settled == [] and res.idle_end == []
    sell = next(o for o in res.orders if o["symbol"] == "A.US" and o["side"] == "sell")
    assert (sell["date"], sell["price"], sell["reason"]) == ("2024-01-12", 6, "补单")
    assert next(t for t in res.trades if t["symbol"] == "A.US")["pnl"] == pytest.approx(50 * (6 - 10))

    later = with_member(plain, [[1, 1]] * 9 + [[0, 1]])                               # 停了很久以后才调出名单：调出那天了结
    res = run(later, plan, capital=1000, multiple=0)
    assert [(x["date"], x["symbol"]) for x in res.settled] == [("2024-01-11", "A.US")] and res.idle_end == []

    stale = with_member(plain, [[1, 1]] * 3 + [[0, 0]] * 7)                           # 名单过期、整行是假的日子：不判断
    res = run(stale, plan, capital=1000, multiple=0)
    assert res.settled == [] and res.idle_end == [stuck]


def test_allocation_leaves_out_whoever_is_not_listed_that_day():
    panel, _ = member_panel()
    spec = {"symbols": None, "lookback": 60, "rebalance": 20, "start": None, "methods": ["equal", "min_variance"],
            "shrink": "ledoit_wolf", "max_weight": 0.5, "risk_aversion": 5.0}
    out = allocation.simulate(panel, spec)
    held = {row["symbol"] for row in out["latest"]["rows"]}
    last = {s for s, m in zip(panel.symbols, panel.member[-1]) if m}
    assert held == last and len(held) == 10                           # 最后一天不在名单里的两只不分钱
    assert out["settings"]["assets"] == 12 and out["settings"]["listed"] == 10
    assert "进过名单的 12 只（每次调整只分给当天名单里的，约 10 只）" in out["notes"][0]
    plain = allocation.simulate(dataclasses.replace(panel, member=None), spec)
    assert "listed" not in plain["settings"] and "，12 只，回看" in plain["notes"][0]
    assert allocation.pick(panel, None) == list(range(12))
    allocation_cap = allocation.MAX_ASSETS
    try:
        allocation.MAX_ASSETS = 10                                     # 每天名单里最多 10 只：不超；12 列全算就超了
        assert len(allocation.pick(panel, None)) == 12
        with pytest.raises(ResearchError, match="有 12 只"):
            allocation.pick(dataclasses.replace(panel, member=None), None)
    finally:
        allocation.MAX_ASSETS = allocation_cap
    window = np.ones((60, 3)) * np.arange(60)[:, None]
    np.testing.assert_array_equal(np.isnan(allocation._listed(window, np.array([[True, False, True]]), 0)).all(axis=0),
                                  [False, True, False])


# ---------------------------------------------------------------- Python 代码、笔记本、Colab ----

def test_python_code_gets_the_member_table_and_scores_outside_it_do_not_count():
    panel, _ = member_panel()
    plain = dataclasses.replace(panel, member=None)
    inputs = pycode.panel_inputs(panel)
    assert inputs["member"].dtype == bool and "member" not in pycode.panel_inputs(plain)
    bars = pycode.bars(inputs)
    assert isinstance(bars.member, pd.DataFrame) and bool(bars.member.iloc[0, 0]) and not bool(bars.member.iloc[0, 8])
    assert pycode.bars(pycode.panel_inputs(plain)).member is None
    assert pycode.data_digest(panel) != pycode.data_digest(plain)
    flipped = dataclasses.replace(panel, member=~panel.member)
    assert pycode.data_digest(flipped) != pycode.data_digest(panel)
    table = pd.DataFrame(1.0, index=pd.DatetimeIndex(panel.dates), columns=panel.symbols)
    out = pycode.align_frame(panel, table)
    assert np.isfinite(out[panel.member]).all() and not np.isfinite(out[~panel.member]).any()
    assert np.isfinite(pycode.align_frame(plain, table)).all()
    only_outsiders = pd.DataFrame(np.nan, index=pd.DatetimeIndex(panel.dates), columns=panel.symbols)
    only_outsiders.iloc[5, 8] = 1.0                           # 第 5 天把钱全给一只当时不在名单里的
    only_outsiders.iloc[9, 0] = 0.4
    as_score = pycode.align_frame(panel, only_outsiders)
    assert not np.isfinite(as_score[5]).any()
    as_weights = pycode.align_frame(panel, only_outsiders, keep_rows=True)
    assert (as_weights[5][panel.member[5]] == 0).all() and np.isnan(as_weights[5][~panel.member[5]]).all()   # 仍是调仓日：全留现金
    days, targets = pycode.target_weights(panel, as_weights, 0, 20)
    assert days == [5, 9] and targets[5].sum() == 0 and targets[9][0] == 0.4
    picked = qapi._pick(panel, [panel.symbols[9], panel.symbols[0]])
    assert picked.member.shape == (len(panel.dates), 2) and (picked.member[:, 0] == panel.member[:, 9]).all()
    assert qapi.Bars(panel, []).member.shape == panel.close.shape and qapi.Bars(plain, []).member is None


def test_colab_file_carries_the_member_table_only_when_there_is_one():
    panel, _ = member_panel()
    plain = dataclasses.replace(panel, member=None)
    back = colab_entry.unpack_panel(colab_entry.pack_panel(panel))
    assert back.member.dtype == bool and (back.member == panel.member).all()
    raw = colab_entry.pack_panel(plain)
    with np.load(__import__("io").BytesIO(raw)) as z:
        assert "member" not in z.files                                # 没有名单的池：文件里没有这一项，和以前一样
    assert colab_entry.unpack_panel(raw).member is None


# ---------------------------------------------------------------- 别的模块 ----

def test_pattern_statistics_do_not_pick_a_history_pool():
    class Reader:
        def pools(self):
            return [{"id": "hs300_hist", "kind": "history", "members": ["600000.SH", "600001.SH", "600002.SH"]},
                    {"id": "hs300", "kind": "index", "members": ["600000.SH", "600001.SH"]}]

        def symbol_rows(self, members):
            return {s: {"bars": 100, "last": "2026-12-18"} for s in members}

    assert pa_pool.pick_pool(Reader(), "600000.SH").pool["id"] == "hs300"       # 历史池更大，也不选它


def test_real_downloads_go_through_the_baostock_guard(tmp_path):
    """没换替身的话走的是 bs_client：测试里它不连真的服务器，下载照实失败、不留半截。"""
    r = Research(tmp_path, fetch=bars_source, quotes=lambda syms: {}, pause=0.0, retry_waits=(0.0,))
    job = download(r, "sz50_hist")
    assert job.state == "failed" and "历史成分股没取到" in job.error
    with pytest.raises(ResearchError, match="还没有存下任何日线|没有存下来|先在数据仓里下载"):
        r.warehouse.panel("sz50_hist")
