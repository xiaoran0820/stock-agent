"""助手模块第 5 项：用量账本（按对话 / 模型 / 天）、用户自己填的价格、每月上限。

模拟服务每次回答报 1200 个输入 token、50 个输出 token（Anthropic 格式是 1000 输入 + 200 读缓存，按输入算）。
价格按每百万 token 填：输入 2、输出 8 时，一次回答记 1200×2/1e6 + 50×8/1e6 = 0.0028。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from stockagent.aiprofile import ProfileStore
from stockagent.server.app import create_app
from stockagent.brain import oneshot
from stockagent.server.agent.usage import Usage, UsageError, money
from stockagent.server.agent.db import AgentDB

from .fake_llm import CALL_TEXT, GOOD_KEY, M2
from .test_agent_permissions import (ADD_MAOTAI, CSRF, app_settings, client, clear_watchlist, llm, one,  # noqa: F401
                                     rig)

ONE_ANSWER = 1200 * 2 / 1e6 + 50 * 8 / 1e6


def test_nothing_is_priced_until_the_user_fills_it_in():
    usage = Usage(AgentDB(":memory:"))
    assert usage.prices() == [] and usage.settings() == {"currency": "CNY", "cap": None}
    assert usage.record("deepseek", "deepseek-chat", 1000, 10) is None        # 没填价格：只记 token
    assert usage.spent() == 0 and usage.check("deepseek", "deepseek-chat") == ""
    assert usage.record("deepseek", "deepseek-chat", 0, 0) is None            # 服务商没报用量的不记
    assert usage.summary()["requests"] == 1
    for bad in (("", "m", 1, 1), ("p", "a b", 1, 1), ("p", "m", -1, 1), ("p", "m", "x", 1), ("p", "m", 1, 1e9),
                ("p", "m", float("nan"), 1)):
        with pytest.raises(UsageError):
            usage.set_price(*bad)
    for bad in ({"currency": "EUR"}, {"cap": 0}, {"cap": -5}, {"cap": "lots"}):
        with pytest.raises(UsageError):
            usage.set_settings(**bad)
    assert money(0.0028, "CNY") == "¥0.0028" and money(12.5, "USD") == "$12.50" and money(None, "CNY") == "—"


def test_every_answer_is_recorded_by_conversation_model_and_day(rig):
    usage = rig.svc.usage
    clear_watchlist(rig.store)
    cid = rig.new()
    rig.say(cid, "PLAIN 你好")                                                 # 还没填价格：记 token，不记金额
    usage.set_price("other", "test-model", 2.0, 8.0)
    rig.say(cid, ADD_MAOTAI)                                                   # 调一次工具：请求模型两次
    total = usage.conversation_total(cid)
    assert (total["requests"], total["input_tokens"], total["output_tokens"], total["unpriced"]) == (3, 3600, 150, 1)
    assert total["cost"] == pytest.approx(2 * ONE_ANSWER)
    assert rig.svc.view(cid)["usage"] == total
    summary = usage.summary(None, lambda c: "标题" if c == cid else "")
    assert summary["spent"] == pytest.approx(2 * ONE_ANSWER) and summary["unpriced_requests"] == 1
    assert [(m["provider"], m["model"], m["requests"]) for m in summary["by_model"]] == [("other", "test-model", 3)]
    assert len(summary["by_day"]) == 1 and summary["by_day"][0]["requests"] == 3
    assert [(c["conversation_id"], c["purpose"], c["title"]) for c in summary["by_conversation"]] == [(cid, "对话", "标题")]
    usage.set_price("other", "test-model", 100.0, 100.0)                       # 改价格不回头改旧账
    assert usage.conversation_total(cid)["cost"] == pytest.approx(2 * ONE_ANSWER)
    rig.chat.delete(cid)                                                       # 删了对话，账还在
    assert usage.summary()["requests"] == 3


def test_monthly_cap_stops_new_turns_and_says_why(one):
    usage = one.svc.usage
    usage.set_price("other", "test-model", 2.0, 8.0)
    usage.set_settings(cap=0.005)
    cid = one.new()
    one.say(cid, "PLAIN 一")
    _, messages = one.say(cid, "PLAIN 二")                                      # 开始时 0.0028 < 0.005，可以；之后到了上限
    assert messages[-1]["content"]["text"] == M2
    sent = len(one.llm.bodies)
    _, messages = one.say(cid, "PLAIN 三")
    assert messages[-1]["kind"] == "error" and "本月用量已经到了你设的上限" in messages[-1]["content"]["text"]
    assert "¥0.0056" in messages[-1]["content"]["text"] and "¥0.0050" in messages[-1]["content"]["text"]
    assert len(one.llm.bodies) == sent                                         # 没有再请求模型
    usage.set_settings(cap=1.0)                                                # 调高以后接着能用
    assert one.say(cid, "PLAIN 四")[1][-1]["content"]["text"] == M2
    assert usage.set_settings(clear_cap=True)["cap"] is None


def test_cap_reached_in_the_middle_of_a_turn_stops_before_the_next_tool(one):
    usage = one.svc.usage
    usage.set_price("other", "test-model", 2.0, 8.0)
    usage.set_settings(cap=0.002)                                              # 第一次回答就花过了上限
    cid = one.new()
    _, messages = one.say(cid, 'CALL get_quotes {"symbols": ["600519"]}')
    assert len(one.llm.bodies) == 1                                            # 工具没执行，也没有第二次请求
    assert any(m["kind"] == "text" and m["content"]["text"] == CALL_TEXT for m in messages)   # 花钱拿到的回答照常显示
    tool = next(m for m in messages if m["kind"] == "tool")
    assert tool["content"]["status"] == "error" and "上限" in tool["content"]["error"]
    assert any(m["kind"] == "notice" and "上限" in m["content"]["text"] for m in messages)


def test_cap_without_a_price_for_the_model_in_use_refuses(one):
    usage = one.svc.usage
    usage.set_settings(cap=1.0)
    cid = one.new()
    _, messages = one.say(cid, "PLAIN 你好")
    assert messages[-1]["kind"] == "error" and "「other / test-model」还没有填价格" in messages[-1]["content"]["text"]
    assert one.llm.bodies == []
    usage.set_price("other", "test-model", 1.0, 1.0)
    assert one.say(cid, "PLAIN 你好")[1][-1]["content"]["text"] == M2
    one.svc.update(cid, {"model": "test-model-pro"})                           # 这段对话单独换了模型：那个模型也要有价格
    _, messages = one.say(cid, "PLAIN 再问")
    assert "「other / test-model-pro」还没有填价格" in messages[-1]["content"]["text"]


def test_http_usage_pages_and_oneshot_hooks(client, llm):
    assert ours()                                                              # 助手模块挂上了一次性补全的检查和记账
    body = {"provider": "other", "format": "openai", "base_url": llm.url + "/v1", "model": "test-model",
            "api_key": GOOD_KEY}
    assert client.put("/api/ai", json=body, headers=CSRF).status_code == 200
    settings, profiles = client.app.state.settings, ProfileStore(client.data_dir)
    sent = len(llm.requests)                                                   # 保存设置时会先试连一次

    assert client.put("/api/agent/usage/settings", json={"cap": 1.0}, headers=CSRF).json() == {"currency": "CNY",
                                                                                                "cap": 1.0}
    with pytest.raises(oneshot.LimitReached, match="还没有填价格"):
        oneshot.complete(settings, profiles, system="s", user="u", purpose="形态说明")
    assert len(llm.requests) == sent                                           # 被上限拦下：没有发出去
    price = {"provider": "other", "model": "test-model", "input": 2, "output": 8}
    assert client.put("/api/agent/usage/prices", json=price, headers=CSRF).status_code == 200
    oneshot.complete(settings, profiles, system="s", user="u", purpose="形态说明")
    page = client.get("/api/agent/usage").json()
    assert page["spent"] == pytest.approx(ONE_ANSWER) and page["by_conversation"][0]["purpose"] == "形态说明"
    assert page["currencies"] == {"CNY": "元", "USD": "美元"} and page["months"] == [page["month"]]
    assert client.get("/api/agent/usage", params={"month": "2026/12"}).status_code == 400
    assert client.get("/api/agent/usage", params={"month": "2020-01"}).json()["requests"] == 0

    for bad in ({**price, "input": -1}, {**price, "model": "a b"}, {**price, "provider": ""}):
        assert client.put("/api/agent/usage/prices", json=bad, headers=CSRF).status_code in (400, 422)
    assert client.put("/api/agent/usage/settings", json={"currency": "EUR"}, headers=CSRF).status_code == 400
    assert client.put("/api/agent/usage/settings", json={"currency": "USD", "clear_cap": True},
                      headers=CSRF).json() == {"currency": "USD", "cap": None}
    assert client.get("/api/agent/usage/prices").json()["prices"][0]["model"] == "test-model"
    assert client.put("/api/agent/usage/settings", json={"cap": 1.0}).status_code == 403
    gone = client.delete("/api/agent/usage/prices", params={"provider": "other", "model": "test-model"}, headers=CSRF)
    assert gone.status_code == 200
    assert client.delete("/api/agent/usage/prices", params={"provider": "other", "model": "test-model"},
                         headers=CSRF).status_code == 404


def ours() -> list:
    return [g for g, _ in oneshot._current_hooks() if getattr(g, "__name__", "") == "oneshot_guard"]


def test_closing_the_app_takes_the_usage_hooks_off(tmp_path, monkeypatch, llm):
    before = len(ours())
    with TestClient(create_app(app_settings(tmp_path, monkeypatch)), base_url="http://localhost:8000",
                    client=("127.0.0.1", 50000)):
        assert len(ours()) == before + 1
    assert len(ours()) == before
