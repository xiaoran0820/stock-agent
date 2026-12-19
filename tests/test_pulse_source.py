"""盘面的取数和解析（stockagent/server/pulse/source.py）。数字都拿 tests/pulse_samples/ 里的原始返回另外数过。"""

from __future__ import annotations

from datetime import date

import pytest

from stockagent.data import health
from stockagent.data.http import DataError
from stockagent.server.pulse import source as src
from tests.test_pulse_fakes import concept_page, empty_pool, pulse_net, sample  # noqa: F401


def test_small_helpers():
    assert src.hms(92500) == "09:25:00" and src.hms("150000") == "15:00:00" and src.hms(0) == "00:00:00"
    assert src.hms(-1) is None and src.hms(256000) is None and src.hms("-") is None
    assert src.num("-") is None and src.num("") is None and src.num(True) is None and src.num("nan") is None
    assert src.a_share("920876").exchange == "BJ" and src.a_share("600519").exchange == "SH"
    assert src.a_share("00700") is None and src.a_share("AAPL") is None
    assert src.secid(src.a_share("600519")) == "1.600519" and src.secid(src.a_share("920876")) == "0.920876"


def test_pool_rows_are_converted():
    rows = src.parse_pool("up", sample("em_zt_20261218.json"))["rows"]
    r = next(x for x in rows if x["symbol"] == "002045.SZ")
    assert r == {"symbol": "002045.SZ", "name": "国光电器", "price": 13.46, "change_pct": 9.97, "amount": 916563536,
                 "float_cap": 7562270592, "total_cap": 7571023011, "turnover_pct": 12.12, "industry": "消费电子",
                 "stat_days": 9, "stat_boards": 5, "boards": 3, "first_seal": "09:25:00", "last_seal": "09:25:00",
                 "seal_fund": 34993267, "opened": 0}
    broken = src.parse_pool("broken", sample("em_zb_20261218.json"))["rows"]
    b = next(x for x in broken if x["symbol"] == "603266.SH")
    assert b["limit_price"] == 17.02 and b["price"] == 16.26 and b["opened"] == 1 and b["first_seal"] == "09:25:00"
    down = src.parse_pool("down", sample("em_dt_20261218.json"))["rows"]
    d = next(x for x in down if x["symbol"] == "600567.SH")
    assert d["days"] == 1 and d["opened"] == 1 and d["seal_fund"] == 1051694 and d["last_seal"] == "15:00:00"
    y = src.parse_pool("yesterday", sample("em_yzt_20261218.json"))
    bj = next(x for x in y["rows"] if x["symbol"] == "920876.BJ")         # 北交所的市场号也是 0：按代码段认
    assert bj["y_boards"] == 1 and bj["y_first_seal"] == "10:02:01" and bj["limit_price"] == 25.01
    assert y["latest"] == "2026-12-18" and y["total"] == 48


def test_pool_refuses_bad_or_partial_answers():
    with pytest.raises(DataError, match="格式不对"):
        src.parse_pool("up", [])
    with pytest.raises(DataError, match="rc=102"):
        src.parse_pool("up", {"rc": 102, "data": None})
    assert src.parse_pool("up", {"rc": 0, "data": None}) == {"rows": [], "total": 0, "latest": None}
    assert src.parse_pool("up", empty_pool())["rows"] == []
    partial = sample("em_zt_20261218.json")
    partial["data"]["pool"] = partial["data"]["pool"][:10]                # tc 还是 50
    with pytest.raises(DataError, match="10/50"):
        src.parse_pool("up", partial)


def test_billboard_rows():
    raw = sample("em_lhb_20261218.json")["result"]["data"]
    rows = [src.parse_billboard_row(r) for r in raw]
    assert len(raw) == 83 and sum(1 for r in rows if r) == 82              # 圣晖转债（060）不列
    bond = next(r for r in raw if r["SECURITY_CODE"] == "113712")
    assert src.parse_billboard_row(bond) is None
    r = next(x for x in rows if x and x["symbol"] == "002630.SZ" and not x["multi_day"])
    assert (r["buy"], r["sell"], r["net_buy"], r["amount"]) == (11179685, 19443603, -8263918, 139616538)
    m = next(x for x in rows if x and x["symbol"] == "002630.SZ" and x["multi_day"])
    assert m["reason"].startswith("严重异常期间") and m["net_buy"] == 0


def test_seat_ratio_is_a_percentage():
    raw = sample("em_lhb_seats_buy_002630.json")["result"]["data"]
    seats = [src.parse_seat(r) for r in raw]
    s = next(x for x in seats if x["trade_id"] == "100467000" and x["buy"] == 2817138)
    assert s["name"].startswith("平安证券") and s["buy_pct"] == round(2817138 / 139616538 * 100, 2)


def test_flow_lines():
    got = src.parse_stock_flow(sample("em_fflow_day_000721.json"))
    assert got["name"] == "西安饮食" and len(got["rows"]) == 120 and got["rows"][0]["date"] == "2026-06-26"
    last = got["rows"][-1]
    assert last == {"date": "2026-12-18", "main": 397267897, "small": -212969728, "medium": -184298160,
                    "large": -70358544, "super": 467626441, "main_pct": 24.89, "small_pct": -13.34,
                    "medium_pct": -11.55, "large_pct": -4.41, "super_pct": 29.3, "close": 10.43, "change_pct": 10.02}
    assert all(r["main"] == r["large"] + r["super"] for r in got["rows"])    # 主力 = 大单 + 超大单
    with pytest.raises(DataError, match="没有这只股票的资金流向"):
        src.parse_stock_flow({"rc": 0, "data": None})
    assert src.parse_flow_line("2026-12-18,1,2") is None


def test_sector_ranking_hy(pulse_net):
    got = src.sector_ranking("hy")
    assert got["total"] == 31 and len(got["items"]) == 31
    names = [x["name"] for x in got["items"]]
    assert names[:5] == ["公用事业", "社会服务", "银行", "轻工制造", "美容护理"]
    assert names[-5:] == ["汽车", "机械设备", "计算机", "通信", "电子"]
    top = got["items"][0]
    assert top["main"] == 1252397300 and top["main_in"] - top["main_out"] == top["main"]   # 12.52 亿；流入 − 流出 = 净额
    assert top["main_pct"] == round(125239.73 / 3235687 * 100, 2) and top["member_count"] == 137
    assert pulse_net.hits("getRank") == 1


def test_sector_ranking_pages_through_concepts(pulse_net):
    got = src.sector_ranking("gn")
    assert got["total"] == 811 and len(got["items"]) == 811 and pulse_net.hits("getRank") == 5
    mains = [x["main"] for x in got["items"]]
    assert mains == sorted(mains, reverse=True)


def test_sector_ranking_refuses_partial(pulse_net):
    def short(url, params):                       # 第二页起总数变了（盘中更新）
        page = concept_page(int(params.get("offset") or 0), 200)
        if params.get("offset"):
            page["data"]["total"] = 812
        return page
    pulse_net.override(lambda u, p: p.get("board_type") == "gn", short)
    with pytest.raises(DataError, match="总数前后对不上"):
        src.sector_ranking("gn")

    def dupes(url, params):                       # 翻页时排名动了：同一个板块出现两次，凑不满
        offset = int(params.get("offset") or 0)
        return concept_page(0 if offset == 200 else offset, 200)
    pulse_net.override(lambda u, p: p.get("board_type") == "gn", dupes)
    with pytest.raises(DataError, match="没有取全"):
        src.sector_ranking("gn")
    with pytest.raises(ValueError):
        src.sector_ranking("dy")


def test_refused_hosts_are_reported_once(pulse_net):
    pulse_net.refuse("push2ex.eastmoney.com")
    with pytest.raises(DataError) as err:
        src.fetch_pool("up", date(2026, 12, 18))
    assert "东方财富的涨停池接口暂时不给数（HTTP 502" in str(err.value) and "过几分钟再试" in str(err.value)
    assert pulse_net.hits("getTopicZTPool") == 1                          # 被拒只发一次，不重试
    row = health.get(health.source_of(src.POOL_URL + "getTopicZTPool"))   # 数据源页上看得到
    assert row["state"] in ("failing", "limited") and row["last_status"] == 502

    pulse_net.refuse("proxy.finance.qq.com")
    with pytest.raises(DataError, match=r"腾讯的板块排行接口暂时不给数（HTTP 502"):
        src.sector_ranking("hy")
    assert pulse_net.hits("getRank") == 1


def test_other_errors_keep_their_reason():
    exc = src._refused(DataError("无法连接数据源 push2his.eastmoney.com：ConnectionError"), "东方财富", "个股资金流向")
    assert str(exc) == ("个股资金流向没取到：连不上东方财富（push2his.eastmoney.com，ConnectionError）。"
                        "可能是网络断了，也可能是请求太密被对方断开了，过几分钟再试")
    exc = src._refused(DataError("数据源 push2his.eastmoney.com 返回 HTTP 404"), "东方财富", "个股资金流向")
    assert str(exc) == "个股资金流向没取到：数据源 push2his.eastmoney.com 返回 HTTP 404"
