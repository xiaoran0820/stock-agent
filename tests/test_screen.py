"""选股：排行榜的解析和单位、整池翻页和缓存、每个内置策略、剔除项、自己搭条件的校验、两段式。不联网。"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from stockagent import screen
from stockagent.data import http, service, tencent
from stockagent.data.http import DataError
from stockagent.data.service import Board, History, Members
from stockagent.markets import parse_symbol

from .conftest import make_frame, skip_sleep

SAMPLES = json.loads((Path(__file__).parent / "rank_samples.json").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def fresh_cache():
    service._cache.clear()
    yield
    service._cache.clear()


# ------------------------------------------------------------ 解析和单位 ----

def _parsed(market: str, key: str) -> dict[str, dict]:
    rows = [tencent.parse_rank_row(market, r) for r in SAMPLES[key]["data"]["rank_list"]]
    return {r["symbol"]: r for r in rows if r}


def test_cn_rank_rows_use_the_same_units_as_quotes():
    rows = _parsed("CN", "cn")
    icbc = rows["601398.SH"]
    # 和同一时间 qt.gtimg.cn 的行情逐项对过（见样本文件的说明）
    assert icbc["volume"] == pytest.approx(314920600)                 # 手 -> 股
    assert icbc["amount"] == pytest.approx(2854820000)                # 万元 -> 元
    assert icbc["market_cap"] == pytest.approx(3236169000000)         # 亿 -> 元
    assert icbc["float_market_cap"] == pytest.approx(2448079000000)
    assert (icbc["pe_ttm"], icbc["pb"], icbc["turnover_pct"], icbc["volume_ratio"]) == (8.42, 0.81, 0.12, 0.67)
    assert (icbc["chg_5d_pct"], icbc["chg_20d_pct"], icbc["chg_60d_pct"]) == (-1.63, 8.74, 12.53)
    assert icbc["main_net_inflow"] == pytest.approx(-245855300)        # 万元 -> 元
    assert icbc["main_net_inflow"] == pytest.approx(icbc["main_inflow"] - icbc["main_outflow"])
    assert icbc["main_net_ratio_pct"] == pytest.approx(-245855300 / 2854820000 * 100)
    assert icbc["board"] == "主板" and icbc["suspended"] is False and icbc["kind"] == "stock"
    assert rows["300750.SZ"]["board"] == "创业板" and rows["688845.SH"]["board"] == "科创板"
    assert rows["920319.BJ"]["board"] == "北交所"
    assert rows["002717.SZ"]["suspended"] is True and rows["000877.SZ"]["suspended"] is True   # state = S
    assert len(rows) == len(SAMPLES["cn"]["data"]["rank_list"])


def test_hk_rank_rows_have_fewer_fields():
    rows = _parsed("HK", "hk")
    tencent_hk = rows["00700.HK"]
    assert tencent_hk["volume"] == pytest.approx(13525378)             # 港股本来就是股
    assert tencent_hk["amount"] == pytest.approx(4625110465)           # 港元
    assert tencent_hk["market_cap"] == pytest.approx(31078.66e8)
    assert tencent_hk["chg_60d_pct"] is None and tencent_hk["main_net_inflow"] is None
    assert all(r["market"] == "HK" and r["board"] == "主板" for r in rows.values())
    assert tencent.parse_rank_row("CN", SAMPLES["hk"]["data"]["rank_list"][0]) is None   # 市场对不上就不要
    assert tencent.parse_rank_row("CN", {"code": "xx123"}) is None


# ------------------------------------------------------------ 整池翻页 ----

def _fake_board(rows: list[dict], page_cap: int = 200, fail: dict | None = None, shuffle_once: bool = False):
    """按 board_code 翻页的假接口。fail: {offset: 失败次数}；shuffle_once：第一遍里有一页的内容和前一页重复。"""
    calls = []
    fail = dict(fail or {})
    state = {"pass": 0}

    def get_json(url, params=None, **kw):
        off, count = int(params["offset"]), int(params["count"])
        calls.append((params.get("board_code") or params.get("board_type"), off, count))
        if count > page_cap:
            return SAMPLES["count_too_large"]
        if fail.get(off):
            fail[off] -= 1
            raise DataError("数据源 proxy.finance.qq.com 返回 HTTP 502")
        page = rows[off:off + count]
        if shuffle_once and off == count and state["pass"] == 0:
            page = rows[:count]                     # 排名变了：第二页又拿到了第一页的内容
            state["pass"] = 1
        return {"code": 0, "msg": "ok", "data": {"rank_list": page, "offset": off, "total": len(rows)}}

    return get_json, calls


def _cn_rows(n: int) -> list[dict]:
    template = SAMPLES["cn"]["data"]["rank_list"][0]
    return [{**template, "code": f"sh60{i:04d}", "name": f"股票{i}"} for i in range(n)]


def test_board_is_fetched_page_by_page_and_cached(monkeypatch):
    get_json, calls = _fake_board(_cn_rows(450))
    monkeypatch.setattr(http, "get_json", get_json)
    snap = service.get_board("CN", "aStock")
    assert len(snap.rows) == 450 and snap.total == 450 and snap.missing == 0
    assert sorted(off for _, off, _ in calls) == [0, 200, 400]
    assert {c for _, _, c in calls} == {200}
    assert service.get_board("CN", "aStock") is snap and len(calls) == 3          # 缓存：不再请求


def test_a_failed_page_is_retried_once_then_reported(monkeypatch):
    skip_sleep(monkeypatch, service)                                          # 重试前不用真的等
    get_json, calls = _fake_board(_cn_rows(450), fail={200: 1})
    monkeypatch.setattr(http, "get_json", get_json)
    assert len(service.get_board("CN", "aStock").rows) == 450
    assert [off for _, off, _ in calls].count(200) == 2

    service._cache.clear()
    get_json, _ = _fake_board(_cn_rows(450), fail={400: 2})
    monkeypatch.setattr(http, "get_json", get_json)
    with pytest.raises(DataError, match="第 3 页失败.*没有用不完整的数据"):
        service.get_board("CN", "aStock")


def test_a_failed_page_stops_the_pages_not_yet_fetched(monkeypatch):
    """R4：一页失败以后，排着队的页不再取（正在取的几页会取完）。

    leader 复查时担心会全部取完才报错；实测没有：Executor.map 的迭代器停下时会取消还没开始的任务。
    这个测试守住现在的行为，总数前后对不上（在循环里抛错）的情形也一样。"""
    skip_sleep(monkeypatch, service)                                          # 重试前不用真的等
    get_json, calls = _fake_board(_cn_rows(200 * 60), fail={200: 2})

    def slow(url, params=None, **kw):
        if int(params["offset"]) != 200:
            time.sleep(0.01)
        return get_json(url, params, **kw)
    monkeypatch.setattr(http, "get_json", slow)
    with pytest.raises(DataError, match="第 2 页失败"):
        service.get_board("CN", "aStock")
    assert len(calls) < 25                      # 60 页里只取了开头几页，没有全部取完才报错

    service._cache.clear()
    calls.clear()

    def shifting(url, params=None, **kw):
        if int(params["offset"]) == 200:            # 第 2 页的总数变了：数据源正在更新
            calls.append(("aStock", 200, 200))
            return {"code": 0, "msg": "ok", "data": {"rank_list": [], "offset": 200, "total": 200 * 60 + 1}}
        return slow(url, params, **kw)
    monkeypatch.setattr(http, "get_json", shifting)
    with pytest.raises(DataError, match="总数前后对不上"):
        service.get_board("CN", "aStock")
    assert len(calls) < 25


def test_reordering_between_pages_is_refetched(monkeypatch):
    get_json, calls = _fake_board(_cn_rows(450), shuffle_once=True)
    monkeypatch.setattr(http, "get_json", get_json)
    snap = service.get_board("CN", "aStock")
    assert len(snap.rows) == 450 and snap.missing == 0
    assert len(calls) == 6                                      # 第一遍少了 200 只，又整池取了一遍


def test_a_shrunken_pool_is_not_taken_as_the_whole(monkeypatch):
    # 港股多要就只给 20 只、总数也说成 20：靠"起码该有的只数"识别出来
    monkeypatch.setattr(http, "get_json", lambda url, params=None, **kw: SAMPLES["hk_overflow"])
    with pytest.raises(DataError, match="少于应有的 1500 只"):
        service.get_board("HK", "main", min_total=1500)
    monkeypatch.setattr(http, "get_json", lambda url, params=None, **kw: SAMPLES["count_too_large"])
    with pytest.raises(DataError, match="count too large"):
        tencent.rank_page("CN", "cyb", 0, 200, "marketValue")
    with pytest.raises(DataError):
        tencent.rank_page("US", "all", 0, 20, "marketValue")


def test_hk_pages_are_twenty_rows(monkeypatch):
    hk = SAMPLES["hk"]["data"]["rank_list"]
    rows = [{**hk[i % len(hk)], "code": f"hk{i:05d}"} for i in range(45)]
    get_json, calls = _fake_board(rows, page_cap=20)
    monkeypatch.setattr(http, "get_json", get_json)
    snap = service.get_board("HK", "main")
    assert len(snap.rows) == 45 and {c for _, _, c in calls} == {20} and len(calls) == 3


def test_index_members_come_from_the_index_board(monkeypatch):
    seen = []

    def get_json(url, params=None, **kw):
        seen.append(dict(params))
        return SAMPLES["index"]
    monkeypatch.setattr(http, "get_json", get_json)
    with pytest.raises(DataError, match="没有取全"):                    # 样本裁成了 6 只，但总数说是 50
        service.get_index_members("sh000016", min_total=45)
    service._cache.clear()
    sample = {**SAMPLES["index"], "data": {**SAMPLES["index"]["data"], "total": 6}}
    monkeypatch.setattr(http, "get_json", lambda url, params=None, **kw: sample)
    members = service.get_index_members("sh000016")
    assert len(members.symbols) == 6 and members.missing == 0
    assert all(re.fullmatch(r"\d{6}\.(SH|SZ)", m) for m in members.symbols)
    assert seen[0]["board_code"] == "sh000016" and seen[0]["sort_type"] == "price"


def test_an_index_list_that_lost_a_row_says_how_many(monkeypatch):
    """成分股名单翻页时也可能漏（容许范围和整池一样）：漏了几只要带出来给选股说明，这样的名单只留 10 分钟。"""
    rows = _cn_rows(450)
    rows[300] = rows[10]                    # 第二页里又出现了第一页的股票；被挤掉的那只两遍都没取到
    get_json, calls = _fake_board(rows)
    monkeypatch.setattr(http, "get_json", get_json)
    members = service.get_index_members("sh000905")
    assert len(members.symbols) == 449 and members.missing == 1 and "600300.SH" not in members.symbols
    assert len(calls) == 6                                                  # 少了就整份再取一遍
    assert service._cache._data[("members", "sh000905")][0] - time.time() <= 600
    service._cache.clear()
    get_json, _ = _fake_board(_cn_rows(450))
    monkeypatch.setattr(http, "get_json", get_json)
    assert service.get_index_members("sh000905").missing == 0
    assert service._cache._data[("members", "sh000905")][0] - time.time() > 600      # 全的名单留半天


def test_ttl_follows_the_trading_session(monkeypatch):
    monkeypatch.setattr(service, "prices_moving", lambda m: True)
    assert service._rank_ttl("CN") == 60 and service._rank_ttl("HK") == 180
    monkeypatch.setattr(service, "prices_moving", lambda m: False)
    monkeypatch.setattr(service, "seconds_to_next_session", lambda m: 300.0)
    assert service._rank_ttl("CN") == 300                     # 午休：缓存到下午开盘
    monkeypatch.setattr(service, "seconds_to_next_session", lambda m: None)
    assert service._rank_ttl("CN") == 1800                    # 已收盘：半小时


# ------------------------------------------------------------ 内置策略 ----

def row(code: str, name: str = "", **kw) -> dict:
    sym = parse_symbol(code)
    base = dict(symbol=sym.canonical, name=name or code, market=sym.market, kind=sym.kind, suspended=False,
                board="北交所" if sym.exchange == "BJ" else "主板", price=10.0, change=0.1, change_pct=1.0,
                amplitude_pct=2.0, turnover_pct=1.0, volume_ratio=1.0, pe_ttm=20.0, pb=2.0, market_cap=200e8,
                float_market_cap=150e8, speed_pct=0.0, chg_5d_pct=0.0, chg_10d_pct=0.0, chg_20d_pct=0.0,
                chg_60d_pct=0.0, chg_ytd_pct=0.0, chg_52w_pct=0.0, volume=1e7, amount=2e8, main_net_inflow=0.0,
                main_inflow=0.0, main_outflow=0.0, main_net_inflow_5d=0.0, main_net_ratio_pct=0.0)
    if sym.market == "HK":
        for k in ("chg_5d_pct", "chg_10d_pct", "chg_20d_pct", "chg_60d_pct", "chg_ytd_pct", "chg_52w_pct",
                  "main_net_inflow", "main_inflow", "main_outflow", "main_net_inflow_5d", "main_net_ratio_pct"):
            base[k] = None
    base.update(kw)
    return base


@pytest.fixture
def pool(monkeypatch):
    """把股票池、指数成分、批量行情换成手工构造的。返回 set(rows, members=None, quotes=None)。"""
    state = {"rows": [], "members": None, "quotes": {}, "quote_calls": [], "missing": 0, "members_missing": 0}

    def get_board(market, board, min_total=1):
        rows = [r for r in state["rows"] if r["market"] == market]
        return Board(market, board, rows, len(rows) + state["missing"], time.time(), False, state["missing"])

    def get_index_members(board, min_total=1):
        return Members(list(state["members"]), state["members_missing"])

    def get_quotes(symbols):
        state["quote_calls"].append(list(symbols))
        out = []
        for s in symbols:
            s = str(s)
            if s in state["quotes"]:
                out.append(dict(state["quotes"][s], symbol=s))
            elif s in ("000300.SH", "HSI.HK", "INX.US", "000016.SH"):
                out.append({"symbol": s, "name": "基准", "price": 4000.0, "time": "2026-12-03T15:00:01+08:00"})
            else:
                out.append({"symbol": s, "error": "没有查到该代码的行情"})
        return out

    monkeypatch.setattr(screen.ds, "get_board", get_board)
    monkeypatch.setattr(screen.ds, "get_index_members", get_index_members)
    monkeypatch.setattr(screen.ds, "get_quotes", get_quotes)

    def setup(rows, members=None, quotes=None, missing=0, members_missing=0):
        """missing：快照翻页时漏掉的只数；members_missing：成分股名单翻页时漏掉的只数。"""
        state.update(rows=rows, members=members, quotes=quotes or {}, missing=missing, members_missing=members_missing)
        return state
    return setup


def picked(result) -> list[str]:
    return [i["name"] for i in result["items"]]


def run(universe="a_all", **kw):
    return screen.run(screen.ScreenRequest(universe, **kw))


def test_value_preset(pool):
    pool([row("600001", "便宜大盘", pe_ttm=8, pb=0.8, market_cap=3000e8),
          row("600002", "亏损", pe_ttm=-5, pb=0.5, market_cap=500e8),
          row("600003", "太小", pe_ttm=12, pb=1.2, market_cap=50e8),
          row("600004", "刚好", pe_ttm=15, pb=1.5, market_cap=100e8),
          row("600005", "市盈率高", pe_ttm=15.01, pb=1.0, market_cap=500e8),
          row("600006", "市净率高", pe_ttm=10, pb=2.0, market_cap=500e8),
          row("600007", "缺市净率", pe_ttm=9, pb=None, market_cap=500e8)])
    r = run(preset="value")
    assert picked(r) == ["便宜大盘", "刚好"]                           # 按市盈率从低到高
    assert r["counts"]["matched"] == 2 and r["counts"]["scanned"] == 7
    assert "市盈率(TTM) 大于 0 倍（排除亏损股）" in r["rules"] and "总市值 不低于 100 亿元" in r["rules"]
    assert any("1 只缺少「市净率」" in n for n in r["notes"])
    assert [c["key"] for c in r["columns"]] == ["pe_ttm", "pb", "market_cap", "chg_ytd_pct"]
    assert r["items"][0]["values"]["market_cap"] == 300000000000 and r["items"][0]["currency"] == "CNY"
    assert picked(run(preset="value", params={"cap_min_yi": 0})) == ["便宜大盘", "太小", "刚好"]


def test_momentum_preset(pool):
    pool([row("600001", "强", chg_60d_pct=40, chg_20d_pct=10, chg_5d_pct=3),
          row("600002", "近月回落", chg_60d_pct=30, chg_20d_pct=-2, chg_5d_pct=1),
          row("600003", "过热", chg_60d_pct=20, chg_20d_pct=5, chg_5d_pct=20),
          row("600004", "刚够", chg_60d_pct=15, chg_20d_pct=0.1, chg_5d_pct=15),
          row("600005", "不够", chg_60d_pct=14.9, chg_20d_pct=5, chg_5d_pct=1)])
    assert picked(run(preset="momentum")) == ["强", "刚够"]


def test_volume_surge_preset(pool):
    pool([row("600001", "放量涨", change_pct=5, volume_ratio=3, turnover_pct=8),
          row("600002", "放量更大", change_pct=2, volume_ratio=4, turnover_pct=3),
          row("600003", "跌", change_pct=-1, volume_ratio=5, turnover_pct=8),
          row("600004", "换手太高", change_pct=5, volume_ratio=5, turnover_pct=20),
          row("600005", "没放量", change_pct=5, volume_ratio=1.5, turnover_pct=8)])
    assert picked(run(preset="volume_surge")) == ["放量更大", "放量涨"]
    with pytest.raises(screen.ScreenError, match="下限不能大于上限"):
        run(preset="volume_surge", params={"turnover_min": 20, "turnover_max": 10})


def test_oversold_and_reversal_presets(pool):
    pool([row("600001", "超跌回升", chg_60d_pct=-40, chg_5d_pct=3, chg_20d_pct=-5, pe_ttm=10, volume_ratio=1.5),
          row("600002", "还在跌", chg_60d_pct=-50, chg_5d_pct=-1, chg_20d_pct=-20, pe_ttm=10, volume_ratio=0.8),
          row("600003", "亏损", chg_60d_pct=-45, chg_5d_pct=5, chg_20d_pct=-15, pe_ttm=-3, volume_ratio=0.6),
          row("600004", "跌得少", chg_60d_pct=-20, chg_5d_pct=5, chg_20d_pct=-12, pe_ttm=10, volume_ratio=1.2)])
    assert picked(run(preset="oversold")) == ["超跌回升"]
    assert picked(run(preset="reversal")) == ["还在跌", "亏损"]            # 缩量、近 20 日跌得多，按跌幅从大到小


def test_money_flow_and_small_cap_presets(pool):
    pool([row("600001", "大单买", main_net_ratio_pct=15, change_pct=2, amount=3e8, float_market_cap=30e8, pe_ttm=30),
          row("600002", "成交太少", main_net_ratio_pct=30, change_pct=2, amount=0.5e8, float_market_cap=10e8, pe_ttm=8),
          row("600003", "下跌", main_net_ratio_pct=20, change_pct=-1, amount=3e8, float_market_cap=20e8, pe_ttm=-2),
          row("600004", "大盘", main_net_ratio_pct=5, change_pct=1, amount=9e8, float_market_cap=900e8, pe_ttm=10)])
    assert picked(run(preset="money_flow")) == ["大单买"]
    assert picked(run(preset="small_cap")) == ["成交太少", "大单买"]          # 亏损的剔除，按流通市值从小到大


def test_near_high_checks_52w_high_for_the_head_of_the_first_stage(pool, monkeypatch):
    monkeypatch.setattr(screen, "QUOTE_LIMIT", 2)
    state = pool([row("600001", "一年涨最多", chg_52w_pct=80, chg_60d_pct=10, price=19.5),
                  row("600002", "第二", chg_52w_pct=60, chg_60d_pct=10, price=15.0),
                  row("600003", "第三", chg_52w_pct=50, chg_60d_pct=10, price=10.0),
                  row("600004", "近季度跌", chg_52w_pct=90, chg_60d_pct=-1, price=10.0)],
                 quotes={"600001.SH": {"high_52w": 20.0, "low_52w": 10.0},
                         "600002.SH": {"high_52w": 20.0, "low_52w": 10.0},
                         "600003.SH": {"high_52w": 10.0, "low_52w": 5.0}})
    r = run(preset="near_high")
    assert picked(r) == ["一年涨最多"]                       # 离最高价 2.5%；"第二"离 25%；"第三"排在第三，没有查
    assert state["quote_calls"][0] == ["600001.SH", "600002.SH"]
    assert r["items"][0]["values"]["pct_from_high_52w"] == -2.5
    assert r["counts"]["checked_quotes"] == 2 and r["counts"]["matched_first_stage"] == 3
    assert any("只查了按「近52周涨跌幅」从高到低排的前 2 只" in n for n in r["notes"])


# ------------------------------------------------------------ 剔除项和池 ----

def test_default_exclusions_and_turning_them_off(pool):
    pool([row("600001", "正常"), row("600002", "*ST某某"), row("600003", "某某退"), row("600004", "停牌", suspended=True),
          row("688001", "C新股"), row("920001", "北交所股"), row("300001", "N新股")])
    r = run(conditions=[{"field": "price", "op": ">", "value": 0}])
    assert picked(r) == ["正常"]
    assert r["counts"]["excluded"] == {"st": 2, "suspended": 1, "new": 2, "bj": 1}
    assert "剔除：ST / *ST 和退市整理、停牌、上市头几天的新股、北交所" in r["rules"]
    everything = run(conditions=[{"field": "price", "op": ">", "value": 0}], exclude=[])
    assert len(everything["items"]) == 7 and not any(x.startswith("剔除") for x in everything["rules"])
    assert len(run(conditions=[{"field": "price", "op": ">", "value": 0}], exclude=["st"])["items"]) == 5


def test_st_is_only_an_a_share_mark(pool):
    """R1：港股、美股的名字里带 ST 不是风险警示，不剔除。"""
    pool([row("00700", "STARRY ST GRP"), row("01234", "某某退"), row("600002", "*ST某某")])
    r = run("hk_main", conditions=[{"field": "price", "op": ">", "value": 0}], exclude=["st"])
    assert picked(r) == ["STARRY ST GRP", "某某退"] and r["counts"]["excluded"] == {}
    state = pool([], quotes={"STX.US": {"name": "ST Microelectronics", "market": "US", "kind": "stock", "price": 30.0},
                             "600002.SH": {"name": "*ST某某", "market": "CN", "kind": "stock", "price": 3.0}})
    mixed = screen.run(screen.ScreenRequest("watchlist", conditions=[{"field": "price", "op": ">", "value": 0}],
                                            exclude=["st"]), [{"symbol": "STX.US"}, {"symbol": "600002.SH"}])
    assert picked(mixed) == ["ST Microelectronics"] and mixed["counts"]["excluded"] == {"st": 1}
    assert state["quote_calls"]


def test_before_the_open_zero_volume_is_not_taken_as_suspended(pool):
    pool([row(f"60000{i}", f"股{i}", suspended=True) for i in range(1, 5)] + [row("600009", "股9")])
    r = run(conditions=[{"field": "price", "op": ">", "value": 0}])
    assert len(r["items"]) == 5 and any("没有按停牌剔除" in n for n in r["notes"])


def test_index_and_segment_pools(pool):
    rows = [row("600001", "成分A"), row("600002", "成分B"), row("600003", "非成分"),
            row("688001", "科创", board="科创板"), row("300001", "创业", board="创业板")]
    pool(rows, members=["600001.SH", "600002.SH", "600099.SH"])
    r = run("hs300", conditions=[{"field": "price", "op": ">", "value": 0}])
    assert sorted(picked(r)) == ["成分A", "成分B"] and r["universe"]["size"] == 3
    assert any("1 只在全部 A 股的快照里没有找到" in n for n in r["notes"])
    assert r["benchmarks"]["CN"]["symbol"] == "000300.SH" and r["as_of"] == "2026-12-03T15:00:01+08:00"
    assert picked(run("star", conditions=[{"field": "price", "op": ">", "value": 0}])) == ["科创"]
    assert picked(run("chinext", conditions=[{"field": "price", "op": ">", "value": 0}])) == ["创业"]


def test_rows_lost_while_paging_are_reported_against_the_right_list(pool):
    """翻页时漏掉的股票，提示要说清是哪一份名单里的。

    2026-12-04 盘中选沪深300，结果里写着"翻页期间排名有变动，股票池里有 1 只没有取到"，其实 300 只成分股都在：
    漏的是全部 A 股快照里的一只，不在这个池里。"""
    rows = [row("600001", "成分A"), row("600002", "成分B"), row("600003", "非成分"),
            row("688001", "科创", board="科创板"), row("300001", "创业", board="创业板")]
    anything = [{"field": "price", "op": ">", "value": 0}]

    def about_paging(universe):
        r = run(universe, conditions=anything)
        return [n for n in r["notes"] if "翻页期间" in n or "没有找到" in n], r["universe"]["size"]

    pool(rows, members=["600001.SH", "600002.SH"], missing=2)                  # 快照漏了 2 只
    assert about_paging("a_all") == (["翻页期间排名有变动，股票池里有 2 只没有取到"], 7)     # 整池就是快照：照实说
    assert about_paging("star") == (["翻页期间排名有变动，全部 A 股里有 2 只没有取到，其中可能有科创板的股票"], 1)
    assert about_paging("chinext")[0] == ["翻页期间排名有变动，全部 A 股里有 2 只没有取到，其中可能有创业板的股票"]
    assert about_paging("hs300") == ([], 2)                                   # 成分股一只不缺：和这个池无关，不提

    pool(rows, members=["600001.SH", "600002.SH", "600099.SH"], missing=2)     # 有一只成分股没在快照里：可能就是漏的
    assert about_paging("hs300") == (["成分股里有 1 只在全部 A 股的快照里没有找到，没有参加筛选",
                                      "翻页期间排名有变动，全部 A 股里有 2 只没有取到，缺的成分股可能就在其中"], 3)

    pool(rows, members=["600001.SH", "600002.SH"], members_missing=1)          # 快照是全的，成分股名单自己漏了 1 只
    assert about_paging("hs300") == (["翻页期间排名有变动，成分股名单里有 1 只没有取到"], 2)

    pool(rows, members=["600001.SH", "600002.SH"])                             # 都是全的：什么都不说
    assert [about_paging(u)[0] for u in ("a_all", "star", "chinext", "hs300")] == [[], [], [], []]


def test_hk_pool_has_no_n_day_changes(pool):
    pool([row("00700", "腾讯控股", pe_ttm=11, pb=2.2, market_cap=31000e8), row("00005", "汇丰", pe_ttm=9, pb=1.0, market_cap=20000e8)])
    r = run("hk_main", preset="value", params={"pb_max": 1.5})
    assert picked(r) == ["汇丰"] and "总市值 不低于 100 亿港元" in r["rules"] and r["items"][0]["currency"] == "HKD"
    with pytest.raises(screen.ScreenError, match="趋势动量.*可以用在"):
        run("hk_main", preset="momentum")
    with pytest.raises(screen.ScreenError, match="港股主板没有「近60日涨跌幅」"):
        run("hk_main", conditions=[{"field": "chg_60d_pct", "op": ">", "value": 0}])


def test_watchlist_pool_uses_quotes(pool):
    state = pool([], quotes={"600519.SH": {"name": "贵州茅台", "market": "CN", "kind": "stock", "price": 1485.0,
                                           "pe_ttm": 20.0, "pb": 7.0, "market_cap": 18000e8, "volume": 1e6,
                                           "volume_ratio": 1.2, "high_52w": 1600.0, "low_52w": 1300.0},
                             "00700.HK": {"name": "腾讯控股", "market": "HK", "kind": "stock", "price": 341.8,
                                          "pe_ttm": 11.3, "pb": 2.2, "market_cap": 31000e8, "volume": 1e7,
                                          "high_52w": 350.0, "low_52w": 250.0}})
    watch = [{"symbol": "000300.SH", "kind": "index"}, {"symbol": "600519.SH", "kind": "stock"},
             {"symbol": "00700.HK", "kind": "stock"}, {"symbol": "AAPL.US", "kind": "stock"}]
    r = screen.run(screen.ScreenRequest("watchlist", conditions=[{"field": "pct_from_high_52w", "op": ">=", "value": -5}]),
                   watch)
    assert picked(r) == ["腾讯控股"] and r["universe"]["size"] == 3
    assert any("1 个指数" in n for n in r["notes"]) and any("1 只没有取到行情：AAPL.US" in n for n in r["notes"])
    assert set(r["benchmarks"]) == {"CN", "HK"}
    vr = screen.run(screen.ScreenRequest("watchlist", conditions=[{"field": "volume_ratio", "op": ">", "value": 1}]), watch)
    assert picked(vr) == ["贵州茅台"] and any("1 只缺少「量比」" in n for n in vr["notes"])   # 港股行情里没有量比
    assert state["quote_calls"][0] == ["600519.SH", "00700.HK", "AAPL.US"]
    with pytest.raises(screen.ScreenError, match="没有可以参加选股的股票"):
        screen.run(screen.ScreenRequest("watchlist", preset="value"), [{"symbol": "000300.SH", "kind": "index"}])


# ------------------------------------------------------------ 自己搭条件 ----

@pytest.mark.parametrize("kw,msg", [
    ({"conditions": [{"field": "nope", "op": ">", "value": 1}]}, "字段 'nope' 不认识"),
    ({"conditions": [{"field": "pe_ttm", "op": "=>", "value": 1}]}, "比较符"),
    ({"conditions": [{"field": "pe_ttm", "op": "<", "value": "abc"}]}, "应为数字"),
    ({"conditions": [{"field": "pe_ttm", "op": "<", "value": float("nan")}]}, "不是有效数字"),
    ({"conditions": [{"field": "pe_ttm", "op": "<", "value": True}]}, "应为数字"),
    ({"conditions": [{"field": "pe_ttm", "op": "between", "value": [15, 0]}]}, "下限大于上限"),
    ({"conditions": [{"field": "pe_ttm", "op": "between", "value": 3}]}, r"\[下限, 上限\]"),
    ({"conditions": [{"field": "pe_ttm", "op": ">", "value": 0}] * 11}, "最多 10 个"),
    ({"conditions": []}, "至少要有一个条件"),
    ({"conditions": "pe<10"}, "条件列表"),
    ({"conditions": [{"field": "pe_ttm", "op": ">", "value": 0}], "sort": {"field": "x"}}, "排序字段"),
    ({"conditions": [{"field": "pe_ttm", "op": ">", "value": 0}], "sort": {"field": "pb", "direction": "up"}}, "排序方向"),
    ({"conditions": [{"field": "pe_ttm", "op": ">", "value": 0}], "params": {"pe_max": 3}}, "params 只用于"),
    ({"conditions": [{"field": "pe_ttm", "op": ">", "value": 0}], "limit": 0}, "limit"),
    ({"conditions": [{"field": "pe_ttm", "op": ">", "value": 0}], "limit": 1000}, "limit"),
    ({"conditions": [{"field": "pe_ttm", "op": ">", "value": 0}], "exclude": ["vip"]}, "exclude"),
    ({"conditions": [{"field": "pe_ttm", "op": ">", "value": 0}], "tech": "close + 1"}, "技术条件有误"),
    ({"conditions": [{"field": "pe_ttm", "op": ">", "value": 0}], "tech": "__import__('os')"}, "技术条件有误"),
    ({"preset": "value", "conditions": [{"field": "pe_ttm", "op": ">", "value": 0}]}, "只能给一个"),
    ({}, "只能给一个"),
    ({"preset": "nope"}, "没有名为 'nope' 的选股策略"),
    ({"preset": "value", "params": {"pe_max": 1000}}, "应在 1 ~ 100 之间"),
    ({"preset": "value", "params": {"zz": 1}}, "没有参数"),
    ({"preset": "value", "sort": {"field": "pb"}}, "排序是规则的一部分"),
])
def test_bad_requests_are_rejected_with_clear_messages(pool, kw, msg):
    pool([row("600001")])
    with pytest.raises(screen.ScreenError, match=msg):
        run(**kw)


def test_unknown_universe(pool):
    with pytest.raises(screen.ScreenError, match="没有名为 'mars' 的股票池"):
        run("mars", preset="value")


def test_custom_conditions_between_is_inclusive_and_sort_puts_missing_last(pool):
    pool([row("600001", "下限", pe_ttm=10, pb=1.0), row("600002", "上限", pe_ttm=20, pb=3.0),
          row("600003", "外面", pe_ttm=20.01, pb=2.0), row("600004", "缺排序值", pe_ttm=15, pb=None)])
    r = run(conditions=[{"field": "pe_ttm", "op": "between", "value": [10, 20]}], sort={"field": "pb", "direction": "asc"},
            limit=2)
    assert picked(r) == ["下限", "上限"] and r["counts"]["matched"] == 3 and r["counts"]["shown"] == 2
    assert r["rules"][-2:] == ["市盈率(TTM) 在 10 倍 ~ 20 倍 之间", "按「市净率」从低到高排，取前 2 只"]
    assert r["preset"] is None and r["title"] == "全部 A 股 · 自定义条件" and r["limitations"]


def test_tech_condition_checks_only_the_head_on_complete_bars(pool, monkeypatch):
    monkeypatch.setattr(screen, "TECH_LIMIT", 2)
    pool([row("600001", "甲", market_cap=300e8), row("600002", "乙", market_cap=200e8), row("600003", "丙", market_cap=100e8)])
    rising = make_frame(np.linspace(10, 20, 80))
    falling = make_frame(np.linspace(20, 10, 80))
    frames = {"600001.SH": rising, "600002.SH": falling, "600003.SH": rising}
    asked = []

    def get_history(sym, start=None, end=None, warmup_days=0):
        asked.append((sym.canonical, warmup_days))
        return History(sym, frames[sym.canonical], "total_return", "", [])
    monkeypatch.setattr(screen.ds, "get_history", get_history)
    monkeypatch.setattr(screen.ds, "complete_bars", lambda df, market, now=None: (df.iloc[:-1], True))
    r = run(conditions=[{"field": "price", "op": ">", "value": 0}], tech="close > ma(close, 20)")
    assert picked(r) == ["甲"] and [a for a, _ in asked] == ["600001.SH", "600002.SH"]
    assert asked[0][1] == 65                                    # 预热：最大周期 20 × 3 + 5
    assert r["counts"]["checked_tech"] == {"checked": 2, "passed": 1, "failed": 0}
    assert r["items"][0]["tech_as_of"] == rising["date"].iloc[-2].strftime("%Y-%m-%d")      # 盘中：用上一根
    assert any("只检查了排在前面的 2 只" in n for n in r["notes"]) and any("上一个交易日收盘" in n for n in r["notes"])
    assert "技术条件（按最近一根完整的日 K）：close > ma(close, 20)" in r["rules"]


@pytest.mark.parametrize("market, hhmm, dropped", [
    ("CN", "09:20", True), ("CN", "10:00", True), ("CN", "12:00", True), ("CN", "15:00", True),
    ("CN", "15:30", True),                 # 盘后固定价格交易（15:05~15:30）还在加成交量
    ("CN", "15:35", False), ("CN", "20:00", False),
    ("HK", "15:59", True), ("HK", "16:09", True),   # 收市竞价：16:08~16:10 之间随机收市
    ("HK", "16:19", True), ("HK", "16:20", False),
    ("US", "16:00", True), ("US", "16:19", True), ("US", "16:20", False), ("US", "23:00", False),
])
def test_complete_bars_waits_until_the_day_bar_is_final(market, hhmm, dropped):
    """R2：收盘以后再过一段才把今天这根算作完整（各市场的时刻见 markets.DAY_BAR_FINAL）。"""
    from datetime import datetime
    from stockagent.markets import MARKET_TZ, prices_moving
    df = make_frame([1, 2, 3], start="2026-12-01")              # 12-01、12-02、12-03（周二~周四）
    h, m = map(int, hhmm.split(":"))
    now = datetime(2026, 12, 3, h, m, tzinfo=MARKET_TZ[market])
    kept, was_dropped = service.complete_bars(df, market, now)
    assert was_dropped is dropped and len(kept) == (2 if dropped else 3)
    if (h, m) >= (16 if market != "CN" else 15, 0):            # 收盘以后、定下来以前，数据也算"还在变"
        assert prices_moving(market, now) is dropped


def test_complete_bars_keeps_yesterday_before_the_open_and_at_weekends():
    from datetime import datetime
    from stockagent.markets import CN_TZ
    df = make_frame([1, 2, 3], start="2026-12-01")
    assert service.complete_bars(df, "CN", datetime(2026, 12, 4, 9, 0, tzinfo=CN_TZ))[1] is False
    assert service.complete_bars(df, "CN", datetime(2026, 12, 5, 11, 0, tzinfo=CN_TZ))[1] is False   # 周六


def test_history_cache_is_short_while_prices_move_and_lasts_until_the_next_session(monkeypatch):
    """R2：收盘后还没定下来的日 K 只缓存 90 秒；开盘前、午休取到的缓存到开盘，不再一律 3 小时。"""
    monkeypatch.setattr(service, "prices_moving", lambda m: True)
    assert service._history_ttl("HK") == 90 and service._rank_ttl("HK") == 180
    monkeypatch.setattr(service, "prices_moving", lambda m: False)
    monkeypatch.setattr(service, "seconds_to_next_session", lambda m: 1200.0)
    assert service._history_ttl("CN") == 1200 and service._rank_ttl("CN") == 1200
    monkeypatch.setattr(service, "seconds_to_next_session", lambda m: None)
    assert service._history_ttl("CN") == 3 * 3600 and service._rank_ttl("CN") == 1800


@pytest.mark.parametrize("market, when, pending", [
    ("CN", (3, 9, 0), False), ("CN", (3, 9, 30), True), ("CN", (3, 12, 0), True), ("CN", (3, 15, 20), True),
    ("CN", (3, 15, 35), False), ("CN", (5, 11, 0), False),                     # 开盘前、定下来以后、周六
    ("HK", (3, 12, 30), True), ("HK", (3, 16, 19), True), ("HK", (3, 16, 20), False),
    ("US", (3, 9, 29), False), ("US", (3, 16, 10), True), ("US", (3, 16, 20), False),
])
def test_day_bar_pending_runs_from_the_open_until_the_bar_is_final(market, when, pending):
    """R8：选股结果"还会变"指今天的数还没定下来：开盘起到 DAY_BAR_FINAL 之前，含午休。"""
    from datetime import datetime
    from stockagent.markets import MARKET_TZ, day_bar_pending
    day, h, m = when
    assert day_bar_pending(market, datetime(2026, 12, day, h, m, tzinfo=MARKET_TZ[market])) is pending


def _freeze(monkeypatch, when):
    """把 markets 里的"现在"定在 when（带时区）。"""
    from datetime import datetime
    from stockagent import markets

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return when.astimezone(tz) if tz else when

    monkeypatch.setattr(markets, "datetime", Frozen)


LUNCH_AND_AFTER = ((12, 0, True), (15, 20, True), (15, 40, False), (9, 0, False))     # 北京时间 12-03（周四）


def test_board_taken_at_lunch_is_marked_as_still_changing(monkeypatch):
    """R8：午休时取的是上午的数，下午还会变，以前不提示。缓存时间仍按"此刻是不是正在变"算：午休缓存到下午开盘（最多半小时）。"""
    from datetime import datetime
    from stockagent.markets import CN_TZ
    get_json, _ = _fake_board(_cn_rows(10))
    monkeypatch.setattr(http, "get_json", get_json)
    for hh, mm, pending in LUNCH_AND_AFTER:
        _freeze(monkeypatch, datetime(2026, 12, 3, hh, mm, tzinfo=CN_TZ))
        service._cache.clear()
        assert service.get_board("CN", "aStock").intraday is pending, (hh, mm)
    _freeze(monkeypatch, datetime(2026, 12, 3, 12, 0, tzinfo=CN_TZ))
    assert service._rank_ttl("CN") == 1800 and not service.prices_moving("CN")


def test_watchlist_pool_taken_at_lunch_or_just_after_the_close_is_marked_as_still_changing(monkeypatch, pool):
    """R8：自选股池以前按"是不是交易时段"判断，午休、刚收盘到日 K 定下来之间都不提示；现在和排行榜那条路一样。"""
    from datetime import datetime
    from stockagent.markets import CN_TZ
    pool([], quotes={"600519.SH": {"name": "贵州茅台", "market": "CN", "kind": "stock", "price": 1485.0}})
    req = screen.ScreenRequest("watchlist", conditions=[{"field": "price", "op": ">", "value": 0}])
    for hh, mm, pending in LUNCH_AND_AFTER:
        _freeze(monkeypatch, datetime(2026, 12, 3, hh, mm, tzinfo=CN_TZ))
        r = screen.run(req, [{"symbol": "600519.SH", "kind": "stock"}])
        assert r["intraday"] is pending and any("还没定下来" in n for n in r["notes"]) is pending, (hh, mm)


# ------------------------------------------------------------ 说明文字 ----

def test_meta_describes_everything_without_advice_words():
    m = screen.meta()
    assert [u["id"] for u in m["universes"]] == ["hs300", "zz500", "zz1000", "sz50", "cyb_index", "kc50", "a_all",
                                                  "star", "chinext", "hk_main", "watchlist"]
    assert len(m["presets"]) == 8 and all(p["limitations"] and p["logic"] and p["params"] for p in m["presets"])
    assert {f["key"] for f in m["fields"]} >= {"pe_ttm", "pb", "chg_60d_pct", "main_net_ratio_pct", "pct_from_high_52w"}
    hk = next(u for u in m["universes"] if u["id"] == "hk_main")
    assert "momentum" not in hk["presets"] and "chg_60d_pct" not in hk["fields"] and "value" in hk["presets"]
    assert "策略是纪律，不是预测" in m["disclaimer"]
    text = json.dumps(m, ensure_ascii=False)
    for word in ("推荐", "建议买入", "目标价", "必涨", "稳赚"):
        assert word not in text
    reversal = next(p for p in m["presets"] if p["id"] == "reversal")
    assert "留出期" in "".join(reversal["limitations"]) and "不显著" in "".join(reversal["limitations"])
    for pid in ("momentum", "volume_surge"):
        lim = "".join(next(p for p in m["presets"] if p["id"] == pid)["limitations"])
        assert "这个项目自己的检验" in lim and "t −" in lim
    value = next(p for p in m["presets"] if p["id"] == "value")
    assert value["plans"]["CN"]["conditions"][0] == {"field": "pe_ttm", "op": ">", "value": 0}
    assert value["plans"]["HK"]["rules"][-1] == "按「市盈率(TTM)」从低到高排" and set(value["plans"]) == {"CN", "HK", "MIXED"}
    near = next(p for p in m["presets"] if p["id"] == "near_high")["plans"]
    assert any("近60日" in r for r in near["CN"]["rules"]) and not any("近60日" in r for r in near["HK"]["rules"])


# ------------------------------------------------------------ 选股记录 ----

def _record(items, benchmarks, fetched_at="2026-12-01T16:00:00+08:00"):
    return {"id": "r1", "title": "沪深300 · 低估值", "created_at": time.time() - 2 * 86400, "as_of": "2026-12-01T15:00:00+08:00",
            "fetched_at": fetched_at, "items": items, "benchmarks": benchmarks}


def _quotes(monkeypatch, table, actions=None, histories=None):
    """换掉跟踪要用的数据：现价；记录以后的除权除息（默认都没有）；复权日 K（只给有除权的那几只取）。"""
    calls = {"actions": [], "history": []}

    def get_quotes(symbols):
        return [dict(table[s], symbol=s) if s in table else {"symbol": s, "error": "没有查到该代码的行情"} for s in symbols]

    def get_corporate_actions(sym, since):
        calls["actions"].append((sym, since.isoformat()))
        got = (actions or {}).get(sym, [])
        if isinstance(got, Exception):
            raise got
        return got

    def get_history(sym, start=None, end=None, warmup_days=0):
        calls["history"].append((sym, start.isoformat()))
        got = (histories or {})[sym]
        if isinstance(got, Exception):
            raise got
        return got
    monkeypatch.setattr(screen.ds, "get_quotes", get_quotes)
    monkeypatch.setattr(screen.ds, "get_corporate_actions", get_corporate_actions)
    monkeypatch.setattr(screen.ds, "get_history", get_history)
    return calls


def test_track_compares_each_pick_with_the_benchmark(monkeypatch):
    later = "2026-12-03T15:00:00+08:00"
    rec = _record([{"symbol": "600001.SH", "name": "甲", "market": "CN", "currency": "CNY", "price": 10.0},
                   {"symbol": "600002.SH", "name": "乙", "market": "CN", "currency": "CNY", "price": 20.0},
                   {"symbol": "600003.SH", "name": "丙", "market": "CN", "currency": "CNY", "price": 5.0}],
                  {"CN": {"symbol": "000300.SH", "name": "沪深300", "price": 4000.0, "time": "2026-12-01T15:00:01+08:00"}})
    _quotes(monkeypatch, {"600001.SH": {"price": 11.0, "time": later}, "600002.SH": {"price": 19.0, "time": later},
                          "000300.SH": {"price": 4100.0, "time": later}})
    out = screen.track(rec)
    assert out["comparable"] is True and out["days"] == 2
    assert [r["change_pct"] for r in out["items"]] == [10.0, -5.0, None]
    assert [r["beat_benchmark"] for r in out["items"]] == [True, False, None]
    assert out["items"][2]["error"] and any("1 只取不到现在的价格" in n and "丙" in n for n in out["notes"])
    (cn,) = out["summary"]
    assert cn["benchmark"]["change_pct"] == 2.5 and cn["avg_change_pct"] == 2.5 and cn["median_change_pct"] == 2.5
    assert (cn["count"], cn["up"], cn["down"], cn["beat"], cn["excess_pct"]) == (2, 1, 1, 1, 0.0)
    text = " ".join(out["notes"])
    assert "复权口径" in text and "说明不了什么" in text and "等权" in text and "策略是纪律" in out["disclaimer"]
    assert [r["actions"] for r in out["items"]] == [[], [], None] and not any(r["adjusted"] for r in out["items"])


def test_track_adjusts_picks_with_corporate_actions(monkeypatch):
    """R3：记录以后有送转、拆股、分红的，按复权口径算；取不到复权数据的标出来、不算进平均。"""
    later = "2026-12-03T15:00:00+08:00"
    items = [{"symbol": f"60000{i}.SH", "name": n, "market": "CN", "currency": "CNY", "price": p}
             for i, (n, p) in enumerate([("平常", 10.0), ("转增", 40.0), ("没复权", 20.0), ("查不了", 8.0), ("超额", 9.0)], 1)]
    rec = _record(items, {"CN": {"symbol": "000300.SH", "name": "沪深300", "price": 4000.0, "time": "2026-12-01T15:00:01+08:00"}})

    def hist(code, factors, degraded=False):
        df = make_frame([1.0] * len(factors), start="2026-11-30", factor=factors)
        return History(parse_symbol(code), df, "total_return", "", [], degraded=degraded)
    split = [{"date": "2026-12-02", "text": "10派2.52元转8股"}]
    calls = _quotes(monkeypatch,
                    {"600001.SH": {"price": 10.5, "time": later}, "600002.SH": {"price": 23.0, "time": later},
                     "600003.SH": {"price": 11.0, "time": later}, "600004.SH": {"price": 8.8, "time": later},
                     "600005.SH": {"price": 9.9, "time": later}, "000300.SH": {"price": 4040.0, "time": later}},
                    actions={"600002.SH": split, "600003.SH": split, "600004.SH": DataError("超时"),
                             "600005.SH": split},
                    histories={"600002.SH": hist("600002", [0.55, 0.55, 1.0, 1.0]),       # 11-30、12-01 是除权前
                               "600003.SH": hist("600003", [0.55, 0.55, 1.0, 1.0], degraded=True)})
    monkeypatch.setattr(screen, "MAX_ADJUSTED", 2)
    out = screen.track(rec)
    rows = {r["name"]: r for r in out["items"]}
    assert rows["平常"]["change_pct"] == 5.0 and rows["平常"]["adjusted"] is False and rows["平常"]["actions"] == []
    # 40 元记录、10 转 8 以后 23 元：不复权是 -42.5%，复权口径是 23 ÷ (40 × 0.55) - 1 = +4.55%
    assert rows["转增"]["raw_change_pct"] == -42.5 and rows["转增"]["change_pct"] == 4.55 and rows["转增"]["adjusted"] is True
    assert rows["转增"]["actions"] == split and rows["转增"]["beat_benchmark"] is True
    assert rows["没复权"]["change_pct"] is None and rows["没复权"]["raw_change_pct"] == -45.0   # 复权数据没取到：不算
    assert rows["查不了"]["change_pct"] == 10.0 and rows["查不了"]["actions"] is None             # 没核对成：照旧
    assert rows["超额"]["change_pct"] is None and rows["超额"]["adjusted"] is False              # 超过一次能修正的只数
    assert [s for s, _ in calls["history"]] == ["600002.SH", "600003.SH"]                      # 只给有除权的取复权日 K
    assert {d for _, d in calls["actions"]} == {"2026-12-01"}                                 # 从记录那天以后找
    (cn,) = out["summary"]
    assert (cn["count"], cn["adjusted"], cn["left_out"]) == (3, 1, 2)
    assert cn["avg_change_pct"] == round((5.0 + 4.55 + 10.0) / 3, 2)
    text = " ".join(out["notes"])
    assert "1 只在记录以后有除权除息" in text and "转增" in text
    assert "2 只在记录以后有除权除息，但没取到复权数据" in text and "没复权" in text and "超额" in text
    assert "1 只没能核对" in text and "查不了" in text


def test_corporate_actions_come_from_the_raw_kline_marks(monkeypatch):
    """除权标注来自不复权的 K 线（不受复权接口限流）；回购不算，记录那天及以前的不算。"""
    from datetime import date
    seen = []

    def get_json(url, params=None, **kw):
        seen.append((url, params["param"]))
        return {"code": 0, "data": {"sh600519": {"day": [
            ["2025-06-25", "1", "1", "1", "1", "100", {"FHcontent": "10派1元", "cqr": "2025-06-25"}],
            ["2025-06-26", "1", "1", "1", "1", "100", {"FHcontent": "10派276.73元", "cqr": "2025-06-26"}],
            ["2025-06-27", "1", "1", "1", "1", "100", {"HGcontent": "回购15.30万股"}],
            ["2025-06-30", "1", "1", "1", "1", "100", {"hgcgContent": "每1股拆分成10股"}],
            ["2025-07-01", "1", "1", "1", "1", "100"]]}}}
    monkeypatch.setattr(http, "get_json", get_json)
    out = tencent.corporate_actions(parse_symbol("600519"), date(2025, 6, 25))
    assert out == [{"date": "2025-06-26", "text": "10派276.73元"}, {"date": "2025-06-30", "text": "每1股拆分成10股"}]
    assert len(seen) == 1 and "kline/kline" in seen[0][0] and "qfq" not in seen[0][1]


def test_track_on_the_same_day_has_nothing_to_compare(monkeypatch):
    rec = _record([{"symbol": "600001.SH", "name": "甲", "market": "CN", "currency": "CNY", "price": 10.0}],
                  {"CN": {"symbol": "000300.SH", "name": "沪深300", "price": 4000.0, "time": "2026-12-03T10:00:00+08:00"}},
                  fetched_at="2026-12-03T10:00:05+08:00")
    _quotes(monkeypatch, {"600001.SH": {"price": 10.5, "time": "2026-12-03T15:00:00+08:00"},
                          "000300.SH": {"price": 4050.0, "time": "2026-12-03T15:00:01+08:00"}})
    out = screen.track(rec)
    assert out["comparable"] is False and out["items"][0]["change_pct"] is None and out["items"][0]["price_now"] == 10.5
    assert out["summary"][0]["avg_change_pct"] is None and "还没有可比的数据" in out["notes"][0]


def test_track_handles_each_market_on_its_own(monkeypatch):
    rec = _record([{"symbol": "600001.SH", "name": "甲", "market": "CN", "currency": "CNY", "price": 10.0},
                   {"symbol": "00700.HK", "name": "腾讯控股", "market": "HK", "currency": "HKD", "price": 600.0}],
                  {"CN": {"symbol": "000300.SH", "name": "沪深300", "price": 4000.0, "time": "2026-12-01T15:00:01+08:00"},
                   "HK": {"symbol": "HSI.HK", "name": "恒生指数", "price": 25000.0, "time": "2026-12-03T16:08:00+08:00"}})
    _quotes(monkeypatch, {"600001.SH": {"price": 9.0, "time": "2026-12-03T15:00:00+08:00"},
                          "00700.HK": {"price": 630.0, "time": "2026-12-03T16:08:00+08:00"},
                          "000300.SH": {"price": 3900.0, "time": "2026-12-03T15:00:01+08:00"},
                          "HSI.HK": {"price": 25500.0, "time": "2026-12-03T16:08:00+08:00"}})
    out = screen.track(rec)
    cn, hk = out["summary"]
    assert cn["comparable"] and cn["avg_change_pct"] == -10.0 and cn["benchmark"]["change_pct"] == -2.5 and cn["beat"] == 0
    assert not hk["comparable"] and hk["avg_change_pct"] is None and hk["benchmark"]["change_pct"] is None
    assert out["comparable"] is True and any("有的市场" in n for n in out["notes"])


def test_records_have_their_own_table_and_limit(tmp_path, monkeypatch):
    import sqlite3

    from stockagent import store as store_mod
    path = tmp_path / "old.db"                     # 老版本的数据库：没有 screen_runs 这张表
    db = sqlite3.connect(path)
    db.executescript("CREATE TABLE watchlist (symbol TEXT PRIMARY KEY, name TEXT NOT NULL, market TEXT NOT NULL, "
                     "kind TEXT NOT NULL DEFAULT 'stock', added_at REAL NOT NULL, position INTEGER NOT NULL DEFAULT 0);"
                     "CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
                     "INSERT INTO watchlist VALUES ('600519.SH', '贵州茅台', 'CN', 'stock', 1, 0);"
                     "INSERT INTO kv VALUES ('watchlist_seeded', '1');")
    db.close()
    s = store_mod.Store(path)
    assert s.list_screen_runs() == [] and [w["symbol"] for w in s.watchlist()] == ["600519.SH"]
    monkeypatch.setattr(store_mod, "MAX_SCREEN_RUNS", 3)
    monkeypatch.setattr(store_mod, "MAX_ARTIFACTS", 1)
    ids = []
    for i in range(5):
        ids.append(s.save_screen_run({"title": f"第{i}次", "universe": {"id": "hs300"}, "preset": None,
                                      "counts": {"matched": i}, "items": [{"symbol": "600519.SH"}] * i}))
        time.sleep(0.002)
    for _ in range(3):
        s.save_artifact("backtest", "回测", {"x": 1})            # 回测结果挤不掉选股记录
    listed = s.list_screen_runs()
    assert [r["id"] for r in listed] == ids[:1:-1] and listed[0]["title"] == "第4次" and listed[0]["shown"] == 4
    got = s.get_screen_run(ids[-1])
    assert got["id"] == ids[-1] and got["title"] == "第4次" and isinstance(got["created_at"], float)
    assert s.delete_screen_run(ids[-1]) and not s.delete_screen_run(ids[-1]) and s.get_screen_run(ids[-1]) is None
    s.close()


def test_same_request_on_the_same_data_day_keeps_one_record(tmp_path):
    """R5：同一个数据日期、同样的请求只留一条记录（更新那一条）；第一版的表没有 key，打开时自动加上。"""
    import sqlite3

    from stockagent import store as store_mod
    path = tmp_path / "first-version.db"
    db = sqlite3.connect(path)
    db.executescript("CREATE TABLE screen_runs (id TEXT PRIMARY KEY, created_at REAL NOT NULL, title TEXT NOT NULL, "
                     "universe TEXT NOT NULL, preset TEXT, matched INTEGER NOT NULL, shown INTEGER NOT NULL, "
                     "payload TEXT NOT NULL);"
                     "INSERT INTO screen_runs VALUES ('old1', 1, '老记录', 'hs300', 'value', 1, 1, '{\"items\": []}');")
    db.close()
    s = store_mod.Store(path)
    assert [r["id"] for r in s.list_screen_runs()] == ["old1"]
    base = {"title": "沪深300 · 低估值", "universe": {"id": "hs300", "size": 300},
            "preset": {"id": "value", "title": "低估值", "params": {"pe_max": 15.0}},
            "conditions": [{"field": "pe_ttm", "op": "<=", "value": 15.0}], "sort": {"field": "pe_ttm", "direction": "asc"},
            "tech": None, "exclude": ["st"], "limit": 30, "as_of": "2026-12-03T15:00:01+08:00",
            "fetched_at": "2026-12-03T16:00:00+08:00", "counts": {"matched": 1}, "items": [{"symbol": "600001.SH"}]}

    def save(result):
        time.sleep(0.002)
        return s.save_screen_run(result, screen.record_key(result))
    first = save(base)
    later = {**base, "fetched_at": "2026-12-03T20:00:00+08:00", "counts": {"matched": 2},
             "items": [{"symbol": "600001.SH"}, {"symbol": "600002.SH"}]}
    assert save(later) == first                                         # 同一天再跑：更新那一条
    got = s.get_screen_run(first)
    assert got["counts"]["matched"] == 2 and got["fetched_at"] == "2026-12-03T20:00:00+08:00"
    assert [r["id"] for r in s.list_screen_runs()] == [first, "old1"] and s.list_screen_runs()[0]["shown"] == 2
    other_params = {**base, "preset": {**base["preset"], "params": {"pe_max": 10.0}}}
    next_day = {**base, "as_of": "2026-12-04T15:00:01+08:00"}
    other_limit = {**base, "limit": 50}
    ids = {save(other_params), save(next_day), save(other_limit)}
    assert len(ids) == 3 and first not in ids and len(s.list_screen_runs()) == 5
    assert s.save_screen_run(base) != s.save_screen_run(base)          # 不给 key 的照旧每次一条
    s.close()
