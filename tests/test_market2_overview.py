"""市场总览：看板、涨跌分布（含涨停跌停的算法）、榜单、热力图。数据都是替身（录下来的样本或手造的快照）。"""

from __future__ import annotations

import time

import pytest

from stockagent.data import service as ds
from stockagent.data.http import DataError
from stockagent.data.service import Board
from stockagent.server.market import overview as ov

from .test_market2_fakes import fake_net, no_recommending, sample  # noqa: F401


def _quote(symbol, price, change_pct, **kw):
    return {"symbol": symbol, "name": kw.pop("name", symbol), "market": symbol.rsplit(".", 1)[1] if symbol.endswith((".HK", ".US")) else "CN",
            "price": price, "change_pct": change_pct, "change": price - price / (1 + change_pct / 100), "time": "2026-12-08 15:00:00", **kw}


def test_cn_board_lists_indexes(monkeypatch, fake_net):
    monkeypatch.setattr(ds, "get_quotes", lambda syms: [_quote(s, 3000, 0.5) if s != "899050.BJ" else
                                                        {"symbol": s, "error": "没有查到该代码的行情"} for s in syms])
    b = ov.board("cn")
    assert b["name"] == "A 股" and len(b["indexes"]) == len(ov.BOARDS["cn"]["indexes"]) - 1
    assert "899050.BJ" in b["notes"][0] and b["status"]["market"] == "CN"
    with pytest.raises(ov.OverviewError):
        ov.board("mars")


def test_global_board_keeps_other_sources_when_one_fails(monkeypatch, fake_net):
    monkeypatch.setattr(ds, "get_quotes", lambda syms: [_quote(s, 100, 1.0) for s in syms])
    fake_net.add("hq.sinajs.cn", sample("sina_global.txt"))
    fake_net.add("data-api.binance.vision", {"code": -1003, "msg": "Too many requests"}, 429)
    g = ov.board("global")
    names = [grp["name"] for grp in g["groups"]]
    assert names == ["亚太", "美洲", "欧洲", "汇率", "商品", "加密货币"]
    items = {i["code"]: i for grp in g["groups"] for i in grp["items"]}
    assert items["b_NKY"]["price"] == 60012.11 and items["hf_GC"]["name"] == "纽约黄金"
    assert items["BTCUSDT"]["error"] and [e["source"] for e in g["errors"]] == ["币安"]
    assert "2 项没有取到" in g["notes"][0]
    for n in g["notes"]:
        no_recommending(n)


def _board(rows, total=None, missing=0, intraday=False):
    return Board("CN", "aStock", rows, total or len(rows), time.time(), intraday, missing)


def test_breadth_counts_limits_and_buckets(monkeypatch, fake_net):
    rows = [
        {"symbol": "600000.SH", "name": "浦发银行", "kind": "stock", "price": 11.0, "change": 1.0, "change_pct": 10.0},     # 涨停 10%
        {"symbol": "300750.SZ", "name": "宁德时代", "kind": "stock", "price": 120.0, "change": 20.0, "change_pct": 20.0},   # 创业板涨停 20%
        {"symbol": "600001.SH", "name": "某股", "kind": "stock", "price": 10.95, "change": 0.95, "change_pct": 9.5},       # 没到涨停价
        {"symbol": "000002.SZ", "name": "万科A", "kind": "stock", "price": 9.0, "change": -1.0, "change_pct": -10.0},      # 跌停
        {"symbol": "301000.SZ", "name": "N新股", "kind": "stock", "price": 50.0, "change": 30.0, "change_pct": 150.0},     # 新股不算涨停
        {"symbol": "600002.SH", "name": "平盘", "kind": "stock", "price": 5.0, "change": 0.0, "change_pct": 0.0},
        {"symbol": "600003.SH", "name": "小涨", "kind": "stock", "price": 5.02, "change": 0.02, "change_pct": 0.4},
        {"symbol": "600004.SH", "name": "停牌", "kind": "stock", "price": 5.0, "change": 0.0, "change_pct": 0.0, "suspended": True},
        {"symbol": "830001.BJ", "name": "北交所", "kind": "stock", "price": 13.0, "change": 3.0, "change_pct": 30.0},       # 北交所 30%
    ]
    monkeypatch.setattr(ds, "get_board", lambda market, board, min_total=1: _board(rows, total=10, missing=1))
    b = ov.breadth("CN")
    assert (b["up"], b["down"], b["flat"], b["suspended"]) == (6, 1, 1, 1)
    assert (b["limit_up"], b["limit_down"]) == (3, 1)
    buckets = {x["label"]: x["count"] for x in b["buckets"]}
    assert buckets["≥ 7%"] == 5 and buckets["0~1%"] == 1 and buckets["平"] == 1 and buckets["< -7%"] == 1
    assert sum(x["count"] for x in b["buckets"]) == b["traded"]
    assert b["missing"] == 1 and any("1 只没有取到" in n for n in b["notes"])
    with pytest.raises(ov.OverviewError):
        ov.breadth("EU")


def test_us_breadth_refuses_too_many_missing(monkeypatch, fake_net):
    symbols = ov.us_pool_symbols()
    assert len(symbols) == 503 and "AAPL.US" in symbols
    monkeypatch.setattr(ds, "get_quotes", lambda syms: [_quote(s, 10, 1.0) if i % 10 else {"symbol": s, "error": "x"}
                                                        for i, s in enumerate(syms)])
    with pytest.raises(DataError, match="没有用不完整的数据"):
        ov.breadth("US")
    ov.clear_cache()
    monkeypatch.setattr(ds, "get_quotes", lambda syms: [_quote(s, 10, (i % 7) - 3.0, amount=1e6 * i)
                                                        for i, s in enumerate(syms)])
    b = ov.breadth("US")
    assert b["universe"] == "标普500 成分股" and b["traded"] == 503 and b["limit_up"] is None
    movers = ov.movers("US", "active", 5)
    assert [m["symbol"] for m in movers["items"]] == symbols[::-1][:5]


def test_us_heatmap_groups_by_gics_sector(monkeypatch, fake_net):
    import json

    from stockagent.server.market import us_gics
    pool = json.loads(ov.US_POOL_FILE.read_text(encoding="utf-8"))["sp500"]["代码"]
    assert sorted(us_gics.SECTOR) == sorted(pool)                       # 和成分股名单逐个对得上（同一个修订号）
    assert set(us_gics.SECTOR.values()) == set(us_gics.NAMES) and len(us_gics.NAMES) == 11
    monkeypatch.setattr(ds, "get_quotes", lambda syms: [_quote(s, 10, (i % 7) - 3.0, market_cap=1e9 * (i + 1), amount=1e6)
                                                        for i, s in enumerate(syms)])
    hm = ov.heatmap("US", size_by="market_cap")
    groups = {i["symbol"]: i["group"] for i in hm["items"]}
    assert len(groups) == 503 and set(groups.values()) == set(us_gics.NAMES.values())     # 没有落进「其他」的
    assert groups["AAPL.US"] == "信息技术" and groups["JPM.US"] == "金融" and groups["BRK.B.US"] == "金融"
    assert groups["XOM.US"] == "能源" and groups["NEE.US"] == "公用事业"
    assert hm["kind"] == "sp500" and any("GICS" in n for n in hm["notes"])
    no_recommending(str(hm))


def test_cn_and_hk_movers_from_rank_samples(fake_net):
    fake_net.add(lambda u, p: "getBoardRankList" in u and p.get("direct") == "up", sample("tencent_rank_cn_losers.json"))
    fake_net.add(lambda u, p: "getBoardRankList" in u and p.get("direct") == "down", sample("tencent_rank_cn_gainers.json"))
    fake_net.add("hk/getList", sample("tencent_rank_hk_gainers.json"))
    g = ov.movers("CN", "gainers", 8)
    assert g["title"] == "涨幅榜" and len(g["items"]) == 8 and g["items"][0]["change_pct"] >= g["items"][-1]["change_pct"]
    assert g["items"][0]["amount"] > 0                                  # 万元换成了元
    lo = ov.movers("CN", "losers", 8)
    assert lo["items"][0]["change_pct"] <= lo["items"][-1]["change_pct"]
    hk = ov.movers("HK", "gainers", 8)
    assert hk["universe"] == "港股主板" and all(i["symbol"].endswith(".HK") for i in hk["items"])
    ov.movers("CN", "gainers", 8)
    assert fake_net.hits("getBoardRankList") == 2                         # 第二次用的缓存
    with pytest.raises(ov.OverviewError):
        ov.movers("CN", "sideways")


def test_heatmap_sectors_and_members(fake_net):
    fake_net.add("rank/pt/getRank", sample("tencent_sectors_hy.json"))
    hm = ov.heatmap("CN", "hy", "market_cap")
    assert hm["title"] == "申万一级行业" and len(hm["items"]) == 31 and hm["drill"]
    assert all(a["size"] >= b["size"] for a, b in zip(hm["items"], hm["items"][1:]))
    by_amount = ov.heatmap("CN", "hy", "amount")
    assert by_amount["items"][0]["size"] == max(i["amount"] for i in hm["items"])
    assert fake_net.hits("getRank") == 1
    members = sample("tencent_sector_members.json")
    members["data"]["total"] = len(members["data"]["rank_list"])          # 样本只留了 15 只，总数也照着改
    fake_net.add("getBoardRankList", members)
    m = ov.sector_members("pt01801740")
    assert m["total"] == 15 and len(m["items"]) == 15 and m["distribution"]["traded"] + m["distribution"]["suspended"] == 15
    with pytest.raises(ov.OverviewError):
        ov.heatmap("HK")
    with pytest.raises(ov.OverviewError):
        ov.sector_members("abc")


def test_heatmap_refuses_partial_sector_list(fake_net):
    data = sample("tencent_sectors_hy.json")
    data["data"]["total"] = 40                                            # 说有 40 个，第二页却是空的
    fake_net.add(lambda u, p: "getRank" in u and int(p["offset"]) == 0, data)
    fake_net.add(lambda u, p: "getRank" in u and int(p["offset"]) > 0, {"code": 0, "data": {"rank_list": [], "total": 40}})
    with pytest.raises(DataError, match="没有取全"):
        ov.heatmap("CN", "hy")
