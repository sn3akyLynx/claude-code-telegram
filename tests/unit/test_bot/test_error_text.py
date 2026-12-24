"""Error text shown in chat or kept in the audit trail holds no bot token.

A gateway error page can repeat the requested URL, so any Telegram error may
quote the token. The rest of the message stays, as it says what went wrong.
"""

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from telegram.error import NetworkError

from src.bot.core import ClaudeCodeBot
from src.bot.handlers import callback, command
from src.bot.handlers.message import _format_error_message
from src.bot.orchestrator import MessageOrchestrator
from src.claude.exceptions import (
    ClaudeError,
    ClaudeMCPError,
    ClaudeParsingError,
    ClaudeProcessError,
    ClaudeSessionError,
    ClaudeTimeoutError,
    ClaudeToolValidationError,
)
from src.config import create_test_config
from tests.unit.test_bot.test_middleware_fail_closed import (  # noqa: F401
    AUTHORIZED_USER_ID,
    Harness,
    harness,
    telegram_app,
)

TOKEN = "123456789:AAH-abcdefghijklmnopqrstuvwxyz_01234"
SECRET = TOKEN.split(":")[1]
TEXT = f"502 Bad Gateway for https://api.telegram.org/bot{TOKEN}/sendMessage"


def assert_redacted(shown: str) -> None:
    assert "502 Bad Gateway" in shown, shown
    assert SECRET not in shown


@pytest.mark.parametrize(
    "error_class",
    [
        ClaudeTimeoutError,
        ClaudeMCPError,
        ClaudeParsingError,
        ClaudeSessionError,
        ClaudeProcessError,
        ClaudeError,
        NetworkError,
        str,
    ],
)
def test_formatted_error_holds_no_token(error_class):
    assert_redacted(_format_error_message(error_class(TEXT)))


def test_formatted_error_is_redacted_before_it_is_cut():
    """A cut through the token must not leave part of it behind."""
    error = NetworkError("x" * 470 + f" /bot{TOKEN}/y")
    assert SECRET[:8] not in _format_error_message(error)


async def test_global_error_handler_audits_no_token(tmp_path):
    settings = create_test_config(approved_directory=str(tmp_path))
    bot = ClaudeCodeBot(settings, {})
    update = MagicMock()
    update.effective_message.reply_text = AsyncMock()
    audit = AsyncMock()
    context = MagicMock(error=NetworkError(TEXT), bot_data={"audit_logger": audit})

    await bot._error_handler(update, context)

    details = audit.log_security_violation.await_args.kwargs["details"]
    assert "NetworkError" in details
    assert_redacted(details)
    assert "502" not in update.effective_message.reply_text.await_args.args[0]


async def test_bot_info_error_holds_no_token(tmp_path):
    bot = ClaudeCodeBot(create_test_config(approved_directory=str(tmp_path)), {})
    bot.app = MagicMock()
    bot.app.bot.get_me = AsyncMock(side_effect=NetworkError(TEXT))

    assert_redacted((await bot.get_bot_info())["error"])


def _failing(*_args, **_kwargs):
    raise NetworkError(TEXT)


def _first_send_fails():
    return AsyncMock(side_effect=[NetworkError(TEXT), MagicMock(), MagicMock()])


class Chat:
    """A classic handler's update and context, recording what the chat is told."""

    def __init__(self, tmp_path: Path, **bot_data):
        (tmp_path / "project" / ".git").mkdir(parents=True)
        self.settings = create_test_config(approved_directory=str(tmp_path))
        self.status = MagicMock(edit_text=AsyncMock(), delete=AsyncMock())

        self.update = MagicMock()
        self.update.effective_user.id = AUTHORIZED_USER_ID
        self.update.effective_user.first_name = "User"
        self.update.effective_chat.type = "private"
        self.update.message.reply_text = AsyncMock(return_value=self.status)

        self.query = MagicMock()
        self.query.from_user.id = AUTHORIZED_USER_ID
        self.query.edit_message_text = AsyncMock()
        self.query.message.reply_text = AsyncMock()

        self.context = MagicMock(args=["project"])
        self.context.bot_data = {"settings": self.settings, **bot_data}
        self.context.user_data = {
            "current_directory": self.settings.approved_directory / "project",
            "claude_session_id": "session-id",
        }

    def told(self) -> str:
        calls = [
            *self.update.message.reply_text.await_args_list,
            *self.status.edit_text.await_args_list,
            *self.query.edit_message_text.await_args_list,
            *self.query.message.reply_text.await_args_list,
        ]
        return " ".join(str(call) for call in calls)


def _claude():
    error = NetworkError(TEXT)
    return MagicMock(
        run_command=AsyncMock(side_effect=error),
        continue_session=AsyncMock(side_effect=error),
        _find_resumable_session=AsyncMock(side_effect=error),
    )


def _features():
    error = NetworkError(TEXT)
    features = MagicMock()
    git = features.get_git_integration.return_value
    git.get_status = AsyncMock(side_effect=error)
    quick = features.get_quick_actions.return_value
    quick.get_suggestions = AsyncMock(side_effect=error)
    quick.actions = {"test": MagicMock(icon="i", prompt="p")}
    quick.actions["test"].name = "Test"
    exporter = features.get_session_export.return_value
    exporter.export_session = AsyncMock(side_effect=error)
    return features


CLASSIC = {
    "cd_callback": lambda c: callback.handle_cd_callback(c.query, "/", c.context),
    "show_projects_callback": lambda c: callback._handle_show_projects_action(
        c.query, c.context
    ),
    "continue_callback": lambda c: callback._handle_continue_action(c.query, c.context),
    "ls_callback": lambda c: callback._handle_ls_action(c.query, c.context),
    "quick_action_callback": lambda c: callback.handle_quick_action_callback(
        c.query, "test", c.context
    ),
    "git_callback": lambda c: callback.handle_git_callback(
        c.query, "status", c.context
    ),
    "export_callback": lambda c: callback.handle_export_callback(
        c.query, "html", c.context
    ),
    "continue": lambda c: command.continue_session(c.update, c.context),
    "ls": lambda c: command.list_files(c.update, c.context),
    "cd": lambda c: command.change_directory(c.update, c.context),
    "projects": lambda c: command.show_projects(c.update, c.context),
    "actions": lambda c: command.quick_actions(c.update, c.context),
    "git": lambda c: command.git_command(c.update, c.context),
}


@pytest.mark.parametrize("name", CLASSIC)
async def test_classic_error_reply_holds_no_token(tmp_path, name):
    chat = Chat(tmp_path, claude_integration=_claude(), features=_features())
    chat.settings.enable_quick_actions = True
    features = chat.context.bot_data["features"]
    chat.context.bot_data["quick_actions"] = features.get_quick_actions()
    # Handlers without a failing dependency fail on their first send instead.
    if name in ("show_projects_callback", "ls_callback"):
        chat.query.edit_message_text = _first_send_fails()
    if name in ("ls", "projects"):
        chat.update.message.reply_text = _first_send_fails()
    if name == "cd":
        validator = MagicMock(validate_path=MagicMock(side_effect=_failing))
        chat.context.bot_data["security_validator"] = validator

    await CLASSIC[name](chat)

    assert_redacted(chat.told())


@pytest.mark.parametrize("name", ["start", "sync_threads"])
async def test_topic_sync_error_reply_holds_no_token(tmp_path, name):
    manager = MagicMock(sync_topics=AsyncMock(side_effect=NetworkError(TEXT)))
    chat = Chat(tmp_path, project_threads_manager=manager)
    chat.settings.enable_project_threads = True
    chat.settings.project_threads_mode = "private"
    chat.settings.projects_config_path = tmp_path / "projects.yaml"
    handler = command.start_command if name == "start" else command.sync_threads

    with patch.object(command, "load_project_registry", create=True):
        with patch("src.projects.load_project_registry"):
            await handler(chat.update, chat.context)

    assert_redacted(chat.told())


async def test_workspace_error_reply_holds_no_token(tmp_path):
    chat = Chat(tmp_path)
    chat.update.message.text = "/repo"
    orchestrator = MessageOrchestrator(chat.settings, {})

    with patch.object(Path, "iterdir", side_effect=OSError(TEXT)):
        await orchestrator.agentic_repo(chat.update, chat.context)

    assert_redacted(chat.told())


def _answer(h: Harness) -> None:
    h.claude.run_command.return_value = MagicMock(
        content="ANSWER", session_id="s", tools_used=[], cost=0.0, duration_ms=1
    )


@pytest.mark.parametrize("agentic", [True, False], ids=["agentic", "classic"])
async def test_delivery_failure_reply_holds_no_token(harness, agentic):  # noqa: F811
    h = harness(agentic)
    await h.log_in()
    _answer(h)

    def send(*args, **kwargs):
        if kwargs["text"] == "ANSWER":
            raise NetworkError(TEXT)
        return h.sent

    h.send.side_effect = send

    await h.process(AUTHORIZED_USER_ID)

    told = " ".join(call.kwargs["text"] for call in h.send.await_args_list)
    assert "Telegram error: " in told
    assert_redacted(told)


@pytest.mark.parametrize("agentic", [True, False], ids=["agentic", "classic"])
async def test_tool_validation_reply_holds_no_token(harness, agentic):  # noqa: F811
    h = harness(agentic)
    await h.log_in()
    h.claude.run_command.side_effect = ClaudeToolValidationError(TEXT)

    await h.process(AUTHORIZED_USER_ID)

    told = " ".join(call.kwargs["text"] for call in h.send.await_args_list)
    assert_redacted(told)
