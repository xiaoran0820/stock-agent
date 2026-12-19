"""复盘模块的接口（/api/review/*）和给助手的两个工具（review_daily、review_stock）。整个应用照常起来，
复盘模块取数的那一头换成替身（tests/test_review_fakes.py），不联网。"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from .test_review_fakes import DAY, full_registry, install_history, install_signals, install_stock_data
from .test_tools_screen_signals import _no_recommending
from stockagent.config import Settings
from stockagent.server.app import create_app
from stockagent.server.review import daily, stock

CSRF = {"X-Requested-With": "stockagent"}
WATCH = [{"symbol": "600519.SH", "name": "贵州茅台"}, {"symbol": "00700.HK", "name": "腾讯控股"}]


@pytest.fixture()
def client(tmp_path, monkeypatch):
    install_history(monkeypatch)
    install_signals(monkeypatch, {"600519.SH": {"ma_cross": ("hold", True)}})
    install_stock_data(monkeypatch)
    monkeypatch.setattr(stock, "_event_cache", {})
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path / "data", agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=False)
    with TestClient(create_app(settings), base_url="http://localhost:8000", client=("127.0.0.1", 50000),
                    headers=CSRF) as c:
        reg = full_registry()
        state = c.app.state.review
        state["daily"].src = daily.Sources(read=reg.read, watchlist=lambda: list(WATCH))   # 别的模块换成替身
        state["stocks"].read = reg.read
        c.reg = reg
        yield c


def test_module_is_up(client):
    assert "review" in client.get("/api/status").json()["features"]
    mod = next(m for m in client.get("/api/modules").json()["modules"] if m["id"] == "review")
    assert mod["ok"] and mod["tools"] == ["review_daily", "review_stock"]
    meta = client.get("/api/review/meta").json()
    assert meta["stored"] == 0 and len(meta["checklist"]) == 23 and meta["results"]["na"] == "不适用"


def test_daily_flow(client):
    assert client.get("/api/review/daily/list").json() == {"items": [], "total": 0}
    first = client.post("/api/review/daily", json={})
    assert first.status_code == 200, first.text
    data = first.json()
    assert data["generated"] is True and data["report"]["date"] == DAY
    assert data["markdown"].startswith(f"# 每日复盘 · {DAY}") and data["notify_text"].startswith(f"每日复盘 {DAY}")
    again = client.post("/api/review/daily").json()                         # 不带请求体也行
    assert again["generated"] is False and again["report"]["generated_at"] == data["report"]["generated_at"]
    assert client.post("/api/review/daily", json={"refresh": True}).json()["generated"] is True

    listed = client.get("/api/review/daily/list?limit=5").json()
    assert listed["total"] == 1 and listed["items"][0]["date"] == DAY and listed["items"][0]["headline"]
    one = client.get(f"/api/review/daily/{DAY}").json()
    assert one["report"]["date"] == DAY and "markdown" in one
    md = client.get(f"/api/review/daily/{DAY}/markdown")
    assert md.status_code == 200 and md.headers["content-type"].startswith("text/markdown")
    assert "content-disposition" not in md.headers and md.text.startswith("# 每日复盘")
    dl = client.get(f"/api/review/daily/{DAY}/markdown?download=true")
    assert dl.headers["content-disposition"] == f'attachment; filename="daily-review-{DAY}.md"'

    assert client.get("/api/review/daily/2026-12-01").status_code == 404
    assert client.get("/api/review/daily/12-18").status_code == 400
    assert client.get("/api/review/daily/list?before=yesterday").status_code == 400
    assert client.get(f"/api/review/daily/{DAY}x/markdown").status_code == 400


def test_daily_without_a_date(client, monkeypatch):
    install_history(monkeypatch, fail={"000001.SH": "HTTP 501"})
    r = client.post("/api/review/daily", json={})
    assert r.status_code == 400 and "上证指数的日 K 没取到" in r.json()["error"]


def test_stock_endpoint(client, monkeypatch):
    r = client.get("/api/review/stock/600519")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["symbol"] == "600519.SH" and body["name"] == "贵州茅台" and len(body["checklist"]) == 23
    monkeypatch.setattr(stock.ds, "search", lambda query, limit=10: [])
    bad = client.get("/api/review/stock/没有这只")
    assert bad.status_code == 400 and "没有找到" in bad.json()["error"]


def test_tools(client):
    reg = client.app.state.modules
    out = reg.read("review_daily", {})
    assert out["date"] == DAY and out["markdown"].startswith("# 每日复盘") and out["notify_text"]
    assert len(json.dumps(out, ensure_ascii=False, separators=(",", ":"))) < 20_000
    stored = reg.read("review_daily", {"date": DAY})
    assert stored["date"] == DAY and "没有新的日 K" not in stored["notify_text"]     # 查以前某一天的不说「今天休市」
    with pytest.raises(ValueError, match=f"没有 2026-12-01 的复盘：只存生成过的那几天，最近的是 {DAY}"):
        reg.read("review_daily", {"date": "2026-12-01"})
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        reg.read("review_daily", {"date": "昨天"})

    got = reg.read("review_stock", {"symbol": "600519"})
    assert got["symbol"] == "600519.SH" and got["reminder"] and "titles" not in got
    assert len(json.dumps(got, ensure_ascii=False, separators=(",", ":"), default=str)) < 20_000
    with pytest.raises(ValueError, match="缺少参数 symbol"):
        reg.read("review_stock", {})

    specs = {t["name"]: t for t in reg.tools() if t["name"].startswith("review_")}
    assert set(specs) == {"review_daily", "review_stock"}
    for spec in specs.values():
        assert spec["effects"] == ["read"]
        _no_recommending(spec["title"] + spec["description"] + json.dumps(spec["input_schema"], ensure_ascii=False))
    _no_recommending(out["markdown"] + out["notify_text"] + out["reminder"])
