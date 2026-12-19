"""每日复盘（server/review/daily.py、render.py、db.py）：别的模块的工具、日 K、策略信号都换成替身，不联网。"""

from __future__ import annotations

import pytest

from .test_review_fakes import (DAY, NOW, PREV, alerts, at, bars, fire, full_registry, install_history, install_signals,
                                overview, pulse_summary, sectors, ts)
from .test_tools_screen_signals import _no_recommending
from stockagent.server.review import daily, render, texts
from stockagent.server.review.db import ReviewDB

WATCH = [{"symbol": "600519.SH", "name": "贵州茅台"}, {"symbol": "000001.SZ", "name": "平安银行"},
         {"symbol": "00700.HK", "name": "腾讯控股"}]


@pytest.fixture()
def env(monkeypatch):
    frames = {"600519.SH": bars(start=30, step=0.05, last_volume=2500), "000001.SZ": bars(start=12, step=-0.01),
              "00700.HK": bars(start=300, step=1.0)}
    install_history(monkeypatch, frames)
    install_signals(monkeypatch, {"600519.SH": {"ma_cross": ("hold", True), "chandelier": ("hold", False)},
                                  "00700.HK": {"chandelier": ("partial", False)}})
    return monkeypatch


def make(reg=None, watch=WATCH):
    return daily.Sources(read=(reg or full_registry()).read, watchlist=lambda: list(watch))


def test_full_report(env):
    reg = full_registry()
    r = daily.build(make(reg), NOW)
    assert (r["date"], r["prev_date"], r["weekday"]) == (DAY, PREV, "五")
    assert r["missing"] == [] and all(r["sections"][k]["status"] == "ok" for k in daily.SECTION_ORDER)
    assert list(r["titles"]) == list(daily.SECTION_ORDER) == list(texts.DAILY_SECTIONS)
    assert len(r["notes"]) == len(r["note_keys"]) and r["boundary"] == texts.BOUNDARY

    idx = r["sections"]["indexes"]
    assert [i["symbol"] for i in idx["items"]][:2] == ["000001.SH", "399001.SZ"] and len(idx["items"]) == 10
    sh = idx["items"][0]
    assert sh["date"] == DAY and sh["change_pct"] == pytest.approx(round((39.9 / 39.8 - 1) * 100, 2))

    b = r["sections"]["breadth"]
    assert b["data"]["up"] == 3120 and b["snapshot_date"] == DAY
    sec = r["sections"]["sectors"]
    assert sec["top"][0]["name"] == "电子" and sec["bottom"][0]["name"] == "煤炭"
    assert r["sections"]["pulse"]["limit"]["max_boards"] == 5

    w = r["sections"]["watchlist"]
    assert [i["symbol"] for i in w["items"]] == ["00700.HK", "600519.SH", "000001.SZ"]     # 按涨跌幅从高到低
    mt = next(i for i in w["items"] if i["symbol"] == "600519.SH")
    assert mt["volume_ratio"] == pytest.approx(2.5) and mt["as_of"] == DAY
    assert mt["signals"] == {"total": 2, "hold": 2, "partial": 0, "flat": 0,
                             "changed": [{"name": "ma_cross", "title": "均线交叉", "to": "持有", "text": "转为持有"}]}
    assert w["changed"] == 1
    assert any("港股、美股按它们自己" in n for n in w["notes"])

    a = r["sections"]["alerts"]
    assert [f["alert"] for f in a["items"]] == ["价格上穿 1500"]          # 12-17 15:35 以前、12-18 15:35 以后的都不算
    assert a["items"][0]["time"] == "12-18 10:31"

    ev = r["sections"]["events"]
    assert [(e["date"], e["type"]) for e in ev["items"]] == [("2026-12-22", "dividend"), ("2026-12-25", "lockup")]
    assert ev["items"][0]["title"] == "除权除息" and ev["items"][0]["name"] == "贵州茅台"       # 名字另有一列，标题去掉它
    assert ev["window"] == ["2026-12-19", "2026-12-25"]
    call = dict(reg.calls)["market_watchlist_events"]
    assert call["list_id"] == 0 and call["back_days"] >= 1 and call["ahead_days"] >= 6     # 0 会被行情模块换成默认值

    assert r["headline"] == "上证 +0.25% · 上涨 3120 / 下跌 1890 · 自选 3 只，信号变了 1 个 · 警报 1 次"


def test_missing_modules_are_written_down(env):
    reg = full_registry(pulse_summary=None, chart_list_alerts=None)          # 两个模块没装上
    r = daily.build(make(reg), NOW)
    assert [m["key"] for m in r["missing"]] == ["pulse", "alerts"]
    assert "pulse_summary 没调成" in r["sections"]["pulse"]["reason"]
    assert "没有叫 pulse_summary 的工具" in r["sections"]["pulse"]["reason"]
    assert r["sections"]["watchlist"]["status"] == "ok" and r["sections"]["breadth"]["status"] == "ok"
    md = render.markdown(r)
    assert "没取到的段：盘面（" in md and "\n没取到：盘面模块的 pulse_summary 没调成" in md
    assert "没取到：盘面、触发过的警报（原因在页面上）" in render.notify_text(r, NOW)


def test_pulse_from_another_day_or_pending(env):
    r = daily.build(make(full_registry(pulse_summary=pulse_summary(day=PREV))), NOW)
    assert r["sections"]["pulse"]["status"] == "missing" and f"不是 {DAY} 的" in r["sections"]["pulse"]["reason"]
    empty = {**pulse_summary(), "limit": None, "billboard": None, "flow": None, "notes": ["涨停梯队没取到：限流"]}
    r = daily.build(make(full_registry(pulse_summary=empty)), NOW)
    assert "三块都没取到：涨停梯队没取到：限流" in r["sections"]["pulse"]["reason"]
    r = daily.build(make(full_registry(pulse_summary=pulse_summary(pending=True))), NOW)
    assert r["sections"]["pulse"]["status"] == "ok" and "还没定下来" in r["sections"]["pulse"]["notes"][0]


def test_snapshot_must_be_from_the_review_day(env):
    # 下一个交易日（周一）盘中：日 K 还停在周五，快照却是周一的 → 涨跌家数、行业都不用
    monday = at(2026, 12, 21, 10, 0)
    r = daily.build(make(full_registry(market_overview=overview(day="2026-12-21"))), monday)
    assert r["date"] == DAY
    for key in ("breadth", "sectors"):
        assert r["sections"][key]["status"] == "missing" and "快照是 2026-12-21 的" in r["sections"][key]["reason"]
    # 快照停在前一天：数据源还没更新
    r = daily.build(make(full_registry(market_overview=overview(day=PREV))), NOW)
    assert "快照停在 2026-12-17" in r["sections"]["breadth"]["reason"]
    # 涨跌家数的说明里说还会变（刚收盘取的）
    still = overview(notes=["今天的数还没定下来（交易时段、午休，或者刚收盘），之后还会变"])
    r = daily.build(make(full_registry(market_overview=still)), NOW)
    assert r["sections"]["breadth"]["status"] == "missing" and r["sections"]["sectors"]["status"] == "ok"
    # 板块排行是复盘当天收盘以前取的
    r = daily.build(make(full_registry(market_sectors=sectors(fetched=f"{DAY}T14:20:00+08:00"))), NOW)
    assert "14:20 取的" in r["sections"]["sectors"]["reason"]


def test_their_page_notes_stay_on_their_page(env):
    # 行情模块写给它自己那一页的固定说明不照搬（「点一个板块」这一页点不了；涨跌停怎么算和注 4 重复），数据上的问题照留
    ov = overview(notes=["翻页或批量取行情时有 2 只没有取到（在容许范围内），没有算进去",
                         "涨停、跌停是按昨收和涨跌幅限制算出涨停价、跌停价再和现价比的；上市头几天的新股（名字 N、C 开头）不算。"])
    sec = {**sectors(), "notes": ["板块和成分股来自腾讯财经（申万行业分类、概念、地域）；点一个板块可以看它的成分股。"]}
    r = daily.build(make(full_registry(market_overview=ov, market_sectors=sec)), NOW)
    assert r["sections"]["breadth"]["notes"] == ["翻页或批量取行情时有 2 只没有取到（在容许范围内），没有算进去"]
    assert r["sections"]["sectors"]["notes"] == []


def test_regenerating_keeps_what_was_there(env):
    first = daily.build(make(), NOW)
    broken = full_registry(market_overview=RuntimeError("限流"), pulse_summary=None)
    again = daily.build(make(broken), at(2026, 12, 19, 11, 0), previous=first)
    for key in ("breadth", "pulse"):
        sec = again["sections"][key]
        assert sec["status"] == "ok" and sec["reused_from"] == first["generated_at"] and sec["reuse_reason"]
    assert again["missing"] == []
    assert "这一段是 2026-12-19 10:00 生成时取到的" in render.markdown(again)
    # 不是同一天的旧复盘不沿用
    other = {**first, "date": PREV}
    assert daily.build(make(broken), NOW, previous=other)["sections"]["breadth"]["status"] == "missing"


def test_watchlist_edge_cases(env):
    r = daily.build(make(watch=[]), NOW)
    assert r["sections"]["watchlist"]["status"] == "empty"
    assert "自选：默认自选里还没有股票" in render.notify_text(r, NOW)

    install_history(env, {"600519.SH": bars(end=PREV)}, degraded={"000001.SZ"}, fail={"00700.HK": "腾讯行情 HTTP 502"})
    r = daily.build(make(), NOW)
    w = r["sections"]["watchlist"]
    mt = next(i for i in w["items"] if i["symbol"] == "600519.SH")
    assert mt["as_of"] == PREV and f"没有 {DAY} 的日 K" in mt["note"]                     # 停牌：写明是哪天的
    pa = next(i for i in w["items"] if i["symbol"] == "000001.SZ")
    assert "复权数据暂时没取到" in pa["note"]
    assert w["errors"] == [{"symbol": "00700.HK", "name": "腾讯控股", "error": "腾讯行情 HTTP 502"}]


def test_alert_page_may_be_cut_short(env):
    many = [fire(ts(2026, 12, 18, 10, 0) + i * 60) for i in range(daily.ALERT_PAGE)]
    r = daily.build(make(full_registry(chart_list_alerts=alerts(*many))), NOW)
    a = r["sections"]["alerts"]
    assert len(a["items"]) == daily.ALERT_PAGE and "可能还有更早的" in a["notes"][0]
    r = daily.build(make(full_registry(chart_list_alerts={"alerts": [], "recent_fires": []})), NOW)
    assert r["sections"]["alerts"]["text"] == "图表里还没有设警报。"


def test_review_dates_need_two_settled_bars(env):
    install_history(env, {"000001.SH": bars(n=1)})
    with pytest.raises(daily.ReviewError, match="不到两根"):
        daily.review_dates(NOW)
    install_history(env, fail={"000001.SH": "HTTP 501"})
    with pytest.raises(daily.ReviewError, match="上证指数的日 K 没取到"):
        daily.review_dates(NOW)


def test_review_day_skips_todays_unsettled_bar(env):
    # 12-18 当天 15:00：这一根还没定下来（15:35 才算），复盘的是 12-17
    assert daily.review_dates(at(2026, 12, 18, 15, 0))[0].isoformat() == PREV
    assert daily.review_dates(at(2026, 12, 18, 15, 40))[0].isoformat() == DAY


def test_store_and_reuse(env, tmp_path):
    db = ReviewDB(tmp_path / "review.db")
    d = daily.Daily(db, make())
    r1, made = d.latest(now=NOW)
    assert made and db.count() == 1 and db.get(DAY)["generated_at"] == r1["generated_at"]
    r2, made = d.latest(now=at(2026, 12, 19, 12, 0))
    assert not made and r2["generated_at"] == r1["generated_at"]
    r3, made = d.latest(refresh=True, now=at(2026, 12, 19, 12, 0))
    assert made and r3["generated_at"] != r1["generated_at"] and db.count() == 1
    assert db.list(10) == [{"date": DAY, "generated_at": r3["generated_ts"], "headline": r3["headline"]}]
    assert db.list(10, before=DAY) == [] and db.latest()["date"] == DAY
    db.close()


def test_markdown_and_notify_text(env):
    r = daily.build(make(), NOW)
    md = render.markdown(r)
    assert md.startswith(f"# 每日复盘 · {DAY}（周五）")
    for title in texts.DAILY_SECTIONS.values():
        assert f"## {title}" in md
    assert "| 上证指数 | 2026-12-18 |" in md and "**口径和局限**" in md
    compact = render.markdown(r, compact=True)
    assert len(compact) < len(md) and "**口径和局限**" in compact
    text = render.notify_text(r, NOW)
    lines = text.splitlines()
    assert lines[0] == f"每日复盘 {DAY}（周五）" and lines[-1] == "按规则汇总已经发生的事实，不是推荐，也不预测涨跌。"
    assert any(x.startswith("指数：上证指数 +0.25%") for x in lines)
    assert any(x.startswith("外围：") for x in lines) and any("贵州茅台 均线交叉 转为持有" in x for x in lines)
    assert any(x.startswith("之后 7 天的事件 2 件") for x in lines)
    assert render.filename(r) == f"daily-review-{DAY}.md"


def test_holiday_line_only_for_the_latest_one(env):
    r = daily.build(make(), NOW)
    monday_evening = at(2026, 12, 21, 18, 0)                 # 假装周一休市：最近一个收完盘的还是周五
    assert "今天（12-21）没有新的日 K" in render.notify_text(r, monday_evening).splitlines()[1]
    assert "没有新的日 K" not in render.notify_text(r, monday_evening, latest=False)
    assert render.holiday_line(r, NOW) is None                # 周末不说
    assert render.holiday_line(r, at(2026, 12, 21, 15, 0)) is None     # 收盘以前不说


def test_wording(env):
    r = daily.build(make(), NOW)
    texts_to_check = [render.markdown(r), render.markdown(r, compact=True), render.notify_text(r, NOW),
                      texts.BOUNDARY, *texts.DAILY_NOTES.values(), *texts.DAILY_SECTIONS.values()]
    for t in texts_to_check:
        _no_recommending(t)
