"""Tests that bot secrets never reach the Claude CLI subprocess (issue #10)."""

import os
from pathlib import Path
from unittest.mock import patch

import pytest
from claude_agent_sdk import ClaudeAgentOptions
from claude_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport

from src.claude.sdk_integration import ClaudeSDKManager
from src.config.loader import load_config
from src.config.settings import Settings
from src.security.env_isolation import (
    bot_secret_env_names,
    clean_env_snapshot,
    scrub_bot_secrets,
)

BOT_SECRETS = {
    "TELEGRAM_BOT_TOKEN": "123:bot-token-value",
    "WEBHOOK_SECRET_TOKEN": "webhook-secret-token-value",
    "GITHUB_WEBHOOK_SECRET": "gh-secret-value",
    "WEBHOOK_API_SECRET": "api-secret-value",
    "AUTH_TOKEN_SECRET": "auth-secret-value",
    "OPENROUTER_API_KEY": "openrouter-key-value",
    "MISTRAL_API_KEY": "mistral-key-value",
    "OPENAI_API_KEY": "openai-key-value",
}
ANTHROPIC_AND_SYSTEM = {
    "ANTHROPIC_API_KEY": "sk-ant-keep",
    "ANTHROPIC_BASE_URL": "https://proxy.example",
    "ANTHROPIC_AUTH_TOKEN": "keep-auth-token",
    "CLAUDE_CODE_OAUTH_TOKEN": "keep-oauth",
    "CLAUDE_CODE_USE_BEDROCK": "1",
    "CLAUDE_CODE_USE_VERTEX": "1",
    "AWS_ACCESS_KEY_ID": "AKIAKEEP",
    "AWS_SECRET_ACCESS_KEY": "keep-aws",
    "AWS_BEARER_TOKEN_BEDROCK": "keep-bearer",
    "GOOGLE_APPLICATION_CREDENTIALS": "/keep.json",
    "HOME": "/home/keep",
}


def test_denylist_covers_all_secret_settings_fields():
    assert bot_secret_env_names() == set(BOT_SECRETS)


def test_denylist_never_contains_anthropic_or_claude_names():
    for name in bot_secret_env_names():
        assert not name.startswith(("ANTHROPIC_", "CLAUDE_"))


def test_scrub_removes_only_bot_secrets():
    env = {**BOT_SECRETS, **ANTHROPIC_AND_SYSTEM}
    removed = scrub_bot_secrets(env)
    assert removed == set(BOT_SECRETS)
    assert env == ANTHROPIC_AND_SYSTEM
    assert scrub_bot_secrets(env) == set()  # idempotent


async def _captured_child_env(tmp_path: Path, options_env=None):
    """Run the SDK transport's real env-building code; capture the child env."""
    captured = {}

    class Stop(Exception):
        pass

    async def fake_open_process(cmd, **kwargs):
        captured.update(kwargs["env"])
        raise Stop

    transport = SubprocessCLITransport(
        prompt="x",
        options=ClaudeAgentOptions(
            cli_path="/bin/true", cwd=str(tmp_path), env=options_env or {}
        ),
    )
    with (
        patch.dict(os.environ, {"CLAUDE_AGENT_SDK_SKIP_VERSION_CHECK": "1"}),
        patch(
            "claude_agent_sdk._internal.transport.subprocess_cli.anyio.open_process",
            fake_open_process,
        ),
    ):
        with pytest.raises(Exception):
            await transport.connect()
    assert captured, "child env was not built"
    return captured


async def test_sdk_child_env_excludes_bot_secrets_but_keeps_anthropic(
    tmp_path, monkeypatch
):
    for k, v in {**BOT_SECRETS, **ANTHROPIC_AND_SYSTEM}.items():
        monkeypatch.setenv(k, v)

    cfg = Settings(
        telegram_bot_token="123:bot-token-value",
        telegram_bot_username="b",
        approved_directory=tmp_path,
    )
    ClaudeSDKManager(cfg)  # scrubs os.environ

    child = await _captured_child_env(tmp_path)

    for name, value in BOT_SECRETS.items():
        assert name not in child
        assert value not in child.values()
    for name, value in ANTHROPIC_AND_SYSTEM.items():
        assert child[name] == value


async def test_without_scrub_the_sdk_would_leak(tmp_path, monkeypatch):
    """Control: confirms the harness observes inherited os.environ."""
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "leaky")
    assert (await _captured_child_env(tmp_path))["TELEGRAM_BOT_TOKEN"] == "leaky"


async def test_api_key_from_settings_still_reaches_child(tmp_path, monkeypatch):
    # delenv alone records nothing to undo when the name is absent, and the
    # manager writes it: set it first so monkeypatch removes it afterwards.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    cfg = Settings(
        telegram_bot_token="t:t",
        telegram_bot_username="b",
        approved_directory=tmp_path,
        anthropic_api_key="sk-ant-from-settings",
    )
    ClaudeSDKManager(cfg)
    child = await _captured_child_env(tmp_path)
    assert child["ANTHROPIC_API_KEY"] == "sk-ant-from-settings"


def test_scrub_matches_names_in_any_case():
    """Settings reads names case-insensitively, so scrubbing must too."""
    secrets = {name.lower(): value for name, value in BOT_SECRETS.items()}
    secrets["Telegram_Bot_Token"] = "123:mixed"
    kept = {name.lower(): value for name, value in ANTHROPIC_AND_SYSTEM.items()}
    env = {**secrets, **kept}

    assert clean_env_snapshot(env) == kept
    assert scrub_bot_secrets(env) == set(secrets)
    assert env == kept


def test_lower_case_dotenv_secrets_are_scrubbed(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text(
        "telegram_bot_token=123:from-dotenv\n"
        "telegram_bot_username=b\n"
        f"approved_directory={tmp_path}\n"
        "allowed_users=1\n"
        "Github_Webhook_Secret=dotenv-gh-value\n"
    )
    monkeypatch.chdir(tmp_path)
    with patch.dict(os.environ):
        for name in [n for n in os.environ if n.upper() in bot_secret_env_names()]:
            del os.environ[name]
        cfg = load_config(env="testing")
        assert cfg.telegram_token_str == "123:from-dotenv"
        present = "telegram_bot_token" in os.environ
        assert present

        ClaudeSDKManager(cfg)

        # Compare names only: a failure must not print the environment.
        names = {"telegram_bot_token", "Github_Webhook_Secret"}
        assert names.intersection(os.environ.keys()) == set()


async def test_secrets_are_scrubbed_again_before_each_command(tmp_path, monkeypatch):
    cfg = Settings(
        telegram_bot_token="t:t",
        telegram_bot_username="b",
        approved_directory=tmp_path,
    )
    manager = ClaudeSDKManager(cfg)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:set-after-startup")
    seen = []

    def client(options):
        seen.append("TELEGRAM_BOT_TOKEN" in os.environ)
        raise RuntimeError("stop before spawning")

    with patch("src.claude.sdk_integration.ClaudeSDKClient", side_effect=client):
        with pytest.raises(Exception):
            await manager.execute_command(prompt="hi", working_directory=tmp_path)

    assert seen == [False]
