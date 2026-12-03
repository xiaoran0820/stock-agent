"""市场规则的几处修正（docs/bug-audit-2026-12-03.md 里归 strategy 的：代码解析、成交量单位、涨跌停幅度）。"""

from __future__ import annotations

from datetime import date

import pytest

from stockagent.data import service, tencent
from stockagent.data.http import DataError
from stockagent.markets import Symbol, parse_symbol, price_limit_pct

# 2026-12-03 收盘后腾讯接口的原值：代码、价格、成交量 f[36]、成交额 f[37]（万元）。
# 科创板的成交量本来就是股（成交额 ÷ 成交量 ≈ 价格），创业板、主板是手。
VOLUME_SAMPLES = [("sh688981", 130.0, 37707428, 492695, 37707428),        # 中芯国际
                  ("sh689009", 31.08, 7809822, 24195, 7809822),           # 九号公司（科创板存托凭证）
                  ("sz300750", 211.65, 378264, 805491, 37826400)]         # 宁德时代


def _quote_body(code: str, price: float, vol: float, amount_wan: float) -> str:
    f = ["0"] * 70
    f[1], f[2], f[3], f[4], f[5] = "测试", code[2:], str(price), str(price), str(price)
    f[30], f[33], f[34], f[36], f[37] = "20261203150000", str(price), str(price), str(vol), str(amount_wan)
    return "~".join(f)


@pytest.mark.parametrize("code, price, vol, amount_wan, shares", VOLUME_SAMPLES)
def test_star_market_volume_is_already_in_shares(code, price, vol, amount_wan, shares, monkeypatch):
    """科创板成交量：单只行情、日 K、分时三处都不再乘 100（以前是真实值的 100 倍）。"""
    q = tencent._parse_quote(code, _quote_body(code, price, vol, amount_wan))
    assert q["volume"] == shares
    assert q["amount"] / q["volume"] == pytest.approx(price, rel=0.02)       # 成交额 ÷ 成交量 ≈ 价格

    sym = parse_symbol(code[2:])
    rows = [["2026-12-02", "129.000", "130.500", "131.000", "128.000", "1000.000"],
            ["2026-12-03", f"{price:.3f}", f"{price:.3f}", f"{price:.3f}", f"{price:.3f}", f"{vol:.3f}"]]
    monkeypatch.setattr(tencent, "_collect", lambda *a, **k: (rows, True))
    bars = tencent.daily_bars(sym, date(2026, 12, 1))
    assert bars["volume"] == [1000 * shares / vol, shares]

    minute = {"data": {code: {"data": {"date": "20261203", "data": ["0930 130.50 1000 130500.00",
                                                                     f"1500 {price} {vol} 0"]}}}}
    monkeypatch.setattr(tencent.http, "get_json", lambda *a, **k: minute)
    points = tencent.minute_series(sym)["points"]
    assert [p["volume"] for p in points] == [1000 * shares / vol, shares]


@pytest.mark.parametrize("text, canonical", [
    ("HKIT", "HKIT.US"), ("HKXCY", "HKXCY.US"), ("hkit", "HKIT.US"),          # 纳斯达克、港交所的美国存托凭证
    ("HKHSI", "HSI.HK"), ("hkHSI", "HSI.HK"), ("HKHSCEI", "HSCEI.HK"), ("HKHSTECH", "HSTECH.HK"), ("HKHSCCI", "HSCCI.HK"),
    ("HK700", "00700.HK"), ("hk00700", "00700.HK"), ("HSTECH.HK", "HSTECH.HK"), ("HKIT.US", "HKIT.US"),
])
def test_hk_prefix_with_letters_is_only_for_hang_seng_indexes(text, canonical):
    """A16："HK" 后面跟字母的写法只认恒生系列指数，其余是不带后缀的美股代码。"""
    assert parse_symbol(text).canonical == canonical


@pytest.mark.parametrize("code, exchange, day, pct", [
    ("588000", "SH", date(2020, 11, 16), 0.20), ("588080", "SH", date(2024, 9, 30), 0.20),   # 科创板 ETF
    ("589360", "SH", date(2026, 12, 3), 0.20),
    ("510300", "SH", date(2024, 9, 30), 0.10), ("512480", "SH", date(2024, 9, 30), 0.10),     # 沪深 300、半导体
    ("511010", "SH", date(2026, 12, 3), 0.10),                                                # 国债 ETF
    ("688981", "SH", date(2024, 9, 30), 0.20), ("600519", "SH", date(2024, 9, 30), 0.10),
    ("300750", "SZ", date(2020, 8, 21), 0.10), ("300750", "SZ", date(2020, 8, 24), 0.20),
])
def test_star_market_etfs_have_twenty_percent_limits(code, exchange, day, pct):
    """没取到行情时按代码：上交所 588 / 589 开头的科创板 ETF 涨跌幅是 20%（以前按 10% 算）；别的 ETF 和股票不变。"""
    assert price_limit_pct(Symbol(code, exchange), day) == pct


@pytest.mark.parametrize("code, exchange, day, today, pct", [
    ("159915", "SZ", date(2020, 8, 21), 0.2, 0.10), ("159915", "SZ", date(2020, 8, 24), 0.2, 0.20),  # 创业板 ETF
    ("159781", "SZ", date(2024, 10, 9), 0.2, 0.20),                                                     # 科创创业 ETF
    ("159919", "SZ", date(2024, 10, 9), 0.0999, 0.10), ("159995", "SZ", date(2024, 10, 9), 0.0996, 0.10),
    ("588000", "SH", date(2024, 10, 18), 0.1997, 0.20), ("589360", "SH", date(2026, 12, 3), 0.1994, 0.20),
    ("588000", "SH", date(2024, 10, 18), 0.1, 0.10),                    # 行情说 10% 就按 10%（以行情为准）
    ("510300", "SH", date(2024, 9, 30), 0.1, 0.10),
    ("600519", "SH", date(2024, 9, 30), 0.2, 0.10), ("300750", "SZ", date(2024, 9, 30), 0.1, 0.20),  # 股票不看这个数
])
def test_etf_limit_follows_todays_quote(code, exchange, day, today, pct):
    """ETF 以行情里今天的涨跌幅为准：20% 的从创业板改革那天（2020-08-24）起按 20%。"""
    assert price_limit_pct(Symbol(code, exchange), day, today) == pct


def _bars(rows):
    """[(日期, 开, 高, 低, 收)] 拼成 tencent.daily_bars 的返回（复权价和不复权一样）。"""
    raw = [[o, h, l, c] for _, o, h, l, c in rows]
    return {"dates": [r[0] for r in rows], "raw": raw, "vendor": raw, "volume": [1e6] * len(rows), "events": {},
            "vendor_decimals": 3, "vendor_error": None, "exhausted": True}


# 创业板 ETF（159915）2024-10-08 ~ 10-09：10-09 开盘跌 10%、收盘跌 16.28%，按 20% 算都不是跌停
CHINEXT_ETF_ROWS = [("2024-10-08", 2.5, 2.5, 2.5, 2.5), ("2024-10-09", 2.25, 2.3, 2.05, 2.093)]


def test_history_of_a_chinext_etf_uses_the_limit_in_todays_quote(monkeypatch):
    calls = []

    def quotes(syms):
        calls.append([s.canonical for s in syms])
        return {"159915.SZ": {"symbol": "159915.SZ", "market": "CN", "limit_up": 3.0, "limit_down": 2.0,
                              "prev_close": 2.5}}

    service._cache.clear()
    monkeypatch.setattr(tencent, "daily_bars", lambda sym, start: _bars(CHINEXT_ETF_ROWS))
    monkeypatch.setattr(tencent, "quotes", quotes)
    df = service._build_history(parse_symbol("159915"), date(2024, 10, 1)).df
    assert calls == [["159915.SZ"]]
    assert not df[["up_open", "dn_open", "up_close", "dn_close"]].to_numpy().any()

    service._cache.clear()                                       # 行情没取到：退回按代码判断（159 开头按 10%）
    monkeypatch.setattr(tencent, "quotes", lambda syms: (_ for _ in ()).throw(DataError("断网")))
    df = service._build_history(parse_symbol("159915"), date(2024, 10, 1)).df
    assert df["dn_open"].tolist() == [False, True] and df["dn_close"].tolist() == [False, True]
    service._cache.clear()


def test_history_of_a_stock_does_not_ask_for_a_quote(monkeypatch):
    service._cache.clear()
    monkeypatch.setattr(tencent, "daily_bars", lambda sym, start: _bars(CHINEXT_ETF_ROWS))
    monkeypatch.setattr(tencent, "quotes", lambda syms: pytest.fail("股票的涨跌幅不看行情"))
    df = service._build_history(parse_symbol("600519"), date(2024, 10, 1)).df
    assert df["dn_open"].tolist() == [False, True]               # 股票照旧按代码：主板 10%
    service._cache.clear()
