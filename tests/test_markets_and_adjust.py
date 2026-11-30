from datetime import date, datetime

import numpy as np
import pytest

from stockagent.data.adjust import derive_factors
from stockagent.markets import (CN_TZ, SymbolError, default_rules, from_tencent, market_status,
                                parse_symbol, price_limit_pct, round_price)


@pytest.mark.parametrize("text,expected", [
    ("600519", "600519.SH"), ("sh600519", "600519.SH"), ("600519.SS", "600519.SH"),
    ("000001", "000001.SZ"), ("300750.sz", "300750.SZ"), ("920819", "920819.BJ"), ("430047", "430047.BJ"),
    ("688981", "688981.SH"), ("510300", "510300.SH"), ("159915", "159915.SZ"),
    ("700", "00700.HK"), ("00700.HK", "00700.HK"), ("hk00005", "00005.HK"), ("9988.hk", "09988.HK"),
    ("AAPL", "AAPL.US"), ("aapl.us", "AAPL.US"), ("usNVDA.OQ", "NVDA.US"), ("BABA.N", "BABA.US"),
    ("BRK.B", "BRK.B.US"), ("BRK.B.N", "BRK.B.US"), ("USB", "USB.US"),
    ("000300.SH", "000300.SH"), ("HSI.HK", "HSI.HK"), ("us.DJI", "DJI.US"),
])
def test_parse_symbol(text, expected):
    assert parse_symbol(text).canonical == expected


@pytest.mark.parametrize("text", ["", "贵州茅台", "1234567", "A" * 30, "600519.XX.YY", "$$$"])
def test_parse_symbol_rejects(text):
    with pytest.raises(SymbolError):
        parse_symbol(text)


def test_symbol_kind_and_tencent_code():
    assert parse_symbol("000300.SH").kind == "index"
    assert parse_symbol("000001").kind == "stock"
    assert parse_symbol("399006").kind == "index"
    assert parse_symbol("510300").kind == "etf"
    assert parse_symbol("HSI.HK").kind == "index"
    assert parse_symbol("DJI.US").kind == "index"
    assert parse_symbol("BRK.B").tencent == "usBRK.B"
    assert from_tencent("usAAPL.OQ").canonical == "AAPL.US"
    assert from_tencent("hk00700").canonical == "00700.HK"


def test_price_limits_by_board_and_date():
    assert price_limit_pct(parse_symbol("600519"), date(2024, 1, 2)) == 0.10
    assert price_limit_pct(parse_symbol("688981"), date(2024, 1, 2)) == 0.20
    assert price_limit_pct(parse_symbol("300750"), date(2020, 8, 21)) == 0.10   # 创业板注册制前
    assert price_limit_pct(parse_symbol("300750"), date(2020, 8, 24)) == 0.20
    assert price_limit_pct(parse_symbol("920819"), date(2024, 1, 2)) == 0.30
    assert price_limit_pct(parse_symbol("000300.SH"), date(2024, 1, 2)) is None
    assert price_limit_pct(parse_symbol("AAPL"), date(2024, 1, 2)) is None
    assert round_price(2.52 * 1.1) == 2.77
    assert round_price(1.05 * 1.1) == 1.16      # 1.155 四舍五入


def test_default_rules():
    cn = default_rules(parse_symbol("600519"))
    assert (cn.lot_size, cn.t_plus_1, cn.stamp_duty_sell, cn.stamp_duty_buy) == (100, True, 0.0005, 0.0)
    assert default_rules(parse_symbol("510300")).stamp_duty_sell == 0.0          # ETF 免印花税
    hk = default_rules(parse_symbol("00005"), lot_size=400)
    assert (hk.lot_size, hk.t_plus_1, hk.stamp_duty_buy) == (400, False, 0.001)
    us = default_rules(parse_symbol("AAPL"))
    assert (us.lot_size, us.t_plus_1, us.commission_per_share) == (1, False, 0.005)


def test_market_status_phases():
    def at(h, m, day=18):   # 2026-11-18 是周三
        return market_status("CN", datetime(2026, 11, day, h, m, tzinfo=CN_TZ))
    assert at(9, 0)["phase"] == "未开盘"
    assert at(10, 0)["is_open"] is True
    assert at(12, 0)["phase"] == "午间休市"
    assert at(15, 0)["phase"] == "已收盘"
    assert at(10, 0, day=21)["phase"] == "周末休市"
    # 同一时刻美股还没开盘（纽约时间前一晚）
    assert market_status("US", datetime(2026, 11, 18, 10, 0, tzinfo=CN_TZ))["is_open"] is False


# ---------------------------------------------------------------- 复权 ----

def _synthetic(events, n=600, decimals=3, seed=1, start_price=40.0, drift=0.0003):
    """造一段未复权行情，并按"加减法前复权"口径生成数据源复权价。

    events: {下标: (每股现金分红, 送转比例)}，下标为除权日。返回 raw, vendor, 真实乘法因子。
    """
    rng = np.random.default_rng(seed)
    raw = np.empty((n, 4))
    true_step = np.ones(n)
    price = start_price
    for i in range(n):
        if i in events:
            cash, bonus = events[i]
            ref = (price - cash) / (1 + bonus)
            true_step[i] = ref / price
            price = ref
        o = price * (1 + rng.normal(0, 0.004))
        c = o * (1 + rng.normal(drift, 0.015))
        hi = max(o, c) * (1 + abs(rng.normal(0, 0.005)))
        lo = min(o, c) * (1 - abs(rng.normal(0, 0.005)))
        raw[i] = np.round([o, hi, lo, c], 2)
        price = raw[i, 3]
    vendor = raw.copy()
    for i in sorted(events):                      # 每个事件把之前的价格再折算一次
        cash, bonus = events[i]
        vendor[:i] = (vendor[:i] - cash) / (1 + bonus)
    vendor = np.round(vendor, decimals)
    # 真实因子：除权日之前的所有价格乘以该日折算比例（用实际前收盘价重新算，避免舍入差异）
    factor = np.ones(n)
    for i in sorted(events):
        cash, bonus = events[i]
        p = raw[i - 1, 3]
        factor[:i] *= ((p - cash) / (1 + bonus)) / p
    return raw, vendor, factor


def test_adjust_recovers_dividends_and_splits():
    events = {120: (0.8, 0.0), 300: (0.5, 1.0), 450: (1.2, 0.0), 520: (0.0, 0.3)}
    raw, vendor, truth = _synthetic(events)
    res = derive_factors(raw, vendor, decimals=3)
    assert res.quality == "total_return"
    assert [e["index"] for e in res.events] == sorted(events)
    np.testing.assert_allclose(res.factor, truth, rtol=2e-4)
    assert res.factor[-1] == 1.0


def test_adjust_handles_negative_vendor_prices():
    # 累计分红超过早期股价：加减法前复权价为负，推导出的乘法因子仍应为正且正确
    events = {200: (0.5, 0.0), 300: (1.0, 0.0), 400: (2.0, 0.0), 500: (3.0, 0.0), 560: (3.0, 0.0)}
    raw, vendor, truth = _synthetic(events, start_price=5.0, seed=3, drift=0.004)   # 长期大涨、后期高分红
    assert (raw > 0).all() and (vendor[:30] < 0).all()
    res = derive_factors(raw, vendor, decimals=3)
    assert res.quality == "total_return"
    assert (res.factor > 0).all()
    np.testing.assert_allclose(res.factor, truth, rtol=5e-4)


def test_adjust_two_decimal_vendor_prices():
    events = {200: (0.25, 0.0), 350: (0.0, 3.0), 500: (0.3, 0.0)}      # 含 1 拆 4
    raw, vendor, truth = _synthetic(events, decimals=2, start_price=400.0, seed=5)
    res = derive_factors(raw, vendor, decimals=2)
    assert res.quality == "total_return"
    np.testing.assert_allclose(res.factor, truth, rtol=1.5e-3)


def test_adjust_without_events_or_vendor():
    raw, vendor, _ = _synthetic({})
    res = derive_factors(raw, vendor)
    assert res.events == [] and np.all(res.factor == 1.0)
    res2 = derive_factors(raw, None)
    assert res2.quality == "raw" and np.all(res2.factor == 1.0)


def _glitch(vendor, day, fields, delta):
    """数据源复权价的坏点：某天个别价位算错（腾讯 2009 年 5~6 月、2011 年 12 月中旬很多）。"""
    vendor[day, list(fields)] += delta


def test_adjust_ignores_vendor_glitches():
    events = {120: (0.8, 0.0), 300: (0.5, 1.0), 450: (1.2, 0.0)}
    raw, vendor, truth = _synthetic(events, seed=7)
    _glitch(vendor, 50, [2], -0.02)                     # 零星：一个价位差两分钱
    _glitch(vendor, 200, [1], 0.1)
    _glitch(vendor, 400, [2, 3], -0.2)                  # 最低价、收盘价都差 0.2（000733 2011-12-13 的样子）
    for day in range(210, 236, 2):                      # 一段坏点很密的日子
        _glitch(vendor, day, [day % 4], 0.03)
    _glitch(vendor, 299, [0, 3], 0.05)                  # 紧挨真除权日的前一天、当天、后一天
    _glitch(vendor, 300, [1], -0.04)
    _glitch(vendor, 301, [2, 3], 0.06)
    _glitch(vendor, slice(350, 353), [0, 1, 2, 3], 0.15)   # 连续 3 天 4 个价位全错
    res = derive_factors(raw, vendor, decimals=3)
    assert res.quality == "total_return"
    assert [e["index"] for e in res.events] == sorted(events)
    np.testing.assert_allclose(res.factor, truth, rtol=2e-4)


def test_adjust_keeps_a_small_real_dividend_among_glitches():
    events = {200: (0.05, 0.0), 400: (0.6, 0.0)}           # 第一次只有股价的千分之一左右
    raw, vendor, truth = _synthetic(events, seed=11)
    for day in (195, 198, 202, 205):
        _glitch(vendor, day, [1, 2], 0.03)
    res = derive_factors(raw, vendor, decimals=3)
    assert [e["index"] for e in res.events] == [200, 400]
    np.testing.assert_allclose(res.factor, truth, rtol=2e-4)


def test_adjust_falls_back_when_vendor_is_not_piecewise_linear():
    raw, _, _ = _synthetic({})
    noisy = raw * np.linspace(0.5, 1.0, len(raw))[:, None]             # 每天一个不同的比例
    res = derive_factors(raw, np.round(noisy, 3))
    assert res.quality == "vendor"
    assert res.factor[-1] == pytest.approx(1.0)
