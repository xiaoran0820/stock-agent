"""事件日历：按日期、按自选表；一个来源出错时别的照常给，出错的整块不给并写明原因。"""

from __future__ import annotations

from datetime import date

import pytest

from stockagent.data import service as ds
from stockagent.server.market import events as ev

from .test_market2_fakes import fake_net, no_recommending, sample  # noqa: F401


def _em(fake_net, broken: str | None = None):
    def body(url, params):
        report = params["reportName"]
        if report == broken:
            return {"success": False, "code": 500, "message": "系统繁忙"}
        name = {"RPT_SHAREBONUS_DET": "em_dividends.json", "RPT_PUBLIC_BS_APPOIN": "em_appointments.json",
                "RPT_LIFT_STAGE": "em_lockups.json"}[report]
        data = sample(name)
        data["result"]["pages"], data["result"]["count"] = 1, len(data["result"]["data"])
        return data
    fake_net.add("datacenter-web.eastmoney.com", body)


def test_by_date_merges_sources(fake_net):
    _em(fake_net)
    fake_net.add("api.nasdaq.com/api/calendar/earnings",
                 lambda u, p: sample("nasdaq_earnings_2026-12-09.json") if p["date"] == "2026-12-09" else
                 {"data": {"rows": None}, "status": {"rCode": 200}})
    fake_net.add("macrodatas", sample("wscn_macro.json"))
    out = ev.by_date("2026-12-07", 7)                                     # 12-07 周一 ~ 12-13 周日
    assert out["errors"] == [] and out["start"] == "2026-12-07" and out["end"] == "2026-12-13"
    assert fake_net.hits("calendar/earnings") == 5                        # 周末不查
    types = out["counts"]
    assert types["dividend"] == 6 and types["earnings"] == 6 + 8 and types["lockup"] == 6 and types["macro"] == 14
    keys = [(e["date"], e["time"] or "99:99") for e in out["events"]]
    assert [k[0] for k in keys] == sorted(k[0] for k in keys)
    avgo = next(e for e in out["events"] if e["symbol"] == "AVGO.US")
    assert avgo["time"] == "盘后" and "3.45" in avgo["detail"] and avgo["type_label"] == "财报"
    assert {e["type_label"] for e in out["events"] if e["type"] == "macro"} == {"宏观数据"}      # 样本里都是 FD
    for e in out["events"]:
        no_recommending(e["title"] + e["detail"])
    high = ev.by_date("2026-12-07", 7, types=["macro"], min_importance=3)
    assert all(e["importance"] == 3 for e in high["events"])


def test_macro_label_and_pending_time(fake_net):
    """数据公布（FD）和财经事件（FE）筛选时是一类，每条照实写；时间未定的排在那一天的最后（页面写「待定」）。"""
    base = {"country": "中国", "importance": 3, "uri": "", "deleted_at": 0}
    fake_net.add("macrodatas", {"code": 20000, "data": {"items": [
        dict(base, id=1, title="光伏行业年度大会", calendar_type="FE", public_date=1796788920),         # 12-09 12:02:00
        dict(base, id=2, title="11月CPI同比", calendar_type="FD", public_date=1796779800),              # 12-09 09:30
        dict(base, id=3, title="10月出口环比", country="德国", calendar_type="FD", public_date=1796799600),  # 12-09 15:00
    ]}})
    out = ev.by_date("2026-12-09", 1, types=["macro"], markets=["MACRO"])
    assert [(e["time"], e["type_label"], e["title"]) for e in out["events"]] == [
        ("09:30", "宏观数据", "中国 11月CPI同比"), ("15:00", "宏观数据", "德国 10月出口环比"), ("", "财经事件", "中国 光伏行业年度大会")]
    assert out["types"]["macro"] == "宏观和财经事件"


def test_by_date_reports_failed_source(fake_net):
    _em(fake_net, broken="RPT_LIFT_STAGE")
    fake_net.add("macrodatas", sample("wscn_macro.json"))
    out = ev.by_date("2026-12-08", 3, markets=["CN", "MACRO"])
    assert [e["source"] for e in out["errors"]] == ["东方财富·限售解禁"] and "系统繁忙" in out["errors"][0]["error"]
    assert "lockup" not in out["counts"] and out["counts"]["dividend"] == 6
    with pytest.raises(ev.EventsError):
        ev.by_date("2026-12-08", 40)
    with pytest.raises(ev.EventsError):
        ev.by_date("2026/12/08", 3)
    with pytest.raises(ev.EventsError):
        ev.by_date("2026-12-08", 3, types=["ipo"])


def test_by_symbols(monkeypatch, fake_net):
    _em(fake_net)
    fake_net.add("earnings-date", lambda u, p: sample("nasdaq_earnings_date_avgo.json") if "AVGO" in u else
                 sample("nasdaq_earnings_date_aapl.json"))
    calls = []

    def actions(sym, since):
        calls.append(sym.canonical)
        return [{"date": "2026-11-20", "text": "末期息1.2港元"}] if sym.market == "HK" else []
    monkeypatch.setattr(ds, "get_corporate_actions", actions)
    today = date(2026, 12, 8)                                             # 样本录制的那天
    items = [{"symbol": "300999.SZ", "name": "金龙鱼"}, {"symbol": "AVGO.US", "name": "博通"},
             {"symbol": "AAPL.US", "name": "苹果"}, {"symbol": "00700.HK", "name": "腾讯控股"},
             {"symbol": "000300.SH", "name": "沪深300"}]
    out = ev.by_symbols(items, back_days=(today - date(2026, 10, 1)).days, ahead_days=60, today=today)
    assert out["errors"] == []
    flt = next(p["filter"] for u, p in fake_net.calls if "datacenter" in u)
    assert flt.startswith('(SECURITY_CODE in ("300999"))')
    by = {x["symbol"]: x for x in out["items"]}
    assert "000300.SH" not in by                                          # 指数不查
    assert any(e["type"] == "dividend" for e in by["300999.SZ"]["events"])
    hk = by["00700.HK"]["events"]
    assert hk and hk[0]["type"] == "action" and hk[0]["detail"] == "末期息1.2港元"
    assert by["AAPL.US"]["events"] == [] and set(calls) == {"AVGO.US", "AAPL.US", "00700.HK"}
    assert by["AVGO.US"]["next"]["date"] == "2026-12-09" and by["AVGO.US"]["next"]["time"] == "盘后"
    with pytest.raises(ev.EventsError):
        ev.by_symbols(items, back_days=400)
