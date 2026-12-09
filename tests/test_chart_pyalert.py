"""Python 指标当警报、扫一遍的条件（方案 8.10 的四条，leader 12-09 定的）：
1. 只有用户在页面上建的才行，助手的工具（chart_create_alert、chart_scan）不收；
2. 运行环境关着时不判断，"没判断成"那一行写明原因；
3. 每根 K 线收盘算一次，每次有时限，超时（出错也一样）算这根没判断，不再重试，下一根收盘再判断；
4. 别的设备建的照运行环境的「允许别的设备使用」走。

前半用替身的运行环境（快），最后一条用真的运行环境起工作进程跑一段 Python（断网，和 test_chart_export.py 一样）。"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import numpy as np
import pytest

from stockagent.data import service as ds
from stockagent.markets import MARKET_TZ
from stockagent.server.chart import alerts as al
from stockagent.server.chart import api as chart_api
from stockagent.server.chart import bars as bars_mod
from stockagent.server.chart import extras
from stockagent.server.chart.library import ChartError
from stockagent.server.chart.store import ChartStore

from .conftest import make_frame

NOW = datetime(2025, 3, 3, 16, 0, tzinfo=MARKET_TZ["CN"])
CODE = "result = bars['close']"
PY = {"kind": "python", "code": CODE, "name": "收盘"}
COND = {"left": PY, "op": "greater", "right": {"kind": "value", "value": 0}}
ALERT = {"symbol": "600000.SH", "period": "day", "conditions": [COND], "frequency": "once_per_bar_close"}


class FakeFeed:
    def __init__(self, n=30):
        self.df = make_frame(10 + np.arange(n) * 0.1, start="2025-01-02")
        self.calls = 0

    def frame(self, sym, period, adjust, quote, now, live=True):
        self.calls += 1
        df = self.df.reset_index(drop=True)
        return al.Frame(df, period, False, None, bars_mod.frame_dates(df, period), sym)

    def grow(self):
        nxt = make_frame([self.df["close"].iloc[-1] + 0.1], start=self.df["date"].iloc[-1] + np.timedelta64(1, "D"))
        self.df = __import__("pandas").concat([self.df, nxt], ignore_index=True)


class FakePython:
    """替身的运行环境：why_not 照开关说，run 记次数；fail 给了就照它抛。"""

    def __init__(self):
        self.reason = None
        self.allow_remote = False
        self.runs = 0
        self.fail = None
        self.lines = None

    def why_not(self, remote=False):
        if self.reason:
            return self.reason
        if remote and not self.allow_remote:
            return al.PY_REMOTE_OFF
        return None

    def run(self, code, df, params, timeout):
        self.runs += 1
        assert timeout <= al.PY_TIMEOUT
        if self.fail:
            raise self.fail
        return self.lines or [{"name": "值", "values": df["close"].to_numpy(dtype=float)}]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(ds, "get_quotes", lambda syms: [])
    store = ChartStore(tmp_path / "chart.db")
    feed, py = FakeFeed(), FakePython()
    engine = al.AlertEngine(store, feed=feed, python=py)
    return SimpleNamespace(store=store, feed=feed, py=py, engine=engine)


def add(env, **extra):
    alert = al.check_alert({**ALERT, **extra}, python_ok=True)
    alert.update({k: v for k, v in extra.items() if k == "remote"})
    return env.store.add_alert(alert)


# ------------------------------------------------------------------ 1. 只有页面上建的 ----

def test_the_assistant_cannot_use_python_conditions(env):
    with pytest.raises(ChartError, match="只能在页面上建"):
        al.check_alert(ALERT)                                   # 默认（助手的工具走这条）不收
    tools = {t["name"]: t for t in chart_api._tools(env.store, env.engine, lambda: [])}
    with pytest.raises(ChartError, match="只能在页面上建"):
        tools["chart_create_alert"]["handler"](dict(ALERT))
    with pytest.raises(ChartError, match="只能在页面上建"):
        tools["chart_scan"]["handler"]({"symbols": ["600000.SH"], "conditions": [COND]})
    assert env.store.alerts() == []


def test_checks_on_the_page_path():
    with pytest.raises(ChartError, match="K 线收盘时"):                 # 按 K 线收盘算，别的频率不收
        al.check_alert({**ALERT, "frequency": "once"}, python_ok=True)
    saved = {"f1": {"id": "f1", "name": "我的", "lang": "python", "code": CODE, "params": {"n": 3}}}
    with pytest.raises(ChartError, match="是 Python 指标"):              # 存下来的 Python 指标不能当公式用
        al.check_alert({**ALERT, "conditions": [{**COND, "left": {"kind": "formula", "formula_id": "f1"}}]}, saved)
    a = al.check_alert({**ALERT, "conditions": [{**COND, "left": {"kind": "python", "formula_id": "f1"}}]}, saved,
                       python_ok=True)
    left = a["conditions"][0]["left"]                                   # 存一份代码，之后改了也不跟着变
    assert (left["code"], left["name"], left["params"], left["output"]) == (CODE, "我的", {"n": 3}, None)
    assert al.describe(a["conditions"][0]) == "Python 指标「我的」 大于 0"
    with pytest.raises(ChartError, match="语法错误"):
        al.check_alert({**ALERT, "conditions": [{**COND, "left": {**PY, "code": "result = ("}}]}, python_ok=True)
    assert al.wants_python([COND]) and not al.wants_python([{"left": {"kind": "price"}}]) and not al.wants_python(None)


# ------------------------------------------------------------------ 2. 运行环境关着 ----

def test_runtime_off_means_not_judged_with_the_reason(env):
    a = add(env)
    env.py.reason = "运行环境没有打开：到「运行环境 → 设置」里打开后才能跑代码、装包、装模块。"
    assert env.engine.check(NOW) == []
    got = env.store.alert(a["id"])
    assert got["status"] == "active" and got["state"]["error"].startswith("运行环境没有打开")
    assert env.feed.calls == 0 and env.py.runs == 0                     # 跑不了就不去取数
    assert env.engine.last_run["errors"] == 1
    env.py.reason = None                                                # 打开以后：这根还没判断过，接着判断
    fired = env.engine.check(NOW)
    assert len(fired) == 1 and env.py.runs == 1
    assert "error" not in env.store.alert(a["id"])["state"]


# ------------------------------------------------------------------ 3. 每根收盘一次、有时限 ----

def test_once_per_closed_bar(env):
    add(env)
    assert len(env.engine.check(NOW)) == 1 and env.py.runs == 1
    assert env.engine.check(NOW) == [] and env.py.runs == 1             # 同一根不再跑
    env.feed.grow()
    assert len(env.engine.check(NOW)) == 1 and env.py.runs == 2         # 下一根收盘再跑一次


def test_timeout_skips_this_bar_without_retrying(env):
    a = add(env)
    env.py.fail = al.NotJudged("Python 指标 10 秒没算完", skip_bar=True)
    assert env.engine.check(NOW) == []
    st = env.store.alert(a["id"])["state"]
    last = env.feed.frame(None, "day", "qfq", None, NOW).dates[-1]
    assert st["checked_bar"] == last and "10 秒没算完" in st["error"] and "不再试" in st["error"]
    assert env.engine.check(NOW) == [] and env.py.runs == 1             # 这根不重试
    env.py.fail = None
    env.feed.grow()
    assert len(env.engine.check(NOW)) == 1 and env.py.runs == 2         # 下一根照常
    assert "error" not in env.store.alert(a["id"])["state"]


def test_missing_line_name_is_not_judged(env):
    a = add(env, conditions=[{**COND, "left": {**PY, "output": "慢线"}}])
    vals = env.feed.df["close"].to_numpy(dtype=float)
    env.py.lines = [{"name": "快线", "values": vals}, {"name": "中线", "values": vals}]
    assert env.engine.check(NOW) == []
    assert "没有「慢线」这条线（有：快线、中线）" in env.store.alert(a["id"])["state"]["error"]


# ------------------------------------------------------------------ 4. 别的设备建的 ----

def test_remote_alerts_follow_allow_remote(env):
    a = add(env, remote=True)
    assert env.engine.check(NOW) == []
    assert env.store.alert(a["id"])["state"]["error"] == al.PY_REMOTE_OFF[:150] and env.py.runs == 0
    env.py.allow_remote = True
    assert len(env.engine.check(NOW)) == 1


def test_bridge_reasons():
    rt = SimpleNamespace(why_not=lambda: None, enabled=True, gate=SimpleNamespace(allow_remote=False))
    bridge = chart_api.PyBridge(lambda: rt)
    assert bridge.why_not() is None and bridge.why_not(remote=True) == al.PY_REMOTE_OFF
    assert "没起来" in chart_api.PyBridge(lambda: None).why_not()
    off = SimpleNamespace(why_not=lambda: "运行环境没有打开：…", enabled=False, gate=rt.gate)
    assert chart_api.PyBridge(lambda: off).why_not() == al.PY_OFF
    busy = SimpleNamespace(why_not=lambda: "服务正在关闭", enabled=True, gate=rt.gate)
    assert chart_api.PyBridge(lambda: busy).why_not() == "服务正在关闭"


# ------------------------------------------------------------------ 扫一遍 ----

def test_scan_with_python_and_its_budget(env, monkeypatch):
    calls = []

    def py(code, df, params, timeout):
        calls.append(timeout)
        return [{"name": "值", "values": df["close"].to_numpy(dtype=float)}]

    req = {"symbols": ["600000.SH", "000001.SZ"], "conditions": [COND]}
    out = extras.scan(req, [], env.store, env.feed, NOW, python=py)
    assert out["matched"] == 2 and len(calls) == 2 and all(t <= al.PY_TIMEOUT for t in calls)
    monkeypatch.setattr(extras, "SCAN_PY_SECONDS", 0)                    # 一次扫描合起来的时间用完：后面的没跑
    out = extras.scan(req, [], env.store, env.feed, NOW, python=py)
    assert out["total"] == 0 and len(calls) == 2
    assert all(e["error"].startswith("没判断：这次扫描里 Python 指标已经跑满") for e in out["errors"])


# ------------------------------------------------------------------ 接口 + 真的运行环境 ----

def test_routes_and_a_real_worker(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from stockagent.config import Settings
    from stockagent.server.app import create_app
    monkeypatch.setattr(ds, "get_quotes", lambda syms: [])
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path / "data", agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=False)
    with TestClient(create_app(settings), base_url="http://localhost:8000", client=("127.0.0.1", 50000),
                    headers={"X-Requested-With": "stockagent"}) as c:
        rt, engine, store = c.app.state.runtime, c.app.state.chart_alerts, c.app.state.chart_store
        engine.feed = FakeFeed()
        assert c.post("/api/chart/alerts", json=ALERT).status_code == 403          # 没带口令：过不了门槛
        token = c.get("/api/runtime/token").json()["token"]
        hdr = {"Origin": "http://localhost:8000", "X-Runtime-Token": token}
        r = c.post("/api/chart/alerts", json=ALERT, headers=hdr)                    # 运行环境关着也能建，建好就说
        assert r.status_code == 200, r.text
        a = r.json()
        assert a["python_notice"]["link"] == "#/runtime/settings" and "现在还不会判断" in a["python_notice"]["text"]
        assert "remote" not in store.alert(a["id"])
        r = c.post("/api/chart/scan", json={"symbols": ["600000.SH"], "conditions": [COND]}, headers=hdr)
        assert r.status_code == 403 and r.json()["code"] == "off"                  # 扫一遍马上要跑：开关要开着
        engine.check(NOW)
        assert store.alert(a["id"])["state"]["error"] == al.PY_OFF                # 关着：警报这边的说法
        assert c.post(f"/api/chart/alerts/{a['id']}/pause").status_code == 200
        assert c.post(f"/api/chart/alerts/{a['id']}/resume").status_code == 403    # 重新开始跑也要过门槛
        assert c.post(f"/api/chart/alerts/{a['id']}/resume", headers=hdr).status_code == 200

        rt.set_settings(enabled=True)                                               # 打开：工作进程真的跑这段代码
        fired = engine.check(NOW)
        assert len(fired) == 1 and fired[0]["conditions"][0]["ok"], store.alert(a["id"])["state"]
        assert store.alert_log(0, 10)[0]["alert_id"] == a["id"]

        monkeypatch.setattr(al, "PY_TIMEOUT", 1)                                    # 超时：这根算没判断，不重试
        slow = {**ALERT, "conditions": [{**COND, "left": {**PY, "code": "import time\ntime.sleep(30)\nresult = bars['close']"}}]}
        b = c.post("/api/chart/alerts", json=slow, headers=hdr).json()
        assert "python_notice" not in b
        engine.feed.grow()
        engine.check(NOW)
        st = store.alert(b["id"])["state"]
        assert "1 秒没算完" in st["error"] and st["checked_bar"] == engine.feed.frame(None, "day", "", None, NOW).dates[-1]
        r = c.post("/api/chart/scan", json={"symbols": ["600000.SH"], "conditions": [COND]}, headers=hdr)
        assert r.status_code == 200 and r.json()["matched"] == 1, r.text
