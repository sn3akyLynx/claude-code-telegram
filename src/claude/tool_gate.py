"""Pre-execution tool gate for the Claude Agent SDK.

In ``TOOL_VALIDATION_MODE=enforce`` the existing :class:`ToolMonitor` rules
(allowed/disallowed tool names and file-tool path boundaries) are evaluated
inside a ``PreToolUse`` hook, which the Claude Code CLI awaits *before* the
tool runs. A deny decision therefore blocks execution instead of only being
reported after the fact.

``PreToolUse`` is used instead of ``can_use_tool`` because ``can_use_tool`` is
only consulted when the CLI's permission engine answers "ask". Tools listed in
``allowed_tools`` (the bot's default) are auto-approved and would never reach
the callback, and registering ``can_use_tool`` also switches the CLI to the
stdio permission prompt tool, which changes how un-listed tools are handled.
A hook that returns ``{}`` for allowed calls adds no prompts and does not
alter ``permission_mode``.
"""

from typing import Any, Awaitable, Callable, Dict, Optional, Tuple

import structlog
from claude_agent_sdk import HookMatcher
from claude_agent_sdk.types import HookCallback, HookContext, HookEvent

logger = structlog.get_logger()

# (tool_name, tool_input) -> (allowed, reason)
ToolGate = Callable[[str, Dict[str, Any]], Awaitable[Tuple[bool, Optional[str]]]]


def build_pre_tool_use_hook(
    gate: ToolGate,
) -> HookCallback:
    """Wrap ``gate`` as a ``PreToolUse`` hook callback.

    Allowed calls return ``{}`` (no opinion), so the CLI's normal permission
    flow still applies and nothing is auto-approved on the bot's behalf.
    Denied calls, and any gate failure (fail closed), return a deny decision.
    """

    async def _hook(
        input_data: Any, tool_use_id: Optional[str], context: HookContext
    ) -> Any:
        tool_name = str(input_data.get("tool_name", ""))
        tool_input = input_data.get("tool_input") or {}
        try:
            allowed, reason = await gate(tool_name, tool_input)
        except Exception as e:  # fail closed
            logger.error(
                "Tool gate failed; denying tool call",
                tool_name=tool_name,
                error=str(e),
            )
            allowed, reason = False, "Tool validation error"

        if allowed:
            return {}

        logger.warning(
            "Tool call blocked before execution",
            tool_name=tool_name,
            tool_use_id=tool_use_id,
            reason=reason,
        )
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason or "Tool call blocked",
            }
        }

    return _hook


def build_pre_tool_use_hooks(gate: ToolGate) -> Dict[HookEvent, list[HookMatcher]]:
    """Build the ``ClaudeAgentOptions.hooks`` mapping for ``gate``."""
    return {
        "PreToolUse": [HookMatcher(matcher=None, hooks=[build_pre_tool_use_hook(gate)])]
    }
