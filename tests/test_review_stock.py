"""个股体检（server/review/stock.py、fundamentals.py）：别的模块的工具、日 K、行情、财报、事件、新闻都换成替身，不联网。

财报接口的样本是 2026-12-19 联网各取一次（600519、00700、AAPL）后裁剪的：每个市场留两三行、只留用到的字段。
"""

from __future__ import annotations

import json

import pytest

from . import test_review_fakes as fakes
from .test_review_fakes import (DAY, NOW, FakeRegistry, at, full_registry, install_history, install_signals,
                                install_stock_data)
from .test_tools_screen_signals import _no_recommending
from stockagent.data import http
from stockagent.data import service as ds
from stockagent.data.http import DataError
from stockagent.server.quant import signals as signals_mod
from stockagent.server.review import api as review_api
from stockagent.server.review import fundamentals, stock, texts

CN_ROWS = [{"SECURITY_CODE": "600519", "SECURITY_NAME_ABBR": "贵州茅台", "REPORTDATE": "2026-09-30 00:00:00", "NOTICE_DATE": "2026-10-31 00:00:00", "DATATYPE": "2026年 三季报", "TOTAL_OPERATE_INCOME": 133283652508.95, "YSTZ": 1.8179466483, "PARENT_NETPROFIT": 64467425981.95, "SJLTZ": -0.25, "BASIC_EPS": 51.53, "BPS": 216.949629787912, "WEIGHTAVG_ROE": 24.47, "XSMLL": 89.581093798}, {"SECURITY_CODE": "600519", "SECURITY_NAME_ABBR": "贵州茅台", "REPORTDATE": "2026-06-30 00:00:00", "NOTICE_DATE": "2026-08-15 00:00:00", "DATATYPE": "2026年 半年报", "TOTAL_OPERATE_INCOME": 92278072083.21, "YSTZ": 1.3000994756, "PARENT_NETPROFIT": 44516880421.86, "SJLTZ": -1.95, "BASIC_EPS": 35.57, "BPS": 200.989754763617, "WEIGHTAVG_ROE": 16.75, "XSMLL": 89.5552128279}]  # noqa: E501
HK_ROWS = [{"SECUCODE": "00700.HK", "SECURITY_NAME_ABBR": "腾讯控股", "REPORT_DATE": "2026-09-30 00:00:00", "REPORT_TYPE": "2026年三季报", "CURRENCY": "HKD", "OPERATE_INCOME": 608579000000, "OPERATE_INCOME_YOY": 9.1827160272, "HOLDER_PROFIT": 177727000000, "HOLDER_PROFIT_YOY": 6.6903987226, "BASIC_EPS": 19.697, "BPS": 133.279055199275, "ROE_AVG": 15.025110610538, "GROSS_PROFIT_RATIO": 56.789504731514}, {"SECUCODE": "00700.HK", "SECURITY_NAME_ABBR": "腾讯控股", "REPORT_DATE": "2026-06-30 00:00:00", "REPORT_TYPE": "2026年中报", "CURRENCY": "HKD", "OPERATE_INCOME": 401243000000, "OPERATE_INCOME_YOY": 10.0725325491, "HOLDER_PROFIT": 114115000000, "HOLDER_PROFIT_YOY": 10.3103944939, "BASIC_EPS": 12.639, "BPS": 124.948653606537, "ROE_AVG": 9.966353785254, "GROSS_PROFIT_RATIO": 57.246606171323}]  # noqa: E501
US_ROWS = [{"SECUCODE": "AAPL.O", "SECURITY_NAME_ABBR": "苹果", "REPORT_DATE": "2026-09-26 00:00:00", "NOTICE_DATE": "2026-11-02 00:00:00", "DATE_TYPE": "单季报", "REPORT_TYPE": "2026/Q4", "REPORT_DATA_TYPE": "2026年 第四季报", "CURRENCY_ABBR": "USD", "OPERATE_INCOME": 114477000000, "OPERATE_INCOME_YOY": 11.7219370328, "PARENT_HOLDER_NETPROFIT": 30711000000, "PARENT_HOLDER_NETPROFIT_YOY": 11.8146071507, "BASIC_EPS": 2.11, "ROE_AVG": 27.9682896732, "GROSS_PROFIT_RATIO": 47.8873485504}, {"SECUCODE": "AAPL.O", "SECURITY_NAME_ABBR": "苹果", "REPORT_DATE": "2026-09-26 00:00:00", "NOTICE_DATE": "2026-11-03 00:00:00", "DATE_TYPE": "年报", "REPORT_TYPE": "2026/FY", "REPORT_DATA_TYPE": "2026年 年报", "CURRENCY_ABBR": "USD", "OPERATE_INCOME": 478834000000, "OPERATE_INCOME_YOY": 15.0597965691, "PARENT_HOLDER_NETPROFIT": 132175000000, "PARENT_HOLDER_NETPROFIT_YOY": 18.0028568878, "BASIC_EPS": 9.01, "ROE_AVG": 142.2567347949, "GROSS_PROFIT_RATIO": 48.7855916664}, {"SECUCODE": "AAPL.O", "SECURITY_NAME_ABBR": "苹果", "REPORT_DATE": "2026-06-27 00:00:00", "NOTICE_DATE": "2026-07-31 00:00:00", "DATE_TYPE": "单季报", "REPORT_DATA_TYPE": "2026年 第三季报", "CURRENCY_ABBR": "USD", "OPERATE_INCOME": 109417000000, "OPERATE_INCOME_YOY": 16.3565017653, "PARENT_HOLDER_NETPROFIT": 29789000000, "PARENT_HOLDER_NETPROFIT_YOY": 27.118716395, "BASIC_EPS": 2.03, "ROE_AVG": 27.8387559518, "GROSS_PROFIT_RATIO": 50.0562069879}]  # noqa: E501
EMPTY = {"version": None, "result": None, "success": False, "message": "返回数据为空", "code": 9201}


def page(rows):
    return {"version": "x", "result": {"pages": 1, "data": rows, "count": len(rows)}, "success": True, "message": "ok", "code": 0}


# ---------------------------------------------------------------- 财报 ----

def test_parse_samples():
    cn = fundamentals.parse_cn(fundamentals.parse(page(CN_ROWS)))
    assert cn[0] == {"period": "2026-09-30", "label": "2026年 三季报", "notice_date": "2026-10-31", "revenue": 133283652509.0,
                     "revenue_yoy_pct": 1.82, "profit": 64467425982.0, "profit_yoy_pct": -0.25, "eps": 51.53, "bps": 216.95,
                     "roe_pct": 24.47, "gross_margin_pct": 89.58}
    hk = fundamentals.parse_hk(fundamentals.parse(page(HK_ROWS)))
    assert hk[0]["label"] == "2026年三季报" and hk[0]["notice_date"] is None and hk[0]["profit_yoy_pct"] == 6.69
    us = fundamentals.parse_us(fundamentals.parse(page(US_ROWS)))
    assert [p["label"] for p in us] == ["2026 Q4", "2026年 第三季报"]   # 只要单季报；REPORT_TYPE 认不出（没有）时用东方财富的名字
    assert us[0]["bps"] is None and us[0]["gross_margin_pct"] == 47.89


def test_parse_errors():
    assert fundamentals.parse(EMPTY) == []
    with pytest.raises(DataError, match="返回错误"):
        fundamentals.parse({"code": 500, "success": False, "message": "系统繁忙"})
    with pytest.raises(DataError):
        fundamentals.parse("<html>")


@pytest.fixture()
def f10(monkeypatch):
    """东方财富数据中心的替身：按表名、过滤条件回样本；记下每次请求。"""
    calls = []
    answers = {("RPT_LICO_FN_CPD", '(SECURITY_CODE="600519")'): page(CN_ROWS),
               ("RPT_HKF10_FN_MAININDICATOR", '(SECUCODE="00700.HK")'): page(HK_ROWS),
               ("RPT_USF10_FN_GMAININDICATOR", '(SECUCODE="AAPL.N")'): page(US_ROWS)}

    def get_json(url, params=None, timeout=None, **kw):
        assert url == fundamentals.URL
        calls.append((params["reportName"], params["filter"], params["pageSize"]))
        return answers.get((params["reportName"], params["filter"]), EMPTY)

    monkeypatch.setattr(http, "get_json", get_json)
    monkeypatch.setattr(fundamentals, "MIN_INTERVAL", 0.0)
    monkeypatch.setattr(fundamentals, "_cache", {})
    return calls


def test_fetch_each_market(f10):
    cn = fundamentals.fetch(ds.resolve("600519"))
    assert (cn["basis"], cn["currency"], len(cn["periods"])) == ("累计", "CNY", 2)
    hk = fundamentals.fetch(ds.resolve("00700.HK"))
    assert hk["currency"] == "HKD" and hk["periods"][0]["revenue"] == 608579000000
    us = fundamentals.fetch(ds.resolve("AAPL.US"))                 # .O 没有，.N 才有（替身这样安排，看会不会接着试）
    assert us["basis"] == "单季" and us["currency"] == "USD" and len(us["periods"]) == 2
    assert us["notes"] == ["美股的季度按公司自己的财年算（比如苹果的财年到 9 月底，2026 Q4 是 2026 年 7~9 月）。"]
    assert [c[1] for c in f10 if c[0].startswith("RPT_USF10")] == ['(SECUCODE="AAPL.O")', '(SECUCODE="AAPL.N")']
    n = len(f10)
    fundamentals.fetch(ds.resolve("600519"))                        # 6 小时内用上次的
    assert len(f10) == n
    idx = fundamentals.fetch(ds.resolve("000300.SH"))
    assert idx["periods"] == [] and "指数没有财报" in idx["notes"][0] and len(f10) == n
    none = fundamentals.fetch(ds.resolve("JPM.US"))
    assert none["periods"] == [] and "试了 JPM.O、JPM.N、JPM.A" in none["notes"][0]


# ---------------------------------------------------------------- 体检 ----

@pytest.fixture()
def env(monkeypatch):
    install_history(monkeypatch)
    install_signals(monkeypatch, {"600519.SH": {"ma_cross": ("hold", True)}})
    install_stock_data(monkeypatch, dividends=[{"symbol": "600519.SH", "name": "贵州茅台", "date": "2026-12-23",
                                                "plan": "10 派 238.82", "record_date": "2026-12-22", "progress": "实施方案"}])
    monkeypatch.setattr(stock, "_event_cache", {})
    return monkeypatch


def results(report) -> dict:
    return {c["id"]: c["result"] for c in report["checklist"]}


def test_full_checkup(env):
    r = stock.build(full_registry().read, "600519", NOW)
    assert (r["symbol"], r["name"], r["market"], r["kind"], r["as_of"]) == ("600519.SH", "贵州茅台", "CN", "stock", DAY)
    assert r["missing"] == [] and set(r["sections"]) == set(texts.STOCK_SECTIONS) - {"checklist"}
    assert len(r["notes"]) == len(r["note_keys"]) and r["note_keys"][-1] == "boundary"

    t = r["sections"]["trend"]
    assert t["alignment_text"] == "多头排列" and t["dropped_today"] is False and t["degraded"] is False
    sig = r["sections"]["signals"]
    assert sig["counts"] == {"hold": 1, "partial": 0, "flat": 1} and sig["changed"] == ["均线交叉"]
    assert sig["strategies"][0]["backtest"]["buy_hold_return_pct"] == 30.0
    assert sig["skipped"] == [{"title": "自定义条件", "reason": texts.SKIP_REASON["custom"]},     # 给助手的那句换成页上能看懂的
                              {"title": "网格交易", "reason": signals_mod.NO_SIGNAL["grid"]}]      # 没列的照原话
    pa = r["sections"]["price_action"]
    assert pa["conclusion"]["action_text"] == "观察" and pa["diagnosis"]["trend_text"] == "上升"
    assert pa["diagnosis"]["cycle_text"] == "回调段"
    assert pa["diagnosis"]["answers"][0]["question"] == texts.PA_QUESTIONS["q1_trend_structure"] == "高低点结构"
    assert [g["title"] for g in pa["gates"]] == [texts.PA_GATES["g1_trend_alignment"], texts.PA_GATES["g2_rr_ratio"]]
    assert pa["key_levels"][0]["role_text"] == "阻力" and "plan" not in pa and "next_bar" not in pa
    val = r["sections"]["valuation"]
    assert val["quote"]["pb"] == 0.8 and val["financials"]["periods"][0]["profit_yoy_pct"] == -1.2
    assert r["sections"]["pulse"]["billboard"]["times_1y"] == 2
    ev = r["sections"]["events"]
    assert [(e["date"], e["type"]) for e in ev["items"]] == [("2026-12-23", "dividend")]
    assert "股权登记日 2026-12-22" in ev["items"][0]["detail"]
    assert r["sections"]["news"]["items"][0]["title"] == "贵州茅台公告分红方案"

    assert [c["id"] for c in r["checklist"]] == [i for i, _, _ in texts.CHECKLIST]
    got = results(r)
    assert got["above_ma20"] == got["above_ma250"] == got["bull_alignment"] == "yes"
    assert got["near_high"] == "yes" and got["near_low"] == "no" and got["volume_2x"] == "no"
    assert got["signal_changed"] == "yes" and got["pa_setup"] == "no" and got["pa_near_level"] == "yes"
    assert got["pe_negative"] == "no" and got["pb_below_1"] == "yes"
    assert got["revenue_down"] == "no" and got["profit_down"] == "yes"
    assert got["limit_state"] == "no" and got["billboard_1y"] == "yes" and got["outflow_5d"] == "yes"
    assert got["event_30d"] == "yes" and got["lockup_30d"] == "no" and got["news_3d"] == "yes" and got["unadjusted"] == "no"
    basis = {c["id"]: c["basis"] for c in r["checklist"]}
    assert basis["pa_near_level"] == "最近的是前高 41.00，0.80 个 ATR"
    assert basis["outflow_5d"] == "近 5 天主力净额 -65,000 万元"
    assert all(c["result_text"] == texts.CHECK_RESULT[c["result"]] for c in r["checklist"])


def test_parts_that_dont_come_back(env):
    env.setattr(fundamentals, "fetch", lambda sym: (_ for _ in ()).throw(DataError("HTTP 503")))
    env.setattr(ds, "get_stock_news", lambda sym, limit=15: (_ for _ in ()).throw(DataError("新浪 HTTP 502")))
    reg = full_registry(analyze_price_action=None, pulse_stock=None)       # 价格行为、盘面两个模块没装上
    r = stock.build(reg.read, "600519.SH", NOW)
    assert [m["key"] for m in r["missing"]] == ["price_action", "pulse", "news"]
    assert "analyze_price_action 没调成" in r["sections"]["price_action"]["reason"]
    assert r["sections"]["valuation"]["status"] == "ok" and r["sections"]["valuation"]["financials_error"] == "HTTP 503"
    got = results(r)
    assert got["pa_setup"] == got["limit_state"] == got["news_3d"] == got["profit_down"] == "unknown"
    assert got["above_ma20"] == "yes"                                       # 其余照常
    assert r["sections"]["news"]["reason"] == "新浪 HTTP 502"                 # 「没取到：」由显示的地方加，原因里不重复
    assert not any("没取到" in m["reason"] for m in r["missing"])

    env.setattr(ds, "get_quote", lambda sym: (_ for _ in ()).throw(DataError("行情 HTTP 500")))
    both = stock.build(full_registry().read, "600519.SH", NOW)["sections"]["valuation"]
    assert both["status"] == "missing" and both["reason"] == "实时行情（行情 HTTP 500）和财务摘要（HTTP 503）"


def test_hk_index_and_us(env):
    hk = stock.build(full_registry().read, "00700.HK", NOW)
    got = results(hk)
    assert hk["sections"]["pulse"]["status"] == "unsupported"
    assert got["limit_state"] == got["billboard_1y"] == got["outflow_5d"] == "na"              # 港股没有涨跌停、龙虎榜
    assert hk["sections"]["events"]["status"] == "unsupported" and got["event_30d"] == "unknown"  # 港股有财报，只是没接

    idx = stock.build(full_registry().read, "000300.SH", NOW)
    got = results(idx)
    assert got["revenue_down"] == got["event_30d"] == "na"
    env.setattr(ds, "get_quote", lambda sym: {"name": "沪深300", "price": 4000.0, "pe_ttm": None, "pb": None})
    assert results(stock.build(full_registry().read, "000300.SH", NOW))["pe_negative"] == "na"

    install_stock_data(env, next_earnings={"ticker": "AAPL", "date": "2026-12-30", "time": "盘后", "expected": True})
    us = stock.build(full_registry().read, "AAPL", NOW)
    got = results(us)
    assert got["event_30d"] == "yes" and got["lockup_30d"] == "unknown"
    basis = {c["id"]: c["basis"] for c in us["checklist"]}
    assert basis["event_30d"].endswith("（美股只查了财报日期）")


def test_trend_can_fail_when_signals_did_not(env):
    install_history(env, fail={"600519.SH": "腾讯日 K HTTP 502"})
    r = stock.build(full_registry().read, "600519.SH", NOW)        # 信号算出来了：走势位置写没取到，其余照常
    assert r["sections"]["trend"]["status"] == "missing" and "腾讯日 K HTTP 502" in r["sections"]["trend"]["reason"]
    assert r["as_of"] == DAY and results(r)["above_ma20"] == "unknown" and results(r)["signal_changed"] == "yes"

    def no_signals(symbol, strategy=None, params=None):
        raise signals_mod.SignalError("日 K 不够")
    env.setattr(signals_mod, "for_symbol", no_signals)
    with pytest.raises(stock.StockReviewError, match="日 K 没取到"):    # 两样都没有：整页出不来
        stock.build(full_registry().read, "600519.SH", NOW)
    env.setattr(ds, "search", lambda query, limit=10: [])          # 认不出的代码会去搜名称：替身说没找到
    with pytest.raises(stock.StockReviewError, match="没有找到"):
        stock.build(full_registry().read, "不是代码", NOW)


def test_cache_and_refresh(env):
    reg = full_registry()
    s = stock.Stocks(reg.read)
    a = s.get("600519", now=NOW)
    b = s.get("600519.SH", now=NOW)
    assert a is b and sum(1 for c in reg.calls if c[0] == "analyze_price_action") == 1
    c = s.get("600519", refresh=True, now=NOW)
    assert c is not a and sum(1 for x in reg.calls if x[0] == "analyze_price_action") == 2


def test_tool_output_fits_and_reads_right(env):
    env.setattr(fakes, "STRATEGIES", {f"s{i}": f"策略{i}" for i in range(11)})
    install_stock_data(env, news=[{"title": "很长的新闻标题" * 12, "time": "2026-12-18 10:00", "source": "新浪",
                                   "url": "https://example.com/" + "x" * 200} for _ in range(8)])
    r = stock.build(full_registry().read, "600519", NOW)
    out = review_api.stock_for_model(r)
    size = len(json.dumps(out, ensure_ascii=False, separators=(",", ":"), default=str))
    assert size < 20_000
    assert "titles" not in out and "note_keys" not in out and "url" not in out["sections"]["news"]["items"][0]
    assert out["sections"]["trend"]["ma"]["ma5"] == r["sections"]["trend"]["ma"]["ma5"]["value"]
    for c in r["checklist"]:
        _no_recommending(c["condition"] + c["basis"])
    for t in [*texts.STOCK_NOTES.values(), *texts.STOCK_SECTIONS.values(), out["reminder"], *texts.CHECK_RESULT.values(),
              *[c for _, _, c in texts.CHECKLIST]]:
        _no_recommending(t)


def test_event_cache_is_per_day(env):
    calls = []
    real = fakes.eastmoney.for_codes

    def counting(codes, start, end):
        calls.append(start)
        return real(codes, start, end)
    env.setattr(fakes.eastmoney, "for_codes", counting)
    sym = ds.resolve("600519")
    stock._events(sym, NOW)
    stock._events(sym, NOW)
    assert len(calls) == 1
    stock._events(sym, at(2026, 12, 21, 10, 0))
    assert len(calls) == 2


def test_registry_stand_in_is_strict():
    with pytest.raises(Exception, match="没有叫 x 的工具"):
        FakeRegistry().read("x", {})
