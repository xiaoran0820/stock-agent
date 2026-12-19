"""图表里 A 股用户常看的几个指标（2026-12-19）：BBI、神奇九转、MACD / RSI 背离、涨跌停价位线、筹码分布。

期望值都是手算的（算式写在旁边），不调库里的函数去算期望；涨跌停、筹码用的日线（cnday.py）在测试里直接造，
或者把数据层换成替身，不联网。截断一致（回放时截断数据算出来的和全量算完再截断的一样）：BBI、九转、背离在
test_chart_library.py 的全部指标那一组里查；涨跌停、筹码要日线，在这里单独查。
"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from stockagent.data import service as ds
from stockagent.markets import MARKET_TZ, parse_symbol
from stockagent.server.chart import alerts as al
from stockagent.server.chart import cnday
from stockagent.server.chart import extras
from stockagent.server.chart import library as lib
from stockagent.server.chart import series
from stockagent.server.chart.cnday import CnDay
from stockagent.server.chart.library import ChartError

from .conftest import make_frame

NAN = np.nan


def days(*text) -> np.ndarray:
    return pd.to_datetime(list(text)).to_numpy(dtype="datetime64[D]")


def same(a, b):
    np.testing.assert_allclose(np.asarray(a, dtype=float), np.asarray(b, dtype=float), rtol=0, atol=1e-9, equal_nan=True)


# ------------------------------------------------------------------ BBI ----

def test_bbi_is_the_average_of_four_moving_averages():
    c = np.arange(1, 31, dtype=float)                       # 收盘 1, 2, …, 30
    df = make_frame(c)
    out = lib.compute("bbi", {}, df)["outputs"]["bbi"]
    assert np.isnan(out[:23]).all()                         # MA24 第 24 根才有
    # 最后一根：MA3 = (28+29+30)/3 = 29，MA6 = (25+…+30)/6 = 27.5，MA12 = (19+…+30)/12 = 24.5，MA24 = (7+…+30)/24 = 18.5
    assert out[29] == pytest.approx((29 + 27.5 + 24.5 + 18.5) / 4)       # = 24.875
    # 第 24 根（下标 23）：MA3 = 23，MA6 = 21.5，MA12 = 18.5，MA24 = 12.5
    assert out[23] == pytest.approx((23 + 21.5 + 18.5 + 12.5) / 4)
    short = lib.compute("bbi", {"n1": 2, "n2": 3, "n3": 4, "n4": 5}, df)["outputs"]["bbi"]
    assert short[29] == pytest.approx(((29 + 30) / 2 + 29 + 28.5 + 28) / 4)


# ------------------------------------------------------------------ 神奇九转 ----

def test_td_setup_counts_to_nine_then_waits_for_a_break():
    c = [5, 5, 5, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 12, 11, 10, 9, 8]
    up, down = lib.td_setup(c)
    # 第 4 根起每根都比 4 根以前高：1…9（下标 4~12）；下标 13、14 还是更高，但已经数到 9，不再标
    same(up, [NAN] * 4 + list(range(1, 10)) + [NAN, NAN] + [NAN] * 5)
    # 下标 15：12 < 13（下标 11）断了上涨，开始数下跌：12<13、11<14、10<15、9<16、8<12
    same(down, [NAN] * 15 + [1, 2, 3, 4, 5])


def test_td_setup_tie_breaks_and_params():
    c = [1, 2, 3, 4, 5, 6, 7, 4, 9, 10]
    up, down = lib.td_setup(c)
    # 下标 7：4 和 4 根以前的 4 相等，两边都断
    same(up, [NAN] * 4 + [1, 2, 3, NAN, 1, 2])
    same(down, [NAN] * 10)
    up3, _ = lib.td_setup([1, 2, 3, 4, 5, 6], n=1, count=3)     # 和上一根比、数到 3
    same(up3, [NAN, 1, 2, 3, NAN, NAN])
    df = make_frame([5, 5, 5, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15])
    out = lib.compute("td9", {"show_from": 7}, df)["outputs"]
    same(out["up"], [NAN] * 10 + [7, 8, 9, NAN])               # 只标 7、8、9
    with pytest.raises(ChartError, match="不能大于"):
        lib.normalize("td9", {"show_from": 10})


# ------------------------------------------------------------------ 背离 ----

OSC = [0, 1, 2, 5, 2, 1, 0, 1, 2, 4, 2, 1, 0]


def test_bearish_divergence_marked_on_the_confirming_bar():
    high = np.full(13, 10.0)
    high[3], high[9] = 11.0, 12.0          # 价格：后一个高点更高；指标：5 → 4 更低
    low = np.full(13, 9.0)
    out = lib.divergences(OSC, high, low, left=2, right=2, min_gap=5, max_gap=60)
    # 高点：下标 3（5 > 1、2，≥ 2、1）、下标 9（4 > 1、2，≥ 2、1），右边 2 根走完在下标 11 确认
    assert out["top"][11] == 8 and out["top_end"][11] == 2          # 往回 8 根是下标 3，往回 2 根是下标 9
    assert np.isnan(np.delete(out["top"], 11)).all()
    # 低点只有下标 6 一个（0 < 2、1，≤ 1、2），没有前一个，不算背离
    assert np.isnan(out["bottom"]).all()


def test_divergence_needs_price_disagreeing_and_gap_in_range():
    low = np.full(13, 9.0)
    lower_high = np.full(13, 10.0)
    lower_high[3], lower_high[9] = 12.0, 11.0                  # 价格也走低：不是背离
    assert np.isnan(lib.divergences(OSC, lower_high, low, 2, 2, 5, 60)["top"]).all()
    high = np.full(13, 10.0)
    high[3], high[9] = 11.0, 12.0
    assert np.isnan(lib.divergences(OSC, high, low, 2, 2, 7, 60)["top"]).all()     # 两个高点隔 6 根，少于 7
    assert np.isnan(lib.divergences(OSC, high, low, 2, 2, 1, 5)["top"]).all()      # 多于 5


def test_bullish_divergence_is_the_mirror():
    osc = [-x for x in OSC]
    high = np.full(13, 10.0)
    low = np.full(13, 9.0)
    low[3], low[9] = 8.0, 7.0              # 价格：后一个低点更低；指标：−5 → −4 更高
    out = lib.divergences(osc, high, low, 2, 2, 5, 60)
    assert out["bottom"][11] == 8 and out["bottom_end"][11] == 2
    assert np.isnan(out["top"]).all()


def test_divergence_indicators_wire_the_lines(random_frame):
    out = lib.compute("rsi_div", {}, random_frame, {"period": "day"})["outputs"]
    rsi = lib.compute_rsi(random_frame["close"], 14)
    same(out["rsi"], rsi)
    want = lib.divergences(rsi, random_frame["high"], random_frame["low"], 5, 5, 5, 60)
    for k in ("top", "top_end", "bottom", "bottom_end"):
        same(out[k], want[k])
    assert np.isfinite(out["top"]).any() or np.isfinite(out["bottom"]).any()       # 这段随机行情里找得到
    m = lib.compute("macd_div", {"src": "hist"}, random_frame, {"period": "day"})["outputs"]
    same(m["osc"], m["macd"])
    spec = lib.BY_ID["macd_div"]
    assert {o.key: o.ref for o in spec.outputs if o.style == "div"} == {"top": "osc", "bottom": "osc"}
    with pytest.raises(ChartError, match="最少隔几根"):
        lib.normalize("rsi_div", {"min_gap": 70})


# ------------------------------------------------------------------ 涨跌停 ----

MAIN = parse_symbol("600000.SH")


@pytest.fixture
def main_board() -> CnDay:
    # 2024-01-04 除息：前一天的复权因子 0.9、当天 1.0（每股派的 = 前收 × 10%）
    return CnDay(MAIN, days("2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05", "2024-01-08"),
                 np.array([10.00, 10.05, 9.95, 10.00, 9.00]), np.array([0.9, 0.9, 1.0, 1.0, 1.0]))


def test_limit_prices_main_board(main_board):
    got = main_board.limits(main_board.dates, "none")
    # 第一天没有前收盘；10.00 × 1.1 = 11.00；除息日参考价 10.05 × 0.9 = 9.045 → 9.9495 → 9.95、8.1405 → 8.14；
    # 9.95 × 1.1 = 10.945 → 10.95（四舍五入）、× 0.9 = 8.955 → 8.96
    same(got["up"], [NAN, 11.00, 9.95, 10.95, 11.00])
    same(got["down"], [NAN, 9.00, 8.14, 8.96, 9.00])
    # 次日：按当天收盘直接算（10.05 × 1.1 = 11.055 → 11.06，× 0.9 = 9.045 → 9.05）
    same(got["next_up"], [11.00, 11.06, 10.95, 11.00, 9.90])
    same(got["next_down"], [9.00, 9.05, 8.96, 9.00, 8.10])


def test_limit_prices_on_forward_adjusted_chart(main_board):
    got = main_board.limits(main_board.dates, "qfq")
    # 前复权的图上乘那天的复权因子：01-03 的 11.00 × 0.9 = 9.90
    same(got["up"], [NAN, 9.90, 9.95, 10.95, 11.00])
    same(got["down"], [NAN, 8.10, 8.14, 8.96, 9.00])


def test_limit_prices_for_a_day_missing_from_daily_bars(main_board):
    got = main_board.limits(days("2024-01-09", "2024-01-09", "2023-12-29"), "qfq")     # 分钟线一天好几根
    same(got["up"], [9.90, 9.90, NAN])             # 按最后一天的收盘 9.00，次日算不出来；比第一天还早的没有前收盘
    same(got["next_up"], [NAN, NAN, NAN])


def test_limit_prices_chinext_switch_and_etf():
    gem = CnDay(parse_symbol("300750.SZ"), days("2020-08-20", "2020-08-21", "2020-08-24"),
                np.array([100.0, 101.0, 105.0]), np.ones(3))
    got = gem.limits(gem.dates, "none")
    same(got["up"], [NAN, 110.00, 121.20])          # 08-21 还是 10%，08-24 起 20%（101 × 1.2）
    same(got["next_up"][1], 121.20)                  # 08-21 收盘算的次日（08-24）按 20%
    etf = CnDay(parse_symbol("510300.SH"), days("2024-01-02", "2024-01-03"), np.array([4.123, 4.2]), np.ones(2))
    got = etf.limits(etf.dates, "none")
    same(got["up"][1], 4.535)                         # 4.123 × 1.1 = 4.5353 → 0.001 元
    same(got["down"][1], 3.711)                       # 4.123 × 0.9 = 3.7107
    etf.etf_pct = 0.2                                 # 今天行情里涨停价 ÷ 昨收 − 1 超过 15%：20%
    got = etf.limits(etf.dates, "none")
    same(got["up"][1], 4.948)                         # 4.9476
    same(got["down"][1], 3.298)                       # 3.2984


def test_limits_only_for_a_shares():
    for code, word in (("00700.HK", "只有 A 股"), ("AAPL.US", "只有 A 股"), ("000001.SH", "指数")):
        with pytest.raises(ChartError, match=word):
            cnday.check(parse_symbol(code), "limits")
    with pytest.raises(ChartError, match="A 股"):
        cnday.check(parse_symbol("00700.HK"), "turnover")


def _frame_for(cn: CnDay) -> pd.DataFrame:
    n = len(cn.dates)
    df = make_frame(cn.raw_close * cn.factor, start=str(cn.dates[0]))
    df["date"] = pd.to_datetime(cn.dates)
    df["volume"] = np.full(n, 1e5)
    return df


def test_limits_indicator_uses_the_day_data(main_board):
    df = _frame_for(main_board)
    calls = []

    def get(need, frame):
        calls.append(need)
        return main_board, "qfq"

    out = lib.compute("limits", {}, df, {"period": "day", "cn": get})["outputs"]
    same(out["up"], [NAN, 9.90, 9.95, 10.95, 11.00])
    same(out["next_up"], [9.90, 9.954, 10.95, 11.00, 9.90])
    assert calls == ["limits"]
    minute = lib.compute("limits", {}, df, {"period": "5m", "cn": lambda need, frame: (main_board, "none")})["outputs"]
    same(minute["up"], [NAN, 11.00, 9.95, 10.95, 11.00])
    assert np.isnan(minute["next_up"]).all()        # 分钟线上那天还没收盘，不给次日的
    with pytest.raises(ChartError, match="日线和分钟线"):
        lib.compute("limits", {}, df, {"period": "week", "cn": get})
    with pytest.raises(ChartError, match="取不到 A 股的日线"):
        lib.compute("limits", {}, df, {"period": "day"})


def test_limits_are_causal(main_board):
    df = _frame_for(main_board)
    ctx = {"period": "day", "cn": lambda need, frame: (main_board, "qfq")}
    full = lib.compute("limits", {}, df, ctx)["outputs"]
    for cut in (2, 4):
        part = lib.compute("limits", {}, df.iloc[:cut].reset_index(drop=True), ctx)["outputs"]
        for k, v in part.items():
            same(v, full[k][:cut])


# ------------------------------------------------------------------ 换手率 ----

def test_turnover_scales_float_shares_by_factor():
    cn = CnDay(MAIN, days("2024-01-02", "2024-01-03"), np.array([5.0, 10.0]), np.array([0.5, 1.0]),
               float_shares=1e6)
    # 以前那天的流通股本 = 今天的 × 0.5 ÷ 1.0 = 50 万股；10 万股 ÷ 50 万 = 0.2；今天 20 万 ÷ 100 万 = 0.2
    same(cn.turnover(cn.dates, [1e5, 2e5]), [0.2, 0.2])
    same(cn.turnover(days("2024-01-04"), [3e5]), [0.3])     # 不在日线里的日子按最新的因子
    with pytest.raises(ChartError, match="流通股本"):
        CnDay(MAIN, cn.dates, cn.raw_close, cn.factor).turnover(cn.dates, [1, 1])


# ------------------------------------------------------------------ 筹码分布 ----

EDGES = np.linspace(10, 14, 5)          # 4 格：10~11、11~12、12~13、13~14


def test_chip_share_uniform_triangle_and_one_price():
    same(lib.chip_share(EDGES, 10, 14, 12, "uniform"), [0.25] * 4)
    same(lib.chip_share(EDGES, 12, 14, 13, "uniform"), [0, 0, 0.5, 0.5])
    # 三角形 [10, 14] 顶点 12：F(11) = 1²/(4×2) = 1/8，F(12) = 1/2，F(13) = 1 − 1²/(4×2) = 7/8
    same(lib.chip_share(EDGES, 10, 14, 12, "triangle"), [0.125, 0.375, 0.375, 0.125])
    # 顶点在区间外夹到 14：F(x) = (x − 10)²/16 → 1/16、4/16、9/16、1
    same(lib.chip_share(EDGES, 10, 14, 20, "triangle"), [1 / 16, 3 / 16, 5 / 16, 7 / 16])
    same(lib.chip_share(EDGES, 12.5, 12.5, 12.5, "triangle"), [0, 0, 1, 0])      # 一字线记进它那一格
    same(lib.chip_share(EDGES, 14, 14, 14, "uniform"), [0, 0, 0, 1])


def test_chip_distribution_two_days_by_hand():
    # 第 1 天 10~14 平均摊、换手 100%：[.25 .25 .25 .25]；第 2 天 12~14、换手 50%：
    # 旧的 × 0.5 + [0 0 .5 .5] × 0.5 = [.125 .125 .375 .375]
    edges, share, cover = lib.chip_distribution([14, 14], [10, 12], [12, 13], [1.0, 0.5], rows=4, shape="uniform")
    same(edges, EDGES)
    same(share, [0.125, 0.125, 0.375, 0.375])
    assert cover == pytest.approx(1.0)
    # 衰减系数 2：第 2 天换手 25% × 2 = 50%，结果一样；换手超过 100% 按 100%
    same(lib.chip_distribution([14, 14], [10, 12], [12, 13], [1.0, 0.25], 4, 2.0, "uniform")[1],
         [0.125, 0.125, 0.375, 0.375])
    same(lib.chip_distribution([14, 14], [10, 12], [12, 13], [1.0, 3.0], 4, 1.0, "uniform")[1], [0, 0, 0.5, 0.5])
    # 换手 0、没有换手率（停牌）的日子不动
    same(lib.chip_distribution([14, 14, 13], [10, 12, 11], [12, 13, 12], [1.0, 0, NAN], 4, 1.0, "uniform")[1],
         [0.25] * 4)


def test_chip_coverage_when_turnover_is_low():
    _, share, cover = lib.chip_distribution([14], [10], [12], [0.5], rows=4, shape="uniform")
    same(share, [0.25] * 4)                       # 只有一天：分布就是它的摊法（按估到的那部分归一）
    assert cover == pytest.approx(0.5)            # 一半是那天以前就拿着、估不出来的
    assert lib.chip_distribution([14, 14], [10, 10], [12, 12], [0.5, 0.5], 4, 1.0, "uniform")[2] == pytest.approx(0.75)
    with pytest.raises(ChartError, match="没有成交量"):
        lib.chip_distribution([14], [10], [12], [0.0], rows=4)


def test_chip_stats_by_hand():
    st = lib.chip_stats(EDGES, np.array([0.125, 0.125, 0.375, 0.375]), 13.0)
    assert st["profit"] == pytest.approx(0.625)               # 13 以下：.125 + .125 + .375
    assert st["avg"] == pytest.approx(0.125 * 10.5 + 0.125 * 11.5 + 0.375 * 12.5 + 0.375 * 13.5)      # = 12.5
    # 累计 5% 在第 1 格里 .05/.125 = 0.4 → 10.4；95%：前三格 .625，还差 .325，第 4 格 .325/.375 → 13.8667
    assert st["cost90"] == pytest.approx([10.4, 13 + 0.325 / 0.375])
    assert st["conc90"] == pytest.approx((13 + 0.325 / 0.375 - 10.4) / (13 + 0.325 / 0.375 + 10.4))     # ≈ 0.142857
    # 15%：第 2 格里 (.15 − .125)/.125 = 0.2 → 11.2；85%：第 4 格里 (.85 − .625)/.375 = 0.6 → 13.6
    assert st["cost70"] == pytest.approx([11.2, 13.6])
    assert st["conc70"] == pytest.approx(2.4 / 24.8)
    assert lib.chip_stats(EDGES, np.array([0.25] * 4), 12.5)["profit"] == pytest.approx(0.625)     # 格子中间按比例
    assert lib.chip_stats(EDGES, np.array([0.25] * 4), 9.0)["profit"] == 0.0
    assert lib.chip_stats(EDGES, np.array([0.25] * 4), 20.0)["profit"] == 1.0


def _chip_day(df: pd.DataFrame, turnover) -> CnDay:
    """流通股本 1 亿股、复权因子都是 1：换手率 = 成交量 ÷ 1 亿。"""
    n = len(df)
    df["volume"] = np.asarray(turnover, dtype=float) * 1e8
    return CnDay(MAIN, cnday.frame_days(df), df["close"].to_numpy(dtype=float), np.ones(n), float_shares=1e8,
                 float_note="流通股本 = 行情里的流通市值 ÷ 现价")


def test_chips_indicator_profile():
    df = make_frame([12.0, 13.0], highs=[14.0, 14.0], lows=[10.0, 12.0])
    cn = _chip_day(df, [1.0, 0.5])
    res = lib.compute("chips", {"rows": 20, "shape": "uniform"}, df, {"period": "day", "cn": lambda need, f: (cn, "qfq")})
    p = res["profile"]
    assert p["kind"] == "chips" and p["bars"] == 2 and p["start"] == "2024-01-02" and p["end"] == "2024-01-03"
    assert p["lo"] == 10.0 and p["step"] == pytest.approx(0.2) and len(p["rows"]) == 20
    assert sum(p["rows"]) == pytest.approx(1.0, abs=1e-5)
    assert p["close"] == 13.0 and p["coverage"] == pytest.approx(1.0)
    assert p["profit"] == pytest.approx(0.625) and p["avg"] == pytest.approx(12.5)      # 和上面 4 格的一样（格子细了也一样）
    assert "流通股本" in p["note"] and "覆盖" not in p["note"]
    low = _chip_day(df, [0.3, 0.3])
    note = lib.compute("chips", {}, df, {"period": "day", "cn": lambda need, f: (low, "qfq")})["profile"]["note"]
    assert "51%" in note                             # 1 − 0.7 × 0.7 = 0.51
    with pytest.raises(ChartError, match="日线"):
        lib.compute("chips", {}, df, {"period": "week", "cn": lambda need, f: (cn, "qfq")})
    with pytest.raises(ChartError, match="A 股"):
        lib.compute("chips", {}, df, {"period": "day"})


def test_chips_only_look_back_n_bars():
    df = make_frame([12.0, 13.0, 13.0], highs=[20.0, 14.0, 14.0], lows=[18.0, 10.0, 12.0])
    cn = _chip_day(df, [1.0, 1.0, 0.5])
    p = lib.compute("chips", {"lookback": 60, "rows": 20, "shape": "uniform"}, df,
                    {"period": "day", "cn": lambda need, f: (cn, "qfq")})["profile"]
    assert p["bars"] == 3 and p["lo"] == 10.0          # 60 根比 3 根多：全用上，第一天 18~20 也在格子范围里
    assert lib.warmup("chips", {"lookback": 400, "rows": 150, "decay": 1.0, "shape": "triangle"}) == 400


# ------------------------------------------------------------------ 接到图上 ----

CN = MARKET_TZ["CN"]
AFTER = datetime(2025, 3, 1, 16, 0, tzinfo=CN)


@pytest.fixture
def market(monkeypatch):
    """600000 一份 300 个工作日的日 K（第 150 根除息，复权因子 0.98 → 1）；行情给流通市值。"""
    n = 300
    i = np.arange(n)
    raw = 10 + np.sin(i / 7) + i * 0.002
    factor = np.where(i < 150, 0.98, 1.0)
    df = make_frame(raw * factor, factor=factor, start="2024-01-02")
    df["high"] = df["close"] * 1.01
    df["low"] = df["close"] * 0.99
    df["volume"] = 2e6 + i * 1000.0
    calls = {"history": 0}

    def fake_history(sym, start=None, end=None, **kw):
        calls["history"] += 1
        return SimpleNamespace(df=df, quality="vendor", note="", events=[], degraded=False)

    monkeypatch.setattr(ds, "get_history", fake_history)
    monkeypatch.setattr(ds, "get_quote", lambda sym: {"name": f"名{sym.code}", "price": float(raw[-1]),
                                                      "float_market_cap": float(raw[-1]) * 1e8})
    return SimpleNamespace(df=df, raw=raw, factor=factor, calls=calls)


def test_series_build_draws_limits_chips_and_divergence(market):
    req = {"symbol": "600000.SH", "count": 120,
           "indicators": [{"uid": "l", "id": "limits"}, {"uid": "c", "id": "chips", "params": {"lookback": 200}},
                          {"uid": "d", "id": "macd_div"}, {"uid": "t", "id": "td9"}, {"uid": "b", "id": "bbi"}]}
    out = series.build(req, now=AFTER)
    by = {r["uid"]: r for r in out["indicators"]}
    assert not any(r.get("error") for r in by.values()), [r.get("error") for r in by.values()]
    lim = {o["key"]: o for o in by["l"]["outputs"]}
    assert lim["up"]["style"] == "step_dash" and lim["next_up"]["style"] == "value"
    # 显示的最后一根（第 300 根）：前一天不复权收盘 × 1.1，四舍五入到分；复权因子 1
    raw = market.raw
    want = np.floor(raw[-2] * 1.1 * 100 + 0.5 + 1e-9) / 100
    assert lim["up"]["values"][-1] == pytest.approx(want, abs=1e-4)
    # 除息那天（第 151 根，下标 150）：参考价 = 前一天收盘 × 0.98 ÷ 1
    k = 150 - (300 - 120)
    assert k < 0                                       # 那天不在显示的 120 根里：换一个能看到的日子查口径
    first_shown = 300 - 120
    want_first = np.floor(raw[first_shown - 1] * 1.1 * 100 + 0.5 + 1e-9) / 100        # 因子都是 1
    assert lim["up"]["values"][0] == pytest.approx(want_first, abs=1e-4)
    chips = by["c"]["profile"]
    assert chips["kind"] == "chips" and chips["bars"] == 200        # 用到了显示那 120 根以前的预热
    div = {o["key"]: o for o in by["d"]["outputs"]}
    assert div["top"]["ref"] == "osc" and div["top"]["style"] == "div" and "ref" not in div["dif"]
    assert {o["style"] for o in by["t"]["outputs"]} == {"td_up", "td_down"}
    assert market.calls["history"] <= 3          # 图一次、涨跌停一次、筹码一次（同一份缓存，替身里每次都算一次调用）


def test_series_build_limits_across_ex_dividend_on_both_bases(market):
    req = {"symbol": "600000.SH", "count": 200, "indicators": [{"uid": "l", "id": "limits"}]}
    raw, f = market.raw, market.factor
    q = {o["key"]: o["values"] for o in series.build(req, now=AFTER)["indicators"][0]["outputs"]}
    n = series.build({**req, "adjust": "none"}, now=AFTER)["indicators"][0]["outputs"]
    n = {o["key"]: o["values"] for o in n}
    k = 150 - 100                                    # 显示从下标 100 起：除息日在第 50 根
    ref = raw[149] * f[149] / f[150]                 # 除息日的参考价 = 前一天收盘 × 0.98
    want = np.floor(ref * 1.1 * 100 + 0.5 + 1e-9) / 100
    assert n["up"][k] == pytest.approx(want, abs=1e-4) and q["up"][k] == pytest.approx(want, abs=1e-4)
    before = np.floor(raw[148] * 1.1 * 100 + 0.5 + 1e-9) / 100
    assert n["up"][k - 1] == pytest.approx(before, abs=1e-4)
    assert q["up"][k - 1] == pytest.approx(before * 0.98, abs=1e-4)      # 前复权的图上乘那天的因子


def test_limits_errors_stay_in_their_own_entry(market):
    out = series.build({"symbol": "000001.SH", "count": 60, "indicators": [{"uid": "l", "id": "limits"},
                                                                          {"uid": "m", "id": "ma"}]}, now=AFTER)
    by = {r["uid"]: r for r in out["indicators"]}
    assert "指数" in by["l"]["error"] and "outputs" in by["m"]
    week = series.build({"symbol": "600000.SH", "period": "week", "count": 30,
                         "indicators": [{"uid": "c", "id": "chips"}]}, now=AFTER)
    assert "日线" in week["indicators"][0]["error"]


def test_limit_alert_condition_and_export(market):
    o = al.check_operand({"kind": "indicator", "id": "limits", "output": "up"}, "右边")
    assert al.describe_operand(o) == "涨跌停 涨停"
    df = market.df[["date", "open", "high", "low", "close", "volume"]].copy()
    fr = al.Frame(df, "day", False, sym=parse_symbol("600000.SH"), adjust="none")
    got = al.operand_series(o, fr)
    want = np.floor(market.raw[-2] * 1.1 * 100 + 0.5 + 1e-9) / 100
    assert got[-1] == pytest.approx(want, abs=1e-4) and np.isnan(got[0])
    name, body, _ = extras.export({"symbol": "600000.SH", "count": 30, "indicators": [{"uid": "l", "id": "limits"}]},
                                  "csv", now=AFTER)
    head = body.decode("utf-8-sig").splitlines()[0]
    assert "涨跌停_涨停" in head and "涨跌停_次日涨停" in head


def test_loader_basis_cache_and_quote(market):
    sym = parse_symbol("600000.SH")
    df = market.df
    get = cnday.loader(sym, "day", "qfq")
    a, basis = get("limits", df)
    b, _ = get("limits", df)
    assert basis == "qfq" and a is b and market.calls["history"] == 1         # 一次请求里同样的只取一次
    t, _ = get("turnover", df)
    assert t.float_shares == pytest.approx(1e8) and "流通市值" in t.float_note
    assert cnday.loader(sym, "5m", "qfq")("limits", df)[1] == "none"           # 分钟线都不复权
    assert cnday.loader(sym, "day", "none")("limits", df)[1] == "none"
    etf = cnday.load(parse_symbol("510300.SH"), df["date"].iloc[0].date(), "limits")
    assert etf.etf_pct is None                                                  # 替身的行情里没有涨停价
