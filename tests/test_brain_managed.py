"""Managed Agents 对接：真实 SDK + 本地模拟接口，端到端跑通一轮对话的各种情形。"""

import threading
from pathlib import Path

import anthropic
import pytest

from stockagent.brain import managed
from stockagent.brain.managed import ManagedBrain
from stockagent.config import Settings
from stockagent.store import Store
from stockagent.tools import ToolContext, ToolResult

from .conftest import Recorder, skip_sleep
from .fake_anthropic import M1, M2, FakeAnthropic


def settings(tmp_path: Path, **over) -> Settings:
    base = dict(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path, agent_id="agent_test",
                environment_id="env_test", session_budget_usd=2.0, workspace="default", fake_brain=False)
    return Settings(**{**base, **over})


@pytest.fixture
def api(monkeypatch):
    fake = FakeAnthropic()
    monkeypatch.setenv("ANTHROPIC_BASE_URL", fake.url)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    executed: list[tuple[str, dict]] = []

    def fake_execute(name, args, ctx):
        executed.append((name, args))
        if name == "get_technical_indicators":
            return ToolResult({"error": "数据源超时"}, is_error=True)
        return ToolResult({"quotes": [{"symbol": "600519.SH", "price": 1485.75}]}, {"type": "quotes", "items": []})

    monkeypatch.setattr(managed.tools, "execute", fake_execute)
    skip_sleep(monkeypatch, managed, anthropic)                      # 重连不用真的等（只跳过这两处的，见 conftest）
    fake.executed = executed
    yield fake
    fake.close()


@pytest.fixture
def brain(tmp_path, api):
    return ManagedBrain(settings(tmp_path), ToolContext(Store(":memory:")))


def test_full_turn_streams_text_and_round_trips_tools(brain, api):
    rec = Recorder()
    brain.run_turn({"id": "c1", "title": "茅台怎么样"}, "茅台怎么样", rec, threading.Event())

    assert rec.names() == ["session", "delta", "message", "tool_start", "tool_end", "tool_start", "tool_end",
                           "usage", "delta", "message", "usage"]
    sess = api.last
    assert rec.of("session") == [("session", sess.id)]
    assert "".join(c[1] for c in rec.of("delta")) == M1 + M2          # 流式片段拼起来就是完整文字
    assert [c[1] for c in rec.of("message")] == [M1, M2]
    assert [(c[2], c[3]) for c in rec.of("tool_start")] == [
        ("get_quotes", {"symbols": ["600519"]}), ("get_technical_indicators", {"symbol": "600519"})]
    assert rec.of("usage")[0] == ("usage", 1500, 80)                  # 输入含缓存读取

    # 发给接口的内容：会话带预算上限和 agent/环境 ID；用户消息带环境信息；工具结果逐个回传
    assert sess.create_body["agent"] == "agent_test" and sess.create_body["environment_id"] == "env_test"
    assert sess.create_body["budget"] == {"type": "limit", "max_list_cost": {"amount": "200", "currency": "USD"}}
    user_msg, r1, r2 = sess.received
    assert user_msg["content"][0] == {"type": "text", "text": "茅台怎么样"}
    assert user_msg["content"][1]["text"].startswith("【应用环境信息，非用户输入】")
    tool_ids = [c[1] for c in rec.of("tool_start")]
    assert [r["custom_tool_use_id"] for r in (r1, r2)] == tool_ids
    assert (r1["is_error"], r2["is_error"]) == (False, True)
    assert "1485.75" in r1["content"][0]["text"]
    assert sess.streams_opened == 1


def test_stream_is_opened_before_the_message_is_sent(brain, api):
    brain.run_turn({"id": "c1", "title": "t"}, "你好", Recorder(), threading.Event())
    paths = [p for _, p in api.requests]
    sid = api.last.id
    assert paths.index(f"/v1/sessions/{sid}/events/stream") < paths.index(f"/v1/sessions/{sid}/events")


def test_existing_session_is_reused(brain, api):
    conv = {"id": "c1", "title": "t"}
    rec = Recorder()
    brain.run_turn(conv, "第一问", rec, threading.Event())
    conv.update(session_id=api.last.id, session_state="live")
    rec2 = Recorder()
    brain.run_turn(conv, "第二问", rec2, threading.Event())
    assert len(api.sessions) == 1 and rec2.of("session") == []
    assert [c[1] for c in rec2.of("message")] == [M1, M2]


def test_reconnect_after_dropped_stream_does_not_repeat_tools(brain, api):
    rec = Recorder()
    brain.run_turn({"id": "c1", "title": "t"}, "DROP 茅台", rec, threading.Event())
    assert api.last.streams_opened == 2                                 # 断了一次，重连一次
    assert [name for name, _ in api.executed] == ["get_quotes", "get_technical_indicators"]   # 每个工具只执行一次
    assert [c[1] for c in rec.of("message")] == [M1, M2]
    assert rec.of("error") == []


def test_budget_reached_and_model_failure_are_reported(brain, api):
    rec = Recorder()
    brain.run_turn({"id": "c1", "title": "t"}, "BUDGET", rec, threading.Event())
    assert len(rec.of("error")) == 1 and "花费上限" in rec.of("error")[0][1] and "$2" in rec.of("error")[0][1]

    rec = Recorder()
    brain.run_turn({"id": "c2", "title": "t"}, "ERROR", rec, threading.Event())
    assert len(rec.of("error")) == 1 and "模型过载" in rec.of("error")[0][1]
    assert rec.of("message") == []


def test_interrupt_ends_a_running_turn(brain, api):
    rec, stop = Recorder(), threading.Event()
    conv = {"id": "c1", "title": "t"}
    worker = threading.Thread(target=brain.run_turn, args=(conv, "SLOW 问题", rec, stop))
    worker.start()
    pause = threading.Event()               # time.sleep 在这个测试里被替换掉了，用事件等待代替
    for _ in range(500):
        if api.sessions and api.last.received:
            break
        pause.wait(0.01)
    stop.set()
    brain.interrupt({**conv, "session_id": api.last.id})
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert api.last.received[-1] == {"type": "user.interrupt"}
    assert rec.of("notice") == [("notice", "已停止。")]


def test_stuck_session_is_replaced_once(brain, api):
    conv = {"id": "c1", "title": "t"}
    brain.run_turn(conv, "第一问", Recorder(), threading.Event())
    conv.update(session_id=api.last.id, session_state="live")
    api.fail_next_send = 400                                            # 旧会话拒收新消息（如卡在等待工具结果）
    rec = Recorder()
    brain.run_turn(conv, "第二问", rec, threading.Event())
    assert len(api.sessions) == 2 and rec.of("session") == [("session", api.last.id)]
    assert "新的会话上下文" in rec.of("notice")[0][1]
    assert [c[1] for c in rec.of("message")] == [M1, M2]


def test_forget_deletes_remote_session(brain, api):
    conv = {"id": "c1", "title": "t"}
    brain.run_turn(conv, "你好", Recorder(), threading.Event())
    sid = api.last.id
    brain.forget({**conv, "session_id": sid})
    assert api.sessions[sid].deleted is True
    assert ("DELETE", f"/v1/sessions/{sid}") in api.requests


def test_authentication_failure_is_explained(tmp_path, api, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", api.url + "/nowhere")      # 所有请求 404
    rec = Recorder()
    ManagedBrain(settings(tmp_path), ToolContext(Store(":memory:"))).run_turn(
        {"id": "c1", "title": "t"}, "你好", rec, threading.Event())
    assert len(rec.of("error")) == 1 and "找不到 agent" in rec.of("error")[0][1]


def test_missing_setup_is_reported_without_calling_the_api(tmp_path, api, monkeypatch):
    rec = Recorder()
    ManagedBrain(settings(tmp_path, agent_id=""), ToolContext(Store(":memory:"))).run_turn(
        {"id": "c1", "title": "t"}, "你好", rec, threading.Event())
    assert "ant apply" in rec.of("error")[0][1]

    monkeypatch.delenv("ANTHROPIC_API_KEY")
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path / "no-profile"))
    rec = Recorder()
    ManagedBrain(settings(tmp_path), ToolContext(Store(":memory:"))).run_turn(
        {"id": "c1", "title": "t"}, "你好", rec, threading.Event())
    assert "凭据" in rec.of("error")[0][1]
    assert api.requests == []
