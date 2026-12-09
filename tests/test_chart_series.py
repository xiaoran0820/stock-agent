"""图表取数（stockagent/server/chart/series.py）和其余功能（extras.py）：一张图的列式数据、指标的预热和对齐、
砖形图的横轴、公式、导出、对比、图上的标记、条件扫描、盘口、分时成交分布、区间成交量分布。数据层换成替身，不联网。"""

from __future__ import annotations

import json
from datetime import datetime
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from stockagent.data import service as ds
from stockagent.data.http import DataError
from stockagent.markets import MARKET_TZ
from stockagent.server.chart import alerts as al
from stockagent.server.chart import bars
from stockagent.server.chart import extras
from stockagent.server.chart import library as lib
from stockagent.server.chart import series
from stockagent.server.chart import store as cs
from stockagent.server.chart.library import ChartError
from stockagent.server.quant import signals as signals_mod
from stockagent.server.quant import strategies as strat

from .conftest import make_frame

CN = MARKET_TZ["CN"]
N = 300
AFTER = datetime(2025, 3, 1, 16, 0, tzinfo=CN)          # 替身行情的最后一天之后，没有还没走完的那根


def closes(n=N, phase=0.0):
    i = np.arange(n)
    return 20 + 3 * np.sin(i / 9 + phase) + i * 0.01


@pytest.fixture
def market(monkeypatch):
    """每只股票一份日 K：2024-01-02 起 300 个工作日；600000 有一次除权。"""
    data = {}

    def frame(code):
        if code not in data:
            phase = {"600000": 0.0, "000001": 1.0, "600519": 2.0}.get(code, 0.5)
            df = make_frame(closes(phase=phase), start="2024-01-02")
            df["high"] = df["close"] * 1.01
            df["low"] = df["close"] * 0.99
            df["volume"] = 1e6 + np.arange(N) * 10
            data[code] = df
        return data[code]

    def fake_history(sym, start=None, end=None, **kw):
        if sym.code == "999999":
            raise DataError("取不到")
        ev = [{"date": "2024-06-03", "ratio": 1.02, "text": "10 派 4"}] if sym.code == "600000" else []
        return SimpleNamespace(df=frame(sym.code), quality="vendor", note="", events=ev, degraded=False)

    monkeypatch.setattr(ds, "get_history", fake_history)
    monkeypatch.setattr(ds, "get_quote", lambda sym: {"name": f"名{sym.code}"})
    return SimpleNamespace(frame=frame)


@pytest.fixture
def store(tmp_path):
    st = cs.ChartStore(tmp_path / "chart.db")
    yield st
    st.close()


# ------------------------------------------------------------------ 一张图 ----

def test_build_candles_with_indicators(market):
    req = {"symbol": "600000.SH", "count": 120, "indicators": [{"uid": "a", "id": "ma", "params": {"n1": 5}},
                                                              {"uid": "b", "id": "macd"},
                                                              {"uid": "c", "id": "nope"}]}
    out = series.build(req, now=AFTER)
    assert out["symbol"] == "600000.SH" and out["name"] == "名600000" and out["time_axis"] == "time"
    b = out["bars"]
    assert len(b["t"]) == len(b["c"]) == len(b["v"]) == 120 and b["d"][-1] == "2025-02-24"
    assert b["t"] == sorted(b["t"]) and not out["forming"]
    full = market.frame("600000")
    assert b["c"][-1] == pytest.approx(round(full["close"].iloc[-1], 4))
    ma, macd, bad = out["indicators"]
    assert ma["id"] == "ma" and ma["placement"] == "price" and len(ma["outputs"][0]["values"]) == 120
    expect = full["close"].rolling(5).mean().iloc[-120:].round(6).tolist()
    assert ma["outputs"][0]["values"] == pytest.approx(expect)
    # MACD 有预热：显示的第一根已经有值，和用整段算的一样
    whole = lib.compute("macd", None, full)["outputs"]
    first = macd["outputs"][0]
    assert first["values"][0] is not None
    assert first["values"][-1] == pytest.approx(round(whole[first["key"]][-1], 6))
    assert bad == {"uid": "c", "error": "没有这个指标：nope"}


def test_build_rejects_bad_type_and_too_many(market):
    with pytest.raises(ChartError):
        series.build({"symbol": "600000.SH", "chart_type": "pie"}, now=AFTER)
    with pytest.raises(ChartError):
        series.build({"symbol": "600000.SH", "indicators": [{"id": "ma"}] * 25}, now=AFTER)


def test_build_renko_uses_index_axis(market):
    out = series.build({"symbol": "600000.SH", "count": 200, "chart_type": "renko",
                        "chart_options": {"box": 0.5}, "indicators": [{"uid": "m", "id": "ma"}, {"uid": "v", "id": "obv"}]},
                       now=AFTER)
    b = out["bars"]
    assert out["time_axis"] == "index" and len(b["t"]) > 5
    assert b["t"] == [(i + 1) * 86400 for i in range(len(b["t"]))]
    assert set(b["dir"]) <= {1, -1} and all(v is None for v in b["v"])
    assert all(abs(abs(c - o) - 0.5) < 1e-6 for o, c in zip(b["o"], b["c"]))
    assert out["box"]["size"] == 0.5
    ma, obv = out["indicators"]
    assert len(ma["outputs"][0]["values"]) == len(b["t"])
    assert "error" in obv                                       # 砖形图没有成交量


def test_build_heikin_ashi_keeps_real_close(market):
    out = series.build({"symbol": "600000.SH", "count": 30, "chart_type": "heikin_ashi"}, now=AFTER)
    full = market.frame("600000")
    raw = full["close"].iloc[-30:].round(4).tolist()
    assert out["bars"]["raw_c"] == pytest.approx(raw)
    ha = full[["open", "high", "low", "close"]].mean(axis=1).iloc[-30:].round(4).tolist()       # 平均 K 线的收 = 四价平均
    assert out["bars"]["c"] == pytest.approx(ha) and out["bars"]["o"] != pytest.approx(full["open"].iloc[-30:].tolist())
    assert any("平均 K 线" in n for n in out["notes"])


def test_build_formula_by_code_and_saved_id(market, store):
    code = "D: C-MA(C,N);\nZ: 0, DOTLINE;"
    saved = store.save_formula("离均差", {"code": code, "params": {"N": 10}})
    out = series.build({"symbol": "600000.SH", "count": 40, "indicators": [
        {"uid": "f1", "code": code, "params": {"N": 10}, "name": "临时"},
        {"uid": "f2", "formula_id": saved["id"]},
        {"uid": "f3", "formula_id": "gone"}]}, store, now=AFTER)
    a, b, gone = out["indicators"]
    assert a["kind"] == "formula" and a["name"] == "临时" and [o["label"] for o in a["outputs"]] == ["D", "Z"]
    assert a["outputs"][1]["style"] == "dash" and a["outputs"][0]["color"] == "c1"
    full = market.frame("600000")["close"]
    expect = (full - full.rolling(10).mean()).iloc[-40:].round(6).tolist()
    assert a["outputs"][0]["values"] == pytest.approx(expect)
    assert b["name"] == "离均差" and b["outputs"][0]["values"] == a["outputs"][0]["values"]
    assert "不在了" in gone["error"]


def test_replay_cuts_and_reports_next(market):
    out = series.build({"symbol": "600000.SH", "count": 50, "until": "2024-06-28",
                        "indicators": [{"uid": "r", "id": "rsi"}]}, now=AFTER)
    assert out["bars"]["d"][-1] == "2024-06-28" and out["replay"]["next"] == "2024-07-01"
    assert out["replay"]["total"] == N
    full_dates = market.frame("600000")["date"]
    assert out["replay"]["left"] == int((full_dates > "2024-06-28").sum())
    full = market.frame("600000")
    cut = full[full["date"] <= "2024-06-28"]
    rsi = lib.compute("rsi", None, cut)["outputs"]
    key = out["indicators"][0]["outputs"][0]["key"]
    assert out["indicators"][0]["outputs"][0]["values"][-1] == pytest.approx(round(rsi[key][-1], 6))


def test_frame_for_drops_forming_bar(market):
    during = datetime(2025, 2, 24, 10, 30, tzinfo=CN)       # 最后一天的盘中
    b, df, entries = series.frame_for({"symbol": "600000.SH", "count": 20}, now=during)
    assert b.forming and df["date"].iloc[-1] == pd.Timestamp("2025-02-21") and entries == []


# ------------------------------------------------------------------ 导出 ----

def test_export_csv_and_json(market, store):
    req = {"symbol": "600000.SH", "count": 30, "indicators": [{"uid": "m", "id": "ma", "params": {"n1": 5}}]}
    name, body, media = extras.export(req, "csv", store, now=AFTER)
    assert name == "600000.SH_day_qfq_20250224.csv" and media.startswith("text/csv")
    text = body.decode("utf-8")
    assert text.startswith("﻿")
    lines = text.lstrip("﻿").strip().splitlines()
    assert lines[0].startswith("date,open,high,low,close,volume,MA_") and len(lines) == 31
    assert lines[-1].startswith("2025-02-24,")
    name, body, media = extras.export(req, "json", store, now=AFTER)
    doc = json.loads(body)
    assert doc["columns"][:2] == ["date", "open"] and len(doc["rows"]) == 30 and "定下来" in doc["note"]
    with pytest.raises(extras.ParquetMissing, match="pyarrow"):          # 测试的环境里没有 pyarrow（test_chart_export.py）
        extras.export(req, "parquet", store, now=AFTER)
    with pytest.raises(ChartError, match="CSV、JSON 或 Parquet"):
        extras.export(req, "xlsx", store, now=AFTER)


# ------------------------------------------------------------------ 对比 ----

def test_compare_aligns_to_main_dates(market):
    out = extras.compare({"symbol": "600000.SH", "count": 40, "symbols": ["000001.SZ", "999999.SH"]}, now=AFTER)
    assert len(out["t"]) == 40 and len(out["series"]) == 1
    other = market.frame("000001")["close"].iloc[-40:].round(4).tolist()
    assert out["series"][0]["symbol"] == "000001.SZ" and out["series"][0]["close"] == pytest.approx(other)
    assert out["errors"][0]["symbol"] == "999999.SH"
    with pytest.raises(ChartError):
        extras.compare({"symbol": "600000.SH", "symbols": ["000001.SZ"] * 6}, now=AFTER)


# ------------------------------------------------------------------ 标记 ----

def test_markers_dividend_and_notes(market, store):
    store.save_note("600000.SH", "2024-06-01", "周六写的")         # 周六 → 落在下一个交易日
    out = extras.markers("600000.SH", "day", ["dividend", "note"], store, count=200, now=AFTER)
    kinds = {x["kind"]: x for x in out["items"]}
    assert kinds["dividend"]["t"] == "2024-06-03" and "10 派 4" in kinds["dividend"]["text"]
    assert kinds["note"]["t"] == "2024-06-03" and kinds["note"]["date"] == "2024-06-01"


def test_markers_signals_follow_strategy_rules(market):
    out = extras.markers("600000.SH", "day", ["signal"], None, "ma_cross", {"fast": 5, "slow": 20}, count=200,
                         now=AFTER)
    sig = out["items"]
    assert sig and all(x["kind"] == "signal" for x in sig)
    assert signals_mod.DISCLAIMER in out["notes"] and signals_mod.SIGNAL_DAY_NOTE in out["notes"]
    # 和直接用规则算的仓位变化一致
    p = strat.normalize_params("ma_cross", {"fast": 5, "slow": 20})
    warm = strat.warmup_bars("ma_cross", p)
    full = market.frame("600000")
    df = full.iloc[-(200 + warm):].reset_index(drop=True)
    target = strat.compute_target("ma_cross", p, df, warm)
    changes = [df["date"].iloc[i].strftime("%Y-%m-%d") for i in range(warm, len(df)) if target[i] != target[i - 1]]
    assert [x["t"] for x in sig] == changes
    assert all(x["text"].startswith("按规则转为") for x in sig)
    for word in ("建议", "推荐", "目标价"):
        assert all(word not in x["text"] for x in sig)
    no = extras.markers("600000.SH", "day", ["signal"], None, "buy_hold", count=50, now=AFTER)
    assert no["items"] == [] and no["notes"] == [signals_mod.NO_SIGNAL["buy_hold"]]
    with pytest.raises(ChartError):
        extras.markers("600000.SH", "day", ["signal"], None, "nope", count=50, now=AFTER)


def test_markers_earnings_cn_us_hk(market, monkeypatch):
    from stockagent.data import eastmoney, nasdaq
    extras._cache.clear()
    calls = []

    def fake_for_codes(codes, start, end):
        calls.append(codes)
        return {"dividends": [], "lockups": [{"date": "2024-09-02", "ratio_pct": 1.5}],
                "appointments": [{"report": "2024年中报", "date": "2024-08-28", "actual_date": "2024-08-30"}]}
    monkeypatch.setattr(eastmoney, "for_codes", fake_for_codes)
    out = extras.markers("600000.SH", "day", ["earnings", "lockup"], None, count=200, now=AFTER)
    texts = {x["kind"]: x for x in out["items"]}
    assert texts["earnings"]["t"] == "2024-08-30" and "披露" in texts["earnings"]["text"]
    assert texts["lockup"]["t"] == "2024-09-02" and "1.50%" in texts["lockup"]["text"]
    extras.markers("600000.SH", "day", ["earnings"], None, count=200, now=AFTER)
    assert len(calls) == 1                                        # 缓存了

    monkeypatch.setattr(nasdaq, "next_earnings", lambda t: {"ticker": t, "date": "2026-01-29", "time": "盘后",
                                                            "expected": True})
    us = extras.markers("AAPL", "day", ["earnings"], None, count=50, now=AFTER)
    assert us["items"][0]["future"] and "2026-01-29" in us["items"][0]["text"]
    hk = extras.markers("00700.HK", "day", ["earnings"], None, count=50, now=AFTER)
    assert hk["items"] == [] and "港股" in hk["notes"][0]


# ------------------------------------------------------------------ 条件扫描 ----

def test_scan_watchlist_on_last_completed_bar(market, store):
    wl = [{"symbol": "600000.SH", "name": "甲"}, {"symbol": "000001.SZ", "name": "乙"},
          {"symbol": "999999.SH", "name": "坏"}]
    req = {"conditions": [{"left": {"kind": "price"}, "op": "greater",
                           "right": {"kind": "indicator", "id": "ma", "params": {"n1": 20}}}]}
    out = extras.scan(req, wl, store, al.Feed(), now=AFTER)
    assert out["total"] == 2 and out["errors"][0]["symbol"] == "999999.SH"
    for row in out["rows"]:
        df = market.frame(row["symbol"][:6])
        expect = df["close"].iloc[-1] > df["close"].rolling(20).mean().iloc[-1]
        assert row["ok"] == bool(expect) and row["bar"] == "2025-02-24"
    assert out["matched"] == sum(r["ok"] for r in out["rows"])
    assert "不是推荐" in out["note"] and out["conditions"] == ["价格 大于 MA20"]
    with pytest.raises(ChartError, match="画的线"):
        extras.scan({"conditions": [{"left": {"kind": "price"}, "op": "greater",
                                     "right": {"kind": "drawing", "id": "x"}}]}, wl, store, al.Feed(), now=AFTER)
    many = extras.scan({"symbols": [f"60{i:04d}.SH" for i in range(35)], "conditions": req["conditions"]},
                       [], store, al.Feed(), now=AFTER)
    assert len(many["skipped"]) == 5 and many["total"] == 30


# ------------------------------------------------------------------ 盘口 ----

def quote_body(code="600000", bid_vol=100):
    f = ["1", "浦发银行", code, "10.50", "10.40", "10.45", "123456", "60000", "63456"]
    for k in range(5):
        f += [f"{10.49 - k * 0.01:.2f}", str(bid_vol * (k + 1))]
    for k in range(5):
        f += [f"{10.50 + k * 0.01:.2f}", str(110 * (k + 1))]
    return "~".join(f + ["0"] * 30)


def test_parse_book_units():
    sym = ds.resolve("600000.SH")
    book = extras.parse_book(quote_body(), sym)
    assert [b["price"] for b in book["bids"]] == [10.49, 10.48, 10.47, 10.46, 10.45]
    assert book["bids"][0]["volume"] == 100 * 100 and book["asks"][0] == {"price": 10.5, "volume": 110 * 100}
    assert book["outer"] == 60000 * 100 and book["inner"] == 63456 * 100
    star = extras.parse_book(quote_body("688981"), ds.resolve("688981.SH"))
    assert star["bids"][0]["volume"] == 100                       # 科创板本来就是股
    with pytest.raises(ChartError):
        extras.parse_book("1~2~3", sym)


def test_orderbook_cn_and_other_markets(monkeypatch):
    seen = []

    def fake_get(url, **kw):
        seen.append(url)
        return SimpleNamespace(text=f'v_sh600000="{quote_body()}";\n')
    monkeypatch.setattr(extras.http, "get", fake_get)
    out = extras.orderbook("600000.SH")
    assert out["levels"] == 5 and seen == ["https://qt.gtimg.cn/q=sh600000"]
    assert out["outer_pct"] == pytest.approx(round(60000 / 123456 * 100, 2)) and "不是逐笔" in out["note"]
    hk = extras.orderbook("00700.HK")
    assert hk["levels"] == 0 and len(seen) == 1


def test_minute_distribution(monkeypatch):
    pts = [{"time": "0930", "price": 10.0, "volume": 100.0}, {"time": "0931", "price": 10.2, "volume": 300.0},
           {"time": "0932", "price": 10.1, "volume": 350.0}, {"time": "0933", "price": 10.1, "volume": 400.0}]
    monkeypatch.setattr(ds, "get_minute", lambda s: {"date": "20250224", "points": pts})
    out = extras.minute_distribution("600000.SH", step=0.1)
    rows = {r["price"]: r for r in out["rows"]}
    assert rows[10.0]["volume"] == 100 and rows[10.2] == {"price": 10.2, "volume": 200.0, "up": 200.0, "down": 0.0}
    assert rows[10.1]["volume"] == 100 and rows[10.1]["down"] == 50 and rows[10.1]["up"] == 0
    assert "估" in out["note"]


def test_profile_range(market):
    out = extras.profile({"symbol": "600000.SH", "from": "2024-03-01", "to": "2024-03-29", "rows": 10}, now=AFTER)
    full = market.frame("600000")
    part = full[(full["date"] >= "2024-03-01") & (full["date"] <= "2024-03-29")]
    assert sum(r["volume"] for r in out["rows"]) == pytest.approx(part["volume"].sum())
    with pytest.raises(ChartError):
        extras.profile({"symbol": "600000.SH", "from": "2030-01-01", "to": "2030-02-01"}, now=AFTER)
