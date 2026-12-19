"""图表的指标库（stockagent/server/chart/library.py）。

每个指标在 10 根的小样本上和手算的数核对：期望值写成用原始价格算的式子（看得出是怎么算的），
不调库里的函数；几个一步一步递推的（SAR、超级趋势、DMI）照参考写法手工走了一遍，中间数写在注释里。
另外对全部指标查：输出长度、截断一致（回放时截断数据算出来的和全量算完再截断的一样）、参数检查、说明文字。
"""

from __future__ import annotations

import json
import math

import numpy as np
import pandas as pd
import pytest

from stockagent.server.chart import library as lib

from .conftest import make_frame

O = [10.0, 10.5, 11.0, 10.8, 11.5, 12.0, 11.6, 11.2, 11.8, 12.4]
H = [10.6, 11.2, 11.4, 11.3, 12.1, 12.5, 12.0, 11.9, 12.5, 12.9]
L = [9.8, 10.3, 10.7, 10.5, 11.2, 11.7, 11.1, 10.9, 11.5, 12.1]
C = [10.4, 11.0, 10.9, 11.1, 11.9, 11.8, 11.3, 11.7, 12.3, 12.6]
V = [100, 120, 90, 110, 150, 130, 80, 100, 140, 160]


@pytest.fixture
def small() -> pd.DataFrame:
    df = make_frame(C, O, H, L)          # 2024-01-02 起的 10 个工作日
    df["volume"] = np.asarray(V, dtype=float)
    return df


def run(ind_id, df, ctx=None, **params):
    return lib.compute(ind_id, params, df, ctx)["outputs"]


def near(a, b, tol=1e-9):
    return a == pytest.approx(b, abs=tol)


def tp(i):
    return (H[i] + L[i] + C[i]) / 3


# ------------------------------------------------------------------ 均线 ----

def test_ma_and_disabled_lines(small):
    out = run("ma", small, n1=3, n2=0, n3=0, n4=0)
    assert np.isnan(out["ma1"][:2]).all()
    assert near(out["ma1"][2], (10.4 + 11.0 + 10.9) / 3)
    assert near(out["ma1"][9], (11.7 + 12.3 + 12.6) / 3)
    assert np.isnan(out["ma2"]).all() and np.isnan(out["ma4"]).all()


def test_ema_tongdaxin_starts_from_first_bar(small):
    e = run("ema", small, n1=3, n2=0)["ema1"]          # Y = (2X + 2Y')/4
    assert near(e[0], 10.4)
    assert near(e[1], (2 * 11.0 + 2 * 10.4) / 4)
    assert near(e[2], (2 * 10.9 + 2 * 10.7) / 4)
    assert near(e[3], (2 * 11.1 + 2 * 10.8) / 4)


def test_wma(small):
    w = run("wma", small, n=3)["wma"]
    assert np.isnan(w[1])
    assert near(w[2], (1 * 10.4 + 2 * 11.0 + 3 * 10.9) / 6)
    assert near(w[3], (1 * 11.0 + 2 * 10.9 + 3 * 11.1) / 6)


def test_hma(small):
    h = run("hma", small, n=4)["hma"]                   # WMA(2·WMA(C,2) − WMA(C,4), 2)
    inner3 = 2 * (10.9 + 2 * 11.1) / 3 - (10.4 + 2 * 11.0 + 3 * 10.9 + 4 * 11.1) / 10
    inner4 = 2 * (11.1 + 2 * 11.9) / 3 - (11.0 + 2 * 10.9 + 3 * 11.1 + 4 * 11.9) / 10
    assert np.isnan(h[3])
    assert near(h[4], (inner3 + 2 * inner4) / 3)


def test_smma_wilder_seeded_with_sma(small):
    s = run("smma", small, n=3)["smma"]
    first = (10.4 + 11.0 + 10.9) / 3
    assert np.isnan(s[1]) and near(s[2], first)
    assert near(s[3], 11.1 / 3 + first * 2 / 3)


def test_vwma(small):
    v = run("vwma", small, n=3)["vwma"]
    assert near(v[2], (10.4 * 100 + 11.0 * 120 + 10.9 * 90) / (100 + 120 + 90))


def test_vwap_resets_each_period(small):
    out = run("vwap", small, {"period": "day"}, anchor="week", bands=1.0)
    # 2024-01-02（周二）起：第 0~3 根是第一周，第 4~8 根第二周，第 9 根第三周
    vw1 = (tp(0) * 100 + tp(1) * 120) / 220
    sd1 = math.sqrt((tp(0) ** 2 * 100 + tp(1) ** 2 * 120) / 220 - vw1 ** 2)
    assert near(out["vwap"][0], tp(0)) and near(out["vwap"][1], vw1)
    assert near(out["upper"][1], vw1 + sd1) and near(out["lower"][1], vw1 - sd1)
    assert near(out["vwap"][4], tp(4)) and near(out["upper"][4], tp(4), 1e-6)       # 新的一周重新起算
    assert near(out["vwap"][9], tp(9))
    whole = run("vwap", small, {"period": "day"}, anchor="auto", bands=0)       # 日线自动按月：一个月里一直累加
    assert near(whole["vwap"][9], sum(tp(i) * V[i] for i in range(10)) / sum(V))
    assert np.isnan(whole["upper"]).all()


# ------------------------------------------------------------------ 通道 ----

def test_boll_sample_std(small):
    out = run("boll", small, n=3, k=2.0)
    mid = (10.4 + 11.0 + 10.9) / 3
    sd = math.sqrt(sum((x - mid) ** 2 for x in (10.4, 11.0, 10.9)) / 2)
    assert near(out["mid"][2], mid) and near(out["upper"][2], mid + 2 * sd) and near(out["lower"][2], mid - 2 * sd)


def test_keltner(small):
    out = run("keltner", small, n=3, atr_n=2, mult=2.0)
    # 真实波幅 0.8（第一根取高−低）、0.9、0.7；Wilder ATR(2)：0.85、0.7/2 + 0.85/2
    atr2 = 0.7 / 2 + 0.85 / 2
    mid2 = (2 * 10.9 + 2 * ((2 * 11.0 + 2 * 10.4) / 4)) / 4
    assert near(out["mid"][2], mid2)
    assert near(out["upper"][2], mid2 + 2 * atr2) and near(out["lower"][2], mid2 - 2 * atr2)
    assert np.isnan(out["upper"][0])


def test_donchian(small):
    out = run("donchian", small, n=3)
    assert near(out["upper"][2], 11.4) and near(out["lower"][2], 9.8) and near(out["mid"][2], (11.4 + 9.8) / 2)


def test_ichimoku_values_and_offsets(small):
    res = lib.compute("ichimoku", {"conv": 2, "base": 3, "span_b": 4, "disp": 2}, small)
    out = res["outputs"]
    assert near(out["tenkan"][1], (11.2 + 9.8) / 2)
    assert near(out["kijun"][2], (11.4 + 9.8) / 2)
    assert near(out["senkou_a"][2], ((11.4 + 10.3) / 2 + (11.4 + 9.8) / 2) / 2)
    assert near(out["senkou_b"][3], (11.4 + 9.8) / 2)
    assert out["chikou"].tolist() == C
    offsets = {o.key: lib.offset_of(o, res["params"]) for o in res["spec"].outputs}
    assert offsets == {"tenkan": 0, "kijun": 0, "senkou_a": 1, "senkou_b": 1, "chikou": -1}


# ------------------------------------------------------------------ 趋势 ----

def test_psar_follows_tradingview_reference(small):
    sar = run("psar", small, start=0.02, inc=0.02, max=0.2)["sar"]
    # 第 1 根收盘比第 0 根高 → 从上升开始，SAR 起点 = 第 0 根最低 9.8，极值 = 11.2
    # 1: 9.8 + 0.02·1.4 = 9.828，再和前一根最低比 → 9.8
    # 2: 9.828；新高 11.4 → 加速 0.04；和前两根最低比 → 9.8
    # 3: 9.8 + 0.04·1.6 = 9.864
    # 4: 9.864 + 0.04·(11.4 − 9.864) = 9.92544；新高 12.1 → 0.06
    # 5: 9.92544 + 0.06·(12.1 − 9.92544)；新高 12.5 → 0.08
    s5 = 9.92544 + 0.06 * (12.1 - 9.92544)
    s6 = s5 + 0.08 * (12.5 - s5)
    assert np.isnan(sar[0])
    assert near(sar[1], 9.8) and near(sar[2], 9.8) and near(sar[3], 9.864) and near(sar[4], 9.92544)
    assert near(sar[5], s5) and near(sar[6], s6)


def test_psar_reversal():
    df = make_frame([9.5, 10.5, 11.5, 9.5, 8.5], highs=[10, 11, 12, 11, 9], lows=[9, 10, 11, 9, 8],
                    opens=[9.5, 10.5, 11.5, 9.5, 8.5])
    sar = run("psar", df, start=0.02, inc=0.02, max=0.2)["sar"]
    # 3: 9 + 0.04·(12 − 9) = 9.12 > 当根最低 9 → 转向下降，SAR = max(当根最高 11, 极值 12) = 12
    # 4: 12 + 0.02·(9 − 12) = 11.94，再和前两根最高比 → 12
    assert np.isnan(sar[0]) and sar[1:].tolist() == pytest.approx([9, 9, 12, 12])


def test_supertrend(small):
    out = run("supertrend", small, atr_n=2, mult=1.0)
    # ATR(2) Wilder：—、0.85、0.775、0.7875、0.89375、0.846875；中价 (高+低)/2
    # 1：上轨 10.75+0.85=11.6，前一根没有 ATR → 先算向下，线取上轨 11.6
    # 2、3：上轨收紧不了（11.825、11.6875 都不比 11.6 低，昨收也没上 11.6）→ 11.6
    # 4：收盘 11.9 > 11.6 → 转向上，线取下轨 11.65 − 0.89375 = 10.75625
    # 5：下轨 12.1 − 0.846875 = 11.253125 比前值高 → 抬上去
    assert np.isnan(out["line"][0])
    assert out["line"][1:6].tolist() == pytest.approx([11.6, 11.6, 11.6, 10.75625, 11.253125])
    assert out["direction"][1:6].tolist() == [-1, -1, -1, 1, 1]
    assert np.isnan(out["up"][3]) and near(out["up"][4], 10.75625)
    assert near(out["down"][3], 11.6) and np.isnan(out["down"][4])


def test_pivots_use_previous_month():
    df = make_frame(C, O, H, L, start="2024-01-30")        # 第 0、1 根在 1 月，之后是 2 月
    out = run("pivots", df, {"period": "day"}, anchor="auto")
    hh, ll, cc = 11.2, 9.8, 11.0
    p = (hh + ll + cc) / 3
    assert np.isnan(out["p"][:2]).all()
    assert near(out["p"][2], p) and near(out["p"][9], p)
    assert near(out["r1"][5], 2 * p - ll) and near(out["s1"][5], 2 * p - hh)
    assert near(out["r2"][5], p + (hh - ll)) and near(out["s2"][5], p - (hh - ll))
    assert near(out["r3"][5], hh + 2 * (p - ll)) and near(out["s3"][5], ll - 2 * (hh - p))


def test_dmi_wilder(small):
    out = run("dmi", small, n=2, m=2)
    # +DM：—、0.6、0.2、0、0.8；−DM：—、0、0、0.2、0；TR：—、0.9、0.7、0.8、1.0
    # Wilder(2)：TR 0.8、0.8、0.9；+DM 0.4、0.2、0.5；−DM 0、0.1、0.05
    assert np.isnan(out["pdi"][1])
    assert out["pdi"][2:5].tolist() == pytest.approx([50, 25, 0.5 / 0.9 * 100])
    assert out["mdi"][2:5].tolist() == pytest.approx([0, 12.5, 0.05 / 0.9 * 100])
    dx2, dx3 = 1.0, 12.5 / 37.5
    dx4 = abs(0.5 - 0.05) / (0.5 + 0.05)
    assert np.isnan(out["adx"][2])
    assert near(out["adx"][3], 100 * (dx2 + dx3) / 2) and near(out["adx"][4], 100 * (dx4 / 2 + (dx2 + dx3) / 4))


# ------------------------------------------------------------------ 摆动 ----

def test_macd(small):
    out = run("macd", small, fast=2, slow=3, signal=2)
    f = [10.4, 10.4 + 2 / 3 * 0.6]
    f.append(f[1] + 2 / 3 * (10.9 - f[1]))
    s = [10.4, 10.7, 10.8]
    dif = [a - b for a, b in zip(f, s)]
    dea = [0.0, 2 / 3 * dif[1]]
    dea.append(dea[1] + 2 / 3 * (dif[2] - dea[1]))
    assert out["dif"][:3].tolist() == pytest.approx(dif)
    assert out["dea"][:3].tolist() == pytest.approx(dea)
    assert out["macd"][:3].tolist() == pytest.approx([2 * (a - b) for a, b in zip(dif, dea)])


def test_rsi_tongdaxin(small):
    out = run("rsi", small, n1=2, n2=0, n3=0)
    # 涨跌：0.6、−0.1、0.2；SMA(·,2,1)：涨 0.6、0.3、0.25；绝对值 0.6、0.35、0.275
    assert np.isnan(out["rsi1"][:2]).all()
    assert near(out["rsi1"][2], 100 * 0.3 / 0.35) and near(out["rsi1"][3], 100 * 0.25 / 0.275)
    c = run("rsi_centered", small, n=2)["crsi"]
    assert near(c[2], 0.3 / 0.35 * 2 - 1)


def test_kdj(small):
    out = run("kdj", small, n=3, m1=3, m2=3)
    rsv = [(10.4 - 9.8) / (10.6 - 9.8) * 100, (11.0 - 9.8) / (11.2 - 9.8) * 100, (10.9 - 9.8) / (11.4 - 9.8) * 100]
    k = [rsv[0]]
    for r in rsv[1:]:
        k.append((r + 2 * k[-1]) / 3)
    d = [k[0]]
    for x in k[1:]:
        d.append((x + 2 * d[-1]) / 3)
    assert out["k"][:3].tolist() == pytest.approx(k)
    assert out["d"][:3].tolist() == pytest.approx(d)
    assert near(out["j"][2], 3 * k[2] - 2 * d[2])


def test_stoch(small):
    out = run("stoch", small, k=3, d=2)
    k2 = 100 * (10.9 - 9.8) / (11.4 - 9.8)
    k3 = 100 * (11.1 - 10.3) / (11.4 - 10.3)
    assert near(out["k"][2], k2) and near(out["k"][3], k3) and near(out["d"][3], (k2 + k3) / 2)


def test_stoch_rsi(random_frame):
    out = run("stoch_rsi", random_frame, rsi_n=14, stoch_n=14, k=3, d=3)
    r = run("rsi", random_frame, n1=14, n2=0, n3=0)["rsi1"]
    rs = pd.Series(r)
    lo, hi = rs.rolling(14).min(), rs.rolling(14).max()
    k = (100 * (rs - lo) / (hi - lo)).rolling(3).mean()
    np.testing.assert_allclose(out["k"], k.to_numpy(), equal_nan=True)
    np.testing.assert_allclose(out["d"], k.rolling(3).mean().to_numpy(), equal_nan=True)
    assert np.nanmin(out["k"]) >= 0 and np.nanmax(out["k"]) <= 100


def test_cci(small):
    cci = run("cci", small, n=3)["cci"]
    t = [tp(0), tp(1), tp(2)]
    m = sum(t) / 3
    md = sum(abs(x - m) for x in t) / 3
    assert near(cci[2], (t[2] - m) / (0.015 * md))


def test_wr_tongdaxin_positive(small):
    out = run("wr", small, n1=3, n2=0)
    assert near(out["wr1"][2], 100 * (11.4 - 10.9) / (11.4 - 9.8))
    assert np.isnan(out["wr2"]).all()


def test_ao(small):
    ao = run("ao", small, fast=2, slow=3)["ao"]
    hl = [(h + l) / 2 for h, l in zip(H, L)]
    assert near(ao[2], (hl[1] + hl[2]) / 2 - (hl[0] + hl[1] + hl[2]) / 3)


def test_mtm_roc(small):
    m = run("mtm", small, n=2, m=2)
    assert near(m["mtm"][2], 10.9 - 10.4) and near(m["mamtm"][3], ((10.9 - 10.4) + (11.1 - 11.0)) / 2)
    r = run("roc", small, n=2, m=2)
    r2, r3 = 100 * (10.9 - 10.4) / 10.4, 100 * (11.1 - 11.0) / 11.0
    assert near(r["roc"][2], r2) and near(r["maroc"][3], (r2 + r3) / 2)


def test_ultimate_oscillator(small):
    uo = run("uo", small, n1=1, n2=2, n3=3)["uo"]
    # 买压 = 收 − min(低, 昨收)，区间 = max(高, 昨收) − min(低, 昨收)
    bp = {1: 11.0 - 10.3, 2: 10.9 - 10.7, 3: 11.1 - 10.5}
    tr = {1: 11.2 - 10.3, 2: 11.4 - 10.7, 3: 11.3 - 10.5}
    a1 = bp[3] / tr[3]
    a2 = (bp[2] + bp[3]) / (tr[2] + tr[3])
    a3 = (bp[1] + bp[2] + bp[3]) / (tr[1] + tr[2] + tr[3])
    assert np.isnan(uo[2])
    assert near(uo[3], 100 / 7 * (4 * a1 + 2 * a2 + a3))


def test_chop(small):
    chop = run("chop", small, n=2)["chop"]
    ratio = (0.9 + 0.7) / (max(11.2, 11.4) - min(10.3, 10.7))
    assert near(chop[2], 100 * math.log10(ratio) / math.log10(2))


def test_bias(small):
    out = run("bias", small, n1=3, n2=0, n3=0)
    m = (10.4 + 11.0 + 10.9) / 3
    assert near(out["bias1"][2], 100 * (10.9 - m) / m)


def test_trix(small):
    out = run("trix", small, n=2, m=2)

    def ema_loop(xs, n):
        y = [xs[0]]
        for x in xs[1:]:
            y.append((2 * x + (n - 1) * y[-1]) / (n + 1))
        return y

    tr = ema_loop(ema_loop(ema_loop(C, 2), 2), 2)
    t = [100 * (tr[i] - tr[i - 1]) / tr[i - 1] for i in range(1, 10)]
    assert np.isnan(out["trix"][0])
    assert out["trix"][1:].tolist() == pytest.approx(t)
    assert near(out["matrix"][2], (t[0] + t[1]) / 2)


def test_dma(small):
    out = run("dma", small, n1=2, n2=3, m=2)
    d2 = (11.0 + 10.9) / 2 - (10.4 + 11.0 + 10.9) / 3
    d3 = (10.9 + 11.1) / 2 - (11.0 + 10.9 + 11.1) / 3
    assert near(out["dif"][2], d2) and near(out["difma"][3], (d2 + d3) / 2)


def test_psy(small):
    out = run("psy", small, n=3, m=2)
    # 比前一根高：第 1 根是、第 2 根不是、第 3 根是、第 4 根是（第 0 根没有前一根，不算上涨）
    assert near(out["psy"][2], 100 / 3) and near(out["psy"][3], 200 / 3) and near(out["psy"][4], 200 / 3)
    assert near(out["psyma"][3], 50)


def test_brar(small):
    out = run("brar", small, n=2)
    br = 100 * (max(0, 11.2 - 10.4) + max(0, 11.4 - 11.0)) / (max(0, 10.4 - 10.3) + max(0, 11.0 - 10.7))
    ar = 100 * ((11.2 - 10.5) + (11.4 - 11.0)) / ((10.5 - 10.3) + (11.0 - 10.7))
    assert np.isnan(out["br"][1])
    assert near(out["br"][2], br) and near(out["ar"][2], ar)


# ------------------------------------------------------------------ 波动 ----

def test_atr_tongdaxin_simple_average(small):
    atr = run("atr", small, n=2)["atr"]
    assert np.isnan(atr[0]) and near(atr[1], (0.8 + 0.9) / 2) and near(atr[2], (0.9 + 0.7) / 2)


def test_stddev_and_hv(small):
    sd = run("stddev", small, n=3)["std"]
    m = (10.4 + 11.0 + 10.9) / 3
    assert near(sd[2], math.sqrt(sum((x - m) ** 2 for x in (10.4, 11.0, 10.9)) / 2))
    r1, r2 = 11.0 / 10.4 - 1, 10.9 / 11.0 - 1
    for period, k in (("day", 250), ("week", 52), ("month", 12)):
        hv = run("hv", small, {"period": period}, n=2)["hv"]
        assert np.isnan(hv[1])
        assert near(hv[2], abs(r1 - r2) / math.sqrt(2) * math.sqrt(k) * 100)


# ------------------------------------------------------------------ 成交量 ----

def test_volume(small):
    out = run("volume", small, m1=2, m2=0)
    assert out["vol"].tolist() == V and near(out["mavol1"][1], 110) and np.isnan(out["mavol2"]).all()


def test_obv(small):
    out = run("obv", small, m=2)
    assert out["obv"][:4].tolist() == [0, 120, 120 - 90, 120 - 90 + 110]
    assert near(out["maobv"][3], (30 + 140) / 2)


def test_ad_and_cmf(small):
    clv0 = ((10.4 - 9.8) - (10.6 - 10.4)) / (10.6 - 9.8)
    clv1 = ((11.0 - 10.3) - (11.2 - 11.0)) / (11.2 - 10.3)
    ad = run("ad", small)["ad"]
    assert near(ad[0], clv0 * 100) and near(ad[1], clv0 * 100 + clv1 * 120)
    cmf = run("cmf", small, n=2)["cmf"]
    assert near(cmf[1], (clv0 * 100 + clv1 * 120) / 220)


def test_ad_flat_bar_counts_zero():
    df = make_frame([10, 10], opens=[10, 10], highs=[10, 10.5], lows=[10, 9.5])
    assert run("ad", df)["ad"].tolist() == [0, 0]


def test_mfi(small):
    mfi = run("mfi", small, n=2)["mfi"]
    pos2 = tp(1) * 120 + tp(2) * 90                 # 第 1、2 根典型价都比上一根高
    neg3 = tp(3) * 110                              # 第 3 根低
    assert np.isnan(mfi[1])                          # 窗口含第 0 根（没有上一根）
    assert near(mfi[2], 100)
    assert near(mfi[3], 100 - 100 / (1 + (tp(2) * 90) / neg3))
    assert pos2 > 0


def test_rvol(small):
    rv = run("rvol", small, n=2)["rvol"]
    assert np.isnan(rv[1]) and near(rv[2], 90 / ((100 + 120) / 2))


def test_vr(small):
    out = run("vr", small, n=2, m=2)
    v2 = 100 * (2 * 120) / (2 * 90)                 # 第 1 根涨、第 2 根跌
    v3 = 100 * (2 * 110) / (2 * 90)                 # 第 2 根跌、第 3 根涨
    assert np.isnan(out["vr"][1])
    assert near(out["vr"][2], v2) and near(out["vr"][3], v3) and near(out["mavr"][3], (v2 + v3) / 2)


def test_volume_profile_by_hand():
    df = make_frame([12, 11], opens=[10, 11], highs=[12, 11], lows=[10, 11])
    df["volume"] = [100.0, 50.0]
    vp = lib.volume_profile(df, 0, 1, rows=2, value_area=70)
    # 第 0 根 10~12 均分到两格各 50；第 1 根一字线 11 记进上面那格（11~12）
    assert [r["volume"] for r in vp["rows"]] == pytest.approx([50, 100])
    assert [r["up"] for r in vp["rows"]] == pytest.approx([50, 100])
    assert vp["poc"] == pytest.approx(11.5) and vp["val"] == pytest.approx(10) and vp["vah"] == pytest.approx(12)
    assert vp["total"] == pytest.approx(150) and vp["bars"] == 2


def test_volume_profile_ranges(random_frame):
    fixed = lib.compute("vp_fixed", {"bars": 50, "rows": 10, "va": 70}, random_frame)["profile"]
    assert fixed["bars"] == 50 and len(fixed["rows"]) == 10
    assert fixed["total"] == pytest.approx(random_frame["volume"].iloc[-50:].sum())
    inside = sum(r["volume"] for r in fixed["rows"] if r["lo"] >= fixed["val"] - 1e-9 and r["hi"] <= fixed["vah"] + 1e-9)
    assert inside >= 0.7 * fixed["total"] - 1e-6
    d = random_frame["date"].dt.strftime("%Y-%m-%d")
    vis = lib.compute("vp_visible", {"rows": 12, "va": 70}, random_frame,
                      {"visible": {"from": d.iloc[100], "to": d.iloc[149]}})["profile"]
    assert vis["bars"] == 50 and vis["start"] == d.iloc[100] and vis["end"] == d.iloc[149]


# ------------------------------------------------------------------ 全部指标 ----

def _defaults(spec):
    return {p.key: p.default for p in spec.params}


def test_catalog_covers_talyx_target_and_is_json():
    cat = lib.catalog()
    assert len(cat) >= 43
    assert len({c["id"] for c in cat}) == len(cat)
    json.dumps(cat, ensure_ascii=False)
    for c in cat:
        assert c["basis"] and c["description"] and c["category"] in lib.CATEGORIES
        assert c["placement"] in ("price", "price_bottom", "pane")


# 衍生品三个要行情模块的数据（只给得了最近若干条），截断和全量取到的不是同一段，在 test_chart_derivs.py 里另测；
# 「A 股」那组（涨跌停、筹码）要日线的不复权收盘和复权因子，在 test_chart_cnextras.py 里另测
@pytest.mark.parametrize("spec", [s for s in lib.INDICATORS if not s.profile and s.category not in ("衍生品", "A 股")],
                         ids=lambda s: s.id)
def test_every_indicator_is_causal(spec, random_frame):
    """回放时截断数据算出来的，要和全量算完再截断的一样（任何一根只用那根及以前的数据）。"""
    ctx = {"period": "day"}
    full = lib.compute(spec.id, {}, random_frame, ctx)["outputs"]
    for cut in (60, 233):
        part = lib.compute(spec.id, {}, random_frame.iloc[:cut].reset_index(drop=True), ctx)["outputs"]
        for key, values in part.items():
            assert len(values) == cut
            np.testing.assert_allclose(values, full[key][:cut], rtol=1e-9, atol=1e-9, equal_nan=True,
                                       err_msg=f"{spec.id}.{key}")
    tail = {k: v[-1] for k, v in full.items() if spec.outputs and k in {o.key for o in spec.outputs if o.style != "hidden"}}
    assert any(np.isfinite(v) for v in tail.values()), spec.id        # 默认参数下最后一根算得出来


def test_short_data_gives_nan_not_error(random_frame):
    tiny = random_frame.iloc[:3].reset_index(drop=True)
    for spec in lib.INDICATORS:
        if spec.id == "vp_session" or spec.category in ("衍生品", "A 股"):   # 要更小周期的 K 线、行情模块的数据、A 股的
            continue                                       # 日线，在 test_chart_svp.py、test_chart_derivs.py、test_chart_cnextras.py 里另测
        res = lib.compute(spec.id, {}, tiny, {"period": "day"})
        if not spec.profile:
            assert all(len(v) == 3 for v in res["outputs"].values())


def test_param_checks():
    with pytest.raises(lib.ChartError, match="没有这个指标"):
        lib.normalize("nope", {})
    with pytest.raises(lib.ChartError, match="没有参数"):
        lib.normalize("ma", {"x": 1})
    with pytest.raises(lib.ChartError, match="整数"):
        lib.normalize("rsi", {"n1": 2.5})
    with pytest.raises(lib.ChartError, match="之间"):
        lib.normalize("boll", {"n": 0})
    with pytest.raises(lib.ChartError, match="要是数字"):
        lib.normalize("boll", {"k": "2"})
    with pytest.raises(lib.ChartError, match="要是数字"):
        lib.normalize("boll", {"k": True})
    with pytest.raises(lib.ChartError, match="快线周期要小于慢线周期"):
        lib.normalize("macd", {"fast": 30})
    with pytest.raises(lib.ChartError, match="只能是"):
        lib.normalize("vwap", {"anchor": "day"})
    with pytest.raises(lib.ChartError, match="从短到长"):
        lib.normalize("uo", {"n1": 14, "n2": 7})
    spec, p = lib.normalize("macd", {"fast": 10.0})
    assert p == {"fast": 10, "slow": 26, "signal": 9} and isinstance(p["fast"], int)


def test_needs_volume(random_frame):
    df = random_frame.copy()
    df["volume"] = np.nan
    with pytest.raises(lib.ChartError, match="成交量"):
        lib.compute("obv", {}, df)
    lib.compute("macd", {}, df)


def test_warmup_and_labels():
    assert lib.warmup("macd", {"fast": 12, "slow": 26, "signal": 9}) == 26 * 3 + 10
    assert lib.warmup("ma", {"n1": 5, "n2": 10, "n3": 20, "n4": 600}) == 1000
    assert lib.warmup("obv", {"m": 30}) == 0
    assert lib.label("MA{n1}", {"n1": 5}) == "MA5"
    assert lib.label("RSI{x}", {}) == "RSI{x}"


def test_wording_in_catalog():
    text = json.dumps(lib.catalog(), ensure_ascii=False) + json.dumps(lib.NOT_DONE, ensure_ascii=False)
    for word in ("推荐", "建议买入", "建议卖出", "目标价", "必涨", "稳赚"):
        assert word not in text
