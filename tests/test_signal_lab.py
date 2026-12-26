"""阶段 0~1 的找规律工具（signal_lab.py）：财报"当时口径"、送转换算、月度面板不用未来数据、
择时标准化只看过去、过关判定。用合成数据，不联网。"""

import numpy as np
import pandas as pd
import pytest

from stockagent.backtest import signal_lab as sl


def days(start: str, n: int) -> np.ndarray:
    return pd.bdate_range(start, periods=n).to_numpy(dtype="datetime64[D]")


def test_fundamentals_wait_for_the_announcement_and_survive_a_split():
    d = days("2020-01-01", 300)
    factor = np.where(d >= np.datetime64("2020-07-01"), 1.0, 0.5)     # 7 月 1 日 10 送 10：之前的因子减半
    raw = np.where(d >= np.datetime64("2020-07-01"), 10.0, 20.0)      # 股价从 20 变 10，复权价不变
    close = raw * factor
    recs = [{"period": "2019-12-31", "notice": "2020-03-20", "growth": 5.0, "sales": 3.0, "eps": 2.0, "bps": 40.0}]
    f = sl.fundamentals_daily(recs, d, factor, "CN")
    at = {str(x): i for i, x in enumerate(d)}
    assert np.isnan(f["bps_adj"][at["2020-03-20"]])                   # 公告当天还看不到
    bp_before = f["bps_adj"][at["2020-03-23"]] / close[at["2020-03-23"]]
    bp_after = f["bps_adj"][at["2020-07-01"]] / close[at["2020-07-01"]]
    assert bp_before == pytest.approx(40.0 / 20.0) and bp_after == pytest.approx(bp_before)   # 送转前后可比
    assert f["eps_adj"][at["2020-07-01"]] / close[at["2020-07-01"]] == pytest.approx(2.0 / 20.0)
    assert f["fresh"][at["2020-03-23"]] == 0 and f["fresh"][at["2020-03-27"]] == 4


def test_trailing_eps_for_both_markets():
    fac = {p: 1.0 for p in ("2022-09-30", "2022-12-31", "2023-09-30", "2023-03-31", "2023-06-30",
                            "2023-12-31", "2024-03-31")}
    cn = {"2022-09-30": {"eps": 3.0}, "2022-12-31": {"eps": 4.0}, "2023-09-30": {"eps": 3.6}}
    assert sl._ttm(cn, "CN", fac) == pytest.approx(3.6 + 4.0 - 3.0)  # 累计口径：本期 + 上年全年 − 上年同期
    assert np.isnan(sl._ttm({"2023-09-30": {"eps": 3.6}}, "CN", fac))  # 缺上年的就算不出来
    us = {p: {"eps": 1.0} for p in ("2023-03-31", "2023-06-30", "2023-09-30", "2023-12-31")}
    assert sl._ttm(us, "US", fac) == pytest.approx(4.0)                # 单季报：最近四个季度相加
    gap = {p: {"eps": 1.0} for p in ("2022-09-30", "2023-06-30", "2023-09-30", "2023-12-31")}
    assert np.isnan(sl._ttm(gap, "US", fac))                           # 四个季度跨度太大：不算


def _prices(n=700, seed=1, market="CN"):
    rng = np.random.default_rng(seed)
    d = days("2018-01-01", n)
    c = 10 * np.exp(np.cumsum(rng.normal(0, 0.02, n)))
    return {"market": market, "kind": "stock", "quality": "total_return", "dates": d, "close": c, "raw": c.copy(),
            "factor": np.ones(n), "volume": rng.uniform(1e5, 1e6, n)}


def test_month_end_features_only_use_the_past():
    px = _prices()
    a = sl.stock_panel("X", px, [])
    cut = a["day"].iloc[12]
    later = px["dates"] > np.datetime64(cut.date(), "D")
    px2 = dict(px, close=np.where(later, px["close"] * 3.0, px["close"]))   # 把 cut 之后的价格全改掉
    b = sl.stock_panel("X", px2, [])
    k = a.index[a["day"] == cut][0]
    for f in ("mom", "rev", "long", "vol", "volchg"):
        np.testing.assert_allclose(a.loc[:k, f], b.loc[:k, f], equal_nan=True)   # 特征一样
    assert a.loc[k, "fwd"] != b.loc[k, "fwd"]                                   # 下个月的收益才变
    i = np.searchsorted(px["dates"], np.datetime64(a["day"].iloc[3].date(), "D"))
    j = np.searchsorted(px["dates"], np.datetime64(a["day"].iloc[4].date(), "D"))
    assert a["fwd"].iloc[3] == pytest.approx(px["close"][j] / px["close"][i] - 1)
    assert (a["date"].dt.is_month_end).all() and (a["day"] <= a["date"]).all()


def test_a_month_fully_suspended_gives_no_return_and_months_line_up():
    px = _prices(n=300)
    m = px["dates"].astype("datetime64[M]")
    keep = m != np.datetime64("2018-06")                                       # 6 月整月停牌
    keep &= ~((m == np.datetime64("2018-03")) & (px["dates"] > np.datetime64("2018-03-20")))  # 3 月底前停牌
    a = sl.stock_panel("X", {k: (v[keep] if isinstance(v, np.ndarray) else v) for k, v in px.items()}, [])
    by = a.set_index(a["date"].dt.strftime("%Y-%m"))
    assert np.isnan(by.loc["2018-05", "fwd"])                                   # 下个月一天都没交易：不算
    assert "2018-06" not in by.index
    assert by.loc["2018-03", "day"] == pd.Timestamp("2018-03-20")               # 月底前停牌：仍算 3 月这一行
    assert by.loc["2018-03", "date"] == pd.Timestamp("2018-03-31")


def test_timing_standardization_only_uses_earlier_months():
    rows = []
    for s in range(40):
        for m, d in enumerate(pd.date_range("2010-01-31", periods=60, freq="ME")):
            rows.append({"sym": s, "date": d, "x": float(m + s), "fwd": 0.0})
    p = pd.DataFrame(rows)
    ts = sl.timing_series(p, "x", window=12, min_obs=6)
    p2 = p.copy()
    p2.loc[p2["date"] > pd.Timestamp("2012-06-30"), "x"] = 999.0            # 后面的月份改掉
    ts2 = sl.timing_series(p2, "x", window=12, min_obs=6)
    early = ts["date"] <= pd.Timestamp("2012-06-30")
    np.testing.assert_allclose(ts.loc[early, "z"], ts2.loc[early.to_numpy()[:len(ts2)], "z"])


def test_verdict_needs_all_three_conditions():
    assert sl.verdict(3.5, 2.0, 2.5, 2.1)
    assert sl.verdict(-3.5, -1.0, -2.5, -2.2)                          # 负方向也算，只要一致
    assert not sl.verdict(2.9, 2.0, 2.0, 3.0)                          # 训练期不够显著
    assert not sl.verdict(3.5, 2.0, 2.5, 1.9)                          # 留出期不够
    assert not sl.verdict(3.5, 2.0, 2.5, -2.5)                         # 留出期方向反了
    assert not sl.verdict(3.5, -0.5, 4.0, 2.5)                         # 前后两半方向不一致
    assert not sl.verdict(np.nan, 1, 1, 1)


def test_a_planted_signal_is_found_and_noise_is_not():
    rng = np.random.default_rng(0)
    months = pd.date_range("2006-01-31", "2026-10-31", freq="ME")
    rows = []
    for d in months:
        nxt = d + pd.offsets.MonthEnd(1)
        signal = rng.normal(size=120)
        fwd = 0.02 * signal + rng.normal(0, 0.08, 120)                 # 截面上有真规律（IC 约 0.24）
        for s in range(120):
            rows.append({"sym": f"S{s}", "market": "CN", "date": d, "next": nxt,
                         "fwd": fwd[s], "mom": signal[s], "rev": rng.normal()})
    p = pd.DataFrame(rows)
    for f in sl.FEATURES:
        if f not in p:
            p[f] = np.nan
    res = {(r["feature"], r["view"]): r for r in sl.evaluate(p, "CN")}
    assert res[("mom", "截面")]["pass"] and res[("mom", "截面")]["stat"] > 0.15
    assert not res[("rev", "截面")]["pass"]
    assert res[("mom", "截面")]["hold_months"] >= 30 and res[("mom", "截面")]["months"] >= 200


def _quarters(start_year=2004, end_year=2026, rng=None, bps0=5.0):
    """合成 A 股累计口径的财报：每季一期，报告期后 25 天公告。"""
    recs = []
    for y in range(start_year, end_year + 1):
        for k, mmdd in enumerate(("03-31", "06-30", "09-30", "12-31")):
            period = pd.Timestamp(f"{y}-{mmdd}")
            notice = period + pd.Timedelta(days=(25 if k < 3 else 80) + int(rng.integers(0, 20)))   # 各家公告日不同
            if notice > pd.Timestamp("2026-11-20"):
                continue
            recs.append({"period": period.strftime("%Y-%m-%d"), "notice": notice.strftime("%Y-%m-%d"),
                         "growth": float(rng.normal(10, 20)), "sales": float(rng.normal(8, 10)),
                         "eps": 0.25 * (k + 1), "bps": bps0 + (y - start_year) * 0.5 + 0.1 * k})
    return recs


def test_valuation_check_agrees_with_a_vendor_computing_the_same_thing():
    rng = np.random.default_rng(3)
    px = _prices(n=900)
    px["factor"] = np.where(px["dates"] >= np.datetime64("2019-06-03"), 1.0, 0.5)   # 中途 10 送 10
    px["raw"] = px["close"] / px["factor"]
    recs = _quarters(2016, 2021, rng)
    f = sl.fundamentals_daily(recs, px["dates"], px["factor"], "CN")
    rows = []
    for i, d in enumerate(px["dates"]):                                # "东方财富"：未复权股价 ÷ 当时的每股数字
        if np.isfinite(f["bps_adj"][i]) and np.isfinite(f["eps_adj"][i]):
            k = sl._at(px["dates"], max(r["notice"] for r in recs if np.datetime64(r["notice"]) < d))
            scale = px["factor"][k] / px["factor"][i]                  # 公告以后送转过：每股数字要摊薄
            rows.append([str(d), px["raw"][i] / (f["eps_adj"][i] / px["factor"][i]),
                         px["raw"][i] / (f["bps_adj"][i] / px["factor"][i])])
    res = sl.valuation_check({"X": px}, {"X": recs}, {"X": rows})
    assert res["账面市值比"]["比值中位数"] == pytest.approx(1.0) and res["账面市值比"]["相关系数最低"] > 0.999
    assert res["盈利市值比"]["比值中位数"] == pytest.approx(1.0)


def test_report_runs_end_to_end_and_writes_clean_json(tmp_path, monkeypatch):
    import json
    import pickle
    rng = np.random.default_rng(5)
    cn, us = [f"6{i:05d}" for i in range(35)], [f"U{i}" for i in range(35)]
    prices, fund = {}, {}
    for k, code in enumerate(cn + us):
        px = _prices(n=5700, seed=k, market="CN" if code in cn else "US")
        px["dates"] = days("2004-11-01", 5700)
        prices[code] = px
        recs = _quarters(2004, 2026, rng, bps0=float(rng.uniform(2, 8)))
        if code in us:                                                  # 美股：单季报、没有每股净资产
            recs = [dict(r, eps=0.25, bps=None) for r in recs]
        fund[code] = recs
    prices["600099"] = {"error": "多次取不到"}
    monkeypatch.setattr(sl, "symbols", lambda: {"CN": cn + ["600099"], "US": us})
    (tmp_path / "p.pkl").write_bytes(pickle.dumps(prices))
    (tmp_path / "f.json").write_text(json.dumps(fund), encoding="utf-8")
    res = sl.report(str(tmp_path / "p.pkl"), str(tmp_path / "f.json"), log=lambda s: None)
    json.dumps(res, allow_nan=False)                                    # 没有 NaN 混进 JSON
    assert res["覆盖"]["CN"]["行情完整"] == 35 and res["覆盖"]["CN"]["没取全的"] == {"600099": "多次取不到"}
    views = {(r["market"], r["feature"], r["view"]) for r in res["检验"]}
    assert ("CN", "bp", "择时") in views and ("US", "bp", "截面") not in views   # 美股没有账面市值比
    assert len(res["检验"]) == 38 and res["过关数"].endswith("/ 38")
    assert "过关" in sl.table(res["检验"]).splitlines()[0]


def _timing_panel(beta: float, seed: int = 2):
    """全市场一起动的合成数据：所有股票的 bp 都跟着一个市场估值走，beta 控制它对下月收益有多大预测力。"""
    rng = np.random.default_rng(seed)
    months = pd.date_range("2003-01-31", "2026-10-31", freq="ME")
    level = np.cumsum(rng.normal(0, 0.3, len(months)))               # 市场估值慢慢漂移
    rows = []
    for m, d in enumerate(months):
        mkt = beta * (level[m] - level[max(0, m - 36):m + 1].mean()) + rng.normal(0, 0.05)
        for s in range(40):
            rows.append({"sym": f"S{s}", "market": "CN", "date": d, "next": d + pd.offsets.MonthEnd(1),
                         "bp": level[m] + rng.normal(0, 0.05), "fwd": mkt + rng.normal(0, 0.05)})
    return pd.DataFrame(rows)


def test_valuation_rule_uses_only_the_past_and_finds_a_planted_signal():
    p = _timing_panel(beta=0.05)
    res = sl.valuation_rule(p)
    assert res["训练期"]["规则夏普"] > res["训练期"]["一直满仓夏普"]
    assert 0.15 < res["训练期"]["满仓月份占比"] < 0.6
    p2 = p.copy()
    p2.loc[p2["date"] > pd.Timestamp("2015-06-30"), ["bp", "fwd"]] = 9.0           # 后面全改掉
    ts1 = sl.timing_series(p, "bp").set_index("date")["z"]
    ts2 = sl.timing_series(p2, "bp").set_index("date")["z"]
    early = ts1.index[ts1.index <= pd.Timestamp("2015-06-30")]
    np.testing.assert_allclose(ts1[early], ts2.reindex(early))


class _Resp:
    def __init__(self, text):
        self.text = text


def test_sina_factor_is_mapped_from_each_ex_date_on(monkeypatch):
    from stockagent.data import http
    text = ('var sz000001qfq={"total":3,"data":[{"d":"2020-03-02","f":"1.0000000000000000"},'
            '{"d":"2019-06-03","f":"2.0000000000000000"},{"d":"1900-01-01","f":"2.5000000000000000"}]}')
    seen = []
    monkeypatch.setattr(http, "get", lambda url, **kw: seen.append(url) or _Resp(text))
    d = np.array(["2019-05-31", "2019-06-03", "2020-02-28", "2020-03-02", "2020-03-03"], dtype="datetime64[D]")
    np.testing.assert_allclose(sl.sina_factor("000001", d), [0.4, 0.5, 0.5, 1.0, 1.0])
    assert seen == ["https://finance.sina.com.cn/realstock/company/sz000001/qfq.js"]
    sl.sina_factor("600000", d)
    assert "/sh600000/" in seen[-1]


def test_a_failed_factor_does_not_refetch_raw_prices_and_an_empty_stock_is_not_retried(tmp_path, monkeypatch):
    from stockagent.data.http import DataError
    d = days("2020-01-01", 30)
    raw_calls, factor_calls = [], []

    def raw(code):
        raw_calls.append(code)
        n = 0 if code == "600002" else 30
        return {"market": "CN", "kind": "stock", "dates": d[:n], "raw": np.full(n, 10.0), "volume": np.full(n, 1e5)}

    def factor(code, dates):
        factor_calls.append(code)
        if code == "600001" and factor_calls.count(code) < 3:
            raise DataError("新浪复权因子看不懂：600001")
        return np.ones(len(dates))

    monkeypatch.setattr(sl, "raw_bars", raw)
    monkeypatch.setattr(sl, "sina_factor", factor)
    from tests.conftest import skip_sleep
    skip_sleep(monkeypatch, sl)                                        # 重试前的等待不用真的等
    data = sl.fetch_prices(["600001", "600002", "600003"], str(tmp_path / "p.pkl"), log=lambda s: None, pause=0, cn_factor="sina")
    assert raw_calls == ["600001", "600002", "600003"]                 # 因子重试了两次，原始价只取了一遍
    assert factor_calls.count("600001") == 3 and data["600001"]["quality"] == "total_return"
    assert "没有取到" in data["600002"]["error"] and "600002" not in factor_calls
    again = sl.fetch_prices(["600001", "600002", "600003"], str(tmp_path / "p.pkl"), log=lambda s: None, pause=0, cn_factor="sina")
    assert raw_calls == ["600001", "600002", "600003"] and again.keys() == data.keys()     # 再跑一遍：都不用取了


def test_switching_cn_to_sina_reuses_stored_raw_prices(tmp_path, monkeypatch):
    import pickle
    px = _prices(n=50)
    stored = {"000001": dict(px, quality="total_return", source="腾讯复权数据"),
              "000002": dict(px, quality="raw", factor=np.ones(50)),
              "AAPL": dict(_prices(n=50, market="US"), quality="total_return", source="腾讯复权数据")}
    path = tmp_path / "p.pkl"
    path.write_bytes(pickle.dumps(stored))
    monkeypatch.setattr(sl, "raw_bars", lambda code: pytest.fail("原始价已经有了，不该重取"))
    monkeypatch.setattr(sl, "sina_factor", lambda code, dates: np.full(len(dates), 0.5))
    out = sl.fetch_prices(["000001", "000002", "AAPL"], str(path), log=lambda s: None, pause=0, cn_factor="sina")
    for code in ("000001", "000002"):
        assert out[code]["source"] == sl.SINA and out[code]["quality"] == "total_return"
        np.testing.assert_allclose(out[code]["close"], px["raw"] * 0.5)
    assert out["AAPL"]["source"] == "腾讯复权数据"                       # 美股不动


# ---------------------------------------------------------------- 估计幸存者偏差（2026-12-26） ----

def _history(index, base, changes=(), first="2006-01-02"):
    from stockagent.data import index_history as ih
    return ih.IndexHistory(index=index, source="测试名单", first=first, checked_to="2026-12-21", base=list(base),
                           changes=[dict(c) for c in changes])


def test_member_flags_follow_the_lists_on_the_day_the_features_are_taken():
    months = pd.date_range("2018-01-31", "2018-12-31", freq="ME")
    rows = [{"sym": s, "date": d, "day": d - pd.Timedelta(days=2)}
            for d in months for s in ("600009", "000003", "600001", "600002")]           # 故意不按股票排
    p = pd.DataFrame(rows)
    hs = _history("hs300", ["600001.SH", "600002.SH"],
                  [{"date": "2018-06-11", "added": ["000003.SZ"], "removed": ["600002.SH"]}])
    zz = _history("zz500", ["000003.SZ"], [{"date": "2018-06-11", "added": ["600002.SH"], "removed": ["000003.SZ"]},
                                           {"date": "2018-09-28", "added": [], "removed": ["600002.SH"]}], first="2018-03-05")
    got = p.assign(m=sl.member_flags(p, {"hs300": hs, "zz500": zz})).groupby("sym")["m"].apply(list).to_dict()
    assert got["600001"] == [True] * 12                       # 一直在沪深300
    assert got["600002"] == [True] * 8 + [False] * 4          # 6 月从沪深300 换到中证500，9-28 调出（那天已经不在）
    assert got["000003"] == [False] * 2 + [True] * 10         # 中证500 的名单 3 月才有；6 月换到沪深300
    assert got["600009"] == [False] * 12                      # 从来没进过
    assert sl.plain("600001.SH") == "600001" and sl.plain("430001.BJ") is None
    assert sl.ever_members({"hs300": _history("hs300", ["600001.SH", "430001.BJ"])}) == (["600001"], ["430001.BJ"])


def _monthly_panel(n=40, seed=3, months=("2006-01-31", "2026-10-31")):
    rng = np.random.default_rng(seed)
    rows = []
    for d in pd.date_range(*months, freq="ME"):
        signal = rng.normal(size=n)
        fwd = 0.02 * signal + rng.normal(0, 0.08, n)
        for s in range(n):
            rows.append({"sym": f"S{s:02d}", "market": "CN", "date": d, "next": d + pd.offsets.MonthEnd(1),
                         "fwd": fwd[s], "mom": signal[s], "rev": rng.normal()})
    p = pd.DataFrame(rows)
    for f in sl.FEATURES:
        if f not in p:
            p[f] = np.nan
    return p


def test_a_member_column_that_is_always_true_changes_nothing():
    p = _monthly_panel()
    plain, flagged = sl.evaluate(p, "CN"), sl.evaluate(p.assign(member=True), "CN", member="member")
    assert len(plain) == len(flagged) == 4
    for a, b in zip(plain, flagged):
        assert a.keys() == b.keys()
        for k in a:
            assert a[k] == b[k] or (a[k] != a[k] and b[k] != b[k]), k
    late = sl.evaluate(p, "CN", start="2007-01-31")           # 换训练期的起点：月数少了，留出期不动
    assert late[0]["months"] == plain[0]["months"] - 12 and late[0]["hold_months"] == plain[0]["hold_months"]


def test_timing_keeps_each_stocks_own_history_and_only_averages_members():
    p = _monthly_panel(n=40)
    months = sorted(p["date"].unique())
    newcomer = p["sym"].isin([f"S{s:02d}" for s in range(35, 40)])
    p = p.assign(member=~newcomer | (p["date"] >= months[60]))           # 后 5 只第 60 个月才进名单
    ts = sl.timing_series(p, "mom", member="member").set_index("date")
    assert ts.loc[months[59], "n"] == 35 and ts.loc[months[60], "n"] == 40   # 进名单的当月就有值：标准化用的是它自己以前的数
    everyone = sl.timing_series(p, "mom").set_index("date")
    assert everyone.loc[months[59], "n"] == 40
    early = sl.timing_series(p[~newcomer], "mom").set_index("date")       # 前 35 只自己算一遍：进名单以前两边一样
    np.testing.assert_allclose(ts.loc[months[30]:months[59], "z"], early.loc[months[30]:months[59], "z"])
    assert ts.loc[months[60], "z"] != pytest.approx(early.loc[months[60], "z"])


def test_bias_compares_todays_list_with_the_lists_at_the_time(tmp_path, monkeypatch):
    import json
    import pickle
    from stockagent.data import index_history as ih
    rng = np.random.default_rng(7)
    today = [f"6{i:05d}" for i in range(40)]
    gone = [f"0{i:05d}" for i in range(1, 21)]                # 2015 年被调出的 20 只，行情到 2015 年底
    prices, fund = {}, {}
    for k, code in enumerate(today + gone):
        n = 5700 if code in today else 2900
        px = _prices(n=n, seed=k)
        px["dates"] = days("2004-11-01", n)
        if code in gone:                                      # 后来被调出的：在名单里的时候就一路走低
            drag = np.exp(-0.0012 * np.arange(n))
            px["close"], px["raw"] = px["close"] * drag, px["raw"] * drag
        prices[code] = px
        fund[code] = _quarters(2004, 2026, rng, bps0=float(rng.uniform(2, 8)))
    prices["000099"] = {"error": "没有取到 000099 的日线"}      # 进过名单、数据源里没有的
    sh, sz = (lambda cs: [c + ".SH" for c in cs]), (lambda cs: [c + ".SZ" for c in cs])
    members = tmp_path / "members"
    ih.save(members, _history("hs300", sh(today[:30]) + sz(gone) + ["000099.SZ"],
                              [{"date": "2015-06-15", "added": sh(today[30:]), "removed": sz(gone) + ["000099.SZ"]}]))
    ih.save(members, _history("zz500", sh(today[30:]), [{"date": "2015-06-15", "added": [], "removed": sh(today[30:])}],
                              first="2007-01-15"))
    monkeypatch.setattr(sl, "symbols", lambda: {"CN": today, "US": []})
    (tmp_path / "p.pkl").write_bytes(pickle.dumps(prices))
    (tmp_path / "f.json").write_text(json.dumps(fund), encoding="utf-8")
    res = sl.bias(str(tmp_path / "p.pkl"), str(tmp_path / "f.json"), str(members), log=lambda s: None)
    json.dumps(res, allow_nan=False)

    cov = res["覆盖"]
    assert cov["进过名单的"] == 61 and cov["行情完整"] == 60 and cov["没取到的"] == {"000099": "没有取到 000099 的日线"}
    assert cov["有财报的"] == 60 and cov["今天已经不在名单里的"] == {"只数": 21, "行情完整": 20, "有财报的": 20}
    assert set(res["特征覆盖"]) == {"甲′", "乙′"}
    assert cov["逐年（6 月底）"]["2010"] == {"名单里": 61, "当月有行情": 60, "比例": 0.9836}
    assert cov["逐年（6 月底）"]["2016"] == {"名单里": 40, "当月有行情": 40, "比例": 1.0}
    gap = res["等权收益"]
    assert gap["训练期"]["甲平均只数"] == 40 and 45 < gap["训练期"]["乙平均只数"] < 60
    assert gap["训练期"]["乙减甲_月_pct"] < -0.2 and gap["训练期"]["差的t"] < -5      # 当时的名单里有后来走低的：收益更低
    assert gap["训练期"]["乙减甲_年_pct"] == pytest.approx(gap["训练期"]["乙减甲_月_pct"] * 12, abs=1e-3)   # 存的时候各自四舍五入过
    assert gap["留出期"]["乙减甲_月_pct"] == 0 and gap["留出期"]["乙平均只数"] == 40     # 2015 年以后两份名单一样
    assert res["规则"]["偏差从哪个月底起比"] == "2007-01-31" and "不产生新的过关" in res["规则"]["用途"]
    a, b, full = res["甲′（今天的成分股）"], res["乙′（当时的成分股）"], res["甲全段（和 12-01 的表对照用）"]
    assert len(a) == len(b) == len(full) == len(res["对比"]) == 20 and {r["market"] for r in a + b} == {"CN"}
    by = {(r["feature"], r["view"]): r for r in res["对比"]}
    row, src_a, src_b = by[("mom", "截面")], a[0], b[0]
    assert (src_a["feature"], src_a["view"]) == ("mom", "截面")
    assert row["甲_t"] == src_a["t"] and row["乙_t"] == src_b["t"] and row["t差"] == pytest.approx(src_b["t"] - src_a["t"])
    assert src_a["months"] == full[0]["months"] - 12          # 甲′ 从 2007-01 起，比全段少 12 个月
    assert src_a["hold_t"] == src_b["hold_t"]                 # 留出期两份名单一样，数也一样
    assert isinstance(res["乙′下三条都满足的（不算找到规律）"], list)
    assert "乙留出 t" in sl.bias_table(res["对比"]).splitlines()[0] and len(sl.bias_table(res["对比"]).splitlines()) == 21


def test_a_half_fetched_list_is_refused(tmp_path):
    """名单取到一半断了：文件在，只是没查完。拿它算的话，断的那天以后会被当成"一直没调整"。"""
    from stockagent.data import index_history as ih
    ih.save(tmp_path, ih.IndexHistory(index="hs300", source="测试", first="2006-01-02", checked_to="2026-12-21",
                                      base=["600001.SH"]))
    ih.save(tmp_path, ih.IndexHistory(index="zz500", source="测试", first="2007-01-15", checked_to="2012-06-04",
                                      base=["000002.SZ"]))
    with pytest.raises(SystemExit, match="zz500 的历史成分股只查到 2012-06-04"):
        sl.load_histories(str(tmp_path))


def test_cli_adds_everyone_who_was_ever_listed_and_can_leave_out_us_stocks(tmp_path, monkeypatch):
    from stockagent.data import index_history as ih
    with pytest.raises(SystemExit, match="先跑 members 命令"):
        sl.load_histories(str(tmp_path))
    ih.save(tmp_path, _history("hs300", ["600000.SH", "000001.SZ", "430001.BJ"]))
    ih.save(tmp_path, _history("zz500", ["600001.SH"], first="2007-01-15"))
    monkeypatch.setattr(sl, "symbols", lambda: {"CN": ["600000", "600005"], "US": ["AAPL"]})
    seen = {}
    monkeypatch.setattr(sl, "fetch_prices", lambda codes, path, log, cn_factor="tencent":
                        seen.update(prices=list(codes), factor=cn_factor) or {})
    monkeypatch.setattr(sl, "fetch_fund", lambda syms, path, log: seen.update(fund={k: list(v) for k, v in syms.items()}) or {})
    sl.main(["prices", "--cn-only", "--members", str(tmp_path), "--cn-factor", "sina", "--out", str(tmp_path / "p.pkl")])
    assert seen["prices"] == ["000001", "600000", "600001", "600005"] and seen["factor"] == "sina"
    sl.main(["fund", "--cn-only", "--members", str(tmp_path), "--out", str(tmp_path / "f.json")])
    assert seen["fund"] == {"CN": ["000001", "600000", "600001", "600005"], "US": []}
    sl.main(["prices", "--out", str(tmp_path / "p.pkl")])                      # 不加这两个开关：和以前一样
    assert seen["prices"] == ["600000", "600005", "AAPL"] and seen["factor"] == "tencent"


def test_members_command_stores_both_lists(tmp_path, monkeypatch):
    from stockagent.data import bs_client
    from tests.fake_baostock import codes, fetcher
    line = {"hs300": [["2006-01-02", codes(0, 300)], ["2012-07-02", codes(3, 300)]],
            "zz500": [["2007-01-15", codes(1000, 500)]]}
    opened = []

    class Session:
        def __init__(self, usage=None, **kw):
            opened.append(usage)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        members = staticmethod(fetcher(line))

    monkeypatch.setattr(bs_client, "Session", Session)
    said: list[str] = []
    out = sl.fetch_members(str(tmp_path), log=said.append)
    assert len(opened) == 1                                                     # 两个指数共用一次连接
    assert out["hs300"]["changes"] == 1 and out["hs300"]["ever"] == 303 and out["hs300"]["first"] == "2006-01-02"
    assert out["zz500"]["first"] == "2007-01-15" and out["zz500"]["changes"] == 0
    stored = sl.load_histories(str(tmp_path))
    assert stored["hs300"].changes[0]["date"] == "2012-07-02" and stored["zz500"].source == bs_client.SOURCE
    assert any("沪深300" in s and "查到" in s for s in said)
