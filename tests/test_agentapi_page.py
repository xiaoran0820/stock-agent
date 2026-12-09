"""「工具和调用记录」页（stockagent/web/js/agentapi/，终端版方案 5.8 给人看的那一页）：
1. 写给人看的字守"不荐股"的用词规矩（逐个字符串查，注释不算）；
2. 页面调用的接口（js/agentapi/api.js 里写的路径）后端真的有，回的样子是页面要的；
3. 副作用标签、外部 AI 能不能调、结果、来源的名字不在页面里另写一份（取 GET /api/tools 的 labels）；
4. registry.js 里登记了这一页：要后端有 tools 这个功能（iPhone 版的后端没有）、不进导航；
5. 设置页「外部 AI」那一组（views/settings.js，界面会话的，ff59418）靠的几样没变：三栏的地址和名字、汇总接口的几个字段。
   这几样要改，先告诉界面会话（docs/terminal-ui-notes.md 3.7）。
前端没有测试框架，页面在浏览器里点过的记在 docs/terminal-server-notes.md「工具和调用记录页」。"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from .test_market2_wording import js_strings
from .test_research_wording import no_recommending

ROOT = Path(__file__).resolve().parents[1] / "stockagent"
PAGE = ROOT / "web" / "js" / "agentapi"
JS_FILES = sorted(PAGE.glob("*.js"))


def test_page_files_exist():
    assert {"view.js", "api.js", "calls.js", "catalog.js", "connect.js", "common.js"} <= {p.name for p in JS_FILES}
    assert (ROOT / "web" / "css" / "agentapi.css").exists()


@pytest.mark.parametrize("path", JS_FILES, ids=lambda p: p.name)
def test_no_recommending_words(path):
    for s in js_strings(path.read_text(encoding="utf-8")):
        no_recommending(s)


def test_label_names_come_from_the_backend():
    from stockagent.server.agent_api import calls, catalog
    names = (set(catalog.EFFECT_NAMES.values()) | set(catalog.ACCESS_NAMES.values()) | set(calls.STATE_NAMES.values())
             | set(calls.ORIGIN_NAMES.values()) | {catalog.SOURCE_SHARED})
    for path in JS_FILES:
        for s in js_strings(path.read_text(encoding="utf-8")):
            assert s.strip() not in names, f"{path.name} 里另写了一份「{s}」，应当取 labels"


def page_calls() -> list[tuple[str, str]]:
    src = (PAGE / "api.js").read_text(encoding="utf-8")
    out = [(m.group(1), m.group(2)[1:-1].split("?")[0])
           for m in re.finditer(r'request\("(GET|POST|DELETE|PUT)",\s*(`[^`]*`|"[^"]*")', src)]
    assert out and all("${" not in p for _, p in out)
    return out


def test_every_endpoint_exists_and_gives_what_the_page_reads(tmp_path):
    from stockagent.config import Settings
    from stockagent.server.app import create_app
    assert sorted(page_calls()) == [("GET", "/api/calls"), ("GET", "/api/calls/summary"), ("GET", "/api/tools")]
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path / "data", agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=False)
    with TestClient(create_app(settings), base_url="http://localhost:8000", client=("127.0.0.1", 50000)) as c:
        got = {path: c.request(method, path) for method, path in page_calls()}
        assert all(r.status_code == 200 for r in got.values()), {p: r.status_code for p, r in got.items()}
        cat = got["/api/tools"].json()
        assert {"tools", "labels", "mcp", "limit_chars"} <= set(cat)
        assert {"effects", "access", "origins", "states", "saves_result", "undoable", "installed", "assistant"} <= set(cat["labels"])
        for t in cat["tools"]:
            assert {"name", "title", "description", "effects", "input_schema", "source", "source_name", "mcp", "builtin",
                    "saves_result", "undoable"} <= set(t)
        assert {"url", "command", "auth", "protocol_versions", "notes"} <= set(cat["mcp"])
        # 设置页「外部 AI」那几行按这几个 id 取名字、数个数（views/settings.js 的 loadTools）
        assert all({"id", "name"} <= set(x) for x in cat["labels"]["access"] + cat["labels"]["states"])
        assert {"open", "approval", "closed"} <= {x["id"] for x in cat["labels"]["access"]}
        assert {"error", "not_run"} <= {x["id"] for x in cat["labels"]["states"]}
        assert cat["tools"] and all(t["mcp"] in {"open", "approval", "closed"} for t in cat["tools"])
        assert {"calls", "more", "retention_days"} <= set(got["/api/calls"].json())
        # total、by_state、last、retention_days 设置页也在用（「外部 AI」那几行的小字）
        assert {"total", "by_state", "by_origin", "tools", "last", "retention_days"} <= set(got["/api/calls/summary"].json())
        assert "tools" in c.get("/api/status").json()["features"]


def test_registered_in_the_shell():
    src = (ROOT / "web" / "js" / "registry.js").read_text(encoding="utf-8")
    line = next(x for x in src.splitlines() if 'id: "tools"' in x)
    assert 'need: "tools"' in line and 'backend: "agent_api"' in line and "nav: false" in line
    assert 'import("./agentapi/view.js")' in line and '"/css/agentapi.css"' in line


# 设置页「外部 AI」每栏一行，链到 #/tools/<地址>，名字和这一页的标签一样（views/settings.js 的 TOOLS_TABS，界面会话的）
SETTINGS_USES_TABS = [("calls", "调用记录"), ("catalog", "工具目录"), ("mcp", "外部 AI 接入")]


def test_what_the_settings_page_relies_on():
    """设置页照这一页的三栏做入口：地址（#/tools/calls、catalog、mcp）和名字要是它写的那样。改了要先告诉界面会话。"""
    src = (PAGE / "view.js").read_text(encoding="utf-8")
    m = re.search(r"const TABS = (\[.*?\]);", src)
    assert m, "view.js 里找不到 TABS"
    assert [tuple(t) for t in json.loads(m.group(1))] == SETTINGS_USES_TABS
    assert re.search(r"const PARTS = \{ calls: CallsPart, catalog: CatalogPart, mcp: ConnectPart \};", src)
