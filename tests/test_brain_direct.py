"""直连自己的 API：真实的收发代码 + 本地模拟的模型服务，把一轮对话的各种情形端到端跑一遍（两种接口格式）。"""

import json
import threading

import anthropic
import pytest

from stockagent.aiprofile import PRESET_MAP, ApiProfile, ProfileStore
from stockagent.brain import SwitchBrain, agent_status, create_brain, direct, wire
from stockagent.brain.direct import NOT_CONNECTED, DirectBrain, transcript_digest, trim_history
from stockagent.brain.prompts import SYSTEM_PROMPT, assistant_prompt
from stockagent.brain.wire import AnthropicWire, WireError, check_connection
from stockagent.config import Settings
from stockagent.store import Store
from stockagent.tools import TOOLS, Tool, ToolContext, ToolResult

from .conftest import Recorder, skip_sleep
from .fake_llm import DETAILS_MERGED, GOOD_KEY, M1, M2, SIGNATURE, FakeLLM

FORMATS = ["anthropic", "openai"]


class Profiles:
    """顶替 ProfileStore：直接给出当前接入的配置。"""

    def __init__(self, profile: ApiProfile | None) -> None:
        self.profile = profile

    def get(self) -> ApiProfile | None:
        return self.profile


def make_profile(llm: FakeLLM, fmt: str, **over) -> ApiProfile:
    base = dict(provider="other", format=fmt, base_url=llm.url if fmt == "anthropic" else llm.url + "/v1",
                model="test-model", api_key=GOOD_KEY)
    return ApiProfile(**{**base, **over})


class Rig:
    def __init__(self, llm: FakeLLM, fmt: str, **over) -> None:
        self.llm, self.fmt = llm, fmt
        self.store = Store(":memory:")
        self.profiles = Profiles(make_profile(llm, fmt, **over))
        self.brain = DirectBrain(ToolContext(self.store), self.profiles)
        self.cid = self.store.create_conversation()["id"]

    def ask(self, text: str, stop: threading.Event | None = None) -> Recorder:
        self.store.add_message(self.cid, "user", "text", {"text": text})       # 和 ChatService 一样：先落库再交给大脑
        rec = Recorder()
        self.brain.run_turn({"id": self.cid, "title": "t"}, text, rec, stop or threading.Event())
        return rec

    @property
    def state(self) -> dict:
        return self.store.get_brain_state(self.cid)

    def user_text(self, body: dict, index: int = -1) -> str:
        """请求里某条用户消息的全部文字（两种格式的形状不同）。"""
        users = [m for m in body["messages"] if m["role"] == "user"]
        content = users[index]["content"]
        return content if isinstance(content, str) else "\n\n".join(b.get("text", "") for b in content)


@pytest.fixture
def llm(monkeypatch):
    fake = FakeLLM()
    executed: list[tuple[str, dict]] = []

    def fake_execute(name, args, ctx):
        executed.append((name, args))
        if name == "get_technical_indicators":
            return ToolResult({"error": "数据源超时"}, is_error=True)
        return ToolResult({"quotes": [{"symbol": "600519.SH", "price": 1485.75}]}, {"type": "quotes", "items": []})

    monkeypatch.setattr(direct.tools, "execute", fake_execute)
    monkeypatch.setattr(direct.tools, "_extra_provider", None)       # 只看共用的 16 个（别的测试装过模块工具也不影响）
    skip_sleep(monkeypatch, wire, anthropic)                         # 重试不用真的等（只跳过这两处的，见 conftest）
    fake.executed = executed
    yield fake
    fake.close()


@pytest.fixture(params=FORMATS)
def rig(request, llm):
    return Rig(llm, request.param)


# ---------------------------------------------------------------- 正常的一轮 ----

def test_full_turn_streams_text_and_round_trips_tools(rig, llm):
    rec = rig.ask("茅台怎么样")

    assert rec.names() == ["delta", "usage", "message", "tool_start", "tool_end", "tool_start", "tool_end",
                           "delta", "usage", "message"]
    assert "".join(c[1] for c in rec.of("delta")) == M1 + M2          # 流式片段拼起来就是完整文字
    assert [c[1] for c in rec.of("message")] == [M1, M2]
    assert [(c[2], c[3]) for c in rec.of("tool_start")] == [
        ("get_quotes", {"symbols": ["600519"]}), ("get_technical_indicators", {"symbol": "600519"})]
    assert [c[2].is_error for c in rec.of("tool_end")] == [False, True]
    assert rec.of("usage") == [("usage", 1200, 50)] * 2               # 输入含缓存读取的部分
    assert rec.of("error") == [] and rec.of("session") == []          # 没有远端会话

    first, second = llm.bodies
    assert first["model"] == "test-model" and first["stream"] is True
    assert len(first["tools"]) == len(TOOLS) == 16
    asked = rig.user_text(first)
    assert asked.startswith("茅台怎么样") and "【应用环境信息，非用户输入】" in asked
    assert llm.requests[0]["headers"]["authorization"] == f"Bearer {GOOD_KEY}"
    assert "1485.75" in json.dumps(second["messages"], ensure_ascii=False)      # 工具结果回传给了模型
    assert "数据源超时" in json.dumps(second["messages"], ensure_ascii=False)

    # 这一轮完整走完：原始历史存进本机数据库，下一轮接着用
    saved = rig.state
    assert saved["carry"] == "" and [m["role"] for m in saved["messages"]][0] == "user"
    assert saved["messages"][-1]["role"] == "assistant"
    assert GOOD_KEY not in json.dumps(saved)


def test_module_tools_are_offered_too(llm, monkeypatch):
    """电脑版：各功能模块报的只读工具（tools.set_extra_tools 接上的）也给模型；会改东西、跑代码的不经助手模块把关，
    这条路上不给（方案 8.10）。"""
    schema = {"type": "object", "properties": {}}
    extra = Tool("analyze_price_action", "价格行为分析", "看一只股票的价格行为", schema, lambda args, ctx: ToolResult({}),
                 effects=("read",))
    risky = [Tool("run_code", "跑代码", "", schema, lambda args, ctx: ToolResult({}), effects=("code",)),
             Tool("save_alert", "存警报", "", schema, lambda args, ctx: ToolResult({}), effects=("write",)),
             Tool("unlabeled", "没标", "", schema, lambda args, ctx: ToolResult({}))]
    monkeypatch.setattr(direct.tools, "_extra_provider", lambda: [extra, *risky])
    rig = Rig(llm, "openai")
    rig.ask("PLAIN 你好")
    names = [t["function"]["name"] for t in llm.bodies[0]["tools"]]
    assert names == [t.name for t in TOOLS] + ["analyze_price_action"]


def test_anthropic_request_shape(llm):
    rig = Rig(llm, "anthropic")
    rig.ask("茅台怎么样")
    first, second = llm.bodies
    assert llm.requests[0]["path"] == "/v1/messages"
    assert first["system"] == assistant_prompt() and first["max_tokens"] == wire.MAX_TOKENS
    assert first["system"].startswith(SYSTEM_PROMPT[:200])                  # 共用的那份在前面
    assert all(set(t) == {"name", "description", "input_schema"} for t in first["tools"])     # 不带 type 字段
    assert "cache_control" not in json.dumps(llm.bodies)             # 兼容服务不一定支持缓存标记，不发
    assert llm.requests[0]["headers"]["x-api-key"] == GOOD_KEY       # 非官方地址：两种带密钥的头都给

    assistant, results = second["messages"][1], second["messages"][2]
    assert [b["type"] for b in assistant["content"]] == ["thinking", "text", "tool_use", "tool_use"]
    assert assistant["content"][0]["signature"].startswith("sig-")    # 思考块原样带回
    assert [b["type"] for b in results["content"]] == ["tool_result", "tool_result"]
    assert [b["tool_use_id"] for b in results["content"]] == [b["id"] for b in assistant["content"][2:]]
    assert "is_error" not in results["content"][0] and results["content"][1]["is_error"] is True


def test_cache_marks_go_only_to_the_official_anthropic_api():
    official = AnthropicWire(ApiProfile("anthropic", "anthropic", "https://api.anthropic.com", "claude-opus-5-5", GOOD_KEY))
    history = [{"role": "user", "content": [{"type": "text", "text": "问"}, {"type": "text", "text": "环境"}]}]
    system, messages = official._prompt("提示词", history)
    assert system == [{"type": "text", "text": "提示词", "cache_control": {"type": "ephemeral"}}]
    assert [("cache_control" in b) for b in messages[0]["content"]] == [False, True]     # 断点跟着最后一块走
    assert "cache_control" not in json.dumps(history)                 # 只加在发出去的副本上，不进历史
    relay = AnthropicWire(ApiProfile("minimax", "anthropic", "https://api.minimax.cn/anthropic", "MiniMax-M3", GOOD_KEY))
    assert relay._prompt("提示词", history) == ("提示词", history)


def test_openai_request_shape(llm):
    rig = Rig(llm, "openai")
    rig.ask("茅台怎么样")
    first, second = llm.bodies
    assert llm.requests[0]["path"] == "/v1/chat/completions"
    assert first["messages"][0] == {"role": "system", "content": assistant_prompt()}
    assert first["stream_options"] == {"include_usage": True} and "max_tokens" not in first
    assert first["tools"][0]["type"] == "function" and set(first["tools"][0]["function"]) == {"name", "description", "parameters"}
    assert "x-api-key" not in llm.requests[0]["headers"]

    assistant, r1, r2 = second["messages"][2:]
    assert assistant["content"] == M1 and assistant["reasoning_content"] == "先想想"     # 思考内容原样带回
    assert [c["function"]["name"] for c in assistant["tool_calls"]] == ["get_quotes", "get_technical_indicators"]
    assert json.loads(assistant["tool_calls"][0]["function"]["arguments"]) == {"symbols": ["600519"]}
    assert [r["role"] for r in (r1, r2)] == ["tool", "tool"]
    assert [r["tool_call_id"] for r in (r1, r2)] == [c["id"] for c in assistant["tool_calls"]]


def test_history_is_replayed_on_the_next_turn(rig, llm):
    rig.ask("茅台怎么样")
    before = len(rig.state["messages"])
    rec = rig.ask("PLAIN 那估值呢")
    # 模拟服务会检查：历史里的助手消息缺了思考内容就返回 400 —— 没报错说明原样带回了
    assert rec.of("error") == [] and [c[1] for c in rec.of("message")] == [M2]
    third = llm.bodies[2]
    assert rig.user_text(third, 0).startswith("茅台怎么样") and rig.user_text(third).startswith("PLAIN 那估值呢")
    assert len(rig.state["messages"]) == before + 2


def test_connection_is_reused_while_settings_stay_the_same(rig):
    w1 = rig.brain._wire_for(rig.profiles.get())
    assert rig.brain._wire_for(rig.profiles.get()) is w1
    rig.profiles.profile = make_profile(rig.llm, rig.fmt, model="another-model")
    assert rig.brain._wire_for(rig.profiles.get()) is not w1


# ------------------------------------------------------------------ 出错时 ----

def test_wrong_key_is_explained(llm):
    for fmt in FORMATS:
        rec = Rig(llm, fmt, api_key="sk-wrong-key-000000").ask("你好")
        (error,) = rec.of("error")
        assert "API Key 无效" in error[1] and "401" in error[1] and "sk-wrong" not in error[1]
        assert error[1].endswith("可以到「设置」的「AI 接口」里检查或更换。")          # 设置的问题：告诉用户去哪里改
    assert llm.executed == []


def test_provider_message_is_shown_but_never_the_key(rig):
    (error,) = rig.ask("BALANCE").of("error")
    assert "余额不足" in error[1] and error[1].endswith("Insufficient Balance")      # 不是设置的问题，不提设置
    (error,) = rig.ask("ECHOKEY").of("error")
    assert GOOD_KEY not in error[1] and "***" in error[1] and "HTTP 400" in error[1]


def test_failed_turn_leaves_no_half_history_but_is_remembered(rig, llm):
    rig.ask("茅台怎么样")
    kept = rig.state["messages"]
    rig.ask("BALANCE 再来")
    state = rig.state
    assert state["messages"] == kept                                  # 出错的一轮不留半截历史
    assert "上一轮对话没有完成" in state["carry"] and "用户：BALANCE 再来" in state["carry"]

    rec = rig.ask("PLAIN 重试一下")
    text = rig.user_text(llm.bodies[-1])
    assert text.startswith("【应用记录，非用户输入】") and "用户：BALANCE 再来" in text and "PLAIN 重试一下" in text
    assert rec.of("error") == [] and rig.state["carry"] == ""         # 带给模型一次就清掉


def test_unreachable_address_is_explained(llm):
    for fmt in FORMATS:
        rec = Rig(llm, fmt, base_url="http://127.0.0.1:9").ask("你好")         # 没有服务在听的端口
        (error,) = rec.of("error")
        assert "连不上接口地址 http://127.0.0.1:9" in error[1]


def test_redirects_are_not_followed(llm):
    for fmt in FORMATS:
        base = llm.url + "/moved" + ("" if fmt == "anthropic" else "/v1")
        (error,) = Rig(llm, fmt, base_url=base).ask("你好").of("error")
        assert "跳转" in error[1] and "307" in error[1]
    assert len(llm.requests) == 2 and all(r["path"].startswith("/moved") for r in llm.requests)


def test_truncated_tool_call_is_not_executed(rig, llm):
    rec = rig.ask("TRUNCATED")
    assert llm.executed == [] and rec.of("tool_start") == []
    assert len(rec.of("error")) == 1 and rig.state["messages"] == []


def test_length_empty_and_refusal(rig):
    rec = rig.ask("LENGTH")
    assert [c[1] for c in rec.of("message")] == ["说到一半"] and "长度上限" in rec.of("notice")[0][1]
    assert rec.of("error") == [] and len(rig.state["messages"]) == 2

    rec = rig.ask("EMPTY")
    assert "没有返回任何内容" in rec.of("error")[0][1]

    kept = rig.state
    rec = rig.ask("REFUSE")
    assert rec.of("notice") == [("notice", "模型没有回应这个请求。")] and rec.of("error") == []
    assert rig.state == kept                                          # 被拒绝的那句话不带进后面的上下文


def test_runaway_tool_loop_is_cut_off(rig, llm, monkeypatch):
    monkeypatch.setattr(direct, "MAX_STEPS", 3)
    rec = rig.ask("LOOP")
    assert len(llm.requests) == 3 and len(llm.executed) == 3
    assert "往返了 3 次" in rec.of("error")[0][1]
    assert rig.state["messages"] == [] and "（调用了工具：查询实时行情：600519）" in rig.state["carry"]


def test_invalid_tool_arguments(llm):
    # OpenAI 格式：参数是坏的 JSON —— 不执行工具，把问题告诉模型让它重来
    rig = Rig(llm, "openai")
    rec = rig.ask("BADARGS")
    assert llm.executed == [] and rec.of("tool_end")[0][2].is_error
    tool_message = llm.bodies[1]["messages"][-1]
    assert tool_message["role"] == "tool" and "不是合法的 JSON" in tool_message["content"]
    assert [c[1] for c in rec.of("message")] == [M2] and rec.of("error") == []
    # Anthropic 格式：SDK 在读流时就发现了，这一轮直接作废
    rec = Rig(llm, "anthropic").ask("BADARGS")
    assert "无法解析" in rec.of("error")[0][1] and llm.executed == []


# ------------------------------------------------------------------ 停止 ----

def test_stop_cuts_a_slow_stream_at_once(rig, llm):
    rec, stop = Recorder(), threading.Event()
    rig.store.add_message(rig.cid, "user", "text", {"text": "SLOW 问题"})
    conv = {"id": rig.cid, "title": "t"}
    worker = threading.Thread(target=rig.brain.run_turn, args=(conv, "SLOW 问题", rec, stop))
    worker.start()
    pause = threading.Event()
    for _ in range(500):
        if rec.of("delta"):
            break
        pause.wait(0.01)
    assert "".join(c[1] for c in rec.of("delta")) == "稍等，"          # 已经在等模型往下说
    stop.set()
    rig.brain.interrupt(conv)
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert rec.of("notice") == [("notice", "已停止。")] and rec.of("error") == [] and rec.of("message") == []
    state = rig.state
    assert state["messages"] == [] and "助手（没说完）：稍等，" in state["carry"]


# -------------------------------------------------- OpenAI 兼容服务的差异 ----

def test_works_when_stream_options_is_not_supported(llm):
    llm.reject_stream_options = True
    rec = Rig(llm, "openai").ask("茅台怎么样")
    assert [c[1] for c in rec.of("message")] == [M1, M2] and rec.of("error") == []
    assert rec.of("usage") == [("usage", 0, 0)] * 2                   # 这样的服务拿不到用量
    assert ["stream_options" in b for b in llm.bodies] == [True, False, False]     # 只试一次，之后不再带


def test_accepts_a_whole_json_reply_instead_of_a_stream(llm):
    llm.plain_json = True
    rec = Rig(llm, "openai").ask("茅台怎么样")
    assert [c[1] for c in rec.of("message")] == [M1, M2] and len(rec.of("tool_start")) == 2
    assert rec.of("usage") == [("usage", 1200, 50)] * 2


def test_retries_a_busy_server(llm):
    rec = Rig(llm, "openai").ask("PLAIN FLAKY")
    assert [c[1] for c in rec.of("message")] == [M2] and len(llm.requests) == 2


def test_a_real_400_is_reported_after_one_try_without_stream_options(llm):
    rig = Rig(llm, "openai")
    (error,) = rig.ask("ECHOKEY").of("error")
    assert "HTTP 400" in error[1]
    assert ["stream_options" in b for b in llm.bodies] == [True, False]      # 不确定是不是这个字段惹的，去掉再试一次
    rig.ask("PLAIN 再来")
    assert "stream_options" in llm.bodies[-1]                         # 那次失败与它无关，之后照常带


def test_thought_signatures_on_tool_calls_are_sent_back(llm):
    rig = Rig(llm, "openai", provider="gemini")
    rec = rig.ask("SIGNED 茅台怎么样")
    assert rec.of("error") == [] and [c[1] for c in rec.of("message")] == [M1, M2]     # 模拟服务缺签名会返回 400
    first_call, second_call = llm.bodies[1]["messages"][2]["tool_calls"]
    assert first_call["extra_content"] == {"google": {"thought_signature": SIGNATURE}}
    assert "extra_content" not in second_call


def test_reasoning_details_and_encrypted_reasoning_are_sent_back(llm):
    rig = Rig(llm, "openai", provider="openrouter")
    rec = rig.ask("DETAILS 茅台怎么样")
    assert rec.of("error") == [] and [c[1] for c in rec.of("message")] == [M1, M2]
    assert llm.bodies[1]["messages"][2]["reasoning_details"] == DETAILS_MERGED          # 分片合成一条，签名补上
    assert llm.bodies[0]["provider"] == {"require_parameters": True}                    # 这一家预设的附加参数

    rig = Rig(llm, "openai", provider="doubao")
    rec = rig.ask("ENCRYPTED 茅台怎么样")
    assert rec.of("error") == [] and llm.bodies[-1]["messages"][2]["encrypted_content"] == "enc-part1-part2"


def test_tool_calls_without_index_or_id(llm):
    rec = Rig(llm, "openai").ask("NOINDEX 茅台怎么样")
    assert [(c[2], c[3]) for c in rec.of("tool_start")] == [
        ("get_quotes", {"symbols": ["600519"]}), ("get_technical_indicators", {"symbol": "600519"})]
    assert rec.of("error") == [] and [c[1] for c in rec.of("message")] == [M1, M2]
    ids = [c["id"] for c in llm.bodies[1]["messages"][2]["tool_calls"]]
    assert len(set(ids)) == 2 and all(ids)                            # 服务商没给编号时自己补上，前后一致


def test_error_in_the_middle_of_a_stream(llm):
    rig = Rig(llm, "openai")
    (error,) = rig.ask("ERRCHUNK").of("error")
    assert "模型服务返回了错误" in error[1] and "upstream exploded" in error[1]
    assert rig.state["messages"] == [] and "助手（没说完）：说到一" in rig.state["carry"]


def test_preset_quirks_are_applied(llm):
    assert PRESET_MAP["openai"].extra == {"reasoning_effort": "none"}
    Rig(llm, "openai", provider="openai").ask("PLAIN 你好")
    assert llm.bodies[-1]["reasoning_effort"] == "none" and llm.bodies[-1]["model"] == "test-model"

    rig = Rig(llm, "openai", provider="xai")                          # 这一家不需要带回思考内容
    rig.ask("PLAIN 你好")
    assert "reasoning_content" not in rig.state["messages"][-1]
    rig = Rig(llm, "openai", provider="deepseek")
    rig.ask("PLAIN 你好")
    assert rig.state["messages"][-1]["reasoning_content"] == "不用查数据"
    assert "reasoning_effort" not in llm.bodies[-1] and "provider" not in llm.bodies[-1]


def test_local_service_without_a_key_sends_no_auth_header(llm):
    rec = Rig(llm, "openai", api_key="").ask("你好")
    assert "authorization" not in llm.requests[0]["headers"]
    assert "401" in rec.of("error")[0][1]                             # 这个模拟服务要密钥，所以照常报错


# ---------------------------------------------------- 密钥只去它该去的地方 ----

def test_other_tools_environment_is_not_used(llm, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", "X-Gateway-Secret: other-tools-secret\nX-Team: research")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "other-tools-token")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:9")
    rec = Rig(llm, "anthropic").ask("PLAIN 你好")
    assert rec.of("error") == [] and len(llm.requests) == 1          # 请求发到了填写的地址，而不是环境变量里的
    headers = llm.requests[0]["headers"]
    assert "x-gateway-secret" not in headers and "x-team" not in headers
    assert headers["authorization"] == f"Bearer {GOOD_KEY}"
    assert "other-tools" not in json.dumps(headers)


def test_official_anthropic_address_gets_only_the_standard_header():
    official = AnthropicWire(ApiProfile("anthropic", "anthropic", "https://api.anthropic.com", "claude-opus-5-5", GOOD_KEY))
    relay = AnthropicWire(ApiProfile("anthropic-compatible", "anthropic", "https://relay.example", "m", GOOD_KEY))
    assert "X-Api-Key" not in official.client.default_headers
    assert relay.client.default_headers["X-Api-Key"] == GOOD_KEY
    assert str(official.client.base_url).rstrip("/") == "https://api.anthropic.com"


# ------------------------------------------------------------ 上下文的重建 ----

def test_changing_the_model_rebuilds_context_from_the_visible_transcript(rig, llm):
    rig.store.add_message(rig.cid, "user", "text", {"text": "第一问"})
    rig.store.add_message(rig.cid, "assistant", "tool", {"name": "get_quotes", "title": "查询实时行情：600519", "status": "ok"})
    rig.store.add_message(rig.cid, "assistant", "text", {"text": "第一答"})
    rig.store.add_message(rig.cid, "assistant", "error", {"text": "某次出错"})
    rig.store.set_brain_state(rig.cid, {"fingerprint": "别的模型", "carry": "",
                                        "messages": [{"role": "user", "content": "只有旧模型认得的原始历史"}]})
    rec = rig.ask("PLAIN 第二问")
    assert rec.of("error") == []
    body = llm.bodies[0]
    assert len([m for m in body["messages"] if m["role"] != "system"]) == 1      # 旧的原始历史没有发给新模型
    text = rig.user_text(body)
    digest, _, rest = text.partition("【记录结束】")
    assert "用户：第一问" in digest and "助手：第一答" in digest and "（调用了工具：查询实时行情：600519）" in digest
    assert "第二问" not in digest and "某次出错" not in digest and "PLAIN 第二问" in rest
    assert rig.state["fingerprint"] == rig.profiles.get().fingerprint()


def test_transcript_digest_and_trimming():
    assert transcript_digest([]) == ""
    long = [{"role": "user", "kind": "text", "content": {"text": f"第{i}问" + "长" * 900}} for i in range(20)]
    digest = transcript_digest(long)
    assert len(digest) < direct.CARRY_CHARS + 200 and "第19问" in digest and "第0问" not in digest   # 留最近的

    def turn(n: int) -> list[dict]:
        return [{"role": "user", "content": f"问{n}" + "x" * 300},
                {"role": "assistant", "content": [{"type": "tool_use", "id": f"t{n}", "name": "a", "input": {}}]},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"t{n}", "content": "y" * 300}]},
                {"role": "assistant", "content": f"答{n}"}]

    history = [m for n in range(6) for m in turn(n)]
    assert trim_history(history, 10_000) == history
    trimmed = trim_history(history, 1600)
    assert 0 < len(trimmed) < len(history) and len(trimmed) % 4 == 0             # 按整轮丢
    assert trimmed[0]["content"].startswith("问") and trimmed[-1]["content"] == "答5"
    assert trim_history(history, 10) == turn(5)                                   # 再小也保留最近一轮


# ------------------------------------------------------------ 连接测试 ----

@pytest.mark.parametrize("fmt", FORMATS)
def test_connection_check(llm, fmt):
    check_connection(make_profile(llm, fmt))
    (body,) = llm.bodies
    assert len(body["tools"]) == len(TOOLS)                          # 带上真实的工具定义：有的服务对参数格式很挑
    assert len(body["messages"]) == 1 and body["stream"] is True

    with pytest.raises(WireError) as err:
        check_connection(make_profile(llm, fmt, api_key="sk-wrong-key-000000"))
    assert "401" in str(err.value)
    with pytest.raises(WireError) as err:
        check_connection(make_profile(llm, fmt, base_url=llm.url + "/nowhere"))
    assert "404" in str(err.value) and "「服务」" in str(err.value) and err.value.config is True
    with pytest.raises(WireError) as err:
        check_connection(make_profile(llm, fmt, base_url="http://127.0.0.1:9"))
    assert "连不上" in str(err.value)


# ------------------------------------------------------ 选哪个后端、状态 ----

def settings(tmp_path, **over) -> Settings:
    base = dict(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path, agent_id="", environment_id="",
                session_budget_usd=2.0, workspace="default", fake_brain=False)
    return Settings(**{**base, **over})


@pytest.fixture
def no_anthropic_login(monkeypatch, tmp_path):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path / "no-profile"))


def test_nothing_is_connected_by_default(tmp_path, llm, no_anthropic_login):
    profiles = ProfileStore(tmp_path)
    assert agent_status(settings(tmp_path), profiles) == {"ready": False, "mode": "off", "missing": ["api"],
                                                          "ignored_env": []}
    brain = create_brain(settings(tmp_path), ToolContext(Store(":memory:")), profiles)
    assert isinstance(brain, SwitchBrain)
    rec = Recorder()
    brain.run_turn({"id": "c1", "title": "t"}, "你好", rec, threading.Event())
    assert rec.calls == [("error", NOT_CONNECTED)] and llm.requests == []


def test_saved_profile_takes_effect_without_a_restart(tmp_path, llm, no_anthropic_login):
    profiles = ProfileStore(tmp_path)
    store = Store(":memory:")
    brain = create_brain(settings(tmp_path), ToolContext(store), profiles)
    profiles.save(make_profile(llm, "openai", provider="deepseek"))
    status = agent_status(settings(tmp_path), profiles)
    assert status == {"ready": True, "mode": "custom", "missing": [], "ignored_env": [],
                      "provider": "DeepSeek", "model": "test-model"}
    cid = store.create_conversation()["id"]
    rec = Recorder()
    brain.run_turn({"id": cid, "title": "t"}, "PLAIN 你好", rec, threading.Event())
    assert [c[1] for c in rec.of("message")] == [M2]

    profiles.clear()                                                  # 断开后立即回到"未接入"
    rec = Recorder()
    brain.run_turn({"id": cid, "title": "t"}, "你好", rec, threading.Event())
    assert rec.calls == [("error", NOT_CONNECTED)]


def test_status_for_the_other_modes(tmp_path, monkeypatch, no_anthropic_login):
    profiles = ProfileStore(tmp_path)
    assert agent_status(settings(tmp_path, fake_brain=True), profiles)["mode"] == "demo"
    half = agent_status(settings(tmp_path, agent_id="agent_x", environment_id="env_x"), profiles)
    assert half["mode"] == "off" and half["managed_missing"] == ["credentials"]      # .env 那条路配过但缺凭据
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    managed = agent_status(settings(tmp_path, agent_id="agent_x", environment_id="env_x"), profiles)
    assert managed == {"ready": True, "mode": "managed", "missing": [], "ignored_env": []}
    profiles.save(ApiProfile("deepseek", "openai", "https://api.deepseek.com", "deepseek-v4-pro", GOOD_KEY))
    assert agent_status(settings(tmp_path, agent_id="agent_x", environment_id="env_x"), profiles)["mode"] == "custom"
