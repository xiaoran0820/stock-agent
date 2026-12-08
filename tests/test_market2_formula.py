"""选股公式：解析（优先级、连写比较、单位、中文字段名）、缺数据的三值逻辑、rank、安全（不 eval）、跑一次的结果格式。
原有的选股（screen.py）没有改，它自己的测试照旧跑；这里只核对公式这条路。"""

from __future__ import annotations

import time

import pytest

from stockagent import screen
from stockagent.server.market import formula as F
from stockagent.server.market.formula import FormulaError

from .test_market2_fakes import no_recommending

ROWS = [
    {"symbol": "600000.SH", "name": "甲", "market": "CN", "pe_ttm": 10.0, "pb": 1.5, "market_cap": 2e10, "change_pct": 3.0,
     "main_net_inflow_5d": 1e8, "amount": 1e9, "main_net_inflow": 2e8, "price": 10.0},
    {"symbol": "600001.SH", "name": "乙", "market": "CN", "pe_ttm": -5.0, "pb": 0.8, "market_cap": 5e9, "change_pct": -1.0,
     "main_net_inflow_5d": None, "amount": 0.0, "main_net_inflow": 1.0, "price": 5.0},
    {"symbol": "600002.SH", "name": "丙", "market": "CN", "pe_ttm": None, "pb": 3.0, "market_cap": 3e11, "change_pct": 0.0,
     "main_net_inflow_5d": -1e7, "amount": 5e8, "main_net_inflow": -1.0, "price": 30.0},
]


@pytest.mark.parametrize("text, expect", [
    ("0 < 市盈率 < 20 and 市净率 < 2 and 总市值 > 100亿", [True, False, False]),
    ("not (市盈率 < 20)", [False, False, None]),                       # 缺数据：取反以后还是"不知道"
    ("5日主力净流入 > 0 or 涨跌幅 >= 3%", [True, None, False]),
    ("rank(总市值) >= 50", [True, False, True]),
    ("between(市净率, 1, 3)", [True, False, True]),
    ("主力净流入 / 成交额 > 0.1", [True, None, False]),                  # 除以 0 算缺数据
    ("市盈率（TTM） > 0 && !(pb > 2)", [True, False, False]),
    ("PE_TTM > 0", [True, False, None]),
    ("1 + 2 * 3 == 7 and (1 + 2) * 3 == 9", [True, True, True]),
    ("-市盈率 > 0", [False, True, None]),
    ("市盈率 ≥ 10 or 市净率 ≤ 0.8", [True, True, None]),
    ("max(市盈率, 市净率) > 5 or sqrt(市盈率) > 1", [True, None, None]),
    ("log(总市值) > 23", [True, False, True]),
    ("abs(涨跌幅) < 1 or 涨跌幅 = 3", [True, False, True]),
])
def test_evaluate(text, expect):
    assert F.evaluate(text, ROWS) == expect


def test_rank_ties_and_missing():
    rows = [{"pb": 1.0}, {"pb": 1.0}, {"pb": None}, {"pb": 3.0}, {"pb": 2.0}]
    assert F._rank([r["pb"] for r in rows]) == pytest.approx([100 / 6, 100 / 6, None, 100.0, 200 / 3])


@pytest.mark.parametrize("text, message", [
    ("", "空的"), ("市盈率", "要是一个条件"), ("市盈率 < ", "没写完"), ("foo > 1", "没有「foo」这个字段"),
    ("市盈率 < 20 市净率 < 2", "多了东西"), ("sum(1,2) > 1", "没有「sum」这个函数"), ("1 and 2", "两边要是条件"),
    ("(市盈率 > 1", "应该是"), ("市盈率 > .5", "小数前面要写 0"), ("rank(1, 2) > 0", "要 1 个参数"),
    ("abs(市盈率 > 1) > 0", "参数要是数"), ("市盈率 > 1e999", "太大"),
    ("__import__('os').system('x') > 0", "认不出"), ("pe_ttm.real > 0", "认不出"), ("[1][0] > 0", "认不出"),
    ("a" * 600, "最长"), ("(" * 50 + "1" + ")" * 50 + " > 0", "嵌套太深"),
    ("+".join(["1"] * 150) + ">0", "太长了"),
])
def test_errors(text, message):
    with pytest.raises(FormulaError, match=message):
        F.parse(text)


def test_error_position_points_at_the_problem():
    with pytest.raises(FormulaError) as exc:
        F.parse("市盈率 < 20 and 换手 > 3")
    assert exc.value.pos == len("市盈率 < 20 and ")


def test_check_knows_which_fields_a_pool_has():
    assert F.check("距52周最高 > -10", "watchlist")["ok"] is True
    assert "要逐只查" in F.check("距52周最高 > -10", "a_all")["error"]
    assert "没有「近20日涨跌幅」" in F.check("近20日涨跌幅 > 1", "hk_main")["error"]
    bad = F.check("市盈率 <")
    assert bad["ok"] is False and bad["pos"] == 5
    meta = F.meta()
    assert {f["key"] for f in meta["fields"]} == set(screen.FIELDS)
    for ex in meta["examples"]:
        assert F.parse(ex["formula"])
    for text in [meta["disclaimer"], *meta["limitations"], *(e["help"] for e in meta["examples"])]:
        no_recommending(text)


def test_run_uses_screen_pool_and_exclusions(monkeypatch):
    rows = [dict(r, board="主板", suspended=False) for r in ROWS]
    rows.append({**ROWS[0], "symbol": "600003.SH", "name": "*ST丁", "board": "主板", "suspended": False})
    pool = screen._Pool(rows, len(rows), time.time(), True, ["快照里有 1 只没取到"])
    seen = {}

    def load(u, watchlist):
        seen["universe"], seen["watchlist"] = u.id, watchlist
        return pool
    monkeypatch.setattr(screen, "_load_pool", load)
    monkeypatch.setattr(screen, "_benchmarks", lambda markets, u: {"CN": {"symbol": "000300.SH", "name": "沪深300",
                                                                          "price": 4000.0, "time": "2026-12-08 15:00:00"}})
    out = F.run("hs300", "市净率 < 2 or 市盈率 > 0", sort={"field": "market_cap", "direction": "asc"}, limit=10)
    assert seen["universe"] == "hs300"
    assert [i["symbol"] for i in out["items"]] == ["600001.SH", "600000.SH"]          # ST 默认剔除；按市值从小到大
    # 丙：市净率 3 不符合、市盈率缺 -> "不符合 or 不知道" 还是不知道，按不符合处理并计数
    assert out["counts"] == {"pool": 4, "scanned": 3, "excluded": {"st": 1}, "unknown": 1, "matched": 2, "shown": 2}
    assert out["type"] == "formula" and out["formula"] == "市净率 < 2 or 市盈率 > 0"
    assert [c["key"] for c in out["columns"]] == ["pb", "pe_ttm", "market_cap"]
    assert out["items"][1]["values"]["market_cap"] == 20000000000
    assert out["notes"][0].startswith("今天的数据还没定下来") and "快照里有 1 只没取到" in out["notes"]
    assert out["as_of"] == "2026-12-08 15:00:00" and F.run_key(out).startswith("2026-12-08|")
    for text in out["rules"] + out["notes"] + out["limitations"] + [out["disclaimer"]]:
        no_recommending(text)
    out = F.run("hs300", "市盈率 > 0", exclude=[])
    assert out["counts"]["unknown"] == 1 and out["counts"]["matched"] == 2
    assert any("1 只缺少公式里用到的数据" in n for n in out["notes"])
    with pytest.raises(FormulaError, match="排序"):
        F.run("hs300", "市盈率 > 0", sort={"field": "nope", "direction": "asc"})
    with pytest.raises(FormulaError, match="要逐只查"):
        F.run("a_all", "距52周最高 > -5")
    with pytest.raises(FormulaError, match="股票池"):
        F.run("mars", "市盈率 > 0")


def test_run_on_a_watchlist(monkeypatch):
    monkeypatch.setattr(screen, "_benchmarks", lambda markets, u: {})
    monkeypatch.setattr(screen.ds, "get_quotes", lambda syms: [
        {"symbol": s, "name": s, "market": "US", "kind": "stock", "price": 100.0, "change_pct": 1.0, "volume": 1000,
         "high_52w": 120.0, "low_52w": 80.0, "market_cap": 1e12} for s in syms])
    watch = [{"symbol": "AAPL.US", "name": "苹果", "market": "US", "kind": "stock"},
             {"symbol": "INX.US", "name": "标普500", "market": "US", "kind": "index"}]
    out = F.run("watchlist", "距52周最高 > -20", watchlist=watch, list_info={"id": 3, "name": "美股"})
    assert out["universe"]["name"] == "自选表「美股」" and out["universe"]["list_id"] == 3
    assert [i["symbol"] for i in out["items"]] == ["AAPL.US"] and any("指数" in n for n in out["notes"])
