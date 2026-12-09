"""订单流（server/market/orderflow.py）：分笔、成交、深度的解析，录制（A 股按页补全天、加密货币按编号接着取），
按 K 线聚合，盘口快照，接口。网络全是替身：解析用 2026-12-08 录下的真实返回，录制的流程用照真实格式造的数据。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from stockagent.config import Settings
from stockagent.data import crypto, tencent
from stockagent.data import service as ds
from stockagent.data.http import DataError
from stockagent.markets import CN_TZ
from stockagent.server.app import create_app
from stockagent.server.market import orderflow as of

from .test_market2_fakes import fake_net, no_recommending, sample  # noqa: F401

CSRF = {"X-Requested-With": "stockagent"}
DAY = "2026-12-08"


def cn_dt(day: str, hms: str) -> datetime:
    return datetime.strptime(f"{day} {hms}", "%Y-%m-%d %H:%M:%S").replace(tzinfo=CN_TZ)


def cn_ts(day: str, hms: str) -> float:
    return cn_dt(day, hms).timestamp()


def cn_ms(day: str, hms: str) -> int:
    return int(cn_ts(day, hms) * 1000)


# ------------------------------------------------------------------ 解析（真实返回）----

def test_parse_detail_samples():
    tl = tencent.parse_detail_timeline(sample("tencent_detail_timeline_600519.txt"))
    assert tl["day"] == DAY and len(tl["pages"]) == 62
    assert tl["pages"][0] == ("09:25:00", "09:33:24") and tl["pages"][-1][1] == "15:14:35"
    p0 = tencent.parse_detail_page(sample("tencent_detail_600519_p0.txt"))
    assert p0["page"] == 0 and p0["lot"] == 100 and [r["seq"] for r in p0["rows"]] == list(range(70))
    assert p0["rows"][0] == {"seq": 0, "time": "09:25:00", "price": 1535.0, "volume": 58500.0, "amount": 89797500.0,
                             "side": "sell"}                     # 集合竞价：585 手 × 1535 元 = 成交额
    sides = [r["side"] for r in p0["rows"]]
    assert (sides.count("buy"), sides.count("sell"), sides.count("neutral")) == (30, 26, 14)
    p40 = tencent.parse_detail_page(sample("tencent_detail_600519_p40.txt"))
    assert p40["page"] == 40 and p40["rows"][0]["seq"] == 2800
    star = tencent.parse_detail_page(sample("tencent_detail_688981_p0.txt"))
    assert star["lot"] == 100                                    # 科创板在分笔里也是手（行情、日 K 里是股）
    ratios = sorted(r["amount"] / (r["price"] * r["volume"]) for r in star["rows"] if r["volume"])
    assert ratios[len(ratios) // 2] == pytest.approx(1, rel=0.01)
    assert tencent.parse_detail_page("") == {"page": None, "rows": [], "lot": None}
    assert tencent.parse_detail_timeline("") == {"day": None, "pages": []}
    with pytest.raises(DataError, match="只有 A 股"):
        tencent.detail_timeline(ds.resolve("00700.HK"))


def test_parse_trades_and_depth_samples():
    raw = sample("binance_aggtrades_btc.json")
    trades = crypto.parse_agg_trades(raw)
    assert len(trades) == 300 and [t["id"] for t in trades] == sorted(t["id"] for t in trades)
    assert sum(1 for r in raw if r["m"]) == sum(1 for t in trades if t["side"] == "sell")   # m=true 是主动卖
    assert trades[0] == {"id": 4158532410, "price": 47509.24, "qty": 0.00023, "time": 1796738842123, "side": "buy"}
    d = crypto.parse_depth(sample("binance_depth_btc.json"))
    assert len(d["bids"]) == len(d["asks"]) == 100 and d["bids"][0][0] < d["asks"][0][0]
    assert [b[0] for b in d["bids"]] == sorted((b[0] for b in d["bids"]), reverse=True)
    assert [a[0] for a in d["asks"]] == sorted(a[0] for a in d["asks"])
    with pytest.raises(DataError):
        crypto.parse_agg_trades({"code": -1121, "msg": "Invalid symbol."})
    with pytest.raises(ValueError, match="深度只能取"):
        crypto.depth("BTCUSDT", 7)


def quote_body(code="600519", bid_vol=100):
    f = ["1", "贵州茅台", code, "1530.00", "1535.50", "1535.00", "123456", "60000", "63456"]
    for k in range(5):
        f += [f"{1529.99 - k * 0.01:.2f}", str(bid_vol * (k + 1))]
    for k in range(5):
        f += [f"{1530.00 + k * 0.01:.2f}", str(110 * (k + 1))]
    return "~".join(f + ["0"] * 30)


def test_parse_order_book_units():
    book = tencent.parse_order_book(quote_body(), ds.resolve("600519.SH"))
    assert [b["price"] for b in book["bids"]] == [1529.99, 1529.98, 1529.97, 1529.96, 1529.95]
    assert book["bids"][0]["volume"] == 100 * 100 and book["asks"][0] == {"price": 1530.0, "volume": 110 * 100}
    assert book["outer"] == 60000 * 100 and book["price"] == 1530.0 and book["prev_close"] == 1535.5
    star = tencent.parse_order_book(quote_body("688981"), ds.resolve("688981.SH"))
    assert star["bids"][0]["volume"] == 100                      # 行情里科创板本来就是股


# ------------------------------------------------------------------ 替身 ----

def page_body(page: int, rows: list[tuple]) -> str:
    """照腾讯分笔的格式造一页：rows 是 (序号, 时刻, 价, 手数, 方向)。"""
    parts = [f"{seq}/{t}/{p:.2f}/0.00/{v}/{int(round(p * v * 100))}/{side}" for seq, t, p, v, side in rows]
    return f'v_detail_data_sh600519=[{page},"{"|".join(parts)}"]'


def synth(first_seq: int, n: int, start: str = "09:33:27") -> list[tuple]:
    t0 = datetime.strptime(start, "%H:%M:%S")
    return [(first_seq + i, (t0 + timedelta(seconds=3 * i)).strftime("%H:%M:%S"), 1529.5 + (i % 4) * 0.25, 5 + i % 7,
             "BSM"[i % 3]) for i in range(n)]


class CnFeed:
    """腾讯分笔的替身：第 0 页是真实录下来的，后面的页照格式造。"""

    def __init__(self, net) -> None:
        self.day = DAY
        self.pages = {0: sample("tencent_detail_600519_p0.txt"), 1: page_body(1, synth(70, 30))}
        net.add(lambda u, p: "stock.gtimg.cn/data/index.php" in u and p.get("action") == "timeline",
                lambda u, p: f'v_detail_time_sh600519=[{self.day.replace("-", "")},"'
                             + "|".join(["09:25:00~09:33:24"] * len(self.pages)) + '"]')
        net.add(lambda u, p: "stock.gtimg.cn/data/index.php" in u and p.get("action") == "data",
                lambda u, p: self.pages.get(int(p["p"]), ""))


def stored_ticks(rec, symbol="600519.SH") -> list[dict]:
    return rec.db.all("SELECT * FROM cn_ticks WHERE symbol=? ORDER BY day, seq", (symbol,))


def expected_minute_end(day: str, ts: int) -> str:
    """独立算一遍（只适用于 9:15~11:29 的成交）：每分钟 [hh:mm, hh:mm+1)，9:30 以前的（集合竞价）单独算 9:30 那根。"""
    t = datetime.fromtimestamp(ts, CN_TZ).replace(tzinfo=None)
    if t.strftime("%H:%M:%S") < "09:30:00":
        return f"{day} 09:30"
    return (t.replace(second=0) + timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M")


# ------------------------------------------------------------------ A 股的录制 ----

def test_cn_recording_backfills_the_day_and_keeps_up(tmp_path, fake_net):
    feed = CnFeed(fake_net)
    rec = of.Recorder(of.OrderflowDB(tmp_path / "of.db"))
    assert rec.start("600519.SH", name="贵州茅台")["state"] in ("starting", "waiting")
    t0 = cn_ts(DAY, "09:40:00")
    assert rec.run_once(t0) == ["600519.SH:cn"]
    item = rec.item("600519.SH", t0)
    assert item["rows"] == 100 and item["days"] == 1 and item["state"] == "running" and item["errors"] == []
    assert item["segments"] == [[cn_ms(DAY, "09:15:00"), cn_ms(DAY, "09:34:54")]]
    # 没到 30 秒不取；到点了只取目录和最后一页，新的才存
    n = len(fake_net.calls)
    assert rec.run_once(t0 + 10) == [] and len(fake_net.calls) == n
    feed.pages[1] = page_body(1, synth(70, 40))
    assert rec.run_once(t0 + of.CN_POLL + 1) == ["600519.SH:cn"]
    assert [p.get("p") for _, p in fake_net.calls[n:]] == [None, "1"]
    assert rec.item("600519.SH")["rows"] == 110 and len(stored_ticks(rec)) == 110

    # 1 分钟：和独立算的一根根对上；量不多不少；最后一根没录全
    ticks = stored_ticks(rec)
    out = of.bars(rec, "600519.SH", 1, count=500, levels=True)
    assert out["unit"] == "股" and out["timezone"] == "Asia/Shanghai" and out["recording"] == "running"
    want: dict[str, dict] = {}
    for t in ticks:
        w = want.setdefault(expected_minute_end(DAY, t["ts"]), {"buy": 0.0, "sell": 0.0, "neutral": 0.0, "trades": 0})
        w[t["side"]] += t["volume"]
        w["trades"] += 1
    bars = out["bars"]
    assert [b["end"] for b in bars] == [f"{DAY} 09:{m}" for m in range(30, 37)]
    assert (bars[0]["start"], bars[0]["ts"]) == (f"{DAY} 09:30", int(cn_ts(DAY, "09:30:00")))   # 集合竞价单独一根
    assert (bars[1]["start"], bars[1]["ts"]) == (f"{DAY} 09:30", int(cn_ts(DAY, "09:31:00")))
    assert (bars[0]["sell"], bars[0]["trades"]) == (58500.0, 1) and out["min_step"] == 0.01
    for b in bars:
        w = want[b["end"]]
        assert (b["buy"], b["sell"], b["neutral"], b["trades"]) == (w["buy"], w["sell"], w["neutral"], w["trades"])
        assert b["delta"] == b["buy"] - b["sell"] and b["volume"] == b["buy"] + b["sell"] + b["neutral"]
        lv = b["levels"]
        assert [x[0] for x in lv] == sorted((x[0] for x in lv), reverse=True)
        assert sum(x[1] + x[2] + x[3] for x in lv) == pytest.approx(b["volume"])
        assert b["poc"] == max(lv, key=lambda x: (x[1] + x[2] + x[3], x[0]))[0]
    assert sum(b["volume"] for b in bars) == sum(t["volume"] for t in ticks)
    assert [b["coverage"] for b in bars] == ["full"] * 6 + ["partial"]          # 最后一笔 9:35:24
    assert len(of.bars(rec, "600519.SH", 1, count=2)["bars"]) == 2
    assert [b["end"][-5:] for b in of.bars(rec, "600519.SH", 1, end=int(cn_ts(DAY, "09:33:00")))["bars"]] == \
        ["09:30", "09:31", "09:32", "09:33"]
    assert "levels" not in of.bars(rec, "600519.SH", 1)["bars"][0]
    five = of.bars(rec, "600519.SH", 5)["bars"]
    assert [(b["start"][-5:], b["end"][-5:], b["coverage"]) for b in five] == \
        [("09:30", "09:35", "full"), ("09:35", "09:40", "partial")]
    assert sum(b["volume"] for b in five) == sum(t["volume"] for t in ticks)
    assert of.bars(rec, "600519.SH", 1, step=0.5, levels=True)["step"] == 0.5
    odd = of.bars(rec, "600519.SH", 1, step=0.015)
    assert odd["step"] == 0.02 and "整数倍" in odd["notes"][0]
    day_bar = of.bars(rec, "600519.SH", 1440)["bars"]
    assert len(day_bar) == 1 and day_bar[0]["coverage"] == "partial"

    # 收盘以后：取完最后一页就算这一天录全了，之后只看目录。15:00 以后的分笔不算进各根，单独给
    feed.pages[1] = page_body(1, synth(70, 70))
    feed.pages[2] = page_body(2, [(140, "14:59:57", 1530.0, 3, "B"), (141, "15:00:00", 1530.5, 80, "S"),
                                  (142, "15:05:02", 1530.5, 4, "B"), (143, "15:14:35", 1530.5, 1, "S")])
    t1 = cn_ts(DAY, "15:40:00")
    rec.run_once(t1)
    assert json.loads(rec.db.one("SELECT state FROM recordings")["state"])["complete"]
    assert rec.segments("600519.SH") == [(cn_ms(DAY, "09:15:00"), cn_ms(DAY, "15:30:00"))]
    ticks = stored_ticks(rec)
    assert len(ticks) == 144
    day_bar = of.bars(rec, "600519.SH", 1440)["bars"][0]
    assert day_bar["coverage"] == "full" and day_bar["volume"] == sum(t["volume"] for t in ticks) - 500
    assert day_bar["after_hours"] == {"buy": 400.0, "sell": 100.0, "neutral": 0.0, "volume": 500.0, "trades": 2}
    last = of.bars(rec, "600519.SH", 1, count=1)["bars"][0]
    assert (last["start"][-5:], last["end"][-5:], last["volume"], last["after_hours"]["trades"]) == ("14:59", "15:00", 8300.0, 2)
    assert len(of.bars(rec, "600519.SH", 1, count=500)["bars"]) == 241
    assert rec.item("600519.SH", t1)["state"] == "waiting"
    n = len(fake_net.calls)
    rec.run_once(t1 + of.CN_IDLE + 1)
    assert [p.get("action") for _, p in fake_net.calls[n:]] == ["timeline"]

    # 换了交易日：从第 0 页重新取，另起一段
    feed.day = "2026-12-09"
    rec.run_once(cn_ts("2026-12-09", "09:40:00"))
    item = rec.item("600519.SH")
    assert item["days"] == 2 and item["rows"] == 288 and len(rec.segments("600519.SH")) == 2
    assert item["first_day"] == DAY and item["last_day"] == "2026-12-09"


def test_cn_gap_is_not_stored_and_backs_off(tmp_path, fake_net):
    feed = CnFeed(fake_net)
    feed.pages[1] = page_body(1, synth(71, 29))                  # 第 1 页从 71 起：缺了一笔
    rec = of.Recorder(of.OrderflowDB(tmp_path / "of.db"))
    rec.start("600519.SH")
    t0 = cn_ts(DAY, "09:40:00")
    rec.run_once(t0)
    item = rec.item("600519.SH", t0)
    assert item["rows"] == 70 and item["state"] == "failing"
    assert item["errors"][0]["job"] == "分笔" and "不连续" in item["errors"][0]["message"]
    assert item["segments"] == [[cn_ms(DAY, "09:15:00"), cn_ms(DAY, "09:33:24")]]   # 第 0 页存下的照样记上
    assert rec._due[("600519.SH", "cn")] == t0 + of.CN_POLL * 2
    feed.pages[1] = page_body(1, synth(70, 30))                  # 好了：从第 1 页接着取
    n = len(fake_net.calls)
    rec.run_once(t0 + of.CN_POLL * 2)
    assert [p.get("p") for _, p in fake_net.calls[n:]] == [None, "1"]
    item = rec.item("600519.SH", t0 + of.CN_POLL * 2)
    assert item["rows"] == 100 and item["state"] == "running" and item["errors"] == []


def test_cn_backfill_is_spread_over_polls(tmp_path, fake_net, monkeypatch):
    feed = CnFeed(fake_net)
    for p in range(1, 5):
        feed.pages[p] = page_body(p, synth(70 * p, 70, start=f"09:{33 + 4 * p}:27"))
    monkeypatch.setattr(of, "CN_PAGES_PER_POLL", 2)
    rec = of.Recorder(of.OrderflowDB(tmp_path / "of.db"))
    rec.start("600519.SH")
    t0 = cn_ts(DAY, "11:00:00")
    rec.run_once(t0)
    assert rec.item("600519.SH")["rows"] == 140 and rec._due[("600519.SH", "cn")] == t0 + 2.0
    rec.run_once(t0 + 2)
    rec.run_once(t0 + 4)
    assert rec.item("600519.SH")["rows"] == 350 and rec._due[("600519.SH", "cn")] == t0 + 4 + of.CN_POLL


# ------------------------------------------------------------------ 加密货币的录制 ----

T0 = int(datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc).timestamp() * 1000)


class TradeFeed:
    """币安归集成交、深度的替身：编号连续，每 100 毫秒一笔，价格在四个价位上来回，买卖不均。"""

    def __init__(self, net) -> None:
        self.trades: list[dict] = []
        self.calls = 0
        net.add(lambda u, p: "/aggTrades" in u, self.serve)
        depth = sample("binance_depth_btc.json")
        net.add(lambda u, p: "/depth" in u, lambda u, p: {**depth, "bids": depth["bids"][:int(p["limit"])],
                                                          "asks": depth["asks"][:int(p["limit"])]})

    def add(self, n: int, start_ms: int | None = None) -> None:
        nid = self.trades[-1]["a"] + 1 if self.trades else 5000
        t = start_ms if start_ms is not None else (self.trades[-1]["T"] + 100 if self.trades else T0)
        for i in range(n):
            k = nid + i
            self.trades.append({"a": k, "p": f"{(47500.0, 47500.01, 47510.55, 47549.99)[k % 4]:.2f}",
                                "q": f"{0.001 * (k % 5 + 1):.5f}", "f": k, "l": k, "T": t + 100 * i, "m": k % 3 == 0,
                                "M": True})

    def serve(self, url, params):
        self.calls += 1
        limit = int(params["limit"])
        if "fromId" in params:
            return [t for t in self.trades if t["a"] >= int(params["fromId"])][:limit]
        return self.trades[-limit:]

    def sums(self, first_ms: int, last_ms: int) -> tuple[float, float]:
        rows = [t for t in self.trades if first_ms <= t["T"] <= last_ms]
        return (sum(float(t["q"]) for t in rows if not t["m"]), sum(float(t["q"]) for t in rows if t["m"]))


def test_crypto_recording_continues_by_id(tmp_path, fake_net):
    feed = TradeFeed(fake_net)
    feed.add(1500)                                               # 10:00:00.0 ~ 10:02:29.9
    rec = of.Recorder(of.OrderflowDB(tmp_path / "of.db"))
    rec.start("btcusdt", book=True)
    now = (T0 + 150_500) / 1000
    assert rec.run_once(now) == ["BTCUSDT:trades", "BTCUSDT:book"]
    assert feed.calls == 2                                       # 最近 1000 笔，再接着问一次：没有更多了
    item = rec.item("BTCUSDT", now)
    assert item["trades"] == 1000 and item["books"] == 1 and item["state"] == "running"
    assert rec.segments("BTCUSDT") == [(T0 + 50_000, T0 + 149_900)]
    out = of.bars(rec, "BTCUSDT", 1, end=int(now), levels=True)
    assert [b["coverage"] for b in out["bars"]] == ["partial", "full", "partial"]
    assert out["timezone"] == "UTC" and out["unit"] == "BTC" and out["step"] == 25  # 现价的 0.05%（23.8）往上取整
    assert out["min_step"] == 1                                  # 4.75 万美元：按 1 美元一格记
    b1 = out["bars"][1]
    assert b1["start"] == "2026-12-08 10:01" and b1["open_time"] == T0 + 60_000 and b1["ts"] == (T0 + 120_000) // 1000
    buy, sell = feed.sums(T0 + 60_000, T0 + 119_999)
    assert b1["buy"] == pytest.approx(buy) and b1["sell"] == pytest.approx(sell) and b1["trades"] == 600
    assert b1["delta"] == pytest.approx(buy - sell) and b1["neutral"] == 0
    assert [x[0] for x in b1["levels"]] == [47525.0, 47500.0]
    fine = of.bars(rec, "BTCUSDT", 1, end=int(now), step=0.01, levels=True)
    assert fine["step"] == 1 and "整数倍" in fine["notes"][0] and fine["bars"][1]["levels"][0][0] == 47549.0
    assert rec.db.one("SELECT COUNT(DISTINCT price) AS n FROM crypto_bins")["n"] == 3     # 47500.00 和 47500.01 同一格

    # 3 秒以后接着上次的编号取；取到最新时，"现在往前 2 秒"以内都算看过了
    feed.add(300)                                                # 10:02:30.0 ~ 10:02:59.9
    now2 = (T0 + 182_500) / 1000
    assert rec.run_once(now2) == ["BTCUSDT:trades"]              # 盘口一分钟一次，还没到
    assert rec.segments("BTCUSDT") == [(T0 + 50_000, T0 + 180_500)]
    bars = of.bars(rec, "BTCUSDT", 1, end=int(now2))["bars"]
    assert [b["coverage"] for b in bars] == ["partial", "full", "full", "partial"]
    assert bars[-1]["trades"] == 0 and bars[-1]["poc"] is None
    buy, sell = feed.sums(T0 + 120_000, T0 + 179_999)
    assert bars[2]["buy"] == pytest.approx(buy) and bars[2]["sell"] == pytest.approx(sell)
    five = of.bars(rec, "BTCUSDT", 5, end=int(now2))["bars"]
    assert len(five) == 1 and five[0]["coverage"] == "partial" and five[0]["trades"] == 1300

    # 落后很多（几千笔）：一次最多取 5 页，隔 2 秒接着取，编号一笔不落
    feed.add(6200)
    now3 = (feed.trades[-1]["T"] + 2500) / 1000
    calls = feed.calls
    rec.run_once(now3)
    assert feed.calls - calls == of.CATCHUP_PAGES and rec._due[("BTCUSDT", "trades")] == now3 + 2.0
    rec.run_once(now3 + 2)
    assert rec.item("BTCUSDT")["trades"] == 1000 + 300 + 6200
    assert len(rec.segments("BTCUSDT")) == 1
    snaps = of.books(rec, "BTCUSDT")
    assert snaps["count"] == 2 and len(snaps["items"][0]["bids"]) == of.BOOK_LEVELS
    assert snaps["items"][0]["ts"] < snaps["items"][1]["ts"]
    assert of.books(rec, "BTCUSDT", end=int(now))["count"] == 1

    # 关了半个多小时：不往回补，从最新的另起一段
    feed.add(1000, start_ms=feed.trades[-1]["T"] + 3_600_000)
    later = (feed.trades[-1]["T"] + 1000) / 1000
    rec.run_once(later)
    segs = rec.segments("BTCUSDT")
    assert len(segs) == 2 and segs[1][0] == feed.trades[-1000]["T"]
    gap = of.bars(rec, "BTCUSDT", 60, end=int(later), count=3)["bars"]
    assert [(b["start"][-5:], b["coverage"]) for b in gap] == [("10:00", "partial"), ("11:00", "partial")]  # 没录到的不给


def test_crypto_id_jump_starts_a_new_segment(tmp_path, fake_net):
    feed = TradeFeed(fake_net)
    feed.add(500)
    rec = of.Recorder(of.OrderflowDB(tmp_path / "of.db"))
    rec.start("ETHUSDT", book=False)
    now = (feed.trades[-1]["T"] + 500) / 1000
    assert rec.run_once(now) == ["ETHUSDT:trades"]               # 不存盘口就没有盘口这件事
    feed.add(100)
    del feed.trades[500:510]                                    # 交易所那边少了几个编号
    rec.run_once(now + 10)
    assert len(rec.segments("ETHUSDT")) == 2


# ------------------------------------------------------------------ 管理 ----

def test_recording_limits_and_rules(tmp_path):
    rec = of.Recorder(of.OrderflowDB(tmp_path / "of.db"))
    for i in range(of.MAX_CN):
        rec.start(f"6000{i:02d}.SH")
    with pytest.raises(of.OrderflowError, match="最多录 10 只 A 股"):
        rec.start("000002.SZ")
    rec.start("600000.SH")                                       # 已经在录的再点一次不算新的
    rec.stop("600000.SH")
    assert rec.start("000002.SZ")["running"]                    # 停掉一只就能录别的
    for base in ("BTC", "ETH", "SOL", "XRP", "DOGE"):
        rec.start(f"{base}USDT")
    with pytest.raises(of.OrderflowError, match="最多录 5 个加密货币交易对"):
        rec.start("ADAUSDT")
    assert not rec.start("600001.SH", book=True)["book"]         # A 股不录盘口快照
    for bad, words in (("00700.HK", "港股、美股"), ("AAPL.US", "港股、美股"), ("000001.SH", "指数"),
                       ("USDCUSDT", "USDT"), ("", "代码"), ("x" * 21, "代码")):
        with pytest.raises(of.OrderflowError, match=words):
            of.classify(bad)
    with pytest.raises(of.OrderflowError, match="没有在录"):
        rec.stop("600519.SH")
    with pytest.raises(of.OrderflowError, match="周期只能是"):
        of.bars(rec, "600000.SH", 240)
    with pytest.raises(of.OrderflowError, match="A 股不录盘口快照"):
        of.books(rec, "600000.SH")
    out = of.bars(rec, "600519.SH", 1)
    assert out["bars"] == [] and out["recording"] is None and "还没有录过" in out["notes"][0]
    for text in of.NOTES + [json.dumps(of.bars(rec, "BTCUSDT", 1), ensure_ascii=False)]:
        no_recommending(text)
    assert "没有下单功能" in "".join(of.NOTES)


def test_minute_assignment_rules():
    def key(hms, period=1):
        k = of._cn_key(cn_dt(DAY, hms).replace(tzinfo=None), period)
        return k if k == of.AFTER else k.strftime("%H:%M")
    times = ("09:15:03", "09:25:00", "09:30:00", "09:30:59", "09:31:00", "11:29:59", "11:30:00", "11:30:03",
             "12:59:59", "13:00:00", "14:59:59", "15:00:00", "15:00:59", "15:01:00", "15:14:35")
    assert [key(x) for x in times] == ["09:30", "09:30", "09:31", "09:31", "09:32", "11:30", "11:30", "11:30",
                                       "11:30", "13:01", "15:00", "15:00", "15:00", "after", "after"]
    assert [key(x, 5) for x in times] == ["09:35", "09:35", "09:35", "09:35", "09:35", "11:30", "11:30", "11:30",
                                          "11:30", "13:05", "15:00", "15:00", "15:00", "after", "after"]
    assert {key(x, 1440) for x in times[:-2]} == {"15:00"} and key("15:14:35", 1440) == "after"
    grid = of._cn_grid(DAY, 30)
    assert len(grid) == 8 and grid[3][1].strftime("%H:%M") == "11:30" and grid[4][0].strftime("%H:%M") == "13:00"
    assert len(of._cn_grid(DAY, 1)) == 241 and of._cn_grid(DAY, 1)[0][0] == of._cn_grid(DAY, 1)[0][1]
    assert len(of._cn_grid(DAY, 60)) == 4 and len(of._cn_grid(DAY, 1440)) == 1
    assert of._price_res(47549.99) == 1 and of._price_res(3000) == 0.1 and of._price_res(0.1) == 1e-05
    assert of._nice_step(23.7) == 25 and of._nice_step(1.5) == 2 and of._nice_step(0.0004) == 0.0005


# ------------------------------------------------------------------ 接口 ----

@pytest.fixture
def client(tmp_path, fake_net):
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path / "data", agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=False)
    with TestClient(create_app(settings), base_url="http://localhost:8000", client=("127.0.0.1", 50000),
                    headers=CSRF) as c:
        yield c


def test_recording_endpoints(client, fake_net):
    CnFeed(fake_net)
    r = client.get("/api/market/recordings").json()
    assert r["items"] == [] and r["file"] == "orderflow.db" and r["limits"]["cn"] == of.MAX_CN
    bad = client.post("/api/market/recordings", json={"symbol": "00700.HK"})
    assert bad.status_code == 400 and "港股" in bad.json()["error"]
    assert client.post("/api/market/recordings", json={"symbol": "x" * 21}).status_code == 422
    r = client.post("/api/market/recordings", json={"symbol": "600519.SH", "name": " 贵州茅台 "})
    assert r.status_code == 200 and r.json()["items"][0]["name"] == "贵州茅台" and r.json()["items"][0]["running"]
    rec = client.app.state.market["recorder"]
    assert rec._thread is None                                   # 测试里不开录制的线程
    rec.run_once(cn_ts(DAY, "09:40:00"))
    out = client.get("/api/market/orderflow/bars", params={"symbol": "600519.SH", "period": 1, "levels": True}).json()
    assert out["bars"][0]["coverage"] == "full" and out["bars"][0]["levels"] and out["recording"] == "running"
    assert client.get("/api/market/orderflow/bars", params={"symbol": "600519.SH", "period": 7}).status_code == 400
    assert client.get("/api/market/orderflow/bars", params={"symbol": "600519.SH", "step": 0}).status_code == 422
    assert client.get("/api/market/orderflow/books", params={"symbol": "600519.SH"}).status_code == 400
    r = client.post("/api/market/recordings/600519.SH/stop").json()
    assert not r["items"][0]["running"] and r["items"][0]["rows"] == 100 and r["items"][0]["state"] == "stopped"
    assert r["file_bytes"] > 0
    assert client.get("/api/market/orderflow/bars", params={"symbol": "600519.SH"}).json()["recording"] == "stopped"
    assert client.delete("/api/market/recordings/600519.SH").json()["items"] == []
    assert client.post("/api/market/recordings/600519.SH/stop").status_code == 400
    assert client.get("/api/market/orderflow/bars", params={"symbol": "600519.SH"}).json()["bars"] == []
    no_recommending(json.dumps(client.get("/api/market/recordings").json(), ensure_ascii=False))


def test_other_modules_read_recorded_bars_through_the_tool(client, fake_net):
    """图表的警报在后台要订单流时，经注册表调只读工具 market_orderflow_bars：和接口同样的参数、同样的返回，
    没录过的如实说没录过，不替人开始录（方案 8.7）。"""
    from stockagent.server.registry import ToolUnavailable

    reg = client.app.state.modules
    empty = reg.read("market_orderflow_bars", {"symbol": "600519.SH"})
    assert empty["bars"] == [] and empty["recording"] is None and "还没有录过" in empty["notes"][0]
    assert client.get("/api/market/recordings").json()["items"] == []            # 问一下不会开始录

    CnFeed(fake_net)
    client.post("/api/market/recordings", json={"symbol": "600519.SH", "name": "贵州茅台"})
    client.app.state.market["recorder"].run_once(cn_ts(DAY, "09:40:00"))
    for args in ({"symbol": "600519.SH", "period": 1, "levels": True}, {"symbol": "600519.SH", "period": 5, "count": 3},
                 {"symbol": "600519.SH", "period": 1, "step": 0.5, "end": int(cn_ts(DAY, "09:36:00"))}):
        params = {k: (str(v).lower() if isinstance(v, bool) else v) for k, v in args.items()}
        assert reg.read("market_orderflow_bars", args) == client.get("/api/market/orderflow/bars", params=params).json()
    out = reg.read("market_orderflow_bars", {"symbol": "600519.SH", "levels": True})
    assert out["bars"][0]["coverage"] == "full" and out["bars"][0]["levels"] and out["recording"] == "running"

    with pytest.raises(ValueError, match="周期"):
        reg.read("market_orderflow_bars", {"symbol": "600519.SH", "period": 7})
    with pytest.raises(ValueError):
        reg.read("market_orderflow_bars", {})
    with pytest.raises(ToolUnavailable):                                          # 别的模块只调得了只读的
        reg.read("market_no_such_tool", {})
    spec = next(t for t in reg.tools() if t["name"] == "market_orderflow_bars")
    assert spec["effects"] == ["read"]
    no_recommending(spec["title"] + spec["description"])


def test_the_tool_reads_only_what_was_recorded_and_refuses_like_the_endpoint(client, fake_net):
    """market_orderflow_bars 只读本机录下来的：没录过的不发任何请求；港股、美股、指数录不了，工具报的话和接口回 400 时
    一样（OrderflowError 是 ValueError，别的模块照参数不对处理）。说明里写清单位、外盘 / 内盘、没录到的根不返回。"""
    reg = client.app.state.modules
    for args in ({"symbol": "600519.SH", "period": 5}, {"symbol": "BTCUSDT", "period": 240, "levels": True}):
        got = reg.read("market_orderflow_bars", args)
        assert got["bars"] == [] and got["recording"] is None
    for sym in ("00700.HK", "AAPL.US", "000001.SH"):
        r = client.get("/api/market/orderflow/bars", params={"symbol": sym})
        assert r.status_code == 400
        with pytest.raises(ValueError) as err:
            reg.read("market_orderflow_bars", {"symbol": sym})
        assert str(err.value) == r.json()["error"]
    assert fake_net.calls == []
    assert client.get("/api/market/recordings").json()["items"] == []
    spec = next(t for t in reg.tools() if t["name"] == "market_orderflow_bars")
    for words in ("A 股是股", "基础币", "外盘", "内盘", "一点没录到的根不返回", "不联网", "不会替你开始录", "港股、美股、指数"):
        assert words in spec["description"], words
    no_recommending(spec["description"])


def test_recording_needs_the_csrf_header(client):
    r = client.post("/api/market/recordings", json={"symbol": "600519.SH"}, headers={"X-Requested-With": ""})
    assert r.status_code == 403
    assert client.get("/api/market/recordings").json()["items"] == []


def test_live_orderbook_endpoint(client, fake_net):
    fake_net.add("qt.gtimg.cn/q=sh600519", f'v_sh600519="{quote_body()}";')
    TradeFeed(fake_net)
    out = client.get("/api/market/orderbook", params={"symbol": "600519.SH"}).json()
    assert out["levels"] == 5 and out["unit"] == "股" and out["bids"][0] == {"price": 1529.99, "volume": 10000.0}
    assert out["outer_pct"] == pytest.approx(round(60000 / 123456 * 100, 2)) and "不是逐笔" in out["note"]
    out = client.get("/api/market/orderbook", params={"symbol": "BTCUSDT", "limit": 20}).json()
    assert out["levels"] == 20 and len(out["bids"]) == 20 and out["bids"][0] == {"price": 47563.11, "volume": 1.43452}
    assert out["asks"][0]["price"] == 47563.12 and out["unit"] == "BTC"
    assert client.get("/api/market/orderbook", params={"symbol": "BTCUSDT", "limit": 7}).status_code == 400
    assert client.get("/api/market/orderbook", params={"symbol": "AAPL.US"}).status_code == 400
