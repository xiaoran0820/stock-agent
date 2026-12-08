"""图表类型的换算（stockagent/server/chart/charttypes.py）：平均 K 线和五种不按时间的图，每种拿一小段价格手工走一遍。"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from stockagent.server.chart import charttypes as ct
from stockagent.server.chart.library import ChartError

from .conftest import make_frame


def closes(values, start="2024-01-02"):
    return make_frame(values, start=start)


def test_heikin_ashi_by_hand():
    df = make_frame([11, 12], opens=[10, 11], highs=[12, 13], lows=[9, 10])
    ha = ct.heikin_ashi(df)
    # 收 = (开+高+低+收)/4；开 = 上一根 (开+收)/2，第一根取 (开+收)/2
    assert ha["close"].tolist() == [(10 + 12 + 9 + 11) / 4, (11 + 13 + 10 + 12) / 4]
    assert ha["open"].tolist() == [(10 + 11) / 2, (10.5 + 10.5) / 2]
    assert ha["high"].tolist() == [12, 13]
    assert ha["low"].tolist() == [9, 10]
    assert ha["date"].tolist() == df["date"].tolist()


def test_renko_close():
    df = closes([10, 10.5, 11.2, 12.1, 11.5, 10.0, 9.4, 12.3])
    rows = ct.renko(df, 1.0)
    # 11.2 出一块（10→11）；12.1 再一块（11→12）；回落到 10 才够两格，从 11 画到 10；
    # 9.4 没到 9；12.3 够从 10 往上两格，从 11 画到 12
    assert rows == [(2, 10, 11, 10, 11, 1, 1), (3, 11, 12, 11, 12, 1, 1),
                    (5, 11, 11, 10, 10, -1, 1), (7, 11, 12, 11, 12, 1, 1)]


def test_renko_ohlc_path():
    df = make_frame([11.2], opens=[10], highs=[11.5], lows=[9.6])
    # 阳线按 开 → 低 → 高 → 收 走：先到 9.6（没满一格），再到 11.5（满一格往上）
    assert ct.renko(df, 1.0, "ohlc") == [(0, 10, 11, 10, 11, 1, 1)]
    df = make_frame([9.8], opens=[10], highs=[10.2], lows=[8.9])
    assert ct.renko(df, 1.0, "ohlc") == [(0, 10, 10, 9, 9, -1, 1)]


def test_kagi_lines_and_thickness():
    df = closes([10, 11, 12, 11.5, 10.8, 11.2, 12.5, 9])
    rows, styles = ct.kagi(df, 1.0)
    assert rows == [(1, 10, 12, 10, 12, 1, None), (4, 12, 12, 10.8, 10.8, -1, None),
                    (6, 10.8, 12.5, 10.8, 12.5, 1, None), (7, 12.5, 12.5, 9, 9, -1, None)]
    # 第一笔向上算粗；最后一笔跌破前一个腰 10.8，在 10.8 变细
    assert [s["yang"] for s in styles] == [True, True, True, True]
    assert [s["switch"] for s in styles] == [None, None, None, 10.8]
    assert styles[-1]["yang_end"] is False


def test_kagi_becomes_thick_above_shoulder():
    df = closes([10, 9, 10.5, 8.5, 11])
    rows, styles = ct.kagi(df, 1.0)
    # 先向下（细）；10.5 没过肩（还没有肩）；8.5 新低；11 越过前一个肩 10.5 → 在 10.5 变粗
    assert [r[4] for r in rows] == [9, 10.5, 8.5, 11]
    assert styles[0]["yang"] is False
    assert styles[-1]["switch"] == 10.5 and styles[-1]["yang_end"] is True


def test_point_figure():
    df = closes([10, 10.4, 11.2, 13.5, 12.8, 10.4, 9.2, 12.6])
    rows = ct.point_figure(df, 1.0, 3)
    # X 列：11.2 起第一格，13.5 加到 13（3 格）；回落要到 13 − 3 = 10 才换列：9.2 时画 O 12、11、10（3 格）
    # 12.6 不够从 10 往上 3 格（13），不换列
    assert rows == [(2, 10, 13, 10, 13, 1, 3), (6, 12, 12, 10, 10, -1, 3)]


def test_line_break():
    df = closes([10, 10, 11, 12, 11.5, 13, 9.5, 12.8, 8])
    rows = ct.line_break(df, 3)
    assert rows == [(2, 10, 11, 10, 11, 1, None), (3, 11, 12, 11, 12, 1, None), (5, 12, 13, 12, 13, 1, None),
                    (6, 12, 12, 9.5, 9.5, -1, None), (8, 9.5, 9.5, 8, 8, -1, None)]


def test_range_bars_exact_height():
    df = closes([10, 10.4, 11.3, 12.6, 12.0, 11.5, 10.9])
    rows = ct.range_bars(df, 1.0)
    assert [r[:6] for r in rows] == [(2, 10, 11, 10, 11, 1), (3, 11, 12, 11, 12, 1), (5, 12, 12.6, 11.6, 11.6, -1)]
    for r in rows:
        assert r[2] - r[3] == pytest.approx(1.0)


def test_default_box_is_atr_rounded_to_tick():
    df = make_frame([10.0] * 30, opens=[10.0] * 30, highs=[10.25] * 30, lows=[9.75] * 30)
    assert ct.default_box(df, 0.01) == pytest.approx(0.5)
    df = make_frame([10.0] * 30, opens=[10.0] * 30, highs=[10.0617] * 30, lows=[10.0] * 30)
    assert ct.default_box(df, 0.01) == pytest.approx(0.06)
    df = make_frame([10.0] * 30)
    assert ct.default_box(df, 0.01) == pytest.approx(0.01)            # 一点不动也至少一个价位


def test_min_tick():
    assert ct.min_tick("stock", 12.3) == 0.01
    assert ct.min_tick("etf", 3.2) == 0.001
    assert ct.min_tick("stock", 0.8) == 0.001


def test_project_and_frame(random_frame):
    opt = ct.parse_options("renko", {})
    proj = ct.project(random_frame, "renko", opt, 0.01)
    assert proj.box > 0 and "ATR(14)" in proj.box_basis and proj.rows
    frame = ct.to_frame(random_frame, proj)
    assert len(frame) == len(proj.rows) and frame["volume"].isna().all()
    assert frame["date"].iloc[0] == random_frame["date"].iloc[proj.rows[0][0]]
    assert frame["date"].is_monotonic_increasing
    fixed = ct.project(random_frame, "renko", ct.parse_options("renko", {"box": 2.0}), 0.01)
    assert fixed.box == 2.0 and fixed.box_basis == "自己填的"
    kagi = ct.project(random_frame, "kagi", ct.parse_options("kagi", {}), 0.01)
    assert len(kagi.kagi) == len(kagi.rows) and "转向幅度" in kagi.box_basis
    for kind in ct.BRICK_TYPES:
        p = ct.project(random_frame, kind, ct.parse_options(kind, {"source": "ohlc"}), 0.01)
        assert p.rows, kind
        assert all(r[2] >= r[3] - 1e-9 for r in p.rows)


def test_bricks_only_use_past_bars(random_frame):
    """回放：截断数据换算出来的，是全量换算结果的开头一段（最后一块可能还在延长，不比）。"""
    for kind in ("renko", "point_figure", "line_break", "range"):
        full = ct.project(random_frame, kind, ct.parse_options(kind, {"box": 1.5}), 0.01).rows
        part = ct.project(random_frame.iloc[:200], kind, ct.parse_options(kind, {"box": 1.5}), 0.01).rows
        done = [r for r in part if r[0] < 199]
        assert full[:len(done) - 1] == done[:-1], kind


def test_limits():
    df = closes([10, 30])
    with pytest.raises(ChartError, match="格子太小"):
        ct.renko(df, 0.001)
    with pytest.raises(ChartError, match="格子太小"):
        ct.point_figure(df, 0.001)
    with pytest.raises(ChartError, match="范围太小"):
        ct.range_bars(df, 0.001)
    many = closes(list(np.tile([10.0, 15.0], 3000)))      # 每根 4 块左右，共 2 万多
    with pytest.raises(ChartError, match="超过"):
        ct.renko(many, 1.0)


def test_parse_options_checks():
    with pytest.raises(ChartError, match="价格来源"):
        ct.parse_options("renko", {"source": "hl2"})
    with pytest.raises(ChartError, match="正数"):
        ct.parse_options("renko", {"box": 0})
    with pytest.raises(ChartError, match="正数"):
        ct.parse_options("renko", {"box": "1"})
    with pytest.raises(ChartError, match="转向格数"):
        ct.parse_options("point_figure", {"reversal": 0})
    with pytest.raises(ChartError, match="新价线根数"):
        ct.parse_options("line_break", {"lines": 2.5})
    with pytest.raises(ChartError, match="不是不按时间"):
        ct.project(closes([1, 2]), "candles", ct.Options(), 0.01)
    assert ct.parse_options("point_figure", {"reversal": 2, "box": 1}).reversal == 2


def test_types_table():
    ids = [t[0] for t in ct.TYPES]
    assert set(ids) == set(ct.TIME_TYPES) | set(ct.BRICK_TYPES)
    assert {"candles", "hollow", "bars", "line", "area", "baseline", "heikin_ashi", "renko", "kagi",
            "point_figure", "line_break", "range"} <= set(ids)
    assert isinstance(pd.DataFrame(ct.TYPES), pd.DataFrame)
