"""A 股练、美股和日本股票验：一群猴子在几十只 A 股上一起练（共用一张 Q 表），再拿到没见过的市场上检验。

为什么这样练：
- rl.py 每次只在一只股票上练，7 年大约 1700 天，数据太少，学到的多半是这只股票的偶然波动。
- 这里把几十只 A 股的训练期放在一起练，一只猴子见过的行情多了几十倍；行情状态按每只股票"相对它自己的
  历史"分档（分档界限只用各自训练期的数据），所以练好的规则可以直接拿到别的股票、别的市场上用，不用再练。
- 除了空仓、满仓，还可以让猴子用半仓。

股票怎么选（名单和来源见 rl_universe.json；按固定随机种子抽，不手挑）：
- 训练池：沪深300 成分股排好序、按种子打乱，依次取，2016-06 以前没有行情的跳过，取满 60 只。
- 美股检验：标普500 成分股同样打乱后依次取，跳过之前调参看过测试期的、同一公司的第二类股票、
  2016-06 以前没有行情的，取满 30 只。
- 日本：在美国上市、10 年以上历史的日本公司 ADR 全部纳入，外加日本指数 ETF（数据源取不到东京的行情）。

「能用」的标准（在看美股、日本股票之前定下，之后不改）：在检验股票的测试期上（6 个随机种子平均）
1. 平均夏普比率不低于同期买入持有；
2. 跟持仓时间、买卖频率差不多的随机猴子比，平均跑赢 60% 以上。
两条都满足才算能用。检验最多看 3 次，每次一个只在 A 股上定好的候选，每次结果都记下来。

    .venv/bin/python -m stockagent.backtest.rl_pool sample --cache pool.pkl     # 抽样并取行情
"""

from __future__ import annotations

import argparse
import json
import math
import time
from datetime import date
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import rl, rl_tune
from .runner import BacktestError, _prepare

UNIVERSE_FILE = Path(__file__).with_name("rl_universe.json")
END = "2026-11-27"                       # 行情截止日期（README 里的数字对应这一天的行情）
WARMUP = 130                             # 预热 K 线：120 日涨跌这样的长周期特征一开始就算得出来
HISTORY_FROM = date(2016, 6, 1)          # 行情要从这一天以前就有，10 年的区间和预热才完整
SAMPLE_SEED = 20261130
POOL_SIZE, US_SIZE = 60, 30
US_SEEN = ("AAPL", "MSFT", "GOOGL", "JPM", "KO", "JNJ", "XOM", "WMT")   # 之前调奖惩时看过它们的测试期
SECOND_CLASS = ("GOOG", "FOX", "NWS")    # 同一家公司的第二类股票，只取第一类
MARKET_PROXY = {"CN": "510300", "US": "SPY", "JP": "EWJ"}               # 各市场的大盘参照


# ---------------------------------------------------------------- 抽样 ----

def universe() -> dict:
    with open(UNIVERSE_FILE, encoding="utf-8") as fh:
        return json.load(fh)


def shuffled(codes, seed: int = SAMPLE_SEED) -> list[str]:
    """先排序再按种子打乱：名单来源的排列顺序不影响结果。"""
    ordered = sorted(set(codes))
    return [ordered[i] for i in np.random.default_rng(seed).permutation(len(ordered))]


def draw(codes, n: int, ok, skip=(), seed: int = SAMPLE_SEED) -> tuple[list[str], dict]:
    """按打乱后的顺序依次取，ok(代码) 为真才要，凑满 n 只。返回 (入选, {没入选的代码: 原因})。"""
    picked, passed = [], {}
    for code in shuffled(codes, seed):
        if len(picked) >= n:
            break
        if code in skip:
            passed[code] = "规则排除"
            continue
        reason = ok(code)
        if reason is None:
            picked.append(code)
        else:
            passed[code] = reason
    return picked, passed


def history_problem(prep) -> str | None:
    """行情够不够用：从 HISTORY_FROM 以前就有、复权完整。够用返回 None，否则返回原因。"""
    first = prep.hist.df["date"].iloc[0].date()
    if first > HISTORY_FROM:
        return f"行情从 {first} 才开始"
    if prep.hist.quality != "total_return" and prep.sym.kind != "index":
        return "复权数据不完整"
    return None


class Basket:
    """行情缓存（pickle，只读自己生成的）。取不到复权数据时等一会儿重试，不因为临时故障就跳过一只股票。"""

    def __init__(self, path: str | None, end: str = END, log=None):
        self.path, self.end, self.log = path, end, log
        self.data: dict = {}
        if path and Path(path).exists():
            import pickle
            with open(path, "rb") as fh:
                self.data = pickle.load(fh)

    def save(self) -> None:
        if self.path:
            import pickle
            with open(self.path, "wb") as fh:
                pickle.dump(self.data, fh)

    def get(self, symbol: str, tries: int = 5):
        hit = self.data.get(symbol)
        if hit is not None and str(hit[0].end) == self.end:
            return hit
        last = None
        for k in range(tries):
            try:
                bt = rl.backtest_spec(rl.RLSpec(symbol=symbol, end=self.end))
                prep = _prepare(bt, WARMUP)
                if prep.hist.degraded and prep.sym.kind != "index":
                    raise BacktestError("复权数据暂时没取到")
                self.data[symbol] = (bt, prep)
                self.save()
                return bt, prep
            except BacktestError as exc:
                last = exc
                if any(w in str(exc) for w in ("找不到", "没有")):   # 代码不存在、没有行情：不是临时故障，不用重试
                    raise
                if self.log:
                    self.log(f"  {symbol} 第 {k + 1} 次没取到：{exc}")
                time.sleep(15 * (k + 1))
        raise BacktestError(f"{symbol} 的行情取了 {tries} 次都没取到：{last}")


def sample(basket: Basket, log=None) -> dict:
    """按规则抽出训练池、美股检验篮子和日本篮子，顺带把行情取好。"""
    u = universe()

    def ok(code: str) -> str | None:
        try:
            _, prep = basket.get(code)
        except BacktestError as exc:
            if "没有" in str(exc) or "找不到" in str(exc):
                return f"没有行情：{exc}"
            raise                                       # 临时故障：停下来，稍后重跑会接着取
        return history_problem(prep)

    pool, pool_out = draw(list(u["csi300"]["成分"]), POOL_SIZE, ok)
    if log:
        log(f"训练池：{len(pool)} 只，按顺序跳过 {len(pool_out)} 只")
    us, us_out = draw(u["sp500"]["代码"], US_SIZE, ok, skip=US_SEEN + SECOND_CLASS)
    if log:
        log(f"美股检验：{len(us)} 只，按顺序跳过 {len(us_out)} 只")
    jp = list(u["japan_adr"]["代码"])
    jp_out = {}
    for code in jp:
        reason = ok(code)
        if reason:
            jp_out[code] = reason
    jp = [c for c in jp if c not in jp_out]
    for proxy in MARKET_PROXY.values():
        basket.get(proxy)
    return {"pool": pool, "us": us, "jp": jp, "skipped": {"pool": pool_out, "us": us_out, "jp": jp_out},
            "seed": SAMPLE_SEED, "end": basket.end}


# ---------------------------------------------------------------- 财报 ----

FUND_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"     # 东方财富数据中心（公开接口）


def _fund_rows(report: str, filt: str, columns: str, sort: str) -> list[dict]:
    from ..data import http
    out, page = [], 1
    while True:
        d = http.get_json(FUND_URL, params={"reportName": report, "columns": columns, "filter": filt,
                                            "pageNumber": page, "pageSize": 500, "sortColumns": sort, "sortTypes": 1},
                          timeout=20)
        res = (d or {}).get("result") or {}
        out += res.get("data") or []
        if page >= (res.get("pages") or 1):
            return out
        page += 1
        time.sleep(0.5)


def _day(text) -> str | None:
    return str(text)[:10] if text else None


def fetch_fundamentals(prep) -> list[dict]:
    """一只股票历年的业绩：[{period 报告期, notice 公告日, growth 净利润同比%, sales 营收同比%}]，按报告期排序。

    A 股用业绩报表（累计口径的同比）；美股和在美国上市的公司用单季报的同比。基金没有财报，返回空列表。"""
    sym = prep.sym
    if sym.kind != "stock":
        return []
    if sym.market == "CN":
        rows = _fund_rows("RPT_LICO_FN_CPD", f'(SECURITY_CODE="{sym.code}")', "REPORTDATE,NOTICE_DATE,SJLTZ,YSTZ",
                          "REPORTDATE")
        recs = [{"period": _day(r.get("REPORTDATE")), "notice": _day(r.get("NOTICE_DATE")),
                 "growth": r.get("SJLTZ"), "sales": r.get("YSTZ")} for r in rows]
    elif sym.market == "US":
        rows, sales_key = [], "OPERATE_INCOME_YOY"
        codes = dict.fromkeys([sym.code, sym.code.replace(".", "_")])     # BRK.B 这种代码两种写法都试
        tables = (("RPT_USF10_FN_GMAININDICATOR", "OPERATE_INCOME_YOY"),   # 一般公司
                  ("RPT_USF10_FN_BMAININDICATOR", "TOTAL_INCOME_YOY"),     # 银行
                  ("RPT_USF10_FN_IMAININDICATOR", "TOTAL_INCOME_YOY"))     # 保险和其他金融
        for (table, key), code, suffix in ((t, c, x) for t in tables for c in codes for x in (".O", ".N", ".A")):
            rows = _fund_rows(table, f'(SECUCODE="{code}{suffix}")',
                              f"REPORT_DATE,NOTICE_DATE,DATE_TYPE,PARENT_HOLDER_NETPROFIT_YOY,{key}", "REPORT_DATE")
            if rows:
                sales_key = key
                break
        quarterly = [r for r in rows if r.get("DATE_TYPE") == "单季报"]
        recs = [{"period": _day(r.get("REPORT_DATE")), "notice": _day(r.get("NOTICE_DATE")),
                 "growth": r.get("PARENT_HOLDER_NETPROFIT_YOY"), "sales": r.get(sales_key)}
                for r in (quarterly or rows)]
    else:
        return []
    ok = [r for r in recs if r["period"] and r["notice"] and r["notice"] >= r["period"]]   # 公告日早于报告期的是错数据
    return sorted(ok, key=lambda r: r["period"])


def fund_features(records: list[dict], dates) -> dict[str, np.ndarray]:
    """按「那天能看到的」把财报摊到每个交易日：公告日的下一天起才算看得到；同时看得到几期时取报告期最新的一期。

    返回 growth、sales（最新一期的同比）和 fresh（离最近一次业绩公告过了几个交易日）。"""
    n = len(dates)
    out = {k: np.full(n, np.nan) for k in ("growth", "sales", "fresh")}
    if not records:
        return out
    days = np.asarray(dates, dtype="datetime64[D]")
    recs = sorted(records, key=lambda r: r["notice"])
    avail = np.asarray([np.datetime64(r["notice"]) + np.timedelta64(1, "D") for r in recs])
    best, last_notice_idx, j = None, None, 0
    for t in range(n):
        while j < len(recs) and avail[j] <= days[t]:
            if best is None or recs[j]["period"] >= best["period"]:
                best = recs[j]
            last_notice_idx = t                      # 这一天起看得到新公告
            j += 1
        if best is not None:
            for k in ("growth", "sales"):
                v = best.get(k)
                out[k][t] = float(v) if v is not None else np.nan
            out["fresh"][t] = t - last_notice_idx
    return out


def fetch_valuation(prep) -> list[list]:
    """A 股每日估值（东方财富，2018 年起）：[[日期, 市盈率TTM, 市净率]...]。其它市场返回空列表。"""
    if prep.sym.market != "CN" or prep.sym.kind != "stock":
        return []
    rows = _fund_rows("RPT_VALUEANALYSIS_DET", f'(SECURITY_CODE="{prep.sym.code}")', "TRADE_DATE,PE_TTM,PB_MRQ",
                      "TRADE_DATE")
    return [[_day(r.get("TRADE_DATE")), r.get("PE_TTM"), r.get("PB_MRQ")] for r in rows if r.get("TRADE_DATE")]


def val_features(rows: list, dates) -> dict[str, np.ndarray]:
    """盈利收益率（1/市盈率，亏损时为负）和账面市值比（1/市净率），晚一天用：当天收盘后才发的财报不提前用上。"""
    import pandas as pd
    n = len(dates)
    out = {"ey": np.full(n, np.nan), "bp": np.full(n, np.nan)}
    if not rows:
        return out
    df = pd.DataFrame(rows, columns=["date", "pe", "pb"]).dropna(subset=["date"])
    df["date"] = pd.to_datetime(df["date"])
    df = df.drop_duplicates("date").set_index("date").sort_index()
    with np.errstate(divide="ignore", invalid="ignore"):
        ey = 1.0 / pd.to_numeric(df["pe"], errors="coerce")
        bp = 1.0 / pd.to_numeric(df["pb"], errors="coerce")
    idx = pd.DatetimeIndex(dates)
    for key, series in (("ey", ey), ("bp", bp)):
        series = series.replace([np.inf, -np.inf], np.nan)
        aligned = series.reindex(idx, method="ffill").to_numpy(dtype=float)
        out[key][1:] = aligned[:-1]                 # 晚一天
    return out


# ---------------------------------------------------------------- 日期 ----

SPLIT = "2023-11-24"                     # 训练期最后一天（10 年里大约前 70%），之后是测试期
FOLDS = (("2018-11-26", "2019-11-22"), ("2019-11-25", "2020-11-20"), ("2020-11-23", "2021-11-19"),
         ("2021-11-22", "2022-11-18"), ("2022-11-21", "2023-11-24"))   # A 股上滚动验证的 5 段，都在训练期以内


def first_on_or_after(prep, day: str) -> int:
    return int(np.searchsorted(prep.hist.df["date"].to_numpy(), np.datetime64(day), side="left"))


def last_on_or_before(prep, day: str) -> int:
    return int(np.searchsorted(prep.hist.df["date"].to_numpy(), np.datetime64(day), side="right")) - 1


def horizon(prep) -> int:
    return 2 if prep.cfg.execution == "next_open" else 1


# ---------------------------------------------------------------- 特征 ----

FEATURES = {                             # 都只用当根及之前的数据；分档时每只股票各按自己训练期的三等分
    "long": "120 日涨跌",
    "trend": "20 日涨跌",
    "short": "5 日涨跌",
    "volume": "量能（成交量 ÷ 20 日均量）",
    "market": "大盘 60 日涨跌",
    "vol": "20 日波动",
    "growth": "最近一期净利润同比",                  # 财报：公告日的下一天起才看得到
    "sales": "最近一期营收同比",
    "fresh": "离上次业绩公告的交易日数",
    "ey": "盈利收益率（1 ÷ 市盈率）",              # 估值：只有 A 股有，2018 年起
    "bp": "账面市值比（1 ÷ 市净率）",
}
FUND_FEATURES = ("growth", "sales", "fresh", "ey", "bp")
FEATURE_SETS = {
    "base": ("trend", "short", "volume"),                       # 和单只股票训练（rl.py）一样
    "long": ("long", "trend", "short", "volume"),
    "market": ("long", "trend", "short", "volume", "market"),
    "slow": ("long", "trend", "market"),
    "all": ("long", "trend", "short", "volume", "market", "vol"),
    "lm": ("long", "market"),                                   # 只看长期趋势和大盘
    "slowvol": ("long", "trend", "market", "vol"),
    "earn": ("growth", "fresh", "trend"),                       # 业绩好坏、刚公布没多久、股价反应
    "slowgrowth": ("long", "trend", "market", "growth"),
    "slowearn": ("long", "trend", "market", "growth", "fresh"),
    "fundall": ("long", "trend", "market", "growth", "sales", "fresh"),
    "value": ("long", "trend", "market", "ey"),
    "valgrowth": ("long", "trend", "market", "ey", "growth"),
    "cheap": ("ey", "bp", "trend"),
}


def uses_fundamentals(fset: str) -> bool:
    return any(f in FUND_FEATURES for f in FEATURE_SETS[fset])
SIZES = {"full": (0.0, 1.0), "half": (0.0, 0.5, 1.0)}          # 能按的仓位：空仓/满仓，或者再加半仓


def _ret(x: np.ndarray, k: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if len(x) > k:
        with np.errstate(divide="ignore", invalid="ignore"):
            out[k:] = x[k:] / x[:-k] - 1.0
    return out


def market_series(prep) -> "pd.Series":
    """大盘参照的 60 日涨跌，按日期索引。"""
    import pandas as pd
    df = prep.hist.df
    return pd.Series(_ret(df["close"].to_numpy(dtype=float), 60), index=pd.DatetimeIndex(df["date"]))


def raw_features(prep, market: "pd.Series | None", fund: list | None = None, val: list | None = None
                 ) -> dict[str, np.ndarray]:
    import pandas as pd
    df = prep.hist.df
    c = df["close"].to_numpy(dtype=float)
    v = df["volume"].to_numpy(dtype=float)
    out = {"long": _ret(c, 120), "trend": _ret(c, 20), "short": _ret(c, 5)}
    avg = pd.Series(v).rolling(20, min_periods=20).mean().to_numpy()
    with np.errstate(divide="ignore", invalid="ignore"):
        ratio = np.where(avg > 0, v / avg, np.nan)
    ratio[~np.isfinite(ratio)] = np.nan
    out["volume"] = ratio
    out["vol"] = pd.Series(_ret(c, 1)).rolling(20, min_periods=20).std().to_numpy()
    if market is not None:                     # 大盘当天（或之前最近一天）的值，不会用到以后的数据
        out["market"] = market.reindex(pd.DatetimeIndex(df["date"]), method="ffill").to_numpy(dtype=float)
    else:
        out["market"] = np.full(len(c), np.nan)
    out.update(fund_features(fund or [], df["date"]))
    out.update(val_features(val or [], df["date"]))
    return out


def make_env(prep, raw: dict, fset: tuple, fit_hi: int) -> tuple[rl._Env, list, int]:
    """行情状态按 [i0, fit_hi] 的三等分分档。返回 (环境, 各特征的分档界限, 特征齐全的第一根)。"""
    df, cfg = prep.hist.df, prep.cfg
    n = len(df)
    market = np.zeros(n, dtype=int)
    edges = []
    for name in fset:
        e = rl._edges(raw[name][prep.i0:fit_hi + 1])
        edges.append(e)
        market = market * rl.LEVELS + rl._levels(raw[name], e)
    o = df["open"].to_numpy(dtype=float)
    c = df["close"].to_numpy(dtype=float)
    xp = np.full(n, np.nan)
    if cfg.execution == "next_open":
        xp[:-1] = o[1:]
    else:
        xp[:] = c
    ret = np.full(n, np.nan)
    with np.errstate(divide="ignore", invalid="ignore"):
        ret[:-1] = xp[1:] / xp[:-1] - 1.0
    costs = rl._side_costs(cfg.rules, cfg.slippage)
    env = rl._Env(market.tolist(), c.tolist(), xp.tolist(), ret.tolist(), costs[0], costs[1])
    ok = np.all([np.isfinite(raw[name]) for name in fset], axis=0)
    ta = next((t for t in range(prep.i0, n) if ok[t]), n)
    return env, edges, ta


# ---------------------------------------------------------------- 训练 ----

def n_pos(sizes: tuple) -> int:
    """持仓状态：空仓 1 种；每种仓位再分赚钱 / 小亏 / 亏超红线 3 种。"""
    return 1 + 3 * (len(sizes) - 1)


def pos_state(k: int, close: float, entry: float) -> int:
    if k == 0:
        return 0
    g = close / entry - 1.0
    return 1 + 3 * (k - 1) + (0 if g >= 0.0 else (1 if g > -rl.RED_LINE else 2))


def train_pool(stocks: list, n_market: int, sizes: tuple, preset: rl.Preset, epochs: int, seed: int) -> list:
    """一只猴子在多只股票上练（共用一张 Q 表）。stocks：[(环境, (训练第一根, 最后一根))...]。

    奖惩和 rl._train 的按天结算一样（仓位可以是小数）；只有一只股票、仓位只有空仓/满仓时，结果和 rl._train 完全相同。"""
    if preset.sharpe or preset.realized:
        raise ValueError("一起练只支持按账户涨跌每天结算的奖惩（不支持夏普式、只在卖出时结算）")
    rng = np.random.default_rng(seed)
    n_act = len(sizes)
    npos = n_pos(sizes)
    q = [0.0] * (n_market * npos * n_act)
    count = [0] * len(q)
    rates = rl._rates()
    n_rates, floor, gamma = len(rates), rates[-1], preset.gamma
    loss_mult, red_mult, cm = preset.loss_mult, preset.red_mult, preset.cost_mult
    risk100, miss100 = preset.risk * 100.0, preset.miss * 100.0
    red = rl.RED_LINE
    decay = max(1.0, epochs * rl.EPS_DECAY)
    order = np.arange(len(stocks))
    for ep in range(epochs):
        eps = max(rl.EPS_END, 1.0 - (1.0 - rl.EPS_END) * ep / decay)
        if len(order) > 1:
            rng.shuffle(order)
        for e in order.tolist():
            env, (t0, t1) = stocks[e]
            steps = t1 - t0 + 1
            if steps < 2:
                continue
            market, close, xp, ret = env.market, env.close, env.exec_px, env.ret
            buy_c, sell_c = env.buy_cost * cm, env.sell_cost * cm
            explore = (rng.random(steps) < eps).tolist()
            coin = rng.integers(0, n_act, steps).tolist()
            k, entry, p = 0, 0.0, 0
            s = market[t0] * npos
            for j in range(steps):
                t = t0 + j
                i = s * n_act
                if explore[j]:
                    a = coin[j]
                else:
                    a, best = 0, q[i]
                    for b in range(1, n_act):
                        if q[i + b] > best:
                            a, best = b, q[i + b]
                w0, w = sizes[k], sizes[a]
                r = ret[t]
                dw = w - w0
                x = (w * r - (dw * buy_c if dw > 0.0 else -dw * sell_c)) * 100.0
                if x < 0.0:
                    x *= loss_mult
                    if w > 0.0 and p > 0 and (p - 1) % 3 == 2:     # 亏过红线还拿着
                        x *= red_mult
                if w > 0.0 and risk100:
                    x -= risk100 * (w * r) * (w * r)
                if w < 1.0 and miss100 and r > 0.0:                # 踏空：没拿满时涨了
                    x -= miss100 * (1.0 - w) * r
                if w > 0.0:
                    if w0 == 0.0:
                        entry = xp[t]
                    elif dw > 0.0:
                        entry = (w0 * entry + dw * xp[t]) / w
                else:
                    entry = 0.0
                k = a
                idx = i + a
                c = count[idx]
                count[idx] = c + 1
                lr = rates[c] if c < n_rates else floor
                if j + 1 < steps:
                    t2 = t + 1
                    if w > 0.0:
                        g = close[t2] / entry - 1.0
                        p = 1 + 3 * (a - 1) + (0 if g >= 0.0 else (1 if g > -red else 2))
                    else:
                        p = 0
                    s2 = market[t2] * npos + p
                    jj = s2 * n_act
                    best = q[jj]
                    for b in range(1, n_act):
                        if q[jj + b] > best:
                            best = q[jj + b]
                    q[idx] += lr * (x + gamma * best - q[idx])
                    s = s2
                else:
                    q[idx] += lr * (x - q[idx])
    return q


def greedy(q: list, n_states: int, n_act: int) -> list[int]:
    """每个状态按哪个键：分不出高下（比如没见过的状态）时取仓位小的。"""
    out = []
    for s in range(n_states):
        i = s * n_act
        a, best = 0, q[i]
        for b in range(1, n_act):
            if q[i + b] > best:
                a, best = b, q[i + b]
        out.append(a)
    return out


def vote(qs: list, n_states: int, n_act: int) -> list[int]:
    """几只猴子多数表决；票数一样时取仓位小的。"""
    pols = [greedy(q, n_states, n_act) for q in qs]
    out = []
    for s in range(n_states):
        votes = [0] * n_act
        for pol in pols:
            votes[pol[s]] += 1
        out.append(votes.index(max(votes)))
    return out


# ---------------------------------------------------------------- 照规则操作 ----

def simulate(env, policy: list, span: tuple, sizes: tuple) -> tuple[np.ndarray, np.ndarray]:
    """按策略表操作（从空仓开始），每天的账户收益（扣真实费用）和仓位。仓位只有 0/1 时和 rl_tune._path 一样。"""
    npos = n_pos(sizes)
    market, close, xp, ret = env.market, env.close, env.exec_px, env.ret
    k, entry = 0, 0.0
    daily, pos = [], []
    for t in range(span[0], span[1] + 1):
        a = policy[market[t] * npos + pos_state(k, close[t], entry)]
        w0, w = sizes[k], sizes[a]
        dw = w - w0
        g = 1.0
        if dw > 0.0:
            g *= 1.0 - dw * env.buy_cost
        elif dw < 0.0:
            g *= 1.0 + dw * env.sell_cost
        if w > 0.0:
            if w0 == 0.0:
                entry = xp[t]
            elif dw > 0.0:
                entry = (w0 * entry + dw * xp[t]) / w
            g *= 1.0 + w * ret[t]
        else:
            entry = 0.0
        k = a
        daily.append(g - 1.0)
        pos.append(w)
    return np.array(daily), np.array(pos, dtype=float)


def targets(env, policy: list, lo: int, hi: int, n: int, sizes: tuple) -> np.ndarray:
    """按策略表在 [lo, hi] 每根收盘后给出目标仓位（交给回测引擎撮合）。"""
    npos = n_pos(sizes)
    market, close, xp = env.market, env.close, env.exec_px
    out = np.zeros(n)
    k, entry = 0, 0.0
    for t in range(lo, hi + 1):
        a = policy[market[t] * npos + pos_state(k, close[t], entry)]
        w0, w = sizes[k], sizes[a]
        out[t] = w
        if w > 0.0:
            if w0 == 0.0:
                entry = xp[t]
                if not math.isfinite(entry):           # 最后一根：没有下一次成交了
                    break
            elif w > w0:
                entry = (w0 * entry + (w - w0) * xp[t]) / w
        else:
            entry = 0.0
        k = a
    return out


# ---------------------------------------------------------------- 打分 ----

@dataclass(frozen=True)
class Config:
    """一种练法：看哪些特征、能按哪几种仓位、按哪个方案的奖惩、各练多少。"""
    fset: str = "base"
    sizes: str = "full"
    reward: str = "steady"
    epochs: int = 30
    monkeys: int = 5
    solo: bool = False          # True：像网页上那样每只股票单独练（作对照）
    tweak: tuple = ()           # 在奖惩方案上再改几个旋钮，比如 (("gamma", 0.98),)

    @property
    def name(self) -> str:
        extra = "".join(f"/{k}={v:g}" for k, v in self.tweak) + (f"/练{self.epochs}轮" if self.epochs != 30 else "")
        return f"{'单独练' if self.solo else '一起练'}/{self.fset}/{self.sizes}{extra}"

    def preset(self) -> rl.Preset:
        from dataclasses import replace
        return replace(rl.PRESETS[self.reward], **dict(self.tweak))


# 第一批：各种特征 × 仓位，外加网页上那种单独练作对照
DEV_CONFIGS = ([Config(f, z) for f in ("base", "long", "market", "slow", "all") for z in SIZES]
               + [Config("base", "full", solo=True, epochs=rl.RLSpec(symbol="x").episodes)])
# 第二批：在第一批最好的（slow/half）周围试奖惩、眼光、练多久和更少的特征
DEV_CONFIGS_2 = [Config("slow", "half", tweak=(("gamma", 0.95),)), Config("slow", "half", tweak=(("gamma", 0.98),)),
                 Config("slow", "half", tweak=(("cost_mult", 16.0),)), Config("slow", "half", tweak=(("miss", 0.1),)),
                 Config("slow", "half", tweak=(("loss_mult", 1.1),)),
                 Config("slow", "half", epochs=60), Config("lm", "half"), Config("lm", "full"),
                 Config("slowvol", "half")]
# 第三批：加上财报（业绩好坏、刚公布没多久）
DEV_CONFIGS_3 = [Config("earn", "full"), Config("earn", "half"), Config("slowgrowth", "full"),
                 Config("slowgrowth", "half"), Config("slowearn", "full"), Config("slowearn", "half"),
                 Config("fundall", "half"), Config("slowearn", "half", tweak=(("gamma", 0.95),)),
                 Config("slowearn", "half", tweak=(("miss", 0.1),))]
# 第四批：加上估值（只有 A 股有，所以只能先在 A 股上看有没有用）
DEV_CONFIGS_4 = [Config("value", "full"), Config("value", "half"), Config("valgrowth", "full"),
                 Config("valgrowth", "half"), Config("cheap", "full"), Config("cheap", "half")]
ALL_CONFIGS = DEV_CONFIGS + DEV_CONFIGS_2 + DEV_CONFIGS_3 + DEV_CONFIGS_4
_DATA: dict = {}                # 子进程里的行情（只读）
_FUND: dict = {}                # 子进程里的财报（只读）：{代码: fetch_fundamentals 的结果}
_VAL: dict = {}                 # 子进程里的 A 股每日估值（只读）：{代码: fetch_valuation 的结果}


def _init_worker(cache_path: str | None, data: dict | None = None, fund: dict | None = None) -> None:
    global _DATA, _FUND, _VAL
    if cache_path and Path(cache_path + ".val.json").exists():
        with open(cache_path + ".val.json", encoding="utf-8") as fh:
            _VAL = json.load(fh)
    if data is not None:
        _DATA = data
    else:
        import pickle
        with open(cache_path, "rb") as fh:
            _DATA = pickle.load(fh)
    if fund is not None:
        _FUND = fund
    elif cache_path and Path(cache_path + ".fund.json").exists():
        with open(cache_path + ".fund.json", encoding="utf-8") as fh:
            _FUND = json.load(fh)


def _train_policy(cfg: Config, stocks: list, seed: int) -> list[int]:
    sizes = SIZES[cfg.sizes]
    n_market = rl.LEVELS ** len(FEATURE_SETS[cfg.fset])
    qs = [train_pool(stocks, n_market, sizes, cfg.preset(), cfg.epochs, seed * 1000 + k)
          for k in range(cfg.monkeys)]
    return vote(qs, n_market * n_pos(sizes), len(sizes))


def _window_stats(prep, env, policy: list, span: tuple, sizes: tuple, seed: int) -> dict:
    daily, pos = simulate(env, policy, span, sizes)
    ppy = prep.cfg.rules.periods_per_year
    st = rl_tune._stats(daily, pos, ppy)
    ret = np.asarray(env.ret[span[0]:span[1] + 1])
    bh = rl_tune._stats(ret, np.ones(len(ret)), ppy)
    st["beat_pct"] = None
    if st["exposure_pct"] >= 1:                      # 随机猴子：平均仓位和换手跟它差不多
        rand = rl_tune._random_returns(seed + 99_991, ret, st["exposure_pct"] / 100, st["switches"] / 100,
                                       env.buy_cost, env.sell_cost)
        st["beat_pct"] = float((rand < st["return_pct"]).mean()) * 100
    st.update(bh_sharpe=bh["sharpe"], bh_return_pct=bh["return_pct"], bh_mdd_pct=bh["mdd_pct"])
    return st


def _dev_job(args) -> tuple[str, list]:
    """一种练法 × 一段验证 × 一个种子：在训练池各股票这段之前的数据上练，在这段上打分。"""
    cfg, fold, seed, pool = args
    d0, d1 = FOLDS[fold]
    mk = market_series(_DATA[MARKET_PROXY["CN"]][1])
    fset, sizes = FEATURE_SETS[cfg.fset], SIZES[cfg.sizes]
    stocks, vals = [], []
    for sym in pool:
        prep = _DATA[sym][1]
        v0, v1 = first_on_or_after(prep, d0), last_on_or_before(prep, d1)
        env, _, ta = make_env(prep, raw_features(prep, mk, _FUND.get(sym), _VAL.get(sym)), fset, v0 - 1)
        h = horizon(prep)
        if v0 - 1 - h - ta < 120 or v1 - h <= v0:
            continue
        stocks.append((env, (ta, v0 - 1 - h)))
        vals.append((sym, prep, env, (v0, v1 - h)))
    rows = []
    if cfg.solo:                                       # 对照：每只股票只在自己的数据上练
        for (env, span), (sym, prep, _, val) in zip(stocks, vals):
            policy = _train_policy(cfg, [(env, span)], seed)
            rows.append({"sym": sym, "fold": fold, "seed": seed, **_window_stats(prep, env, policy, val, sizes, seed)})
    else:
        policy = _train_policy(cfg, stocks, seed)
        for sym, prep, env, val in vals:
            rows.append({"sym": sym, "fold": fold, "seed": seed, **_window_stats(prep, env, policy, val, sizes, seed)})
    return cfg.name, rows


def _run(jobs: list, fn, workers: int, cache: str | None, data: dict | None, log=None, label: str = "",
         fund: dict | None = None) -> list:
    from concurrent.futures import ProcessPoolExecutor
    out, t0 = [], time.time()
    if workers > 1:
        with ProcessPoolExecutor(workers, initializer=_init_worker, initargs=(cache, None, fund)) as pool:
            for k, res in enumerate(pool.map(fn, jobs)):
                out.append(res)
                if log and ((k + 1) % max(1, len(jobs) // 10) == 0 or k + 1 == len(jobs)):
                    log(f"  {label}{k + 1}/{len(jobs)}，{time.time() - t0:.0f} 秒")
    else:
        _init_worker(cache, data, fund)
        out = [fn(j) for j in jobs]
    return out


def summarize_rows(rows: list) -> dict:
    beats = [r["beat_pct"] for r in rows if r["beat_pct"] is not None]
    return {
        "n": len(rows),
        "sharpe": float(np.mean([r["sharpe"] for r in rows])),
        "bh_sharpe": float(np.mean([r["bh_sharpe"] for r in rows])),
        "return_pct": float(np.median([r["return_pct"] for r in rows])),
        "bh_return_pct": float(np.median([r["bh_return_pct"] for r in rows])),
        "mdd_pct": float(np.mean([r["mdd_pct"] for r in rows])),
        "bh_mdd_pct": float(np.mean([r["bh_mdd_pct"] for r in rows])),
        "exposure_pct": float(np.mean([r["exposure_pct"] for r in rows])),
        "switches": float(np.mean([r["switches"] for r in rows])),
        "beat_random_pct": float(np.mean(beats)) if beats else None,
    }


def dev(pool: list, configs=DEV_CONFIGS, seeds=(7, 8, 9), workers: int = 1, cache: str | None = None,
        data: dict | None = None, log=None, fund: dict | None = None) -> dict:
    """只在 A 股上比较各种练法：5 段滚动验证 × 几个种子，按平均夏普排序。"""
    jobs = [(c, f, s, pool) for c in configs for f in range(len(FOLDS)) for s in seeds]
    rows: dict[str, list] = {}
    for name, part in _run(jobs, _dev_job, workers, cache, data, log, "A 股验证 ", fund):
        rows.setdefault(name, []).extend(part)
    table = []
    for c in configs:
        r = rows.get(c.name, [])
        if not r:
            continue
        row = {"config": c.name, "fset": c.fset, "sizes": c.sizes, "solo": c.solo, **summarize_rows(r),
               "folds": [summarize_rows([x for x in r if x["fold"] == f]) for f in range(len(FOLDS))]}
        table.append(row)
    table.sort(key=lambda r: -r["sharpe"])
    best = next((r for r in table if not r["solo"]), None)
    return {"table": table, "best": best["config"] if best else None, "rows": rows}


# ---------------------------------------------------------------- 检验 ----

def _final_policy_job(args) -> tuple[int, list]:
    cfg, seed, pool = args
    mk = market_series(_DATA[MARKET_PROXY["CN"]][1])
    stocks = []
    for sym in pool:
        prep = _DATA[sym][1]
        split = first_on_or_after(prep, _next_day(SPLIT))
        env, _, ta = make_env(prep, raw_features(prep, mk, _FUND.get(sym), _VAL.get(sym)), FEATURE_SETS[cfg.fset], split - 1)
        stocks.append((env, (ta, split - 1 - horizon(prep))))
    return seed, _train_policy(cfg, stocks, seed)


def _next_day(day: str) -> str:
    return str(np.datetime64(day) + np.timedelta64(1, "D"))


def _check_job(args) -> dict:
    """一只股票 × 一个种子：分档只用它自己测试期以前的数据，按完整流程（回测引擎、随机猴子）在测试期上跑。"""
    from . import engine, metrics
    cfg, sym, group, seed, policy = args
    _, prep = _DATA[sym]
    mk = market_series(_DATA[MARKET_PROXY[group]][1])
    df, ecfg = prep.hist.df, prep.cfg
    n = len(df)
    lo = first_on_or_after(prep, _next_day(SPLIT))
    hi = prep.i1
    sizes = SIZES[cfg.sizes]
    env, _, ta = make_env(prep, raw_features(prep, mk, _FUND.get(sym), _VAL.get(sym)), FEATURE_SETS[cfg.fset], lo - 1)
    if policy is None:                             # 单独练：只在这只股票自己的训练期上练
        policy = _train_policy(cfg, [(env, (ta, lo - 1 - horizon(prep)))], seed)
    tgt = targets(env, policy, lo, hi, n, sizes)
    res = engine.run(df, tgt, ecfg, lo, hi)
    cap, ppy = ecfg.initial_capital, ecfg.rules.periods_per_year
    m = metrics.compute(res.dates, res.equity, res.benchmark, res.position, res.trades, cap, ppy, 0.0)
    path = tgt[lo:hi + 1]
    exposure = float(path.mean())
    switches = float(np.abs(np.diff(np.concatenate([[0.0], path]))).sum()) / len(path)
    ret = float(res.equity[-1] / cap - 1) * 100
    beat = None
    if exposure * 100 >= 1:
        rng = np.random.default_rng(seed + 99_991)
        rand = [float(engine.run(df, rl._random_targets(rng, n, lo, hi, exposure, switches), ecfg, lo, hi).equity[-1]
                      / cap - 1) * 100 for _ in range(rl.RANDOM_MONKEYS)]
        beat = float(np.mean([x < ret for x in rand])) * 100
    return {"sym": sym, "name": prep.name, "group": group, "seed": seed,
            "start": res.dates[0], "end": res.dates[-1],
            "sharpe": rl_tune._sharpe_from(res.equity, cap, ppy),
            "bh_sharpe": rl_tune._sharpe_from(res.benchmark, cap, ppy),
            "return_pct": ret, "bh_return_pct": m["benchmark"]["total_return_pct"],
            "mdd_pct": m["max_drawdown_pct"], "bh_mdd_pct": m["benchmark"]["max_drawdown_pct"],
            "exposure_pct": exposure * 100, "switches": switches * 100, "trades": m["trades"],
            "fees_pct": res.fees / cap * 100, "beat_pct": beat}


def verdict(rows: list) -> dict:
    """「能用」的两条标准（事先定好）：每只股票先在各种子上取平均，再看所有股票的平均。"""
    per: dict[str, list] = {}
    for r in rows:
        per.setdefault(r["sym"], []).append(r)
    avg = []
    for sym, rs in per.items():
        beats = [r["beat_pct"] for r in rs if r["beat_pct"] is not None]
        avg.append({"sym": sym, "name": rs[0]["name"], "group": rs[0]["group"],
                    **{k: float(np.mean([r[k] for r in rs])) for k in
                       ("sharpe", "bh_sharpe", "return_pct", "bh_return_pct", "mdd_pct", "bh_mdd_pct",
                        "exposure_pct", "switches", "trades", "fees_pct")},
                    "beat_pct": float(np.mean(beats)) if beats else None})
    sharpe = float(np.mean([a["sharpe"] for a in avg]))
    bh = float(np.mean([a["bh_sharpe"] for a in avg]))
    beats = [a["beat_pct"] for a in avg if a["beat_pct"] is not None]
    beat = float(np.mean(beats)) if beats else 0.0
    return {"stocks": len(avg), "sharpe": sharpe, "bh_sharpe": bh, "beat_random_pct": beat,
            "pass_sharpe": sharpe >= bh, "pass_random": beat >= 60.0, "usable": sharpe >= bh and beat >= 60.0,
            "per_stock": avg}


def check(cfg: Config, sample_: dict, seeds=(1, 2, 3, 4, 5, 7), workers: int = 1, cache: str | None = None,
          data: dict | None = None, log=None, fund: dict | None = None) -> dict:
    """用全部训练期（到 SPLIT）练好，再在美股、日本股票和 A 股自己的测试期上检验。

    用到财报特征时，没有财报的（基金、数据源里查不到的）不参加检验，名单记在 excluded 里。"""
    pool = sample_["pool"]
    excluded = []
    groups = {"US": list(sample_["us"]), "JP": list(sample_["jp"]), "CN": list(pool)}
    if uses_fundamentals(cfg.fset):
        for g, syms in groups.items():
            excluded += [s for s in syms if not (fund or {}).get(s)]
            groups[g] = [s for s in syms if (fund or {}).get(s)]
    if cfg.solo:
        policies = {s: None for s in seeds}
    else:
        policies = dict(_run([(cfg, s, pool) for s in seeds], _final_policy_job, workers, cache, data, log, "练猴子 ",
                             fund))
    if workers <= 1:
        _init_worker(cache, data, fund)
    jobs = [(cfg, sym, group, s, policies[s]) for group, syms in groups.items() for sym in syms for s in seeds]
    rows = _run(jobs, _check_job, workers, cache, data, log, "检验 ", fund)
    out = {"config": cfg.name, "seeds": list(seeds), "excluded": excluded}
    for key, groups in (("us_jp", ("US", "JP")), ("us", ("US",)), ("jp", ("JP",)), ("cn", ("CN",))):
        out[key] = verdict([r for r in rows if r["group"] in groups])
    out["rows"] = rows
    return out


# ---------------------------------------------------------------- 命令行 ----

def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="A 股练、美股和日本股票验")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("sample", help="按规则抽样并取行情")
    p.add_argument("--cache", required=True, help="行情缓存文件（pickle）")
    p.add_argument("--out", default="rl_pool_sample.json")
    p = sub.add_parser("fund", help="取抽样股票的财报（存到 <cache>.fund.json）")
    p.add_argument("--cache", required=True)
    p.add_argument("--sample", required=True)
    p = sub.add_parser("val", help="取训练池 A 股的每日估值（存到 <cache>.val.json）")
    p.add_argument("--cache", required=True)
    p.add_argument("--sample", required=True)
    for name, text in (("dev", "只在 A 股上比较各种练法（滚动验证）"), ("check", "练好后在美股、日本股票上检验")):
        p = sub.add_parser(name, help=text)
        p.add_argument("--cache", required=True)
        p.add_argument("--sample", required=True, help="sample 命令输出的 JSON")
        p.add_argument("--out", required=True)
        p.add_argument("--workers", type=int, default=8)
        if name == "check":
            p.add_argument("--config", required=True, help="比如 一起练/long/half（dev 的结果里有）")
        else:
            p.add_argument("--set", type=int, default=1, choices=(1, 2, 3, 4), help="第几批练法")
    a = ap.parse_args(argv)
    say = lambda s: print(s, flush=True)  # noqa: E731
    if a.cmd == "sample":
        res = sample(Basket(a.cache, log=say), log=say)
        with open(a.out, "w", encoding="utf-8") as fh:
            json.dump(res, fh, ensure_ascii=False, indent=1)
        data = Basket(a.cache).data
        for key in ("pool", "us", "jp"):
            say(f"{key}: " + "，".join(f"{s} {data[s][1].name}" for s in res[key]))
        say(f"结果：{a.out}")
        return
    with open(a.sample, encoding="utf-8") as fh:
        smp = json.load(fh)
    fund_path = Path(a.cache + ".fund.json")
    if a.cmd == "val":
        data = Basket(a.cache).data
        val_path = Path(a.cache + ".val.json")
        val = json.loads(val_path.read_text(encoding="utf-8")) if val_path.exists() else {}
        for sym in smp["pool"]:
            if val.get(sym):
                continue
            for k in range(4):
                try:
                    val[sym] = fetch_valuation(data[sym][1])
                    break
                except Exception as exc:  # noqa: BLE001
                    say(f"  {sym} 第 {k + 1} 次没取到：{exc}")
                    time.sleep(10 * (k + 1))
            else:
                raise SystemExit(f"{sym} 的估值取不到，稍后重跑会接着取")
            say(f"  {sym} {data[sym][1].name}：{len(val[sym])} 天")
            val_path.write_text(json.dumps(val, ensure_ascii=False), encoding="utf-8")
        say(f"估值：{val_path}")
        return
    if a.cmd == "fund":
        data = Basket(a.cache).data
        fund = json.loads(fund_path.read_text(encoding="utf-8")) if fund_path.exists() else {}
        for sym in smp["pool"] + smp["us"] + smp["jp"]:
            if fund.get(sym):                              # 上次没取到的再试一次
                continue
            for k in range(4):
                try:
                    fund[sym] = fetch_fundamentals(data[sym][1])
                    break
                except Exception as exc:  # noqa: BLE001  数据中心偶尔限流：等一会儿再试
                    say(f"  {sym} 第 {k + 1} 次没取到：{exc}")
                    time.sleep(10 * (k + 1))
            else:
                raise SystemExit(f"{sym} 的财报取不到，稍后重跑会接着取")
            say(f"  {sym} {data[sym][1].name}：{len(fund[sym])} 期")
            fund_path.write_text(json.dumps(fund, ensure_ascii=False), encoding="utf-8")
            time.sleep(0.5)
        say(f"财报：{fund_path}")
        return
    fund = json.loads(fund_path.read_text(encoding="utf-8")) if fund_path.exists() else None
    if a.cmd == "dev":
        res = dev(smp["pool"], configs={1: DEV_CONFIGS, 2: DEV_CONFIGS_2, 3: DEV_CONFIGS_3, 4: DEV_CONFIGS_4}[a.set],
                  workers=a.workers,
                  cache=a.cache, log=say, fund=fund)
        for r in res["table"]:
            say(f"  {r['config']:18s} 夏普 {r['sharpe']:+.3f}（买入持有 {r['bh_sharpe']:+.3f}） 持仓 {r['exposure_pct']:5.1f}% "
                f"换手 {r['switches']:5.1f} 跑赢随机 {r['beat_random_pct'] or 0:5.1f}% 回撤 {r['mdd_pct']:.1f}%")
        say(f"入选：{res['best']}")
        res.pop("rows")
    else:
        cfg = next((c for c in ALL_CONFIGS if c.name == a.config), None)
        if cfg is None:
            raise SystemExit(f"没有这种练法：{a.config}")
        res = check(cfg, smp, workers=a.workers, cache=a.cache, log=say, fund=fund)
        if res["excluded"]:
            say(f"  没有财报、不参加检验：{'，'.join(res['excluded'])}")
        for key, text in (("us_jp", "美股+日本"), ("us", "美股"), ("jp", "日本"), ("cn", "A 股测试期")):
            v = res[key]
            say(f"  {text}：{v['stocks']} 只，夏普 {v['sharpe']:+.3f}（买入持有 {v['bh_sharpe']:+.3f}），"
                f"跑赢随机猴子 {v['beat_random_pct']:.1f}% → {'能用' if v['usable'] else '不能用'}")
    with open(a.out, "w", encoding="utf-8") as fh:
        json.dump(res, fh, ensure_ascii=False, indent=1, default=str)
    say(f"完整结果：{a.out}")


if __name__ == "__main__":
    main()
