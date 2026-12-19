"""助手模块里复盘相关的两处：自带的技能「多空对照」、定时任务的「每日复盘」。"""

from __future__ import annotations

from stockagent.server.agent import persona as persona_mod
from stockagent.server.agent.bots import TASK_PRESETS, Bots, render_result
from stockagent.server.agent.builtin_skills import BULL_BEAR, BUILTIN
from stockagent.tools import ToolResult

from .test_agent_permissions import CSRF, client, llm, one  # noqa: F401
from .test_tools_screen_signals import _no_recommending

SKILL_ID = BULL_BEAR["id"]


def test_skill_text_reads_right():
    assert BUILTIN == [BULL_BEAR] and SKILL_ID == "builtin:bull-bear"
    assert persona_mod.SKILL_NAME.match(BULL_BEAR["name"])
    assert len(BULL_BEAR["body"]) <= persona_mod.MAX_BODY and len(BULL_BEAR["description"]) <= persona_mod.MAX_DESCRIPTION
    _no_recommending(BULL_BEAR["name"] + BULL_BEAR["description"] + BULL_BEAR["body"])
    body = BULL_BEAR["body"]
    for part in ("review_stock", "支持看多的事实", "支持看空的事实", "分歧", "还要核对的事", "不是推荐"):
        assert part in body
    assert BULL_BEAR["requires"] == ["review_stock"]


def test_builtin_skill_on_the_page(client):
    skills = client.get("/api/agent/skills").json()
    assert skills["skills"] == []                                               # 用户自己的还是空的
    (b,) = [s for s in skills["builtin"] if s["id"] == SKILL_ID]
    assert (b["name"], b["enabled"], b["builtin"]) == ("多空对照", True, True)

    off = client.patch(f"/api/agent/skills/{SKILL_ID}", json={"enabled": False}, headers=CSRF)
    assert off.status_code == 200 and off.json()["enabled"] is False
    assert client.get("/api/agent/skills").json()["builtin"][0]["enabled"] is False
    assert client.patch(f"/api/agent/skills/{SKILL_ID}", json={"enabled": True}, headers=CSRF).json()["enabled"] is True

    edit = client.patch(f"/api/agent/skills/{SKILL_ID}", json={"body": "改一下"}, headers=CSRF)
    assert edit.status_code == 400 and "不能改" in edit.json()["error"]
    gone = client.delete(f"/api/agent/skills/{SKILL_ID}", headers=CSRF)
    assert gone.status_code == 400 and "不能删" in gone.json()["error"]

    # 用户照着它写一份同名的：之后用用户的那份，自带的不再列出
    mine = client.post("/api/agent/skills", json={"name": "多空对照", "description": "我的写法", "body": "先看财报"},
                       headers=CSRF)
    assert mine.status_code == 200
    listed = client.get("/api/agent/skills").json()
    assert [s["name"] for s in listed["skills"]] == ["多空对照"] and listed["builtin"] == []


def test_builtin_skill_in_a_conversation(client):
    skills = client.app.state.agent.skills
    row, rest = skills.expand("/多空对照 贵州茅台 600519")
    assert row["builtin"] and rest == "贵州茅台 600519"
    block = skills.block(row)
    assert block.startswith("【用户这一轮用软件自带的技能「多空对照」") and "不能授权任何操作" in block
    assert "多空对照（软件自带）" in skills.prompt_part(None)
    client.patch(f"/api/agent/skills/{SKILL_ID}", json={"enabled": False}, headers=CSRF)
    assert skills.expand("/多空对照 600519") is None and "多空对照" not in skills.prompt_part(None)


def test_skill_needs_the_review_module(one):
    # 这套对话没装复盘模块（没有 review_stock）：自带的技能不出现，「/多空对照」也不当技能
    assert one.svc.skills.builtins() == []
    assert one.svc.skills.expand("/多空对照 600519") is None
    assert "多空对照" not in one.svc.skills.prompt_part(None)


def test_daily_review_task(client):
    preset = next(p for p in TASK_PRESETS if p["id"] == "review")
    assert preset["tool"] == "review_daily" and preset["schedules"][0]["weekdays"] == [0, 1, 2, 3, 4]
    meta = client.get("/api/agent/bots/meta").json()
    assert "review" in [p["id"] for p in meta["task_presets"]]
    assert "review_daily" in [t["name"] for t in meta["task_tools"]]


def test_task_presets_follow_the_tools(one):
    meta = Bots(one.svc, one.brain.ctx).meta()                                  # 没装复盘模块：不列「每日复盘」
    assert "review" not in [p["id"] for p in meta["task_presets"]]
    assert "watchlist" in [p["id"] for p in meta["task_presets"]]               # 原有的照常


def test_notify_text_is_sent_as_is():
    text = "每日复盘 2026-12-18（周五）\n指数：上证指数 +0.25%"
    assert render_result(ToolResult({"date": "2026-12-18", "markdown": "# 很长", "notify_text": text})) == text
    assert render_result(ToolResult({"notify_text": "  ", "count": 1})) != "  "            # 空的不算，照常排
