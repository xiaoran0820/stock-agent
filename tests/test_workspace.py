"""工作区模块（server/workspace）：存取、校验、版本号冲突、坏文件、装在真实的应用上。不联网。"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from stockagent.config import Settings
from stockagent.server.app import create_app
from stockagent.server.workspace import store as ws

CSRF = {"X-Requested-With": "stockagent"}          # 写操作要带（server/auth.py）

LAYOUT = {"type": "split", "dir": "row", "sizes": [3, 1], "children": [
    {"type": "group", "id": "g1", "tabs": ["market", "pa"], "active": "pa"},
    {"type": "split", "dir": "col", "sizes": [1, 1], "children": [
        {"type": "group", "id": "g2", "tabs": ["news"], "active": "news"},
        {"type": "group", "id": "g3", "tabs": ["backtest", "screen"], "active": "nope"},
    ]},
]}


@pytest.fixture
def client(tmp_path):
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path / "data", agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=False)
    with TestClient(create_app(settings), base_url="http://localhost:8000", client=("127.0.0.1", 50000),
                    headers=CSRF) as c:
        c.data_dir = settings.data_dir
        yield c


def test_module_is_registered(client):
    mods = {m["id"]: m for m in client.get("/api/modules").json()["modules"]}
    assert mods["workspace"]["ok"] and mods["workspace"]["features"] == ["workspace"]
    assert "workspace" in client.get("/api/status").json()["features"]


def test_create_read_update_delete(client):
    r = client.post("/api/workspace/workspaces", json={"name": "  看盘   日常 ", "layout": LAYOUT,
                                                       "args": {"market": "600519.SH", "chart": "不在布局里的丢掉"},
                                                       "settings": {"theme": "light"}})
    assert r.status_code == 201
    w = r.json()
    assert w["name"] == "看盘 日常" and w["rev"] == 1 and w["id"].startswith("w_")
    assert w["args"] == {"market": "600519.SH"} and w["settings"] == {"theme": "light"}
    assert w["layout"]["sizes"] == [0.75, 0.25]
    assert w["layout"]["children"][1]["children"][1]["active"] == "backtest"     # 认不出的 active 换成第一个
    assert client.get(f"/api/workspace/workspaces/{w['id']}").json() == w

    r = client.put(f"/api/workspace/workspaces/{w['id']}", json={"rev": 1, "name": "改名"})
    assert r.status_code == 200 and r.json()["name"] == "改名" and r.json()["rev"] == 2
    assert r.json()["layout"] == w["layout"] and r.json()["settings"] == {"theme": "light"}     # 没给的不动

    one = {"type": "group", "id": "g1", "tabs": ["pa"], "active": "pa"}
    r = client.put(f"/api/workspace/workspaces/{w['id']}", json={"rev": 2, "layout": one})
    assert r.json()["args"] == {}                       # 布局里没有行情了，它的地址也去掉
    assert r.json()["rev"] == 3

    listed = client.get("/api/workspace/workspaces").json()
    assert [x["id"] for x in listed["workspaces"]] == [w["id"]] and listed["limit"] == ws.MAX_WORKSPACES
    assert listed["notice"] == ""

    assert client.delete(f"/api/workspace/workspaces/{w['id']}").json() == {"deleted": w["id"]}
    assert client.get(f"/api/workspace/workspaces/{w['id']}").status_code == 404
    assert client.delete(f"/api/workspace/workspaces/{w['id']}").status_code == 404


def test_stale_revision_is_a_conflict_and_changes_nothing(client):
    w = client.post("/api/workspace/workspaces", json={"name": "甲", "layout": LAYOUT}).json()
    client.put(f"/api/workspace/workspaces/{w['id']}", json={"rev": 1, "name": "另一台设备改的"})
    before = (client.data_dir / ws.FILE_NAME).read_text(encoding="utf-8")
    r = client.put(f"/api/workspace/workspaces/{w['id']}", json={"rev": 1, "name": "这台设备改的"})
    assert r.status_code == 409
    assert r.json()["current"]["name"] == "另一台设备改的" and r.json()["current"]["rev"] == 2
    assert (client.data_dir / ws.FILE_NAME).read_text(encoding="utf-8") == before
    # 用户选了"用我的覆盖"：拿现在的版本号再存一次
    r = client.put(f"/api/workspace/workspaces/{w['id']}", json={"rev": 2, "name": "这台设备改的"})
    assert r.status_code == 200 and r.json()["rev"] == 3


@pytest.mark.parametrize("body, words", [
    ({"name": "", "layout": LAYOUT}, "不能是空的"),
    ({"name": "x" * 41, "layout": LAYOUT}, "最多 40 个字"),
    ({"name": "a\x07b", "layout": LAYOUT}, "控制字符"),
    ({"name": 3, "layout": LAYOUT}, "一段文字"),
    ({"name": "甲", "layout": {"type": "split", "dir": "diag", "sizes": [1, 1], "children": []}}, "左右分"),
    ({"name": "甲", "layout": {"type": "split", "dir": "row", "sizes": [1], "children": [
        {"type": "group", "id": "g1", "tabs": ["pa"]}]}}, "2 到 8 块"),
    ({"name": "甲", "layout": {"type": "split", "dir": "row", "sizes": [1, -1], "children": [
        {"type": "group", "id": "g1", "tabs": ["pa"]}, {"type": "group", "id": "g2", "tabs": ["news"]}]}}, "正数"),
    ({"name": "甲", "layout": {"type": "split", "dir": "row", "sizes": [1, True], "children": [
        {"type": "group", "id": "g1", "tabs": ["pa"]}, {"type": "group", "id": "g2", "tabs": ["news"]}]}}, "正数"),
    ({"name": "甲", "layout": {"type": "split", "dir": "row", "sizes": [1, 1], "children": [
        {"type": "group", "id": "g1", "tabs": ["pa"]}, {"type": "group", "id": "g2", "tabs": ["pa"]}]}}, "出现了两次"),
    ({"name": "甲", "layout": {"type": "split", "dir": "row", "sizes": [1, 1], "children": [
        {"type": "group", "id": "g1", "tabs": ["pa"]}, {"type": "group", "id": "g1", "tabs": ["news"]}]}}, "重复了"),
    ({"name": "甲", "layout": {"type": "group", "id": "g1", "tabs": []}}, "至少要有一个"),
    ({"name": "甲", "layout": {"type": "group", "id": "g1", "tabs": ["../etc"]}}, "模块编号不对"),
    ({"name": "甲", "layout": {"type": "group", "id": "g 1", "tabs": ["pa"]}}, "编号不对"),
    ({"name": "甲", "layout": {"type": "frame"}}, "split 和 group"),
    ({"name": "甲", "layout": "pa"}, "格式不对"),
    ({"name": "甲", "layout": LAYOUT, "settings": {"ai_key": "x"}}, "只能全局设置"),
    ({"name": "甲", "layout": LAYOUT, "settings": {"theme": "pink"}}, "dark / light / auto"),
    ({"name": "甲", "layout": LAYOUT, "args": {"market": "x" * 301}}, "最多 300 个字"),
    ({"name": "甲", "layout": LAYOUT, "args": ["market"]}, "{模块: 参数}"),
])
def test_bad_requests_are_explained(client, body, words):
    r = client.post("/api/workspace/workspaces", json=body)
    assert r.status_code == 400 and words in r.json()["error"]
    assert client.get("/api/workspace/workspaces").json()["workspaces"] == []


def test_too_deep_and_too_many_groups():
    node = {"type": "group", "id": "g0", "tabs": ["pa"]}
    for i in range(ws.MAX_DEPTH):
        node = {"type": "split", "dir": "row", "sizes": [1, 1],
                "children": [node, {"type": "group", "id": f"x{i}", "tabs": [f"m{i}"]}]}
    with pytest.raises(ws.WorkspaceError, match="最多分 6 层"):
        ws.clean_layout(node)
    wide = {"type": "split", "dir": "row", "sizes": [1] * 8, "children": [
        {"type": "split", "dir": "col", "sizes": [1, 1, 1], "children": [
            {"type": "group", "id": f"g{i}{j}", "tabs": [f"m{i}{j}"]} for j in range(3)]} for i in range(8)]}
    with pytest.raises(ws.WorkspaceError, match="最多 16 组"):
        ws.clean_layout(wide)


def test_sizes_are_normalised_with_a_floor():
    out = ws._normalize([1, 1000])
    assert out[0] == ws.MIN_SIZE and abs(sum(out) - 1) < 1e-9
    out = ws._normalize([0.001, 0.001, 10])
    assert out[0] == out[1] == ws.MIN_SIZE and abs(sum(out) - 1) < 1e-9
    assert ws._normalize([2, 2, 4]) == [0.25, 0.25, 0.5]


def test_duplicate_names_and_copies(client):
    w = client.post("/api/workspace/workspaces", json={"name": "研究", "layout": LAYOUT,
                                                       "args": {"pa": "00700.HK"}, "settings": {"updown": "green-up"}}).json()
    a = client.post(f"/api/workspace/workspaces/{w['id']}/duplicate").json()
    b = client.post(f"/api/workspace/workspaces/{w['id']}/duplicate", json={}).json()
    assert (a["name"], b["name"]) == ("研究 副本", "研究 副本 2")
    assert a["id"] != w["id"] and a["rev"] == 1
    assert (a["layout"], a["args"], a["settings"]) == (w["layout"], w["args"], w["settings"])
    c = client.post(f"/api/workspace/workspaces/{w['id']}/duplicate", json={"name": "自己起的"}).json()
    assert c["name"] == "自己起的"
    long = client.post("/api/workspace/workspaces", json={"name": "长" * 40, "layout": LAYOUT}).json()
    d = client.post(f"/api/workspace/workspaces/{long['id']}/duplicate").json()
    assert len(d["name"]) <= ws.NAME_MAX and d["name"].endswith(" 副本")
    assert client.post("/api/workspace/workspaces/w_nothere/duplicate").status_code == 404


def test_duplicate_takes_what_is_on_screen(client):
    """页面上有没保存的改动时，副本照眼前的样子：给了的 layout / args 用给的，没给的照存着的；给的照样校验。"""
    w = client.post("/api/workspace/workspaces", json={"name": "研究", "layout": LAYOUT,
                                                       "args": {"pa": "00700.HK"}, "settings": {"updown": "green-up"}}).json()
    now = {"type": "group", "id": "g1", "tabs": ["pa", "chart"], "active": "chart"}
    a = client.post(f"/api/workspace/workspaces/{w['id']}/duplicate",
                    json={"layout": now, "args": {"chart": "sh600519", "market": "不在布局里"}}).json()
    assert a["layout"] == now and a["args"] == {"chart": "sh600519"}
    assert a["settings"] == {"updown": "green-up"}          # 没给，照原来的
    b = client.post(f"/api/workspace/workspaces/{w['id']}/duplicate", json={"layout": now}).json()
    assert b["args"] == {"pa": "00700.HK"}                  # 原来的地址里还在布局里的留着
    bad = client.post(f"/api/workspace/workspaces/{w['id']}/duplicate", json={"layout": {"type": "group", "id": "g1", "tabs": []}})
    assert bad.status_code == 400
    assert client.get(f"/api/workspace/workspaces/{w['id']}").json() == w   # 原来的不动


def test_limit(tmp_path):
    store = ws.WorkspaceStore(tmp_path)
    one = {"type": "group", "id": "g1", "tabs": ["pa"]}
    for i in range(ws.MAX_WORKSPACES):
        store.create({"name": f"第 {i} 个", "layout": one})
    with pytest.raises(ws.WorkspaceError, match="最多存 50 个"):
        store.create({"name": "多一个", "layout": one})


def test_survives_restart_and_leaves_no_temp_files(tmp_path):
    store = ws.WorkspaceStore(tmp_path)
    w = store.create({"name": "甲", "layout": LAYOUT, "settings": {"theme": "dark"}})
    store.update(w["id"], {"rev": 1, "args": {"news": "x"}})
    again = ws.WorkspaceStore(tmp_path)
    assert again.list() == store.list() and again.get(w["id"])["args"] == {"news": "x"}
    assert sorted(p.name for p in tmp_path.iterdir()) == [ws.FILE_NAME]
    saved = json.loads((tmp_path / ws.FILE_NAME).read_text(encoding="utf-8"))
    assert saved["version"] == 1 and saved["workspaces"][0]["rev"] == 2


def test_broken_file_is_set_aside_not_lost(tmp_path):
    (tmp_path / ws.FILE_NAME).write_text("{坏了", encoding="utf-8")
    store = ws.WorkspaceStore(tmp_path)
    assert store.list() == [] and "另存为" in store.notice
    backups = [p for p in tmp_path.iterdir() if p.name.startswith(ws.FILE_NAME + ".broken-")]
    assert len(backups) == 1 and backups[0].read_text(encoding="utf-8") == "{坏了"
    store.create({"name": "新的", "layout": {"type": "group", "id": "g1", "tabs": ["pa"]}})
    assert [w["name"] for w in ws.WorkspaceStore(tmp_path).list()] == ["新的"]


def test_bad_records_are_skipped_and_reported(tmp_path):
    good = {"id": "w_1", "name": "好的", "layout": {"type": "group", "id": "g1", "tabs": ["pa"]}, "rev": 4}
    bad = {"id": "w_2", "name": "坏的", "layout": {"type": "group", "id": "g1", "tabs": ["pa", "pa"]}}
    (tmp_path / ws.FILE_NAME).write_text(json.dumps({"version": 1, "workspaces": [good, bad, "x"]}), encoding="utf-8")
    store = ws.WorkspaceStore(tmp_path)
    assert [w["id"] for w in store.list()] == ["w_1"] and store.get("w_1")["rev"] == 4
    assert "2 个工作区的格式不对" in store.notice


def test_empty_workspace(client):
    """面板都关掉了、或者刚新建还没加模块：布局是 null，照样能存、能改回来、能复制。"""
    r = client.post("/api/workspace/workspaces", json={"name": "空的"})
    assert r.status_code == 201
    w = r.json()
    assert w["layout"] is None and w["args"] == {}
    one = {"type": "group", "id": "g1", "tabs": ["pa"], "active": "pa"}
    w = client.put(f"/api/workspace/workspaces/{w['id']}", json={"rev": 1, "layout": one, "args": {"pa": "00700.HK"}}).json()
    assert w["layout"]["tabs"] == ["pa"] and w["args"] == {"pa": "00700.HK"}
    w = client.put(f"/api/workspace/workspaces/{w['id']}", json={"rev": 2, "layout": None}).json()
    assert w["layout"] is None and w["args"] == {}           # 面板没了，地址也去掉
    copy = client.post(f"/api/workspace/workspaces/{w['id']}/duplicate", json={"layout": None}).json()
    assert copy["layout"] is None
    store = ws.WorkspaceStore(client.data_dir)                # 重启以后读回来也是空的那个
    assert [x["layout"] for x in store.list() if x["id"] == w["id"]] == [None]


def test_settings_keys_match_the_page():
    """能在工作区里单独改的设置：后端认的和页面上列的是同一份（页面在 web/js/workspace/settings.js 的 SCOPED）。"""
    import re
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "stockagent/web/js/workspace/settings.js").read_text(encoding="utf-8")
    block = src.split("export const SCOPED = {", 1)[1].split("\n};", 1)[0]
    page = {}
    for line in block.splitlines():
        m = re.match(r"  (\w+): \{.*values: (\[[^\]]*\])", line)
        if m:
            page[m.group(1)] = tuple(json.loads(m.group(2)))
    assert page == ws.SETTINGS
