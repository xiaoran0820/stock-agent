"""阶段 0~1：扩大数据、找规律（离线研究工具，网页和助手都不调用）。方案见 docs/rl-improvement-plan.md。

阶段 0（数据）：A 股用沪深300 + 中证500 现有成分股（约 800 只），美股用标普500 全部（约 500 只），
行情从 2005 年取到 2026-11-27，财报带公告日期。用的是今天的成分股，有幸存者偏差：腾讯还保留着退市、
被合并股票的行情，但"当时的成分股"名单从现有的免费接口里拿不到。

阶段 1（找规律）——判定办法在看到结果之前定下，之后不改：
- 每个月月底取特征，看下一个月的收益。训练期：2006 年 1 月底 ~ 2023 年 9 月底的特征，看到 2023 年 10 月的收益
  （下个月的收益也要落在 2023-11-24 以前）；留出期：2023 年 11 月底 ~ 2026 年 10 月底的特征，
  看 2023 年 12 月 ~ 2026 年 11 月（到 27 日）的收益，只看一次。
- 10 个特征，都只用当时以前的数据：12 个月动量（去掉最近 1 个月）、1 个月反转、120 日涨跌、60 日波动、
  成交量变化（20 日均量 ÷ 120 日均量）、净利润同比、营收同比、离业绩公告的交易日数、
  账面市值比（只有 A 股）、盈利市值比。财报从公告日的下一天起才算看得到。
- 两种看法：
  截面：每月在全体股票里，特征和下月收益的秩相关（IC）；特征最高 20% 减最低 20% 的下月收益差。
  择时：每只股票的特征先按它自己过去 3 年标准化（只用当时以前的数据），每月对全体股票取平均，
        跟全体股票下月的平均收益比；独立样本是月份数。
- 过关条件：训练期 t ≥ 3，留出期 t ≥ 2 且方向相同，训练期前后两半方向也一致。三条都满足才算找到规律。
- 一共约 40 个检验（10 个特征 × 2 个市场 × 2 种看法），全部报告。
- A 股整体估值（账面市值比择时）另按方案 2.1 第 5 条算一个简单规则，只作参考、不参与判定：
  市场平均 z 值高于它自己过去 36 个月的三分之二分位（最便宜的三分之一）时满仓，否则半仓，
  和一直满仓比夏普。

    .venv/bin/python -m stockagent.backtest.signal_lab prices --out lab_prices.pkl [--cn-factor sina]
    .venv/bin/python -m stockagent.backtest.signal_lab fund --out lab_fund.json
    .venv/bin/python -m stockagent.backtest.signal_lab report --prices lab_prices.pkl --fund lab_fund.json \
        [--val pool.pkl.val.json] --out lab_report.json

取数可以中断，同样的命令再跑一遍会接着取、补上没取全的。

2026-12-26 加：估计幸存者偏差（规则事先写在 docs/qpan-plan.md 6.3，只用来估计偏差，不产生新的"过关"）。
沪深300、中证500 的历史成分股用 Baostock 按日期取（stockagent/data/bs_client.py，要先装 baostock），
同一套检验在"今天的成分股"和"当时的成分股"两种口径下各算一遍，看差多少：

    .venv/bin/python -m stockagent.backtest.signal_lab members --dir lab_members
    .venv/bin/python -m stockagent.backtest.signal_lab prices --cn-only --members lab_members --cn-factor sina --out lab_prices.pkl
    .venv/bin/python -m stockagent.backtest.signal_lab fund --cn-only --members lab_members --out lab_fund.json
    .venv/bin/python -m stockagent.backtest.signal_lab bias --prices lab_prices.pkl --fund lab_fund.json \
        --members lab_members --out lab_bias.json
"""

from __future__ import annotations

import argparse
import json
import pickle
import time
from datetime import date
from pathlib import Path

import numpy as np

from .rl_pool import FUND_URL, _day, universe

END = "2026-11-27"
FETCH_FROM = date(2004, 11, 1)           # 12 个月动量要一年多的预热
TRAIN_FROM, SPLIT = "2006-01-01", "2023-11-24"


BIAS_FROM = "2007-01-31"                # 估计幸存者偏差从这个月底起比：中证500 的历史名单 2007-01-15 才有
BIAS_INDEXES = ("hs300", "zz500")


def symbols() -> dict[str, list[str]]:
    u = universe()
    return {"CN": sorted(set(u["csi300"]["成分"]) | set(u["csi500"]["成分"])),
            "US": sorted(set(u["sp500"]["代码"]) - {"GOOG", "FOX", "NWS"})}     # 同一公司的第二类股票不重复算


def load_histories(members_dir: str) -> dict:
    """存下来的历史成分股（`members` 命令取的）：{指数: IndexHistory}。缺哪个都报错，不拿残缺的名单算。"""
    from ..data import index_history as ih
    out = {}
    for index in BIAS_INDEXES:
        h = ih.load(Path(members_dir), index)
        if h is None:
            raise SystemExit(f"{members_dir} 里没有 {index} 的历史成分股，先跑 members 命令")
        if str(h.checked_to) < END:                   # 取到一半的：名单以后的日子会被当成"一直没调整"
            raise SystemExit(f"{index} 的历史成分股只查到 {h.checked_to}，数据截至 {END}：先把 members 命令跑完（会接着取）")
        out[index] = h
    return out


def plain(code: str) -> str | None:
    """统一代码（600000.SH）换成这里用的 6 位数字；不是沪深两市的返回 None（新浪复权因子只认沪深）。"""
    number, _, market = code.partition(".")
    return number if market in ("SH", "SZ") else None


def ever_members(histories: dict) -> tuple[list[str], list[str]]:
    """历史上进过名单的全部股票：(6 位代码, 不是沪深两市所以没算的)。"""
    codes, odd = set(), set()
    for h in histories.values():
        for c in h.union():
            (codes if plain(c) else odd).add(plain(c) or c)
    return sorted(codes), sorted(odd)


# ---------------------------------------------------------------- 行情 ----

def compact(hist) -> dict:
    """只留分析要用的列，省内存。"""
    df = hist.df
    end = np.datetime64(END)
    keep = (df["date"] <= end).to_numpy()
    return {"market": hist.symbol.market, "kind": hist.symbol.kind, "quality": hist.quality,
            "dates": df["date"].to_numpy(dtype="datetime64[D]")[keep],
            "close": df["close"].to_numpy(dtype=float)[keep],          # 复权价：算收益
            "raw": df["raw_close"].to_numpy(dtype=float)[keep],        # 当时的真实股价：算估值
            "factor": df["factor"].to_numpy(dtype=float)[keep],        # 复权因子：把每股数字换算到同一口径
            "volume": df["volume"].to_numpy(dtype=float)[keep]}


SINA = "新浪复权因子"
SINA_QFQ = "https://finance.sina.com.cn/realstock/company/{ex}{code}/qfq.js"


def sina_factor(code: str, dates: np.ndarray) -> np.ndarray:
    """新浪的前复权因子（只有 A 股）：表里每一项从那天（除权日）起生效，前复权价 = 原价 ÷ f。
    换成本项目的口径（复权价 = 原价 × 因子，最后一天的因子是 1）。

    和腾讯数据推出的因子比（20 只股票、2006 年以来 4875 个"股票 × 月"）：月收益相差超过 0.5% 的原来占 0.53%，
    多数是腾讯前复权价里的坏点造成的；data/adjust.py 修正坏点处理后只剩 0.06%（两次重组，一次分红折算不同）。"""
    from ..data import http
    from ..data.http import DataError
    ex = "sh" if code.startswith(("6", "9")) else "sz"
    text = http.get(SINA_QFQ.format(ex=ex, code=code), timeout=15).text
    try:
        rows = json.loads(text[text.index("{"):text.rindex("}") + 1])["data"]
        ent = sorted((np.datetime64(r["d"], "D"), float(r["f"])) for r in rows)
    except (ValueError, KeyError, TypeError) as exc:
        raise DataError(f"新浪复权因子看不懂：{code}") from exc
    if not ent or min(f for _, f in ent) <= 0:
        raise DataError(f"新浪复权因子是空的：{code}")
    days, f = np.array([e[0] for e in ent]), np.array([e[1] for e in ent])
    k = np.searchsorted(days, dates, side="right") - 1
    if len(dates) == 0 or k[0] < 0:
        raise DataError(f"新浪复权因子的起点晚于行情：{code}")
    fac = 1.0 / f[k]
    return fac / fac[-1]


def raw_bars(code: str) -> dict:
    """腾讯的未复权日线（只用原始价格接口，不碰被限流的复权接口）。"""
    from ..data import service as ds, tencent
    sym = ds.resolve(code)
    rows, _ = tencent._collect("kline/kline", tencent._kline_code(sym), FETCH_FROM, tencent.RAW_PAGE, None)
    dates, raw, volume = [], [], []
    for r in rows:
        if r[0] < FETCH_FROM.isoformat() or r[0] > END:
            continue
        try:
            o, c, h, l, v = (float(x) for x in r[1:6])
        except (TypeError, ValueError):
            continue
        if min(o, c, h, l) > 0:
            dates.append(r[0])
            raw.append(c)
            volume.append(v * (100.0 if sym.market == "CN" else 1.0))   # 腾讯 A 股成交量单位是手
    return {"market": sym.market, "kind": sym.kind, "dates": np.array(dates, dtype="datetime64[D]"),
            "raw": np.array(raw), "volume": np.array(volume)}


def fetch_prices(codes: list[str], path: str, log=print, tries: int = 4, pause: float = 2.0,
                 max_wait: float = 3 * 3600, cn_factor: str = "tencent") -> dict:
    """逐只取日线，存成紧凑的缓存；可以中断后接着取，同样的命令再跑一遍会补上没取全的。

    腾讯的复权价接口取得太密会被限流（HTTP 501，原始价格接口不受影响）：这时停下来等，
    等的时间逐次加倍（最长 15 分钟一次），恢复后接着取同一只；累计等满 max_wait 还不行就先存未复权的。
    cn_factor="sina"：A 股改用"腾讯原始价 × 新浪复权因子"，已经存下的 A 股也换成这个口径（原始价不用重取），
    保证同一个市场里只有一种复权来源。"""
    from ..data import service as ds
    from ..data.http import DataError
    data = pickle.loads(Path(path).read_bytes()) if Path(path).exists() else {}
    gone = ("找不到", "没有")                                       # 代码不存在：不用再试

    def done(code: str) -> bool:
        v = data.get(code)
        if v is None:
            return False
        if any(w in v.get("error", "") for w in gone):
            return True
        if v.get("quality") != "total_return":
            return False
        return not (cn_factor == "sina" and v.get("market") == "CN" and v.get("source") != SINA)

    todo = [c for c in codes if not done(c)]
    waited = 0.0
    raw_kept: dict[str, dict] = {}                                  # 这一只刚取的原始价：复权因子没取到重试时不用再取一遍

    def attempt(fn, code: str) -> dict:
        errors = 0
        while True:
            try:
                return fn()
            except (DataError, ValueError) as exc:
                msg = str(exc)
                if any(w in msg for w in gone):
                    return {"error": msg}
                errors += 1
                if errors >= tries:
                    return {"error": "多次取不到：" + msg[:80]}
                time.sleep(5 * errors)

    def via_sina(code: str) -> dict:
        old = data.get(code) or {}
        if code not in raw_kept:
            raw_kept.clear()
            raw_kept[code] = ({k: old[k] for k in ("market", "kind", "dates", "raw", "volume")} if "raw" in old
                              else raw_bars(code))
        px = raw_kept[code]
        if not len(px["dates"]):
            raise DataError(f"没有取到 {code} 的日线")                  # 数据源里没有这只（多半是很早就退市的）：不用再试
        fac = sina_factor(code, px["dates"])
        return dict(px, factor=fac, close=px["raw"] * fac, quality="total_return", source=SINA)

    def via_tencent(code: str) -> dict:
        nonlocal waited
        wait = 60
        while True:
            sym = ds.resolve(code)
            hist = ds.get_history(sym, FETCH_FROM, None, warmup_days=0)
            ds._cache._data.pop(("hist", sym.canonical), None)        # 不留在内存缓存里
            if "暂时没取到" not in hist.note or waited >= max_wait:
                return dict(compact(hist), source="腾讯复权数据")
            log(f"  {code}：复权价暂时取不到（多半是限流），{wait} 秒后再试")
            time.sleep(wait)
            waited += wait
            wait = min(wait * 2, 900)

    t0 = time.time()
    for k, code in enumerate(todo):
        cn = code[:1].isdigit()                                      # A 股代码是 6 位数字
        fn = (lambda: via_sina(code)) if cn and cn_factor == "sina" else (lambda: via_tencent(code))
        data[code] = attempt(fn, code)
        if (k + 1) % 25 == 0 or k + 1 == len(todo):
            Path(path).write_bytes(pickle.dumps(data))
            log(f"  行情 {k + 1}/{len(todo)}，{time.time() - t0:.0f} 秒")
        time.sleep(pause)
    Path(path).write_bytes(pickle.dumps(data))
    return data


# ---------------------------------------------------------------- 财报 ----

def fetch_one_fund(code: str, market: str) -> list[dict]:
    """一只股票历年的业绩：[{period, notice, growth, sales, eps, bps}]（bps 只有 A 股）。

    A 股是累计口径（一季报、中报、三季报、年报），eps 是累计的每股收益；美股是单季报，eps 是单季的。"""
    from .rl_pool import _fund_rows
    if market == "CN":
        rows = _fund_rows("RPT_LICO_FN_CPD", f'(SECURITY_CODE="{code}")',
                          "REPORTDATE,NOTICE_DATE,SJLTZ,YSTZ,BASIC_EPS,BPS", "REPORTDATE")
        recs = [{"period": _day(r.get("REPORTDATE")), "notice": _day(r.get("NOTICE_DATE")), "growth": r.get("SJLTZ"),
                 "sales": r.get("YSTZ"), "eps": r.get("BASIC_EPS"), "bps": r.get("BPS")} for r in rows]
    else:
        rows, keys = [], ("OPERATE_INCOME_YOY", "BASIC_EPS")
        tables = (("RPT_USF10_FN_GMAININDICATOR", "OPERATE_INCOME_YOY", "BASIC_EPS"),
                  ("RPT_USF10_FN_BMAININDICATOR", "TOTAL_INCOME_YOY", "BASIC_EPS_CS"),
                  ("RPT_USF10_FN_IMAININDICATOR", "TOTAL_INCOME_YOY", "BASIC_EPS_CS"))
        for (table, sales, eps), alias, suffix in ((t, a, x) for t in tables
                                                   for a in dict.fromkeys([code, code.replace(".", "_")])
                                                   for x in (".O", ".N", ".A")):
            rows = _fund_rows(table, f'(SECUCODE="{alias}{suffix}")',
                              f"REPORT_DATE,NOTICE_DATE,DATE_TYPE,PARENT_HOLDER_NETPROFIT_YOY,{sales},{eps}", "REPORT_DATE")
            if rows:
                keys = (sales, eps)
                break
        quarterly = [r for r in rows if r.get("DATE_TYPE") == "单季报"]
        recs = [{"period": _day(r.get("REPORT_DATE")), "notice": _day(r.get("NOTICE_DATE")),
                 "growth": r.get("PARENT_HOLDER_NETPROFIT_YOY"), "sales": r.get(keys[0]), "eps": r.get(keys[1]),
                 "bps": None} for r in quarterly]
    ok = [r for r in recs if r["period"] and r["notice"] and r["notice"] >= r["period"]]
    return sorted(ok, key=lambda r: r["period"])


def fetch_fund(codes: dict[str, list[str]], path: str, log=print) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8")) if Path(path).exists() else {}
    todo = [(m, c) for m, cs in codes.items() for c in cs if not data.get(c)]
    t0 = time.time()
    for k, (market, code) in enumerate(todo):
        for attempt in range(4):
            try:
                data[code] = fetch_one_fund(code, market)
                break
            except Exception as exc:  # noqa: BLE001  数据中心偶尔限流：等一会儿再试
                log(f"  {code} 第 {attempt + 1} 次没取到：{str(exc)[:60]}")
                time.sleep(10 * (attempt + 1))
        if (k + 1) % 25 == 0 or k + 1 == len(todo):
            Path(path).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            log(f"  财报 {k + 1}/{len(todo)}，{time.time() - t0:.0f} 秒")
        time.sleep(0.3)
    Path(path).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return data


# ---------------------------------------------------------------- 特征 ----

FEATURES = {
    "mom": "12 个月动量（去掉最近 1 个月）",
    "rev": "1 个月涨跌（短期反转）",
    "long": "120 日涨跌",
    "vol": "60 日波动",
    "volchg": "成交量变化（20 日均量 ÷ 120 日均量）",
    "growth": "净利润同比",
    "sales": "营收同比",
    "fresh": "离业绩公告的交易日数",
    "bp": "账面市值比",
    "ep": "盈利市值比",
}


def _at(dates: np.ndarray, day) -> int:
    """day 当天或之前最近的一个交易日的位置（没有就是 -1）。"""
    return int(np.searchsorted(dates, np.datetime64(day, "D"), side="right")) - 1


def _ttm(avail: dict, market: str, fac: dict) -> float:
    """最近 12 个月的每股收益（换算到复权价口径）。avail：{报告期: 记录}，都是此刻已经看得到的。"""
    if not avail:
        return np.nan
    latest = max(avail)

    def adj(period: str) -> float:
        rec = avail.get(period)
        if rec is None or rec.get("eps") is None:
            raise KeyError(period)
        return float(rec["eps"]) * fac[period]

    try:
        if market == "CN":                                  # 累计口径：本期累计 + 上年全年 − 上年同期累计
            if latest.endswith("12-31"):
                return adj(latest)
            year, mmdd = int(latest[:4]), latest[4:]
            return adj(latest) + adj(f"{year - 1}-12-31") - adj(f"{year - 1}{mmdd}")
        quarters = sorted(avail)[-4:]                       # 美股单季报：最近四个季度相加
        if len(quarters) < 4 or (np.datetime64(quarters[-1]) - np.datetime64(quarters[0])).astype(int) > 330:
            return np.nan
        return sum(adj(q) for q in quarters)
    except KeyError:
        return np.nan


def fundamentals_daily(recs: list[dict], dates: np.ndarray, factor: np.ndarray, market: str) -> dict:
    """财报摊到每个交易日：公告日的下一天起才看得到；同时看得到几期时用报告期最新的一期。

    每股数字乘上公告那天的复权因子，换算到复权价的口径（拆股、送转后仍可比）：
    账面市值比 = 每股净资产 × 公告日因子 ÷ 复权收盘价；盈利市值比同理用最近 12 个月的每股收益。"""
    n = len(dates)
    out = {k: np.full(n, np.nan) for k in ("growth", "sales", "fresh", "bps_adj", "eps_adj")}
    if not recs or n == 0:
        return out
    recs = sorted(recs, key=lambda r: r["notice"])
    avail_day = [np.datetime64(r["notice"], "D") + np.timedelta64(1, "D") for r in recs]
    seen: dict[str, dict] = {}
    fac: dict[str, float] = {}
    best, last_new, j = None, None, 0
    bps_adj = eps_adj = np.nan
    for t in range(n):
        changed = False
        while j < len(recs) and avail_day[j] <= dates[t]:
            r = recs[j]
            k = _at(dates, r["notice"])
            fac[r["period"]] = float(factor[max(k, 0)])
            seen[r["period"]] = r
            if best is None or r["period"] >= best["period"]:
                best = r
            last_new, changed, j = t, True, j + 1
        if changed:
            bps = best.get("bps")
            bps_adj = float(bps) * fac[best["period"]] if bps is not None else np.nan
            eps_adj = _ttm(seen, market, fac)
        if best is not None:
            for key in ("growth", "sales"):
                v = best.get(key)
                out[key][t] = float(v) if v is not None else np.nan
            out["fresh"][t] = t - last_new
            out["bps_adj"][t] = bps_adj
            out["eps_adj"][t] = eps_adj
    return out


def _back(x: np.ndarray, k: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if len(x) > k:
        out[k:] = x[:-k]
    return out


def stock_panel(code: str, px: dict, recs: list[dict]) -> "pd.DataFrame":
    """一只股票：每个月最后一个交易日的特征（只用当时以前的数据）和下一个月的收益。"""
    import pandas as pd
    dates, c, v = px["dates"], px["close"], px["volume"]
    n = len(dates)
    with np.errstate(divide="ignore", invalid="ignore"):
        feats = {"mom": _back(c, 21) / _back(c, 252) - 1.0, "rev": c / _back(c, 21) - 1.0,
                 "long": c / _back(c, 120) - 1.0}
        r1 = c / _back(c, 1) - 1.0
        feats["vol"] = pd.Series(r1).rolling(60, min_periods=60).std().to_numpy()
        v20 = pd.Series(v).rolling(20, min_periods=20).mean().to_numpy()
        v120 = pd.Series(v).rolling(120, min_periods=120).mean().to_numpy()
        feats["volchg"] = np.where(v120 > 0, v20 / v120, np.nan)
        f = fundamentals_daily(recs or [], dates, px["factor"], px["market"])
        feats.update(growth=f["growth"], sales=f["sales"], fresh=f["fresh"],
                     bp=f["bps_adj"] / c, ep=f["eps_adj"] / c)
    month = dates.astype("datetime64[M]")
    ends = np.flatnonzero(np.r_[month[1:] != month[:-1], True])          # 这只股票每个月最后一个交易日
    if len(ends) < 2:
        return pd.DataFrame()
    t, u = ends[:-1], ends[1:]
    gap = (month[u] - month[t]).astype(int)                             # 下个月整月停牌：这一行不算收益
    month_end = lambda m: pd.to_datetime(m.astype("datetime64[D]")) + pd.offsets.MonthEnd(0)  # noqa: E731
    # date / next 是日历上的月底（月底前停牌的股票也和别的股票排在同一个月里比），day 是真正取特征的那天
    df = pd.DataFrame({"sym": code, "market": px["market"], "date": month_end(month[t]),
                       "next": month_end(month[t] + np.timedelta64(1, "M")), "day": pd.to_datetime(dates[t]),
                       "fwd": np.where(gap == 1, c[u] / c[t] - 1.0, np.nan)})
    for k in FEATURES:
        x = feats[k][t]
        df[k] = np.where(np.isfinite(x), x, np.nan)
    return df


def build_panel(prices: dict, fund: dict, codes: list[str]) -> "pd.DataFrame":
    import pandas as pd
    parts = [stock_panel(c, prices[c], fund.get(c) or []) for c in codes
             if c in prices and prices[c].get("quality") == "total_return"]
    return pd.concat([p for p in parts if len(p)], ignore_index=True)


# ---------------------------------------------------------------- 检验 ----

def periods(panel: "pd.DataFrame", start: str = TRAIN_FROM) -> tuple:
    """训练期：月底在 2006-01 之后、下个月的收益也落在 SPLIT 以前；留出期：月底在 SPLIT 之后。"""
    import pandas as pd
    split = pd.Timestamp(SPLIT)
    train = (panel["date"] >= pd.Timestamp(start)) & (panel["next"] <= split)
    hold = panel["date"] > split
    return panel[train], panel[hold]


def _t(x: np.ndarray) -> float:
    x = np.asarray(x, dtype=float)
    x = x[np.isfinite(x)]
    if len(x) < 3 or x.std(ddof=1) == 0:
        return np.nan
    return float(x.mean() / x.std(ddof=1) * np.sqrt(len(x)))


def monthly_ic(panel: "pd.DataFrame", feature: str, min_stocks: int = 30) -> "pd.DataFrame":
    """每个月：特征和下月收益的秩相关（IC），以及最高 20% 减最低 20% 的下月收益差。"""
    import pandas as pd
    rows = []
    for d, g in panel[["date", feature, "fwd"]].dropna().groupby("date"):
        if len(g) < min_stocks or g[feature].nunique() < 5:
            continue
        ic = g[feature].rank().corr(g["fwd"].rank())
        q = g[feature].rank(pct=True)
        spread = g.loc[q > 0.8, "fwd"].mean() - g.loc[q <= 0.2, "fwd"].mean()
        rows.append({"date": d, "ic": ic, "spread": spread})
    return pd.DataFrame(rows)


def timing_series(panel: "pd.DataFrame", feature: str, window: int = 36, min_obs: int = 12,
                  member: str | None = None) -> "pd.DataFrame":
    """择时：每只股票的特征按它自己过去 window 个月标准化（不含当月，只用以前的数据），再按月对全体股票取平均。
    member：只对这一列为真的行取平均（当时的成分股）；标准化照旧用这只股票完整的历史。"""
    import pandas as pd
    p = panel[["sym", "date", feature, "fwd"] + ([member] if member else [])].sort_values(["sym", "date"])
    g = p.groupby("sym")[feature]
    mean = g.transform(lambda x: x.rolling(window, min_periods=min_obs).mean().shift(1))
    std = g.transform(lambda x: x.rolling(window, min_periods=min_obs).std().shift(1))
    p = p.assign(z=(p[feature] - mean) / std.where(std > 0))
    if member:
        p = p[p[member]]
    out = p.dropna(subset=["z", "fwd"]).groupby("date").agg(z=("z", "mean"), fwd=("fwd", "mean"), n=("z", "size"))
    return out[out["n"] >= 30].reset_index()


def _corr_t(x, y) -> tuple[float, float, int]:
    x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    ok = np.isfinite(x) & np.isfinite(y)
    x, y = x[ok], y[ok]
    if len(x) < 6:
        return np.nan, np.nan, len(x)
    r = float(np.corrcoef(x, y)[0, 1])
    return r, float(r * np.sqrt((len(x) - 2) / max(1e-12, 1 - r * r))), len(x)


def verdict(train_t: float, half1: float, half2: float, hold_t: float) -> bool:
    """过关：训练期 |t| ≥ 3，留出期同方向 t ≥ 2，训练期前后两半方向一致。"""
    if not all(np.isfinite([train_t, half1, half2, hold_t])):
        return False
    sign = np.sign(train_t)
    return abs(train_t) >= 3 and np.sign(hold_t) == sign and abs(hold_t) >= 2 and np.sign(half1) == sign \
        and np.sign(half2) == sign


def evaluate(panel: "pd.DataFrame", market: str, start: str = TRAIN_FROM, member: str | None = None) -> list[dict]:
    """一个市场的全部检验：每个特征 × 截面 / 择时。start、member 只给估计幸存者偏差用（见 bias）：
    换训练期的起点；member 是面板里的一列真假，只在这一列为真的行里排名、取平均（当时的成分股）。"""
    import pandas as pd
    train, hold = periods(panel[panel["market"] == market], start)
    only = (lambda df: df[df[member]]) if member else (lambda df: df)
    out = []
    for f, name in FEATURES.items():
        if train[f].notna().sum() == 0:
            continue
        # 截面：IC 的月度序列
        ic_tr, ic_ho = monthly_ic(only(train), f), monthly_ic(only(hold), f)
        if len(ic_tr) >= 24:
            half = len(ic_tr) // 2
            row = {"market": market, "feature": f, "name": name, "view": "截面",
                   "months": len(ic_tr), "stat": float(ic_tr["ic"].mean()), "t": _t(ic_tr["ic"]),
                   "half1": _t(ic_tr["ic"][:half]), "half2": _t(ic_tr["ic"][half:]),
                   "spread_pct": float(ic_tr["spread"].mean() * 100), "spread_t": _t(ic_tr["spread"]),
                   "hold_months": len(ic_ho), "hold_stat": float(ic_ho["ic"].mean()) if len(ic_ho) else np.nan,
                   "hold_t": _t(ic_ho["ic"]) if len(ic_ho) else np.nan}
            row["pass"] = verdict(row["t"], row["half1"], row["half2"], row["hold_t"])
            out.append(row)
        # 择时：全市场平均（独立样本是月份数）
        ts_all = timing_series(panel[panel["market"] == market], f, member=member)   # 标准化要用到训练期以前的数据，整段一起算
        split = pd.Timestamp(SPLIT)
        ts_tr = ts_all[(ts_all["date"] >= pd.Timestamp(start)) & (ts_all["date"] < split)]
        ts_tr = ts_tr[ts_tr["date"].isin(train["date"].unique())]
        ts_ho = ts_all[ts_all["date"] > split]
        if len(ts_tr) >= 24:
            half = len(ts_tr) // 2
            r, t, n = _corr_t(ts_tr["z"], ts_tr["fwd"])
            r1, t1, _ = _corr_t(ts_tr["z"][:half], ts_tr["fwd"][:half])
            r2, t2, _ = _corr_t(ts_tr["z"][half:], ts_tr["fwd"][half:])
            rh, th, nh = _corr_t(ts_ho["z"], ts_ho["fwd"])
            row = {"market": market, "feature": f, "name": name, "view": "择时", "months": n, "stat": r, "t": t,
                   "half1": t1, "half2": t2, "hold_months": nh, "hold_stat": rh, "hold_t": th}
            row["pass"] = verdict(t, t1, t2, th)
            out.append(row)
    return out


def valuation_rule(panel: "pd.DataFrame", market: str = "CN", feature: str = "bp", window: int = 36) -> dict:
    """市场整体估值的简单规则（只作参考）：市场平均 z 值高于它自己过去 window 个月的三分之二分位时满仓，
    否则半仓（另一半拿现金，收益记 0）；和一直满仓（全体股票等权）比。分位只用以前的月份。"""
    import pandas as pd
    p = panel[panel["market"] == market]
    ts = timing_series(p, feature).set_index("date")
    hi = ts["z"].rolling(window, min_periods=12).quantile(2 / 3).shift(1)
    ok = hi.notna()
    ts = ts[ok].assign(pos=np.where(ts.loc[ok, "z"] > hi[ok], 1.0, 0.5))
    train, _ = periods(p)
    split = pd.Timestamp(SPLIT)

    def stats(x: "pd.DataFrame") -> dict:
        if len(x) < 12:
            return {"月数": len(x)}
        rule, full = x["pos"] * x["fwd"], x["fwd"]
        sharpe = lambda r: float(r.mean() / r.std(ddof=1) * np.sqrt(12))  # noqa: E731
        grow = lambda r: float((1 + r).prod() ** (12 / len(r)) - 1)  # noqa: E731
        return {"月数": len(x), "满仓月份占比": round(float((x["pos"] == 1).mean()), 3),
                "规则夏普": sharpe(rule), "一直满仓夏普": sharpe(full),
                "规则年化": grow(rule), "一直满仓年化": grow(full)}

    return {"训练期": stats(ts[ts.index.isin(train["date"].unique())]), "留出期": stats(ts[ts.index > split])}


# ---------------------------------------------------------------- 报告 ----

def coverage(prices: dict, fund: dict, syms: dict) -> dict:
    """阶段 0 的数据覆盖：行情取全了多少、从哪年开始，有财报的有多少。"""
    out = {}
    for m, codes in syms.items():
        ok = [c for c in codes if prices.get(c, {}).get("quality") == "total_return"]
        missing = {c: prices.get(c, {}).get("error") or prices.get(c, {}).get("quality") or "没取"
                   for c in codes if c not in ok}
        starts = np.sort(np.array([prices[c]["dates"][0] for c in ok], dtype="datetime64[D]"))
        has = [c for c in codes if fund.get(c)]
        first = sorted(min(r["notice"] for r in fund[c]) for c in has)
        out[m] = {"股票数": len(codes), "行情完整": len(ok), "行情覆盖率": round(len(ok) / len(codes), 4),
                  "2006 年以前上市": int((starts < np.datetime64("2006-01-01")).sum()),
                  "2010 年以前上市": int((starts < np.datetime64("2010-01-01")).sum()),
                  "复权来源": {s: sum(1 for c in ok if prices[c].get("source", "腾讯复权数据") == s)
                               for s in sorted({prices[c].get("source", "腾讯复权数据") for c in ok})},
                  "行情最早": str(starts[0]) if len(starts) else None,
                  "行情起点中位数": str(starts[len(starts) // 2]) if len(starts) else None,
                  "有财报": len(has), "财报覆盖率": round(len(has) / len(codes), 4),
                  "财报最早公告": first[0] if first else None,
                  "财报起点中位数": first[len(first) // 2] if first else None,
                  "没取全的": missing}
    return out


def feature_coverage(panel: "pd.DataFrame") -> dict:
    """训练期 + 留出期里，有下月收益的"股票 × 月"中各特征有值的比例。"""
    import pandas as pd
    p = panel[(panel["date"] >= pd.Timestamp(TRAIN_FROM)) & panel["fwd"].notna()]
    return {m: {"股票×月": int(len(g)), **{f: round(float(g[f].notna().mean()), 4) for f in FEATURES}}
            for m, g in p.groupby("market")}


def valuation_check(prices: dict, fund: dict, val: dict) -> dict:
    """拿东方财富每天公布的市净率、市盈率（TTM）核对自己从财报算的账面市值比、盈利市值比（A 股，2018 年起）。

    两边一致说明：财报对齐到公告日、送转换算、TTM 拼法都没出错。比值 = 自己算的 ÷ (1 / 东方财富的值)。"""
    per = {"bp": [], "ep": []}
    for code, rows in val.items():
        px = prices.get(code)
        if not rows or not fund.get(code) or not px or px.get("quality") != "total_return":
            continue
        f = fundamentals_daily(fund[code], px["dates"], px["factor"], "CN")
        mine = {"bp": f["bps_adj"] / px["close"], "ep": f["eps_adj"] / px["close"]}
        at = {str(d): i for i, d in enumerate(px["dates"])}
        pairs = {"bp": ([], []), "ep": ([], [])}
        for day, pe, pb in rows:
            i = at.get(day)
            if i is None:
                continue
            for key, theirs in (("bp", pb), ("ep", pe)):
                x = mine[key][i]
                if theirs and theirs > 0 and np.isfinite(x) and x > 0:
                    pairs[key][0].append(x)
                    pairs[key][1].append(1.0 / theirs)
        for key, (a, b) in pairs.items():
            if len(a) >= 250:
                a, b = np.array(a), np.array(b)
                per[key].append((float(np.median(a / b)), float(np.corrcoef(a, b)[0, 1])))
    out = {}
    for key, name in (("bp", "账面市值比"), ("ep", "盈利市值比")):
        if per[key]:
            ratio, corr = np.array(per[key]).T
            out[name] = {"股票数": len(ratio), "比值中位数": round(float(np.median(ratio)), 3),
                         "比值 10%~90%": [round(float(np.percentile(ratio, q)), 3) for q in (10, 90)],
                         "相关系数中位数": round(float(np.median(corr)), 3),
                         "相关系数最低": round(float(corr.min()), 3)}
    return out


def _clean(x):
    if isinstance(x, dict):
        return {k: _clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_clean(v) for v in x]
    if isinstance(x, (float, np.floating)):
        return None if not np.isfinite(x) else round(float(x), 5)
    if isinstance(x, (np.integer, np.bool_)):
        return x.item()
    return x


def table(rows: list[dict]) -> str:
    def num(x, fmt):
        return format(x, fmt) if x is not None and np.isfinite(x) else "—"
    lines = [f"{'市场':4s} {'特征':26s} {'看法':4s} {'训练期':>6s} {'统计量':>7s} {'t':>6s} {'前半 t':>6s} {'后半 t':>6s}"
             f" {'留出期':>6s} {'统计量':>7s} {'t':>6s}  过关"]
    for r in rows:
        lines.append(f"{r['market']:4s} {r['name']:26s} {r['view']:4s} {r['months']:6d} {num(r['stat'], '+7.3f')} "
                     f"{num(r['t'], '+6.1f')} {num(r['half1'], '+6.1f')} {num(r['half2'], '+6.1f')} "
                     f"{r['hold_months']:6d} {num(r['hold_stat'], '+7.3f')} {num(r['hold_t'], '+6.1f')}  "
                     f"{'是' if r['pass'] else ''}")
    return "\n".join(lines)


def report(prices_path: str, fund_path: str, val_path: str | None = None, log=print) -> dict:
    prices = pickle.loads(Path(prices_path).read_bytes())
    fund = json.loads(Path(fund_path).read_text(encoding="utf-8"))
    syms = symbols()
    out = {"规则": {"训练期起": TRAIN_FROM, "分界": SPLIT, "数据截至": END,
                   "过关": "训练期 |t| ≥ 3，留出期同方向 |t| ≥ 2，训练期前后两半同方向"},
           "覆盖": coverage(prices, fund, syms)}
    if val_path:
        out["估值核对"] = valuation_check(prices, fund, json.loads(Path(val_path).read_text(encoding="utf-8")))
    t0 = time.time()
    panel = build_panel(prices, fund, syms["CN"] + syms["US"])
    log(f"月度面板：{len(panel)} 行，{time.time() - t0:.0f} 秒")
    out["特征覆盖"] = feature_coverage(panel)
    rows = evaluate(panel, "CN") + evaluate(panel, "US")
    out["检验"] = rows
    out["过关数"] = f"{sum(r['pass'] for r in rows)} / {len(rows)}"
    out["A 股整体估值的简单规则（参考）"] = valuation_rule(panel)
    return _clean(out)


# ---------------------------------------------------------------- 幸存者偏差 ----
# 规则事先写在 docs/qpan-plan.md 6.3（2026-12-26，取数和算结果之前）：只用来估计 12-01 那次结果偏了多少，
# 不是重新检验、不产生新的"过关"；留出期已经看过，不拿这里的数挑东西。

def fetch_members(members_dir: str, log=print) -> dict:
    """用 Baostock 取沪深300、中证500 的历史成分股，存到 members_dir（联网；能中断，再跑一遍接着取）。"""
    from ..data import bs_client, index_history as ih
    root = Path(members_dir)
    usage = bs_client.Usage(root / "baostock_usage.json")
    out = {}
    with bs_client.Session(usage) as s:
        for index in BIAS_INDEXES:
            def tell(p):
                if p["done"] % 20 == 0 or p["done"] == p["total"]:
                    log(f"  {p['name']} 查到 {p['day']}（{p['done']}/{p['total']}），问了 {p['requests']} 次，调整 {p['changes']} 次")
            h = ih.build(s.members, index, old=ih.load(root, index), progress=tell,
                         checkpoint=lambda x: ih.save(root, x), source=bs_client.SOURCE)
            ih.save(root, h)
            out[index] = h.counts()
            log(f"{index}：{out[index]}，今天一共向 Baostock 问了 {usage.count} 次")
    return out


def member_flags(panel: "pd.DataFrame", histories: dict) -> np.ndarray:
    """月度面板的每一行：取特征那天（day），这只股票在不在这几个指数任何一个的名单里。"""
    days = panel["day"].to_numpy(dtype="datetime64[D]")
    syms = panel["sym"].to_numpy()
    out = np.zeros(len(panel), dtype=bool)
    spells: dict[str, list] = {}
    for h in histories.values():
        for code, parts in h.spells().items():
            if plain(code):
                spells.setdefault(plain(code), []).extend(parts)
    order = np.argsort(syms, kind="stable")
    cuts = np.flatnonzero(np.r_[True, syms[order][1:] != syms[order][:-1], True])
    for a, b in zip(cuts[:-1], cuts[1:]):
        rows = order[a:b]
        d = days[rows]
        hit = np.zeros(len(rows), dtype=bool)
        for start, end in spells.get(syms[rows[0]], ()):
            hit |= (d >= np.datetime64(start, "D")) & ((d < np.datetime64(end, "D")) if end else True)
        out[rows] = hit
    return out


def pool_returns(panel: "pd.DataFrame", start: str, member: str | None = None) -> "pd.DataFrame":
    """每个月：全体股票（或当时的成分股）等权的下月收益，和有几只。"""
    import pandas as pd
    p = panel[(panel["date"] >= pd.Timestamp(start)) & panel["fwd"].notna()]
    if member:
        p = p[p[member]]
    return p.groupby("date").agg(ret=("fwd", "mean"), n=("fwd", "size"), next=("next", "first")).reset_index()


def return_gap(a: "pd.DataFrame", b: "pd.DataFrame") -> dict:
    """甲、乙两种口径的等权月收益：各自的均值、乙 − 甲、折成一年多少。训练期、留出期分开。"""
    import pandas as pd
    m = a.merge(b, on="date", suffixes=("_a", "_b"))
    split = pd.Timestamp(SPLIT)
    out = {}
    for name, part in (("训练期", m[m["next_a"] <= split]), ("留出期", m[m["date"] > split])):
        gap = (part["ret_b"] - part["ret_a"]).to_numpy()
        out[name] = {"月数": int(len(part)), "甲月均收益_pct": float(part["ret_a"].mean() * 100),
                     "乙月均收益_pct": float(part["ret_b"].mean() * 100), "乙减甲_月_pct": float(gap.mean() * 100),
                     "乙减甲_年_pct": float(gap.mean() * 12 * 100), "差的t": _t(gap),
                     "甲平均只数": float(part["n_a"].mean()), "乙平均只数": float(part["n_b"].mean())}
    return out


def member_coverage(prices: dict, panel: "pd.DataFrame", histories: dict, fund: dict | None = None,
                    today: list[str] | None = None) -> dict:
    """历史上进过名单的股票，行情、财报取到了多少；逐年：6 月底名单里的股票，那个月在面板里有一行的占多少。"""
    import pandas as pd
    ever, odd = ever_members(histories)
    ok = [c for c in ever if prices.get(c, {}).get("quality") == "total_return"]
    left = sorted(set(ever) - set(today or []))                        # 进过名单、今天已经不在的
    missing = {c: (prices.get(c, {}).get("error") or prices.get(c, {}).get("quality") or "没取") for c in ever if c not in ok}
    years = {}
    have = panel.groupby("date")["sym"].agg(set)
    for year in range(2007, int(END[:4]) + 1):
        day = pd.Timestamp(f"{year}-06-30")
        listed = set()
        for h in histories.values():
            listed |= {plain(c) for c in (h.members_on(day.date()) or []) if plain(c)}
        if listed and day in have.index:
            years[str(year)] = {"名单里": len(listed), "当月有行情": len(listed & have[day]),
                                "比例": round(len(listed & have[day]) / len(listed), 4)}
    extra = {} if fund is None else {
        "有财报的": sum(1 for c in ever if fund.get(c)),
        "今天已经不在名单里的": {"只数": len(left), "行情完整": sum(1 for c in left if c in set(ok)),
                         "有财报的": sum(1 for c in left if fund.get(c))}}
    return {"进过名单的": len(ever) + len(odd), "不是沪深两市没算的": odd, "行情完整": len(ok), **extra,
            "没取到行情": len(missing), "没取到的": missing, "逐年（6 月底）": years,
            "名单": {i: h.counts() for i, h in histories.items()}}


def bias(prices_path: str, fund_path: str, members_dir: str, log=print) -> dict:
    """同一套检验在两种口径下各算一遍（只有 A 股）：甲 = 今天的成分股，乙 = 当时的成分股。"""
    prices = pickle.loads(Path(prices_path).read_bytes())
    fund = json.loads(Path(fund_path).read_text(encoding="utf-8"))
    histories = load_histories(members_dir)
    today = symbols()["CN"]
    ever, _ = ever_members(histories)
    t0 = time.time()
    panel = build_panel(prices, fund, sorted(set(today) | set(ever)))
    panel["member"] = member_flags(panel, histories)
    panel_a = panel[panel["sym"].isin(set(today))]
    log(f"月度面板：{len(panel)} 行（今天的成分股 {len(panel_a)} 行），{time.time() - t0:.0f} 秒")
    full = evaluate(panel_a, "CN")
    a, b = evaluate(panel_a, "CN", start=BIAS_FROM), evaluate(panel, "CN", start=BIAS_FROM, member="member")
    key = lambda r: (r["feature"], r["view"])  # noqa: E731
    by_b = {key(r): r for r in b}
    diff = []
    for r in a:
        o = by_b.get(key(r))
        if o is None:
            continue
        diff.append({"feature": r["feature"], "name": r["name"], "view": r["view"],
                     **{f"甲_{k}": r.get(k) for k in ("stat", "t", "half1", "half2", "hold_stat", "hold_t", "spread_pct", "pass")},
                     **{f"乙_{k}": o.get(k) for k in ("stat", "t", "half1", "half2", "hold_stat", "hold_t", "spread_pct", "pass")},
                     "t差": o["t"] - r["t"], "留出期t差": o["hold_t"] - r["hold_t"],
                     "训练期方向变了": bool(np.sign(o["t"]) != np.sign(r["t"]))})
    out = {"规则": {"出处": "docs/qpan-plan.md 6.3（2026-12-26 事先写下）", "用途": "只估计幸存者偏差，不是重新检验，不产生新的过关",
                   "偏差从哪个月底起比": BIAS_FROM, "分界": SPLIT, "数据截至": END},
           "覆盖": member_coverage(prices, panel, histories, fund, today),
           "特征覆盖": {"甲′": feature_coverage(panel_a[panel_a["date"] >= BIAS_FROM]),
                    "乙′": feature_coverage(panel[panel["member"] & (panel["date"] >= BIAS_FROM)])},
           "甲全段（和 12-01 的表对照用）": full, "甲′（今天的成分股）": a, "乙′（当时的成分股）": b, "对比": diff,
           "等权收益": return_gap(pool_returns(panel_a, BIAS_FROM), pool_returns(panel, BIAS_FROM, "member")),
           "乙′下三条都满足的（不算找到规律）": [f"{r['name']}（{r['view']}）" for r in b if r["pass"]]}
    return _clean(out)


def bias_table(rows: list[dict]) -> str:
    def num(x, fmt):
        return format(x, fmt) if x is not None and np.isfinite(x) else "—"
    lines = [f"{'特征':26s} {'看法':4s} {'甲 t':>6s} {'乙 t':>6s} {'差':>6s} {'甲留出 t':>8s} {'乙留出 t':>8s} {'差':>6s}"]
    for r in rows:
        lines.append(f"{r['name']:26s} {r['view']:4s} {num(r['甲_t'], '+6.1f')} {num(r['乙_t'], '+6.1f')} {num(r['t差'], '+6.1f')} "
                     f"{num(r['甲_hold_t'], '+8.1f')} {num(r['乙_hold_t'], '+8.1f')} {num(r['留出期t差'], '+6.1f')}")
    return "\n".join(lines)


# ---------------------------------------------------------------- 命令行 ----

def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="阶段 0~1：扩大数据、找规律")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, text in (("prices", "取约 1300 只股票 2005 年以来的日线"), ("fund", "取它们的财报")):
        p = sub.add_parser(name, help=text)
        p.add_argument("--out", required=True)
        p.add_argument("--cn-only", action="store_true", help="只取 A 股（估计幸存者偏差用不到美股）")
        p.add_argument("--members", help="members 命令存名单的目录：把历史上进过沪深300、中证500 的股票也取上")
        if name == "prices":
            p.add_argument("--cn-factor", choices=("tencent", "sina"), default="tencent",
                           help="A 股复权因子的来源（腾讯复权接口限流时用 sina）")
    p = sub.add_parser("members", help="用 Baostock 取沪深300、中证500 的历史成分股（要先装 baostock）")
    p.add_argument("--dir", required=True)
    p = sub.add_parser("bias", help="估计幸存者偏差：今天的成分股 / 当时的成分股两种口径各算一遍（规则见 docs/qpan-plan.md 6.3）")
    p.add_argument("--prices", required=True)
    p.add_argument("--fund", required=True)
    p.add_argument("--members", required=True)
    p.add_argument("--out", required=True)
    p = sub.add_parser("report", help="数据覆盖 + 全部检验（判定办法见本文件开头）")
    p.add_argument("--prices", required=True)
    p.add_argument("--fund", required=True)
    p.add_argument("--val", help="rl_pool val 取的东方财富每日估值，用来核对自己算的估值")
    p.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    say = lambda s: print(s, flush=True)  # noqa: E731
    syms = symbols()
    if a.cmd in ("prices", "fund"):
        if a.members:
            ever, odd = ever_members(load_histories(a.members))
            say(f"历史上进过名单的 {len(ever)} 只" + (f"（另有 {len(odd)} 只不是沪深两市的没算）" if odd else "") +
                f"，其中 {len(set(ever) - set(syms['CN']))} 只不在今天的名单里")
            syms["CN"] = sorted(set(syms["CN"]) | set(ever))
        if a.cn_only:
            syms["US"] = []
    if a.cmd == "prices":
        data = fetch_prices(syms["CN"] + syms["US"], a.out, say, cn_factor=a.cn_factor)
        want = set(syms["CN"] + syms["US"])
        ok = [c for c, v in data.items() if c in want and v.get("quality") == "total_return"]
        say(f"完成：{len(ok)} / {len(want)} 只复权完整")
    elif a.cmd == "fund":
        data = fetch_fund(syms, a.out, say)
        want = set(syms["CN"] + syms["US"])
        say(f"完成：{sum(1 for c, v in data.items() if c in want and v)} / {len(want)} 只有财报")
    elif a.cmd == "members":
        fetch_members(a.dir, say)
    elif a.cmd == "bias":
        res = bias(a.prices, a.fund, a.members, say)
        Path(a.out).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
        cov = dict(res["覆盖"], 没取到的=f"{len(res['覆盖']['没取到的'])} 只（明细在文件里）")
        say(json.dumps({"覆盖": cov, "等权收益": res["等权收益"]}, ensure_ascii=False, indent=1))
        say("甲全段（和 12-01 的表对照）：")
        say(table(res["甲全段（和 12-01 的表对照用）"]))
        say("甲′ / 乙′：")
        say(bias_table(res["对比"]))
        say("乙′下三条都满足的（不算找到规律）：" + ("、".join(res["乙′下三条都满足的（不算找到规律）"]) or "没有"))
    elif a.cmd == "report":
        res = report(a.prices, a.fund, a.val, say)
        Path(a.out).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
        say(json.dumps({k: res[k] for k in ("覆盖", "特征覆盖", "估值核对", "A 股整体估值的简单规则（参考）") if k in res},
                       ensure_ascii=False, indent=1))
        say(table(res["检验"]))
        say(f"过关：{res['过关数']}")


if __name__ == "__main__":
    main()
