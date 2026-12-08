"""行情模块新加的数据源：用 2026-12-08 录下来的真实返回核对解析、单位、出错时的说法，以及数据源健康表。"""

from __future__ import annotations

from datetime import date

import pytest

from stockagent.data import crypto, eastmoney, health, nasdaq, sina, tencent, wscn
from stockagent.data.http import DataError
from stockagent.markets import parse_symbol

from .test_market2_fakes import FakeResponse, fake_net, sample  # noqa: F401  (fake_net 是夹具)


# ------------------------------------------------------------ 新浪 ----

def test_sina_quote_formats_from_real_sample():
    found = {code: sina.parse_line(code, body) for code, body in sina._RE_LINE.findall(sample("sina_global.txt"))}
    nky = found["b_NKY"]
    assert nky["name"] == "日经225指数" and nky["price"] == 60012.11 and nky["prev_close"] == 59623.36
    assert nky["change"] == pytest.approx(388.75) and nky["time"] == "2026-12-08T14:30:01+08:00"
    fx = found["fx_susdcny"]
    assert fx["name"] == "在岸人民币" and fx["price"] == 6.6726 and fx["prev_close"] == 6.6662
    assert found["DINIW"]["name"] == "美元指数" and found["DINIW"]["price"] == 104.7869
    gold = found["hf_GC"]
    assert gold["name"] == "纽约黄金" and gold["prev_close"] == 3784.8 and gold["high"] >= gold["low"]
    assert found["b_TWSE"] is None                              # 停更的旧格式：不拿来用
    for code, q in found.items():
        if q:
            assert q["change_pct"] == pytest.approx((q["price"] / q["prev_close"] - 1) * 100)


def test_sina_quotes_needs_referer_and_reports_unreadable(fake_net):
    seen = {}

    def body(url, params):
        seen["url"] = url
        return sample("sina_global.txt")
    fake_net.add("hq.sinajs.cn", body)
    out = sina.quotes(["b_NKY", "DINIW", "bad code!"])
    assert set(out) >= {"b_NKY", "DINIW"} and "bad" not in seen["url"]
    fake_net.add("hq.sinajs.cn", "Forbidden")
    with pytest.raises(DataError):
        sina.quotes(["b_NKY"])
    assert health.get("sina_quote")["state"] == "failing"


def test_sina_us_minute_kline(fake_net):
    fake_net.add("US_MinKService", sample("sina_us_mink_aapl_15.txt"))
    rows = sina.us_minute_kline(parse_symbol("AAPL.US"), 15)
    assert len(rows) == 80 and rows == sorted(rows)
    stamp, o, h, l, c, v = rows[-1]
    assert stamp.endswith("16:00:00") and h >= max(o, c) and l <= min(o, c) and v > 0
    with pytest.raises(ValueError):
        sina.us_minute_kline(parse_symbol("AAPL.US"), 1)
    with pytest.raises(DataError):
        sina.us_minute_kline(parse_symbol("INX.US"), 5)
    fake_net.add("US_MinKService", 'var _x=({"__ERROR":3,"__ERRORMSG":"Service not valid"});')
    with pytest.raises(DataError, match="Service not valid"):
        sina.us_minute_kline(parse_symbol("AAPL.US"), 5)


# ------------------------------------------------------------ 东方财富 ----

def test_eastmoney_parsers_units():
    rows, count, pages = eastmoney.parse_page(sample("em_dividends.json"))
    assert count == 52 and pages == 9 and len(rows) == 6
    d = eastmoney.parse_dividend(rows[0])
    assert d["symbol"] == "300999.SZ" and d["date"] == "2026-12-08" and d["cash_per_10"] == 1.5
    assert d["dividend_yield_pct"] == pytest.approx(0.6)
    a = eastmoney.parse_appointment(eastmoney.parse_page(sample("em_appointments.json"))[0][0])
    assert a["symbol"] == "300223.SZ" and a["report"] == "2026年 三季报" and a["published"] is True
    lk = eastmoney.parse_lockup(eastmoney.parse_page(sample("em_lockups.json"))[0][0])
    assert lk["shares"] == pytest.approx(719.7e4)                      # 万股 -> 股
    assert lk["value"] == pytest.approx(3022.74e4)                     # 万元 -> 元
    assert lk["ratio_pct"] == pytest.approx(1.1406, abs=1e-3)          # 比例 -> 百分数
    assert eastmoney.parse_page(sample("em_empty.json")) == ([], 0, 0)   # 9201：这段时间没有，不是故障
    with pytest.raises(DataError):
        eastmoney.parse_page({"success": False, "code": 9501, "message": "系统繁忙"})


def test_eastmoney_query_pages_and_refuses_partial(fake_net):
    def page(url, params):
        n = int(params["pageNumber"])
        data = sample("em_lockups.json")
        data["result"]["pages"], data["result"]["count"] = 2, 12
        return data if n <= 2 else {"code": 9201, "success": False}
    fake_net.add("datacenter-web.eastmoney.com", page)
    rows = eastmoney.lockups(date(2026, 12, 8), date(2026, 12, 31))
    assert len(rows) == 12 and fake_net.hits("datacenter-web") == 2
    flt = fake_net.calls[-1][1]["filter"]
    assert "(FREE_DATE>='2026-12-08')(FREE_DATE<='2026-12-31')" in flt

    def short(url, params):
        data = sample("em_lockups.json")
        data["result"]["pages"], data["result"]["count"] = 1, 50       # 说有 50 条，只给了 6 条
        return data
    fake_net.add("datacenter-web.eastmoney.com", short)
    with pytest.raises(DataError, match="没有取全"):
        eastmoney.lockups(date(2026, 12, 8), date(2026, 12, 31))

    def huge(url, params):
        data = sample("em_appointments.json")
        data["result"]["pages"] = eastmoney.MAX_PAGES + 1
        return data
    fake_net.add("datacenter-web.eastmoney.com", huge)
    with pytest.raises(DataError, match="缩小日期范围"):
        eastmoney.appointments(date(2026, 4, 1), date(2026, 4, 30))


def test_eastmoney_codes_filter(fake_net):
    fake_net.add("datacenter-web.eastmoney.com", sample("em_empty.json"))
    got = eastmoney.for_codes(["600519", "000001", "AAPL"], date(2026, 12, 1), date(2026, 12, 31))
    assert got == {"dividends": [], "appointments": [], "lockups": []}
    flt = fake_net.calls[0][1]["filter"]
    assert flt.startswith('(SECURITY_CODE in ("600519","000001"))')
    with pytest.raises(ValueError):
        eastmoney.for_codes(["AAPL"], date(2026, 12, 1), date(2026, 12, 31))


# ------------------------------------------------------------ 纳斯达克、华尔街见闻 ----

def test_nasdaq_calendar_and_symbol_date():
    rows = nasdaq.parse_calendar(sample("nasdaq_earnings_2026-12-09.json"), date(2026, 12, 9))
    avgo = rows[0]
    assert avgo["symbol"] == "AVGO.US" and avgo["time"] == "盘后" and avgo["eps_forecast"] == 3.45
    assert avgo["market_cap"] == 1514099970000 and avgo["estimates"] == 11 and avgo["last_year_date"] == "2025-12-11"
    assert nasdaq.parse_calendar({"data": {"rows": None}, "status": {"rCode": 200}}, date(2026, 12, 12)) == []
    assert nasdaq.parse_symbol_date(sample("nasdaq_earnings_date_avgo.json"), "AVGO") == \
        {"ticker": "AVGO", "date": "2026-12-09", "time": "盘后", "expected": True}
    assert nasdaq.parse_symbol_date(sample("nasdaq_earnings_date_aapl.json"), "AAPL") is None
    assert nasdaq._money("($0.12)") == -0.12 and nasdaq._money("N/A") is None


def test_wscn_macro_parse_and_range(fake_net):
    items = wscn.parse(sample("wscn_macro.json"))
    assert len(items) == 14 and items == sorted(items, key=lambda x: (x["ts"], -x["importance"]))
    first = next(i for i in items if i["id"] == 1599901)
    assert first["country"] == "美国" and first["date"] == "2026-12-08" and first["time"] == "04:00"
    assert first["actual"] == "61.54" and first["importance"] == 2
    fake_net.add("macrodatas", sample("wscn_macro.json"))
    wscn.macro_calendar(date(2026, 12, 8), date(2026, 12, 9))
    params = fake_net.calls[-1][1]
    assert params["start"] == 1796659200 and params["end"] == 1796832000 - 1      # 北京时间 12-08 0 点到 12-09 末
    with pytest.raises(ValueError):
        wscn.macro_calendar(date(2026, 12, 9), date(2026, 12, 8))
    with pytest.raises(DataError):
        wscn.parse({"code": 50000, "message": "busy"})


def test_wscn_kind_and_time_pending():
    """2026-12-09 实测：FE 是财经事件、FD 是数据公布；时间未定的条目都标在北京时间 12:02:00，不当成真的时刻。"""
    base = {"country": "中国", "importance": 3, "uri": "", "deleted_at": 0}
    data = {"code": 20000, "data": {"items": [
        dict(base, id=1, title="2026光伏行业年度大会12月9日至10日在四川宜宾举行", calendar_type="FE", public_date=1796788920),
        dict(base, id=2, title="11月M2货币供应同比", calendar_type="FD", public_date=1796788920, previous="7.1",
             uri="https://wallstreetcn.com/calendar/CN191442/overview"),
        dict(base, id=3, title="美联储FOMC议息会议", country="美国", importance=4, calendar_type="FE", public_date=1796832000),
        dict(base, id=4, title="11月CPI同比", calendar_type="FD", public_date=1796779800),
    ]}}
    items = {i["id"]: i for i in wscn.parse(data)}
    assert items[1]["time"] == "" and items[1]["kind"] == "event" and items[1]["date"] == "2026-12-09"
    assert items[2]["time"] == "" and items[2]["kind"] == "data"
    assert items[3]["time"] == "00:00" and items[3]["date"] == "2026-12-10" and items[3]["importance"] == 4
    assert items[4]["time"] == "09:30" and items[4]["kind"] == "data"


# ------------------------------------------------------------ 币安 ----

def test_binance_tickers_exclude_stable_and_sort():
    rows = crypto.parse_tickers(sample("binance_ticker_mini.json"))
    symbols = [r["symbol"] for r in rows]
    assert symbols[0] == "BTCUSDT" and "USDCUSDT" not in symbols and "FDUSDUSDT" not in symbols
    assert "ETHBTC" not in symbols and "BTCFDUSD" not in symbols                 # 只看对 USDT 的
    assert all(a["quote_volume"] >= b["quote_volume"] for a, b in zip(rows, rows[1:]))
    btc = rows[0]
    assert btc["change_pct"] == pytest.approx((btc["price"] / btc["open"] - 1) * 100)
    assert crypto.base_asset("JUPUSDT") == "JUP" and crypto.base_asset("BTCUPUSDT") is None
    k = crypto.parse_klines(sample("binance_klines_btc_1d.json"))
    assert len(k) == 10 and k[0][0] < k[-1][0] and all(r[2] >= r[3] for r in k)
    with pytest.raises(ValueError):
        crypto.check_symbol("BTC-USD")
    with pytest.raises(DataError):
        crypto.parse_klines({"code": -1121, "msg": "Invalid symbol."})


# ------------------------------------------------------------ 腾讯新接口 ----

def test_tencent_rank_list_and_sectors(fake_net):
    fake_net.add(lambda u, p: "getBoardRankList" in u and p.get("direct") == "up", sample("tencent_rank_cn_losers.json"))
    fake_net.add(lambda u, p: "getBoardRankList" in u and p.get("sort_type") == "turnover",
                 sample("tencent_rank_cn_active.json"))
    fake_net.add(lambda u, p: "getBoardRankList" in u and p.get("sort_type") == "priceRatio" and p.get("direct") == "down",
                 sample("tencent_rank_cn_gainers.json"))
    raw, total = tencent.rank_list("CN", "aStock", "priceRatio", "down", 0, 8)
    rows = [tencent.parse_rank_row("CN", r) for r in raw]
    assert total > 5000 and len(rows) == 8
    assert all(a["change_pct"] >= b["change_pct"] for a, b in zip(rows, rows[1:]))
    losers = [tencent.parse_rank_row("CN", r) for r in tencent.rank_list("CN", "aStock", "priceRatio", "up", 0, 8)[0]]
    assert all(a["change_pct"] <= b["change_pct"] for a, b in zip(losers, losers[1:]))
    with pytest.raises(ValueError):
        tencent.rank_list("CN", "aStock", "priceRatio", "sideways")

    fake_net.add("rank/pt/getRank", sample("tencent_sectors_hy.json"))
    raw, total = tencent.sector_page("hy")
    sectors = [tencent.parse_sector_row("hy", r) for r in raw]
    assert total == 31 and len(sectors) == 31 and all(s for s in sectors)
    s = sectors[0]
    assert s["code"].startswith("pt") and s["market_cap"] > 1e11 and s["amount"] > 1e8
    assert 0 <= s["up_count"] <= s["member_count"] and s["leader"]["symbol"].endswith((".SH", ".SZ", ".BJ"))
    with pytest.raises(ValueError):
        tencent.sector_page("industry")
    fake_net.add("rank/pt/getRank", {"code": -1, "msg": "param error"})
    with pytest.raises(DataError):
        tencent.sector_page("hy")
    assert health.get("tencent_rank")["state"] == "failing"


def test_tencent_minute_kline_volume_units(fake_net):
    fake_net.add(lambda u, p: "mkline" in u and p["param"].startswith("sh600519,m5"), sample("tencent_mkline_600519_m5.json"))
    fake_net.add(lambda u, p: "mkline" in u and p["param"].startswith("sh688981,m5"), sample("tencent_mkline_688981_m5.json"))
    main = tencent.minute_kline(parse_symbol("600519.SH"), 5)
    star = tencent.minute_kline(parse_symbol("688981.SH"), 5)
    raw_main = sample("tencent_mkline_600519_m5.json")["data"]["sh600519"]["m5"]
    raw_star = sample("tencent_mkline_688981_m5.json")["data"]["sh688981"]["m5"]
    assert main["rows"][0][5] == float(raw_main[0][5]) * 100          # 主板：手 -> 股
    assert star["rows"][0][5] == float(raw_star[0][5])                 # 科创板本来就是股
    o, h, l, c = main["rows"][0][1:5]
    assert (o, c, h, l) == tuple(float(x) for x in raw_main[0][1:5])   # 原始顺序是 开 收 高 低
    with pytest.raises(DataError):
        tencent.minute_kline(parse_symbol("00700.HK"), 5)
    with pytest.raises(ValueError):
        tencent.minute_kline(parse_symbol("600519.SH"), 3)


def test_tencent_five_day_minutes(fake_net):
    fake_net.add("day/query", sample("tencent_5day_hk00700.json"))
    days = tencent.five_day_minutes(parse_symbol("00700.HK"))
    assert len(days) == 5 and [d["date"] for d in days] == sorted(d["date"] for d in days)
    pts = days[-1]["points"]
    assert pts[0][0] == "0930" and pts[-1][0] == "1600" and days[-1]["prev_close"] > 0
    assert all(b[2] >= a[2] for a, b in zip(pts, pts[1:]))                # 累计量不减
    with pytest.raises(DataError):
        tencent.five_day_minutes(parse_symbol("AAPL.US"))


# ------------------------------------------------------------ 健康表 ----

def test_health_classifies_and_persists(fake_net):
    fake_net.add("qt.gtimg.cn", "v_x=\"\";", 200)
    from stockagent.data import http
    http.get("https://qt.gtimg.cn/q=sh000001")
    assert health.get("tencent_quote")["state"] == "ok"
    fake_net.add("fqkline", FakeResponse("", 501))
    with pytest.raises(DataError):
        http.get("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=x", retries=0)
    row = health.get("tencent_fqkline")
    assert row["state"] == "limited" and "501" in row["last_limited_note"]
    assert health.get("tencent_kline")["state"] == "unused"           # 前缀最长的那条才算
    fake_net.add("api.nasdaq.com", FakeResponse("", 403))
    with pytest.raises(DataError):
        http.get("https://api.nasdaq.com/api/x", retries=0)
    assert health.get("nasdaq")["state"] == "failing"                  # 403 是拒绝，不算限流
    fake_net.add("data-api.binance.vision", FakeResponse("", 429))
    with pytest.raises(DataError):
        http.get("https://data-api.binance.vision/api/v3/x", retries=0)
    assert health.get("binance")["state"] == "limited"
    order = [r["state"] for r in health.snapshot()]
    assert order.index("limited") < order.index("failing") < order.index("ok") < order.index("unused")
    saved = health.dump()
    assert health.take_dirty() is True and health.take_dirty() is False
    health.reset()
    health.load(saved)
    assert health.get("binance")["state"] == "limited" and health.get("tencent_quote")["last_ok_at"]
