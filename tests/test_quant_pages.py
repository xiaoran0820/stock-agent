"""研究页（stockagent/web/js/quant/）：
1. 写给人看的字守"不荐股"的用词规矩（和后端 tests/test_research_wording.py 同一条规矩，逐个字符串查，注释不算）；
2. 页面调用的每个接口（js/quant/api.js 里写的路径和方法）后端真的有：接口改了名、页面没跟上时这里报出来，
   不用等到在浏览器里点到那一下。"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from .test_market2_wording import js_strings
from .test_research_wording import no_recommending

ROOT = Path(__file__).resolve().parents[1] / "stockagent"
QUANT = ROOT / "web" / "js" / "quant"
JS_FILES = sorted(QUANT.glob("*.js"))


def test_pages_exist():
    assert (QUANT / "view.js").exists() and (QUANT / "api.js").exists()
    assert (ROOT / "web" / "css" / "quant.css").exists()


@pytest.mark.parametrize("path", JS_FILES, ids=lambda p: p.name)
def test_no_recommending_words(path):
    for s in js_strings(path.read_text(encoding="utf-8")):
        no_recommending(s)


def test_discipline_comes_from_meta():
    """"策略是纪律，不是预测"和项目的结论从 GET meta 取（后端只有一份），页面不另写一份。"""
    src = (QUANT / "common.js").read_text(encoding="utf-8")
    assert "meta.disclaimer" in src and "meta.conclusion" in src
    for path in JS_FILES:
        for s in js_strings(path.read_text(encoding="utf-8")):
            assert "35 种强化学习练法" not in s, path.name


def page_calls() -> list[tuple[str, str]]:
    """api.js 里页面用到的接口：(方法, 路径)。${enc(x)} 换成 {x}，${qs(...)} 去掉；只给出地址的（导出 CSV）当 GET。"""
    src = (QUANT / "api.js").read_text(encoding="utf-8")
    out = []
    for m in re.finditer(r'call\("(GET|POST|DELETE|PUT)",\s*(`[^`]*`|"[^"]*")', src):
        out.append((m.group(1), m.group(2)[1:-1]))
    for m in re.finditer(r"Url: \([^)]*\) => (`[^`]*`)", src):
        out.append(("GET", m.group(1)[1:-1]))
    calls = []
    for method, path in out:
        path = path.replace("${R}", "/api/research")
        path = re.sub(r"\$\{qs\(.*?\)\}", "", path)
        path = re.sub(r"\$\{enc\((\w+)\)\}", r"{\1}", path)
        assert "${" not in path, path
        calls.append((method, path))
    return calls


def test_page_calls_parsed():
    calls = page_calls()
    assert len(calls) >= 35
    assert ("GET", "/api/research/meta") in calls and ("POST", "/api/runtime/notebooks") in calls
    assert ("GET", "/api/research/export/panel") in calls


def test_every_endpoint_exists(tmp_path):
    from fastapi import FastAPI

    from stockagent.config import Settings
    from stockagent.server import registry
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path, agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=False)
    app = FastAPI()
    deps = registry.Deps(app=app, settings=settings, store=None, ctx=None, profiles=None, brain=None, chat=None)
    mods = [m for m in registry.MODULES if m[0] in ("research", "runtime")]
    assert len(mods) == 2
    registry.register_all(deps, mods)
    routes = []
    for r in app.routes:
        methods = getattr(r, "methods", None) or set()
        pattern = "^" + re.sub(r"\{[^}]+\}", "[^/]+", r.path) + "$"
        routes.append((methods, re.compile(pattern)))
    missing = []
    for method, path in page_calls():
        concrete = re.sub(r"\{\w+\}", "x", path)
        if not any(method in methods and rx.match(concrete) for methods, rx in routes):
            missing.append(f"{method} {path}")
    assert not missing, "页面调用的接口后端没有：" + "；".join(missing)
