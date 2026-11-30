"""凭据来源：只认 .env 里写的（或 ant auth login），不使用从别的工具继承来的环境变量。"""

from pathlib import Path

from stockagent.aiprofile import ProfileStore
from stockagent.brain import agent_status
from stockagent.config import Settings, scrub_inherited_credentials


def test_inherited_gateway_token_and_base_url_are_dropped():
    env = {"ANTHROPIC_AUTH_TOKEN": "other-tool-token", "ANTHROPIC_BASE_URL": "https://gateway.example/anthropic",
           "ANTHROPIC_MODEL": "some-other-model", "PATH": "/usr/bin"}
    ignored = scrub_inherited_credentials(env, {})
    assert ignored == ["ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"]
    assert env == {"ANTHROPIC_MODEL": "some-other-model", "PATH": "/usr/bin"}      # 其他变量不动


def test_plain_exported_api_key_is_kept():
    env = {"ANTHROPIC_API_KEY": "exported-key"}
    assert scrub_inherited_credentials(env, {}) == []
    assert env == {"ANTHROPIC_API_KEY": "exported-key"}


def test_api_key_that_travels_with_a_foreign_gateway_is_dropped_too():
    env = {"ANTHROPIC_API_KEY": "relay-key", "ANTHROPIC_BASE_URL": "https://relay.example"}
    assert scrub_inherited_credentials(env, {}) == ["ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL"]
    assert env == {}


def test_values_written_in_dotenv_win_over_inherited_ones():
    env = {"ANTHROPIC_API_KEY": "inherited-key", "ANTHROPIC_AUTH_TOKEN": "other-tool-token",
           "ANTHROPIC_BASE_URL": "https://gateway.example"}
    ignored = scrub_inherited_credentials(env, {"ANTHROPIC_API_KEY": "key-from-dotenv", "STOCKAGENT_PORT": "9000"})
    assert ignored == ["ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"]
    assert env == {"ANTHROPIC_API_KEY": "key-from-dotenv"}


def test_gateway_configured_on_purpose_in_dotenv_is_respected():
    own = {"ANTHROPIC_BASE_URL": "https://my-proxy.example", "ANTHROPIC_AUTH_TOKEN": "my-proxy-token"}
    env = {"ANTHROPIC_BASE_URL": "https://inherited.example", "ANTHROPIC_AUTH_TOKEN": "inherited-token"}
    assert scrub_inherited_credentials(env, own) == []
    assert env == own


def test_empty_values_are_removed_rather_than_used_as_empty_keys():
    env = {"ANTHROPIC_API_KEY": "", "ANTHROPIC_AUTH_TOKEN": ""}
    assert scrub_inherited_credentials(env, {"ANTHROPIC_API_KEY": ""}) == []
    assert env == {}


def test_status_reports_what_was_ignored(monkeypatch, tmp_path):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path / "no-profile"))
    settings = Settings(host="127.0.0.1", port=8000, app_password="", data_dir=Path(tmp_path), agent_id="",
                        environment_id="", session_budget_usd=2.0, workspace="default", fake_brain=False,
                        ignored_env=("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"))
    status = settings.managed_status()
    assert status == {"ready": False, "missing": ["credentials", "agent"]}     # 继承来的令牌不算"已有凭据"
    overall = agent_status(settings, ProfileStore(tmp_path))
    assert overall == {"ready": False, "mode": "off", "missing": ["api"],     # 默认：不接任何模型
                       "ignored_env": ["ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"]}


def test_inherited_custom_headers_are_dropped_too():
    env = {"ANTHROPIC_CUSTOM_HEADERS": "X-Gateway-Secret: abc", "ANTHROPIC_API_KEY": "exported-key"}
    assert scrub_inherited_credentials(env, {}) == ["ANTHROPIC_CUSTOM_HEADERS"]
    assert env == {"ANTHROPIC_API_KEY": "exported-key"}
    own = {"ANTHROPIC_CUSTOM_HEADERS": "X-Mine: 1"}
    env = {"ANTHROPIC_CUSTOM_HEADERS": "X-Inherited: 1"}
    assert scrub_inherited_credentials(env, own) == [] and env == own
