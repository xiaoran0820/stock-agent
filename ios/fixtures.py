"""iPhone 版（Swift）的对照素材：录下数据源的原始返回，用 Python 版算出期望结果，Swift 测试读同一份。

    .venv/bin/python ios/fixtures.py record   联网重录数据源的原始返回，录完接着算期望结果
    .venv/bin/python ios/fixtures.py record-tools  联网重录助手工具要用的原始返回（recorded/stage4.json）
    .venv/bin/python ios/fixtures.py expect   不联网：用录好的返回和现在的 Python 代码算出期望结果
    .venv/bin/python ios/fixtures.py check    不联网：存着的期望结果和现在的 Python 代码还对得上吗

判定办法（docs/ios-swift-plan.md「和电脑版对得上」）：同一份原始数据，Swift 和 Python 的输出逐项一致，
浮点数相差不超过 1e-9。改了 iPhone 版会用到的后端代码，要跑 expect 重新生成期望结果，并在 Swift 版里
做同样的改动；tests/test_ios_fixtures.py 会跑 check，期望结果没跟上时报错。

素材放在 ios/KanpanCore/Tests/KanpanCoreTests/Fixtures/：
- recorded/*.json  数据源的原始返回（按请求地址和参数索引，去掉 req_trace 这类每次都变的参数）；
                   recorded/screen.json 是合成的（选股要整池的排行榜，见「选股和策略信号」一节），expect 时生成
- expected/*.json  Python 版算出的结果：接口的返回（冻结在录制时刻）、数值计算的基础函数、复权、指标、市场规则
"""

from __future__ import annotations

import base64
import contextlib
import itertools
import json
import math
import random
import sys
import tempfile
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import requests  # noqa: E402
from requests.structures import CaseInsensitiveDict  # noqa: E402
from requests.utils import get_encoding_from_headers  # noqa: E402

FIXTURES = ROOT / "ios" / "KanpanCore" / "Tests" / "KanpanCoreTests" / "Fixtures"
VOLATILE_PARAMS = {"req_trace", "last_time", "sign", "_"}
TOLERANCE = 1e-9


# --------------------------------------------------------------- 录制和回放 ----

def request_key(url: str, params: dict | None) -> str:
    """请求的索引：地址 + 按名字排好的参数（解码后的值），去掉每次都变的参数。Swift 那边算法相同。"""
    parts = urlsplit(url)
    pairs = parse_qsl(parts.query, keep_blank_values=True) + [(k, str(v)) for k, v in (params or {}).items()]
    pairs = sorted((k, v) for k, v in pairs if k not in VOLATILE_PARAMS)
    base = f"{parts.scheme}://{parts.netloc}{parts.path}"
    return base + ("?" + "&".join(f"{k}={v}" for k, v in pairs) if pairs else "")


class Recorder:
    """顶替 requests 的会话：真的去取，同时把返回记下来（同一个请求只记第一次）。"""

    def __init__(self, real_get) -> None:
        self.real_get = real_get
        self.responses: dict[str, dict] = {}

    def __call__(self, url, params=None, headers=None, timeout=None, allow_redirects=True, **kwargs):
        resp = self.real_get(url, params=params, headers=headers, timeout=timeout,
                             allow_redirects=allow_redirects, **kwargs)
        key = request_key(url, params)
        if key not in self.responses:
            item = {"key": key, "status": resp.status_code, "content_type": resp.headers.get("Content-Type", "")}
            if resp.headers.get("Location"):
                item["location"] = resp.headers["Location"]
            try:
                item["text"] = resp.content.decode("utf-8")
            except UnicodeDecodeError:
                item["base64"] = base64.b64encode(resp.content).decode()
            self.responses[key] = item
        return resp


class Replayer:
    """顶替 requests 的会话：从录好的返回里找；没录到的当作连不上。"""

    def __init__(self, responses: dict[str, dict]) -> None:
        self.responses = responses
        self.missing: list[str] = []

    def __call__(self, url, params=None, headers=None, timeout=None, allow_redirects=True, **kwargs):
        key = request_key(url, params)
        item = self.responses.get(key)
        if item is None:
            self.missing.append(key)
            raise requests.ConnectionError(f"没有录到：{key}")
        resp = requests.Response()
        resp.status_code = item["status"]
        resp._content = item["text"].encode("utf-8") if "text" in item else base64.b64decode(item["base64"])
        resp.headers = CaseInsensitiveDict({"Content-Type": item["content_type"]})
        if item.get("location"):
            resp.headers["Location"] = item["location"]
        resp.url = url
        resp.encoding = get_encoding_from_headers(resp.headers)
        return resp


class FrozenClock:
    """把「现在」冻结在录制的时刻：行情的交易状态、K 线取多长都跟着它算。"""

    def __init__(self, moment: datetime) -> None:
        class Frozen(datetime):
            @classmethod
            def now(cls, tz=None):
                return moment.astimezone(tz) if tz else moment.astimezone().replace(tzinfo=None)

        self.cls = Frozen

    @contextlib.contextmanager
    def active(self):
        from stockagent import markets, screen, tools
        from stockagent.backtest import runner, signals
        from stockagent.data import service
        from stockagent.server import app as app_module
        modules = (markets, service, app_module, runner, tools, screen, signals)
        saved = [m.datetime for m in modules]
        for m in modules:
            m.datetime = self.cls
        try:
            yield
        finally:
            for m, old in zip(modules, saved):
                m.datetime = old


@contextlib.contextmanager
def network(session_get):
    """把数据源的网络请求换成 session_get；回放时去掉限速和重试的等待。"""
    from stockagent.data import http
    saved = http._session.get
    http._session.get = session_get
    try:
        yield
    finally:
        http._session.get = saved


@contextlib.contextmanager
def no_waiting():
    from stockagent.data import http
    saved_throttle, saved_sleep = http._throttle, http.time.sleep
    http._throttle = lambda host: None
    http.time.sleep = lambda s: None
    try:
        yield
    finally:
        http._throttle, http.time.sleep = saved_throttle, saved_sleep


def fresh_state() -> None:
    """每个场景开始前清掉缓存，让它自己发出需要的请求（Swift 那边每个场景也是全新的）。"""
    from stockagent.data import service, tencent
    service._cache.clear()
    service._refreshing.clear()
    tencent._us_full_code.clear()


# ------------------------------------------------------------------ 场景 ----

# 每个场景在一个全新的服务上按顺序发这些请求（自选股这类会改数据的，后面的请求看得到前面的改动）。
# 覆盖页面用到的阶段 1 接口：概览、行情、搜索、K 线（日周月，160 / 520 根）、指标、分时、个股新闻、快讯、公告、自选股。
STAGE1_SCENARIOS: dict[str, list[tuple]] = {
    "overview": [("GET", "/api/overview")],
    "quotes": [("GET", "/api/quotes?symbols=600519.SH,00700.HK,AAPL,000300.SH,510300,BRK.B,920819,ZZZZZZ"),
               ("GET", "/api/quotes?symbols=sh600519,hk00005,usNVDA.OQ")],
    "search": [("GET", "/api/search?q=%E8%8C%85%E5%8F%B0"),                 # 茅台
               ("GET", "/api/search?q=%E8%85%BE%E8%AE%AF&limit=12"),        # 腾讯
               ("GET", "/api/search?q=AAPL"),
               ("GET", "/api/search?q=pingan"),
               ("GET", "/api/search?q=%E6%B2%AA%E6%B7%B1300"),              # 沪深300
               ("GET", "/api/search?q=apple"),
               ("GET", "/api/search?q=510300")],
    "history_600519": [("GET", "/api/history?symbol=600519&period=day&count=160"),
                       ("GET", "/api/history?symbol=600519&period=day&count=520"),
                       ("GET", "/api/history?symbol=600519&period=week&count=520"),
                       ("GET", "/api/history?symbol=600519&period=month&count=520")],
    "history_others": [("GET", "/api/history?symbol=00700.HK&period=day&count=520"),
                       ("GET", "/api/history?symbol=AAPL&period=week&count=160"),
                       ("GET", "/api/history?symbol=000300.SH&period=day&count=160"),
                       ("GET", "/api/history?symbol=510300&period=day&count=160")],
    "indicators": [("GET", "/api/indicators?symbol=600519"), ("GET", "/api/indicators?symbol=00700.HK"),
                   ("GET", "/api/indicators?symbol=AAPL"), ("GET", "/api/indicators?symbol=000300.SH")],
    "minute": [("GET", "/api/minute?symbol=600519"), ("GET", "/api/minute?symbol=00700"),
               ("GET", "/api/minute?symbol=AAPL")],
    "news_stock": [("GET", "/api/news/stock?symbol=600519&limit=25"),
                   ("GET", "/api/news/stock?symbol=00700.HK&limit=25"),
                   ("GET", "/api/news/stock?symbol=AAPL&limit=25")],
    "news_market": [("GET", "/api/news/market?limit=60"),
                    ("GET", "/api/news/market?limit=60&keyword=%E7%BE%8E%E5%85%83"),     # 美元
                    ("GET", "/api/news/market?limit=60&important=true"),
                    ("GET", "/api/news/market?limit=5&keyword=A%E8%82%A1%EF%BC%8C%E6%B8%AF%E8%82%A1")],  # A股，港股
    "announcements": [("GET", "/api/announcements?symbol=600519"),
                      ("GET", "/api/announcements?symbol=00700.HK"),
                      ("GET", "/api/announcements?symbol=000300.SH")],
    "watchlist": [("GET", "/api/watchlist"),
                  ("POST", "/api/watchlist", {"symbol": "600036"}),
                  ("POST", "/api/watchlist", {"symbol": "600036.SH"}),
                  ("DELETE", "/api/watchlist/600519.SH"),
                  ("DELETE", "/api/watchlist/sh600036")],
    "errors": [("GET", "/api/history?symbol=600519&period=hour"),
               ("GET", "/api/history?symbol=600519&count=5"),
               ("GET", "/api/search"),
               ("GET", "/api/search?q=x&limit=99"),
               ("GET", "/api/quotes?symbols="),
               ("GET", "/api/history?symbol=%24%24%24"),
               ("GET", "/api/news/market?important=maybe"),
               ("GET", "/api/indicators")],
}


def normalize_provenance(prov: dict) -> dict:
    """回测结果的 provenance（server/quant/records.py）里随机器和日子变的：是哪个程序算的（两边本来就不是同一个程序）、
    这本账从哪天起记。换成固定的占位，别的（行情摘要、试过几组、折算夏普、几句话）逐项对照。Swift 测试做同样的替换。"""
    prov = dict(prov)
    since = (prov.get("tries") or {}).get("since")
    if "program" in prov:
        prov["program"] = "<program>"
    if since:
        prov["tries"] = dict(prov["tries"], since="<since>")
    prov["lines"] = ["程序：<program>" if str(x).startswith("程序：") else x for x in prov.get("lines") or []]
    prov["notes"] = [str(x).replace(since, "<since>") if since else x for x in prov.get("notes") or []]
    return prov


def normalize_ids(value):
    """结果记录的编号是随机的、创建时间是当时的：对照时换成固定的占位。Swift 测试做同样的替换。"""
    if isinstance(value, dict):
        return {k: ("<id>" if k == "id" and isinstance(v, str) else 0 if k == "created_at"
                    else normalize_provenance(normalize_ids(v)) if k == "provenance" and isinstance(v, dict)
                    else normalize_ids(v))
                for k, v in value.items()}
    if isinstance(value, list):
        return [normalize_ids(v) for v in value]
    return value


CUSTOM_RULE = {"buy_when": "cross_above(ma(close, 5), ma(close, 20)) and volume > 0.5 * ma(volume, 20)",
               "sell_when": "close < ma(close, 20) or rsi(14) > 80"}

# 用阶段 1 录好的茅台日线（整段历史都录了）走一遍回测接口；会存结果记录，{last_id} 换成上一步返回的编号
STAGE2_SCENARIOS: dict[str, list[tuple]] = {
    "strategies": [("GET", "/api/strategies")],
    "backtest": [
        ("POST", "/api/backtest", {"symbol": "600519", "strategy": "ma_cross"}),
        ("GET", "/api/artifacts/{last_id}"),
        ("POST", "/api/backtest", {"symbol": "600519", "strategy": "macd", "params": {"above_zero": True},
                                   "start": "2020-01-01", "stop_loss_pct": 8, "trailing_stop_pct": 12}),
        ("POST", "/api/backtest", {"symbol": "600519", "strategy": "grid", "start": "2023-01-01",
                                   "initial_capital": 500000, "execution": "close"}),
        ("POST", "/api/backtest", {"symbol": "600519", "strategy": "custom", "params": CUSTOM_RULE,
                                   "start": "2018-01-01", "end": "2024-06-30"}),
        ("POST", "/api/backtest", {"symbol": "600519", "strategy": "rsi",
                                   "params": {"period": 6, "buy_below": 25, "sell_above": 75},
                                   "take_profit_pct": 15, "commission_rate_pct": 0.01, "slippage_pct": 0.1,
                                   "label": "RSI 反弹"}),
        ("POST", "/api/backtest", {"symbol": "600519", "strategy": "buy_hold", "start": "2010-01-01",
                                   "initial_capital": 10000}),
        ("GET", "/api/artifacts"),
        ("GET", "/api/artifacts?kind=backtest&limit=2"),
        ("GET", "/api/artifacts/nope"),
    ],
    "compare": [
        ("POST", "/api/backtest/compare", {"symbols": ["600519"], "variants": [
            {"strategy": "buy_hold"}, {"strategy": "ma_cross", "params": {"fast": 10, "slow": 60}},
            {"strategy": "bollinger", "label": "布林回归", "stop_loss_pct": 6}, {"strategy": "bogus"}],
            "start": "2021-01-01"}),
        ("POST", "/api/backtest/compare", {"symbols": ["600519"], "variants": [{"strategy": "ma_trend"},
                                                                               {"strategy": "donchian"}]}),
    ],
    "optimize": [
        ("POST", "/api/backtest/optimize", {"symbol": "600519", "strategy": "ma_cross",
                                            "grid": {"fast": [3, 5, 10, 30], "slow": [20, 30, 60]},
                                            "start": "2019-01-01"}),
        ("POST", "/api/backtest/optimize", {"symbol": "600519", "strategy": "rsi", "objective": "calmar",
                                            "grid": {"buy_below": [20, 30], "sell_above": [70, 80]},
                                            "fixed_params": {"period": 6}, "train_ratio": 0.6, "top_n": 3}),
    ],
    "backtest_errors": [
        ("POST", "/api/backtest", {"symbol": "600519", "strategy": "nope"}),
        ("POST", "/api/backtest", {"symbol": "600519", "strategy": "ma_cross", "params": {"fast": 50, "slow": 20}}),
        ("POST", "/api/backtest", {"symbol": "600519", "initial_capital": 10}),
        ("POST", "/api/backtest", {"symbol": "600519", "execution": "now"}),
        ("POST", "/api/backtest", {"symbol": "600519", "stop_loss_pct": 500}),
        ("POST", "/api/backtest", {"symbol": "600519", "start": "2030-01-01", "end": "2029-01-01"}),
        ("POST", "/api/backtest", {"symbol": "600519", "start": "not-a-date"}),
        ("POST", "/api/backtest", {"strategy": "ma_cross"}),
        ("POST", "/api/backtest", {"symbol": "600519", "slippage_pct": "abc"}),
        ("POST", "/api/backtest", {"symbol": "600519", "strategy": "custom", "params": {"buy_when": "close > 1"}}),
        ("POST", "/api/backtest/compare", {"symbols": [], "variants": [{"strategy": "buy_hold"}]}),
        ("POST", "/api/backtest/optimize", {"symbol": "600519", "strategy": "ma_cross", "grid": {}}),
        ("POST", "/api/backtest/optimize", {"symbol": "600519", "strategy": "ma_cross", "objective": "x",
                                            "grid": {"fast": [5]}}),
    ],
}


def offline_frame():
    """和 tests/conftest.py 的 random_frame 一样造一段 420 根的行情（不联网）。"""
    from tests.conftest import make_frame
    rng = np.random.default_rng(7)
    n = 420
    close = 50 * np.exp(np.cumsum(rng.normal(0.0004, 0.02, n)))
    open_ = close * (1 + rng.normal(0, 0.004, n))
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.006, n)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.006, n)))
    df = make_frame(close, open_, high, low)
    df["volume"] = rng.uniform(5e5, 5e6, n)
    # 造几天涨跌停，让涨跌停顺延也有用例
    for i, flag in ((150, "up_open"), (151, "up_close"), (230, "dn_open"), (231, "dn_close"), (300, "dn_close")):
        df.loc[i, flag] = True
    df.loc[300, "high"] = df.loc[300, "low"]          # 一字跌停
    df.loc[300, "raw_high"] = df.loc[300, "raw_low"]  # 未复权的也一样（Swift 的 OfflineData 按复权价 ÷ 因子补未复权价，行情摘要要用）
    return df


OFFLINE_EVENTS = [{"date": "2024-06-03", "ratio": 0.98, "text": "10派5元"}]


@contextlib.contextmanager
def offline_runner(df, events=None):
    from stockagent.backtest import runner
    from stockagent.data.service import History
    from stockagent.markets import parse_symbol
    sym = parse_symbol("600000")
    hist = History(sym, df, "total_return", "", OFFLINE_EVENTS if events is None else events)
    saved = (runner.ds.resolve, runner.ds.get_history, runner.ds.get_quote)
    runner.ds.resolve = lambda s: sym
    runner.ds.get_history = lambda *a, **k: hist
    runner.ds.get_quote = lambda s: {"name": "测试股份", "lot_size": 100}
    try:
        yield
    finally:
        runner.ds.resolve, runner.ds.get_history, runner.ds.get_quote = saved


def frame_json(df, derived: bool = False) -> dict:
    """一段行情写成 JSON（Swift 测试里的 OfflineData 读它）。

    derived：最高、最低价就是开盘收盘的较大、较小者，复权因子全是 1，没有涨跌停（make_frame 的默认值），
    这几列不写，Swift 那边照样补出来，省地方。"""
    if derived:
        assert (df["high"] == np.maximum(df["open"], df["close"])).all() and (df["factor"] == 1).all()
        assert (df["low"] == np.minimum(df["open"], df["close"])).all()
        assert not df[["up_open", "dn_open", "up_close", "dn_close"]].to_numpy().any()
        return {"dates": [d.strftime("%Y-%m-%d") for d in df["date"]],
                **{k: clean(df[k].tolist()) for k in ("open", "close", "volume")}}
    return {"dates": [d.strftime("%Y-%m-%d") for d in df["date"]],
            **{k: clean(df[k].tolist()) for k in ("open", "high", "low", "close", "volume", "factor")},
            **{k: [bool(x) for x in df[k]] for k in ("up_open", "dn_open", "up_close", "dn_close")}}


def backtest_cases() -> dict:
    """不联网的回测素材：合成行情上跑每种策略和各种设置、参数校验、表达式、对比、寻优。"""
    from stockagent.backtest import expr, runner
    from stockagent.backtest.strategies import STRATEGIES, StrategyError, describe, normalize_params, warmup_bars
    df = offline_frame()
    d30, d100, d150, d300 = (df["date"].iloc[i].date().isoformat() for i in (30, 100, 150, 300))
    frame = frame_json(df)
    big, nines = "1" + "0" * 309, "9" * 310             # 都超过浮点数能表示的范围（约 1.8e308）
    specs = [
        {"strategy": "buy_hold", "start": d100},
        {"strategy": "buy_hold", "start": d100, "initial_capital": 1000},
        {"strategy": "buy_hold"},
        {"strategy": "ma_cross", "params": {"fast": 5, "slow": 20}, "start": d100},
        {"strategy": "ma_cross", "params": {"fast": 10, "slow": 30, "ma_type": "ema"}, "start": d100, "execution": "close"},
        {"strategy": "ma_trend", "start": d100, "stop_loss_pct": 5},
        {"strategy": "macd", "params": {"above_zero": True}, "start": d100, "trailing_stop_pct": 8},
        {"strategy": "rsi", "params": {"period": 6, "buy_below": 25, "sell_above": 75}, "start": d100, "take_profit_pct": 10},
        {"strategy": "kdj", "params": {"buy_below": 30}, "start": d100},
        {"strategy": "kdj", "start": d100, "stop_loss_pct": 3, "take_profit_pct": 6, "trailing_stop_pct": 4},
        {"strategy": "bollinger", "start": d100},
        {"strategy": "bollinger", "params": {"mode": "breakout", "k": 1.5, "period": 30}, "start": d100},
        {"strategy": "bollinger", "params": {"exit_at": "upper"}, "start": d100, "execution": "close"},
        {"strategy": "donchian", "start": d100, "slippage_pct": 0.2},
        {"strategy": "momentum", "params": {"lookback": 20, "threshold_pct": 2}, "start": d100},
        {"strategy": "grid", "params": {"step_pct": 3, "levels": 5}, "start": d100, "initial_capital": 300000},
        {"strategy": "custom", "params": CUSTOM_RULE, "start": d100, "commission_rate_pct": 0.01},
        {"strategy": "custom", "params": {"buy_when": "0.95 * hhv(high, 60) < close <= hhv(high, 60)",
                                          "sell_when": "not (close > boll_lower(20, 2)) & (macd_hist() < 0)"},
         "start": d100, "label": "突破"},
        {"strategy": "ma_cross", "start": d100, "end": "2024-12-31"},
        {"strategy": "nope"}, {"strategy": "ma_cross", "params": {"fast": 50, "slow": 20}},
        {"strategy": "ma_cross", "initial_capital": 10}, {"strategy": "ma_cross", "execution": "now"},
        {"strategy": "ma_cross", "stop_loss_pct": 500}, {"strategy": "ma_cross", "start": "2030-01-01", "end": "2029-01-01"},
        {"strategy": "ma_cross", "start": "not-a-date"}, {"strategy": "ma_cross", "slippage_pct": 9},
        {"strategy": "ma_cross", "commission_rate_pct": 5},
        {"strategy": "custom", "params": {"buy_when": "close > ma(close, 0)", "sell_when": "close < 1"}},
        # A6：超大的数、inf（以前回 500）
        {"strategy": "custom", "params": {"buy_when": "close > " + nines, "sell_when": "close < 1"}, "start": d100},
        {"strategy": "ma_cross", "params": {"fast": "inf"}}, {"strategy": "ma_cross", "params": {"slow": "1e999"}},
        {"strategy": "ma_cross", "params": {"fast": 1e300}},
        # R6：自定义条件语法错，规整参数时就报
        {"strategy": "custom", "params": {"buy_when": "close >", "sell_when": "close < 1"}},
        {"strategy": "custom", "params": {"buy_when": "close > 1", "sell_when": "foo(close) < 1"}},
        # A7：A 股加仓那天穿了止损 / 移动止损 / 止盈线：之前买的当天卖，当天买的下一个交易日开盘卖
        {"strategy": "grid", "params": {"step_pct": 3, "levels": 5}, "start": d150, "stop_loss_pct": 3},
        {"strategy": "grid", "params": {"step_pct": 2, "levels": 8}, "start": d30, "trailing_stop_pct": 4},
        {"strategy": "grid", "params": {"step_pct": 3, "levels": 5}, "start": d150, "take_profit_pct": 5},
        # 自有的三个买卖策略
        {"strategy": "chandelier", "start": d100},
        {"strategy": "chandelier", "params": {"entry": 20, "atr_period": 10, "atr_mult": 2}, "start": d100,
         "execution": "close"},
        {"strategy": "vol_target", "start": d300},
        {"strategy": "vol_target", "params": {"lookback": 60, "target_vol_pct": 20, "vol_com": 20}, "start": d100},
        {"strategy": "trend_vote", "start": d300},
        {"strategy": "trend_vote", "params": {"short": 10, "mid": 30, "long": 60, "need": 3}, "start": d100},
    ]
    backtests = []
    with offline_runner(df):
        for spec in specs:
            try:
                result = runner.run_backtest(runner.BacktestSpec("600000", **spec))
                backtests.append({"spec": spec, "result": clean(result)})
            except runner.BacktestError as exc:
                backtests.append({"spec": spec, "error": str(exc)})
        start = d100
        compare = clean(runner.compare(["600000"], [{"strategy": "buy_hold"}, {"strategy": "ma_cross", "params": {"fast": 5, "slow": 20}},
                                                     {"strategy": "rsi", "label": "RSI 反弹"}, {"strategy": "bogus"},
                                                     {"strategy": "macd", "foo": 1}],
                                       {"start": start}))
        compare_no_bh = clean(runner.compare(["600000"], [{"strategy": "ma_cross"}, {"strategy": "macd"}], {"start": start}))
        optimize = clean(runner.optimize("600000", "ma_cross", {"fast": [3, 5, 10, 30], "slow": [20, 30]},
                                         common={"start": start}))
        optimize_rsi = clean(runner.optimize("600000", "rsi", {"buy_below": [20, 25, 30], "sell_above": [70, 80]},
                                             fixed_params={"period": 10}, objective="return", train_ratio=0.5, top_n=4,
                                             common={"start": start, "stop_loss_pct": 5}))
    params_cases = []
    for name, params in [("ma_cross", {"fast": "10"}), ("macd", {"above_zero": "true"}), ("macd", {"above_zero": 0}),
                         ("ma_cross", {"fast": 1}), ("ma_cross", {"fast": 5.5}), ("ma_cross", {"nope": 3, "x": 1}),
                         ("ma_cross", {"ma_type": "wma"}), ("ma_cross", {"slow": 9999}), ("no_such_strategy", {}),
                         ("custom", {"buy_when": "close > 1"}), ("rsi", {"buy_below": "abc"}), ("rsi", {"buy_below": None}),
                         ("rsi", {"buy_below": True}), ("bollinger", {"k": "1.5", "mode": "BREAKOUT"}),
                         ("grid", {"levels": 20.0, "step_pct": 0.5}), ("buy_hold", {"x": 1}), ("momentum", {"threshold_pct": -50}),
                         ("ma_cross", {"ma_type": None}), ("kdj", {"buy_below": "inf"}),
                         # A6
                         ("ma_cross", {"fast": "inf"}), ("ma_cross", {"fast": "1e999"}), ("ma_cross", {"fast": "nan"}),
                         ("ma_cross", {"fast": "-inf"}), ("ma_cross", {"fast": 1e300}), ("grid", {"step_pct": "inf"}),
                         ("custom", {"buy_when": "close > " + nines, "sell_when": "close < 1"}),
                         # R6：语法错、太长在规整参数时就报
                         ("custom", {"buy_when": "close >", "sell_when": "close < 1"}),
                         ("custom", {"buy_when": "close > 1", "sell_when": "close < 1 and " * 50 + "close < 1"}),
                         ("custom", {"buy_when": "bar > 1", "sell_when": "close < 1"}),
                         # 自有的三个买卖策略
                         ("chandelier", {"entry": 20, "atr_mult": "2.5"}), ("chandelier", {"entry": 300}),
                         ("vol_target", {"lookback": 10}), ("vol_target", {"target_vol_pct": 30.5, "vol_com": 250}),
                         ("trend_vote", {"need": 4}), ("trend_vote", {"short": 5, "mid": 10, "long": 20})]:
        try:
            out = normalize_params(name, params)
            params_cases.append({"name": name, "params": params, "output": out, "warmup": warmup_bars(name, out),
                                 "describe": describe(name, out)})
        except StrategyError as exc:
            params_cases.append({"name": name, "params": params, "error": str(exc)})
    for name in STRATEGIES:
        p = normalize_params(name, CUSTOM_RULE if name == "custom" else {})
        params_cases.append({"name": name, "params": None, "output": p, "warmup": warmup_bars(name, p),
                             "describe": describe(name, p)})
    expressions = []
    for text in ["close > ma(close, 20)", "MA(C,5) > MA(C,20) and V > 1.5*MA(V,20)",
                 "cross(ema(close,12), ema(close,26)) or rsi(6) < 20",
                 "not (close < boll_lower(20, 2)) & (macd_hist() > 0)", "low <= llv(low, 20) || kdj_j() < 0",
                 "0.95 * hhv(high, 60) < close <= hhv(high, 60)",
                 "abs(pct_change(close, 5)) > 0.03 and max(open, close) > ref(close, 1)",
                 "close > ma(close，20）", "rsi(close, 9) > 50 and atr(14) < 2 * std(close, 20)",
                 "kdj_k(9, 3, 3) > kdj_d() and macd_dif(5, 35) > macd_dea(5, 35, 5)", "close / ref(close, 1) - 1 > 0.01",
                 "min(close, 50) == close", "boll_upper(10, 1.5) - boll_mid(10) > 2 and close > lowest(low, 5) * 1.02",
                 "true", "1 < 2 and close > 0", "(close > 50) * 2 > 1", "-close < -50", "close != close + 0",
                 "close > hhv(high, 2000)",
                 "__import__('os').system('id')", "close.__class__", "close[0] > 1", "(lambda: 1)()", "open('x')",
                 "[c for c in close]", "close > 'abc'", "close ** 2 > 1", "ma(close, 0) > 1", "ma(close, 99999) > 1",
                 "ma(close, 2.5) > 1", "ref(close, -1) > close", "foo(close) > 1", "bar > 1", "ma(close) > 1",
                 "close + 1", "ma(close, n=5) > 1", "close > 1; import os", "", "1 +", "close > 1 if True else close < 1",
                 "close > 1 and " * 80 + "close > 1", "close > 1 / 0", "close in [1, 2]", "close % 2 > 1",
                 "macd_dif(26, 12) > 0", "cross(1, 2)", "rsi(close) > 1", "ma(1, 5) > 1", "boll_upper(20, close) > 1",
                 "close > None", "(close > 1, close < 2)", "{1: 2}", "close >> 1 > 0", "ma(close, True) > 1",
                 "close > 1 and (close < 2", "close > 1)", "收盘价 > 1", "close > 0x10", "close > 1_000",
                 "close > 1e1 and close < 1e5", "close > .5", "close > 1j",
                 # A6：几百位的整数、1e999（表达式最长 600 个字符，一个式子里只放一个大数）
                 "close > " + nines, "close > ma(close, 1e999)", "close > ma(close, 1e300)", "ma(close, " + "9" * 30 + ") > 1",
                 "ma(close, " + nines + ") > 1", "close > " + big + " * 0", "close > 1 / " + big, "close > " + big + " / 3",
                 "(" + big + " > 5) and close > 50", "-" + nines + " < close", "abs(-" + nines + ") > close",
                 "max(" + nines + ", 1) > close", "min(" + nines + ", close) > 50", "close > 0x" + "f" * 300,
                 "close > 1e999", "close > -1e999", "close * 1e999 > 1", "close > 12345678901234567890",
                 "ref(close, 1e20) > 1", "close + 9223372036854775807 > 1", "-9223372036854775808 < close",
                 "abs(-9223372036854775808) > close", "close > 9223372036854775807 * 2 - 9223372036854775807 * 2 + 40",
                 "cross(close, " + nines + ")", "close > 0 and " + big + " > 1", "not " + big + " or close > 50"]:
        try:
            value = expr.evaluate(text, df)
            expressions.append({"text": text, "bits": "".join("1" if x else "0" for x in value)})
        except expr.ExprError as exc:
            expressions.append({"text": text, "error": str(exc)})
    windows = [{"text": t, "max_window": expr.max_window(t)} for t in
               ["ma(close, 5) > ma(close, 120) and rsi(14) < 30", "close > 1", "ref(close, -1) > 0.5",
                "ma(close, 20.0) > 1.5", "hhv(high, 2500) > 1"]]
    return {"frame": frame, "events": OFFLINE_EVENTS, "backtests": backtests, "compare": compare,
            "compare_no_buy_hold": compare_no_bh, "optimize": optimize, "optimize_rsi": optimize_rsi,
            "params": clean(params_cases), "expressions": expressions, "windows": windows}


# ------------------------------------------------------------ 阶段 3：强化学习 ----

RL_BASE = {"symbol": "600000", "start": "2016-01-01", "end": "2030-01-01"}       # 和 tests/test_rl.py 的 train 一样
RL_EVENTS = [{"date": "2017-03-01", "ratio": 0.98, "text": "10派5元"},           # 一个在训练期、一个在测试期
             {"date": "2021-06-01", "ratio": 0.5, "text": "10送10股"}]
RL_RUNS = [
    # (行情, 只用前几根, 设置)
    ("regime", None, {"preset": "cyber", "episodes": 60, "monkeys": 3}),
    ("walk", None, {"preset": "realized", "episodes": 40, "monkeys": 3}),
    ("walk", None, {"preset": "scared", "episodes": 30, "monkeys": 2}),
    ("walk", None, {"preset": "free", "episodes": 30, "monkeys": 3, "execution": "close", "initial_capital": 200000}),
    ("regime", None, {"preset": "custom", "reward": {"sharpe": 1, "cost_mult": 1}, "episodes": 30, "monkeys": 3}),
    ("regime", None, {"preset": "custom", "reward": {"loss_mult": 1.25, "cost_mult": 4, "red_mult": 1, "risk": 2,
                                                     "miss": 0.1, "gamma": 0.95}, "episodes": 30, "monkeys": 1}),
    ("regime", None, {"preset": "champion", "train_ratio": 0.6, "seed": 123456789, "episodes": 25, "monkeys": 2,
                      "slippage_pct": 0.1, "commission_rate_pct": 0.02}),
    ("walk", None, {"start": None, "end": "2027-01-04", "episodes": 20, "monkeys": 1}),      # 不给开始日期：往前 10 年
    ("regime", 300, {"preset": "cyber"}),
    ("regime", None, {"preset": "nope"}), ("regime", None, {"preset": ""}), ("regime", None, {"preset": None}),
    ("regime", None, {"episodes": 5}), ("regime", None, {"monkeys": 16}), ("regime", None, {"train_ratio": 0.95}),
    ("regime", None, {"seed": -1}), ("regime", None, {"seed": 10 ** 9 + 1}), ("regime", None, {"episodes": 1.5}),
    ("regime", None, {"episodes": "abc"}), ("regime", None, {"episodes": True}), ("regime", None, {"train_ratio": "x"}),
    ("regime", None, {"preset": " custom ", "reward": {"nope": 1}}),
    ("regime", None, {"preset": "custom", "reward": {"loss_mult": "abc"}}),
    ("regime", None, {"preset": "custom", "reward": {"loss_mult": True}}),
    ("regime", None, {"preset": "custom", "reward": {"loss_mult": 50}}),
    ("regime", None, {"preset": "custom", "reward": {"gamma": 1.0}}),
    ("regime", None, {"preset": "custom", "reward": {"cost_mult": -1}}),
    ("regime", None, {"preset": "custom", "reward": {"miss": "nan"}}),
    ("regime", None, {"preset": "custom", "reward": {"risk": None}}),
    ("regime", None, {"preset": "custom", "reward": [1, 2]}),
    ("regime", None, {"preset": "custom", "reward": {"sharpe": 0.5}}),
]
RL_TRAINS = [
    # (方案, 自定义旋钮, 成交方式)：单只猴子练 15 轮，比 Q 表和学习曲线
    ("cyber", None, "next_open"), ("cyber", None, "close"), ("realized", None, "next_open"),
    ("champion", None, "next_open"), ("custom", {"sharpe": 1}, "next_open"),
    ("custom", {"risk": 3, "miss": 0.2, "red_mult": 3, "cost_mult": 0}, "next_open"),
]
RL_REWARDS = [{}, {"loss_mult": 1.25, "cost_mult": 4, "red_mult": 1, "risk": 2, "miss": 0.1, "gamma": 0.95},
              {"sharpe": 1}, {"sharpe": 1, "loss_mult": 3}, {"cost_mult": 0}, {"cost_mult": 1, "red_mult": 2.5},
              {"risk": 0.5}, {"risk": 20}, {"gamma": 0}, {"loss_mult": " 2 "}, {"miss": 2, "gamma": 0.99}]

STAGE3_SCENARIOS = {
    "rl": [
        ("POST", "/api/backtest/rl", {"symbol": "600000", "start": "2016-01-01", "preset": "cyber", "episodes": 20,
                                      "monkeys": 1}),
        ("GET", "/api/artifacts?kind=rl"),
        ("POST", "/api/backtest/rl", {"symbol": "600000", "preset": "nope"}),
        ("POST", "/api/backtest/rl", {"symbol": "600000", "seed": -1}),
        ("POST", "/api/backtest/rl", {"symbol": "600000", "preset": "custom", "reward": {"loss_mult": 99}}),
        ("POST", "/api/backtest/rl", {"symbol": "600000", "monkeys": True, "train_ratio": True, "preset": "nope"}),
        ("POST", "/api/backtest/rl", {"symbol": "600000", "episodes": "abc"}),
        ("POST", "/api/backtest/rl", {"symbol": "600000", "episodes": 1.5}),
        ("POST", "/api/backtest/rl", {"symbol": "600000", "reward": [1, 2]}),
        ("POST", "/api/backtest/rl", {}),
        ("POST", "/api/backtest/rl", {"symbol": "600000", "train_ratio": "abc"}),
        ("POST", "/api/backtest/rl", {"symbol": "600000", "preset": "x" * 21}),
        ("POST", "/api/backtest/rl", {"symbol": "600000", "preset": None}),
    ],
}


def rl_frames() -> dict:
    """tests/test_rl.py 的两段合成行情：涨跌各 60 天交替（学得到东西）、纯随机游走（学不到）。"""
    from tests.test_rl import regime_frame, walk_frame
    return {"regime": regime_frame(1), "walk": walk_frame(2)}


def rl_env(df, execution: str):
    """和 rl.run_prepared 一样准备训练环境（照抄那里的几行），给单独比 Q 表用。"""
    from stockagent.backtest import rl, runner
    with offline_runner(df, RL_EVENTS):
        prep = runner._prepare(rl.backtest_spec(rl.RLSpec(**RL_BASE, execution=execution)), rl.WARMUP_BARS)
    split = rl.split_index(prep, 0.7)
    horizon = 2 if execution == "next_open" else 1
    feats = rl._features(prep.hist.df)
    env, edges = rl._build_env(prep.hist.df, feats, (prep.i0, split - 1), execution,
                               rl._side_costs(prep.cfg.rules, prep.cfg.slippage))
    ok = np.isfinite(feats[:, :2]).all(axis=1)
    ta = next((t for t in range(prep.i0, split) if ok[t]), split)
    return env, edges, feats, (ta, split - 1 - horizon), (split, prep.i1 - horizon)


def rl_cases() -> dict:
    """不联网的强化学习素材：随机数发生器、分位数、训练环境、单只猴子的 Q 表、完整的训练结果和参数校验。"""
    from stockagent.backtest import rl
    from stockagent.backtest.runner import BacktestError
    frames = rl_frames()

    rngs = []
    for seed in (0, 1, 7, 7001, 99_998, 2 ** 32 - 1, 2 ** 32, 123_456_789_001, 10 ** 12 + 14, 2 ** 64 - 1):
        rng = np.random.default_rng(seed)
        raw = np.random.default_rng(seed).bit_generator.random_raw(3)
        rngs.append({"seed": str(seed), "raw": [format(int(v), "016x") for v in raw],
                     "random5": rng.random(5).tolist(), "bits7": rng.integers(0, 2, 7).tolist(),
                     "random3": rng.random(3).tolist(), "bits4": rng.integers(0, 2, 4).tolist(),
                     "scalar": float(rng.random())})

    rng = np.random.default_rng(3)
    quantiles = []
    for n in (30, 31, 50, 97, 731):
        x = rng.normal(0, 0.05, n)
        quantiles.append({"x": x.tolist(), "q": [float(v) for v in np.quantile(x, [1 / 3, 2 / 3])],
                          "p10": float(np.percentile(x, 10)), "p90": float(np.percentile(x, 90)),
                          "median": float(np.median(x))})
    edge_inputs = [[1.0] * 40, [1.0] * 30 + [2.0] * 5, list(range(29)), [None] * 5 + list(range(30)),
                   [float(i % 7) for i in range(50)]]
    edges = [{"x": x, "edges": clean(rl._edges(np.array([np.nan if v is None else v for v in x], dtype=float)))}
             for x in edge_inputs]

    env, env_edges, feats, train_span, test_span = rl_env(frames["regime"], "next_open")
    rates = rl._rates()
    sample = list(range(0, rl.RATE_TABLE, 97)) + [rl.RATE_TABLE - 1]
    environment = {"features_head": clean(feats[:40].tolist()), "features_mid": clean(feats[700:740].tolist()),
                   "edges": clean(env_edges), "market": env.market, "buy_cost": env.buy_cost,
                   "sell_cost": env.sell_cost, "exec_px_tail": clean(env.exec_px[-3:]), "ret_tail": clean(env.ret[-3:]),
                   "train_span": list(train_span), "test_span": list(test_span),
                   "rates": {"index": sample, "value": [rates[i] for i in sample]}}

    trains = []
    for preset_id, reward, execution in RL_TRAINS:
        env, _, _, train_span, test_span = rl_env(frames["regime"], execution)
        preset = rl.custom_preset(reward) if preset_id == "custom" else rl.PRESETS[preset_id]
        q, curve = rl._train(env, preset, train_span, 15, 7001, {5, 10, 15}, test_span)
        trains.append({"preset": preset_id, "reward": reward, "execution": execution, "train_span": list(train_span),
                       "test_span": list(test_span), "q": q, "curve": [list(c) for c in curve]})

    random_targets = []
    for seed, exposure, switches in ((3, 0.999, 0.002), (4, 0.5, 0.05), (5, 0.0, 0.0), (6, 0.3, 0.9)):
        t = rl._random_targets(np.random.default_rng(seed), 40, 5, 34, exposure, switches)
        random_targets.append({"seed": seed, "exposure": exposure, "switches": switches, "target": t.tolist()})

    rewards = []
    for reward in RL_REWARDS:
        p = rl.custom_preset(reward)
        rewards.append({"reward": reward, "summary": p.summary, "values": rl.knob_values(p)})

    runs = []
    for frame_name, bars, over in RL_RUNS:
        spec = {**RL_BASE, **over}
        df = frames[frame_name] if bars is None else frames[frame_name].iloc[:bars].reset_index(drop=True)
        case = {"frame": frame_name, "bars": bars, "spec": {k: v for k, v in spec.items()}}
        with offline_runner(df, RL_EVENTS):
            try:
                case["result"] = clean(rl.run(rl.RLSpec(**spec)))
            except BacktestError as exc:
                case["error"] = str(exc)
        runs.append(case)
    first = next(r["result"] for r in runs if "result" in r)
    return {"frames": {k: frame_json(v, derived=True) for k, v in frames.items()}, "events": RL_EVENTS, "rng": rngs,
            "quantiles": quantiles, "edges": edges, "environment": environment, "trains": trains,
            "random_targets": random_targets, "rewards": rewards, "runs": runs, "summary": clean(rl.summarize(first))}


# --------------------------------------------------------- 阶段 4：AI 助手 ----

AI_KEY = "sk-test-not-a-real-key-1234"           # tests/fake_llm.py 的测试专用密钥，不是任何真实服务的密钥


def ai_cases() -> dict:
    """AI 助手里不联网的部分：接口地址的整理、哪些主机算本机、填写内容的校验和密钥的沿用、报错说明、
    流式增量的合并、历史的裁剪和整理、工具调用的说明、每轮附带的环境信息。"""
    from dataclasses import asdict

    from stockagent.aiprofile import ApiProfile, ProfileError, build_profile, is_local_host, normalize_base_url
    from stockagent.brain import direct, wire
    from stockagent.brain.prompts import context_note
    from stockagent.markets import CN_TZ
    from stockagent.tools import ToolResult, describe_call

    urls = ["api.deepseek.com", "https://API.DeepSeek.com/", "https://api.deepseek.com/v1/chat/completions/",
            "https://api.deepseek.com/anthropic/v1/messages", "https://gateway.example/claude/v1",
            "http://localhost:11434/v1", "http://192.168.1.5:8080", "http://[::1]:8000/v1", "http://nas/v1", "",
            "   ", "http://api.example.com/v1", "ftp://api.example.com", "https://user:secret@api.example.com",
            "https://:pw@api.example.com", "https://user@api.example.com", "https://api.example.com/v1?key=abc",
            "https://api.example.com/v1#frag", "https://api.example.com/v1?", "https://api.example.com/v 1",
            "https://", "https://[bad", "https://bad]", "https://api.example.com:99999", "https://api.example.com:0",
            "https://api.example.com:443/v1", "https://api.example.com:/v1", "https://api.example.com:abc",
            "HTTPS://Api.Example.COM/V1/Chat/Completions", "https://api.example.com/MESSAGES", "https://x.example/v1/",
            "http://10.1.2.3/v1", "http://172.16.0.1", "http://172.32.0.1", "http://169.254.1.1", "http://100.64.0.1",
            "http://127.0.0.1:8791/v1", "http://[fe80::1]:80", "http://[::ffff:192.168.1.1]/x", "http://[2001:db8::1]",
            "http://[2606:4700::1111]", "https://[v1.fe80::1]", "https://[127.0.0.1]", "http://box.lan:8080",
            "http://my.local/", "http://ollama.internal/v1", "http://router.home.arpa", "http://sub.localhost:9000",
            "http://localhost.evil.example", "http://8.8.8.8", "http://0.0.0.0:8000", "http://255.255.255.255",
            "http://010.1.1.1", "http://1.2.3", "https://api.example.com/v1/chat/completions/extra",
            "https://api.example.com//v1//", "https://例子.测试/v1", "https://api.example.com/v1/%20", "x" * 301,
            "https://api.example.com/\x01", "http://LOCALHOST:1/V1", "http://[::1]", "http://192.0.0.9",
            "http://192.0.0.8", "http://[fc00::1]", "http://[2001:20::1]", "http://198.18.0.1"]
    normalize = []
    for raw in urls:
        for fmt in ("openai", "anthropic"):
            try:
                normalize.append({"raw": raw, "format": fmt, "url": normalize_base_url(raw, fmt)})
            except ProfileError as exc:
                normalize.append({"raw": raw, "format": fmt, "error": str(exc)})
    hosts = ["localhost", "127.0.0.1", "::1", "[::1]", "10.0.0.8", "192.168.1.5", "nas", "ollama.local", "box.lan",
             "api.deepseek.com", "8.8.8.8", "localhost.evil.example", "", "LOCALHOST.", "x.localhost", "a.internal",
             "a.home.arpa", "172.20.1.1", "172.15.1.1", "169.254.0.5", "100.64.0.1", "fe80::1", "fe80::1%en0",
             "2001:db8::5", "::ffff:10.0.0.1", "::ffff:8.8.8.8", "2001:4860::8888", "0.0.0.0", "192.0.0.9", "1.1.1.1.",
             "999.1.1.1", "01.2.3.4", "1.2.3.4.5", "[fe80::1]", "fc00::", "2001:1::1", "2001:2::1"]
    local = [{"host": h, "local": is_local_host(h)} for h in hosts]

    current = build_profile("deepseek", "", "deepseek-v4-pro", AI_KEY)
    build_args = [
        ("deepseek", "", " deepseek-v4-pro ", f" {AI_KEY}\n", False, "", True),
        ("anthropic", "", "claude-opus-5-5", AI_KEY, False, "", True),
        ("minimax", "", "MiniMax-M3", AI_KEY, False, "", True),
        ("nope", "https://x.example", "m", AI_KEY, False, "", True),
        (" other ", "", "m", AI_KEY, False, "", True),
        ("deepseek", "", "  ", AI_KEY, False, "", True),
        ("deepseek", "", "deepseek flash", AI_KEY, False, "", True),
        ("deepseek", "", "deepseek-flash", "", False, "", True),
        ("deepseek", "", "deepseek-flash", "sk abc", False, "", True),
        ("deepseek", "", "m" * 121, AI_KEY, False, "", True),
        ("deepseek", "", "m", "k" * 2001, False, "", True),
        ("other", "https://api.example.com/v1", "m", AI_KEY, False, "", True),
        ("other", "https://api.example.com/v1/messages", "m", AI_KEY, False, "anthropic", True),
        ("other", "https://api.example.com", "m", AI_KEY, False, "telnet", True),
        ("other", "https://api.example.com", "m", AI_KEY, False, " anthropic ", True),
        ("deepseek", "", "m", AI_KEY, False, "anthropic", True),
        ("other", "http://localhost:11434/v1", "qwen3:8b", "", False, "", True),
        ("deepseek", "https://api.deepseek.com/v1", "deepseek-flash", "", True, "", True),
        ("other", "https://api.deepseek.com/anthropic", "deepseek-flash", "", True, "anthropic", True),
        ("other", "https://relay.example/v1", "deepseek-flash", "", True, "", True),
        ("other", "https://api.deepseek.com:8443", "deepseek-flash", "", True, "", True),
        ("other", "http://api.deepseek.com:443", "deepseek-flash", "", True, "", True),
        ("other", "http://localhost:11434/v1", "qwen3:8b", "", True, "", True),
        ("deepseek", "", "", AI_KEY, False, "", False),
        ("deepseek", "", "", "", True, "", False),
        ("other", "https://relay.example/v1", "", "", True, "", False),
        ("deepseek", "", "", "", False, "", False),
        ("deepseek", "", "has space", AI_KEY, False, "", False),
        ("deepseek", "", "", AI_KEY, False, "", True),
        ("deepseek", "", "m", "short-key", False, "", True),
        ("deepseek", "", "m", "exactly12chr", False, "", True),
        ("openrouter", "https://openrouter.ai/api/v1/chat/completions", "a/b", AI_KEY, False, "", True),
    ]
    builds = []
    for provider, base, model, key, use_current, fmt, need_model in build_args:
        case = {"provider": provider, "base_url": base, "model": model, "api_key": key, "current": use_current,
                "format": fmt, "need_model": need_model}
        try:
            p = build_profile(provider, base, model, key, current if use_current else None, fmt, need_model=need_model)
            case.update(profile={k: v for k, v in asdict(p).items() if k != "saved_at"}, public=p.public(),
                        fingerprint=p.fingerprint(), official=p.is_anthropic_official, host=p.host)
        except ProfileError as exc:
            case["error"] = str(exc)
        builds.append(case)
    old = ApiProfile("openai-compatible", "openai", "https://api.example.com/v1", "m", AI_KEY)

    bodies = ["", "   ", "<html><body>Bad Gateway</body></html>", "plain   text\n with  spaces", "x" * 400,
              '{"error": {"message": "Model  not\\nfound", "type": "invalid_request_error"}}',
              '{"error": {"type": "overloaded_error"}}', '{"error": "just a string"}', '{"error": null, "message": "m"}',
              '{"msg": "from msg"}', '{"detail": "from detail"}', '{"detail": {"x": 1}}', '{"code": 7}', "[1, 2]", "42",
              '"a json string"', '{"error": {"message": ""}, "message": "fallback?"}', "{not json"]
    details = [{"body": b, "detail": wire._detail(b)} for b in bodies]
    details += [{"body": json.loads(b), "parsed": True, "detail": wire._detail(json.loads(b))}
                for b in bodies if b.startswith("{") and not b.startswith("{not")]
    statuses = []
    for status in (301, 307, 308, 400, 401, 402, 403, 404, 405, 409, 418, 422, 429, 500, 501, 502, 503, 529):
        for said in ("", "bad thing", f"key {AI_KEY} echoed", "short key abc"):
            for key in (AI_KEY, "abc"):
                e = wire.status_error(status, said, key)
                statuses.append({"status": status, "detail": said, "key": key, "message": str(e), "config": e.config})
    zhipu = ApiProfile("zhipu", "openai", "https://open.bigmodel.cn/api/paas/v4", "", AI_KEY)
    mine = ApiProfile("other", "openai", "https://relay.example/v1", "", AI_KEY)
    listing_errors = []
    for status in (400, 401, 403, 404, 405, 429, 500, 501, 307):
        for profile, name in ((zhipu, "preset"), (mine, "custom")):
            e = wire._listing_error(status, "said", profile)
            listing_errors.append({"status": status, "profile": name, "message": str(e), "config": e.config,
                                   "no_listing": isinstance(e, wire._NoListing)})
    items = ["bare", " padded ", "", "has space", "tab\tname", "x" * 120, "x" * 121, {"id": "ok"}, {"id": 7},
             {"model": "by-model"}, {"id": "", "model": "fallback"}, {"name": "x"}, None, 7, ["list"],
             {"id": "models/gemini-x"}, "models/gemini-y", "models/", {"id": "ctrl\u0001x"}]
    model_ids = [{"item": i, "strip": strip, "id": wire._model_id(i, strip)} for i in items for strip in ("", "models/")]
    shapes = [[1], {"data": [1]}, {"models": [2]}, {"output": {"models": [3]}}, {"data": "x"}, {"output": {"x": 1}},
              "text", 5, None, {"data": [], "models": [9]}]
    list_items = [{"body": b, "items": wire._list_items(b)} for b in shapes]
    tool_streams = [
        [{"index": 0, "id": "call_1", "type": "function", "function": {"name": "get_quotes", "arguments": ""}},
         {"index": 0, "function": {"arguments": '{"symbols"'}}, {"index": 0, "function": {"arguments": ': ["600519"]}'}},
         {"index": 1, "id": "call_2", "function": {"name": "b", "arguments": "{}"}}],
        [{"type": "function", "function": {"name": "a", "arguments": ""}}, {"function": {"arguments": '{"x":'}},
         {"function": {"arguments": " 1}"}}, {"type": "function", "function": {"name": "b", "arguments": "{}"}}],
        [{"id": "c1", "function": {"name": "a", "arguments": "{"}}, {"id": "c1", "function": {"arguments": "}"}},
         {"id": "c2", "function": {"name": "b"}}],
        [{"index": 0, "id": "s1", "function": {"name": "a", "arguments": {"k": "v", "n": [1, 2]}},
          "extra_content": {"google": {"thought_signature": "sig"}}},
         {"index": 0, "extra_content": {"google": {"more": 1}}, "foo": None, "bar": [1]}],
        [{"index": 40, "id": "x", "function": {"name": "too-far"}}, {"index": -1, "function": {"name": "neg"}}, "junk", None,
         {"index": 2, "id": 99, "function": {"name": 5, "arguments": 7}}],
    ]
    merged = []
    for stream in tool_streams:
        slots = []
        for item in stream:
            wire._merge_tool_call(slots, item)
        merged.append({"items": stream, "slots": slots})
    delta_streams = [
        [{"reasoning_content": "先"}, {"reasoning_content": "想想", "content": "x"}, {"reasoning_content": ""},
         {"reasoning": "r1"}, {"encrypted_content": "enc-part1-"}, {"encrypted_content": "part2"}],
        [{"reasoning_details": [{"type": "reasoning.text", "text": "先", "index": 0, "format": "fake-v1"}]},
         {"reasoning_details": [{"type": "reasoning.text", "text": "想想", "index": 0}]},
         {"reasoning_details": [{"type": "reasoning.text", "index": 0, "signature": "sig-details"}]},
         {"reasoning_details": [{"type": "reasoning.summary", "summary": "s", "index": 0}, "junk",
                                {"type": "reasoning.text", "text": "second", "index": 1}]},
         {"reasoning_details": [{"type": "reasoning.text", "text": "x", "index": None}]}],
        [{"extra_content": {"google": {"a": 1}}}, {"extra_content": {"google": {"b": 2}, "other": "o"}},
         {"extra_content": "not a dict"}, {"reasoning_details": []}],
    ]
    extras = []
    for stream in delta_streams:
        acc: dict = {}
        for delta in stream:
            wire._collect_extras(acc, delta)
        extras.append({"deltas": stream, "extras": acc})
    histories = [[{"role": "user", "content": [{"type": "text", "text": "问"}, {"type": "text", "text": "环境"}]}],
                 [{"role": "user", "content": "plain"}], [], [{"role": "user", "content": []}],
                 [{"role": "assistant", "content": [{"type": "text", "text": "a"}]},
                  {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": "y"}, "junk"]}]]
    cache_marks = [{"messages": h, "marked": wire._with_cache_mark(h)} for h in histories]

    def turn(n: int) -> list[dict]:
        return [{"role": "user", "content": f"问{n}" + "x" * 300},
                {"role": "assistant", "content": [{"type": "tool_use", "id": f"t{n}", "name": "a", "input": {}}]},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"t{n}", "content": "y" * 300}]},
                {"role": "assistant", "content": f"答{n}"}]
    history = [m for n in range(6) for m in turn(n)] + [{"role": "user", "content": "中文" * 50}]
    trims = [{"limit": limit, "kept": len(direct.trim_history(history, limit))}
             for limit in (100_000, 5000, 4000, 2500, 1600, 900, 10)]
    long = [{"role": "user", "kind": "text", "content": {"text": f"第{i}问" + "长" * 900}} for i in range(20)]
    mixed = [{"role": "user", "kind": "text", "content": {"text": "第一问"}},
             {"role": "assistant", "kind": "tool", "content": {"name": "get_quotes", "title": "查询实时行情：600519", "status": "ok"}},
             {"role": "assistant", "kind": "tool", "content": {"name": "get_quotes", "status": "ok"}},
             {"role": "assistant", "kind": "tool", "content": {"name": "x", "status": "error"}},
             {"role": "assistant", "kind": "text", "content": {"text": "第一答"}},
             {"role": "assistant", "kind": "error", "content": {"text": "某次出错"}},
             {"role": "assistant", "kind": "notice", "content": {"text": "已停止。"}},
             {"role": "user", "kind": "text", "content": {"text": ""}}]
    digests = [{"messages": m, "digest": direct.transcript_digest(m)} for m in ([], long, mixed)]
    clips = [{"text": t, "limit": n, "clipped": direct._clip_tail(t, n)}
             for t, n in (("短", 10), ("一\n二\n三\n四", 3), ("abc\n", 3), ("a\nbcdef", 4), ("中" * 50, 10),
                          ("x\n" * 20, 7), ("末尾\n", 2))]
    calls = [("get_quotes", {"symbols": ["600519", "00700", "AAPL", "NVDA", "TSLA"]}), ("get_quotes", {"symbols": "600519"}),
             ("get_quotes", {"symbols": []}), ("get_price_history", {"symbol": "贵州茅台"}), ("search_stock", {"query": "腾讯"}),
             ("get_market_news", {"keyword": "降息"}), ("run_backtest", {"symbol": "600519", "strategy": "macd"}),
             ("run_backtest", {"symbol": "600519", "strategy": "nope"}), ("optimize_strategy", {"symbol": 600519, "strategy": "rsi"}),
             ("run_rl_experiment", {"symbol": "600519"}), ("run_rl_experiment", {"symbol": "600519", "preset": "scared"}),
             ("run_rl_experiment", {"symbol": "600519", "reward": {"loss_mult": 2}}),
             ("run_rl_experiment", {"symbol": "600519", "preset": "nope"}), ("compare_backtests", {"symbols": ["a"], "variants": [{}, {}]}),
             ("get_watchlist", {}), ("unknown_tool", {"symbol": "x"}), ("get_quotes", None),
             ("get_stock_news", {"symbol": "x" * 100}), ("update_watchlist", {"add": ["茅台"]}),
             ("screen_stocks", {"universe": "hs300", "preset": "value"}), ("screen_stocks", {"universe": "a_all"}),
             ("screen_stocks", {"universe": "watchlist", "preset": "nope"}), ("screen_stocks", {"universe": "zz"}),
             ("screen_stocks", {}), ("get_strategy_signals", {"symbol": "600519"}),
             ("get_strategy_signals", {"watchlist": True, "strategy": "macd"}),
             ("get_strategy_signals", {"watchlist": True, "strategy": "nope"}), ("get_strategy_signals", {"watchlist": True}),
             ("get_strategy_signals", {"symbol": "00700", "strategy": "chandelier"})]
    described = [{"name": n, "args": a, "text": describe_call(n, a)} for n, a in calls]
    moments = ["2026-12-01T10:30:00+08:00", "2026-12-05T23:45:00+08:00", "2026-12-07T03:10:00+08:00",
               "2026-07-01T21:40:00+08:00", "2026-03-09T22:00:00+08:00"]
    notes = [{"now": m, "note": context_note(datetime.fromisoformat(m).astimezone(CN_TZ))} for m in moments]
    results = [ToolResult({"quotes": [{"symbol": "600519.SH", "price": 1485.75, "name": "贵州茅台"}]}),
               ToolResult({"error": "数据源超时"}, is_error=True)]
    shapes_out = {}
    for fmt in ("anthropic", "openai"):
        w = wire.make_wire(ApiProfile("other", fmt, "http://127.0.0.1:9", "m", AI_KEY))
        calls_ = [wire.ToolCall("c1", "get_quotes", {}), wire.ToolCall("c2", "get_technical_indicators", {})]
        shapes_out[fmt] = {"user": [w.user_message("问题", "环境", carry) for carry in ("", "记录")],
                           "results": w.tool_results(list(zip(calls_, results)))}
    return {"normalize": normalize, "local": local, "builds": builds, "old_profile_public": old.public(),
            "details": details, "statuses": statuses, "listing_errors": listing_errors, "model_ids": model_ids,
            "list_items": list_items, "tool_calls": merged, "extras": extras, "cache_marks": cache_marks,
            "trim": {"history": history, "cases": trims}, "digests": digests, "clips": clips, "described": described,
            "context_notes": notes, "wire_shapes": shapes_out}


# ------------------------------------------------------- 阶段 4：助手的工具 ----

# 要联网的工具：record-tools 时真的去取、把原始返回录进 recorded/stage4.json，之后都回放
TOOL_CALLS = [
    ("search_stock", {"query": "茅台"}), ("search_stock", {"query": "zzzzqqq", "limit": 3}),
    ("get_quotes", {"symbols": ["600519", "00700", "AAPL", "ZZZZZZ"]}), ("get_quotes", {"symbols": "600519，000300"}),
    ("get_quotes", {"symbols": []}), ("get_quotes", {"symbols": 5}),
    ("get_market_overview", {}), ("get_market_overview", {"markets": ["hk"]}),
    ("get_price_history", {"symbol": "600519"}), ("get_price_history", {"symbol": "00700", "period": "week", "count": 12}),
    ("get_price_history", {"symbol": "AAPL", "start": "2026-09-01", "end": "2026-11-20"}),
    ("get_price_history", {"symbol": "600519", "period": "hour"}), ("get_price_history", {"symbol": "600519", "start": "bad"}),
    ("get_price_history", {}), ("get_technical_indicators", {"symbol": "600519"}),
    ("get_technical_indicators", {"symbol": "$$$"}),
    ("get_stock_news", {"symbol": "600519", "limit": 5, "include_announcements": True}),
    ("get_stock_news", {"symbol": "AAPL", "limit": 3}), ("get_market_news", {"limit": 5}),
    ("get_market_news", {"keyword": "美元", "important_only": True, "limit": 3}),
    ("read_news_article", "ARTICLE"), ("read_news_article", {"url": "https://example.com/a.html"}),
    ("get_watchlist", {}), ("update_watchlist", {"add": ["600036", "$$$", "600519"], "remove": ["AAPL", "000001"]}),
    ("update_watchlist", {}), ("no_such_tool", {}), ("get_quotes", None), ("get_quotes", {"symbols": ["600519"], "x": 1}),
]
# 不联网的工具：回测、对比、寻优用阶段 2 的合成行情，强化学习用阶段 3 的
OFFLINE_TOOL_CALLS = [
    ("run_backtest", {"symbol": "600000", "strategy": "ma_cross", "params": {"fast": 5, "slow": 20}, "start": "D100",
                      "label": "均线"}),
    ("run_backtest", {"symbol": "600000", "strategy": "rsi", "start": "D100", "stop_loss_pct": 5, "params": "bad"}),
    ("run_backtest", {"symbol": "600000"}), ("run_backtest", {"symbol": "600000", "strategy": "nope"}),
    ("compare_backtests", {"symbols": ["600000"], "variants": [{"strategy": "buy_hold"}, {"strategy": "macd"}], "start": "D100"}),
    ("compare_backtests", {"symbols": ["600000"], "variants": "x"}),
    ("optimize_strategy", {"symbol": "600000", "strategy": "ma_cross", "grid": {"fast": [5, 10], "slow": [20, 30]},
                           "start": "D100", "top_n": 3}),
    ("optimize_strategy", {"symbol": "600000", "strategy": "ma_cross", "grid": {"fast": [5]}, "train_ratio": "abc"}),
    ("optimize_strategy", {"symbol": "600000", "strategy": "ma_cross", "grid": [5]}),
]
RL_TOOL_CALLS = [
    ("run_rl_experiment", {"symbol": "600000", "start": "2016-01-01", "episodes": 20, "monkeys": 1, "preset": "realized"}),
    ("run_rl_experiment", {"symbol": "600000", "start": "2016-01-01", "episodes": 20, "monkeys": 1,
                           "reward": {"loss_mult": 1.2}}),
    ("run_rl_experiment", {"symbol": "600000", "preset": "nope"}),
    ("run_rl_experiment", {"symbol": "600000", "reward": {"loss_mult": 99}}),
]


def normalize_tool(value):
    """结果记录的编号是随机的：对照时换成固定的占位。"""
    if isinstance(value, dict):
        return {k: ("<id>" if k in ("result_id", "artifact_id") and isinstance(v, str) else normalize_tool(v))
                for k, v in value.items()}
    if isinstance(value, list):
        return [normalize_tool(v) for v in value]
    return value


def run_tool_calls(calls, replace: dict, fresh: bool = False) -> list[dict]:
    """fresh：每次调用前清掉缓存（缓存按真实时间过期，录制时慢、回放时快，不清的话两次发出的请求会不一样）。"""
    from stockagent import tools
    from stockagent.store import Store
    ctx = tools.ToolContext(Store(":memory:"))
    out = []
    for name, args in calls:
        if fresh:
            fresh_state()
        if args == "ARTICLE":
            args = {"url": replace["article_url"]}
        elif isinstance(args, dict):
            args = {k: (replace.get(v, v) if isinstance(v, str) else v) for k, v in args.items()}
        r = tools.execute(name, args, ctx)
        out.append({"name": name, "args": args, "data": normalize_tool(clean(r.data)), "card": normalize_tool(clean(r.card)),
                    "is_error": r.is_error, "text_length": len(r.text())})
    return out


def record_tools() -> None:
    """联网录工具要用的原始返回。"""
    from stockagent import tools
    from stockagent.data import http
    from stockagent.store import Store
    moment = datetime.now().astimezone().replace(microsecond=0)
    recorder = Recorder(http._session.get)
    with network(recorder), FrozenClock(moment).active():
        fresh_state()
        news = tools.execute("get_stock_news", {"symbol": "600519", "limit": 5}, tools.ToolContext(Store(":memory:")))
        urls = [n["url"] for n in news.data.get("news", []) if "eastmoney.com" in str(n.get("url"))]
        article = urls[0] if urls else "https://finance.eastmoney.com/a/0.html"
        run_tool_calls(TOOL_CALLS, {"article_url": article}, fresh=True)
    write_json(recorded_path("stage4"), {"now": moment.isoformat(), "article_url": article,
                                         "responses": list(recorder.responses.values())})
    print(f"录了 {len(recorder.responses)} 个请求的返回（{moment.isoformat()}）")


def tool_cases() -> dict | None:
    path = recorded_path("stage4")
    if not path.exists():
        return None
    recording = json.loads(path.read_text(encoding="utf-8"))
    replay = Replayer({r["key"]: r for r in recording["responses"]})
    with network(replay), no_waiting(), FrozenClock(datetime.fromisoformat(recording["now"])).active():
        online = run_tool_calls(TOOL_CALLS, {"article_url": recording["article_url"]}, fresh=True)
    df = offline_frame()
    d100 = df["date"].iloc[100].date().isoformat()
    with offline_runner(df):
        offline = run_tool_calls(OFFLINE_TOOL_CALLS, {"D100": d100})
    with offline_runner(rl_frames()["regime"], RL_EVENTS):
        rl_calls = run_tool_calls(RL_TOOL_CALLS, {})
    return {"now": recording["now"], "online": online, "offline": offline, "rl": rl_calls,
            "missing_requests": sorted(set(replay.missing))}


def run_scenarios(scenarios: dict[str, list[tuple]], normalize=None) -> dict[str, list[dict]]:
    """在全新的服务上跑每个场景，返回 {场景: [{请求, 状态码, 返回}]}。返回先经过 normalize（默认 normalize_ids）。"""
    normalize = normalize or normalize_ids
    from fastapi.testclient import TestClient

    from stockagent.config import Settings
    from stockagent.server.app import create_app

    out: dict[str, list[dict]] = {}
    for name, steps in scenarios.items():
        fresh_state()
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=Path(tmp), agent_id="",
                                environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=False)
            with TestClient(create_app(settings), base_url="http://127.0.0.1:37415", client=("127.0.0.1", 50000)) as client:
                results = []
                last_id = ""
                for step in steps:
                    method, path = step[0], step[1]
                    body = step[2] if len(step) > 2 else None
                    headers = {} if method == "GET" else {"X-Requested-With": "stockagent"}
                    resp = client.request(method, path.replace("{last_id}", last_id), json=body, headers=headers)
                    data = resp.json()
                    if isinstance(data, dict) and isinstance(data.get("id"), str):
                        last_id = data["id"]
                    results.append({"method": method, "path": path, "body": body, "status": resp.status_code,
                                    "response": normalize(data)})
                out[name] = results
    return out


# ------------------------------------------------------- 选股和策略信号 ----
# 选股要整池的排行榜（A 股 5000 多只、港股 2400 多只）。真实的整池素材太大，也不该为了素材去翻一百多页，
# 所以排行榜用合成的：tests/rank_samples.json 里的真实样本，加上按固定种子生成的股票，写法和真实接口一样
# （数都是字符串，缺的数有 "-"、"--"、""、null 几种写法），还故意放了重复的、认不出代码的、不是对象的行。
# 批量行情从阶段 1 录到的真实行情里拼；合成的股票照排行榜的价格造一行（52 周高低点按代码定）。
# K 线只有阶段 1 录到的那几只，其余的走"没取到日 K"。合成的返回不联网生成，存在 recorded/screen.json
# （expect 时重新生成，check 时核对）；每组（收盘后、盘中、开盘前、两组故障）记下自己用到的那些，再加上这一组的故障。

SCREEN_SEED = 20261203
RANK_URLS = {"CN": "https://proxy.finance.qq.com/cgi/cgi-bin/rank/hs/getBoardRankList",
             "HK": "https://proxy.finance.qq.com/cgi/cgi-bin/rank/hk/getList"}
RANK_PAGE = {"CN": 200, "HK": 20}
QUOTE_URL = "https://qt.gtimg.cn/q="
JSON_TYPE = "application/json; charset=utf-8"
GBK_TYPE = "text/html; charset=GBK"
INDEX_SIZES = {"sh000300": 300, "sh000905": 500, "sh000852": 1000, "sh000016": 50, "sz399006": 100, "sh000688": 50}
INDEX_QUOTES = {"sh000905": ("中证500", 7012.35), "sh000852": ("中证1000", 7480.12), "sh000016": ("上证50", 3001.88)}
BENCH_CODES = {"sh000300", "hkHSI", "usINX"}          # 自选股的三个基准
BASIC_FIELDS = ("code", "hsl", "name", "state", "stock_type", "volume", "zd", "zdf", "zsz", "zxj")   # 按指数取时只有这些


def _blank(rng: random.Random) -> object:
    return rng.choice(["-", "--", "", None])


def _num(rng: random.Random, value: float, digits: int, missing: float = 0.015) -> object:
    return _blank(rng) if rng.random() < missing else f"{value:.{digits}f}"


def _quote_body(line: str) -> tuple[str, list[str]]:
    var, body = line.split("=", 1)
    return var, body.strip().rstrip(";").strip('"').split("~")


def _quote_line(var: str, fields: list[str]) -> str:
    return f'{var}="{"~".join(fields)}";'


def quote_library(responses: list[dict]) -> dict[str, str]:
    """阶段 1 录到的批量行情，按变量名（sh600519）取一行；同一只录了几次的取第一次。"""
    out: dict[str, str] = {}
    for item in responses:
        if not item["key"].startswith(QUOTE_URL):
            continue
        text = base64.b64decode(item["base64"]).decode("gbk") if "base64" in item else item["text"]
        for line in text.split("\n"):
            if line.startswith("v_") and "=" in line:
                out.setdefault(line.split("=", 1)[0][2:], line.strip())
    return out


def _cn_row(rng: random.Random, code: str, name: object, kind: str) -> dict:
    limit = {"main": 10, "cyb": 20, "kcb": 20, "bj": 30}[kind]
    price = round(math.exp(rng.gauss(2.7, 0.8)), 2) + 0.01
    chg = max(-limit, min(limit, rng.gauss(0.2, 2.6)))
    prev = price / (1 + chg / 100)
    cap = math.exp(rng.gauss(4.3, 1.1))                       # 亿
    float_cap = cap * rng.uniform(0.3, 1.0)
    hsl = math.exp(rng.gauss(0.4, 0.9))
    amount = float_cap * 1e4 * hsl / 100                      # 万元
    volume = amount * 1e4 / price / 100                       # 手
    r = rng.random()
    pe = -rng.uniform(1, 300) if r < 0.15 else math.exp(rng.gauss(3.2, 0.7))
    pb = -rng.uniform(0.1, 3) if rng.random() < 0.02 else math.exp(rng.gauss(0.7, 0.7))
    d5 = rng.gauss(0.3, 5)
    d10, d20 = d5 + rng.gauss(0, 4), d5 + rng.gauss(0, 8)
    d60 = d20 + rng.gauss(0, 14)
    ytd = d60 + rng.gauss(0, 15)
    w52 = ytd + rng.gauss(0, 15)
    main_in = amount * rng.uniform(0.15, 0.4)
    net = amount * rng.gauss(0.01, 0.08)
    in5 = main_in * rng.uniform(3, 6)
    row = {"code": code, "hsl": _num(rng, hsl, 2), "lb": _num(rng, math.exp(rng.gauss(0, 0.45)), 2),
           "ltsz": _num(rng, float_cap, 2), "name": name, "pe_ttm": _num(rng, pe, 2, 0.03), "pn": _num(rng, pb, 2),
           "speed": _num(rng, rng.gauss(0, 0.3), 2), "state": "",
           "stock_type": {"main": "GP-A", "cyb": "GP-A-CYB", "kcb": "GP-A-KCB", "bj": "GP"}[kind],
           "turnover": _num(rng, amount, 0), "volume": _num(rng, volume, 2), "zd": _num(rng, price - prev, 2),
           "zdf": _num(rng, chg, 2), "zdf_d10": _num(rng, d10, 2), "zdf_d20": _num(rng, d20, 2),
           "zdf_d5": _num(rng, d5, 2), "zdf_d60": _num(rng, d60, 2), "zdf_w52": _num(rng, w52, 2, 0.04),
           "zdf_y": _num(rng, ytd, 2), "zf": _num(rng, abs(rng.gauss(3, 1.5)), 2),
           "zljlr": _num(rng, net, 2), "zllc": _num(rng, main_in - net, 2), "zllc_d5": _num(rng, in5 - net * 3, 2),
           "zllr": _num(rng, main_in, 2), "zllr_d5": _num(rng, in5, 2), "zsz": _num(rng, cap, 2, 0.005),
           "zxj": _num(rng, price, 2, 0.005)}
    u = rng.random()
    if u < 0.02:                                              # 停牌
        row.update({"state": "S", "volume": "0.00", "turnover": "0", "zdf": "0.00", "zd": "0.00", "zf": "0.00",
                    "hsl": "0.00", "zljlr": "0.00", "zllr": "0.00", "zllc": "0.00"})
    elif u < 0.025:                                           # 没停牌，但今天一笔都没成交
        row.update({"volume": "0.00", "turnover": "0"})
    return row


def _hk_row(rng: random.Random, code: str, name: object) -> dict:
    price = round(math.exp(rng.gauss(1.2, 1.3)), 3) + 0.001
    chg = rng.gauss(0, 3)
    prev = price / (1 + chg / 100)
    cap = math.exp(rng.gauss(3.0, 1.6))
    hsl = math.exp(rng.gauss(-1.2, 1.1))
    amount = cap * 1e8 * hsl / 100                            # 港元
    pe = -rng.uniform(1, 200) if rng.random() < 0.25 else math.exp(rng.gauss(2.5, 0.8))
    row = {"code": code, "hsl": _num(rng, hsl, 2), "lb": _num(rng, math.exp(rng.gauss(0, 0.5)), 2),
           "ltsz": _num(rng, cap * rng.uniform(0.5, 1), 2), "name": name, "pe_ttm": _num(rng, pe, 2, 0.04),
           "pn": _num(rng, math.exp(rng.gauss(0, 0.8)), 2), "state": "", "stock_type": "GP",
           "turnover": _num(rng, amount, 0), "volume": _num(rng, amount / price, 2), "zd": _num(rng, price - prev, 3),
           "zdf": _num(rng, chg, 2), "zf": _num(rng, abs(rng.gauss(3, 2)), 2), "zsz": _num(rng, cap, 2, 0.005),
           "zxj": _num(rng, price, 3, 0.005)}
    if rng.random() < 0.04:                                   # 港股小盘股常常一整天没成交
        row.update({"volume": "0.00", "turnover": "0"})
    return row


def _name(rng: random.Random, base: str, cn: bool) -> object:
    u = rng.random()
    if u < 0.03:
        return "ST" + base
    if u < 0.04:
        return "*ST" + base
    if u < 0.045:
        return base + "退"
    if u < 0.055:
        return "N" + base
    if u < 0.065:
        return "C" + base
    if u < 0.068:
        return f" {base} "                                   # 名字前后有空白（要去掉）
    if u < 0.069:
        return None
    if not cn and u < 0.075:
        return base + "Estate"                               # 英文名里带 st：也按 ST 剔除（和 Python 版一样）
    return base


def _codes(prefix: str, start: int, n: int, taken: set[str], width: int = 6) -> list[str]:
    out, c = [], start
    while len(out) < n:
        code = f"{prefix}{c:0{width}d}"
        if code not in taken:
            out.append(code)
        c += 1
    return out


def _sort_key(field: str):
    def key(row):
        try:
            return (0, -float(row.get(field)))
        except (TypeError, ValueError):
            return (1, 0.0)
    return key


def synthetic_boards() -> tuple[list, list, dict[str, list]]:
    """合成的排行榜：(全部 A 股按总市值从大到小, 港股主板按总市值从大到小, {指数代码: 成分股按价格从高到低})。"""
    rng = random.Random(SCREEN_SEED)
    samples = json.loads((ROOT / "tests" / "rank_samples.json").read_text(encoding="utf-8"))
    real_cn = samples["cn"]["data"]["rank_list"]
    real_hk = samples["hk"]["data"]["rank_list"]
    taken = {r["code"] for r in real_cn + real_hk}
    groups = [("sh", 600000, 1500, "main", "合成"), ("sz", 2, 800, "main", "深合"), ("sz", 2000, 500, "main", "中合"),
              ("sz", 300001, 700, "cyb", "创合"), ("sh", 688001, 450, "kcb", "科合"), ("bj", 920001, 140, "bj", "北合")]
    cn = list(real_cn)
    n = 0
    for prefix, start, count, kind, word in groups:
        for code in _codes(prefix, start, count, taken):
            n += 1
            cn.append(_cn_row(rng, code, _name(rng, f"{word}{n:04d}", True), kind))
    cn.sort(key=_sort_key("zsz"))
    valid = [r for r in cn if r.get("stock_type") != "GP" and _sort_key("zsz")(r)[0] == 0]

    def basic(r):
        return {k: r.get(k) for k in BASIC_FIELDS}

    by_cap = [r for r in valid if r["code"][:2] in ("sh", "sz")]
    members = {"sh000300": by_cap[:298] + [{"code": "sh609999", "name": "成分外一", "zxj": "12.00"},
                                           {"code": "sz003999", "name": "成分外二", "zxj": "8.80"}],
               "sh000905": by_cap[300:800], "sh000852": by_cap[800:1800],
               "sh000016": [r for r in by_cap if r["code"].startswith("sh60")][:50],
               "sz399006": [r for r in by_cap if r["stock_type"] == "GP-A-CYB"][:100],
               "sh000688": [r for r in by_cap if r["stock_type"] == "GP-A-KCB"][:50]}
    indexes = {code: sorted((basic(r) for r in rows), key=_sort_key("zxj")) for code, rows in members.items()}
    # 成分股名单翻页时也会漏：中证500 的第二页里又出现了第一页的一只，被挤掉的那只两遍都取不到，名单少 1 只
    indexes["sh000905"][260] = dict(indexes["sh000905"][40])
    # 翻页期间排名变动：后面的页里又出现了前面的股票（数也变了），被挤掉的就没取到；再加几行坏数据
    for at, src in ((1000, 150), (2500, 1800), (3900, 3000)):
        dup = dict(cn[src])
        dup["zxj"] = f"{float(dup['zxj'] or 0) * 1.01:.2f}" if dup.get("zxj") not in (None, "", "-", "--") else "1.00"
        cn[at] = dup
    cn[2000] = "坏行"                                          # 不是对象：不算
    cn[3000] = {**cn[3001], "code": None}                     # 没有代码
    cn[3500] = {**cn[3501], "code": "hk00999"}                # 港股代码混进来了：认不出

    hk = list(real_hk)
    for i, code in enumerate(_codes("hk", 2, 1518, taken, width=5)):
        hk.append(_hk_row(rng, code, _name(rng, f"港合{i + 1:04d}", False)))
    hk.sort(key=_sort_key("zsz"))
    return cn, hk, indexes


class ScreenWorld:
    """合成的排行榜和批量行情（不联网，按固定种子生成，每次一样）。"""

    def __init__(self, stage1_responses: list[dict]) -> None:
        self.lines = quote_library(stage1_responses)
        self.cn, self.hk, self.indexes = synthetic_boards()
        self.rows = {}
        for r in self.cn + self.hk:
            if isinstance(r, dict) and isinstance(r.get("code"), str):
                self.rows.setdefault(r["code"], r)

    def rank(self, market: str, params: dict[str, str]) -> dict | None:
        board, sort = params.get("board_code") or params.get("board_type"), params.get("sort_type")
        if market == "CN" and board == "aStock" and sort == "marketValue":
            rows = self.cn
        elif market == "HK" and board == "main" and sort == "marketValue":
            rows = self.hk
        elif market == "CN" and board in self.indexes and sort == "price":
            rows = self.indexes[board]
        else:
            return None
        offset, count = int(params["offset"]), int(params["count"])
        if count != RANK_PAGE[market]:
            return None
        data = {"offset": offset, "total": len(rows), "rank_list": rows[offset:offset + count]}
        if market == "HK":
            data["meta"] = {"lv1_limit": False}
        return {"status": 200, "content_type": JSON_TYPE,
                "text": json.dumps({"code": 0, "msg": "ok", "data": data}, ensure_ascii=False, separators=(",", ":"))}

    def line(self, var: str) -> str | None:
        """一只的行情：录到的真实行情；没录到的指数用沪深300 改；合成的股票照排行榜造（2% 查不到）。"""
        if var in self.lines:
            return self.lines[var]
        if var in INDEX_QUOTES:
            name, price = INDEX_QUOTES[var]
            _, f = _quote_body(self.lines["sh000300"])
            f[1], f[2], f[3], f[4] = name, var[2:], f"{price:.2f}", f"{price * 1.004:.2f}"
            return _quote_line("v_" + var, f)
        row = self.rows.get(var)
        if row is None:
            return None
        rng = random.Random(f"{SCREEN_SEED}:{var}")
        if rng.random() < 0.02:
            return None
        template = {"sh": "sh600519", "sz": "sz300750", "bj": "bj920819", "hk": "hk00700"}[var[:2]]
        _, f = _quote_body(self.lines[template])
        digits = 3 if var.startswith("hk") else 2
        try:
            price = float(row.get("zxj"))
        except (TypeError, ValueError):
            price = 0.0
        name = row.get("name") if isinstance(row.get("name"), str) else ""
        hi = price * (1.0 if rng.random() < 0.08 else rng.uniform(1.0, 1.8))
        lo = price * (1.0 if rng.random() < 0.05 else rng.uniform(0.45, 1.0))
        if rng.random() < 0.03:
            hi = lo = 0.0                                     # 接口给 0：当没有
        f[1], f[2], f[3], f[4] = name.strip() or "合成", var[2:], f"{price:.{digits}f}", f"{price / 1.01:.{digits}f}"
        hi_at, lo_at = (48, 49) if var.startswith("hk") else (67, 68)
        f[hi_at], f[lo_at] = f"{hi:.{digits}f}", f"{lo:.{digits}f}"
        return _quote_line("v_" + var, f)

    def quotes(self, codes: list[str], tweak=None) -> dict:
        """批量行情：按请求的顺序一只一行，查不到的不出现（和真实接口一样）。
        同时查几个基准时去掉港股、美股基准的时间：Python 版按集合的顺序取第一个有时间的基准当数据时间，
        集合的顺序每次运行可能不同，去掉以后结果才是确定的。"""
        out = []
        bench = sum(c in BENCH_CODES for c in codes) > 1
        for c in codes:
            line = self.line(c)
            if line is None:
                continue
            var, f = _quote_body(line)
            if bench and c in ("hkHSI", "usINX"):
                f[30] = ""
            if tweak:
                f = tweak(c, f)
            out.append(_quote_line(var, f))
        text = "".join(x + "\n" for x in out)
        return {"status": 200, "content_type": GBK_TYPE, "base64": base64.b64encode(text.encode("gbk")).decode()}


class SyntheticSource:
    """选股、信号的数据源：先看这一组的故障，再看阶段 1 录到的返回，最后是合成的排行榜和批量行情。
    记下合成的返回用到了哪些（Swift 测试回放同一份），没有的当作连不上。"""

    def __init__(self, stage1: dict[str, dict], world: ScreenWorld, overrides: dict[str, dict], tweak=None,
                 slicer=None) -> None:
        self.stage1, self.world, self.overrides, self.tweak, self.slicer = stage1, world, overrides, tweak, slicer
        self.served: dict[str, dict] = {}
        self.missing: list[str] = []
        self.boards: set[tuple[str, str, str]] = set()                 # 翻过页的股票池：(市场, 池, 排序)
        self.lock = threading.Lock()

    def lookup(self, key: str, url: str, params: dict | None) -> dict | None:
        if key in self.overrides:
            return self.overrides[key]
        if key in self.stage1:
            return self.stage1[key]
        if self.slicer is not None:
            item = self.slicer(url, params)
            if item is not None:
                return item
        base = url.split("?")[0]
        for market, rank_url in RANK_URLS.items():
            if base == rank_url:
                given = {k: str(v) for k, v in (params or {}).items()}
                with self.lock:
                    self.boards.add((market, given.get("board_code") or given.get("board_type") or "",
                                     given.get("sort_type") or ""))
                return self.world.rank(market, given)
        if url.startswith(QUOTE_URL) and not params:
            codes = url[len(QUOTE_URL):].split(",")
            if len(codes) > 1 and set(codes) <= BENCH_CODES:
                for other in itertools.permutations(codes):           # Swift 版按 A 股、港股、美股的顺序查
                    other_key = request_key(QUOTE_URL + ",".join(other), None)
                    with self.lock:
                        self.served[other_key] = {"key": other_key, **self.world.quotes(list(other), self.tweak)}
            return self.world.quotes(codes, self.tweak)
        return None

    def whole_boards(self) -> dict[str, dict]:
        """翻过页的股票池的每一页（故障盖掉的除外）。

        Python 版翻页时 4 页一起取（pool.map），某页出错后，排着队还没开始的页会被取消，已经开始的照样取完：
        出错时取过哪几页要看线程的先后。只录取过的页，每次生成的素材都不一样，所以整池都录。"""
        out: dict[str, dict] = {}
        for market, board, sort in sorted(self.boards):
            first = self.world.rank(market, _rank_params(market, board, sort, 0))
            if first is None:
                continue
            total = json.loads(first["text"])["data"]["total"]
            for offset in range(0, total, RANK_PAGE[market]):
                key = _rank_key(market, board, sort, offset)
                if key not in self.overrides:
                    out[key] = {"key": key, **self.world.rank(market, _rank_params(market, board, sort, offset))}
        return out

    def __call__(self, url, params=None, headers=None, timeout=None, allow_redirects=True, **kwargs):
        key = request_key(url, params)
        item = self.lookup(key, url, params)
        if item is None:
            with self.lock:
                self.missing.append(key)
            raise requests.ConnectionError(f"没有录到：{key}")
        if key not in self.stage1 or key in self.overrides:
            with self.lock:
                self.served[key] = {"key": key, **item}
        resp = requests.Response()
        resp.status_code = item["status"]
        resp._content = item["text"].encode("utf-8") if "text" in item else base64.b64decode(item["base64"])
        resp.headers = CaseInsensitiveDict({"Content-Type": item["content_type"]})
        resp.url = url
        resp.encoding = get_encoding_from_headers(resp.headers)
        return resp


def _screen(**body) -> tuple:
    return ("POST", "/api/screen", body)


def _signals(path: str, **query) -> tuple:
    return ("GET", path + ("?" + urlencode(query) if query else ""))


CUSTOM_SIGNAL = json.dumps({"buy_when": "close > ma(close, 20) and volume > 0.8 * ma(volume, 20)",
                            "sell_when": "close < ma(close, 20)"})
COND_PE = {"field": "pe_ttm", "op": ">", "value": 0}

SCREEN_SCENARIOS: dict[str, dict[str, list[tuple]]] = {
    "closed": {
        "meta": [("GET", "/api/screen/meta")],
        "index_pools": [_screen(universe="hs300", preset="value"),
                        _screen(universe="hs300", preset="near_high"),
                        _screen(universe="zz500", preset="oversold"),
                        _screen(universe="sz50", conditions=[{"field": "pct_from_low_52w", "op": "<=", "value": 30}]),
                        _screen(universe="cyb_index", preset="momentum", params={"d60_min": 5}),
                        _screen(universe="kc50", preset="small_cap", params={"cap_max_yi": 500}, exclude=[]),
                        _screen(universe="zz1000", preset="money_flow", limit=10)],
        "all_a": [_screen(universe="a_all", preset="momentum"),
                  _screen(universe="a_all", preset="money_flow", limit=10),
                  _screen(universe="a_all", preset="reversal", params={"d20_max": -5}),
                  _screen(universe="a_all", preset="value", limit=" 7 "),
                  _screen(universe="a_all", preset="near_high", params={"within_pct": 2}, limit=100),
                  _screen(universe="a_all", conditions=[{"field": "pe_ttm", "op": "between", "value": [0, 20]},
                                                        {"field": "change_pct", "op": ">", "value": 1}],
                          sort={"field": "turnover_pct", "direction": "asc"}, limit=5),
                  _screen(universe="a_all", conditions=[{"field": "market_cap", "op": ">=", "value": 1.5e12}],
                          tech="close > ma(close, 20)", exclude=["st", "bj"]),
                  _screen(universe="a_all", conditions=[{"field": "main_net_inflow_5d", "op": ">", "value": 0},
                                                        {"field": "pb", "op": "<", "value": 1}],
                          sort={"field": "main_net_inflow_5d", "direction": "desc"},
                          exclude=["st", "suspended", "new", "bj"], save=False),
                  _screen(universe="a_all", conditions=[{"field": "amplitude_pct", "op": ">=", "value": 6}],
                          sort={"field": "pct_from_high_52w", "direction": "asc"}, exclude=[], limit=20)],
        "segments": [_screen(universe="chinext", preset="volume_surge"),
                     _screen(universe="star", preset="small_cap", exclude=[]),
                     _screen(universe="chinext", preset="value", params={"pe_max": 40, "pb_max": 5, "cap_min_yi": 0})],
        "hk": [_screen(universe="hk_main", preset="value"),
               _screen(universe="hk_main", preset="near_high", limit=5),
               _screen(universe="hk_main", preset="small_cap", params={"cap_max_yi": 20}),
               _screen(universe="hk_main", conditions=[{"field": "volume_ratio", "op": ">=", "value": 1.5},
                                                       {"field": "pct_from_high_52w", "op": ">=", "value": -20}],
                       sort={"field": "pct_from_low_52w", "direction": "desc"}, limit=8),
               _screen(universe="hk_main", conditions=[{"field": "chg_5d_pct", "op": ">", "value": 0}]),
               _screen(universe="hk_main", preset="momentum")],
        "watchlist": [("POST", "/api/watchlist", {"symbol": "510300"}),
                      _screen(universe="watchlist", preset="value"),
                      _screen(universe="watchlist", conditions=[{"field": "price", "op": ">", "value": 0}],
                              tech="close > ma(close, 20)"),
                      _screen(universe="watchlist", preset="near_high", params={"within_pct": 50}),
                      _screen(universe="watchlist", preset="momentum"),
                      _screen(universe="watchlist", conditions=[{"field": "chg_5d_pct", "op": ">", "value": 0}])],
        # 请求体不合格（422）：和 pydantic 的规矩一样；后面几个能读，接着按选股的规矩报 400
        "body_errors": [_screen(), _screen(universe=123), _screen(universe="x" * 21), _screen(universe=None),
                        _screen(universe="hs300", preset=5), _screen(universe="hs300", preset="value", params=[1]),
                        _screen(universe="a_all", conditions={"a": 1}), _screen(universe="a_all", conditions=[1]),
                        _screen(universe="a_all", conditions=[{"field": "pe_ttm"}, 2, "x"]),
                        _screen(universe="a_all", conditions=[COND_PE] * 31),
                        _screen(universe="a_all", preset="value", tech=5),
                        _screen(universe="a_all", preset="value", tech="x" * 601),
                        _screen(universe="a_all", preset="value", sort=[]),
                        _screen(universe="a_all", preset="value", sort="pe"),
                        _screen(universe="hs300", preset="value", limit="abc"),
                        _screen(universe="hs300", preset="value", limit=1.5),
                        _screen(universe="hs300", preset="value", limit=None),
                        _screen(universe="hs300", preset="value", limit=1e20),
                        _screen(universe="hs300", preset="value", limit="5."),
                        _screen(universe="hs300", preset="value", limit="1__0"),
                        _screen(universe="hs300", preset="value", exclude="st"),
                        _screen(universe="hs300", preset="value", exclude=["st", 1]),
                        _screen(universe="hs300", preset="value", exclude=["st"] * 11),
                        _screen(universe="hs300", preset="value", save="maybe"),
                        _screen(universe="hs300", preset="value", save=2),
                        _screen(universe="hs300", preset="value", save=None),
                        _screen(universe="hs300", preset="value", save=0.5),
                        _screen(universe="hs300", preset="value", save=" true"),
                        _screen(universe=1, limit="x", save="x"),
                        _screen(universe="hs300", conditions=[1, "x"], exclude=[2]),
                        _screen(universe="hs300", limit=True), _screen(universe="hs300", limit="+5"),
                        _screen(universe="hs300", limit="5.0"), _screen(universe="hs300", limit="1_0"),
                        _screen(universe="hs300", limit=" 7 "), _screen(universe="hs300", save="yes"),
                        _screen(universe="hs300", save=1.0), _screen(universe="hs300", save="TRUE"),
                        _screen(universe="hs300", save="t"), _screen(universe="hs300", save=0),
                        _screen(universe="hs300", unknown=1)],
        # 选股自己的检查（400），都在取数之前
        "request_errors": [_screen(universe="zz", preset="value"),
                           _screen(universe="hs300", preset="value", conditions=[]),
                           _screen(universe="hs300", preset="nope"),
                           _screen(universe="hk_main", preset="money_flow"),
                           _screen(universe="watchlist", preset="money_flow"),
                           _screen(universe="hs300", preset="value", params={"foo": 1, "bar": 2}),
                           _screen(universe="hs300", preset="value", params={"pe_max": 0}),
                           _screen(universe="hs300", preset="value", params={"pb_max": 20.5}),
                           _screen(universe="hs300", preset="value", params={"pe_max": "abc"}),
                           _screen(universe="hs300", preset="value", params={"pe_max": None}),
                           _screen(universe="hs300", preset="value", params={"pe_max": [1]}),
                           _screen(universe="hs300", preset="value", params={"pe_max": True}),
                           _screen(universe="hs300", preset="value", params={"pe_max": "12"}),
                           _screen(universe="hs300", preset="value", limit=0),
                           _screen(universe="chinext", preset="volume_surge",
                                   params={"turnover_min": 20, "turnover_max": 10}),
                           _screen(universe="hs300", preset="value", sort={"field": "pb"}),
                           _screen(universe="hs300", conditions=[COND_PE], params={"x": 1}),
                           _screen(universe="hs300", conditions=[]),
                           _screen(universe="hs300", conditions=[COND_PE] * 11),
                           _screen(universe="hs300", conditions=[{"field": "nope", "op": ">", "value": 1}]),
                           _screen(universe="hs300", conditions=[{"field": "pe_ttm", "op": "~", "value": 1}]),
                           _screen(universe="hs300", conditions=[{"field": "pe_ttm", "op": ">", "value": "abc"}]),
                           _screen(universe="hs300", conditions=[{"field": "pe_ttm", "op": ">"}]),
                           _screen(universe="hs300", conditions=[{"field": "pe_ttm", "op": "between", "value": [1]}]),
                           _screen(universe="hs300", conditions=[{"field": "pe_ttm", "op": "between", "value": [5, 1]}]),
                           _screen(universe="hs300", conditions=[{"field": "pe_ttm", "op": "between", "value": 5}]),
                           _screen(universe="hs300", conditions=[{"field": "pe_ttm", "op": ">", "value": True}]),
                           _screen(universe="hs300", conditions=[{"op": ">", "value": 1}]),
                           _screen(universe="hs300", conditions=[COND_PE], sort={"field": "nope"}),
                           _screen(universe="hs300", conditions=[COND_PE], sort={"field": "pe_ttm", "direction": "up"}),
                           _screen(universe="hs300", conditions=[COND_PE], sort={"direction": "asc"}),
                           _screen(universe="hs300", preset="value", limit=101),
                           _screen(universe="hs300", preset="value", exclude=["xx"]),
                           _screen(universe="hs300", preset="value", tech="close >"),
                           _screen(universe="hs300", preset="value", tech="foo(close)"),
                           _screen(universe="hk_main", conditions=[{"field": "main_net_inflow", "op": ">", "value": 0}])],
        "signals": [_signals("/api/signals", symbol="600519"),
                    _signals("/api/signals", symbol="00700.HK", strategy="macd"),
                    _signals("/api/signals", symbol="600519", strategy="custom", params=CUSTOM_SIGNAL),
                    _signals("/api/signals", symbol="AAPL", strategy="rsi", params='{"period": 6}'),
                    _signals("/api/signals", symbol="000300.SH", strategy="ma_trend"),
                    _signals("/api/signals", symbol="510300", strategy="bollinger", params='{"mode": "breakout"}'),
                    _signals("/api/signals", symbol="600519", strategy="chandelier"),
                    _signals("/api/signals", symbol="AAPL", strategy="vol_target"),
                    _signals("/api/signals", symbol="00700.HK", strategy="trend_vote", params='{"need": 3}')],
        "signals_errors": [_signals("/api/signals", symbol="600519", strategy="grid"),
                           _signals("/api/signals", symbol="600519", strategy="buy_hold"),
                           _signals("/api/signals", symbol="600519", strategy="nope"),
                           _signals("/api/signals", symbol="600519", strategy="ma_cross", params="[1]"),
                           _signals("/api/signals", symbol="600519", strategy="ma_cross", params="not json"),
                           _signals("/api/signals", symbol="600519", strategy="ma_cross", params='{"fast": 99}'),
                           _signals("/api/signals", symbol="600519", strategy="ma_cross", params='{"fast": Infinity}'),
                           _signals("/api/signals", symbol="600519", strategy="ma_cross", params='{"nope": 1}'),
                           _signals("/api/signals", symbol="600519", params='{"fast": 5}'),
                           _signals("/api/signals", symbol="600519", strategy="custom"),
                           _signals("/api/signals"), _signals("/api/signals", symbol=""),
                           _signals("/api/signals", symbol="600519", strategy="x" * 41),
                           _signals("/api/signals", symbol="600519", strategy="ma_cross", params="{" + " " * 2000 + "}"),
                           _signals("/api/signals", symbol="x" * 41),
                           # R6：自定义条件语法错，回 400（以前 500）
                           _signals("/api/signals", symbol="600519", strategy="custom",
                                    params=json.dumps({"buy_when": "close >", "sell_when": "close < 1"}))],
        "signals_watchlist": [_signals("/api/signals/watchlist", strategy="ma_cross"),
                              _signals("/api/signals/watchlist", strategy="macd", params='{"above_zero": true}'),
                              _signals("/api/signals/watchlist", strategy="grid"),
                              _signals("/api/signals/watchlist", strategy="custom"),
                              _signals("/api/signals/watchlist"), _signals("/api/signals/watchlist", strategy=""),
                              _signals("/api/signals/watchlist", strategy="chandelier"),
                              _signals("/api/signals/watchlist", strategy="custom",
                                       params=json.dumps({"buy_when": "close > 1", "sell_when": "close <"}))],
        # 选股记录：选股时存下（同一天、同样的请求只存一条），列表、单条、事后跟踪（和记录时同一个交易日：还没有可比的数据）、删除
        "runs": [("GET", "/api/screen/runs"),
                 _screen(universe="hs300", preset="value"),
                 ("GET", "/api/screen/runs/{last_id}"),
                 ("GET", "/api/screen/runs/{last_id}/track"),
                 _screen(universe="hs300", preset="value"),
                 ("GET", "/api/screen/runs"),
                 _screen(universe="hs300", preset="value", limit=5),
                 _screen(universe="hk_main", preset="value", save=False),
                 _screen(universe="a_all", conditions=[{"field": "pe_ttm", "op": ">", "value": 1e6}]),
                 ("GET", "/api/screen/runs"), ("GET", "/api/screen/runs?limit=1"),
                 ("GET", "/api/screen/runs?limit=0"), ("GET", "/api/screen/runs?limit=201"),
                 ("GET", "/api/screen/runs?limit=abc"),
                 ("DELETE", "/api/screen/runs/{last_id}"),
                 ("GET", "/api/screen/runs/{last_id}"), ("GET", "/api/screen/runs/{last_id}/track"),
                 ("DELETE", "/api/screen/runs/{last_id}"),
                 ("GET", "/api/screen/runs/" + "x" * 41), ("GET", "/api/screen/runs/" + "x" * 41 + "/track"),
                 ("GET", "/api/screen/runs")],
    },
    # 盘中：股票池是盘中的数据、今天的日 K 还没走完。自选股单独一个场景：前面的场景缓存了单个基准的行情（带时间），
    # 接着查自选股时几个基准都有时间，Python 版取哪个当数据时间要看集合的顺序（每次运行可能不同）
    "open": {
        "screen": [_screen(universe="a_all", preset="momentum"), _screen(universe="hk_main", preset="value")],
        "watchlist": [_screen(universe="watchlist", conditions=[{"field": "price", "op": ">", "value": 0}],
                              tech="close > ma(close, 20)")],
        "signals": [_signals("/api/signals", symbol="600519", strategy="ma_cross"),
                    _signals("/api/signals/watchlist", strategy="ma_cross")],
        # 回测和信号一个规矩：今天这根日 K 没定下来就不算，结果里写明截至哪天收盘（单次、按收盘价成交、对比、寻优、
        # 强化学习都走同一个准备步骤）；自己把结束日期填成今天（这一组的今天是 2026-12-01）也一样，填到前一天就没有这条提示
        "backtest": [("POST", "/api/backtest", {"symbol": "600519", "strategy": "ma_cross"}),
                     ("POST", "/api/backtest", {"symbol": "600519", "strategy": "ma_trend", "execution": "close",
                                                "start": "2026-01-05", "end": "2026-12-01"}),
                     ("POST", "/api/backtest", {"symbol": "600519", "strategy": "buy_hold", "start": "2026-01-05",
                                                "end": "2026-11-30"}),
                     ("POST", "/api/backtest/compare", {"symbols": ["600519"], "variants": [
                         {"strategy": "ma_cross"}, {"strategy": "buy_hold"}]}),
                     ("POST", "/api/backtest/optimize", {"symbol": "600519", "strategy": "ma_cross",
                                                         "grid": {"fast": [5, 10], "slow": [20, 30]}})],
    },
    # 开盘前：自选股多数成交量还是 0
    "preopen": {
        "screen": [_screen(universe="watchlist", preset="value"),
                   _screen(universe="watchlist", conditions=[{"field": "price", "op": ">", "value": 0}], exclude=["st"])],
        "signals": [_signals("/api/signals", symbol="600519", strategy="macd")],
    },
    "faults_a": {"pools": [_screen(universe="hs300", preset="value"), _screen(universe="zz500", preset="value"),
                           _screen(universe="zz1000", preset="value"), _screen(universe="sz50", preset="value"),
                           _screen(universe="kc50", preset="small_cap"), _screen(universe="hk_main", preset="value"),
                           _screen(universe="a_all", preset="value", limit=3)]},
    "faults_b": {"pools": [_screen(universe="a_all", preset="value"), _screen(universe="hk_main", preset="value"),
                           _screen(universe="watchlist", preset="value")],
                 "signals": [_signals("/api/signals/watchlist", strategy="ma_cross")]},
    # 午休（R8）：A 股、港股上午的数，下午还会变，要提示；缓存时间另算
    "lunch": {"screen": [_screen(universe="a_all", preset="momentum"), _screen(universe="hk_main", preset="value")],
              "watchlist": [_screen(universe="watchlist", preset="value")]},
    # 合成的行情（见 synthetic_rules）：科创板的成交量本来就是股；两只同样价格的 ETF，行情里的涨停价一个 20%、一个 10%，
    # 还有一只没取到行情的科创板 ETF（按代码 20%）。ETF_JUMP 那天按 10% 算是涨停开盘、第二天跌停开盘，按 20% 算都不是
    "rules": {
        "star": [("GET", "/api/quotes?symbols=688981"), ("GET", "/api/history?symbol=688981&period=day&count=160"),
                 ("GET", "/api/history?symbol=688981&period=week&count=160"), ("GET", "/api/minute?symbol=688981"),
                 ("GET", "/api/indicators?symbol=688981")],
        "etf": [("GET", "/api/quotes?symbols=159915"), ("GET", "/api/quotes?symbols=159919"),
                *[("POST", "/api/backtest", {"symbol": c, "strategy": "buy_hold", "start": "2026-10-21"})
                  for c in ("159915", "159919", "588000")],
                *[("POST", "/api/backtest", {"symbol": c, "strategy": "buy_hold", "start": "2026-10-09",
                                             "trailing_stop_pct": 10}) for c in ("159915", "159919", "588000")],
                ("GET", "/api/history?symbol=159915&period=day&count=160")],
    },
    # 不走接口：直接跟踪几条手工记录（TRACK_RECORDS）
    "track": {},
}

SCREEN_NOW = {"open": "2026-12-01T10:30:00+08:00", "preopen": "2026-12-01T09:20:00+08:00",
              "lunch": "2026-12-01T12:00:00+08:00"}
WATCH_CODES = "sh600519,sz300750,hk00700,usAAPL,usNVDA"      # 自选股（默认的去掉指数）选股时查的行情


def _rank_params(market: str, board: str, sort: str, offset: int) -> dict[str, str]:
    """排行榜一页的请求参数（和 Python 版 data/tencent.py 发的一样）"""
    params = ({"_appver": "11.17.0", "board_code": board} if market == "CN" else {"board_type": board})
    params.update({"sort_type": sort, "direct": "down", "offset": str(offset), "count": str(RANK_PAGE[market])})
    return params


def _rank_key(market: str, board: str, sort: str, offset: int) -> str:
    return request_key(RANK_URLS[market], _rank_params(market, board, sort, offset))


def _text(key: str, payload, status: int = 200, content_type: str = JSON_TYPE) -> tuple[str, dict]:
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return key, {"status": status, "content_type": content_type, "text": text}


def screen_faults(world: ScreenWorld, name: str, stage1: dict[str, dict]) -> tuple[dict[str, dict], object]:
    """每组的故障和合成的返回：{请求: 返回}，以及改批量行情的函数。"""
    if name == "preopen":
        def tweak(code, f):
            if code in ("sh600519", "sz300750", "hk00700"):
                f = list(f)
                f[36] = "0"
            return f
        return {}, tweak
    out: dict[str, dict] = {}
    if name == "faults_a":
        samples = json.loads((ROOT / "tests" / "rank_samples.json").read_text(encoding="utf-8"))
        idx = world.indexes
        out.update([
            _text(_rank_key("CN", "sh000300", "price", 0), samples["count_too_large"]),
            _text(_rank_key("CN", "sh000905", "price", 0), {"code": 0, "msg": "ok", "data": {"total": 500}}),
            _text(_rank_key("CN", "sh000852", "price", 0),
                  {"code": 0, "msg": "ok", "data": {"rank_list": idx["sh000852"][:200], "total": "abc"}}),
            _text(_rank_key("CN", "sh000016", "price", 0),
                  {"code": 0, "msg": "ok", "data": {"rank_list": idx["sh000016"][:30], "total": 30}}),
            _text(_rank_key("CN", "sh000688", "price", 0), "Internal Server Error", 500, "text/plain"),
            _text(_rank_key("HK", "main", "marketValue", 400),
                  {"code": 0, "msg": "ok", "data": {"rank_list": world.hk[400:420], "total": len(world.hk) + 1}}),
            _text(request_key(QUOTE_URL + "sh000300", None), "Service Unavailable", 503, "text/plain"),
        ])
    elif name == "rules":
        out.update({k: {kk: vv for kk, vv in v.items() if kk != "key"} for k, v in synthetic_rules(stage1).items()})
    elif name == "faults_b":
        out.update([
            _text(_rank_key("CN", "aStock", "marketValue", 600), "<html>系统维护中</html>", 200, "text/html; charset=UTF-8"),
            _text(request_key(QUOTE_URL + WATCH_CODES, None), "Internal Server Error", 500, "text/plain"),
            _text(request_key(QUOTE_URL + "sh000300,sh600519,sz300750,hk00700,usAAPL,usNVDA", None),
                  "Internal Server Error", 500, "text/plain"),
        ])
        for page in range(5, 10):                       # 港股第 6~10 页又是前 5 页的股票：漏掉 100 只
            out.update([_text(_rank_key("HK", "main", "marketValue", page * 20),
                              {"code": 0, "msg": "ok",
                               "data": {"rank_list": world.hk[(page - 5) * 20:(page - 4) * 20], "total": len(world.hk)}})])
    return {k: {"key": k, **v} for k, v in out.items()}, None


RUN_TYPES = {"screen", "screen_track", "backtest", "compare", "optimize"}


def normalize_run(value):
    """选股、信号结果里随真实时间变的：取数时间、耗时；存下的记录（选股结果、跟踪、回测、对比、寻优、记录列表的一项）的编号
    （随机的）和存的时间，助手工具返回的 run_id。Swift 测试做同样的替换。"""
    if isinstance(value, dict):
        record = value.get("type") in RUN_TYPES or ("created_at" in value and "universe" in value)
        out = {}
        for k, v in value.items():
            if k == "fetched_at" and isinstance(v, str):
                out[k] = "<time>"
            elif k == "elapsed_ms":
                out[k] = 0
            elif (k == "run_id" or (record and k == "id")) and isinstance(v, str):
                out[k] = "<id>"
            elif record and k == "created_at" and isinstance(v, (int, float)) and not isinstance(v, bool):
                out[k] = 0
            elif k == "provenance" and isinstance(v, dict):
                out[k] = normalize_provenance(normalize_run(v))
            else:
                out[k] = normalize_run(v)
        return out
    if isinstance(value, list):
        return [normalize_run(v) for v in value]
    return value


# ----- 合成的行情：科创板成交量、ETF 涨跌幅（"rules" 这一组）
STAR_PAIRS = [("sh600519", "sh688981"), ("~600519~", "~688981~"), ('"600519"', '"688981"'), ("贵州茅台", "中芯国际")]
ETF_BASE = "sh510300"
ETF_CODES = {"sz159915": ("创业板ETF", 1.2), "sz159919": ("沪深300ETF深", 1.1), "sh588000": ("科创50ETF", None)}
ETF_JUMP = "2026-10-21"
KLINE_URL = "https://web.ifzq.gtimg.cn/appstock/app/"
RAW_KLINE = KLINE_URL + "kline/kline"


def _swap(item: dict, pairs: list[tuple[str, str]]) -> dict:
    """录到的一个返回换代码和名字（地址、内容一起换）；GBK 的照样存成 base64。"""
    key = item["key"]
    for a, b in pairs:
        key = key.replace(a, b)
    out = {"key": key, "status": item["status"], "content_type": item["content_type"]}
    text = base64.b64decode(item["base64"]).decode("gbk") if "base64" in item else item["text"]
    for a, b in pairs:
        text = text.replace(a, b)
    if "base64" in item:
        out["base64"] = base64.b64encode(text.encode("gbk")).decode()
    else:
        out["text"] = text
    return out


def _etf_jump(item: dict, code: str) -> dict:
    """ETF_JUMP 那天开盘、收盘都比前一天收盘高 12%，第二天开盘跌 13%、收盘跌 14%（不复权和前复权两页一样改：
    510300 从 2026-01-19 起两页的价相同）。按 10% 算这两天是涨停开盘、跌停开盘，按 20% 算都不是。"""
    page = json.loads(item["text"])
    node = page["data"][code]
    rows = node["qfqday"] if "qfqday" in node else node["day"]
    i = next(k for k, r in enumerate(rows) if r[0] == ETF_JUMP)
    c0 = float(rows[i - 1][2])
    up = f"{c0 * 1.12:.3f}"
    rows[i][1:5] = [up, up, up, f"{c0 * 1.07:.3f}"]                   # 开、收、高、低
    c1 = float(up)
    rows[i + 1][1:5] = [f"{c1 * 0.87:.3f}", f"{c1 * 0.86:.3f}", f"{c1 * 0.88:.3f}", f"{c1 * 0.85:.3f}"]
    return {**item, "text": json.dumps(page, ensure_ascii=False, separators=(",", ":"))}


def synthetic_rules(stage1: dict[str, dict]) -> dict[str, dict]:
    """科创板（成交量本来就是股）和 ETF（涨跌幅看行情）的合成返回：从阶段 1 录到的茅台、沪深300ETF 改出来。"""
    out: dict[str, dict] = {}
    for key, item in stage1.items():                       # 茅台的单只行情、日 K 各页、分时 → 中芯国际
        if key == QUOTE_URL + "sh600519" or "param=sh600519," in key or key.endswith("code=sh600519"):
            new = _swap(item, STAR_PAIRS)
            out[new["key"]] = new
    base = [stage1[QUOTE_URL + ETF_BASE], stage1[RAW_KLINE + "?param=sh510300,day,,,2000"],
            stage1[KLINE_URL + "fqkline/get?param=sh510300,day,,,800,qfq"]]
    for code, (name, limit) in ETF_CODES.items():
        pairs = [(ETF_BASE, code), ("~510300~", f"~{code[2:]}~"), ('"510300"', f'"{code[2:]}"'),
                 ("沪深300ETF华泰柏瑞", name)]
        quote, raw, qfq = (_swap(x, pairs) for x in base)
        for page in (raw, qfq):
            page = _etf_jump(page, code)
            out[page["key"]] = page
        if limit is None:                                    # 行情没取到：按代码判断（588 开头 20%）
            text = 'v_pv_none_match="1";\n'
        else:
            var, f = _quote_body(base64.b64decode(quote["base64"]).decode("gbk").strip())
            prev = float(f[4])
            f[47], f[48] = f"{prev * limit:.3f}", f"{prev * (2 - limit):.3f}"     # 涨停价、跌停价
            text = _quote_line(var, f) + "\n"
        out[quote["key"]] = {**quote, "base64": base64.b64encode(text.encode("gbk")).decode()}
    return out


# ----- 事后跟踪（"track" 这一组）
class KlineSlicer:
    """除权核对取的不复权日 K（kline/kline?param=代码,day,,,根数）：从录到的 2000 根那页切最后几根，和真实接口一样。
    extra 是手工造的页：只切，不给 2000 根那页（取复权数据时就取不到）。"""

    def __init__(self, stage1: dict[str, dict], extra: dict[str, dict] | None = None) -> None:
        prefix = RAW_KLINE + "?param="
        self.pages = {key[len(prefix):].split(",")[0]: item for key, item in stage1.items()
                      if key.startswith(prefix) and key.endswith(",day,,,2000")}
        self.pages.update(extra or {})

    def __call__(self, url: str, params: dict | None) -> dict | None:
        parts = str((params or {}).get("param", "")).split(",")
        if url != RAW_KLINE or len(parts) != 5 or parts[1:4] != ["day", "", ""] or parts[0] not in self.pages:
            return None
        count = int(parts[4])
        if count >= 2000:
            return None
        item = self.pages[parts[0]]
        page = json.loads(item["text"])
        node = page["data"].get(parts[0]) or next(iter(page["data"].values()))
        node["day"] = node["day"][-count:]
        return {"status": item["status"], "content_type": item["content_type"],
                "text": json.dumps(page, ensure_ascii=False, separators=(",", ":"))}


def track_pages(stage1: dict[str, dict]) -> dict[str, dict]:
    """hk00005：腾讯的日 K 改个代码，2026-09-02 加一条派息。只有除权核对那一页，取不到复权数据（不算进平均）。"""
    item = stage1[RAW_KLINE + "?param=hk00700,day,,,2000"]
    page = json.loads(item["text"].replace("hk00700", "hk00005").replace("腾讯控股", "汇丰控股"))
    row = next(r for r in page["data"]["hk00005"]["day"] if r[0] >= "2026-09-02")
    info = {"cqr": row[0], "FHcontent": "第二次中期息0.1美元", "HGcontent": "", "paixiri": "", "hgcgContent": "",
            "ggContent": ""}
    row[6:] = [info]
    return {"hk00005": {**item, "text": json.dumps(page, ensure_ascii=False, separators=(",", ":"))}}


@contextlib.contextmanager
def frozen_today(moment: datetime):
    """tencent.corporate_actions 按 date.today()（本机日期）算取几根：冻结成那一刻的本机日期。Swift 版用 clock 和本机时区，
    算出同一天（阶段 1 录制的时刻是 UTC 中午，时区在 -12 到 +11 之间的机器上都是同一天）。"""
    from stockagent.data import tencent

    class Today(date):
        @classmethod
        def today(cls):
            return moment.astimezone().date()
    saved = tencent.date
    tencent.date = Today
    try:
        yield
    finally:
        tencent.date = saved


TRACK_BENCH = {"CN": ("000300.SH", "沪深300"), "HK": ("HSI.HK", "恒生指数"), "US": ("INX.US", "标普500")}
CURRENCIES = {"CN": "CNY", "HK": "HKD", "US": "USD"}


def _track_bench(market: str, price: float, time: str) -> dict:
    return {"symbol": TRACK_BENCH[market][0], "name": TRACK_BENCH[market][1], "price": price, "time": time}


def _track_item(symbol: str, name: str, market: str, price: float) -> dict:
    return {"symbol": symbol, "name": name, "market": market, "currency": CURRENCIES[market], "price": price}


# 直接跟踪的几条手工记录（不走选股：记录要在几个月以前，才有除权除息和可比的涨跌）。现在的行情是阶段 1 录到的。
# 第一条：A 股有除权的（茅台 2026-06-26 派息，按复权算）、没有的（ETF）、核对不了的（招商银行没录到日 K）；
# 港股和记录时同一天（不可比）；美股苹果 11-12 派息，还有一只取不到价的。第二条：港股有除权、取不到复权数据的（汇丰）。
TRACK_RECORDS = [
    {"id": "track-mixed", "title": "合成的记录：三个市场", "created_at": None, "as_of": "2026-06-01T15:00:03+08:00",
     "fetched_at": "2026-06-01T16:30:00+08:00",
     "benchmarks": {"CN": _track_bench("CN", 3850.5, "2026-06-01T15:00:03+08:00"),
                    "HK": _track_bench("HK", 25500.0, "2026-12-01T16:08:24+08:00"),
                    "US": _track_bench("US", 6400.25, "2026-09-01T16:00:00-04:00")},
     "items": [_track_item("600519.SH", "贵州茅台", "CN", 1420.0), _track_item("510300.SH", "沪深300ETF", "CN", 3.95),
               _track_item("600036.SH", "招商银行", "CN", 42.1), _track_item("00700.HK", "腾讯控股", "HK", 380.0),
               _track_item("AAPL.US", "苹果", "US", 230.5), _track_item("ZZZZZZ.US", "取不到", "US", 12.0)]},
    {"id": "track-hk", "title": "合成的记录：港股", "created_at": None, "as_of": "2026-06-01T16:10:00+08:00",
     "fetched_at": "2026-06-01T16:30:00+08:00",
     "benchmarks": {"HK": _track_bench("HK", 23800.0, "2026-06-01T16:10:00+08:00")},
     "items": [_track_item("00700.HK", "腾讯控股", "HK", 470.0), _track_item("00005.HK", "汇丰控股", "HK", 98.0)]},
    {"id": "track-no-bench", "title": "合成的记录：没有基准", "created_at": None, "as_of": None,
     "fetched_at": "2026-11-20T10:00:00+08:00", "benchmarks": {},
     "items": [_track_item("510300.SH", "沪深300ETF", "CN", 4.3)]},
    {"id": "track-empty", "title": None, "created_at": None, "fetched_at": "not-a-date", "items": [], "benchmarks": None},
]

# 选股记录的去重键（同一个数据日期、同样的请求算一条）：键里的摘要是 JSON 的 SHA-1，两边要逐字一致
RECORD_KEY_CASES = [
    {"universe": {"id": "hs300", "name": "沪深300"}, "preset": {"id": "value", "title": "低估值"}, "conditions": None,
     "sort": {"field": "pe_ttm", "direction": "asc"}, "tech": None, "exclude": ["st", "suspended"], "limit": 30,
     "as_of": "2026-12-01T15:00:03+08:00", "fetched_at": "2026-12-01T21:13:19+09:00"},
    {"universe": {"id": "a_all"}, "preset": None,
     "conditions": [{"field": "market_cap", "op": ">=", "value": 1.5e12, "text": "总市值 ≥ 15000 亿元"},
                    {"field": "pe_ttm", "op": "between", "value": [0, 20.5]}],
     "sort": None, "tech": "收盘价 > ma(close, 20)", "exclude": [], "limit": 5, "as_of": None,
     "fetched_at": "2026-11-30T10:00:00+08:00"},
    {"universe": None, "as_of": "", "fetched_at": None, "limit": 7, "tech": "close > 1e-7 and close < 1e22"},
]

# 助手的选股、策略信号工具（"closed" 这一组的数据）
SCREEN_TOOL_CALLS = [
    ("screen_stocks", {"universe": "hs300", "preset": "value"}),
    ("screen_stocks", {"universe": "a_all", "conditions": [{"field": "market_cap", "op": ">=", "value": 15000}],
                       "tech": "close > ma(close, 20)", "limit": 5}),
    ("screen_stocks", {"universe": "a_all", "conditions": [{"field": "amount", "op": "between", "value": [10, "50"]}],
                       "sort": {"field": "amount", "direction": "desc"}, "exclude": ["st", "bj"], "limit": 8}),
    ("screen_stocks", {"universe": "hk_main", "preset": "small_cap", "params": {"cap_max_yi": 20}, "limit": 3}),
    ("screen_stocks", {"universe": "watchlist", "preset": "momentum"}),
    ("screen_stocks", {"universe": "watchlist", "preset": "value", "limit": 3}),
    ("screen_stocks", {"universe": "hs300", "preset": "value"}),
    ("screen_stocks", {"universe": "hs300", "preset": "value", "exclude": "st"}),
    ("screen_stocks", {"universe": "hs300", "preset": "value", "tech": "x" * 601}),
    ("screen_stocks", {"universe": "zz", "preset": "value"}), ("screen_stocks", {}),
    ("screen_stocks", {"universe": "hs300", "preset": "value", "limit": 99}),
    ("screen_stocks", {"universe": "hs300", "conditions": "pe < 10"}),
    ("get_strategy_signals", {"symbol": "600519"}),
    ("get_strategy_signals", {"symbol": "00700.HK", "strategy": "macd", "params": {"above_zero": True}}),
    ("get_strategy_signals", {"symbol": "AAPL", "strategy": "chandelier"}),
    ("get_strategy_signals", {"watchlist": True, "strategy": "ma_cross"}),
    ("get_strategy_signals", {"watchlist": True}),
    ("get_strategy_signals", {"symbol": "600519", "strategy": "grid"}),
    ("get_strategy_signals", {"symbol": "600519", "strategy": "custom",
                              "params": {"buy_when": "close >", "sell_when": "close < 1"}}),
    ("get_strategy_signals", {}),
]


def run_screen_tools(calls: list[tuple]) -> list[dict]:
    """助手的选股、策略信号工具：同一个对话（前面存的选股记录后面看得到），每次调用前清掉缓存，Swift 那边也是。"""
    from stockagent import tools
    from stockagent.store import Store
    ctx = tools.ToolContext(Store(":memory:"))
    out = []
    for name, args in calls:
        fresh_state()
        r = tools.execute(name, args, ctx)
        out.append({"name": name, "args": args, "data": normalize_run(clean(r.data)),
                    "card": normalize_run(clean(r.card)), "is_error": r.is_error, "text_length": len(r.text())})
    return out


def screen_cases() -> tuple[dict, dict]:
    """选股和策略信号：返回 (合成的数据源 recorded/screen.json, 期望结果 expected/screen.json)。"""
    recording = json.loads(recorded_path("stage1").read_text(encoding="utf-8"))
    stage1 = {r["key"]: r for r in recording["responses"]}
    world = ScreenWorld(recording["responses"])
    pool: dict[str, dict] = {}
    sets_rec: dict[str, dict] = {}
    sets_exp: dict[str, dict] = {}
    for name, scenarios in SCREEN_SCENARIOS.items():
        now = SCREEN_NOW.get(name, recording["now"])
        overrides, tweak = screen_faults(world, name, stage1)
        slicer = KlineSlicer(stage1, track_pages(stage1)) if name == "track" else None
        source = SyntheticSource(stage1, world, overrides, tweak, slicer)
        results, missing, extra = {}, {}, {}
        moment = datetime.fromisoformat(now)
        with network(source), no_waiting(), FrozenClock(moment).active(), frozen_today(moment):
            for scenario, steps in scenarios.items():
                source.missing = []
                results[scenario] = run_scenarios({scenario: steps}, normalize_run)[scenario]
                missing[scenario] = sorted(set(source.missing))
            if name == "closed":
                source.missing = []
                extra["tools"] = run_screen_tools(SCREEN_TOOL_CALLS)
                missing["tools"] = sorted(set(source.missing))
            if name == "track":
                from stockagent import screen
                source.missing = []
                cases = []
                for record in TRACK_RECORDS:
                    fresh_state()
                    cases.append({"record": record, "result": normalize_run(clean(screen.track(record)))})
                extra["cases"] = cases
                missing["cases"] = sorted(set(source.missing))
        # 这一组的故障全部录下（有的请求出错早的话 Python 版取不到，录不录不该看运气）；改过的批量行情也只属于这一组
        own = [overrides[k] for k in sorted(overrides)]
        keys = []
        for key, item in sorted({**source.whole_boards(), **source.served}.items()):
            if key in overrides:
                continue
            if tweak is not None and key.startswith(QUOTE_URL):
                own.append(item)
            else:
                pool.setdefault(key, item)
                keys.append(key)
        sets_rec[name] = {"now": now, "keys": keys, "overrides": own}
        sets_exp[name] = {"now": now, "scenarios": results, "missing_requests": missing, **extra}
    synthetic = {"_comment": "合成的数据源返回（ios/fixtures.py 按固定种子生成，不联网），见那里「选股和策略信号」一节",
                 "seed": SCREEN_SEED, "responses": [pool[k] for k in sorted(pool)], "sets": sets_rec}
    from stockagent import screen
    keys = [{"result": r, "key": screen.record_key(r)} for r in RECORD_KEY_CASES]
    return synthetic, {"sets": sets_exp, "record_keys": keys}


# ------------------------------------------------------- 不联网的计算素材 ----

def py_round(x, digits):
    return None if x is None or (isinstance(x, float) and math.isnan(x)) else round(x, digits)


def clean(value):
    """NaN、无穷大写成 null（JSON 里没有这两个值），numpy 的数换成 Python 的数。"""
    if isinstance(value, (list, tuple, np.ndarray, pd.Series)):
        return [clean(v) for v in list(value)]
    if isinstance(value, dict):
        return {k: clean(v) for k, v in value.items()}
    if isinstance(value, (np.bool_, bool)):
        return bool(value)
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        v = float(value)
        return None if math.isnan(v) or math.isinf(v) else v
    return value


def numerics_cases() -> dict:
    """numpy / pandas 基础函数的结果。Swift 那边照着同样的算法写（求和顺序、补偿求和、指数平均的权重），要逐位一致。"""
    rng = np.random.default_rng(20261201)
    arrays = []
    for n in (1, 2, 3, 7, 8, 9, 15, 16, 17, 31, 64, 127, 128, 129, 130, 200, 255, 256, 257, 300, 1000):
        arrays.append((rng.normal(0, 1, n) * 10.0 ** float(rng.integers(-3, 4))).tolist())
    prices = (50 * np.exp(np.cumsum(rng.normal(0.0004, 0.02, 150)))).tolist()
    flat = [10.0] * 30 + [10.5] * 12 + [10.0] * 25 + list(np.round(np.linspace(9, 11, 40), 2))
    with_nan = [float("nan")] * 3 + prices[:60] + [float("nan")] + prices[60:90]
    negatives = (rng.normal(0, 1, 150)).tolist()
    series_inputs = {"prices": prices, "flat": flat, "with_nan": with_nan, "negatives": negatives,
                     "tiny": [1e-9 * x for x in prices[:80]], "short": prices[:4]}

    out: dict = {"sum": [], "mean": [], "median": [], "rolling_mean": [], "rolling_std": [], "rolling_min": [],
                 "rolling_max": [], "ewm_span": [], "ewm_alpha": [], "series_std": [], "pct_change": [],
                 "py_round": []}
    for a in arrays + [prices, flat, negatives]:
        arr = np.asarray(a)
        out["sum"].append({"input": a, "output": float(arr.sum())})
        out["mean"].append({"input": a, "output": float(arr.mean())})
        out["median"].append({"input": a, "output": float(np.median(arr))})
    for name, values in series_inputs.items():
        s = pd.Series(values, dtype=float)
        for n in (1, 2, 3, 5, 9, 14, 20, 60):
            out["rolling_mean"].append({"input": name, "n": n, "output": clean(s.rolling(n, min_periods=n).mean())})
            out["rolling_std"].append({"input": name, "n": n, "output": clean(s.rolling(n, min_periods=n).std(ddof=1))})
            for mp in (1, n):
                out["rolling_min"].append({"input": name, "n": n, "min_periods": mp,
                                           "output": clean(s.rolling(n, min_periods=mp).min())})
                out["rolling_max"].append({"input": name, "n": n, "min_periods": mp,
                                           "output": clean(s.rolling(n, min_periods=mp).max())})
        for span in (5, 9, 12, 26):
            out["ewm_span"].append({"input": name, "span": span,
                                    "output": clean(s.ewm(span=span, adjust=False).mean())})
        for n, m in ((3, 1), (6, 1), (12, 1), (14, 1), (24, 1), (5, 2)):
            out["ewm_alpha"].append({"input": name, "n": n, "m": m,
                                     "output": clean(s.ewm(alpha=m / n, adjust=False).mean())})
        out["series_std"].append({"input": name, "output": clean(s.std(ddof=1))})
        out["pct_change"].append({"input": name, "output": clean(s.pct_change())})
    for x in [2.675, 0.125, 0.375, 1.005, 2.5, -2.5, 1234.56785, 0.000149999, 99.995, 1e-7, 123456789.123456789]:
        for d in (0, 1, 2, 3, 4, 6):
            out["py_round"].append({"x": x, "digits": d, "output": round(x, d)})
    out["series_inputs"] = clean(series_inputs)
    return out


def markets_cases() -> dict:
    from stockagent.markets import (CN_TZ, US_TZ, SymbolError, day_bar_final, day_bar_pending, default_rules,
                                    from_tencent, market_status, parse_symbol, price_limit_pct, prices_moving,
                                    round_price)
    texts = ["600519", "sh600519", "600519.SS", "000001", "300750.sz", "920819", "430047", "688981", "510300",
             "159915", "700", "00700.HK", "hk00005", "9988.hk", "AAPL", "aapl.us", "usNVDA.OQ", "BABA.N", "BRK.B",
             "BRK.B.N", "USB", "000300.SH", "HSI.HK", "us.DJI", "899050.BJ", "HSTECH.HK", " 600519 ", "sz000001",
             "bj920819", "hkHSI", "SPY.AM", "TCEHY.PS", "brk-b", "500", "12345", "", "贵州茅台", "1234567",
             "A" * 30, "600519.XX.YY", "$$$", "700000", "100000", "us", "usb", "9AAPL",
             # A16："HK" 后面跟字母的只认恒生系列指数，其余是不带后缀的美股代码
             "HKIT", "HKXCY", "hkit", "HKHSI", "HKHSCEI", "HKHSTECH", "HKHSCCI", "HK700", "HKIT.US"]
    parsed = []
    for t in texts:
        try:
            s = parse_symbol(t)
            parsed.append({"text": t, "canonical": s.canonical, "market": s.market, "kind": s.kind,
                           "tencent": s.tencent})
        except SymbolError as exc:
            parsed.append({"text": t, "error": str(exc)})
    tencent = []
    for code in ["sh600519", "SZ000001", "bj920819", "hk00700", "hk700", "hkHSI", "usAAPL.OQ", "usBRK.B.N",
                 "usDJI", "xx123", "us$$"]:
        try:
            tencent.append({"code": code, "canonical": from_tencent(code).canonical})
        except SymbolError as exc:
            tencent.append({"code": code, "error": str(exc)})
    limits = []
    for code, d in [("600519", "2024-01-02"), ("688981", "2024-01-02"), ("300750", "2020-08-21"),
                    ("300750", "2020-08-24"), ("301001", "2019-01-01"), ("920819", "2024-01-02"),
                    ("000300.SH", "2024-01-02"), ("AAPL", "2024-01-02"), ("510300", "2024-01-02"),
                    ("00700", "2024-01-02")]:
        limits.append({"symbol": code, "date": d, "pct": price_limit_pct(parse_symbol(code), date.fromisoformat(d))})
    # ETF 以行情里今天的涨跌幅为准（etf_today_pct，涨停价 ÷ 昨收 − 1）；None 是没取到行情，按代码（588 / 589 开头 20%）
    etf_limits = []
    for code, d, today in [("159915", "2020-08-21", 0.2), ("159915", "2020-08-24", 0.2), ("159781", "2024-10-09", 0.2),
                           ("159919", "2024-10-09", 0.0999), ("159995", "2024-10-09", 0.0996),
                           ("588000", "2024-10-18", 0.1997), ("589360", "2026-12-03", 0.1994), ("588000", "2024-10-18", 0.1),
                           ("510300", "2024-09-30", 0.1), ("600519", "2024-09-30", 0.2), ("300750", "2024-09-30", 0.1),
                           ("588000", "2024-10-18", None), ("589360", "2019-01-02", None), ("159915", "2024-10-09", None),
                           ("510300", "2024-10-09", None), ("159915", "2024-10-09", 0.1501), ("159915", "2024-10-09", 0.15)]:
        etf_limits.append({"symbol": code, "date": d, "etf_today_pct": today,
                           "pct": price_limit_pct(parse_symbol(code), date.fromisoformat(d), today)})
    rounding = [{"x": x, "digits": dg, "output": round_price(x, dg)}
                for x in (2.52 * 1.1, 1.05 * 1.1, 10.005, 3.3333, 2.675, 0.5049999, 7.7 * 0.9)
                for dg in (2, 3)]
    rules = []
    for code, lot in [("600519", None), ("510300", None), ("00005", 400), ("00700", None), ("AAPL", None),
                      ("000300.SH", None), ("159915", None)]:
        r = default_rules(parse_symbol(code), lot)
        rules.append({"symbol": code, "lot_size_arg": lot, "rules": dict(r.__dict__), "describe": r.describe()})
    status = []
    moments = [datetime(2026, 11, 18, h, m, tzinfo=CN_TZ) for h, m in ((9, 0), (9, 30), (10, 0), (11, 30), (12, 0),
                                                                       (13, 0), (14, 59), (15, 0), (16, 30), (23, 0))]
    moments += [datetime(2026, 11, 21, 10, 0, tzinfo=CN_TZ), datetime(2026, 11, 22, 23, 0, tzinfo=CN_TZ)]
    moments += [datetime(2026, 3, 9, 9, 45, tzinfo=US_TZ), datetime(2026, 3, 6, 9, 45, tzinfo=US_TZ),     # 夏令时前后
                datetime(2026, 11, 2, 15, 59, tzinfo=US_TZ), datetime(2026, 7, 1, 16, 0, tzinfo=US_TZ)]
    for moment in moments:
        for market in ("CN", "HK", "US"):
            status.append({"now": moment.isoformat(), "market": market, "status": market_status(market, moment)})
    # 今天的日 K 定下来没有（DAY_BAR_FINAL）、数据还在不在变、选股结果要不要提示"还会变"（含午休）
    day_bars = []
    bar_moments = moments + [datetime(2026, 11, 18, h, m, tzinfo=CN_TZ)
                             for h, m in ((9, 29), (11, 45), (12, 59), (15, 34), (15, 35), (16, 19), (16, 20))]
    bar_moments += [datetime(2026, 11, 18, h, m, tzinfo=US_TZ) for h, m in ((9, 29), (16, 19), (16, 20))]
    for moment in bar_moments:
        for market in ("CN", "HK", "US"):
            day_bars.append({"now": moment.isoformat(), "market": market, "final": day_bar_final(market, moment),
                             "pending": day_bar_pending(market, moment), "moving": prices_moving(market, moment)})
    return {"parse": parsed, "from_tencent": tencent, "price_limit": limits, "price_limit_etf": etf_limits,
            "round_price": rounding, "rules": rules, "market_status": status, "day_bars": day_bars}


def _synthetic(events, n=600, decimals=3, seed=1, start_price=40.0, drift=0.0003):
    """和 tests/test_markets_and_adjust.py 一样造一段行情和「加减法前复权」口径的数据源复权价。"""
    rng = np.random.default_rng(seed)
    raw = np.empty((n, 4))
    price = start_price
    for i in range(n):
        if i in events:
            cash, bonus = events[i]
            price = (price - cash) / (1 + bonus)
        o = price * (1 + rng.normal(0, 0.004))
        c = o * (1 + rng.normal(drift, 0.015))
        hi = max(o, c) * (1 + abs(rng.normal(0, 0.005)))
        lo = min(o, c) * (1 - abs(rng.normal(0, 0.005)))
        raw[i] = np.round([o, hi, lo, c], 2)
        price = raw[i, 3]
    vendor = raw.copy()
    for i in sorted(events):
        cash, bonus = events[i]
        vendor[:i] = (vendor[:i] - cash) / (1 + bonus)
    return raw, np.round(vendor, decimals)


def adjust_cases() -> list[dict]:
    from stockagent.data.adjust import derive_factors
    cases = []

    def add(name, raw, vendor, decimals):
        res = derive_factors(raw, vendor, decimals)
        cases.append({"name": name, "decimals": decimals, "raw": clean(raw.tolist()),
                      "vendor": None if vendor is None else clean(vendor.tolist()),
                      "factor": clean(res.factor.tolist()), "events": res.events, "quality": res.quality,
                      "note": res.note})

    raw, vendor = _synthetic({120: (0.8, 0.0), 300: (0.5, 1.0), 450: (1.2, 0.0), 520: (0.0, 0.3)})
    add("dividends_and_splits", raw, vendor, 3)
    raw, vendor = _synthetic({200: (0.5, 0.0), 300: (1.0, 0.0), 400: (2.0, 0.0), 500: (3.0, 0.0), 560: (3.0, 0.0)},
                             start_price=5.0, seed=3, drift=0.004)
    add("negative_vendor_prices", raw, vendor, 3)
    raw, vendor = _synthetic({200: (0.25, 0.0), 350: (0.0, 3.0), 500: (0.3, 0.0)}, decimals=2, start_price=400.0,
                             seed=5)
    add("two_decimals", raw, vendor, 2)
    raw, vendor = _synthetic({})
    add("no_events", raw, vendor, 3)
    add("no_vendor", raw, None, 3)
    raw, vendor = _synthetic({120: (0.8, 0.0), 300: (0.5, 1.0), 450: (1.2, 0.0)}, seed=7)
    vendor[50, 2] -= 0.02
    vendor[200, 1] += 0.1
    vendor[400, [2, 3]] -= 0.2
    for day in range(210, 236, 2):
        vendor[day, day % 4] += 0.03
    vendor[299, [0, 3]] += 0.05
    vendor[300, 1] -= 0.04
    vendor[301, [2, 3]] += 0.06
    vendor[350:353, :] += 0.15
    add("glitches", raw, vendor, 3)
    raw, vendor = _synthetic({200: (0.05, 0.0), 400: (0.6, 0.0)}, seed=11)
    for day in (195, 198, 202, 205):
        vendor[day, [1, 2]] += 0.03
    add("small_dividend_among_glitches", raw, vendor, 3)
    raw, _ = _synthetic({})
    add("not_piecewise_linear", raw, np.round(raw * np.linspace(0.5, 1.0, len(raw))[:, None], 3), 3)
    raw, vendor = _synthetic({100: (0.3, 0.0), 250: (0.0, 1.0)}, n=300, seed=13)
    vendor[40:70] = np.nan                                                 # 复权价缺了一段
    add("missing_vendor_rows", raw, vendor, 3)
    raw, vendor = _synthetic({100: (0.3, 0.0)}, n=300, seed=17)
    vendor[::3] = np.nan                                                   # 缺得太多：退回未复权
    add("vendor_mostly_missing", raw, vendor, 3)
    raw = np.full((50, 4), 10.0)
    vendor = raw - 0.5
    vendor[:20] -= 0.3
    add("flat_prices", raw, vendor, 3)
    return cases


def indicator_cases() -> list[dict]:
    from stockagent import indicators as ind
    from tests.conftest import make_frame
    cases = []
    rng = np.random.default_rng(42)
    for n in (25, 30, 36, 61, 121, 251, 420):
        close = 50 * np.exp(np.cumsum(rng.normal(0.0004, 0.02, n)))
        open_ = close * (1 + rng.normal(0, 0.004, n))
        high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.006, n)))
        low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.006, n)))
        df = make_frame(close, open_, high, low)
        df["volume"] = rng.uniform(5e5, 5e6, n)
        cases.append({"name": f"random_{n}", "open": open_.tolist(), "high": high.tolist(), "low": low.tolist(),
                      "close": close.tolist(), "volume": df["volume"].tolist(), "snapshot": clean(ind.snapshot(df))})
    flat = np.full(40, 12.0)
    df = make_frame(flat)
    cases.append({"name": "flat_40", "open": flat.tolist(), "high": flat.tolist(), "low": flat.tolist(),
                  "close": flat.tolist(), "volume": df["volume"].tolist(), "snapshot": clean(ind.snapshot(df))})
    up = np.linspace(10, 30, 300)
    df = make_frame(up)
    cases.append({"name": "steady_rise_300", "open": up.tolist(), "high": up.tolist(), "low": up.tolist(),
                  "close": up.tolist(), "volume": df["volume"].tolist(), "snapshot": clean(ind.snapshot(df))})
    return cases


def resample_cases() -> list[dict]:
    from stockagent.data.service import resample
    rng = np.random.default_rng(5)
    dates = pd.bdate_range("2019-12-16", "2021-01-15")                      # 跨过 2020 年的第 53 周
    dates = dates[rng.random(len(dates)) > 0.08]                            # 去掉一些日子当节假日
    n = len(dates)
    close = 20 * np.exp(np.cumsum(rng.normal(0, 0.02, n)))
    df = pd.DataFrame({"date": dates, "open": close * 1.01, "high": close * 1.02, "low": close * 0.98,
                       "close": close, "volume": rng.uniform(1e5, 1e6, n), "raw_close": close / 1.1})
    out = []
    for period in ("day", "week", "month"):
        r = resample(df, period)
        out.append({"period": period, "dates": [d.strftime("%Y-%m-%d") for d in r["date"]],
                    "open": r["open"].tolist(), "high": r["high"].tolist(), "low": r["low"].tolist(),
                    "close": r["close"].tolist(), "volume": r["volume"].tolist(), "raw_close": r["raw_close"].tolist()})
    return [{"dates": [d.strftime("%Y-%m-%d") for d in dates], "open": df["open"].tolist(),
             "high": df["high"].tolist(), "low": df["low"].tolist(), "close": close.tolist(),
             "volume": df["volume"].tolist(), "raw_close": df["raw_close"].tolist(), "results": out}]


def news_cases() -> dict:
    """新闻正文读取：白名单、跳转逐跳检查（不联网，和 tests/test_news.py 的用例一样）。"""
    from stockagent.data import news
    return {"article_targets": [{"url": u, "target": news._article_target(u)} for u in [
        "http://finance.eastmoney.com/a/1.html?from=list", "https://example.com/a/1.html",
        "https://finance.eastmoney.com.evil.example/a/1.html", "https://evil.example/finance.eastmoney.com/a/1.html",
        "http://127.0.0.1:8000/api/status", "file:///etc/passwd", "ftp://finance.eastmoney.com/a/1.html",
        "https://WAP.EastMoney.com:8443/a/2.html?x=1#y", "https://stock.eastmoney.com/a/3.html", "http://[::1"]],
        "clean": [{"input": s, "output": news._clean(s)} for s in [
            "<b>标题</b>&amp;更多", "  多个　空格\n换行  ", "<a href='x'>链接</a>&lt;tag&gt;", "", None,
            "&nbsp;不换行&#12288;全角", "【重要】内容<br/>第二行"]]}


# ------------------------------------------------------------------ 命令 ----

def recorded_path(stage: str) -> Path:
    return FIXTURES / "recorded" / f"{stage}.json"


def expected_path(name: str) -> Path:
    return FIXTURES / "expected" / f"{name}.json"


COMPACT = {"numerics", "adjust", "indicators", "resample", "backtest", "stage2", "rl", "stage3", "tools",
           "screen"}                                   # 几乎全是数字（或者很大），不缩进，省地方


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    compact = path.stem in COMPACT
    text = json.dumps(data, ensure_ascii=False, allow_nan=False, indent=None if compact else 1,
                      separators=(",", ":") if compact else None)
    path.write_text(text + "\n", encoding="utf-8")


def compute_all() -> tuple[dict[str, object], dict]:
    """不联网算出全部期望结果，以及选股用的合成数据源（recorded/screen.json）。"""
    out: dict[str, object] = {
        "numerics": numerics_cases(), "markets": markets_cases(), "adjust": adjust_cases(),
        "indicators": indicator_cases(), "resample": resample_cases(), "news": news_cases(),
    }
    recording = json.loads(recorded_path("stage1").read_text(encoding="utf-8"))
    moment = datetime.fromisoformat(recording["now"])
    replay = Replayer({r["key"]: r for r in recording["responses"]})
    with network(replay), no_waiting(), FrozenClock(moment).active():
        scenarios = run_scenarios(STAGE1_SCENARIOS)
    out["stage1"] = {"now": recording["now"], "scenarios": scenarios, "missing_requests": sorted(set(replay.missing))}
    replay2 = Replayer({r["key"]: r for r in recording["responses"]})
    with network(replay2), no_waiting(), FrozenClock(moment).active():
        scenarios2 = run_scenarios(STAGE2_SCENARIOS)
        out["backtest"] = backtest_cases()
    out["stage2"] = {"now": recording["now"], "scenarios": scenarios2, "missing_requests": sorted(set(replay2.missing))}
    with FrozenClock(moment).active(), offline_runner(rl_frames()["regime"], RL_EVENTS):
        out["stage3"] = {"now": recording["now"], "scenarios": run_scenarios(STAGE3_SCENARIOS)}
    out["rl"] = rl_cases()
    out["ai"] = ai_cases()
    tools_expected = tool_cases()
    if tools_expected is not None:
        out["tools"] = tools_expected
    synthetic, out["screen"] = screen_cases()
    return out, synthetic


def record() -> None:
    from stockagent.data import http
    moment = datetime.now().astimezone().replace(microsecond=0)
    recorder = Recorder(http._session.get)
    with network(recorder), FrozenClock(moment).active():
        run_scenarios(STAGE1_SCENARIOS)
    write_json(recorded_path("stage1"), {"now": moment.isoformat(), "responses": list(recorder.responses.values())})
    print(f"录了 {len(recorder.responses)} 个请求的返回（{moment.isoformat()}）")


def expect() -> None:
    expected, synthetic = compute_all()
    write_json(recorded_path("screen"), synthetic)
    for name, data in expected.items():
        write_json(expected_path(name), data)
    missing = json.loads(expected_path("stage1").read_text(encoding="utf-8"))["missing_requests"]
    if missing:
        print("回放时有这些请求没录到（当作连不上，期望结果里就是连不上的样子）：")
        for key in missing:
            print("  " + key)
    print("期望结果已更新：" + str(FIXTURES / "expected"))


def diff(a, b, path="") -> list[str]:
    """两份 JSON 的差异：浮点数相差不超过 TOLERANCE 算一样。"""
    if isinstance(a, bool) or isinstance(b, bool):
        return [] if a == b else [f"{path}: {a!r} != {b!r}"]
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return [] if abs(a - b) <= TOLERANCE * max(1.0, abs(a), abs(b)) else [f"{path}: {a!r} != {b!r}"]
    if isinstance(a, dict) and isinstance(b, dict):
        out = []
        for k in sorted(set(a) | set(b)):
            if k not in a or k not in b:
                out.append(f"{path}/{k}: 只有一边有")
            else:
                out += diff(a[k], b[k], f"{path}/{k}")
        return out
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return [f"{path}: 长度 {len(a)} != {len(b)}"]
        out = []
        for i, (x, y) in enumerate(zip(a, b)):
            out += diff(x, y, f"{path}[{i}]")
        return out
    return [] if a == b else [f"{path}: {a!r} != {b!r}"]


def check() -> list[str]:
    problems = []
    expected, synthetic = compute_all()
    path = recorded_path("screen")
    if not path.exists():
        problems.append(f"{path.name}：还没有生成")
    elif json.loads(path.read_text(encoding="utf-8")) != json.loads(json.dumps(synthetic, ensure_ascii=False)):
        problems.append(f"recorded/{path.name}：合成的数据源和现在的生成代码对不上，跑 expect")
    for name, data in expected.items():
        path = expected_path(name)
        if not path.exists():
            problems.append(f"{path.name}：还没有生成")
            continue
        stored = json.loads(path.read_text(encoding="utf-8"))
        found = diff(stored, json.loads(json.dumps(data, ensure_ascii=False, allow_nan=False)), name)
        problems += found[:20]
    return problems


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "record":
        record()
        expect()
    elif command == "record-tools":
        record_tools()
        expect()
    elif command == "expect":
        expect()
    elif command == "check":
        found = check()
        print("\n".join(found) if found else "期望结果和现在的 Python 代码一致")
        sys.exit(1 if found else 0)
    else:
        print(__doc__)
        sys.exit(2)
