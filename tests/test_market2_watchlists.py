"""多个自选表：默认自选就是原来的自选股（加、删走原来的表，分组只叠在上面），别的表存在 market.db；每表最多 200 只。"""

from __future__ import annotations

import pytest

from stockagent.markets import SymbolError, parse_symbol
from stockagent.server.market.db import MAX_ITEMS, MAX_LISTS, MarketDB
from stockagent.server.market.watchlists import NotFound, WatchlistError, Watchlists
from stockagent.store import Store


def fake_lookup(texts):
    out = []
    for t in texts:
        try:
            sym = parse_symbol(t)
        except SymbolError:
            out.append({"input": t, "error": f"没有找到「{t}」"})
            continue
        out.append({"input": t, "symbol": sym.canonical, "name": f"名字{sym.code}", "market": sym.market, "kind": sym.kind})
    return out


@pytest.fixture
def wl(tmp_path):
    store = Store(tmp_path / "app.db")
    db = MarketDB(tmp_path / "market.db")
    yield Watchlists(db, store, fake_lookup)
    db.close()
    store.close()


def test_default_list_is_the_original_watchlist(wl):
    before = [w["symbol"] for w in wl.store.watchlist()]
    assert before                                                                       # 新库会先放几只示例
    lists = wl.lists()
    assert lists[0] == {"id": 0, "name": "默认自选", "default": True, "count": len(before), "max": MAX_ITEMS}
    got = wl.add(0, ["600036.SH", before[0], "乱写的"])
    assert got["added"] == ["600036.SH"]
    assert [s["reason"] for s in got["skipped"]] == ["已经在这个自选表里", "没有找到「乱写的」"]
    assert [w["symbol"] for w in wl.store.watchlist()] == before + ["600036.SH"]     # 原来的表里也有了
    wl.add_group(0, "银行")
    gid = wl.view(0)["groups"][0]["id"]
    wl.set_layout(0, [{"id": gid, "symbols": ["600036.SH"]}], [])
    view = wl.view(0)
    assert [i["symbol"] for i in view["groups"][0]["items"]] == ["600036.SH"]
    assert [w["symbol"] for w in wl.store.watchlist()] == before + ["600036.SH"]     # 分组不改原来的顺序
    wl.remove(0, "600036.SH")
    assert "600036.SH" not in [w["symbol"] for w in wl.store.watchlist()]
    assert wl.view(0)["groups"][0]["items"] == []
    with pytest.raises(WatchlistError):
        wl.delete(0)
    with pytest.raises(WatchlistError):
        wl.rename(0, "改个名")


def test_extra_lists_groups_and_layout(wl):
    a = wl.create("科技")
    with pytest.raises(WatchlistError):
        wl.create("科技")
    with pytest.raises(WatchlistError):
        wl.create("默认自选")
    with pytest.raises(WatchlistError):
        wl.create("  ")
    wl.add(a["id"], ["AAPL.US", "MSFT.US", "00700.HK", "688981.SH"])
    v = wl.add_group(a["id"], "美股")
    g_us = v["groups"][0]["id"]
    g_hk = wl.add_group(a["id"], "港股")["groups"][1]["id"]
    v = wl.set_layout(a["id"], [{"id": g_hk, "symbols": ["00700.HK"]}, {"id": g_us, "symbols": ["MSFT.US", "AAPL.US"]}],
                      ["688981.SH"])
    assert [g["name"] for g in v["groups"]] == ["港股", "美股"]                          # 分组按给的先后排
    assert [i["symbol"] for i in v["groups"][1]["items"]] == ["MSFT.US", "AAPL.US"]
    assert [i["symbol"] for i in v["ungrouped"]] == ["688981.SH"]
    with pytest.raises(WatchlistError):
        wl.set_layout(a["id"], [{"id": g_us, "symbols": ["AAPL.US", "AAPL.US"]}], [])
    with pytest.raises(WatchlistError):
        wl.set_layout(a["id"], [{"id": g_us, "symbols": ["TSLA.US"]}], [])
    with pytest.raises(WatchlistError):
        wl.set_layout(a["id"], [{"id": 99999, "symbols": []}], [])
    v = wl.update_group(a["id"], g_us, name="美国", collapsed=True)
    assert v["groups"][1]["name"] == "美国" and v["groups"][1]["collapsed"] is True
    v = wl.delete_group(a["id"], g_us)
    assert [i["symbol"] for i in v["ungrouped"]] == ["MSFT.US", "AAPL.US", "688981.SH"]     # 留在表里、顺序不变
    b = wl.create("别的")
    with pytest.raises(NotFound):
        wl.add(b["id"], ["600519.SH"], group_id=g_hk)                                    # 别的表的分组
    assert wl.rename(a["id"], "科技股")["name"] == "科技股"
    wl.delete(a["id"])
    with pytest.raises(NotFound):
        wl.view(a["id"])
    assert wl.db.one("SELECT COUNT(*) AS n FROM items WHERE list_id=?", (a["id"],))["n"] == 0


def test_limits(wl):
    a = wl.create("满的")
    codes = [f"{600000 + i:06d}.SH" for i in range(MAX_ITEMS)]
    got = wl.add(a["id"], codes)
    assert len(got["added"]) == MAX_ITEMS
    more = wl.add(a["id"], ["000001.SZ"])
    assert more["added"] == [] and "最多 200 只" in more["skipped"][0]["reason"]
    with pytest.raises(WatchlistError):
        wl.add(a["id"], [f"{1000 + i:06d}.SZ" for i in range(MAX_ITEMS + 1)])
    for i in range(MAX_LISTS - 2):
        wl.create(f"表{i}")
    with pytest.raises(WatchlistError, match="最多"):
        wl.create("再来一个")
