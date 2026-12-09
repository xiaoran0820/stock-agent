"""分钟周期的价格行为（终端版方案 8.4）：5、15、30、60 分钟。只用定下来的分钟 K；不复权价里有除权时只用除权那天起的；
A 股分钟线上按交易日算 T+1；as_of 带时分、编号只留数字；证据只有单只的（股票池统计只有日线）、不年化；
事后跟踪和预测对答案用同一套时刻标签。行情用合成的分钟 K（pa_helpers.minute_frame），不联网。"""

from __future__ import annotations

import json
import re
from datetime import datetime

import numpy as np
import pandas as pd
import pytest

from .pa_helpers import bars_for, frame, minute_bars_for, minute_frame
from .test_tools_screen_signals import _no_recommending
from stockagent.data import service as ds
from stockagent.markets import MARKET_TZ, default_rules, parse_symbol
from stockagent.server.features.kline import KlineFeatures, bar_labels
from stockagent.server.pa import api as pa_api
from stockagent.server.pa import pipeline as pl
from stockagent.server.pa import prompts, stats, texts
from stockagent.server.pa import track as track_mod
from stockagent.server.pa.db import PaStore
from stockagent.server.pa.stance import get as get_stance

MARKET_OF = {"600519": "CN", "00700.HK": "HK", "AAPL": "US"}


def bars_of(code: str = "600519", tf: str = "5m", **kw) -> pl.Bars:
    return minute_bars_for(minute_frame(market=MARKET_OF[code], period=pl.INTRADAY[tf], **kw), code, tf)


def minute_bars_obj(m: pd.DataFrame, period: int = 5, **over) -> ds.MinuteBars:
    """行情模块 get_minute_bars 的返回（列：start、end、ts、开高低收量）。"""
    df = m.rename(columns={"date": "end"})
    df.insert(0, "start", df["end"] - pd.Timedelta(minutes=period))
    df["ts"] = 0
    fields = dict(symbol=parse_symbol("600519"), period=period, df=df, source="tencent_mkline", approx=False,
                  last_final=True, dropped=0, note="")
    fields.update(over)
    return ds.MinuteBars(**fields)


def days_of(m: pd.DataFrame) -> list[str]:
    return sorted({t.strftime("%Y-%m-%d") for t in m["date"]})


# ------------------------------------------------------------------ 取数 ----

def test_labels_carry_the_time_only_for_minute_bars():
    assert bar_labels(pd.to_datetime(["2026-12-08", "2026-12-09"])) == (["2026-12-08", "2026-12-09"], False)
    labels, intraday = bar_labels(pd.to_datetime(["2026-12-08 15:00", "2026-12-09 09:35"]))
    assert intraday and labels == ["2026-12-08 15:00", "2026-12-09 09:35"]
    feats = KlineFeatures(minute_frame(days=2), "5 分钟")
    assert feats.intraday and feats.days[0] == feats.dates[0][:10]
    assert list(np.unique(feats.day_index)) == [0, 1] and (np.diff(feats.day_index) >= 0).all()
    assert not KlineFeatures(frame(n=100)).intraday


def test_minute_bars_only_after_the_last_ex_date():
    m = minute_frame(days=6)
    days = days_of(m)
    events = [{"date": "2026-01-05", "ratio": 0.98, "text": "分红"}, {"date": days[2], "ratio": 0.99, "text": "10 派 3 元"},
              {"date": days[4], "ratio": 0.99, "text": ""}]
    df, cut = pl.minute_frame(minute_bars_obj(m), events)
    assert cut == days[4] and df["date"].iloc[0] == pd.Timestamp(days[4] + " 09:35") and len(df) == 2 * 48
    df, cut = pl.minute_frame(minute_bars_obj(m), events[:1])               # 这一段以前的除权不影响
    assert cut is None and len(df) == len(m)
    df, cut = pl.minute_frame(minute_bars_obj(m), [{"date": days[0], "ratio": 0.99, "text": ""}])
    assert cut is None and len(df) == len(m)                                # 第一天就是除权日：整段都是除权以后的价


def test_load_bars_asks_for_final_minute_bars(monkeypatch):
    m = minute_frame(days=6)
    calls: dict = {}

    class Hist:                                                             # load_bars 用到的那几项
        df = frame(7)
        quality, note, exhausted, degraded = "total_return", "", False, False
        events = [{"date": days_of(m)[3], "ratio": 0.99, "text": "派息"}]

    def fake_minutes(sym, period, count=None, final_only=False, now=None):
        calls.update(period=period, final_only=final_only)
        return minute_bars_obj(m, period=period, dropped=1)

    monkeypatch.setattr(pl.ds, "get_history", lambda sym, start=None, **kw: Hist)
    monkeypatch.setattr(pl.ds, "get_minute_bars", fake_minutes)
    monkeypatch.setattr(pl.ds, "get_quote", lambda sym: {"name": "测试股", "lot_size": 100})
    b = pl.load_bars("600519.SH", "15m", now=datetime(2026, 12, 1, 10, 0, tzinfo=MARKET_TZ["CN"]))
    assert calls == {"period": 15, "final_only": True}                     # 只要定下来的
    assert b.intraday and b.unit == "15 分钟" and b.dropped_bars == 1 and b.cut_from == Hist.events[0]["date"]
    assert b.df["date"].iloc[0].strftime("%Y-%m-%d") == b.cut_from and len(b.df) == 3 * 48
    assert len(b.daily) > 1000 and not b.dropped_day and not b.dropped_period    # 日 K 照旧给三个自有策略用
    notes = pl.intraday_notes(b)
    assert any("最后 1 根 15 分钟 K 还没定下来" in n for n in notes)
    assert any(f"{b.cut_from} 有除权除息" in n for n in notes)


# ------------------------------------------------------------------ 分析 ----

def test_analysis_on_5_minute_bars():
    b = bars_of("600519")
    r = pl.analyze("600519", timeframe="5m", bars=b, save=False, stance="extreme")
    as_of = r["as_of"]
    assert r["timeframe"] == "5m" and as_of == b.df["date"].iloc[-1].strftime("%Y-%m-%d %H:%M")
    assert r["diagnosis"]["as_of"] == datetime.strptime(as_of, "%Y-%m-%d %H:%M").replace(
        tzinfo=MARKET_TZ["CN"]).isoformat()
    wd = "一二三四五六日"[datetime.strptime(as_of[:10], "%Y-%m-%d").weekday()]
    assert r["notes"][0] == f"截至 {as_of[:10]}（周{wd}）{as_of[11:]} 走完的那根 5 分钟 K"
    assert any(n.startswith("分钟周期只取得到最近一段") and "576 根 5 分钟 K" in n for n in r["notes"])
    assert any("A 股当天买的当天不能卖" in n for n in r["notes"])
    assert all(re.fullmatch(r"ev_\d{12}_\d{3}", e["evidence_id"]) for e in r["evidence"])
    assert re.fullmatch(r"diag_600519\.SH_5m_\d{4}-\d{2}-\d{2}_\d{4}", r["decision"]["diagnosis_ref"])
    assert any(lv["label"].startswith("5 分钟级别") for lv in r["levels"])
    core = [e for e in r["evidence"] if e["kind"] != "pattern_stat"]
    assert core and all("日 K" in e["data_source"] for e in core)          # 三个自有策略照旧用日 K
    info = r["intraday"]                                                    # 页面画分钟 K 线图、写说明用的几样
    assert info["period"] == 5 and info["last"] == as_of and info["bars"] == 576 and len(info["first"]) == 16
    assert info["approx"] is False and info["cut_from"] is None and info["dropped_bars"] == 0
    assert info["pool_note"] == texts.INTRADAY_POOL_NOTE
    _no_recommending(json.dumps(r, ensure_ascii=False))
    _no_recommending(json.dumps(pa_api.brief(r), ensure_ascii=False))


def test_daily_results_have_no_intraday_block():
    r = pl.analyze("600519", timeframe="1d", bars=bars_for(frame()), save=False)
    assert r["intraday"] is None
    asked: list = []
    ev = pl.evidence_for("600519", timeframe="5m", bars=bars_of("600519"), pool_lookup=lambda **kw: asked.append(kw))
    assert ev["intraday"]["period"] == 5 and texts.INTRADAY_POOL_NOTE in ev["notes"] and asked == []   # 分钟周期不去问股票池


@pytest.mark.parametrize("code", ["00700.HK", "AAPL"])
def test_minute_pattern_stats_are_single_and_not_annualized(code):
    asked: list = []

    def lookup(**kw):
        asked.append(kw)
        return None, None

    r = pl.analyze(code, timeframe="5m", bars=bars_of(code), save=False, stance="extreme", pool_lookup=lookup)
    pats = [e for e in r["evidence"] if e["kind"] == "pattern_stat"]
    assert [p["symbol_scope"] for p in pats] == ["single"] and not asked    # 股票池统计只有日线：不去问
    assert texts.INTRADAY_POOL_NOTE in r["notes"]
    p = pats[0]
    assert p["annualized_pct"] == 0.0 and p["detail"]["annualized"] == stats.INTRADAY_NO_ANNUAL
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", p["detail"]["window"]["start"])
    assert "不复权" in p["data_source"] and ("合成" in p["data_source"]) is (code == "00700.HK")
    assert not any("当天买的当天不能卖" in n for n in r["notes"])           # 港股、美股是 T+0
    assert any("由每分钟的价格合成" in n for n in r["notes"]) is (code == "00700.HK")
    ev = pl.evidence_for(code, timeframe="5m", bars=bars_of(code), pool_lookup=lookup)
    assert ev["notes"][0].startswith("截至 ") and "走完的那根 5 分钟 K" in ev["notes"][0] and not asked
    _no_recommending(json.dumps([r, ev], ensure_ascii=False))


def test_too_few_bars_says_to_try_a_shorter_timeframe():
    b = minute_bars_for(minute_frame(market="HK", period=60, days=5), "00700.HK", "60m")   # 港股只有最近 5 天
    with pytest.raises(pl.PaError, match="换短一点的周期"):
        pl.analyze("00700.HK", timeframe="60m", bars=b, save=False)


# ----------------------------------------------------------- 撮合：T+1 ----

def test_t_plus_1_on_minute_bars_waits_for_the_next_trading_day():
    # 第 1 根开盘成交；第 2 根（同一天）跌破止损；第 3 根是第二天的第一根
    o = np.array([10.0, 10.0, 9.9, 9.6, 9.5])
    h = np.array([10.1, 10.1, 10.0, 9.8, 9.6])
    lo = np.array([9.9, 9.9, 9.4, 9.5, 9.3])
    c = np.array([10.0, 10.0, 9.6, 9.7, 9.4])
    days = np.array([0, 0, 0, 1, 1])
    kw = dict(direction="long", order_type="market", entry=10.0, stop=9.5, take_profit=11.0)
    t0 = stats.simulate(o, h, lo, c, 1, 4, t_plus_1=False, **kw)                 # 港股、美股：当天就能止损
    assert (t0.status, t0.exit_idx, t0.exit_price) == ("stopped", 2, 9.5)
    daily = stats.simulate(o, h, lo, c, 1, 4, t_plus_1=True, **kw)              # 日线的规则：只跳过成交那一根
    assert (daily.status, daily.exit_idx) == ("stopped", 2)
    t1 = stats.simulate(o, h, lo, c, 1, 4, t_plus_1=True, days=days, **kw)     # A 股分钟线：等到第二天
    assert (t1.status, t1.exit_idx, t1.exit_price) == ("stopped", 3, 9.5)
    still = stats.simulate(o, h, lo, c, 1, 2, t_plus_1=True, days=days, **kw)  # 数据只到当天：还拿着
    assert still.status == "triggered" and still.exit_idx is None
    exp = stats.simulate(o, h, lo, c, 1, 4, t_plus_1=True, days=days, hold_bars=1, direction="long",
                         order_type="market", entry=10.0, stop=9.0, take_profit=11.0)
    assert (exp.status, exp.exit_idx, exp.exit_kind, exp.exit_price) == ("expired", 3, "time", 9.7)   # 到期推到第二天第一根


def test_scan_never_sells_a_shares_on_the_day_they_were_bought():
    feats = KlineFeatures(minute_frame(days=20, seed=5), "5 分钟")
    st = get_stance("extreme")
    cn = stats.scan_trades(feats, "long", st, 0.01, 1.0, default_rules(parse_symbol("600519")))
    assert cn.trades, "合成行情上要有成交了的样本"
    assert all(feats.day_index[t.exit_idx] > feats.day_index[t.fill_idx] for t in cn.trades)
    us = stats.scan_trades(feats, "long", st, 0.01, 1.0, default_rules(parse_symbol("AAPL")))
    assert any(feats.day_index[t.exit_idx] == feats.day_index[t.fill_idx] for t in us.trades)   # T+0 当天就能出


# ------------------------------------------------------- 跟踪、预测、记录 ----

def test_tracking_minute_plans_uses_the_same_labels():
    m = minute_frame(days=6)
    labels, _ = bar_labels(m["date"])
    i = 100
    close = float(m["close"].iloc[i])
    plan = {"direction": "long", "order_type": "market", "entry": close, "stop_loss": round(close * 0.995, 2),
            "take_profit": round(close * 1.005, 2)}
    ref = track_mod.make_ref(labels[i], close, plan, True, "5m", 0.01)
    out = track_mod.track(ref, m)
    assert out["bars_since"] == len(m) - 1 - i and out["entry_date"] == labels[i + 1]
    assert out["exit"] is not None and out["exit"]["date"][:10] > out["entry_date"][:10]     # A 股：成交当天不出场
    assert any("成交那天剩下的几根" in n for n in out["notes"])
    same_day = track_mod.track({**ref, "t_plus_1": False}, m)                                  # T+0 可以当天出
    assert same_day["exit"]["date"][:10] == same_day["entry_date"][:10]
    gone = track_mod.track({**ref, "date": "2026-11-01 10:00"}, m)
    assert gone["status"] == "unknown" and "分钟 K 线只取得到最近一段" in gone["notes"][0]


def test_minute_predictions_are_recorded_and_checked(tmp_path):
    store = PaStore(tmp_path / "pa.db")
    m = minute_frame(days=10)
    r1 = pl.analyze("600519", timeframe="5m", bars=minute_bars_for(m.iloc[:-30], "600519", "5m"), store=store,
                    stance="extreme")
    r2 = pl.analyze("600519", timeframe="5m", bars=minute_bars_for(m, "600519", "5m"), store=store, stance="extreme")
    assert r2["previous"]["as_of"] == r1["as_of"] and store.get_run(r1["record_id"])["as_of"] == r1["as_of"]
    ps = pl.prediction_stats(store, "600519.SH", "5m")
    assert ps["recorded"] == 4 and ps["next_bar"]["resolved"] == 1 and ps["next_phase"]["resolved"] == 1
    assert pl.prediction_stats(store, "600519.SH", "1d")["recorded"] == 0    # 各周期分开记
    store.close()


def test_minute_predictions_that_scrolled_out_cannot_be_checked(tmp_path):
    """分析的那根滚出能取到的那一段以后，那几条预测再也对不了答案：数出来写明，不说"再分析一次会补上"。"""
    store = PaStore(tmp_path / "pa.db")
    m = minute_frame(days=10)
    early = minute_bars_for(m.iloc[:120], "600519", "5m")
    r = pl.analyze("600519", timeframe="5m", bars=early, store=store, stance="extreme")
    later = KlineFeatures(m.iloc[200:].reset_index(drop=True), "5 分钟")      # 现在取得到的那一段从第 200 根起
    assert later.dates[0] > r["as_of"]
    pl.resolve_predictions(store, "600519.SH", "5m", later)
    assert pl.unresolvable_predictions(store, "600519.SH", "5m", later) == 2      # 下一根、下一段各一条
    ps = pl.prediction_stats(store, "600519.SH", "5m", unresolvable=2)
    assert ps["unresolvable"] == 2 and ps["next_bar"]["resolved"] == 0
    assert any(n.startswith("2 条分钟周期的预测核对不了") for n in ps["notes"])
    assert any("滚出去以后就核对不了" in n for n in ps["notes"])
    assert not any("还没到对答案的时候" in n for n in ps["notes"])               # 两条都对不了答案：不再说"还都没到时候"
    some = pl.prediction_stats(store, "600519.SH", "5m", unresolvable=1)           # 一条对不了、一条还能等
    assert "其余 1 条还没到对答案的时候" in some["notes"]
    assert "记下的预测还都没到对答案的时候" in pl.prediction_stats(store, "600519.SH", "5m", unresolvable=0)["notes"]
    # AI 模式下模型给的预测分开数：不算进按历史数的那 2 条，另记在 ai 里
    store.save_prediction(symbol="600519.SH", timeframe="5m", as_of=r["as_of"], kind="next_bar", method="ai", horizon=1,
                          unpredictable=False, predicted="up", probabilities={"up": 0.6, "down": 0.4},
                          base_rate={"up": 0.5, "down": 0.5})
    assert pl.unresolvable_predictions(store, "600519.SH", "5m", later) == 2
    assert pl.unresolvable_predictions(store, "600519.SH", "5m", later, method="ai") == 1
    both = pl.prediction_stats(store, "600519.SH", "5m", unresolvable=2, unresolvable_ai=1)
    assert both["recorded"] == 2 and both["ai"]["recorded"] == 1 and both["ai"]["unresolvable"] == 1
    assert any("另有 1 条核对不了" in n for n in both["notes"])
    assert pl.unresolvable_predictions(store, "600519.SH", "1d", later) == 0     # 日线找不到不算这一种
    assert pl.prediction_stats(store)["unresolvable"] is None                     # 不带 symbol 查时没数
    store.close()


def test_ai_prompt_table_for_minute_bars():
    rows = [{"date": "2026-12-08 10:35", "open": "1", "high": "2", "low": "0.5", "close": "1.5", "vol_ratio": "1.00"}]
    t = prompts._bar_table(rows, "5 分钟", True)
    assert t.startswith("最近 1 根 5 分钟 K（已经定下来的、不复权价，时间是这根走完的时刻") and "| 时间 |" in t
    daily = prompts._bar_table(rows, "日")
    assert daily.startswith("最近 1 根日 K（已经定下来的、前复权价") and "| 日期 |" in daily


# ------------------------------------------------------------- 接口、工具 ----

def test_meta_and_tools_offer_minute_timeframes():
    m = texts.meta(False)
    assert [t["id"] for t in m["timeframes"]] == ["1d", "1w", "1M"]          # 页面接好分钟 K 线图以前先不显示
    assert [t["id"] for t in m["intraday_timeframes"]] == list(pl.INTRADAY) and m["intraday_note"] == texts.INTRADAY_NOTE
    assert texts.INTRADAY_NOTE in m["limits"]
    for spec in pa_api.TOOLS:
        assert spec["input_schema"]["properties"]["timeframe"]["enum"] == list(pl.TIMEFRAME_IDS)


def test_api_runs_minute_analysis(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from stockagent.config import Settings
    from stockagent.server.app import create_app

    def fake_load(symbol, timeframe, now=None):
        if str(symbol).startswith("00700"):
            return minute_bars_for(minute_frame(market="HK", period=60, days=5), "00700.HK", timeframe)
        return bars_of("AAPL", timeframe)

    monkeypatch.setattr(pl, "load_bars", fake_load)
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path / "data", agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=False)
    with TestClient(create_app(settings), base_url="http://localhost:8000", client=("127.0.0.1", 50000),
                    headers={"X-Requested-With": "stockagent"}) as c:
        r = c.post("/api/pa/analyze", json={"symbol": "AAPL", "timeframe": "15min", "stance": "extreme"})
        assert r.status_code == 200, r.text
        r = r.json()
        assert r["timeframe"] == "15m" and len(r["as_of"]) == 16 and r["record_id"]
        tr = c.get(f"/api/pa/runs/{r['record_id']}/track").json()
        assert "status" in tr
        ps = c.get("/api/pa/predictions/stats", params={"symbol": "AAPL", "timeframe": "15m"}).json()
        assert ps["recorded"] == 2 and ps["timeframe"] == "15m"
        ev = c.get("/api/evidence", params={"symbol": "AAPL", "timeframe": "30m"}).json()
        assert ev["timeframe"] == "30m"
        bad = c.post("/api/pa/analyze", json={"symbol": "00700.HK", "timeframe": "60m"})
        assert bad.status_code == 400 and "换短一点的周期" in bad.text
