"""设置页的"读取模型列表"：真实的收发代码 + 本地模拟的模型服务。

覆盖两种接口格式、几家文档里和标准做法不同的地方、读不到时怎么向用户说明，以及密钥的去向。
"""

import json

import pytest

from stockagent import aiprofile
from stockagent.aiprofile import ApiProfile, build_profile
from stockagent.brain import wire
from stockagent.brain.wire import EMPTY_LIST, MAX_MODELS, NOT_A_LIST, WireError, list_models

from .fake_llm import GOOD_KEY, FakeLLM

FORMATS = ["anthropic", "openai"]
CHAT = ["test-model-pro", "test-model", "test-model-mini"]          # 模拟服务里的对话模型，新发布的在前
ALL = [*CHAT, "test-image", "test-embedding"]


@pytest.fixture
def llm():
    fake = FakeLLM()
    yield fake
    fake.close()


def probe(llm: FakeLLM, provider: str = "other", fmt: str = "openai", path: str | None = None,
          api_key: str = GOOD_KEY) -> ApiProfile:
    """和后端一样：照表单里的内容组出一份还没有模型名称的配置。"""
    if path is None:
        path = "" if fmt == "anthropic" else "/v1"
    return build_profile(provider, llm.url + path, "", api_key, None, fmt, need_model=False)


def failure(profile: ApiProfile) -> WireError:
    with pytest.raises(WireError) as err:
        list_models(profile)
    return err.value


# ------------------------------------------------------------ 标准的做法 ----

def test_openai_compatible_list_is_read_newest_first(llm):
    found = list_models(probe(llm))
    assert found.ids == ALL and found.note == ""                      # 服务商给的顺序很随意，按发布时间重排
    (request,) = llm.requests
    assert (request["method"], request["path"], request["query"]) == ("GET", "/v1/models", {})
    assert request["headers"]["authorization"] == f"Bearer {GOOD_KEY}"
    assert request["headers"]["accept"] == "application/json" and "content-type" not in request["headers"]


def test_anthropic_format_list_is_read_page_by_page(llm):
    llm.page_size = 2
    assert list_models(probe(llm, fmt="anthropic")).ids == CHAT
    first, second = llm.requests
    assert first["path"] == second["path"] == "/v1/models"
    assert first["query"] == {} and second["query"] == {"after_id": "test-model"}      # 兼容服务：不带它可能不认识的参数
    assert first["headers"]["authorization"] == f"Bearer {GOOD_KEY}" and first["headers"]["x-api-key"] == GOOD_KEY

    llm.requests.clear()
    llm.ignore_cursor = True                                          # 不理会翻页参数、每次都回第一页的服务
    assert list_models(probe(llm, fmt="anthropic")).ids == CHAT[:2]
    assert len(llm.requests) == 2                                     # 发现没有新东西就停，不会一直翻下去


def test_official_anthropic_api_is_asked_for_active_models_in_one_page(llm, monkeypatch):
    monkeypatch.setattr(aiprofile, "ANTHROPIC_HOST", "127.0.0.1")     # 让模拟服务被当成官方接口
    profile = ApiProfile("anthropic", "anthropic", llm.url, "", GOOD_KEY)
    assert profile.is_anthropic_official
    assert list_models(profile).ids == CHAT
    (request,) = llm.requests
    query = request["query"]
    assert query["limit"] == str(MAX_MODELS)
    assert [v for k, v in query.items() if k.startswith("lifecycle")] == ["active"]    # 只要对新用户开放的


# -------------------------------------------- 文档里和标准做法不同的几家 ----

def test_qwen_uses_the_native_listing_with_its_filters(llm):
    found = list_models(probe(llm, "qwen", path="/compatible-mode/v1"))
    assert found.ids == ["test-model", "test-model-pro"] and "工具调用" in found.note
    (request,) = llm.requests
    assert request["path"] == "/api/v1/models"                        # 同一台主机上的另一个路径，不在兼容接口下面
    assert request["query"] == {"capabilities": "TG", "features": "function-calling", "page_size": "100",
                                "page_no": "1"}
    assert request["headers"]["authorization"] == f"Bearer {GOOD_KEY}"


def test_qwen_listing_is_paged_until_the_total_is_reached(llm):
    llm.models = [{"id": f"qwen-test-{n:03d}", "created": 0, "kind": "chat", "tools": True} for n in range(250)]
    found = list_models(probe(llm, "qwen", path="/compatible-mode/v1"))
    assert found.ids == [m["id"] for m in llm.models]
    assert [r["query"]["page_no"] for r in llm.requests] == ["1", "2", "3"]

    llm.requests.clear()
    llm.ignore_cursor = True                                          # 每次都回第一页
    assert len(list_models(probe(llm, "qwen", path="/compatible-mode/v1")).ids) == 100
    assert len(llm.requests) == 2


@pytest.mark.parametrize("provider, path, query, ids, note", [
    ("xai", "/v1/language-models", {}, CHAT, ""),
    ("siliconflow", "/v1/models", {"sub_type": "chat"}, CHAT, "只列出对话模型"),
    ("openrouter", "/v1/models", {"supported_parameters": "tools"}, CHAT[:2], "只列出支持工具调用的模型"),
    ("deepseek", "/v1/models", {}, ALL, ""),
])
def test_other_documented_variations(llm, provider, path, query, ids, note):
    found = list_models(probe(llm, provider))
    assert (found.ids, found.note) == (ids, note)
    (request,) = llm.requests
    assert (request["path"], request["query"]) == (path, query)


def test_gemini_names_lose_their_prefix(llm):
    llm.model_prefix = "models/"
    assert list_models(probe(llm, "gemini")).ids == ALL
    assert list_models(probe(llm, "other")).ids == [f"models/{name}" for name in ALL]      # 别家的名称原样保留


def test_standard_path_is_tried_when_the_documented_one_fails(llm):
    llm.canned["/api/v1/models"] = (404, {"code": "NotFound", "message": "no such api"})
    found = list_models(probe(llm, "qwen"))
    assert (found.ids, found.note) == (ALL, "")                       # 标准路径没有筛选，说明也就不带
    assert [r["path"] for r in llm.requests] == ["/api/v1/models", "/v1/models"]
    assert "page_no" not in llm.requests[1]["query"]

    llm.requests.clear()
    llm.canned["/v1/language-models"] = (200, {"models": []})         # 文档里的地址回了个空列表
    assert list_models(probe(llm, "xai")).ids == ALL
    assert [r["path"] for r in llm.requests] == ["/v1/language-models", "/v1/models"]


# ---------------------------------------------------------- 读不到的时候 ----

@pytest.mark.parametrize("fmt", FORMATS)
def test_wrong_key_and_missing_listing_are_told_apart(llm, fmt):
    error = failure(probe(llm, fmt=fmt, api_key="sk-wrong-key-000000"))
    assert "API Key 无效" in str(error) and "401" in str(error) and "sk-wrong" not in str(error)
    assert "可能是这家服务不提供模型列表" in str(error)                # 光凭 401 分不清是哪种情况，两种都说到

    error = failure(probe(llm, fmt=fmt, path="/nowhere"))
    assert "不提供模型列表（HTTP 404）" in str(error) and "手动填写" in str(error)
    assert "核对" in str(error) and error.config is False             # 地址是自己填的：提醒核对，但不算填错

    error = failure(probe(llm, fmt=fmt, path="/moved" + ("" if fmt == "anthropic" else "/v1")))
    assert "跳转" in str(error) and "307" in str(error)
    assert [r["path"] for r in llm.requests][-1].startswith("/moved")  # 没有跟着跳转走

    llm.requests.clear()
    error = failure(build_profile("other", "http://127.0.0.1:9" + ("" if fmt == "anthropic" else "/v1"), "",
                                  GOOD_KEY, None, fmt, need_model=False))        # 没有服务在听的端口
    assert "连不上接口地址 http://127.0.0.1:9" in str(error) and llm.requests == []


def test_preset_address_without_a_listing_is_not_blamed_on_the_user():
    preset = ApiProfile("zhipu", "openai", aiprofile.PRESET_MAP["zhipu"].base_url, "", GOOD_KEY)
    for status in (404, 405, 501):
        error = wire._listing_error(status, "", preset)
        assert f"HTTP {status}" in str(error) and "核对" not in str(error)
    assert "401" in str(wire._listing_error(401, "", preset)) and wire._listing_error(401, "", preset).config
    assert "不提供模型列表" not in str(wire._listing_error(500, "", preset))


@pytest.mark.parametrize("fmt", FORMATS)
def test_unexpected_answers_are_explained(llm, fmt):
    target = probe(llm, fmt=fmt)
    llm.canned["/v1/models"] = (200, "<html>welcome</html>")
    assert str(failure(target)) == NOT_A_LIST
    llm.canned["/v1/models"] = (200, {"object": "list", "data": []})
    assert str(failure(target)) == EMPTY_LIST
    llm.canned["/v1/models"] = (200, {"object": "list", "data": [{"id": "has space"}, {"id": 7}, {"name": "x"}]})
    assert str(failure(target)) == EMPTY_LIST                          # 没有一项像模型名称
    llm.canned["/v1/models"] = (400, {"error": {"message": f"bad request for {GOOD_KEY}"}})
    error = failure(target)
    assert GOOD_KEY not in str(error) and "***" in str(error) and "HTTP 400" in str(error)


def test_openai_compatible_oddities(llm, monkeypatch):
    target = probe(llm)
    llm.canned["/v1/models"] = (200, {"error": {"message": "listing is disabled for this key"}})
    assert str(failure(target)) == NOT_A_LIST + "服务商的说明：listing is disabled for this key"

    junk = [{"id": "ok-1", "created": 5}, {"id": "has space"}, {"id": ""}, {"id": 7}, {"name": "no-id"}, "bare-name",
            {"id": "x" * 200}, {"id": "ok-1"}, {"id": " padded "}, {"model": "by-model-key"}, None,
            {"id": "ok-2", "created": True}]
    llm.canned["/v1/models"] = (200, junk)                             # 直接回一个数组的也认
    assert list_models(target).ids == ["ok-1", "bare-name", "padded", "by-model-key", "ok-2"]

    llm.canned["/v1/models"] = (200, {"data": [{"id": f"m-{n}"} for n in range(MAX_MODELS + 50)]})
    found = list_models(target).ids
    assert len(found) == MAX_MODELS and found[0] == "m-0"

    monkeypatch.setattr(wire, "LIST_BYTES", 2000)
    assert "太大" in str(failure(target))


def test_most_specific_reason_wins_when_both_paths_fail(llm):
    llm.canned["/api/v1/models"] = (401, {"code": "InvalidApiKey", "message": "Invalid API-key provided."})
    error = failure(probe(llm, "qwen", path="/compatible-mode/v1"))    # 标准路径在这里是 404
    assert "401" in str(error) and "Invalid API-key provided." in str(error)
    assert [r["path"] for r in llm.requests] == ["/api/v1/models", "/compatible-mode/v1/models"]

    llm.canned["/api/v1/models"] = (404, {"message": "nope"})
    assert "不提供模型列表" in str(failure(probe(llm, "qwen", path="/compatible-mode/v1")))


# ---------------------------------------------------- 密钥只去它该去的地方 ----

def test_listing_never_uses_another_tools_environment(llm, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", "X-Gateway-Secret: other-tools-secret\nX-Team: research")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "other-tools-token")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:9")
    for fmt in FORMATS:
        assert list_models(probe(llm, fmt=fmt)).ids
    assert len(llm.requests) == 2                                     # 都发到了填写的地址，而不是环境变量里的
    for request in llm.requests:
        headers = request["headers"]
        assert "x-gateway-secret" not in headers and "x-team" not in headers
        assert headers["authorization"] == f"Bearer {GOOD_KEY}" and "other-tools" not in json.dumps(headers)


def test_every_listing_request_stays_on_the_filled_in_host(llm):
    host = llm.url.removeprefix("http://")
    for provider in aiprofile.PRESET_MAP:
        fmt = aiprofile.PRESET_MAP[provider].format or "openai"
        try:
            list_models(probe(llm, provider, fmt=fmt, path="/some/base"))
        except WireError:
            pass                                                      # 读没读到无所谓，只看请求发去了哪里
    assert len(llm.requests) >= len(aiprofile.PRESET_MAP)
    assert {r["headers"]["host"] for r in llm.requests} == {host}


def test_local_service_without_a_key_sends_no_auth_header(llm):
    error = failure(probe(llm, api_key=""))
    assert "authorization" not in llm.requests[0]["headers"] and "401" in str(error)     # 这个模拟服务要密钥
