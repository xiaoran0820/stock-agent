"""网页后端：访问控制、接口校验、对话流程（不联网，用桩替身代替大模型和行情源）。"""

import json
import os
import threading
import time

import pytest
from fastapi.testclient import TestClient

from stockagent.brain import direct
from stockagent.brain.direct import NOT_CONNECTED
from stockagent.config import Settings
from stockagent.data.http import DataError
from stockagent.data.service import History
from stockagent.markets import parse_symbol
from stockagent.server import app as app_module
from stockagent.server.app import create_app
from stockagent.tools import ToolResult

from .fake_llm import GOOD_KEY, M1, M2, FakeLLM

CSRF = {"X-Requested-With": "stockagent"}
TEST_PASSWORD = "only-for-tests-7f3a"        # 测试专用口令，不是任何真实凭据


class StubBrain:
    """可控的"大脑"：先调一个工具、流式输出两段文字，然后等放行。"""

    def __init__(self) -> None:
        self.gate = threading.Event()
        self.gate.set()
        self.interrupted: list[str] = []
        self.forgotten: list[str] = []
        self.seen: list[tuple[str, str]] = []

    def run_turn(self, conversation, text, sink, stop) -> None:
        self.seen.append((conversation["id"], text))
        if not conversation.get("session_id"):
            sink.session("sess-stub-1")
        if text == "boom":
            raise RuntimeError("unexpected")
        sink.tool_start("t1", "get_quotes", {"symbols": ["600519"]})
        sink.tool_end("t1", ToolResult({"quotes": []}, {"type": "quotes", "items": []}))
        sink.tool_start("t2", "get_stock_news", {"symbol": "nope"})
        sink.tool_end("t2", ToolResult({"error": "没有找到这只股票"}, is_error=True))
        sink.delta("你好")
        sink.delta("，世界")
        self.gate.wait(5)
        if stop.is_set():
            sink.notice("已停止。")
            return
        sink.message("你好，世界")
        sink.usage(120, 8)

    def interrupt(self, conversation) -> None:
        self.interrupted.append(conversation["id"])
        self.gate.set()

    def forget(self, conversation) -> None:
        self.forgotten.append(conversation["id"])


@pytest.fixture
def env(tmp_path, monkeypatch, random_frame):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path / "no-anthropic-profile"))
    sym = parse_symbol("600000")
    quote = {"symbol": "600000.SH", "name": "测试股份", "market": "CN", "kind": "stock", "price": 10.5,
             "change": 0.1, "change_pct": 0.96, "currency": "CNY", "lot_size": 100, "time": "2026-11-20T15:00:00+08:00"}
    hist = History(sym, random_frame, "total_return", "", [])
    for target in (app_module.ds, app_module.runner.ds):
        monkeypatch.setattr(target, "resolve", lambda s: sym)
        monkeypatch.setattr(target, "get_quote", lambda s: dict(quote))
        monkeypatch.setattr(target, "get_quotes", lambda symbols: [dict(quote, symbol=str(s)) for s in symbols])
        monkeypatch.setattr(target, "get_history", lambda *a, **k: hist)

    made = []

    def make(password: str = "", client_host: str = "127.0.0.1", brain=None, real_brain: bool = False,
             address: str = "http://localhost:8000"):
        settings = Settings(host="0.0.0.0" if password else "127.0.0.1", port=8000, app_password=password,
                            data_dir=tmp_path / f"data{len(made)}", agent_id="", environment_id="",
                            session_budget_usd=2.0, workspace="default", fake_brain=False)
        brain = None if real_brain else brain or StubBrain()      # real_brain：用应用自己按设置选出来的后端
        client = TestClient(create_app(settings, brain=brain), base_url=address, client=(client_host, 50000))
        client.brain, client.data_dir = brain, settings.data_dir
        made.append(client)
        return client

    yield make
    for c in made:
        c.close()


def wait_idle(client, cid, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        view = client.get(f"/api/conversations/{cid}").json()
        if not view["turn"]["active"]:
            return view
        time.sleep(0.02)
    raise AssertionError("这一轮对话没有按时结束")


def sse_events(response):
    return [json.loads(line[6:]) for line in response.iter_lines() if line.startswith("data: ")]


# ------------------------------------------------------------------ 基础 ----

def test_frontend_is_served_with_security_headers(env):
    client = env()
    page = client.get("/")
    assert page.status_code == 200 and "<title>QPan金融终端</title>" in page.text
    assert "script-src 'self'" in page.headers["content-security-policy"]
    assert page.headers["x-content-type-options"] == "nosniff"
    assert page.headers["x-frame-options"] == "DENY"
    assert client.get("/js/main.js").status_code == 200
    manifest = client.get("/manifest.webmanifest").json()
    assert (manifest["name"], manifest["short_name"]) == ("QPan金融终端", "QPan")   # 主屏幕上地方小，用简称
    missing = client.get("/api/does-not-exist")
    assert missing.status_code == 404 and missing.json() == {"error": "接口不存在"}


def test_local_use_without_password(env):
    client = env()
    status = client.get("/api/status").json()
    assert status["auth_required"] is False and status["authenticated"] is True
    assert status["agent"] == {"ready": False, "mode": "off", "missing": ["api"], "ignored_env": []}   # 默认不接模型
    assert client.get("/api/watchlist").status_code == 200


def test_pages_on_other_sites_cannot_pose_as_local(env):
    # DNS 重绑定：恶意网页把自己的域名解析到 127.0.0.1，请求确实来自本机，但 Host 是它的域名
    client = env(address="http://evil.example:8000")
    resp = client.get("/api/watchlist")
    assert resp.status_code == 403 and "本机地址" in resp.json()["error"]
    status = client.get("/api/status").json()
    assert status["authenticated"] is False and "agent" not in status
    assert client.put("/api/ai", json={"provider": "deepseek", "model": "m", "api_key": "k"}, headers=CSRF).status_code == 403
    assert env(address="http://127.0.0.1:8000").get("/api/watchlist").status_code == 200


def test_other_devices_are_refused_until_a_password_is_set(env):
    client = env(client_host="192.168.1.23")
    resp = client.get("/api/watchlist")
    assert resp.status_code == 403 and "STOCKAGENT_PASSWORD" in resp.json()["error"]
    assert client.get("/api/status").json()["authenticated"] is False
    assert client.get("/").status_code == 200           # 静态页面本身不含数据，可以打开（会看到登录/提示）


def test_writes_require_the_custom_header(env):
    client = env()
    assert client.post("/api/conversations").status_code == 403           # 跨站表单伪造不了这个请求头
    assert client.post("/api/conversations", headers=CSRF).status_code == 200
    assert client.delete("/api/watchlist/600519").status_code == 403


def test_password_login_and_lockout(env):
    client = env(password=TEST_PASSWORD, client_host="192.168.1.23")
    assert client.get("/api/watchlist").status_code == 401
    status = client.get("/api/status").json()
    assert status == {"version": status["version"], "auth_required": True, "authenticated": False}   # 未登录不透露配置状态

    assert client.post("/api/login", json={"password": "wrong"}).status_code == 403                 # 缺请求头
    bad = client.post("/api/login", json={"password": "wrong"}, headers=CSRF)
    assert bad.status_code == 401 and bad.json()["error"] == "口令不正确"

    ok = client.post("/api/login", json={"password": TEST_PASSWORD}, headers=CSRF)
    assert ok.status_code == 200
    cookie = ok.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie
    assert client.get("/api/watchlist").status_code == 200
    assert client.get("/api/status").json()["authenticated"] is True

    client.post("/api/logout", headers=CSRF)
    client.cookies.clear()
    assert client.get("/api/watchlist").status_code == 401

    for _ in range(5):
        client.post("/api/login", json={"password": "guess"}, headers=CSRF)
    locked = client.post("/api/login", json={"password": TEST_PASSWORD}, headers=CSRF)               # 连续输错后暂时锁定
    assert locked.status_code == 401 and "尝试次数过多" in locked.json()["error"]


def test_forged_cookie_is_rejected(env):
    client = env(password=TEST_PASSWORD)
    client.cookies.set("sa_session", "eyJ2IjoxfQ.forged.signature")
    assert client.get("/api/watchlist").status_code == 401


# ------------------------------------------------------------ 自选与回测 ----

def test_watchlist_add_and_remove(env):
    client = env()
    before = client.get("/api/watchlist").json()["items"]
    assert [i["symbol"] for i in before][:2] == ["000300.SH", "600519.SH"]               # 首次启动带一份示例自选
    added = client.post("/api/watchlist", json={"symbol": "测试股份"}, headers=CSRF).json()["items"]
    assert added[-1]["symbol"] == "600000.SH" and added[-1]["quote"]["price"] == 10.5
    assert len(client.post("/api/watchlist", json={"symbol": "600000"}, headers=CSRF).json()["items"]) == len(added)
    removed = client.delete("/api/watchlist/600000.SH", headers=CSRF).json()["items"]
    assert len(removed) == len(before)


def test_backtest_api_saves_results(env, random_frame):
    client = env()
    start = random_frame["date"].iloc[100].date().isoformat()
    resp = client.post("/api/backtest", json={"symbol": "600000", "strategy": "ma_cross", "start": start}, headers=CSRF)
    assert resp.status_code == 200
    data = resp.json()
    assert data["type"] == "backtest" and data["name"] == "测试股份" and len(data["series"]["dates"]) == 320
    saved = client.get(f"/api/artifacts/{data['id']}").json()
    assert saved["artifact_kind"] == "backtest" and saved["kind"] == "stock" and saved["metrics"] == data["metrics"]
    assert client.get("/api/artifacts").json()["items"][0]["title"] == "测试股份 5/20日双均线"

    cmp = client.post("/api/backtest/compare", headers=CSRF,
                      json={"symbols": ["600000"], "variants": [{"strategy": "buy_hold"}, {"strategy": "macd"}], "start": start})
    assert cmp.status_code == 200 and len(cmp.json()["rows"]) == 2
    opt = client.post("/api/backtest/optimize", headers=CSRF,
                      json={"symbol": "600000", "strategy": "ma_trend", "grid": {"period": [10, 20, 60]}, "start": start})
    assert opt.status_code == 200 and opt.json()["tested"] >= 1


def test_rl_api_trains_and_saves_the_result(env, random_frame):
    client = env()
    presets = client.get("/api/strategies").json()["rl_presets"]
    assert [p["id"] for p in presets] == ["steady", "calm", "cyber", "champion", "realized", "free", "scared"]
    assert [p["id"] for p in presets if p["default"]] == ["steady"]
    resp = client.post("/api/backtest/rl", headers=CSRF,
                       json={"symbol": "600000", "preset": "free", "episodes": 20, "monkeys": 1, "train_ratio": 0.7})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["type"] == "rl" and data["preset"]["id"] == "free" and data["test"]["type"] == "backtest"
    assert data["train_period"]["bars"] + data["test_period"]["bars"] == len(random_frame)    # 默认取 10 年，数据只有这么多
    saved = client.get(f"/api/artifacts/{data['id']}").json()
    assert saved["artifact_kind"] == "rl" and saved["vote"] == data["vote"]
    assert client.get("/api/artifacts").json()["items"][0]["title"] == "测试股份 强化学习·不计交易成本"

    bad = client.post("/api/backtest/rl", json={"symbol": "600000", "preset": "nope"}, headers=CSRF)
    assert bad.status_code == 400 and "训练方案" in bad.json()["error"]
    short = client.post("/api/backtest/rl", headers=CSRF,
                        json={"symbol": "600000", "start": random_frame["date"].iloc[200].date().isoformat()})
    assert short.status_code == 400 and "区间太短" in short.json()["error"]
    assert client.post("/api/backtest/rl", json={"symbol": "600000"}).status_code == 403      # 缺防伪造请求头


def test_rl_api_accepts_custom_rewards(env, random_frame):
    client = env()
    custom = client.get("/api/strategies").json()["rl_custom"]
    assert custom["id"] == "custom" and [k["key"] for k in custom["knobs"]][:2] == ["sharpe", "loss_mult"]
    assert custom["knobs"][0]["choices"] == [[0.0, "账户涨跌"], [1.0, "夏普比率的变化"]]
    resp = client.post("/api/backtest/rl", headers=CSRF, json={
        "symbol": "600000", "preset": "custom", "episodes": 20, "monkeys": 1,
        "reward": {"loss_mult": 1.1, "cost_mult": 3}})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["preset"]["reward"]["loss_mult"] == 1.1 and data["params"]["reward"]["cost_mult"] == 3
    assert "3 倍的手续费" in data["preset"]["summary"]
    assert client.get(f"/api/artifacts/{data['id']}").json()["params"]["reward"] == data["params"]["reward"]
    bad = client.post("/api/backtest/rl", headers=CSRF,
                      json={"symbol": "600000", "preset": "custom", "reward": {"risk": "很多"}})
    assert bad.status_code == 400 and "波动惩罚" in bad.json()["error"]


def test_backtest_api_reports_readable_errors(env):
    client = env()
    bad = client.post("/api/backtest", json={"symbol": "600000", "strategy": "nope"}, headers=CSRF)
    assert bad.status_code == 400 and "没有名为" in bad.json()["error"]
    invalid = client.post("/api/backtest", json={"strategy": "ma_cross"}, headers=CSRF)
    assert invalid.status_code == 422 and "symbol" in invalid.json()["error"]
    assert client.get("/api/artifacts/unknown").status_code == 404
    assert len(client.get("/api/strategies").json()["strategies"]) >= 10


@pytest.mark.parametrize("params", ['{"fast": 1e300}', '{"fast": "inf"}', '{"slow": 1e999}', '{"fast": 1' + "0" * 400 + '}',
                                    '{"buy_when": "close > ' + "9" * 400 + '", "sell_when": "close < 1"}'])
def test_backtest_rejects_numbers_too_big_with_a_readable_400(env, params):
    """A6：超大的数、inf，以前抛出没接住的 OverflowError / TypeError，回 500。"""
    client = env()
    strategy = "custom" if "buy_when" in params else "ma_cross"
    body = '{"symbol": "600000", "strategy": "%s", "params": %s}' % (strategy, params)
    resp = client.post("/api/backtest", content=body, headers={**CSRF, "Content-Type": "application/json"})
    assert resp.status_code == 400 and resp.json()["error"]


def test_history_endpoint_shapes_bars_for_charts(env):
    client = env()
    data = client.get("/api/history", params={"symbol": "600000", "count": 60}).json()
    assert len(data["bars"]) == 60 and len(data["bars"][0]) == 6 and data["quality"] == "total_return"
    weekly = client.get("/api/history", params={"symbol": "600000", "period": "week", "count": 20}).json()
    assert len(weekly["bars"]) == 20
    assert client.get("/api/history", params={"symbol": "600000", "period": "hour"}).status_code == 400



# ------------------------------------------------------------------ 选股 ----

def _board_rows():
    base = dict(market="CN", kind="stock", suspended=False, board="主板", price=10.0, change=0.1, change_pct=1.0,
                turnover_pct=1.0, volume_ratio=1.0, float_market_cap=150e8, chg_5d_pct=0.0, chg_20d_pct=0.0,
                chg_60d_pct=0.0, volume=1e7, amount=2e8, main_net_ratio_pct=0.0)
    return [dict(base, symbol="600001.SH", name="便宜大盘", pe_ttm=8.0, pb=0.8, market_cap=3000e8),
            dict(base, symbol="600002.SH", name="不便宜", pe_ttm=40.0, pb=4.0, market_cap=800e8),
            dict(base, symbol="600003.SH", name="ST便宜", pe_ttm=5.0, pb=0.5, market_cap=200e8)]


@pytest.fixture
def board(monkeypatch):
    from stockagent.data.service import Board
    state = {"error": None}

    def get_board(market, board_id, min_total=1):
        if state["error"]:
            raise state["error"]
        rows = _board_rows() if market == "CN" else []
        return Board(market, board_id, rows, len(rows), time.time(), False)
    monkeypatch.setattr(app_module.screen_mod.ds, "get_board", get_board)
    return state


def test_screen_meta_and_the_features_flag(env):
    client = env()
    meta = client.get("/api/screen/meta").json()
    assert {u["id"] for u in meta["universes"]} >= {"hs300", "a_all", "hk_main", "watchlist"}
    assert len(meta["presets"]) == 8 and "不是投资建议" in meta["disclaimer"]
    assert "screen" in client.get("/api/status").json()["features"]
    outsider = env(client_host="192.168.1.23")                  # 没登录的看不到，也拿不到说明
    assert "features" not in outsider.get("/api/status").json()
    assert outsider.get("/api/screen/meta").status_code == 403


def test_screen_runs_a_preset_on_the_board(env, board):
    client = env()
    resp = client.post("/api/screen", json={"universe": "a_all", "preset": "value"}, headers=CSRF)
    assert resp.status_code == 200
    out = resp.json()
    assert [i["name"] for i in out["items"]] == ["便宜大盘"]                 # ST 默认剔除，不便宜的不符合
    assert out["counts"]["excluded"] == {"st": 1} and out["counts"]["matched"] == 1
    assert out["id"] and out["type"] == "screen" and out["disclaimer"].startswith("这是按写明的规则")   # 默认存一条记录
    assert out["benchmarks"]["CN"]["symbol"] == "000300.SH"
    custom = client.post("/api/screen", headers=CSRF, json={
        "universe": "a_all", "conditions": [{"field": "pe_ttm", "op": "between", "value": [0, 50]}],
        "sort": {"field": "pe_ttm", "direction": "desc"}, "exclude": [], "limit": 2}).json()
    assert [i["name"] for i in custom["items"]] == ["不便宜", "便宜大盘"]


def test_screen_reports_readable_errors(env, board):
    client = env()
    post = lambda body: client.post("/api/screen", json=body, headers=CSRF)      # noqa: E731
    assert client.post("/api/screen", json={"universe": "a_all", "preset": "value"}).status_code == 403
    unknown = post({"universe": "nope", "preset": "value"})
    assert unknown.status_code == 400 and "没有名为" in unknown.json()["error"]
    both = post({"universe": "a_all", "preset": "value", "conditions": []})
    assert both.status_code == 400 and "只能给一个" in both.json()["error"]
    assert post({"preset": "value"}).status_code == 422
    too_many = [{"field": "pe_ttm", "op": ">", "value": 0}] * 31
    assert post({"universe": "a_all", "conditions": too_many}).status_code == 422
    assert post({"universe": "a_all", "preset": "value", "tech": "x" * 601}).status_code == 422
    board["error"] = DataError("取股票池时第 3 页失败（超时），没有用不完整的数据")
    failed = post({"universe": "a_all", "preset": "value"})
    assert failed.status_code == 502 and "没有用不完整的数据" in failed.json()["error"]



def test_screen_runs_are_saved_listed_tracked_and_deleted(env, board):
    client = env()
    post = lambda body: client.post("/api/screen", json=body, headers=CSRF).json()      # noqa: E731
    first = post({"universe": "a_all", "preset": "value"})
    assert first["id"] and first["limit"] == 30
    assert post({"universe": "a_all", "preset": "value"})["id"] == first["id"]   # 同一天同样的选股只留一条
    assert post({"universe": "a_all", "preset": "value", "save": False})["id"] is None
    assert post({"universe": "a_all", "preset": "value", "params": {"pe_max": 1}})["id"] is None   # 一只都没选出来，不存
    runs = client.get("/api/screen/runs").json()["items"]
    assert [r["id"] for r in runs] == [first["id"]] and runs[0]["title"] == "全部 A 股 · 低估值" and runs[0]["shown"] == 1
    record = client.get(f"/api/screen/runs/{first['id']}").json()
    assert record["items"] == first["items"] and record["rules"] == first["rules"] and record["created_at"] > 0
    track = client.get(f"/api/screen/runs/{first['id']}/track").json()
    assert track["type"] == "screen_track" and track["comparable"] is False                # 行情还是同一天的
    assert track["items"][0]["price_then"] == 10.0 and track["items"][0]["price_now"] == 10.5
    assert client.delete(f"/api/screen/runs/{first['id']}").status_code == 403             # 要带自定义请求头
    assert client.delete(f"/api/screen/runs/{first['id']}", headers=CSRF).json() == {"ok": True}
    gone = client.get(f"/api/screen/runs/{first['id']}")
    assert gone.status_code == 404 and "没有这条选股记录" in gone.json()["error"]
    assert client.get(f"/api/screen/runs/{first['id']}/track").status_code == 404
    assert client.delete(f"/api/screen/runs/{first['id']}", headers=CSRF).status_code == 404
    assert client.get("/api/screen/runs", params={"limit": 0}).status_code == 422

# -------------------------------------------------------------- 策略信号 ----

def test_signals_for_one_stock_and_the_watchlist(env):
    client = env()
    # 原有的两项排在最前面；后面是各模块自己报的（server/registry.py），多了哪些由 tests/test_registry.py 管
    assert client.get("/api/status").json()["features"][:2] == ["screen", "signals"]
    one = client.get("/api/signals", params={"symbol": "600000"})
    assert one.status_code == 200
    out = one.json()
    assert out["type"] == "signals" and out["symbol"] == "600000.SH" and len(out["strategies"]) >= 8
    assert {"state", "since", "last_change", "backtest", "text"} <= set(out["strategies"][0])
    assert "策略是纪律，不是预测" in out["disclaimer"]
    single = client.get("/api/signals", params={"symbol": "600000", "strategy": "ma_cross",
                                                "params": '{"fast": 10, "slow": 30}'}).json()
    assert [s["description"] for s in single["strategies"]] == ["10/30日双均线"]
    overview = client.get("/api/signals/watchlist", params={"strategy": "ma_trend"}).json()
    assert overview["type"] == "signal_overview" and overview["counts"]["total"] == len(client.get("/api/watchlist").json()["items"])
    assert overview["items"] and not overview["errors"]


def test_signals_report_readable_errors(env):
    client = env()
    get = lambda path, **params: client.get(path, params=params)      # noqa: E731
    grid = get("/api/signals", symbol="600000", strategy="grid")
    assert grid.status_code == 400 and "基准价" in grid.json()["error"]
    bad = get("/api/signals", symbol="600000", strategy="ma_cross", params="{fast: 5}")
    assert bad.status_code == 400 and "JSON" in bad.json()["error"]
    assert get("/api/signals", symbol="600000", strategy="ma_cross", params='{"fast": 1e999}').status_code == 400
    assert get("/api/signals").status_code == 422
    assert get("/api/signals/watchlist").status_code == 422
    assert get("/api/signals", symbol="600000", params="x" * 2001).status_code == 422
    assert env(client_host="192.168.1.23").get("/api/signals", params={"symbol": "600000"}).status_code == 403


BROKEN_EXPR = '{"buy_when": "close >", "sell_when": "close < 1"}'


def test_a_custom_expression_with_a_syntax_error_is_a_readable_400(env):
    """R6：表达式语法错时 ExprError 从算预热（warmup_bars → expr.max_window）那里漏出来，回 500。
    信号、自选股总览、回测、对比、寻优都是先规整参数再算预热，一起核对。"""
    client = env()
    broken = json.loads(BROKEN_EXPR)
    post = lambda path, body: client.post(path, json=body, headers=CSRF)      # noqa: E731
    for resp in (client.get("/api/signals", params={"symbol": "600000", "strategy": "custom", "params": BROKEN_EXPR}),
                 client.get("/api/signals/watchlist", params={"strategy": "custom", "params": BROKEN_EXPR}),
                 post("/api/backtest", {"symbol": "600000", "strategy": "custom", "params": broken}),
                 post("/api/backtest/compare", {"symbols": ["600000"],
                                                "variants": [{"strategy": "custom", "params": broken}]}),
                 post("/api/backtest/optimize", {"symbol": "600000", "strategy": "custom",
                                                 "grid": {"buy_when": ["close >"]}, "fixed_params": {"sell_when": "close < 1"}})):
        assert resp.status_code == 400 and "语法错误" in resp.json()["error"], resp.text

# ------------------------------------------------------------------ 对话 ----

def test_chat_turn_is_persisted_and_replayable(env):
    client = env()
    cid = client.post("/api/conversations", headers=CSRF).json()["id"]
    sent = client.post(f"/api/conversations/{cid}/messages", json={"text": "茅台怎么样"}, headers=CSRF)
    assert sent.status_code == 200 and sent.json()["message"]["content"] == {"text": "茅台怎么样"}

    view = wait_idle(client, cid)
    assert view["conversation"]["title"] == "茅台怎么样"                   # 标题取第一句话
    kinds = [(m["role"], m["kind"], m["content"].get("status")) for m in view["messages"]]
    assert kinds == [("user", "text", None), ("assistant", "tool", "ok"), ("assistant", "tool", "error"),
                     ("assistant", "text", None)]
    ok_tool, bad_tool = view["messages"][1]["content"], view["messages"][2]["content"]
    assert ok_tool["title"] == "查询实时行情：600519" and ok_tool["card"] == {"type": "quotes", "items": []}
    assert bad_tool["error"] == "没有找到这只股票" and "card" not in bad_tool
    assert view["messages"][3]["content"]["text"] == "你好，世界"

    with client.stream("GET", f"/api/conversations/{cid}/events?after=0") as resp:   # 事后重放整轮事件
        assert resp.headers["content-type"].startswith("text/event-stream")
        events = sse_events(resp)
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
    assert "".join(e["text"] for e in events if e["type"] == "delta") == "你好，世界"
    assert events[-1] == {"type": "done", "state": "idle", "usage": {"input_tokens": 120, "output_tokens": 8},
                          "seq": events[-1]["seq"]}
    with client.stream("GET", f"/api/conversations/{cid}/events?after={events[-3]['seq']}") as resp:
        assert [e["seq"] for e in sse_events(resp)] == [events[-2]["seq"], events[-1]["seq"]]    # 断点续传


def test_second_device_can_join_a_running_turn(env):
    client = env()
    client.brain.gate.clear()                                              # 让这一轮停在"生成中"
    cid = client.post("/api/conversations", headers=CSRF).json()["id"]
    client.post(f"/api/conversations/{cid}/messages", json={"text": "你好"}, headers=CSRF)
    deadline = time.time() + 3
    while time.time() < deadline:
        view = client.get(f"/api/conversations/{cid}").json()
        if view["turn"]["partial"] == "你好，世界":
            break
        time.sleep(0.02)
    assert view["turn"]["active"] is True and view["turn"]["partial"] == "你好，世界"   # 新设备先拿到已生成的半句话

    busy = client.post(f"/api/conversations/{cid}/messages", json={"text": "再问一句"}, headers=CSRF)
    assert busy.status_code == 409
    assert client.delete(f"/api/conversations/{cid}", headers=CSRF).status_code == 409

    threading.Timer(0.2, client.brain.gate.set).start()
    with client.stream("GET", f"/api/conversations/{cid}/events?after={view['turn']['seq']}") as resp:
        events = sse_events(resp)                                          # 订阅后才发生的事件也能收到
    assert [e["type"] for e in events] == ["message", "done"]
    assert events[0]["message"]["content"]["text"] == "你好，世界"


def test_stop_interrupts_and_keeps_partial_text(env):
    client = env()
    client.brain.gate.clear()
    cid = client.post("/api/conversations", headers=CSRF).json()["id"]
    client.post(f"/api/conversations/{cid}/messages", json={"text": "你好"}, headers=CSRF)
    time.sleep(0.2)
    assert client.post(f"/api/conversations/{cid}/stop", headers=CSRF).json() == {"stopped": True}
    view = wait_idle(client, cid)
    assert client.brain.interrupted == [cid]
    texts = [m["content"].get("text", "") for m in view["messages"]]
    assert "已停止。" in texts
    assert any(t.startswith("你好，世界") and "回复未完成" in t for t in texts)          # 已显示的半截回复不丢
    assert client.post(f"/api/conversations/{cid}/stop", headers=CSRF).json() == {"stopped": False}


def test_internal_errors_become_visible_messages(env):
    client = env()
    cid = client.post("/api/conversations", headers=CSRF).json()["id"]
    client.post(f"/api/conversations/{cid}/messages", json={"text": "boom"}, headers=CSRF)
    view = wait_idle(client, cid)
    last = view["messages"][-1]
    assert last["kind"] == "error" and "内部错误" in last["content"]["text"]
    assert "unexpected" not in last["content"]["text"]                     # 不把内部异常细节透给页面


def test_chat_validation_and_delete(env):
    client = env()
    assert client.get("/api/conversations/nope").status_code == 404
    assert client.post("/api/conversations/nope/messages", json={"text": "hi"}, headers=CSRF).status_code == 404
    cid = client.post("/api/conversations", headers=CSRF).json()["id"]
    assert client.post(f"/api/conversations/{cid}/messages", json={"text": "   "}, headers=CSRF).status_code == 400
    assert client.post(f"/api/conversations/{cid}/messages", json={"text": "字" * 4001}, headers=CSRF).status_code == 400
    with client.stream("GET", f"/api/conversations/{cid}/events") as resp:
        assert sse_events(resp) == [{"type": "done", "state": "idle", "seq": 0}]     # 没有进行中的对话

    client.post(f"/api/conversations/{cid}/messages", json={"text": "你好"}, headers=CSRF)
    wait_idle(client, cid)
    assert [c["id"] for c in client.get("/api/conversations").json()["items"]] == [cid]
    assert client.delete(f"/api/conversations/{cid}", headers=CSRF).json() == {"ok": True}
    assert client.get("/api/conversations").json()["items"] == []
    deadline = time.time() + 2
    while not client.brain.forgotten and time.time() < deadline:
        time.sleep(0.02)
    assert client.brain.forgotten == [cid]                                 # 同时清理远端会话


# ------------------------------------------------------- 接入自己的 API ----

@pytest.fixture
def llm(monkeypatch):
    fake = FakeLLM()
    monkeypatch.setattr(direct.tools, "execute", lambda name, args, ctx: ToolResult(
        {"quotes": [{"symbol": "600519.SH", "price": 1485.75}]}, {"type": "quotes", "items": []}))
    yield fake
    fake.close()


def ai_body(llm, fmt="openai", **over) -> dict:
    base = {"provider": "other", "format": fmt, "base_url": llm.url + ("/v1" if fmt == "openai" else ""),
            "model": "test-model", "api_key": GOOD_KEY}
    return {**base, **over}


def test_no_api_is_connected_by_default(env):
    client = env(real_brain=True)
    view = client.get("/api/ai").json()
    assert view["profile"] is None and view["agent"]["mode"] == "off"
    ids = [p["id"] for p in view["presets"]]
    assert ids[:4] == ["anthropic", "deepseek", "qwen", "zhipu"] and ids[-1] == "other" and len(ids) == 17
    assert ids[-3:-1] == ["ollama", "lmstudio"]          # 2026-12-09 加的两个本机模型服务，排在「其他」前面
    assert all(set(p) == {"id", "name", "format", "base_url", "models", "note"} for p in view["presets"])
    assert not (client.data_dir / "ai_api.json").exists()

    cid = client.post("/api/conversations", headers=CSRF).json()["id"]          # 没接入时发消息：明确告诉用户去哪里接
    client.post(f"/api/conversations/{cid}/messages", json={"text": "你好"}, headers=CSRF)
    last = wait_idle(client, cid)["messages"][-1]
    assert last["kind"] == "error" and last["content"]["text"] == NOT_CONNECTED


@pytest.mark.parametrize("fmt", ["openai", "anthropic"])
def test_connect_chat_and_disconnect(env, llm, fmt):
    client = env(real_brain=True)
    saved = client.put("/api/ai", json=ai_body(llm, fmt), headers=CSRF)
    assert saved.status_code == 200
    view = saved.json()
    assert view["profile"]["key_hint"] == "····1234" and view["profile"]["model"] == "test-model"
    assert (view["profile"]["provider"], view["profile"]["format"]) == ("other", fmt)
    assert view["agent"]["mode"] == "custom" and view["agent"]["ready"] is True
    assert GOOD_KEY not in saved.text and GOOD_KEY not in client.get("/api/ai").text      # 密钥不会再回到页面
    assert client.get("/api/status").json()["agent"]["model"] == "test-model"
    path = client.data_dir / "ai_api.json"
    assert json.loads(path.read_text(encoding="utf-8"))["api_key"] == GOOD_KEY
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
    assert len(llm.requests) == 1                                               # 保存前实际连了一次

    cid = client.post("/api/conversations", headers=CSRF).json()["id"]          # 不用重启，马上能对话
    client.post(f"/api/conversations/{cid}/messages", json={"text": "茅台怎么样"}, headers=CSRF)
    view = wait_idle(client, cid)
    kinds = [(m["kind"], m["content"].get("status")) for m in view["messages"]]
    assert kinds == [("text", None), ("text", None), ("tool", "ok"), ("tool", "ok"), ("text", None)]
    assert [m["content"]["text"] for m in view["messages"] if m["role"] == "assistant" and m["kind"] == "text"] == [M1, M2]
    assert view["messages"][2]["content"]["card"] == {"type": "quotes", "items": []}

    cleared = client.delete("/api/ai", headers=CSRF).json()
    assert cleared["profile"] is None and cleared["agent"]["mode"] == "off" and not path.exists()
    client.post(f"/api/conversations/{cid}/messages", json={"text": "还在吗"}, headers=CSRF)
    assert wait_idle(client, cid)["messages"][-1]["content"]["text"] == NOT_CONNECTED


def test_settings_are_saved_only_if_the_connection_works(env, llm):
    client = env(real_brain=True)
    bad = client.put("/api/ai", json=ai_body(llm, api_key="sk-wrong-key-000000"), headers=CSRF)
    assert bad.status_code == 502
    assert "没有连上，设置没有保存" in bad.json()["error"] and "401" in bad.json()["error"]
    assert "sk-wrong" not in bad.text
    assert client.get("/api/ai").json()["profile"] is None

    client.put("/api/ai", json=ai_body(llm), headers=CSRF)                      # 先接上一个能用的
    worse = client.put("/api/ai", json=ai_body(llm, model="test-model-2", base_url=llm.url + "/nowhere"), headers=CSRF)
    assert worse.status_code == 502 and "404" in worse.json()["error"]
    assert client.get("/api/ai").json()["profile"]["model"] == "test-model"     # 新的没连上，原来的不动


def test_ai_settings_are_validated_before_anything_is_sent(env, llm):
    client = env(real_brain=True)
    cases = [({"base_url": "http://api.example.com/v1"}, "https://"), ({"api_key": ""}, "401"),
             ({"provider": "nope"}, "选择要接入的服务"), ({"model": " "}, "模型名称"),
             ({"base_url": "https://user:pw@api.example.com"}, "用户名或密码")]
    for change, hint in cases:
        resp = client.put("/api/ai", json=ai_body(llm, **change), headers=CSRF)
        assert resp.status_code in (400, 502) and hint in resp.json()["error"], change
    assert client.put("/api/ai", json={"provider": "deepseek", "model": "m" * 500, "api_key": "k"},
                      headers=CSRF).status_code == 422
    assert client.get("/api/ai").json()["profile"] is None
    assert [r["path"] for r in llm.requests] == ["/v1/chat/completions"]        # 只有"本机服务不填密钥"那一次发了请求


def test_saved_key_follows_the_address_it_was_saved_for(env, llm):
    client = env(real_brain=True)
    client.put("/api/ai", json=ai_body(llm), headers=CSRF)
    again = client.put("/api/ai", json=ai_body(llm, model="test-model-2", api_key=""), headers=CSRF)
    assert again.status_code == 200 and again.json()["profile"]["model"] == "test-model-2"       # 地址没换：密钥留空即沿用
    assert llm.requests[-1]["headers"]["authorization"] == f"Bearer {GOOD_KEY}"

    other = FakeLLM()
    try:
        moved = client.put("/api/ai", json=ai_body(other, api_key=""), headers=CSRF)             # 换了地址且没填密钥
        assert moved.status_code == 502
        assert [r["headers"].get("authorization") for r in other.requests] == [None]            # 旧密钥没有被发到新地址
    finally:
        other.close()
    assert client.get("/api/ai").json()["profile"]["base_url"] == llm.url + "/v1"


def test_ai_settings_need_the_same_access_as_everything_else(env, llm):
    client = env(real_brain=True)
    assert client.put("/api/ai", json=ai_body(llm)).status_code == 403                          # 缺防伪造请求头
    assert client.delete("/api/ai").status_code == 403
    remote = env(password=TEST_PASSWORD, client_host="192.168.1.23", real_brain=True)
    assert remote.get("/api/ai").status_code == 401
    assert remote.put("/api/ai", json=ai_body(llm), headers=CSRF).status_code == 401
    assert llm.requests == []
    remote.post("/api/login", json={"password": TEST_PASSWORD}, headers=CSRF)
    assert remote.put("/api/ai", json=ai_body(llm), headers=CSRF).status_code == 200            # 登录后的设备可以设置


def models_body(llm, fmt="openai", **over) -> dict:
    body = ai_body(llm, fmt, **over)
    del body["model"]                                                           # 读列表时模型还没选
    return body


@pytest.mark.parametrize("fmt", ["openai", "anthropic"])
def test_model_list_is_read_with_what_is_in_the_form(env, llm, fmt):
    client = env(real_brain=True)
    got = client.post("/api/ai/models", json=models_body(llm, fmt), headers=CSRF)
    assert got.status_code == 200 and got.json()["note"] == ""
    names = got.json()["models"]
    assert names[:3] == ["test-model-pro", "test-model", "test-model-mini"] and GOOD_KEY not in got.text
    assert [(r["method"], r["path"]) for r in llm.requests] == [("GET", "/v1/models")]
    assert client.get("/api/ai").json()["profile"] is None                      # 只是读列表：什么都没保存，也没接入
    assert not (client.data_dir / "ai_api.json").exists()

    bad = client.post("/api/ai/models", json=models_body(llm, fmt, api_key="sk-wrong-key-000000"), headers=CSRF)
    assert bad.status_code == 502 and "sk-wrong" not in bad.text
    assert bad.json()["error"].startswith("没有读到模型列表。") and "401" in bad.json()["error"]


def test_model_list_follows_the_same_rules_as_saving(env, llm):
    client = env(real_brain=True)
    cases = [({"base_url": "http://api.example.com/v1"}, "https://"), ({"provider": "nope"}, "选择要接入的服务"),
             ({"base_url": "https://user:pw@api.example.com"}, "用户名或密码"), ({"format": "telnet"}, "接口格式"),
             ({"base_url": "https://api.example.com/v1", "api_key": ""}, "请填写 API Key")]
    for change, hint in cases:
        resp = client.post("/api/ai/models", json=models_body(llm, **change), headers=CSRF)
        assert resp.status_code == 400 and hint in resp.json()["error"], change
    assert llm.requests == []                                                   # 不合要求的，一个请求都没发出去
    assert client.post("/api/ai/models", json={"provider": "deepseek", "api_key": "k" * 5000},
                       headers=CSRF).status_code == 422

    preset = client.post("/api/ai/models", json=models_body(llm, provider="siliconflow"), headers=CSRF).json()
    assert preset == {"models": ["test-model-pro", "test-model", "test-model-mini"], "note": "只列出对话模型"}
    assert llm.requests[-1]["query"] == {"sub_type": "chat"}


def test_model_list_reuses_the_saved_key_only_for_its_own_address(env, llm):
    client = env(real_brain=True)
    client.put("/api/ai", json=ai_body(llm), headers=CSRF)
    again = client.post("/api/ai/models", json=models_body(llm, api_key=""), headers=CSRF)
    assert again.status_code == 200                                             # 地址没换：密钥留空即沿用
    assert llm.requests[-1]["headers"]["authorization"] == f"Bearer {GOOD_KEY}"

    other = FakeLLM()
    try:
        moved = client.post("/api/ai/models", json=models_body(other, api_key=""), headers=CSRF)
        assert moved.status_code == 502
        assert [r["headers"].get("authorization") for r in other.requests] == [None]            # 旧密钥没有被发到新地址
    finally:
        other.close()
    assert client.get("/api/ai").json()["profile"]["model"] == "test-model"     # 读列表不会动已保存的设置


def test_model_list_needs_the_same_access_as_everything_else(env, llm):
    client = env(real_brain=True)
    assert client.post("/api/ai/models", json=models_body(llm)).status_code == 403              # 缺防伪造请求头
    remote = env(password=TEST_PASSWORD, client_host="192.168.1.23", real_brain=True)
    assert remote.post("/api/ai/models", json=models_body(llm), headers=CSRF).status_code == 401
    assert llm.requests == []
