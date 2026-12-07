"""助手的两个新工具：条件选股、策略信号（不联网，合成的股票池和行情），以及演示模式和提示词里的说法。"""

from __future__ import annotations

import json
import re
import threading
import time

import numpy as np
import pandas as pd
import pytest

from stockagent import screen, tools
from stockagent.backtest.signals import signal_strategies
from stockagent.brain.fake import FakeBrain
from stockagent.brain.prompts import AGENT_DESCRIPTION, SYSTEM_PROMPT
from stockagent.data import service
from stockagent.data.service import Board, History, Members
from stockagent.markets import parse_symbol
from stockagent.store import Store
from stockagent.tools import ToolContext

from .conftest import Recorder, make_frame

BENCH = ("000300.SH", "HSI.HK", "INX.US")


@pytest.fixture
def ctx():
    store = Store(":memory:")
    yield ToolContext(store)
    store.close()


def row(code: str, name: str, **kw) -> dict:
    sym = parse_symbol(code)
    base = dict(symbol=sym.canonical, name=name, market=sym.market, kind=sym.kind, suspended=False, board="主板",
                price=10.0, change_pct=1.0, amplitude_pct=2.0, turnover_pct=1.0, volume_ratio=1.0, pe_ttm=20.0,
                pb=2.0, market_cap=200e8, float_market_cap=150e8, chg_5d_pct=0.0, chg_10d_pct=0.0,
                chg_20d_pct=0.0, chg_60d_pct=0.0, chg_ytd_pct=3.0, chg_52w_pct=0.0, amount=2e8,
                main_net_inflow=0.0, main_net_inflow_5d=0.0, main_net_ratio_pct=0.0)
    base.update(kw)
    return base


@pytest.fixture
def board(monkeypatch):
    rows = [row("600001", "便宜大盘", pe_ttm=8, pb=0.8, market_cap=3000e8),
            row("600002", "小一点", pe_ttm=9, pb=0.9, market_cap=150e8),
            row("600003", "不便宜", pe_ttm=40, pb=5, market_cap=80e8),
            row("600004", "*ST 某某", pe_ttm=5, pb=0.5, market_cap=120e8)]

    def get_board(market, board, min_total=1):
        mine = [r for r in rows if r["market"] == market]
        return Board(market, board, mine, len(mine), time.time(), False)

    def get_quotes(symbols):
        return [{"symbol": str(s), "name": "沪深300", "price": 4000.0, "time": "2026-12-03T15:00:01+08:00"}
                if str(s) in BENCH else {"symbol": str(s), "error": "没有行情"} for s in symbols]

    def get_index_members(index, min_total=1):          # 沪深300 这类指数池的成分股（演示模式选的就是沪深300）
        return Members([r["symbol"] for r in rows if r["market"] == "CN"])

    monkeypatch.setattr(screen.ds, "get_board", get_board)
    monkeypatch.setattr(screen.ds, "get_quotes", get_quotes)
    monkeypatch.setattr(screen.ds, "get_index_members", get_index_members)
    return rows


# ------------------------------------------------------------ 条件选股 ----

def test_screen_tool_runs_a_preset_and_keeps_a_record(ctx, board):
    r = tools.execute("screen_stocks", {"universe": "a_all", "preset": "value"}, ctx)
    assert not r.is_error, r.data
    d = r.data
    assert [i["name"] for i in d["items"]] == ["便宜大盘", "小一点"]               # 按市盈率从低到高，ST 剔除
    first = d["items"][0]
    assert first["市盈率(TTM)(倍)"] == 8 and first["总市值(亿元)"] == 3000.0    # 金额换成亿，和条件的单位一样
    assert d["counts"]["excluded"] == {"ST / *ST 和退市整理": 1} and d["counts"]["matched"] == 2
    assert d["data_time"] == "2026-12-03T15:00:01+08:00" and d["rules"][0].startswith("股票池：全部 A 股")
    assert d["limitations"] and "不是推荐" in d["reminder"]
    saved = ctx.store.get_screen_run(d["run_id"])                                 # 存成了选股记录
    assert saved["title"] == "全部 A 股 · 低估值" and [i["name"] for i in saved["items"]] == ["便宜大盘", "小一点"]
    card = r.card
    assert card["type"] == "screen" and card["id"] == d["run_id"] and "disclaimer" in card
    assert "elapsed_ms" not in card and "market_status" not in card
    assert tools.describe_call("screen_stocks", {"universe": "a_all", "preset": "value"}) == "条件选股：全部 A 股，低估值"


def test_screen_tool_takes_money_conditions_in_yi(ctx, board):
    r = tools.execute("screen_stocks", {"universe": "a_all", "exclude": [], "limit": 10,
                                        "conditions": [{"field": "market_cap", "op": ">=", "value": 120},
                                                       {"field": "pe_ttm", "op": ">", "value": 0}],
                                        "sort": {"field": "market_cap", "direction": "asc"}}, ctx)
    assert not r.is_error, r.data
    assert [i["name"] for i in r.data["items"]] == ["*ST 某某", "小一点", "便宜大盘"]   # 120 亿是 1.2e10 元
    assert "总市值 不低于 120 亿元" in r.data["rules"]
    between = tools.execute("screen_stocks", {"universe": "a_all", "conditions": [
        {"field": "market_cap", "op": "between", "value": [100, 200]}]}, ctx)
    assert [i["name"] for i in between.data["items"]] == ["小一点"]
    assert tools.describe_call("screen_stocks", {"universe": "a_all", "conditions": [{}]}) == "条件选股：全部 A 股，自定义条件"


@pytest.mark.parametrize("args, msg", [
    ({"universe": "a_all", "preset": "value", "conditions": [{"field": "pe_ttm", "op": "<", "value": 9}]}, "只能给一个"),
    ({"universe": "nope", "preset": "value"}, "没有名为"),
    ({"preset": "value"}, "缺少参数 universe"),
    ({"universe": "a_all", "preset": "value", "tech": "x" * 601}, "最多 600"),
    ({"universe": "a_all", "preset": "value", "exclude": "st"}, "exclude 应为数组"),
    ({"universe": "a_all", "preset": "value", "sort": {"field": "pb"}}, "排序是规则的一部分"),
    ({"universe": "a_all", "conditions": [{"field": "pe_ttm", "op": "<", "value": "便宜"}]}, "应为数字"),
    ({"universe": "hk_main", "preset": "momentum"}, "没有的数据"),
])
def test_screen_tool_errors_are_readable(ctx, board, args, msg):
    r = tools.execute("screen_stocks", args, ctx)
    assert r.is_error and msg in r.data["error"]


def test_screen_tool_does_not_save_an_empty_result(ctx, board):
    r = tools.execute("screen_stocks", {"universe": "a_all", "preset": "value", "params": {"pe_max": 1}}, ctx)
    assert not r.is_error and r.data["items"] == [] and r.data["run_id"] is None
    assert ctx.store.list_screen_runs() == []


# ------------------------------------------------------------ 策略信号 ----

def frame(n: int = 900, seed: int = 7) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 50 * np.exp(np.cumsum(rng.normal(0.0004, 0.02, n)))
    df = make_frame(close, close * (1 + rng.normal(0, 0.004, n)), start="2023-01-02")
    df["volume"] = rng.uniform(5e5, 5e6, n)
    return df


@pytest.fixture
def market(monkeypatch):
    df = frame()

    def resolve(s):
        return s if not isinstance(s, str) else parse_symbol(s)

    def get_history(sym, start=None, end=None, warmup_days=0):
        sym = resolve(sym)
        out = df[df["date"] <= pd.Timestamp(end)].reset_index(drop=True) if end is not None else df
        return History(sym, out, "total_return", "", [])

    def get_quotes(symbols):
        return [{"symbol": resolve(s).canonical, "name": f"名{resolve(s).code}", "price": 10.0, "change_pct": 1.5,
                 "lot_size": 100, "time": "2026-12-03T15:00:00+08:00"} for s in symbols]

    monkeypatch.setattr(service, "resolve", resolve)
    monkeypatch.setattr(service, "get_history", get_history)
    monkeypatch.setattr(service, "get_quotes", get_quotes)
    monkeypatch.setattr(service, "get_quote", lambda s: get_quotes([s])[0])
    return df


def test_signal_tool_for_one_stock(ctx, market):
    r = tools.execute("get_strategy_signals", {"symbol": "600000"}, ctx)
    assert not r.is_error, r.data
    d = r.data
    assert d["symbol"] == "600000.SH" and d["as_of_close"] == market["date"].iloc[-1].strftime("%Y-%m-%d")
    assert len(d["strategies"]) == len(signal_strategies()) and all(s["state"] in ("持有", "空仓") or s["state"].startswith("部分持有")
                                             for s in d["strategies"])
    first = d["strategies"][0]
    assert {"since", "bars_since", "last_change", "changed_on_last_bar", "backtest"} <= set(first)
    assert {"return_pct", "buy_hold_return_pct", "max_drawdown_pct", "trades"} <= set(first["backtest"])
    assert any(x.startswith("买入持有") for x in d["not_signalled"]) and any(x.startswith("网格交易") for x in d["not_signalled"])
    assert "策略是纪律，不是预测" in d["reminder"] and "不是买卖建议" in d["reminder"]
    card = r.card
    assert card["type"] == "signals" and "策略是纪律，不是预测" in card["disclaimer"] and "elapsed_ms" not in card
    assert len(card["strategies"]) == len(signal_strategies()) and "text" in card["strategies"][0]
    one = tools.execute("get_strategy_signals", {"symbol": "600000", "strategy": "ma_cross",
                                                 "params": {"fast": 10, "slow": 30}}, ctx)
    assert [s["strategy"] for s in one.data["strategies"]] == ["双均线交叉（10/30日双均线）"]
    assert tools.describe_call("get_strategy_signals", {"symbol": "600000", "strategy": "ma_cross"}) == "查看策略信号：600000，双均线交叉"


def test_signal_tool_for_the_watchlist(ctx, market):
    r = tools.execute("get_strategy_signals", {"watchlist": True, "strategy": "ma_trend"}, ctx)
    assert not r.is_error, r.data
    d = r.data
    assert d["strategy"].startswith("单均线趋势") and len(d["items"]) == len(ctx.store.watchlist())
    index = [i for i in d["items"] if i["symbol"] == "000300.SH"]
    assert index and index[0]["tradable"] is False                                 # 指数只作走势参考
    assert d["counts"]["total"] == len(d["items"]) and "策略是纪律，不是预测" in d["reminder"]
    assert r.card["type"] == "signal_overview" and r.card["strategy"]["name"] == "ma_trend"
    assert tools.describe_call("get_strategy_signals", {"watchlist": True, "strategy": "ma_trend"}) == "查看策略信号：自选股，单均线趋势"


@pytest.mark.parametrize("args, msg", [
    ({"symbol": "600000", "strategy": "grid"}, "基准价"),
    ({"symbol": "600000", "strategy": "buy_hold"}, "买入持有"),
    ({"symbol": "600000", "strategy": "custom"}, "buy_when"),
    ({"symbol": "600000", "strategy": "custom", "params": {"buy_when": "close >", "sell_when": "close < 1"}}, "语法错误"),
    ({"watchlist": True, "strategy": "custom", "params": {"buy_when": "close >", "sell_when": "close < 1"}}, "语法错误"),
    ({"symbol": "600000", "strategy": "nope"}, "没有名为"),
    ({"symbol": "600000", "params": {"fast": 3}}, "要和 strategy 一起给"),
    ({"watchlist": True}, "要指定一个策略"),
    ({}, "缺少参数 symbol"),
])
def test_signal_tool_errors_are_readable(ctx, market, args, msg):
    r = tools.execute("get_strategy_signals", args, ctx)
    assert r.is_error and msg in r.data["error"]


def test_signal_tool_on_an_empty_watchlist(ctx, market):
    for item in ctx.store.watchlist():
        ctx.store.watchlist_remove(item["symbol"])
    r = tools.execute("get_strategy_signals", {"watchlist": True, "strategy": "ma_cross"}, ctx)
    assert r.is_error and "自选股里还没有股票" in r.data["error"]


# ------------------------------------------------------ 工具表和说法 ----

BANNED = ("建议买入", "建议卖出", "目标价", "必涨", "稳赚")


def _no_recommending(text: str) -> None:
    assert not [w for w in BANNED if w in text], text
    assert all(m.start() >= 2 and text[m.start() - 2:m.start()] in ("不是", "不当") for m in re.finditer("推荐", text)), text


def test_tool_table_and_words():
    names = [t.name for t in tools.TOOLS]
    assert len(names) == 16 and {"screen_stocks", "get_strategy_signals"} <= set(names)
    for name in ("screen_stocks", "get_strategy_signals"):
        t = tools.TOOL_MAP[name]
        _no_recommending(t.description)
        json.dumps(t.input_schema)                                                 # 能导出成 JSON
    assert "策略是纪律，不是预测" in tools.TOOL_MAP["get_strategy_signals"].description
    enum = tools.TOOL_MAP["get_strategy_signals"].input_schema["properties"]["strategy"]["enum"]
    assert "grid" not in enum and "buy_hold" not in enum and "custom" in enum
    schema = tools.TOOL_MAP["screen_stocks"].input_schema["properties"]
    assert schema["universe"]["enum"] == list(screen.UNIVERSES) and schema["preset"]["enum"] == list(screen.PRESETS)


def test_prompt_keeps_the_boundary_and_states_the_conclusion():
    assert "## 边界" in SYSTEM_PROMPT and "不要给出买入/持有/卖出评级" in SYSTEM_PROMPT
    assert "screen_stocks" in SYSTEM_PROMPT and "get_strategy_signals" in SYSTEM_PROMPT
    assert "策略是纪律，不是预测" in SYSTEM_PROMPT
    assert "35 种强化学习练法" in SYSTEM_PROMPT and "38 个找规律的检验" in SYSTEM_PROMPT
    added = SYSTEM_PROMPT[SYSTEM_PROMPT.index("用户想按条件找股票"):SYSTEM_PROMPT.index("解读新闻时")]
    _no_recommending(added)                       # 「边界」一节里的「不要给出……目标价」是禁止的话，不查
    assert "条件选股" in AGENT_DESCRIPTION and "策略信号" in AGENT_DESCRIPTION


# ------------------------------------------------------------ 演示模式 ----

def test_demo_brain_has_screen_and_signal_scripts(ctx, board, market):
    brain = FakeBrain(ctx, delay=0)
    rec = Recorder()
    brain.run_turn({"session_id": "s"}, "帮我选股", rec, threading.Event())
    assert [c[2] for c in rec.of("tool_start")] == ["screen_stocks"]
    said = rec.of("message")[0][1]
    assert "不是推荐" in said and "策略是纪律，不是预测" in said
    rec = Recorder()
    brain.run_turn({"session_id": "s"}, "600000 的策略信号", rec, threading.Event())
    assert [(c[2], c[3]) for c in rec.of("tool_start")] == [("get_strategy_signals", {"symbol": "600000"})]
    said = rec.of("message")[0][1]
    assert "截至" in said and "不是买卖建议" in said
