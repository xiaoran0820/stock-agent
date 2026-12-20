"""一次性补全（brain/oneshot.py）：真实的收发代码 + 本地模拟的模型服务，两种接口格式都跑。

密钥的规矩和对话那条路一样（只去填的地址、不跟随跳转、不用环境变量里的凭据），这里逐条再验一遍。"""

import json
import threading
import time

import anthropic
import pytest

from stockagent.aiprofile import ApiProfile, ProfileStore
from stockagent.brain import oneshot, wire
from stockagent.brain.direct import NOT_CONNECTED
from stockagent.brain.wire import AnthropicWire, WireError
from stockagent.config import Settings

from .conftest import skip_sleep
from .fake_llm import COMPLETION, GOOD_KEY, FakeLLM

FORMATS = ["anthropic", "openai"]


class Profiles:
    def __init__(self, profile: ApiProfile | None) -> None:
        self.profile = profile

    def get(self) -> ApiProfile | None:
        return self.profile


def settings(tmp_path, **over) -> Settings:
    base = dict(host="127.0.0.1", port=8000, app_password="", data_dir=tmp_path, agent_id="", environment_id="",
                session_budget_usd=2.0, workspace="default", fake_brain=False)
    return Settings(**{**base, **over})


def profile(llm: FakeLLM, fmt: str, **over) -> ApiProfile:
    base = dict(provider="other", format=fmt, base_url=llm.url if fmt == "anthropic" else llm.url + "/v1",
                model="test-model", api_key=GOOD_KEY)
    return ApiProfile(**{**base, **over})


@pytest.fixture
def llm(monkeypatch):
    fake = FakeLLM()
    skip_sleep(monkeypatch, wire, anthropic)                         # 重试不用真的等（只跳过这两处的，见 conftest）
    yield fake
    fake.close()


def ask(tmp_path, llm, fmt, user="照要求写", **over):
    kwargs = {k: over.pop(k) for k in ("max_tokens", "timeout", "purpose") if k in over}
    return oneshot.complete(settings(tmp_path), Profiles(profile(llm, fmt, **over)), system="你是一个填表的助手。",
                            user=user, **kwargs)


# ---------------------------------------------------------------- 正常的一次 ----

@pytest.mark.parametrize("fmt", FORMATS)
def test_one_question_one_answer(tmp_path, llm, fmt):
    llm.completions.append('{"trend": "up"}')
    out = ask(tmp_path, llm, fmt, max_tokens=1500)
    assert out["text"] == '{"trend": "up"}' and out["stop"] == "end"
    assert out["model"] == "test-model" and out["provider"] == "other"
    assert out["usage"] == {"input_tokens": 1200, "output_tokens": 50}   # Anthropic 格式的输入含缓存读取的部分

    (request,) = llm.requests
    body = request["body"]
    assert "tools" not in body                                        # 不带工具
    assert body.get("stream") is True
    if fmt == "anthropic":
        assert request["path"] == "/v1/messages"
        assert body["system"] == "你是一个填表的助手。" and body["max_tokens"] == 1500
        assert body["messages"] == [{"role": "user", "content": [{"type": "text", "text": "照要求写"}]}]
    else:
        assert request["path"] == "/v1/chat/completions"
        assert body["messages"] == [{"role": "system", "content": "你是一个填表的助手。"},
                                    {"role": "user", "content": "照要求写"}]
        assert "max_tokens" not in body and "max_completion_tokens" not in body     # 各家写法不一，不发
    assert "cache_control" not in json.dumps(body)

    out = ask(tmp_path, llm, fmt)                                     # 排好的回答取完了，回默认的那句
    assert out["text"] == COMPLETION


def test_preset_quirks_still_apply(tmp_path, llm):
    ask(tmp_path, llm, "openai", provider="openai")
    assert llm.bodies[-1]["reasoning_effort"] == "none"              # 这一家的请求要带的参数照样带


@pytest.mark.parametrize("fmt", FORMATS)
def test_truncated_and_empty_answers(tmp_path, llm, fmt):
    out = ask(tmp_path, llm, fmt, user="LENGTH 写长一点")
    assert out["text"] == "说到一半" and out["stop"] == "length"       # 被截断的照样给，调用方自己决定怎么办
    with pytest.raises(WireError) as err:
        ask(tmp_path, llm, fmt, user="EMPTY")
    assert "没有返回任何文字" in str(err.value)
    with pytest.raises(WireError) as err:
        ask(tmp_path, llm, fmt, user="REFUSE")
    assert "没有回应" in str(err.value)


# ---------------------------------------------------------------- 没接、出错 ----

def test_not_connected_sends_nothing(tmp_path, llm):
    with pytest.raises(oneshot.NotConnected) as err:
        oneshot.complete(settings(tmp_path), ProfileStore(tmp_path), system="s", user="u")
    assert str(err.value) == NOT_CONNECTED
    assert oneshot.available(settings(tmp_path), ProfileStore(tmp_path)) is False
    assert llm.requests == []


def test_demo_mode_does_not_call_the_model(tmp_path, llm):
    demo = settings(tmp_path, fake_brain=True)
    with pytest.raises(oneshot.NotConnected) as err:
        oneshot.complete(demo, Profiles(profile(llm, "openai")), system="s", user="u")
    assert "演示模式" in str(err.value) and llm.requests == []
    assert oneshot.available(demo, Profiles(profile(llm, "openai"))) is False
    assert oneshot.available(settings(tmp_path), Profiles(profile(llm, "openai"))) is True


def test_managed_agents_alone_does_not_count(tmp_path, llm, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    managed = settings(tmp_path, agent_id="agent_x", environment_id="env_x")
    assert managed.managed_status()["ready"] is True
    with pytest.raises(oneshot.NotConnected):
        oneshot.complete(managed, ProfileStore(tmp_path), system="s", user="u")


@pytest.mark.parametrize("fmt", FORMATS)
def test_errors_are_explained_without_the_key(tmp_path, llm, fmt):
    with pytest.raises(WireError) as err:
        ask(tmp_path, llm, fmt, api_key="sk-wrong-key-000000")
    assert "401" in str(err.value) and "sk-wrong" not in str(err.value) and err.value.config is True
    with pytest.raises(WireError) as err:
        ask(tmp_path, llm, fmt, user="ECHOKEY")
    assert GOOD_KEY not in str(err.value) and "***" in str(err.value)
    with pytest.raises(WireError) as err:
        ask(tmp_path, llm, fmt, user="BALANCE")
    assert "余额不足" in str(err.value)
    with pytest.raises(WireError) as err:
        ask(tmp_path, llm, fmt, base_url="http://127.0.0.1:9")
    assert "连不上接口地址 http://127.0.0.1:9" in str(err.value)


def test_error_in_the_middle_of_a_stream(tmp_path, llm):
    with pytest.raises(WireError) as err:
        ask(tmp_path, llm, "openai", user="ERRCHUNK")
    assert "upstream exploded" in str(err.value)


@pytest.mark.parametrize("fmt", FORMATS)
def test_busy_server_is_retried(tmp_path, llm, fmt):
    assert ask(tmp_path, llm, fmt, user="FLAKY")["text"] == COMPLETION
    assert len(llm.requests) == 2


def test_bad_input_is_refused_before_anything_is_sent(tmp_path, llm):
    with pytest.raises(ValueError):
        ask(tmp_path, llm, "openai", user="  ")
    with pytest.raises(ValueError):
        ask(tmp_path, llm, "openai", user="长" * (oneshot.MAX_PROMPT_CHARS + 1))
    assert llm.requests == []


# ------------------------------------------------------------------ 超时 ----

@pytest.mark.parametrize("fmt", FORMATS)
def test_timeout_cuts_the_connection_at_once(tmp_path, llm, fmt):
    started = time.monotonic()
    with pytest.raises(WireError) as err:
        ask(tmp_path, llm, fmt, user="SLOW", timeout=1.0)
    elapsed = time.monotonic() - started
    assert "超过了 1 秒" in str(err.value)
    assert elapsed < 6, elapsed                                       # 不会等到读超时（180 秒）


# ---------------------------------------------------- 密钥只去它该去的地方 ----

@pytest.mark.parametrize("fmt", FORMATS)
def test_redirects_are_not_followed(tmp_path, llm, fmt):
    base = llm.url + "/moved" + ("" if fmt == "anthropic" else "/v1")
    with pytest.raises(WireError) as err:
        ask(tmp_path, llm, fmt, base_url=base)
    assert "跳转" in str(err.value) and "307" in str(err.value)
    assert len(llm.requests) == 1 and llm.requests[0]["path"].startswith("/moved")


def test_other_tools_environment_is_not_used(tmp_path, llm, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", "X-Gateway-Secret: other-tools-secret\nX-Team: research")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "other-tools-token")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:9")
    for fmt in FORMATS:
        assert ask(tmp_path, llm, fmt)["text"] == COMPLETION
    assert len(llm.requests) == 2                                     # 都发到了填写的地址，而不是环境变量里的
    for request in llm.requests:
        headers = request["headers"]
        assert "x-gateway-secret" not in headers and "x-team" not in headers
        assert headers["authorization"] == f"Bearer {GOOD_KEY}"
        assert "other-tools" not in json.dumps(headers)


def test_local_service_without_a_key_sends_no_auth_header(tmp_path, llm):
    with pytest.raises(WireError):
        ask(tmp_path, llm, "openai", api_key="")
    assert "authorization" not in llm.requests[0]["headers"]


def test_official_anthropic_api_gets_no_cache_marks(monkeypatch):
    """官方接口在对话里会加缓存标记；一次性补全每次内容都不同，不加（标了只会按写缓存的价钱多付）。"""
    official = AnthropicWire(ApiProfile("anthropic", "anthropic", "https://api.anthropic.com", "claude-opus-5-5", GOOD_KEY))
    seen: dict = {}

    def fake_stream(client, params, on_text, hold):
        seen.update(params=params, timeout=client.timeout)
        return wire.Reply({"role": "assistant", "content": [{"type": "text", "text": "好"}]}, "好", [], "end", (3, 1))

    monkeypatch.setattr(official, "_stream", fake_stream)
    official.complete("系统", "问题", 800, 30.0, lambda closer: None)
    assert "cache_control" not in json.dumps(seen["params"]) and "tools" not in seen["params"]
    assert seen["params"]["max_tokens"] == 800 and seen["timeout"].read == 30.0


# ------------------------------------------------------------ 用量的钩子 ----

def test_hooks_see_every_call_and_can_refuse(tmp_path, llm):
    seen: list[dict] = []
    allow = threading.Event()
    allow.set()

    def guard(info: dict) -> None:
        seen.append({"before": info})
        if not allow.is_set():
            raise oneshot.LimitReached("本月用量已经到了上限。")

    def broken_observer(info: dict) -> None:
        raise RuntimeError("账本坏了")

    unwatch = oneshot.watch(guard, lambda info: seen.append({"after": info}))
    unwatch_broken = oneshot.watch(None, broken_observer)
    try:
        out = ask(tmp_path, llm, "openai", purpose="pa")
        assert out["text"] == COMPLETION                              # 记账出错不影响已经拿到的回答
        assert seen == [{"before": {"purpose": "pa", "provider": "other", "model": "test-model"}},
                        {"after": {"purpose": "pa", "provider": "other", "model": "test-model",
                                   "input_tokens": 1200, "output_tokens": 50}}]
        allow.clear()
        with pytest.raises(WireError) as err:                         # 调用方照 WireError 处理就行
            ask(tmp_path, llm, "openai", purpose="pa")
        assert isinstance(err.value, oneshot.LimitReached) and "上限" in str(err.value)
        assert len(llm.requests) == 1                                 # 被拦下的那次没有发出去
    finally:
        unwatch()
        unwatch_broken()
    allow.clear()
    assert ask(tmp_path, llm, "openai")["text"] == COMPLETION         # 取下来以后不再拦


def test_requests_with_tools_still_follow_the_chat_script(llm):
    """模拟服务的老规矩不变：带工具的请求照旧按对话的剧本走（iPhone 版的测试也靠它）。"""
    parts, stop = llm._script("茅台怎么样", after_tools=False)
    assert stop == "tools" and [p[0] for p in parts][-2:] == ["tool", "tool"]
    parts, stop = llm._script("茅台怎么样", after_tools=False, has_tools=False)
    assert stop == "end" and [p[0] for p in parts] == ["thinking", "text"]
