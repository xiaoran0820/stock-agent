"""研究模块的组合回测：撮合的每个场景都能手算核对（照 tests/test_engine.py 那几个样例），选股、基准、报告的指标手算，
埋进去的信号跑得赢基准，经服务和接口跑一遍。不联网。"""

from __future__ import annotations

from datetime import date

import numpy as np
import pytest

from stockagent.server.research import portfolio as pf
from stockagent.server.research import report, specs
from stockagent.server.research import strategy as st
from stockagent.server.research.common import ResearchError
from stockagent.server.research.synthetic import synthetic_panel
from stockagent.server.research.warehouse import Panel


def make_panel(closes, opens=None, symbols=("600519.SH",), factor=None, lots=None, up_open=None, dn_open=None,
               market="CN") -> Panel:
    close = np.array(closes, dtype=float).reshape(len(closes), -1)
    t, n = close.shape
    opn = close.copy() if opens is None else np.array(opens, dtype=float).reshape(t, n)
    dates = np.array([np.datetime64("2024-01-02") + np.timedelta64(k, "D") for k in range(t)])
    fac = np.ones((t, n)) if factor is None else np.array(factor, dtype=float).reshape(t, n)
    flag = lambda v: np.zeros((t, n), dtype=bool) if v is None else np.array(v, dtype=bool).reshape(t, n)
    lot = np.array(lots if lots is not None else [100 if market == "CN" else 1] * n)
    return Panel("t", market, list(symbols), list(symbols), lot, dates, opn, np.fmax(opn, close), np.fmin(opn, close),
                 close, np.full((t, n), 1e6), fac, flag(up_open), flag(dn_open), np.zeros((t, n), dtype=bool),
                 np.zeros((t, n), dtype=bool), [], "v")


def run(panel, decisions, capital=100_000.0, slippage=0.0, multiple=1.0, execution="next_open", i0=0):
    cfg = pf.Config(capital=capital, execution=execution, slippage=slippage, cost_multiple=multiple)
    return pf.run(panel, {k: np.array(v, dtype=float) for k, v in decisions.items()}, cfg, i0, len(panel.dates) - 1)


def fills(res):
    return [(o["date"], o["symbol"], o["side"], round(o["price"], 4), o["shares"], round(o["fee"], 2), o["reason"])
            for o in res.orders]


# ---------------------------------------------------------------- 撮合 ----

def test_two_stocks_half_each_by_hand():
    # 不计成本（成本倍数 0），美股一股一手。第 0 天收盘定各 50%，第 1 天开盘成交：
    # A 500 / 10.5 → 47 股（493.5），B 500 / 20 → 25 股（500），剩现金 6.5
    p = make_panel([[10, 20], [11, 20], [12, 22], [11, 21], [13, 20]],
                   opens=[[10, 20], [10.5, 20], [11.5, 21], [12, 22], [11.5, 21]], symbols=("A.US", "B.US"), market="US")
    res = run(p, {0: [0.5, 0.5]}, capital=1000, multiple=0)
    assert [(o["symbol"], o["shares"], o["amount"]) for o in res.orders] == [("A.US", 47, 493.5), ("B.US", 25, 500.0)]
    np.testing.assert_allclose(res.equity, [1000, 1023.5, 1120.5, 1048.5, 1117.5])
    np.testing.assert_allclose(res.cash[1:], 6.5)
    assert list(res.holdings) == [0, 2, 2, 2, 2]


def test_a_share_fees_lots_and_stamp_duty():
    # 和 tests/test_engine.py 同一个例子：1 万股连费用 100,026 元买不起，降到 9900 股：佣金 24.75 + 过户费 0.99；
    # 卖出：佣金 24.75 + 印花税 49.5 + 过户费 0.99
    p = make_panel([10, 10, 10, 10])
    res = run(p, {0: [1.0], 2: [0.0]})
    buy, sell = res.orders
    assert (buy["shares"], round(buy["fee"], 2)) == (9900, 25.74)
    assert (sell["shares"], round(sell["fee"], 2)) == (9900, 75.24)
    c = res.costs
    assert round(c["commission"], 2) == 49.5 and round(c["duty"], 2) == 49.5 and round(c["other"], 2) == 1.98
    assert res.equity[-1] == pytest.approx(99_899.02)
    assert len(res.trades) == 1 and res.trades[0]["pnl"] == pytest.approx(-100.98) and not res.trades[0]["open"]


def test_minimum_commission_applies():
    p = make_panel([10, 10, 10])
    res = run(p, {0: [1.0]}, capital=10_000)
    assert (res.orders[0]["shares"], round(res.orders[0]["fee"], 2)) == (900, 5.09)        # 佣金不足 5 元按 5 元


def test_slippage_moves_fill_prices_against_you():
    p = make_panel([10, 10, 10, 10])
    res = run(p, {0: [1.0], 2: [0.0]}, slippage=0.01)
    assert [round(o["price"], 4) for o in res.orders] == [10.1, 9.9]
    # 滑点的成本 = 0.1 × 股数（两边）
    shares = res.orders[0]["shares"]
    assert res.costs["slippage"] == pytest.approx(0.1 * shares * 2)
    doubled = run(p, {0: [1.0], 2: [0.0]}, slippage=0.01, multiple=2)
    assert [round(o["price"], 4) for o in doubled.orders] == [10.2, 9.8]


def test_limit_up_blocks_buy_and_it_is_retried():
    p = make_panel([10, 11, 11.5, 12], up_open=[False, True, False, False])
    res = run(p, {0: [1.0]})
    assert res.blocked["limit_up"] == 1
    assert [(d, side, reason) for d, _, side, _, _, _, reason in fills(res)] == [("2024-01-04", "buy", "补单")]


def test_limit_down_blocks_sell_and_it_is_retried():
    p = make_panel([10, 10, 9, 8.1, 8], dn_open=[False, False, False, True, False])
    res = run(p, {0: [1.0], 2: [0.0]})
    assert res.blocked["limit_down"] == 1
    assert [(d, side, reason) for d, _, side, _, _, _, reason in fills(res)] == [
        ("2024-01-03", "buy", "调仓"), ("2024-01-06", "sell", "补单")]


def test_suspended_stock_waits_and_is_valued_at_last_close():
    nan = np.nan
    p = make_panel([[10, 20], [10, nan], [10, 21], [10, 22]], symbols=("600000.SH", "600036.SH"))
    res = run(p, {0: [0.5, 0.5]}, capital=100_000, multiple=0)
    assert res.blocked["suspended"] == 1
    assert [(d, s, reason) for d, s, _, _, _, _, reason in fills(res)] == [
        ("2024-01-03", "600000.SH", "调仓"), ("2024-01-04", "600036.SH", "补单")]
    # 第 2 天：A 5000 股 × 10；B 买 2300 股 × 21（5 万 / 21 = 2380.95，按手取整），现金 100000 − 50000 − 48300
    assert res.equity[2] == pytest.approx(100_000)
    assert res.orders[1]["shares"] == 2300 and res.cash[2] == pytest.approx(1_700)
    assert res.equity[3] == pytest.approx(100_000 + 2300 * 1)


def test_lot_rounding_uses_real_share_price():
    # 复权因子 0.5：复权价 5 元对应当时真实股价 10 元，一手 100 股要 1000 元；持有 200 个复权单位
    p = make_panel([5, 5, 6], factor=[0.5, 0.5, 0.5])
    res = run(p, {0: [1.0]}, capital=1_050)
    o = res.orders[0]
    assert (o["shares"], o["raw_price"], o["amount"]) == (100, 10.0, 1000.0)
    assert res.equity[-1] == pytest.approx(1_050 - 1000 - o["fee"] + 200 * 6)


def test_sells_first_then_buys_with_the_proceeds():
    p = make_panel([[10, 20]] * 4, symbols=("A.US", "B.US"), market="US")
    res = run(p, {0: [1.0, 0.0], 1: [0.0, 1.0]}, capital=1000, multiple=0)
    assert [(d, s, side, sh) for d, s, side, _, sh, _, _ in fills(res)] == [
        ("2024-01-03", "A.US", "buy", 100), ("2024-01-04", "A.US", "sell", 100), ("2024-01-04", "B.US", "buy", 50)]
    assert [t["reason"] for t in res.trades] == ["调出", "期末持仓"]


def test_small_adjustments_are_skipped():
    # 第 0 天各 50%，第 1 天想调成 50.05% / 49.95%：差 0.05%，不到 0.1%，不动
    p = make_panel([[10, 10]] * 4, symbols=("A.US", "B.US"), market="US")
    res = run(p, {0: [0.5, 0.5], 1: [0.5005, 0.4995]}, capital=10_000, multiple=0)
    assert len(res.orders) == 2


def test_close_execution_trades_the_same_day():
    p = make_panel([10, 11, 12, 13], symbols=("A.US",), market="US")
    res = run(p, {1: [1.0], 2: [0.0]}, capital=1100, multiple=0, execution="close")
    assert [(d, side, price) for d, _, side, price, _, _, _ in fills(res)] == [("2024-01-03", "buy", 11.0),
                                                                              ("2024-01-04", "sell", 12.0)]
    np.testing.assert_allclose(res.equity, [1100, 1100, 1200, 1200])


# ---------------------------------------------------------------- 选股、基准 ----

def test_select_keeps_holdings_within_the_buffer():
    row = np.array([5, 4, 3, 2, 1, np.nan])
    held = np.array([False, False, False, True, False, False])
    assert pf.select(row, held, hold=2, keep=4).tolist() == [0, 3]      # 第 4 名还在前 4 名里，留下
    assert pf.select(row, held, hold=2, keep=2).tolist() == [0, 1]      # 掉出前 2 名，换掉
    assert pf.select(row, np.zeros(6, dtype=bool), hold=10, keep=10).tolist() == [0, 1, 2, 3, 4]   # 没值的不选


def test_frictionless_benchmarks_by_hand():
    p = make_panel([[10, 20], [11, 20], [12, 22], [11, 21], [13, 20]],
                   opens=[[10, 20], [10.5, 20], [11.5, 21], [12, 22], [11.5, 21]], symbols=("A.US", "B.US"), market="US")
    hold = pf.frictionless(p, [1, 3], 0, 4, "next_open", rebalance=False)
    a, b = p.close[:, 0], p.close[:, 1]
    np.testing.assert_allclose(hold, np.r_[1.0, 0.5 * a[1:] / 10.5 + 0.5 * b[1:] / 20])
    ew = pf.frictionless(p, [1, 3], 0, 4, "next_open", rebalance=True)
    v3 = 0.5 * 12 / 10.5 + 0.5 * 22 / 20                               # 第 3 天开盘的总值，重新分平
    np.testing.assert_allclose(ew[3:], [v3 / 2 * (11 / 12 + 21 / 22), v3 / 2 * (13 / 12 + 20 / 22)])


# ---------------------------------------------------------------- 报告 ----

def test_curve_stats_and_drawdowns_by_hand():
    dates = ["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05"]
    s = report.curve_stats(np.array([100, 110, 99, 121.0]), dates, 252)
    assert s["total_return"] == 0.21 and s["max_drawdown"] == -0.1
    assert (s["max_drawdown_peak"], s["max_drawdown_trough"], s["max_drawdown_recovered"]) == tuple(dates[1:])
    assert s["annual_return"] is None                                   # 不到三个月不年化
    worst = report.worst_drawdowns(np.array([1, 1.1, 0.99, 1.21, 1.0, 1.3]))
    assert [(a, b, c) for a, b, c, _ in worst] == [(3, 4, 5), (1, 2, 3)]
    assert worst[0][3] == pytest.approx(1.0 / 1.21 - 1)


def test_monthly_and_yearly_returns_by_hand():
    dates = ["2023-12-28", "2023-12-29", "2024-01-02", "2024-01-31", "2024-02-01"]
    eq = np.array([100, 110, 121, 133.1, 119.79])
    out = report.periods(dates, {"strategy": eq, "buy_hold": np.array([100, 100, 90, 99, 99.0])})
    m23, m24 = out["monthly"]
    assert m23["months"][11] == 0.1 and m24["months"][:2] == [0.21, -0.1]
    assert [(y["year"], y["strategy"], y["buy_hold"]) for y in out["yearly"]] == [(2023, 0.1, 0.0), (2024, 0.089, -0.01)]


def test_trade_stats_and_top_five_share():
    trades = [{"symbol": "A", "entry_date": "", "exit_date": "", "days": d, "shares": 1.0, "entry_price": 1.0,
               "exit_price": 1.0, "cost": 100.0, "pnl": p, "return": p / 100, "reason": "调出", "open": False}
              for d, p in [(5, 100.0), (3, -50.0), (2, -20.0), (4, 30.0), (1, 5.0), (1, 5.0), (1, 10.0)]]
    s = report.trades_section(trades)["stats"]
    assert (s["count"], s["win_rate"], s["profit_factor"]) == (7, round(5 / 7, 3), round(150 / 70, 3))
    assert s["top5_share"] == round((100 + 30 + 10 + 5 + 5) / 80, 3)


# ---------------------------------------------------------------- 整条路 ----

def _bt_spec(**kw) -> dict:
    body = {"pool": "p", "signal": {"kind": "factor", "formula": "close"}, "hold": 8, "rebalance": 5,
            "slippage_bps": 5}
    body.update(kw)
    return specs.backtest_spec(body)


def test_planted_signal_beats_the_benchmarks_and_report_is_complete():
    panel, planted = synthetic_panel(40, date(2016, 1, 1), date(2019, 12, 31), signal=0.004, horizon=5, seed=21)
    out = st.run(panel, planted, 0, _bt_spec())
    s = out["summary"]
    assert s["strategy"]["total_return"] > s["equal_weight"]["total_return"] + 0.2
    assert set(out) >= {"summary", "equity", "periods", "rolling", "exposure", "trades", "orders", "instruments",
                        "costs", "crisis", "settings", "notes"}
    assert out["equity"]["strategy"][0] == 1.0 and len(out["equity"]["dates"]) == len(out["equity"]["buy_hold"])
    assert out["costs"]["total"] > 0 and out["costs"]["capacity"]["orders"] == out["orders"]["count"]
    assert out["settings"]["rules"] and out["crisis"]
    assert abs(sum(i["pnl"] for i in out["instruments"]) - (out["summary"]["strategy"]["final_equity"] - 1e6)) < 1.0
    assert any("策略是纪律" in n for n in out["notes"])
    noise = np.random.default_rng(1).normal(size=planted.shape)
    plain = st.run(panel, noise, 0, _bt_spec())
    assert plain["summary"]["strategy"]["total_return"] < s["strategy"]["total_return"] - 0.2


def test_backtest_spec_refusals_and_keys():
    s = _bt_spec()
    assert s["keep"] == 8 and s["weighting"] == "equal" and s["signal"]["pool"] == "p"
    assert "horizon" not in s["signal"] and "groups" not in s["signal"]
    for body, words in [({"signal": None}, "要给打分"), ({"hold": 0}, "持有只数"), ({"keep": 3}, "留下的名次"),
                        ({"weighting": "magic"}, "权重办法"), ({"capital": 10}, "初始资金")]:
        with pytest.raises(ResearchError, match=words):
            _bt_spec(**body)
    # 换参数还是同一个策略（试了几组要算在一起），换公式就是另一个
    assert specs.strategy_key(_bt_spec(hold=10)) == specs.strategy_key(_bt_spec())
    assert specs.spec_key(_bt_spec(hold=10)) != specs.spec_key(_bt_spec())
    assert specs.strategy_key(_bt_spec(signal={"formula": "-close"})) != specs.strategy_key(_bt_spec())


def test_backtest_job_routes_and_export(tmp_path):
    """经接口走一遍：下载、回测、看任务、导出；同一个策略换参数再跑，试过的组数变成 2。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from stockagent.config import Settings
    from stockagent.server import registry

    from .test_research_warehouse import FakeSource
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path, agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=False)
    app = FastAPI()
    registry.register_all(registry.Deps(app=app, settings=settings, store=None, ctx=None, profiles=None, brain=None,
                                        chat=None), [("research", "量化研究", "stockagent.server.research")])
    r = app.state.research
    r.warehouse.fetch, r.warehouse.pause, r.warehouse.retry_waits = FakeSource(), 0.0, (0.0,)
    r.warehouse.quotes = lambda syms: {}
    with TestClient(app) as client:
        codes = [f"{600000 + k:06d}" for k in range(10)]
        out = client.post("/api/research/pools/download", json={"symbols": codes, "start": "2017-01-01"}).json()
        assert r.jobs.get(out["job"]["id"]).wait(20)
        pool = out["pool"]["id"]
        body = {"pool": pool, "signal": {"kind": "factor", "formula": "-pct_change(close, {n})", "params": {"n": 20}},
                "hold": 3, "rebalance": 10}
        jid = client.post("/api/research/backtest/run", json={"spec": body}).json()["job"]["id"]
        assert r.jobs.get(jid).wait(60)
        view = client.get(f"/api/research/jobs/{jid}").json()
        assert view["state"] == "done", view
        res = view["result"]
        assert res["tries"] == 1 and res["summary"]["strategy"]["rebalances"] > 50
        assert res["holdout"] == {"set": False} and res["spec"]["hold"] == 3
        jid2 = client.post("/api/research/backtest/run", json={"spec": dict(body, hold=4)}).json()["job"]["id"]
        assert r.jobs.get(jid2).wait(60) and r.jobs.get(jid2).result["tries"] == 2
        csv = client.get(f"/api/research/jobs/{jid}/export", params={"part": "orders"})
        assert csv.status_code == 200 and csv.text.splitlines()[0].startswith("date,symbol,side")
        eq = client.get(f"/api/research/jobs/{jid}/export", params={"part": "equity"}).text
        assert eq.splitlines()[0] == "date,strategy,buy_hold,equal_weight"
        assert client.get(f"/api/research/jobs/{jid}/export", params={"part": "secrets"}).status_code == 400
        bad = client.post("/api/research/backtest/run", json={"spec": dict(body, hold=0)})
        assert bad.status_code == 400 and "持有只数" in bad.json()["detail"]
