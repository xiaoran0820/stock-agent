"""iPhone 版（Swift）的对照素材：录下数据源的原始返回，用 Python 版算出期望结果，Swift 测试读同一份。

    .venv/bin/python ios/fixtures.py record   联网重录数据源的原始返回，录完接着算期望结果
    .venv/bin/python ios/fixtures.py record-tools  联网重录助手工具要用的原始返回（recorded/stage4.json）
    .venv/bin/python ios/fixtures.py expect   不联网：用录好的返回和现在的 Python 代码算出期望结果
    .venv/bin/python ios/fixtures.py check    不联网：存着的期望结果和现在的 Python 代码还对得上吗

判定办法（docs/ios-swift-plan.md「和电脑版对得上」）：同一份原始数据，Swift 和 Python 的输出逐项一致，
浮点数相差不超过 1e-9。改了 iPhone 版会用到的后端代码，要跑 expect 重新生成期望结果，并在 Swift 版里
做同样的改动；tests/test_ios_fixtures.py 会跑 check，期望结果没跟上时报错。

素材放在 ios/KanpanCore/Tests/KanpanCoreTests/Fixtures/：
- recorded/*.json  数据源的原始返回（按请求地址和参数索引，去掉 req_trace 这类每次都变的参数）
- expected/*.json  Python 版算出的结果：接口的返回（冻结在录制时刻）、数值计算的基础函数、复权、指标、市场规则
"""

from __future__ import annotations

import base64
import contextlib
import json
import math
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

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
        from stockagent import markets, tools
        from stockagent.backtest import runner
        from stockagent.data import service
        from stockagent.server import app as app_module
        saved = (markets.datetime, service.datetime, app_module.datetime, runner.datetime, tools.datetime)
        markets.datetime = service.datetime = app_module.datetime = runner.datetime = tools.datetime = self.cls
        try:
            yield
        finally:
            markets.datetime, service.datetime, app_module.datetime, runner.datetime, tools.datetime = saved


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


def normalize_ids(value):
    """结果记录的编号是随机的、创建时间是当时的：对照时换成固定的占位。Swift 测试做同样的替换。"""
    if isinstance(value, dict):
        return {k: ("<id>" if k == "id" and isinstance(v, str) else 0 if k == "created_at" else normalize_ids(v))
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
    d100 = df["date"].iloc[100].date().isoformat()
    frame = frame_json(df)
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
                         ("ma_cross", {"ma_type": None}), ("kdj", {"buy_below": "inf"})]:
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
                 "close > 1e1 and close < 1e5", "close > .5", "close > 1j"]:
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
             ("get_stock_news", {"symbol": "x" * 100}), ("update_watchlist", {"add": ["茅台"]})]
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


def run_scenarios(scenarios: dict[str, list[tuple]]) -> dict[str, list[dict]]:
    """在全新的服务上跑每个场景，返回 {场景: [{请求, 状态码, 返回}]}。"""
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
                                    "response": normalize_ids(data)})
                out[name] = results
    return out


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
    from stockagent.markets import (CN_TZ, US_TZ, SymbolError, default_rules, from_tencent, market_status,
                                    parse_symbol, price_limit_pct, round_price)
    texts = ["600519", "sh600519", "600519.SS", "000001", "300750.sz", "920819", "430047", "688981", "510300",
             "159915", "700", "00700.HK", "hk00005", "9988.hk", "AAPL", "aapl.us", "usNVDA.OQ", "BABA.N", "BRK.B",
             "BRK.B.N", "USB", "000300.SH", "HSI.HK", "us.DJI", "899050.BJ", "HSTECH.HK", " 600519 ", "sz000001",
             "bj920819", "hkHSI", "SPY.AM", "TCEHY.PS", "brk-b", "500", "12345", "", "贵州茅台", "1234567",
             "A" * 30, "600519.XX.YY", "$$$", "700000", "100000", "us", "usb", "9AAPL"]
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
    return {"parse": parsed, "from_tencent": tencent, "price_limit": limits, "round_price": rounding,
            "rules": rules, "market_status": status}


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


COMPACT = {"numerics", "adjust", "indicators", "resample", "backtest", "stage2", "rl", "stage3", "tools"}      # 几乎全是数字，不缩进，省地方


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    compact = path.stem in COMPACT
    text = json.dumps(data, ensure_ascii=False, allow_nan=False, indent=None if compact else 1,
                      separators=(",", ":") if compact else None)
    path.write_text(text + "\n", encoding="utf-8")


def compute_all() -> dict[str, object]:
    """不联网算出全部期望结果。"""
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
    return out


def record() -> None:
    from stockagent.data import http
    moment = datetime.now().astimezone().replace(microsecond=0)
    recorder = Recorder(http._session.get)
    with network(recorder), FrozenClock(moment).active():
        run_scenarios(STAGE1_SCENARIOS)
    write_json(recorded_path("stage1"), {"now": moment.isoformat(), "responses": list(recorder.responses.values())})
    print(f"录了 {len(recorder.responses)} 个请求的返回（{moment.isoformat()}）")


def expect() -> None:
    for name, data in compute_all().items():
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
    for name, data in compute_all().items():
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
