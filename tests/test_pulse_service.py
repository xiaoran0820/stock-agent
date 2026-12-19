"""盘面的算法（stockagent/server/pulse/service.py）。

下面的数都另外拿 tests/pulse_samples/ 的原始返回逐只数过（不经过被测的代码）：
- 2026-12-18：涨停 50（连板数 1 / 2 / 3 各 40 / 8 / 2 只）、炸板 17、跌停 12；炸板率 = 17 ÷ (50 + 17) = 0.2537；
- 昨日涨停 48 只（上一个交易日的连板数 1 / 2 / 3 / 4 各 40 / 6 / 1 / 1 只），这一天接着涨停 10 只（1 板的 8 只、2 板的 2 只），
  涨 27 跌 21，其中 6 只炸板、1 只跌停；
- 龙虎榜 83 条记录：82 条是股票（71 只），1 条可转债；只因为多日原因上榜的 15 只；
- 000721 近一年（2025-12-19 起）上榜 7 个交易日、9 条记录；按日资金流向近 5 / 20 日主力净流入 161765654 / 540471366 元。
"""

from __future__ import annotations

from datetime import datetime

import pytest

from stockagent.data.http import DataError
from stockagent.markets import CN_TZ, parse_symbol
from stockagent.server.pulse import source as src
from stockagent.server.pulse import texts
from stockagent.server.pulse.service import PulseError
from tests.test_pulse_fakes import DAYS, HOLIDAY, FakeResponse, make_pulse, pulse_net, sample  # noqa: F401

MONDAY = DAYS + ["2026-12-21"]          # 假装到了下周一，上证指数的日 K 里有了这一天


def test_trading_days_and_dates(pulse_net):
    p = make_pulse()
    info = p.trading_days()
    assert info["latest"] == "2026-12-18" and len(info["days"]) == 40 and not info["estimated"]
    assert p.resolve_day(None).isoformat() == "2026-12-18"
    assert p.resolve_day("20261217").isoformat() == "2026-12-17"
    for text, words in (("2026-12-13", "周末"), (HOLIDAY, "不是交易日"), ("2026-12-25", "以后的日子"),
                        ("12/18", "2026-12-18 这样"), ("1999-12-01", "太早")):
        with pytest.raises(PulseError, match=words):
            p.resolve_day(text)
    assert p.previous_day(p.resolve_day("2026-12-02")).isoformat() == "2026-11-30"     # 跳过休市的那天


def test_trading_days_fall_back_to_weekdays():
    p = make_pulse()

    def broken():
        raise DataError("连不上")
    p._index_days = broken
    info = p.trading_days()
    assert info["estimated"] and info["latest"] == "2026-12-18" and "周一到周五估" in info["note"]
    assert p.resolve_day(HOLIDAY).isoformat() == HOLIDAY          # 估的分不出节假日，不拦


def test_limit_board_for_a_day(pulse_net):
    got = make_pulse().limit(make_pulse().resolve_day("2026-12-18"))
    s = got["summary"]
    assert (s["up"], s["broken"], s["down"], s["broken_rate"], s["max_boards"]) == (50, 17, 12, 0.2537, 3)
    assert [(g["boards"], g["count"]) for g in got["ladder"]] == [(3, 2), (2, 8), (1, 40)]
    assert [r["name"] for r in got["ladder"][0]["items"]] == ["国光电器", "汇源通信"]       # 同一组按首次封板时间
    two = [r["symbol"] for r in got["ladder"][1]["items"]]
    assert two[:2] == ["002583.SZ", "002660.SZ"] and two[-1] == "002368.SZ"
    assert got["broken"][0]["symbol"] == "603266.SH" and len(got["down"]) == 12
    assert [r["days"] for r in got["down"][:3]] == [5, 3, 2]                                 # 连续跌停天数多的在前
    assert got["available"] and not got["pending"] and got["errors"] == {}


def test_yesterday_follow_through(pulse_net):
    y = make_pulse().limit(make_pulse().resolve_day("2026-12-18"))["yesterday"]
    assert [(g["boards"], g["count"], g["again"], g["rate"]) for g in y["by_boards"]] == [
        (4, 1, 0, 0.0), (3, 1, 0, 0.0), (2, 6, 2, 0.3333), (1, 40, 8, 0.2)]
    st = y["stats"]
    assert (st["count"], st["again"], st["again_rate"], st["rise"], st["fall"], st["by_pool"]) == (48, 10, 0.2083, 27, 21, True)
    states = [r["today"] for r in y["items"]]
    assert states.count("up") == 10 and states.count("broken") == 6 and states.count("down") == 1
    assert y["by_boards"][0]["avg_change"] == 6.59


def test_yesterday_falls_back_to_price_when_up_pool_missing(pulse_net):
    pulse_net.override(lambda u, p: "getTopicZTPool" in u, FakeResponse("busy", 503))
    p = make_pulse()
    got = p.limit(p.resolve_day("2026-12-18"))
    s = got["summary"]
    assert s["up"] is None and s["broken_rate"] is None and s["max_boards"] is None and s["broken"] == 17
    assert "涨停池没取到：东方财富的涨停池接口暂时不给数（HTTP 503" in got["notes"][0]
    st = got["yesterday"]["stats"]
    assert st["again"] == 10 and not st["by_pool"]                # 现价 ≥ 涨停价：和按涨停池认的一只不差


def test_limit_board_for_days_without_data(pulse_net):
    p = make_pulse()
    old = p.limit(p.resolve_day("2026-11-20"))                    # 东方财富只给最近两三周的
    assert not old["available"] and old["summary"]["up"] == 0 and "只给最近一段时间" in old["notes"][-1]

    early = make_pulse(now=datetime(2026, 12, 21, 9, 20, tzinfo=CN_TZ), days=MONDAY)
    got = early.limit(early.resolve_day(None))                    # 周一 9:20：东方财富的 qdate 还是 12-18
    assert got["date"] == "2026-12-21" and got["pending"] and not got["available"]
    assert "还没有 2026-12-21 的涨停池" in got["notes"][-1]


def test_limit_board_when_everything_is_refused(pulse_net):
    pulse_net.refuse("push2ex.eastmoney.com")
    p = make_pulse()
    with pytest.raises(DataError, match="都没取到"):
        p.limit(p.resolve_day(None))


def test_billboard_day(pulse_net):
    got = make_pulse().billboard(None)
    assert (got["date"], got["count"], got["records"]) == ("2026-12-18", 71, 82)
    assert got["notes"] == [] and got["skipped"] == ["圣晖转债"]               # 可转债不列，名字另给
    items = got["items"]
    assert [x["symbol"] for x in items[:2]] == ["002119.SZ", "002017.SZ"] and items[0]["net_buy"] == 258028874
    assert items[-1]["symbol"] == "000811.SZ" and items[-1]["net_buy"] == -257757789
    assert sum(1 for x in items if x["multi_day"]) == 15
    g = next(x for x in items if x["symbol"] == "002630.SZ")       # 单日一条 + 多日一条
    assert g["net_buy"] == -8263918 and g["records"] == 2 and not g["multi_day"]
    assert g["reasons"][0] == "日振幅值达到15%的前5只证券" and g["others"][0]["reason"].startswith("严重异常期间")
    w = next(x for x in items if x["symbol"] == "000721.SZ")       # 两条单日原因，金额一样，合成一行
    assert w["records"] == 2 and len(w["reasons"]) == 2 and w["others"] == [] and w["net_buy"] == 146775285


def test_billboard_default_day_steps_back_once(pulse_net):
    p = make_pulse(now=datetime(2026, 12, 21, 16, 0, tzinfo=CN_TZ), days=MONDAY)
    got = p.billboard(None)
    assert got["date"] == "2026-12-18" and got["count"] == 71
    assert got["notes"][0] == "2026-12-21 的龙虎榜还没出，这里是前一个交易日 2026-12-18 的"
    empty = make_pulse().billboard("2026-12-17")                  # 指定了日子就不退
    assert empty["count"] == 0 and empty["notes"] == ["东方财富没有 2026-12-17 的龙虎榜记录"]


def test_seats(pulse_net):
    got = make_pulse().seats("2026-12-18", "002630")
    assert got["symbol"] == "002630.SZ" and len(got["records"]) == 2
    one, multi = got["records"]
    assert one["reasons"] == ["日振幅值达到15%的前5只证券"] and not one["multi_day"]
    assert one["totals"] == {"buy": 11179685, "sell": 19443603, "net_buy": -8263918, "amount": 139616538}
    buys = [s["buy"] for s in one["buy"]]
    assert buys == sorted(buys, reverse=True) and len(one["buy"]) == 5 and one["buy"][0]["name"].startswith("平安证券")
    assert multi["multi_day"] and {s["name"] for s in multi["buy"]} >= {"机构投资者", "自然人"}
    # 那条列的是投资者类别：一张表，自然人在前、它的两部分紧跟着并标明（样本里 自然人 = 中小投资者 + 其他自然人，买卖两边都对得上）
    assert not one["by_investor"] and one["investors"] is None
    assert multi["by_investor"]
    inv = multi["investors"]
    assert [x["name"] for x in inv] == ["自然人", "中小投资者", "其他自然人", "机构投资者", "深股通投资者"]
    assert [x["part_of"] for x in inv] == [None, "自然人", "自然人", None, None]
    assert inv[0]["buy"] == inv[1]["buy"] + inv[2]["buy"] == 244761559
    assert inv[0]["sell"] == inv[1]["sell"] + inv[2]["sell"] == 246636030


def test_seats_with_identical_lists_are_merged(pulse_net):
    def twice(report_file):
        def body(url, params):
            data = sample(report_file)
            rows = [r for r in data["result"]["data"] if str(r["TRADE_ID"]) == "100467000"]
            copy = [{**r, "TRADE_ID": 999, "EXPLANATION": "日涨幅偏离值达到7%的前5只证券"} for r in rows]
            data["result"]["data"] = rows + copy
            data["result"]["count"] = len(rows) * 2
            return data
        return body
    pulse_net.override(lambda u, p: p.get("reportName") == src.SEATS_BUY[0], twice("em_lhb_seats_buy_002630.json"))
    pulse_net.override(lambda u, p: p.get("reportName") == src.SEATS_SELL[0], twice("em_lhb_seats_sell_002630.json"))
    got = make_pulse().seats("2026-12-18", "002630")
    assert len(got["records"]) == 1
    assert got["records"][0]["reasons"] == ["日振幅值达到15%的前5只证券", "日涨幅偏离值达到7%的前5只证券"]


def test_seats_only_for_a_shares(pulse_net):
    p = make_pulse()
    for code, words in (("00700.HK", "不是 A 股"), ("510300", "ETF"), ("000001.SH", "指数")):
        with pytest.raises(PulseError, match=words):
            p.seats("2026-12-18", code)
    nothing = p.seats("2026-12-18", "600519")
    assert nothing["records"] == [] and "没有 600519.SH 在 2026-12-18 的席位明细" in nothing["notes"][0]


def test_stock_billboard_year(pulse_net):
    got = make_pulse().stock_billboard(parse_symbol("000721"))
    assert (got["times_1y"], got["records_1y"], got["last"], got["since"]) == (7, 9, "2026-12-18", "2025-12-19")
    assert got["recent"][0]["net_buy"] == 146775285 and len(got["recent"][0]["reasons"]) == 2
    assert got["recent"][-1]["date"] == "2026-07-30" and got["recent"][-1]["multi_day"]


def test_stock_flow(pulse_net):
    got = make_pulse().stock_flow(parse_symbol("000721"), 20)
    assert got["date"] == "2026-12-18" and len(got["rows"]) == 20 and not got["pending"] and got["notes"] == []
    sums = got["sums"]
    assert sums["1"]["main"] == 397267897 and sums["5"]["main"] == 161765654 and sums["20"]["main"] == 540471366
    assert (sums["60"]["super"], sums["60"]["large"], sums["60"]["medium"], sums["60"]["small"]) == (
        828431225, -327804813, -399344429, -101281978)
    late = make_pulse(now=datetime(2026, 12, 21, 16, 30, tzinfo=CN_TZ), days=MONDAY).stock_flow(parse_symbol("000721"))
    assert late["notes"] == ["东方财富按日的资金流向最新到 2026-12-18（2026-12-21 的还没进来）"]
    with pytest.raises(DataError, match="没有这只股票的资金流向"):
        make_pulse().stock_flow(parse_symbol("000002"))


def test_sector_flow(pulse_net):
    got = make_pulse().sector_flow("hy", 5)
    assert got["date"] == "2026-12-18" and got["total"] == 31 and not got["pending"]
    assert [x["name"] for x in got["items"]] == ["公用事业", "社会服务", "银行", "轻工制造", "美容护理"]
    assert [x["name"] for x in got["bottom"]] == ["电子", "通信", "计算机", "机械设备", "汽车"]
    assert got["bottom"][0]["main"] == -6871540700
    whole = make_pulse().sector_flow("hy2")
    assert len(whole["items"]) == 124 and whole["bottom"] == []
    with pytest.raises(PulseError, match="板块只能是"):
        make_pulse().sector_flow("industry")
    live = make_pulse(now=datetime(2026, 12, 21, 10, 30, tzinfo=CN_TZ), days=MONDAY).sector_flow("hy", 3)
    assert live["pending"] and live["notes"] == ["盘中，数还会变（10:30 取的）"]


def test_summary_contract(pulse_net):
    """docs/qpan-plan.md 3.6 的字段一个不少。"""
    got = make_pulse().summary(None)
    assert set(got) >= {"date", "limit", "billboard", "flow", "notes"} and got["date"] == "2026-12-18"
    lim = got["limit"]
    assert {k: lim[k] for k in ("up", "down", "broken", "broken_rate", "max_boards")} == {
        "up": 50, "down": 12, "broken": 17, "broken_rate": 0.2537, "max_boards": 3}
    assert lim["ladder"][0] == {"boards": 3, "count": 2, "names": ["国光电器", "汇源通信"],
                                "symbols": ["002045.SZ", "000586.SZ"]}
    assert [g["count"] for g in lim["ladder"]] == [2, 8, 40]
    bb = got["billboard"]
    assert bb["count"] == 71 and len(bb["top"]) == 5
    assert bb["top"][0]["symbol"] == "002119.SZ" and bb["top"][0]["name"] == "康强电子"
    assert bb["top"][0]["net_buy"] == 258028874 and bb["top"][0]["reason"]
    fl = got["flow"]
    assert [x["name"] for x in fl["industry_top"]] == ["公用事业", "社会服务", "银行", "轻工制造", "美容护理"]
    assert fl["industry_top"][0]["net"] == 1252397300
    assert [x["name"] for x in fl["industry_bottom"]] == ["电子", "通信", "计算机", "机械设备", "汽车"]
    assert got["reminder"] == texts.FACTS_ONLY


def test_summary_blocks_fail_one_by_one(pulse_net):
    pulse_net.refuse("push2ex.eastmoney.com")
    got = make_pulse().summary(None)
    assert got["limit"] is None and got["billboard"]["count"] == 71 and got["flow"] is not None
    assert any(n.startswith("涨停梯队没取到") for n in got["notes"])

    past = make_pulse().summary("2026-12-17")
    assert past["flow"] is None and any("只有最近一个交易日的" in n for n in past["notes"])
    assert past["billboard"] == {"count": 0, "top": [], "bottom": []}


def test_stock_contract(pulse_net):
    got = make_pulse().stock("000721")
    assert set(got) >= {"symbol", "limit", "billboard", "flow", "notes"} and got["symbol"] == "000721.SZ"
    assert got["name"] == "西安饮食" and got["supported"]
    assert got["limit"]["state"] == "up" and got["limit"]["boards"] == 1 and got["limit"]["opened"] == 2
    assert got["limit"]["first_seal"] == "09:36:45" and got["limit"]["y_boards"] == 0
    assert got["billboard"]["times_1y"] == 7 and got["billboard"]["last"] == "2026-12-18"
    assert got["flow"]["today"] == 397267897 and got["flow"]["d5"] == 161765654

    quiet = make_pulse().stock("002630")
    assert quiet["limit"]["state"] is None and quiet["limit"]["boards"] == 0
    three = make_pulse().stock("002045")
    assert three["limit"]["state"] == "up" and three["limit"]["boards"] == 3 and three["limit"]["y_boards"] == 2

    for code in ("00700.HK", "AAPL", "510300", "000300.SH"):
        other = make_pulse().stock(code)
        assert other["supported"] is False and other["notes"] and set(other) >= {"symbol", "supported", "notes"}


def test_a_missing_block_says_not_fetched_once(pulse_net):
    """数据层的说法已经是「个股资金流向没取到：原因」，notes 里不再套一遍（体检页上见过「资金流向没取到：个股资金流向没取到：…」）。"""
    from stockagent.server.pulse.service import _reason

    assert _reason(DataError("个股资金流向没取到：连不上东方财富（x，ConnectionError）")) == "连不上东方财富（x，ConnectionError）"
    assert _reason("东方财富的涨停池接口暂时不给数（HTTP 503）") == "东方财富的涨停池接口暂时不给数（HTTP 503）"     # 没有这种开头的原样

    pulse_net.override(lambda u, p: "fflow" in u, FakeResponse("gone", 404))
    got = make_pulse().stock("000721")
    assert got["flow"] is None and got["limit"]["state"] == "up"            # 这一块没取到，别的照常
    assert got["notes"] == ["资金流向没取到：数据源 push2his.eastmoney.com 返回 HTTP 404"]
