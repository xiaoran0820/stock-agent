"""本机程序的三家（MT5、IB Gateway / TWS、富途 OpenD）：用替身包（tests/fake_local/）走一遍真的工作进程。

没有在真实环境里验证过——这台电脑是 Mac，没有这三个程序和账户。这里核对的是：
- 工作进程起得来、一问一答对得上；卡住、退出时说清楚，下次重新起；
- MT5：只连正在运行的终端（initialize 会把没开的终端打开，所以没在运行就根本不调它），不传账号密码，停掉时只断开连接；
  券商服务器的时间换成 UTC；
- IB：只读连接（readonly=True，不拉账户）；富途：只用行情接口，OpenD 没开时连 OpenQuoteContext 都不建；
- 代码里没有下单、撤单、解锁交易这类调用；工作进程只连本机；
- 包没装、系统不对、在安装包里时说清楚怎么装；用不了的打不开。
"""

from __future__ import annotations

import json
import socket
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from stockagent.data.providers import Config, ProviderError, local, local_worker
from stockagent.data.providers.base import UpstreamError
from stockagent.data.providers.local import MT5, FutuOpenD, IBGateway, from_server, server_offset, to_server
from stockagent.server.market.providers import NO_ASSISTANT, Hub, ProviderInputError

FAKES = Path(__file__).parent / "fake_local"
BJ = timezone(timedelta(hours=8))
TERMINAL = {"connected": True, "build": 4755, "company": "Fake Broker Ltd"}
ACCOUNT = {"company": "Fake Broker Ltd", "server": "FakeBroker-Demo", "login": 123456}


@pytest.fixture
def fake(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(FAKES))                   # 主进程里只用来 find_spec，看包"装没装"
    monkeypatch.setenv("PYTHONPATH", str(FAKES))              # 工作进程里 import 的是替身
    monkeypatch.setenv("FAKE_LOCAL_DIR", str(tmp_path))
    state: dict = {}
    made: list = []

    def set_state(**programs):
        state.update(programs)
        (tmp_path / "state.json").write_text(json.dumps(state), encoding="utf-8")

    def calls(prefix: str = "") -> list[dict]:
        f = tmp_path / "calls.jsonl"
        rows = [json.loads(line) for line in f.read_text(encoding="utf-8").splitlines()] if f.exists() else []
        return [c for c in rows if c["fn"].startswith(prefix)]

    def track(p):
        p.rpm = lambda cfg: 0.0                               # 默认的节奏（IB 每分钟 6 次）测试里不等
        made.append(p)
        return p

    set_state()
    yield SimpleNamespace(set=set_state, calls=calls, track=track)
    for p in made:
        p.close()


@pytest.fixture
def listening():
    """一个有人在听的本机端口（替身包不真的连，工作进程只先试一下端口）。"""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    yield srv.getsockname()[1]
    srv.close()


def closed_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def utc(*args) -> int:
    return int(datetime(*args, tzinfo=timezone.utc).timestamp())


# ------------------------------------------------------------ MT5 ----

def test_mt5_only_connects_to_a_running_terminal(fake):
    p = fake.track(MT5())
    p.platforms = (sys.platform,)                              # 真的只在 Windows 上；这里用替身
    fake.set(mt5={"processes": [], "terminal": TERMINAL, "account": ACCOUNT})
    cfg = Config(p, {}, {})
    with pytest.raises(ProviderError, match="MT5 没在运行"):
        p.test(cfg)
    assert fake.calls("mt5.initialize") == []                  # 没在运行就不调 initialize（它会把终端打开）
    two = [{"pid": 1, "path": "C:\\A\\terminal64.exe", "portable": False},
           {"pid": 2, "path": "C:\\B\\terminal64.exe", "portable": True}]
    fake.set(mt5={"processes": two, "terminal": TERMINAL, "account": ACCOUNT})
    with pytest.raises(ProviderError, match="开着 2 个 MT5"):
        p.test(cfg)
    with pytest.raises(ProviderError, match="设置里的那个 MT5 没在运行"):
        p.test(Config(p, {"terminal_path": "C:\\C\\terminal64.exe"}, {}))
    assert fake.calls("mt5.initialize") == []
    r = p.test(Config(p, {"terminal_path": "c:/b/TERMINAL64.EXE"}, {}))   # 大小写、斜杠不一样也认得
    assert r["ok"] and "Fake Broker Ltd" in r["message"] and "123456" not in r["message"]   # 不显示账号
    init = fake.calls("mt5.initialize")
    assert len(init) == 1 and init[0]["path"] == "C:\\B\\terminal64.exe" and init[0]["portable"] is True
    assert not {"login", "password", "server"} & set(init[0])  # 不传账号密码，用终端里登录着的
    p.close()
    assert fake.calls("mt5.shutdown")                          # 停掉时只断开连接（官方文档：shutdown 关的是连接）


def test_mt5_bars_and_quote_in_utc(fake):
    p = fake.track(MT5())
    p.platforms = (sys.platform,)
    server = utc(2026, 12, 8, 10, 0)                           # 服务器时间 10:00；12 月纽约 UTC-5，ny17 → 服务器 UTC+2
    fake.set(mt5={"processes": [{"pid": 7, "path": "C:\\MT5\\terminal64.exe", "portable": False}],
                  "terminal": TERMINAL, "account": ACCOUNT,
                  "symbols": {"XAUUSD": {"visible": True}, "HIDDEN": {"visible": False}},
                  "rates": {"XAUUSD": [[server, 2650.1, 2651.0, 2649.5, 2650.6, 120, 18, 0],
                                       [server + 60, 2650.6, 2652.0, 2650.2, 2651.4, 98, 18, 0]]},
                  "ticks": {"XAUUSD": {"time": server + 120, "bid": 2650.5, "ask": 2650.9, "last": 0.0}}})
    cfg = Config(p, {"server_tz": "ny17"}, {})
    now = int(time.time())
    out = p.bars(cfg, "XAUUSD", "1m", now - 3600, now)
    assert [b[0] for b in out["bars"]] == [server - 7200, server - 7140] and out["bars"][0][5] == 120
    assert any("tick 数" in n for n in out["notes"]) and any("纽约" in n for n in out["notes"])
    asked = fake.calls("mt5.copy_rates_range")[-1]             # 起止时间按服务器时间给
    assert asked["date_from"] == datetime.fromtimestamp(to_server(now - 3600, "ny17"), timezone.utc).isoformat()
    q = p.quote(cfg, ["XAUUSD", "HIDDEN", "NOPE"])
    assert q[0]["price"] == 2650.7 and q[0]["bid"] == 2650.5 and q[0]["time"] == server + 120 - 7200
    assert "市场报价" in q[1]["error"] and "没有 NOPE" in q[2]["error"]
    with pytest.raises(ProviderError, match="市场报价"):
        p.bars(cfg, "HIDDEN", "1m", now - 3600, now)
    daily = p.bars(Config(p, {"server_tz": "eu"}, {}), "XAUUSD", "1d", now - 30 * 86400, now)
    assert daily["bars"][0][0] == server and any("服务器日期" in n for n in daily["notes"])   # 日 K 不挪


def test_server_time_rules():
    winter, summer = utc(2026, 1, 15, 12), utc(2026, 7, 15, 12)
    assert server_offset(winter, "ny17") == 2 * 3600 and server_offset(summer, "ny17") == 3 * 3600
    assert server_offset(winter, "eu") == 2 * 3600 and server_offset(summer, "eu") == 3 * 3600
    assert server_offset(summer, "utc") == 0
    march = utc(2026, 3, 10, 12)                               # 美国 3 月 8 日已经切到夏令时，欧洲要到 3 月 29 日
    assert server_offset(march, "ny17") == 3 * 3600 and server_offset(march, "eu") == 2 * 3600
    for rule in ("ny17", "eu", "utc"):
        for t in (winter, summer, march, utc(2026, 11, 1, 6, 30)):
            assert from_server(to_server(t, rule), rule) == t


# ------------------------------------------------------------ IB ----

def test_ib_read_only_connection_and_bars(fake, listening):
    p = fake.track(IBGateway())
    fake.set(ib={"bars": [["2026-12-04", 190.1, 192.0, 189.5, 191.2, 5.0e7],
                          ["2026-12-05", 191.2, 193.4, 190.8, 193.0, 4.1e7]]})
    cfg = Config(p, {"port": listening, "client_id": 23}, {})
    r = p.test(cfg)
    assert r["ok"] and f"127.0.0.1:{listening}" in r["message"] and "178" in r["message"]
    c = fake.calls("ib.connect")[0]
    assert (c["host"], c["port"], c["clientId"], c["readonly"], c["fetchFields"]) == ("127.0.0.1", listening, 23, True, 0)
    now = int(time.time())
    out = p.bars(cfg, "AAPL", "1d", now - 30 * 86400, now)
    assert [b[0] for b in out["bars"]] == [utc(2026, 12, 4), utc(2026, 12, 5)] and out["symbol"] == "AAPL.US"
    h = fake.calls("ib.reqHistoricalData")[-1]
    assert (h["symbol"], h["exchange"], h["currency"], h["bar"], h["what"], h["rth"], h["formatDate"]) == \
        ("AAPL", "SMART", "USD", "1 day", "TRADES", True, 2)
    assert h["duration"] == "30 D"
    fake.set(ib={"bars": [["2026-12-08T01:30:00+00:00", 380.0, 381.0, 379.8, 380.6, 1.2e6]]})
    out = p.bars(cfg, "00700.HK", "5m", now - 400 * 86400, now)
    h = fake.calls("ib.reqHistoricalData")[-1]
    assert (h["symbol"], h["exchange"], h["currency"], h["duration"]) == ("700", "SEHK", "HKD", "25 D")
    assert out["bars"][0][0] == utc(2026, 12, 8, 1, 30) and any("一次最多取 25 天" in n for n in out["notes"])
    with pytest.raises(ProviderError, match="美股、港股"):
        p.bars(cfg, "600519.SH", "1d", now - 86400 * 5, now)
    with pytest.raises(ProviderError, match="连不上"):        # 端口没人听：说程序没开
        p.test(Config(p, {"port": closed_port()}, {}))


# ------------------------------------------------------------ 富途 ----

def test_futu_quote_context_only(fake, listening):
    p = fake.track(FutuOpenD())
    fake.set(futu={"pages": [[["2026-12-08 09:31:00", 380.0, 381.0, 379.8, 380.6, 120000],
                              ["2026-12-08 09:32:00", 380.6, 381.2, 380.4, 381.0, 98000]],
                             [["2026-12-08 09:33:00", 381.0, 381.6, 380.8, 381.4, 87000]]],
                   "snapshot": {"HK.00700": {"name": "腾讯控股", "last_price": 381.2, "prev_close_price": 378.0,
                                             "update_time": "2026-12-08 16:08:00"}}})
    cfg = Config(p, {"port": listening}, {})
    assert p.test(cfg)["ok"]
    start = int(datetime(2026, 12, 8, 9, 0, tzinfo=BJ).timestamp())
    out = p.bars(cfg, "00700.HK", "1m", start, start + 7200)
    open_930 = int(datetime(2026, 12, 8, 9, 30, tzinfo=BJ).timestamp())
    assert [b[0] for b in out["bars"]] == [open_930, open_930 + 60, open_930 + 120]   # 结束时刻换成开始时刻
    kl = fake.calls("futu.request_history_kline")
    assert (kl[0]["code"], kl[0]["ktype"], kl[0]["autype"], kl[0]["start"], kl[0]["page"]) == \
        ("HK.00700", "K_1M", "None", "2026-12-08", None)
    assert kl[1]["page"] == "1"                                # 翻页
    q = p.quote(cfg, ["00700.HK"])
    assert q[0]["price"] == 381.2 and q[0]["name"] == "腾讯控股" and q[0]["change_pct"] == round((381.2 / 378 - 1) * 100, 3)
    assert q[0]["time"] == datetime(2026, 12, 8, 16, 8, tzinfo=BJ).timestamp()
    opened = len(fake.calls("futu.open"))
    with pytest.raises(ProviderError, match="连不上"):        # OpenD 没开：连 OpenQuoteContext 都不建
        p.test(Config(p, {"port": closed_port()}, {}))
    assert len(fake.calls("futu.open")) == opened
    fake.set(futu={"qot_logined": False})
    r = p.test(cfg)
    assert r["ok"] is False and "登录" in r["message"]
    assert [FutuOpenD.code(x) for x in ("600519.SH", "000001.SZ", "AAPL", "HK.00700", "00700.HK")] == \
        ["SH.600519", "SZ.000001", "US.AAPL", "HK.00700", "HK.00700"]
    with pytest.raises(ProviderError, match="北交所"):
        FutuOpenD.code("430047.BJ")


def test_worker_hangs_and_exits_are_explained(fake, listening):
    p = fake.track(FutuOpenD())
    p.timeouts = {"test": 1.5}
    cfg = Config(p, {"port": listening}, {})
    fake.set(futu={"hang": True})
    t0 = time.monotonic()
    with pytest.raises(UpstreamError, match="没有回应"):
        p.test(cfg)
    assert time.monotonic() - t0 < 10 and not p.link.running
    fake.set(futu={"crash": True})
    with pytest.raises(UpstreamError, match="退出了（3）"):
        p.test(cfg)
    fake.set(futu={"qot_logined": True})
    assert p.test(cfg)["ok"]                                   # 下次重新起
    assert p.status.fail_count == 2 and p.status.ok_count == 1


def test_hub_releases_the_worker_when_settings_change(fake, listening, tmp_path):
    p = FutuOpenD()
    p.rpm = lambda cfg: 0.0
    hub = Hub(tmp_path / "hub", [p])
    try:
        assert hub.view("futu")["unavailable"] is None         # 替身包在 sys.path 上，算"装了"
        hub.update("futu", settings={"port": listening})
        assert hub.test("futu")["ok"] and p.link.running
        hub.update("futu", settings={"rpm": 30})               # 换了设置：停掉工作进程，下次按新设置连
        assert not p.link.running
        hub.update("futu", enabled=True)
        assert hub.test("futu")["ok"] and p.link.running
        hub.update("futu", enabled=False)                      # 关掉：也停掉
        assert not p.link.running
    finally:
        hub.close()


# ------------------------------------------------------------ 装没装、只读、只连本机 ----

def test_unavailable_explains_how_to_install(monkeypatch, tmp_path):
    monkeypatch.setattr(local.importlib.util, "find_spec", lambda name, *a, **k: None)
    mt5, ib, futu = MT5(), IBGateway(), FutuOpenD()
    if sys.platform != "win32":
        assert "只有 Windows 版" in mt5.unavailable()
    assert ib.unavailable() == "这台电脑上还没装 ib_async 这个 Python 包"
    assert futu.unavailable() == "这台电脑上还没装 futu-api 这个 Python 包"
    for p in (mt5, ib, futu):
        assert "pip install" in p.install and "不在必装的依赖里" in p.install
        assert "没有在真实环境里验证过" in p.verified and p.hosts == ("127.0.0.1",)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert "安装包里没有带 ib_async" in ib.unavailable()
    hub = Hub(tmp_path, [MT5(), IBGateway(), FutuOpenD()])
    view = {v["id"]: v for v in hub.overview()["providers"]}
    assert all(v["kind"] == "local" and v["unavailable"] and v["install"] for v in view.values())
    with pytest.raises(ProviderInputError, match="用不了"):
        hub.update("ib", enabled=True)
    assert "futu" in NO_ASSISTANT and "mt5" not in NO_ASSISTANT
    hub.close()


BANNED = ("order_send", "order_check", "orders_get", "positions_get", "placeOrder", "cancelOrder", "reqGlobalCancel",
          "reqPositions", "reqAccountSummary", "accountValues", "place_order", "modify_order", "cancel_all_order",
          "unlock_trade", "OpenSecTradeContext", "OpenHKTradeContext", "OpenUSTradeContext", "OpenCNTradeContext",
          "OpenFutureTradeContext", "symbol_select")


def test_no_trading_calls_in_the_code():
    for module in (local, local_worker):
        text = Path(module.__file__).read_text(encoding="utf-8")
        hits = [w for w in BANNED if w in text]
        assert not hits, f"{module.__name__} 里出现了 {hits}"


def test_worker_only_talks_to_loopback(monkeypatch, listening):
    for name in ("connect", "connect_ex"):                     # 先登记原来的，测完由 monkeypatch 放回去
        monkeypatch.setattr(socket.socket, name, getattr(socket.socket, name))
    monkeypatch.setattr(socket, "getaddrinfo", socket.getaddrinfo)
    local_worker.loopback_only()
    s = socket.socket()
    try:
        with pytest.raises(PermissionError, match="只连本机"):
            s.connect(("203.0.113.1", 80))
    finally:
        s.close()
    with pytest.raises(socket.gaierror):
        socket.getaddrinfo("example.invalid", 80)
    socket.create_connection(("127.0.0.1", listening), timeout=2).close()
    assert socket.getaddrinfo("localhost", 80)


def test_worker_env_drops_credential_like_names(monkeypatch):
    monkeypatch.setenv("FAKE_SERVICE_TOKEN", "x")
    monkeypatch.setenv("ANTHROPIC_FAKE_FOR_TEST", "y")
    monkeypatch.setenv("FAKE_PLAIN_SETTING", "z")
    env = local.worker_env()
    assert "FAKE_SERVICE_TOKEN" not in env and "ANTHROPIC_FAKE_FOR_TEST" not in env
    assert env["FAKE_PLAIN_SETTING"] == "z" and env["PYTHONIOENCODING"] == "utf-8"
