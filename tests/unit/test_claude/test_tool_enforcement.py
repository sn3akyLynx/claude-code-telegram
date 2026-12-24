"""Tests for TOOL_VALIDATION_MODE: pre-execution tool gate (issue #10)."""

from pathlib import Path
from typing import Any, Dict
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from claude_agent_sdk import ClaudeAgentOptions, HookMatcher, ResultMessage

from src.claude.facade import ClaudeIntegration
from src.claude.monitor import ToolMonitor
from src.claude.sdk_integration import ClaudeSDKManager
from src.claude.session import InMemorySessionStorage, SessionManager
from src.claude.tool_gate import build_pre_tool_use_hook, build_pre_tool_use_hooks
from src.config.settings import Settings
from src.security.validators import SecurityValidator


def _settings(tmp_path: Path, **kwargs: Any) -> Settings:
    return Settings(
        telegram_bot_token="test:token",
        telegram_bot_username="testbot",
        approved_directory=tmp_path,
        **kwargs,
    )


def _pre_tool_input(tool_name: str, tool_input: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "hook_event_name": "PreToolUse",
        "tool_name": tool_name,
        "tool_input": tool_input,
        "tool_use_id": "toolu_1",
    }


class TestSettings:
    def test_default_is_observe(self, tmp_path):
        assert _settings(tmp_path).tool_validation_mode == "observe"

    def test_enforce_normalized(self, tmp_path):
        s = _settings(tmp_path, tool_validation_mode=" ENFORCE ")
        assert s.tool_validation_mode == "enforce"

    def test_invalid_mode_rejected(self, tmp_path):
        with pytest.raises(ValueError):
            _settings(tmp_path, tool_validation_mode="strict")


class TestPreToolUseHook:
    async def test_deny_decision_returned_for_rejected_tool(self):
        gate = AsyncMock(return_value=(False, "Tool not allowed: Bash"))
        hook = build_pre_tool_use_hook(gate)
        out = await hook(_pre_tool_input("Bash", {"command": "ls"}), "toolu_1", {})
        spec = out["hookSpecificOutput"]
        assert spec["hookEventName"] == "PreToolUse"
        assert spec["permissionDecision"] == "deny"
        assert "Tool not allowed" in spec["permissionDecisionReason"]
        gate.assert_awaited_once_with("Bash", {"command": "ls"})

    async def test_allowed_tool_returns_no_decision(self):
        """Allowed calls add no prompt and no explicit allow/permission change."""
        hook = build_pre_tool_use_hook(AsyncMock(return_value=(True, None)))
        assert await hook(_pre_tool_input("Read", {"file_path": "a"}), None, {}) == {}

    async def test_gate_exception_fails_closed(self):
        hook = build_pre_tool_use_hook(AsyncMock(side_effect=RuntimeError("boom")))
        out = await hook(_pre_tool_input("Read", {}), None, {})
        assert out["hookSpecificOutput"]["permissionDecision"] == "deny"

    def test_hooks_mapping_matches_all_tools(self):
        hooks = build_pre_tool_use_hooks(AsyncMock())
        (matcher,) = hooks["PreToolUse"]
        assert isinstance(matcher, HookMatcher)
        assert matcher.matcher is None and len(matcher.hooks) == 1


class TestMonitorRulesViaGate:
    """The gate reuses the existing ToolMonitor allow/deny/path rules."""

    @pytest.fixture
    def monitor(self, tmp_path):
        cfg = _settings(
            tmp_path,
            claude_allowed_tools=["Read", "Write", "Bash"],
            claude_disallowed_tools=["Write"],
        )
        return cfg, ToolMonitor(cfg, SecurityValidator(tmp_path), agentic_mode=True)

    async def _decide(self, monitor, tmp_path, name, tool_input):
        hook = build_pre_tool_use_hook(
            lambda n, i: monitor.validate_tool_call(n, i, tmp_path, 1)
        )
        return await hook(_pre_tool_input(name, tool_input), None, {})

    async def test_unlisted_tool_denied(self, monitor, tmp_path):
        _, m = monitor
        out = await self._decide(m, tmp_path, "WebFetch", {"url": "http://x"})
        assert out["hookSpecificOutput"]["permissionDecision"] == "deny"

    async def test_disallowed_tool_denied(self, monitor, tmp_path):
        _, m = monitor
        out = await self._decide(m, tmp_path, "Write", {"file_path": "a.txt"})
        assert out["hookSpecificOutput"]["permissionDecision"] == "deny"

    async def test_path_outside_approved_dir_denied(self, monitor, tmp_path):
        _, m = monitor
        out = await self._decide(m, tmp_path, "Read", {"file_path": "/etc/passwd"})
        assert out["hookSpecificOutput"]["permissionDecision"] == "deny"

    async def test_allowed_read_inside_dir_passes(self, monitor, tmp_path):
        _, m = monitor
        assert await self._decide(m, tmp_path, "Read", {"file_path": "a.txt"}) == {}

    async def test_agentic_bash_not_pattern_checked(self, monitor, tmp_path):
        """No new agentic Bash blocklist: pipes/redirects remain allowed."""
        _, m = monitor
        out = await self._decide(m, tmp_path, "Bash", {"command": "ls | wc -l > o"})
        assert out == {}

    async def test_disable_tool_validation_keeps_path_rules(self, tmp_path):
        cfg = _settings(
            tmp_path, claude_allowed_tools=["Read"], disable_tool_validation=True
        )
        m = ToolMonitor(cfg, SecurityValidator(tmp_path), agentic_mode=True)
        # name rules skipped
        assert (await self._decide(m, tmp_path, "WebFetch", {"url": "u"})) == {}
        # path rules still enforced
        out = await self._decide(m, tmp_path, "Read", {"file_path": "/etc/passwd"})
        assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


def _fake_client_factory(captured):
    def factory(options):
        captured.append(options)
        client = AsyncMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)
        client.query = AsyncMock()

        async def receive():
            yield ResultMessage(
                subtype="success",
                duration_ms=1,
                duration_api_ms=1,
                is_error=False,
                num_turns=1,
                session_id="s",
                total_cost_usd=0.0,
                result="ok",
            )

        client._query = MagicMock()
        client._query.receive_messages = receive
        return client

    return factory


class TestWiringIntoOptions:
    async def _run(self, cfg, tool_gate):
        captured: list = []
        with (
            patch(
                "src.claude.sdk_integration.ClaudeSDKClient",
                side_effect=_fake_client_factory(captured),
            ),
            patch("src.claude.sdk_integration.parse_message", side_effect=lambda x: x),
        ):
            await ClaudeSDKManager(cfg).execute_command(
                prompt="hi",
                working_directory=cfg.approved_directory,
                tool_gate=tool_gate,
            )
        return captured[0]

    async def test_enforce_registers_hook_without_changing_permissions(self, tmp_path):
        cfg = _settings(tmp_path, tool_validation_mode="enforce")
        options = await self._run(cfg, AsyncMock(return_value=(False, "no")))
        assert isinstance(options, ClaudeAgentOptions)
        assert options.hooks and "PreToolUse" in options.hooks
        assert options.can_use_tool is None
        assert options.permission_mode is None
        assert options.permission_prompt_tool_name is None
        assert options.allowed_tools == cfg.claude_allowed_tools
        assert options.sandbox["excludedCommands"] == cfg.sandbox_excluded_commands
        # The registered hook actually denies via the supplied gate
        hook = options.hooks["PreToolUse"][0].hooks[0]
        out = await hook(_pre_tool_input("Bash", {}), None, {})
        assert out["hookSpecificOutput"]["permissionDecision"] == "deny"

    async def test_observe_registers_no_hook(self, tmp_path):
        cfg = _settings(tmp_path)
        options = await self._run(cfg, AsyncMock(return_value=(False, "no")))
        assert not options.hooks

    async def test_enforce_without_gate_registers_nothing(self, tmp_path):
        cfg = _settings(tmp_path, tool_validation_mode="enforce")
        assert not (await self._run(cfg, None)).hooks


class TestFacadeModes:
    def _facade(self, cfg):
        sdk = MagicMock()
        response = MagicMock(
            session_id="s", cost=0.0, duration_ms=1, num_turns=1, tools_used=[]
        )
        response.is_error = False
        response.content = "ok"
        sdk.execute_command = AsyncMock(return_value=response)
        monitor = MagicMock()
        monitor.validate_tool_call = AsyncMock(
            return_value=(False, "Tool not allowed: X")
        )
        facade = ClaudeIntegration(
            cfg,
            sdk_manager=sdk,
            session_manager=SessionManager(cfg, InMemorySessionStorage()),
            tool_monitor=monitor,
        )
        return facade, sdk, monitor

    async def test_enforce_passes_gate_that_uses_monitor(self, tmp_path):
        cfg = _settings(tmp_path, tool_validation_mode="enforce")
        facade, sdk, monitor = self._facade(cfg)
        await facade.run_command("p", tmp_path, user_id=7)
        gate = sdk.execute_command.await_args.kwargs["tool_gate"]
        assert await gate("X", {"a": 1}) == (False, "Tool not allowed: X")
        monitor.validate_tool_call.assert_awaited_once_with("X", {"a": 1}, tmp_path, 7)

    async def test_enforce_keeps_the_gate_on_the_resume_retry(self, tmp_path):
        cfg = _settings(tmp_path, tool_validation_mode="enforce")
        facade, sdk, _ = self._facade(cfg)
        response = sdk.execute_command.return_value
        await facade.run_command("p", tmp_path, user_id=7)
        sdk.execute_command.reset_mock()
        sdk.execute_command.side_effect = [
            Exception("No conversation found with session ID"),
            response,
        ]

        await facade.run_command("p", tmp_path, user_id=7)

        first, retry = sdk.execute_command.await_args_list
        assert first.kwargs["session_id"] and retry.kwargs["session_id"] is None
        assert retry.kwargs["tool_gate"] is not None
        assert await retry.kwargs["tool_gate"]("X", {}) == (
            False,
            "Tool not allowed: X",
        )

    async def test_observe_passes_no_gate(self, tmp_path):
        cfg = _settings(tmp_path)
        facade, sdk, _ = self._facade(cfg)
        await facade.run_command("p", tmp_path, user_id=7)
        assert "tool_gate" not in sdk.execute_command.await_args.kwargs
