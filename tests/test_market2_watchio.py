"""自选表的导入（先预览、确认后再加）和导出 CSV（stockagent/server/market/watch_io.py）。认股票用替身，不联网。"""

from __future__ import annotations

import csv
import io

import pytest

from stockagent.markets import SymbolError, parse_symbol
from stockagent.server.market import api as market_api
from stockagent.server.market import watch_io
from stockagent.server.market.db import MAX_GROUPS, MAX_ITEMS, MarketDB
from stockagent.server.market.watchlists import NotFound, WatchlistError, Watchlists
from stockagent.store import Store

from .test_market2_api import CSRF, client  # noqa: F401
from .test_market2_fakes import fake_net  # noqa: F401

NAMES = {"贵州茅台": ("600519.SH", "贵州茅台"), "茅台": ("600519.SH", "贵州茅台"), "腾讯控股": ("00700.HK", "腾讯控股"),
         "五粮液": ("000858.SZ", "五粮液")}
CANDIDATES = {"茅台": [{"symbol": "600519.SH", "name": "贵州茅台", "market": "CN", "kind": "stock"},
                       {"symbol": "000799.SZ", "name": "酒鬼酒", "market": "CN", "kind": "stock"}]}


def fake_lookup(texts, detail=False):
    """代码照 parse_symbol 认；中文名照上面的表认（像真的 lookup 一样，按名称认的带上候选）。"""
    out = []
    for t in texts:
        if t in NAMES:
            sym, name = NAMES[t]
            p = parse_symbol(sym)
            e = {"input": t, "symbol": sym, "name": name, "market": p.market, "kind": p.kind}
            if detail:
                e.update(match="name", exact=name == t,
                         options=[c for c in CANDIDATES.get(t, []) if c["symbol"] != sym])
            out.append(e)
            continue
        try:
            p = parse_symbol(t)
        except SymbolError:
            out.append({"input": t, "error": f"没有找到「{t}」"})
            continue
        e = {"input": t, "symbol": p.canonical, "name": f"名字{p.code}", "market": p.market, "kind": p.kind}
        if detail:
            e["match"] = "code"
        out.append(e)
    return out


def detail(texts):
    return fake_lookup(texts, detail=True)


@pytest.fixture
def wl(tmp_path):
    store = Store(tmp_path / "app.db")
    db = MarketDB(tmp_path / "market.db")
    yield Watchlists(db, store, fake_lookup)
    db.close()
    store.close()


# ------------------------------------------------------------------ 解析 ----

def test_pasted_text_splits_on_any_separator_and_drops_repeats():
    got = watch_io.parse("600519 000858，腾讯控股、AAPL.US;  00700\n茅台|0700.HK\taapl.us 600519")
    assert got["format"] == "text"
    assert [e["input"] for e in got["entries"]] == ["600519", "000858", "腾讯控股", "AAPL.US", "00700", "茅台", "0700.HK"]
    assert got["repeats"] == 2 and got["skipped"] == []


def test_prices_percentages_and_long_junk_are_not_looked_up():
    got = watch_io.parse("600519 1800.00 +1.2% -3 12% .5 " + "x" * 50)
    assert [e["input"] for e in got["entries"]] == ["600519"]
    reasons = {s["input"]: s["reason"] for s in got["skipped"]}
    assert set(reasons) == {"1800.00", "+1.2%", "-3", "12%", ".5", "x" * 40 + "…"}
    assert reasons["1800.00"] == "看着像价格或涨跌幅，没有去查" and "太长" in reasons["x" * 40 + "…"]


def test_csv_with_a_header_uses_the_code_name_and_group_columns():
    text = "﻿代码,名称,最新价,分组\n600519.SH,贵州茅台,1500.00,白酒\n,腾讯控股,380.2,港股\n\n000858.SZ,五粮液,,白酒\n"
    got = watch_io.parse(text)
    assert got["format"] == "csv"
    assert got["entries"] == [{"input": "600519.SH", "group": "白酒", "name": "贵州茅台"},
                              {"input": "腾讯控股", "group": "港股", "name": ""},
                              {"input": "000858.SZ", "group": "白酒", "name": "五粮液"}]


def test_other_csv_shapes():
    tab = watch_io.parse("Symbol\tName\nAAPL.US\tApple Inc\nMSFT.US\tMicrosoft Corp\n")
    assert [(e["input"], e["name"]) for e in tab["entries"]] == [("AAPL.US", "Apple Inc"), ("MSFT.US", "Microsoft Corp")]
    names_only = watch_io.parse("股票名称;备注\n贵州茅台;长期\n五粮液;\n")
    assert [e["input"] for e in names_only["entries"]] == ["贵州茅台", "五粮液"]
    one_column = watch_io.parse("代码\n600519\n000858\n")
    assert one_column["format"] == "csv" and [e["input"] for e in one_column["entries"]] == ["600519", "000858"]
    no_header = watch_io.parse("600519,贵州茅台\n000858,五粮液")       # 没有表头：每格都当一项，认出来同一只的预览里合并
    assert [e["input"] for e in no_header["entries"]] == ["600519", "贵州茅台", "000858", "五粮液"]
    escaped = watch_io.parse("代码,分组\n'=600519.SH,'-短线\n")
    assert escaped["entries"] == [{"input": "=600519.SH", "group": "-短线", "name": ""}]


def test_at_most_200_entries_and_sane_sizes():
    many = " ".join(f"{600000 + i}" for i in range(MAX_ITEMS + 5))
    got = watch_io.parse(many)
    assert len(got["entries"]) == MAX_ITEMS and len(got["skipped"]) == 5
    assert all("一次最多导入 200 项" in s["reason"] for s in got["skipped"])
    with pytest.raises(WatchlistError, match="没有要导入的内容"):
        watch_io.parse(" \n\t ")
    with pytest.raises(WatchlistError, match="太长"):
        watch_io.parse("6" * (watch_io.MAX_TEXT + 1))
    assert watch_io.parse("代码,名称\n")["entries"] == []


# ------------------------------------------------------------------ 预览 ----

def test_preview_lists_what_was_recognised_and_changes_nothing(wl):
    wl.store.watchlist_remove("600519.SH")                         # 新库里放的示例可能有它
    before = wl.lists()
    wl.add_group(0, "白酒")
    have = wl.store.watchlist()[0]["symbol"]
    text = f"600519 贵州茅台 茅台 {have} 乱写的 600519.SH 1.5% 00700"
    got = watch_io.preview(wl, 0, text, detail)
    assert [r["symbol"] for r in got["recognized"]] == ["600519.SH", have, "00700.HK"]
    moutai = got["recognized"][0]
    assert moutai["match"] == "code" and moutai["exact"] is True and moutai["also"] == ["贵州茅台", "茅台", "600519.SH"]
    assert got["recognized"][1]["in_list"] is True and moutai["in_list"] is False
    assert {u["input"]: u["reason"] for u in got["unrecognized"]} == {"1.5%": "看着像价格或涨跌幅，没有去查",
                                                                     "乱写的": "没有找到「乱写的」"}
    assert got["room"] == MAX_ITEMS - len(wl.store.watchlist()) and got["new_groups"] == []
    assert [x["count"] for x in wl.lists()] == [x["count"] for x in before]           # 什么都没加


def test_preview_flags_name_matches_with_their_alternatives(wl):
    got = watch_io.preview(wl, 0, "茅台\n腾讯控股", detail)
    by_input = {r["input"]: r for r in got["recognized"]}
    fuzzy = by_input["茅台"]
    assert fuzzy["match"] == "name" and fuzzy["exact"] is False and fuzzy["name"] == "贵州茅台"
    assert [o["symbol"] for o in fuzzy["options"]] == ["000799.SZ"]
    assert by_input["腾讯控股"]["match"] == "name" and by_input["腾讯控股"]["exact"] is True


def test_preview_reports_groups_that_would_be_created(wl):
    made = wl.create("港股通")
    wl.add_group(made["id"], "互联网")
    got = watch_io.preview(wl, made["id"], "代码,名称,分组\n00700,腾讯控股,互联网\n03690,美团,本地生活\n09988,,本地生活\n", detail)
    assert [r["group"] for r in got["recognized"]] == ["互联网", "本地生活", "本地生活"]
    assert got["new_groups"] == ["本地生活"] and got["recognized"][0]["file_name"] == "腾讯控股"
    with pytest.raises(NotFound):
        watch_io.preview(wl, 999, "600519", detail)
    # 已经在表里的那几只不会再加，它们写的分组也不会新建
    watch_io.import_items(wl, made["id"], [{"symbol": "01810.HK"}])
    again = watch_io.preview(wl, made["id"], "代码,分组\n01810.HK,手机\n", detail)
    assert again["recognized"][0]["in_list"] is True and again["new_groups"] == []


def test_the_plain_lookup_still_works_for_the_preview(wl):
    """lookup 不带 match / options 时（老的替身、别的调用方）：都当按代码认的。"""
    got = watch_io.preview(wl, 0, "600519", fake_lookup)
    assert got["recognized"][0]["match"] == "code" and got["recognized"][0]["options"] == []


# ------------------------------------------------------------------ 导入 ----

def test_import_creates_missing_groups_and_reuses_existing_ones(wl):
    made = wl.create("导入的")
    lid = made["id"]
    wl.add_group(lid, "白酒")
    res = watch_io.import_items(wl, lid, [{"symbol": "600519.SH", "group": "白酒"}, {"symbol": "00700.HK", "group": "港股"},
                                          {"symbol": "000858.SZ", "group": "白酒"}, {"symbol": "AAPL.US", "group": None}])
    assert res["added"] == ["600519.SH", "000858.SZ", "00700.HK", "AAPL.US"] and res["groups_created"] == ["港股"]
    view = res["view"]
    assert [(g["name"], [i["symbol"] for i in g["items"]]) for g in view["groups"]] == [
        ("白酒", ["600519.SH", "000858.SZ"]), ("港股", ["00700.HK"])]
    assert [i["symbol"] for i in view["ungrouped"]] == ["AAPL.US"]
    again = watch_io.import_items(wl, lid, [{"symbol": "600519.SH"}, {"symbol": "MSFT.US"}],
                                  group_id=view["groups"][1]["id"])
    assert again["added"] == ["MSFT.US"] and [s["reason"] for s in again["skipped"]] == ["已经在这个自选表里"]
    assert [i["symbol"] for i in again["view"]["groups"][1]["items"]] == ["00700.HK", "MSFT.US"]


def test_import_into_the_default_list_writes_the_original_watchlist(wl):
    wl.store.watchlist_remove("600519.SH")
    before = [w["symbol"] for w in wl.store.watchlist()]
    res = watch_io.import_items(wl, 0, [{"symbol": "600519.SH", "group": "白酒"}])
    assert res["added"] == ["600519.SH"]
    assert [w["symbol"] for w in wl.store.watchlist()] == before + ["600519.SH"]
    assert wl.view(0)["groups"][0]["name"] == "白酒"


def test_import_when_the_group_limit_is_reached(wl):
    lid = wl.create("满了")["id"]
    for i in range(MAX_GROUPS):
        wl.add_group(lid, f"组{i}")
    res = watch_io.import_items(wl, lid, [{"symbol": "600519.SH", "group": "新的组"}])
    assert res["added"] == ["600519.SH"] and res["groups_created"] == []
    assert "「新的组」没建成" in res["notes"][0] and "未分组" in res["notes"][0]
    assert [i["symbol"] for i in res["view"]["ungrouped"]] == ["600519.SH"]


def test_bad_imports_are_refused(wl):
    with pytest.raises(WatchlistError, match="没有要导入"):
        watch_io.import_items(wl, 0, [{"symbol": "  "}])
    with pytest.raises(WatchlistError, match="一次最多导入"):
        watch_io.import_items(wl, 0, [{"symbol": f"{600000 + i}"} for i in range(MAX_ITEMS + 1)])
    with pytest.raises(NotFound):
        watch_io.import_items(wl, 999, [{"symbol": "600519"}])
    with pytest.raises(NotFound):
        watch_io.import_items(wl, 0, [{"symbol": "600519"}], group_id=12345)


# ------------------------------------------------------------------ 导出 ----

def read_csv(data: bytes) -> list[list[str]]:
    assert data.startswith("﻿".encode("utf-8"))                                  # Excel 打开不乱码
    return list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))


def test_export_follows_the_list_order_with_readable_columns(wl):
    lid = wl.create("我的/表 1")["id"]
    watch_io.import_items(wl, lid, [{"symbol": "AAPL.US"}, {"symbol": "600519.SH", "group": "白酒"},
                                    {"symbol": "510300.SH", "group": "=SUM(1)"}, {"symbol": "00700.HK", "group": "白酒"}])
    name, data = watch_io.export_csv(wl, lid)
    assert name == "我的_表_1.csv"
    rows = read_csv(data)
    assert rows[0] == ["代码", "名称", "市场", "类型", "分组"]
    assert rows[1:] == [["600519.SH", "名字600519", "A 股", "股票", "白酒"],
                        ["00700.HK", "名字00700", "港股", "股票", "白酒"],
                        ["510300.SH", "名字510300", "A 股", "ETF", "'=SUM(1)"],
                        ["AAPL.US", "名字AAPL", "美股", "股票", ""]]
    assert b"\r\n" in data


def test_an_exported_file_imports_back_the_same(wl):
    src = wl.create("原来的")["id"]
    watch_io.import_items(wl, src, [{"symbol": "600519.SH", "group": "白酒"}, {"symbol": "00700.HK", "group": "-短线"},
                                    {"symbol": "AAPL.US"}])
    _, data = watch_io.export_csv(wl, src)
    dst = wl.create("导回来的")["id"]
    got = watch_io.preview(wl, dst, data.decode("utf-8"), detail)
    assert got["format"] == "csv" and not got["unrecognized"]
    watch_io.import_items(wl, dst, [{"symbol": r["symbol"], "group": r["group"]} for r in got["recognized"]])
    shape = lambda v: ([(g["name"], [i["symbol"] for i in g["items"]]) for g in v["groups"]],  # noqa: E731
                       [i["symbol"] for i in v["ungrouped"]])
    assert shape(wl.view(dst)) == shape(wl.view(src))


# ------------------------------------------------------------------ 真的 lookup ----

def test_the_real_lookup_says_how_it_matched(monkeypatch):
    from stockagent.data import service as ds
    calls = []

    def search(query, limit=10):
        calls.append((query, limit))
        return [{"symbol": "600519.SH", "name": "贵州茅台", "market": "CN", "kind": "stock"},
                {"symbol": "000799.SZ", "name": "酒鬼酒", "market": "CN", "kind": "stock"}]

    monkeypatch.setattr(ds, "search", search)
    monkeypatch.setattr(ds, "get_quotes", lambda syms: [{"symbol": str(s), "name": f"名{s}"} for s in syms])
    got = market_api.lookup(["茅台", "600519", "贵州茅台"], detail=True)
    assert got[0]["symbol"] == "600519.SH" and got[0]["match"] == "name" and got[0]["exact"] is False
    assert got[0]["options"] == [{"symbol": "000799.SZ", "name": "酒鬼酒", "market": "CN", "kind": "stock"}]
    assert got[1]["match"] == "code" and "options" not in got[1]
    assert got[2]["exact"] is True
    assert all(q == (c, 6) for q, c in zip(calls[1::2], ["茅台", "贵州茅台"]))     # 和 ds.resolve 同样的参数（走缓存）
    plain = market_api.lookup(["600519"])
    assert "match" not in plain[0]


# ------------------------------------------------------------------ 接口 ----

def test_http_routes(client, monkeypatch):
    monkeypatch.setattr(market_api, "lookup", fake_lookup)
    lid = client.post("/api/market/watchlists", json={"name": "导入测试"}).json()["id"]
    text = "代码,名称,分组\n600519.SH,贵州茅台,白酒\n茅台,,\n乱写的,,\n"
    assert client.post(f"/api/market/watchlists/{lid}/import/preview", json={"text": text},
                       headers={"X-Requested-With": ""}).status_code == 403
    pre = client.post(f"/api/market/watchlists/{lid}/import/preview", json={"text": text}).json()
    assert [r["symbol"] for r in pre["recognized"]] == ["600519.SH"] and pre["recognized"][0]["also"] == ["茅台"]
    assert pre["unrecognized"] == [{"input": "乱写的", "reason": "没有找到「乱写的」"}] and pre["new_groups"] == ["白酒"]
    assert client.get(f"/api/market/watchlists/{lid}").json()["list"]["count"] == 0
    done = client.post(f"/api/market/watchlists/{lid}/import",
                       json={"items": [{"symbol": "600519.SH", "group": "白酒"}, {"symbol": "00700.HK"}]}).json()
    assert done["added"] == ["600519.SH", "00700.HK"] and done["groups_created"] == ["白酒"]
    assert done["view"]["list"]["count"] == 2

    resp = client.get(f"/api/market/watchlists/{lid}/export.csv")
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("text/csv")
    disp = resp.headers["content-disposition"]
    assert disp.startswith("attachment;") and f'filename="watchlist-{lid}.csv"' in disp and "UTF-8''" in disp
    rows = read_csv(resp.content)
    assert [r[0] for r in rows[1:]] == ["600519.SH", "00700.HK"] and rows[1][4] == "白酒"

    assert client.post(f"/api/market/watchlists/{lid}/import/preview", json={"text": " "}).status_code == 400
    assert client.post(f"/api/market/watchlists/{lid}/import", json={"items": []}).status_code == 400
    assert client.get("/api/market/watchlists/999/export.csv").status_code == 404
    assert client.post("/api/market/watchlists/999/import/preview", json={"text": "600519"}).status_code == 404
    too_long = client.post(f"/api/market/watchlists/{lid}/import/preview", json={"text": "6" * (watch_io.MAX_TEXT + 1)})
    assert too_long.status_code in (400, 422)
