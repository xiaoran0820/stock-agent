"""盘面的用词：工具说明、脚注、返回里的提示都守 docs/qfin-plan.md 第 3 节和 tests/test_tools_screen_signals.py 同一条规矩——
不出现"推荐 / 建议买入 / 建议卖出 / 目标价 / 必涨 / 稳赚"（"不是推荐"这种否定说法除外），并且写明只是已经发生的事实。"""

from __future__ import annotations

import json
from pathlib import Path

from stockagent.server.pulse import api, texts
from tests.test_pulse_fakes import make_pulse, pulse_net  # noqa: F401
from tests.test_tools_screen_signals import _no_recommending

WEB = Path(__file__).resolve().parent.parent / "stockagent" / "web"


def test_tool_texts():
    for spec in api.TOOL_SPECS:
        _no_recommending(spec["title"] + spec["description"])
        assert "不是推荐" in spec["description"] and "只读" in spec["description"]
        assert spec["effects"] == ["read"]
        json.dumps(spec["input_schema"])
    flow_tools = [s for s in api.TOOL_SPECS if s["name"] in ("pulse_summary", "pulse_sector_flow", "pulse_stock_flow")]
    assert all("不知道到底是谁在买" in s["description"] for s in flow_tools)


def test_footnotes():
    for tab in texts.TABS:
        notes = texts.tab_notes(tab)
        for n in notes:
            _no_recommending(n)
        assert notes[-1] == texts.FACTS_ONLY
    assert any("不是真的知道谁在买" in n for n in texts.tab_notes("flow"))
    for word, text in texts.TERMS.items():
        _no_recommending(word + text)
    assert not any("游资" in n and "不" not in n for n in texts.tab_notes("billboard"))   # 只说"不贴游资标签"


def test_returned_notes(pulse_net):
    p = make_pulse()
    blobs = [p.summary(None), p.stock("000721"), p.billboard(None), p.seats("2026-12-18", "002630"),
             p.sector_flow("hy", 5), p.stock_flow(make_pulse().stock_symbol("000721"))]
    for b in blobs:
        for n in b.get("notes") or []:
            _no_recommending(n)
        _no_recommending(json.dumps(b, ensure_ascii=False))


def test_page_texts():
    for path in sorted((WEB / "js" / "pulse").glob("*.js")):
        _no_recommending(path.read_text(encoding="utf-8"))
