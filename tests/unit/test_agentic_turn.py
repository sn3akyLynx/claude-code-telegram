"""The agentic turn shared by message types (decision ent_6ce53ce0e8e3)."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.bot.orchestrator import MessageOrchestrator
from src.claude.exceptions import ClaudeToolValidationError
from src.claude.sdk_integration import ClaudeResponse
from src.config import create_test_config


def _response(content: str, **kwargs: object) -> ClaudeResponse:
    return ClaudeResponse(
        content=content,
        session_id="session-new",
        cost=0.01,
        duration_ms=5,
        num_turns=1,
        **kwargs,
    )


class Turn:
    """A Telegram update and context that record what happens, in order."""

    def __init__(self, tmp_path, text: str = "please help") -> None:
        self.events: list = []
        self.settings = create_test_config(
            approved_directory=str(tmp_path), agentic_mode=True
        )

        progress = AsyncMock()
        progress.delete.side_effect = lambda: self.events.append("delete progress")
        progress.edit_text.side_effect = lambda *a, **k: self.events.append("edit")

        async def reply_text(body, **kwargs):
            self.events.append(("reply", body, kwargs.get("reply_to_message_id")))
            return progress

        self.update = MagicMock()
        self.update.effective_user.id = 123
        self.update.message.text = text
        self.update.message.message_id = 77
        self.update.message.chat.send_action = AsyncMock()
        self.update.message.reply_text = AsyncMock(side_effect=reply_text)

        self.claude = AsyncMock()
        self.claude.run_command.return_value = _response("**Done** <ok>")
        self.storage = AsyncMock()
        self.audit = AsyncMock()

        self.context = MagicMock()
        self.context.user_data = {}
        self.context.bot_data = {
            "claude_integration": self.claude,
            "storage": self.storage,
            "rate_limiter": None,
            "audit_logger": self.audit,
        }
        self.orchestrator = MessageOrchestrator(self.settings, {})

    @property
    def replies(self) -> list:
        return [e for e in self.events if isinstance(e, tuple)]


@pytest.fixture
def turn(tmp_path) -> Turn:
    return Turn(tmp_path)


async def test_typed_message_deletes_progress_before_sending_reply(turn):
    await turn.orchestrator.agentic_text(turn.update, turn.context)

    assert turn.events == [
        ("reply", "Working...", None),
        "delete progress",
        ("reply", "<b>Done</b> &lt;ok&gt;", 77),
    ]
    assert turn.claude.run_command.call_args.kwargs["prompt"] == "please help"
    saved = turn.storage.save_claude_interaction.call_args.kwargs
    assert saved["prompt"] == "please help"
    turn.audit.log_command.assert_called_once_with(
        user_id=123, command="text_message", args=["please help"], success=True
    )


async def test_only_first_message_of_long_reply_replies_to_the_user(turn, monkeypatch):
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    turn.claude.run_command.return_value = _response("word " * 2000)

    await turn.orchestrator.agentic_text(turn.update, turn.context)

    reply_targets = [r[2] for r in turn.replies[1:]]
    assert len(reply_targets) > 1
    assert reply_targets[0] == 77
    assert set(reply_targets[1:]) == {None}


async def test_new_session_intent_survives_a_failed_run(turn):
    turn.context.user_data["force_new_session"] = True
    turn.claude.run_command.side_effect = RuntimeError("boom")

    await turn.orchestrator.agentic_text(turn.update, turn.context)

    assert turn.context.user_data["force_new_session"] is True
    assert turn.events[1] == "delete progress"
    assert turn.audit.log_command.call_args.kwargs["success"] is False

    turn.claude.run_command.side_effect = None
    await turn.orchestrator.agentic_text(turn.update, turn.context)

    assert turn.claude.run_command.call_args.kwargs["force_new"] is True
    assert turn.context.user_data["force_new_session"] is False


async def test_rejected_html_is_resent_as_plain_text(turn):
    async def reject_html(body, **kwargs):
        turn.events.append(("reply", body, kwargs.get("parse_mode")))
        if kwargs.get("parse_mode") == "HTML":
            raise RuntimeError("can't parse entities")
        return AsyncMock()

    turn.update.message.reply_text.side_effect = reject_html

    await turn.orchestrator.agentic_text(turn.update, turn.context)

    assert [r[2] for r in turn.replies] == [None, "HTML", None]
    assert turn.replies[1][1] == turn.replies[2][1]


async def test_turn_runs_callers_prompt_and_returns_unformatted_answer(turn):
    turn.update.message.text = None

    answer = await turn.orchestrator.run_agentic_turn(
        turn.update, turn.context, "[marker] spoken words", audit_command="other"
    )

    assert answer == "**Done** <ok>"
    assert turn.claude.run_command.call_args.kwargs["prompt"] == "[marker] spoken words"
    saved = turn.storage.save_claude_interaction.call_args.kwargs
    assert saved["prompt"] == "[marker] spoken words"
    turn.audit.log_command.assert_called_once_with(
        user_id=123, command="other", args=["[marker] spoken words"], success=True
    )


async def test_turn_returns_empty_answer_as_success(turn):
    turn.claude.run_command.return_value = _response("")

    assert (
        await turn.orchestrator.run_agentic_turn(turn.update, turn.context, "hi") == ""
    )


@pytest.mark.parametrize(
    "outcome",
    [
        {"side_effect": RuntimeError("boom")},
        {"side_effect": ClaudeToolValidationError("blocked")},
        {"return_value": _response("Tool Access Blocked", is_error=True)},
    ],
    ids=["run-raises", "tool-blocked", "error-response"],
)
async def test_turn_reports_failed_run_as_no_answer(turn, outcome):
    turn.claude.run_command.configure_mock(**outcome)

    answer = await turn.orchestrator.run_agentic_turn(turn.update, turn.context, "hi")

    assert answer is None
    assert len(turn.replies) == 2  # progress, then what went wrong


async def test_turn_without_claude_returns_no_answer(turn):
    turn.context.bot_data["claude_integration"] = None

    answer = await turn.orchestrator.run_agentic_turn(turn.update, turn.context, "hi")

    assert answer is None


async def test_rate_limited_turn_returns_no_answer(turn):
    limiter = AsyncMock()
    limiter.check_rate_limit.return_value = (False, "slow down")
    turn.context.bot_data["rate_limiter"] = limiter

    answer = await turn.orchestrator.run_agentic_turn(turn.update, turn.context, "hi")

    assert answer is None
    turn.claude.run_command.assert_not_called()
