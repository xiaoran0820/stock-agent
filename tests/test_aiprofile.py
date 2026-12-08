"""设置页里"接入自己的 API"：填写内容的校验、保存位置和权限、对外的掩码。"""

import json
import os
from urllib.parse import urlsplit

import pytest

from stockagent.aiprofile import (FORMATS, PRESET_MAP, PRESETS, ApiProfile, ProfileError, ProfileStore, build_profile,
                                  is_local_host, normalize_base_url, presets_public)

KEY = "sk-test-not-a-real-key-1234"          # 测试专用，不是任何真实服务的密钥
LOCAL_PRESETS = ("ollama", "lmstudio")      # 本机的模型服务：只有它们的地址是 http://localhost，可以不填密钥


@pytest.mark.parametrize("raw, fmt, expected", [
    ("api.deepseek.com", "openai", "https://api.deepseek.com"),                       # 只贴了域名
    ("https://API.DeepSeek.com/", "openai", "https://api.deepseek.com"),
    ("https://api.deepseek.com/v1/chat/completions/", "openai", "https://api.deepseek.com/v1"),   # 贴了完整请求地址
    ("https://api.deepseek.com/anthropic/v1/messages", "anthropic", "https://api.deepseek.com/anthropic"),
    ("https://gateway.example/claude/v1", "anthropic", "https://gateway.example/claude"),         # /v1 由 SDK 自己拼
    ("http://localhost:11434/v1", "openai", "http://localhost:11434/v1"),             # 本机服务可以用 http
    ("http://192.168.1.5:8080", "openai", "http://192.168.1.5:8080"),
    ("http://[::1]:8000/v1", "openai", "http://[::1]:8000/v1"),
    ("http://nas/v1", "openai", "http://nas/v1"),
    ("", "openai", ""),
])
def test_base_url_is_normalized(raw, fmt, expected):
    assert normalize_base_url(raw, fmt) == expected


@pytest.mark.parametrize("raw, hint", [
    ("http://api.example.com/v1", "https://"),                    # 公网地址不能明文传密钥
    ("ftp://api.example.com", "https://"),
    ("https://user:secret@api.example.com", "用户名或密码"),
    ("https://api.example.com/v1?key=abc", "?"),
    ("https://api.example.com/v 1", "格式不对"),
    ("https://", "https://"),
    ("https://[bad", "格式不对"),
    ("https://api.example.com:99999", "格式不对"),
])
def test_bad_base_urls_are_rejected_with_a_reason(raw, hint):
    with pytest.raises(ProfileError) as err:
        normalize_base_url(raw, "openai")
    assert hint in str(err.value)


def test_which_hosts_count_as_local():
    assert all(is_local_host(h) for h in ("localhost", "127.0.0.1", "::1", "10.0.0.8", "192.168.1.5", "nas",
                                          "ollama.local", "box.lan"))
    assert not any(is_local_host(h) for h in ("api.deepseek.com", "8.8.8.8", "localhost.evil.example", ""))


def test_presets_fill_in_the_address_and_format():
    p = build_profile("deepseek", "", " deepseek-v4-pro ", f" {KEY}\n")
    assert (p.format, p.base_url, p.model, p.api_key) == ("openai", "https://api.deepseek.com", "deepseek-v4-pro", KEY)
    claude = build_profile("anthropic", "", "claude-opus-5-5", KEY)
    assert (claude.format, claude.base_url, claude.is_anthropic_official) == ("anthropic", "https://api.anthropic.com", True)
    ids = [x["id"] for x in presets_public()]
    assert ids[0] == "anthropic" and ids[-1] == "other" and len(ids) == len(set(ids))    # Claude 打头，"其他"收尾
    assert {"deepseek", "qwen", "zhipu", "kimi", "doubao", "ernie", "hunyuan", "minimax", "siliconflow",
            "openai", "gemini", "xai", "openrouter", "ollama", "lmstudio"} <= set(ids)


def test_every_preset_is_well_formed():
    for p in PRESETS:
        if p.id == "other":
            assert (p.format, p.base_url, p.models) == ("", "", ())
            continue
        assert p.format in FORMATS and p.models and p.note, p.id
        assert normalize_base_url(p.base_url, p.format) == p.base_url, p.id       # 已是规范形式
        assert not any(" " in m for m in p.models), p.id
        if p.id in LOCAL_PRESETS:                                                 # 本机的模型服务，见下一条
            assert p.base_url.startswith("http://localhost:"), p.id
        else:
            assert p.base_url.startswith("https://"), p.id                        # 其余的一律 https
        built = build_profile(p.id, "", p.models[0], KEY)
        assert (built.provider, built.format, built.base_url) == (p.id, p.format, p.base_url)
    assert {x["id"]: x["note"] for x in presets_public()}["zhipu"].startswith("密钥在智谱开放平台")


def test_local_presets_need_no_key_and_never_carry_one_elsewhere():
    assert [p.id for p in PRESETS if is_local_host(urlsplit(p.base_url).hostname or "")] == list(LOCAL_PRESETS)
    for pid in LOCAL_PRESETS:
        p = PRESET_MAP[pid]
        assert p.format == "openai" and p.base_url.endswith("/v1") and "API Key" in p.note, pid
        bare = build_profile(pid, "", p.models[0], "")                             # 不填密钥也行
        assert (bare.base_url, bare.api_key) == (p.base_url, ""), pid
        port = urlsplit(p.base_url).port
        lan = build_profile(pid, f"http://192.168.1.20:{port}/v1", p.models[0], "")  # 局域网另一台电脑：也可以不填
        assert (lan.base_url, lan.api_key) == (f"http://192.168.1.20:{port}/v1", ""), pid
        keyed = build_profile(pid, "", p.models[0], KEY)                          # 开了令牌的照样能填
        assert keyed.api_key == KEY
        moved = build_profile(pid, f"http://192.168.1.20:{port}/v1", p.models[0], "", keyed)
        assert moved.api_key == ""                                                # 换到别的本机地址：不带上旧密钥
        with pytest.raises(ProfileError, match="重新填写"):                        # 换到外面的地址：要重新填
            build_profile(pid, "https://models.example.com/v1", p.models[0], "", keyed)
        with pytest.raises(ProfileError, match="请填写 API Key"):
            build_profile(pid, "https://models.example.com/v1", p.models[0], "")
        with pytest.raises(ProfileError, match="https"):                          # 外面的地址不能用 http
            build_profile(pid, f"http://models.example.com:{port}/v1", p.models[0], KEY)


def test_listing_rules_are_well_formed_and_stay_on_the_same_host():
    special = {p.id: p.listing for p in PRESETS if p.listing}
    assert set(special) == {"qwen", "siliconflow", "gemini", "xai", "openrouter"}       # 文档里和标准做法不同的几家
    for p in PRESETS:
        assert set(p.listing) <= {"url", "query", "paged", "strip", "note"}, p.id
        assert all(isinstance(k, str) and isinstance(v, str) for k, v in p.listing.get("query", {}).items()), p.id
        if "url" in p.listing:
            parts = urlsplit(p.base_url)
            origin = f"{parts.scheme}://{parts.netloc}"
            url = p.listing["url"].format(base=p.base_url, origin=origin)
            assert url.startswith(origin + "/") and "{" not in url, p.id                # 密钥不会被带到别的主机
        if p.listing.get("paged"):
            assert p.listing["query"]["page_size"].isdigit(), p.id
    assert "listing" not in presets_public()[0]                                         # 这些规则不用给网页


def test_model_can_be_left_out_when_only_listing_models():
    current = build_profile("deepseek", "", "deepseek-v4-pro", KEY)
    probe = build_profile("deepseek", "", "", KEY, need_model=False)
    assert (probe.model, probe.base_url, probe.api_key) == ("", "https://api.deepseek.com", KEY)
    assert build_profile("deepseek", "", "", "", current, need_model=False).api_key == KEY          # 地址没换：沿用密钥
    with pytest.raises(ProfileError) as err:                                                        # 其余的规则一条不少
        build_profile("other", "https://relay.example/v1", "", "", current, need_model=False)
    assert "重新填写" in str(err.value)
    with pytest.raises(ProfileError):
        build_profile("deepseek", "", "", "", need_model=False)
    with pytest.raises(ProfileError):
        build_profile("deepseek", "", "has space", KEY, need_model=False)
    with pytest.raises(ProfileError):
        build_profile("deepseek", "", "", KEY)                                                      # 保存时仍然必须有模型


def test_other_lets_the_user_pick_the_format():
    assert build_profile("other", "https://api.example.com/v1", "m", KEY).format == "openai"       # 不选时按最常见的
    custom = build_profile("other", "https://api.example.com/v1/messages", "m", KEY, None, "anthropic")
    assert (custom.format, custom.base_url, custom.provider_name) == ("anthropic", "https://api.example.com", "其他服务")
    with pytest.raises(ProfileError) as err:
        build_profile("other", "https://api.example.com", "m", KEY, None, "telnet")
    assert "接口格式" in str(err.value)
    assert build_profile("deepseek", "", "m", KEY, None, "anthropic").format == "openai"           # 有预设的不受它影响


def test_profiles_saved_by_an_older_version_show_up_as_other():
    old = ApiProfile("openai-compatible", "openai", "https://api.example.com/v1", "m", KEY)
    assert old.public()["provider"] == "other" and old.provider_name == "其他服务" and old.preset.extra == {}


@pytest.mark.parametrize("args, hint", [
    (("nope", "https://x.example", "m", KEY), "选择要接入的服务"),
    (("other", "", "m", KEY), "接口地址"),
    (("deepseek", "", "  ", KEY), "模型名称"),
    (("deepseek", "", "deepseek flash", KEY), "模型名称"),
    (("deepseek", "", "deepseek-flash", ""), "API Key"),
    (("deepseek", "", "deepseek-flash", "sk abc"), "API Key"),
])
def test_incomplete_input_is_rejected(args, hint):
    with pytest.raises(ProfileError) as err:
        build_profile(*args)
    assert hint in str(err.value)


def test_local_services_may_have_no_key():
    p = build_profile("other", "http://localhost:11434/v1", "qwen3:8b", "")
    assert p.api_key == "" and p.public()["key_hint"] == "未填写"


def test_blank_key_keeps_the_saved_one_only_for_the_same_address():
    current = build_profile("deepseek", "", "deepseek-v4-pro", KEY)
    same = build_profile("deepseek", "https://api.deepseek.com/v1", "deepseek-flash", "", current)   # 只换了模型和路径
    assert same.api_key == KEY and same.model == "deepseek-flash"
    other_format = build_profile("other", "https://api.deepseek.com/anthropic", "deepseek-flash", "", current, "anthropic")
    assert other_format.api_key == KEY                              # 同一家的另一种接口格式，地址没换

    with pytest.raises(ProfileError) as err:                        # 换了地址：已保存的密钥不能跟着发过去
        build_profile("other", "https://relay.example/v1", "deepseek-flash", "", current)
    assert "重新填写" in str(err.value)
    with pytest.raises(ProfileError):                               # 端口不同也算换了地址
        build_profile("other", "https://api.deepseek.com:8443", "deepseek-flash", "", current)
    local = build_profile("other", "http://localhost:11434/v1", "qwen3:8b", "", current)
    assert local.api_key == ""                                      # 本机服务可以不填，但也不会带上旧密钥


def test_public_view_never_contains_the_key():
    p = build_profile("deepseek", "", "deepseek-v4-pro", KEY)
    view = p.public()
    assert view["key_hint"] == "····1234" and view["provider_name"] == "DeepSeek"
    assert KEY not in json.dumps(view, ensure_ascii=False) and "api_key" not in view
    assert build_profile("deepseek", "", "m", "short-key").public()["key_hint"] == "已保存"    # 太短的密钥不露末位


def test_fingerprint_ignores_key_rotation():
    a = build_profile("deepseek", "", "deepseek-v4-pro", KEY)
    b = build_profile("deepseek", "", "deepseek-v4-pro", KEY + "-rotated")
    c = build_profile("deepseek", "", "deepseek-flash", KEY)
    assert a.fingerprint() == b.fingerprint() != c.fingerprint()


def test_store_is_empty_by_default_and_round_trips(tmp_path):
    store = ProfileStore(tmp_path / "data")
    assert store.get() is None and not store.path.exists()          # 默认不接任何 API
    saved = store.save(build_profile("deepseek", "", "deepseek-v4-pro", KEY))
    assert saved.saved_at > 0 and store.get() == saved
    assert ProfileStore(tmp_path / "data").get() == saved           # 重启后还在
    if os.name == "posix":
        assert store.path.stat().st_mode & 0o777 == 0o600           # 只有本人可读写
    assert not list(store.path.parent.glob("*.tmp"))
    assert store.clear() is True and store.get() is None and not store.path.exists()
    assert store.clear() is False


def test_tightens_permissions_when_overwriting(tmp_path):
    if os.name != "posix":
        pytest.skip("权限位只在 POSIX 系统上有意义")
    store = ProfileStore(tmp_path)
    store.path.write_text("{}", encoding="utf-8")
    os.chmod(store.path, 0o644)
    store.save(build_profile("deepseek", "", "deepseek-v4-pro", KEY))
    assert store.path.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("content", ["not json", "[]", '{"provider": "deepseek"}',
                                     '{"provider":"x","format":"telnet","base_url":"https://a.example","model":"m"}'])
def test_damaged_file_counts_as_not_connected(tmp_path, content):
    store = ProfileStore(tmp_path)
    store.path.write_text(content, encoding="utf-8")
    assert store.get() is None


def test_profile_is_plain_data():
    p = ApiProfile("deepseek", "openai", "https://api.deepseek.com", "deepseek-v4-pro", KEY)
    assert p.host == "api.deepseek.com" and not p.is_anthropic_official
