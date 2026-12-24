"""Only an update that every middleware allowed reaches later handlers.

Updates go through a real PTB Application with the real middleware, registered
handlers and global error handler. Telegram and the downstream services are
faked, and every registered handler is recorded on entry.
"""

import asyncio
import io
import logging
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from structlog.testing import capture_logs
from telegram import Chat, Message, Update, User
from telegram.constants import FileSizeLimit
from telegram.error import BadRequest, Forbidden, NetworkError, TimedOut
from telegram.ext import ExtBot, TypeHandler

from src.bot import core
from src.bot.features.file_handler import FileHandler
from src.bot.features.image_handler import ImageHandler
from src.bot.handlers import message
from src.bot.middleware.best_effort import best_effort
from src.bot.orchestrator import MessageOrchestrator
from src.config import create_test_config
from src.main import quiet_library_loggers
from src.utils.constants import MAX_FILE_SIZE_BYTES
from tests.unit.test_bot.test_update_authorization import (  # noqa: F401
    AUTHORIZED_USER_ID,
    UNAUTHORIZED_USER_ID,
    configure_bot,
    telegram_app,
)

SECRET_TEXT = "please keep-this-private"


def command(text):
    length = len(text.split()[0])
    return {
        "text": text,
        "entities": [{"type": "bot_command", "offset": 0, "length": length}],
    }


FILE = {"file_id": "file", "file_unique_id": "unique"}

# name: (update type, payload, modes that have a handler for it)
CASES = {
    "text": ("message", {"text": SECRET_TEXT}, (True, False)),
    "voice": ("message", {"voice": {**FILE, "duration": 1}}, (True,)),
    "voice_off": ("message", command("/voice off"), (True,)),
    "new": ("message", command("/new"), (True, False)),
    "document": (
        "message",
        {"document": {**FILE, "file_name": "notes.txt", "file_size": 3}},
        (True, False),
    ),
    "photo": (
        "message",
        {"photo": [{**FILE, "width": 1, "height": 1}]},
        (True, False),
    ),
    "cd_callback": ("callback_query", "cd:project", (True, False)),
    "action_callback": ("callback_query", "action:ls", (False,)),
    "edited_text": ("edited_message", {"text": SECRET_TEXT}, (True, False)),
    "edited_command": ("edited_message", command("/new"), (True, False)),
}

HANDLED = [
    pytest.param(mode, name, id=f"{'agentic' if mode else 'classic'}-{name}")
    for name, (_, _, modes) in CASES.items()
    for mode in modes
]


def make_update(app, user_id, name):
    kind, payload, _ = CASES[name]
    user = {"id": user_id, "is_bot": False, "first_name": "User"}
    message = {
        "message_id": 3,
        "date": 1,
        "chat": {"id": user_id, "type": "private"},
        "from": user,
    }
    if kind == "callback_query":
        body = {
            "id": "callback",
            "from": user,
            "chat_instance": "instance",
            "data": payload,
            "message": {**message, "text": "Choose"},
        }
    else:
        body = {**message, **payload}
        if kind == "edited_message":
            body["edit_date"] = 2
    return Update.de_json({"update_id": 1, kind: body}, app.bot)


class Harness:
    """A configured bot that records everything happening after the middleware."""

    def __init__(self, app, monkeypatch, tmp_path, agentic):
        self.app = app
        monkeypatch.setattr(
            ExtBot,
            "bot",
            property(lambda _: User(123456, "Test", True, username="test_bot")),
        )
        self.bot = configure_bot(app, tmp_path, agentic)
        app.add_error_handler(self.bot._error_handler)

        self.reached = []
        for group, handlers in app.handlers.items():
            if group >= 0:
                for handler in handlers:
                    handler.callback = self._record(handler.callback)

        sent = Message(9, datetime.now(UTC), Chat(1, "private"), text="sent")
        sent.set_bot(app.bot)
        self.sent = sent
        self.send = AsyncMock(return_value=sent)
        self.download = AsyncMock()
        monkeypatch.setattr(ExtBot, "send_message", self.send)
        monkeypatch.setattr(ExtBot, "get_file", self.download)
        for method in ("send_chat_action", "delete_message"):
            monkeypatch.setattr(ExtBot, method, AsyncMock())

        self.deps = self.bot.deps
        self.deps["security_validator"].validate_filename.return_value = (True, "")
        self.claude = MagicMock(run_command=AsyncMock())
        self.transcriber = MagicMock(transcribe=AsyncMock())
        self.storage = AsyncMock()
        self.deps.update(
            claude_integration=self.claude,
            transcriber=self.transcriber,
            storage=self.storage,
            synthesizer=None,
        )

    def _record(self, callback):
        async def recorded(update, context):
            self.reached.append(update)
            await callback(update, context)

        return recorded

    def fail_sends(self, how):
        if how == "always":
            self.send.side_effect = Forbidden("bot was blocked by the user")
        elif how == "once":
            self.send.side_effect = [TimedOut()] + [self.sent] * 20

    async def log_in(self):
        await self.deps["auth_manager"].authenticate_user(AUTHORIZED_USER_ID)

    def rate_limit(self):
        self.deps["rate_limiter"].check_rate_limit.return_value = (False, "slow")

    async def process(self, user_id, name="text"):
        await self.app.process_update(make_update(self.app, user_id, name))

    def assert_nothing_downstream(self):
        assert self.reached == []
        self.claude.run_command.assert_not_awaited()
        self.download.assert_not_awaited()
        self.transcriber.transcribe.assert_not_awaited()
        assert self.storage.mock_calls == []


@pytest.fixture
def harness(telegram_app, monkeypatch, tmp_path):  # noqa: F811
    def build(agentic=True):
        return Harness(telegram_app, monkeypatch, tmp_path, agentic)

    return build


@pytest.mark.parametrize("send", ["works", "always", "once"])
@pytest.mark.parametrize("name", CASES)
@pytest.mark.parametrize("agentic", [True, False], ids=["agentic", "classic"])
@pytest.mark.parametrize("refusal", ["unauthorised", "rate_limited"])
async def test_refused_update_stops_however_the_refusal_send_goes(
    harness, refusal, agentic, name, send
):
    h = harness(agentic)
    if refusal == "unauthorised":
        user_id = UNAUTHORIZED_USER_ID
    else:
        user_id = AUTHORIZED_USER_ID
        await h.log_in()
        h.rate_limit()
    h.fail_sends(send)

    await h.process(user_id, name)

    h.assert_nothing_downstream()
    assert h.send.await_count == 1
    h.deps["audit_logger"].log_security_violation.assert_not_awaited()


@pytest.mark.parametrize(("agentic", "name"), HANDLED)
async def test_allowed_update_reaches_its_handler(harness, agentic, name):
    h = harness(agentic)
    await h.log_in()

    await h.process(AUTHORIZED_USER_ID, name)

    assert len(h.reached) == 1


@pytest.mark.parametrize("send", ["always", "once"])
async def test_failed_welcome_message_does_not_stop_an_allowed_user(harness, send):
    h = harness()
    h.fail_sends(send)

    await h.process(AUTHORIZED_USER_ID, "voice_off")

    assert len(h.reached) == 1


def break_audit(h):
    audit = h.deps["audit_logger"]
    for method in (
        audit.log_auth_attempt,
        audit.log_rate_limit_exceeded,
        audit.log_security_violation,
        audit.log_file_access,
    ):
        method.side_effect = RuntimeError("audit store down")


@pytest.mark.parametrize("name", ["text", "document"])
@pytest.mark.parametrize("agentic", [True, False], ids=["agentic", "classic"])
async def test_audit_failure_does_not_lock_out_an_allowed_user(harness, agentic, name):
    h = harness(agentic)
    break_audit(h)

    await h.process(AUTHORIZED_USER_ID, name)

    assert len(h.reached) == 1


@pytest.mark.parametrize("refusal", ["unauthorised", "rate_limited", "dangerous"])
async def test_audit_failure_keeps_the_refusal(harness, refusal):
    h = harness(agentic=False)
    break_audit(h)
    user_id = AUTHORIZED_USER_ID
    if refusal == "unauthorised":
        user_id = UNAUTHORIZED_USER_ID
    else:
        await h.log_in()
        if refusal == "rate_limited":
            h.rate_limit()
    update = make_update(h.app, user_id, "text")
    if refusal == "dangerous":
        data = update.to_dict()
        data["message"]["text"] = "; rm -rf /"
        update = Update.de_json(data, h.app.bot)

    await h.app.process_update(update)

    h.assert_nothing_downstream()
    assert h.send.await_count == 1


def break_preparation(h):
    h.bot.deps = MagicMock(items=MagicMock(side_effect=RuntimeError("boom")))


def break_security(h):
    validator = h.deps["security_validator"]
    validator.sanitize_command_input.side_effect = RuntimeError("boom")


def break_auth_check(h):
    h.deps["auth_manager"].is_authenticated = MagicMock(side_effect=RuntimeError)


def break_auth_login(h):
    h.deps["auth_manager"].authenticate_user = AsyncMock(side_effect=RuntimeError)


def break_auth_provider(h):
    provider = h.deps["auth_manager"].providers[0]
    provider.authenticate = AsyncMock(side_effect=RuntimeError("store down"))


def break_rate_limiter(h):
    h.deps["rate_limiter"].check_rate_limit.side_effect = RuntimeError("boom")


def remove_security_validator(h):
    del h.deps["security_validator"]


def remove_auth_manager(h):
    del h.deps["auth_manager"]


def remove_rate_limiter(h):
    del h.deps["rate_limiter"]


@pytest.mark.parametrize(
    "break_check",
    [
        break_preparation,
        break_security,
        break_auth_check,
        break_auth_login,
        break_auth_provider,
        break_rate_limiter,
        remove_security_validator,
        remove_auth_manager,
        remove_rate_limiter,
    ],
)
async def test_failed_or_missing_check_stops_the_update(harness, break_check):
    h = harness(agentic=False)
    break_check(h)

    await h.process(AUTHORIZED_USER_ID)

    h.assert_nothing_downstream()


async def test_failure_is_logged_without_content_or_tokens(harness):
    h = harness()
    h.deps["rate_limiter"].check_rate_limit.side_effect = RuntimeError(
        f"{SECRET_TEXT} 123456:TEST"
    )
    await h.log_in()

    with capture_logs() as logs:
        await h.process(AUTHORIZED_USER_ID)

    failures = [entry for entry in logs if entry["log_level"] == "error"]
    assert [entry["error_type"] for entry in failures] == ["RuntimeError"]
    assert "keep-this-private" not in str(logs)
    assert "123456:TEST" not in str(logs)


async def test_cancellation_propagates(harness):
    h = harness()
    await h.log_in()
    h.deps["rate_limiter"].check_rate_limit.side_effect = asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await h.process(AUTHORIZED_USER_ID)

    h.assert_nothing_downstream()


class StoreDown(Exception):
    pass


@pytest.mark.parametrize("error", [ValueError, KeyError, OSError, StoreDown])
async def test_any_error_in_a_check_stops_the_update(harness, error):
    h = harness()
    await h.log_in()
    h.deps["rate_limiter"].check_rate_limit.side_effect = error("boom")

    await h.process(AUTHORIZED_USER_ID)

    h.assert_nothing_downstream()


async def test_update_stops_even_if_logging_the_failure_fails(harness, monkeypatch):
    h = harness()
    await h.log_in()
    h.deps["rate_limiter"].check_rate_limit.side_effect = RuntimeError("boom")
    log_error = MagicMock(side_effect=OSError("log sink closed"))
    monkeypatch.setattr(core.logger, "error", log_error, raising=False)

    await h.process(AUTHORIZED_USER_ID)

    log_error.assert_called_once()
    h.assert_nothing_downstream()


CHANNEL = {"id": -1001, "type": "channel", "title": "Channel"}


@pytest.mark.parametrize(
    "body",
    [
        {"channel_post": {"message_id": 1, "date": 1, "chat": CHANNEL, "text": "x"}},
        {
            "poll": {
                "id": "poll",
                "question": "q",
                "options": [],
                "total_voter_count": 0,
                "is_closed": False,
                "is_anonymous": True,
                "type": "regular",
                "allows_multiple_answers": False,
                "allows_revoting": False,
                "members_only": False,
            }
        },
    ],
    ids=["channel_post", "poll"],
)
async def test_update_without_a_user_reaches_no_handler(harness, body):
    h = harness()
    seen = AsyncMock()
    h.app.add_handler(TypeHandler(Update, seen), group=99)

    await h.app.process_update(Update.de_json({"update_id": 1, **body}, h.app.bot))

    seen.assert_not_awaited()
    h.assert_nothing_downstream()


@pytest.mark.parametrize("agentic", [True, False], ids=["agentic", "classic"])
async def test_rejected_upload_stops_the_update(harness, agentic):
    h = harness(agentic)
    await h.log_in()
    h.deps["security_validator"].validate_filename.return_value = (False, "bad name")

    await h.process(AUTHORIZED_USER_ID, "document")

    h.assert_nothing_downstream()
    assert "bad name" in h.send.await_args.kwargs["text"]


async def test_best_effort_lets_cancellation_through():
    async def cancelled():
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await best_effort(cancelled(), "step")


async def test_best_effort_logs_the_error_type_only():
    async def failing():
        raise RuntimeError(f"{SECRET_TEXT} 123456:TEST")

    with capture_logs() as logs:
        await best_effort(failing(), "step")

    assert logs == [
        {
            "event": "Non-essential middleware step failed",
            "log_level": "error",
            "step": "step",
            "error_type": "RuntimeError",
        }
    ]


def serve_file(h, content):
    file = MagicMock()
    file.download_as_bytearray = AsyncMock(return_value=bytearray(content))
    h.download.return_value = file


def sent_texts(h):
    """Everything the chat was told, in new messages and in edits."""
    calls = h.send.await_args_list + ExtBot.edit_message_text.await_args_list
    return " ".join(str(call) for call in calls)


async def upload_document(h, size=None):
    update = make_update(h.app, AUTHORIZED_USER_ID, "document")
    data = update.to_dict()
    del data["message"]["document"]["file_size"]
    if size is not None:
        data["message"]["document"]["file_size"] = size
    await h.app.process_update(Update.de_json(data, h.app.bot))


@pytest.mark.parametrize("agentic", [True, False], ids=["agentic", "classic"])
async def test_document_of_unknown_size_is_processed(harness, agentic):
    h = harness(agentic)
    await h.log_in()
    serve_file(h, b"hello from the file")

    await upload_document(h)

    prompt = h.claude.run_command.await_args.kwargs["prompt"]
    assert "hello from the file" in prompt


@pytest.mark.parametrize("agentic", [True, False], ids=["agentic", "classic"])
async def test_document_of_unknown_size_is_still_limited(harness, agentic):
    h = harness(agentic)
    await h.log_in()
    serve_file(h, b"x" * (MAX_FILE_SIZE_BYTES + 1))

    await upload_document(h)

    h.claude.run_command.assert_not_awaited()
    assert "too large" in sent_texts(h).lower()


@pytest.mark.parametrize("agentic", [True, False], ids=["agentic", "classic"])
async def test_unknown_size_download_failure_is_answered(harness, agentic):
    h = harness(agentic)
    await h.log_in()
    h.download.side_effect = BadRequest("File is too big")

    await upload_document(h)

    h.claude.run_command.assert_not_awaited()
    assert h.send.await_count == 1


@pytest.mark.parametrize("agentic", [True, False], ids=["agentic", "classic"])
@pytest.mark.parametrize("excess", [0, 1], ids=["at-limit", "over-limit"])
async def test_photo_is_limited_by_its_real_size(harness, agentic, excess):
    h = harness(agentic)
    await h.log_in()
    images = ImageHandler(config=MagicMock())
    h.deps["features"] = MagicMock(get_image_handler=lambda: images)
    serve_file(h, b"x" * (MAX_FILE_SIZE_BYTES + excess))

    await h.process(AUTHORIZED_USER_ID, "photo")  # no file_size in the payload

    assert h.claude.run_command.await_count == (0 if excess else 1)
    assert ("too large" in sent_texts(h).lower()) is bool(excess)


@pytest.mark.parametrize("excess", [0, 1], ids=["at-limit", "over-limit"])
async def test_voice_note_is_limited_by_its_real_size(harness, excess):
    h = harness()
    await h.log_in()
    serve_file(h, bytes(int(FileSizeLimit.FILESIZE_DOWNLOAD) + excess))

    await h.process(AUTHORIZED_USER_ID, "voice")  # no file_size in the payload

    assert h.transcriber.transcribe.await_count == (0 if excess else 1)


def use_file_handler(h, tmp_path):
    validator = h.deps["security_validator"]
    handler = FileHandler(MagicMock(approved_directory=tmp_path), validator)
    h.deps["features"] = MagicMock(get_file_handler=lambda: handler)


@pytest.mark.parametrize("enhanced", [False, True], ids=["basic", "file-handler"])
@pytest.mark.parametrize("size", [None, 3], ids=["unstated", "understated"])
@pytest.mark.parametrize("excess", [0, 1], ids=["at-limit", "over-limit"])
@pytest.mark.parametrize("agentic", [True, False], ids=["agentic", "classic"])
async def test_document_limit_uses_the_downloaded_length(
    harness, tmp_path, agentic, excess, size, enhanced
):
    h = harness(agentic)
    await h.log_in()
    if enhanced:
        use_file_handler(h, tmp_path)
    serve_file(h, b"x" * (MAX_FILE_SIZE_BYTES + excess))

    await upload_document(h, size)

    assert h.claude.run_command.await_count == (0 if excess else 1)
    assert ("too large" in sent_texts(h).lower()) is bool(excess)
    assert h.download.await_count == 1


TOKEN = "123456789:AAH-abcdefghijklmnopqrstuvwxyz_01234"
FILE_URL = f"https://api.telegram.org/file/bot{TOKEN}/documents/file_1.txt"


@pytest.mark.parametrize(
    "kind", ["document", "stated_document", "file_handler_document", "photo"]
)
@pytest.mark.parametrize("stage", ["get_file", "download"])
@pytest.mark.parametrize("agentic", [True, False], ids=["agentic", "classic"])
async def test_download_error_text_reaches_neither_chat_nor_log(
    harness, tmp_path, agentic, stage, kind
):
    h = harness(agentic)
    await h.log_in()
    error = NetworkError(f"502 Bad Gateway for {FILE_URL}")
    if stage == "get_file":
        h.download.side_effect = error
    else:
        file = MagicMock()
        file.download_as_bytearray = AsyncMock(side_effect=error)
        file.download_to_drive = AsyncMock(side_effect=error)
        h.download.return_value = file
    if kind == "photo":
        images = ImageHandler(config=MagicMock())
        h.deps["features"] = MagicMock(get_image_handler=lambda: images)
    elif kind == "file_handler_document":
        use_file_handler(h, tmp_path)

    with capture_logs() as logs:
        if kind == "photo":
            await h.process(AUTHORIZED_USER_ID, "photo")
        else:
            await upload_document(h, None if kind == "document" else 3)

    h.claude.run_command.assert_not_awaited()
    told = sent_texts(h)
    assert "could not" in told.lower()
    assert TOKEN not in told and "api.telegram.org" not in told
    assert TOKEN not in str(logs) and "api.telegram.org" not in str(logs)
    assert "NetworkError" in str(logs)
    audit = h.deps["audit_logger"]
    assert TOKEN not in str(audit.mock_calls)


@pytest.mark.parametrize(
    "shown",
    [
        FILE_URL,
        FILE_URL.replace(":AAH", "%3AAAH"),
        "https://api.telegram.org/bot12345:short-token/getMe",
        f"token {TOKEN} alone",
    ],
    ids=["url", "encoded", "short", "bare"],
)
def test_logging_output_never_holds_a_bot_token(monkeypatch, shown):
    """python-telegram-bot logs an unparsable response body in full."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    monkeypatch.setattr(logging.getLogger(), "handlers", [handler])
    quiet_library_loggers()

    try:
        raise ValueError(f"raised for {shown}")
    except ValueError:
        logging.getLogger("telegram.request.BaseRequest").exception(
            'Can not load invalid JSON data: "%s"', f"<p>gateway: {shown}</p>"
        )

    out = stream.getvalue()
    assert "Can not load invalid JSON data" in out and "gateway" in out
    assert "ValueError: raised for" in out
    for secret in (TOKEN.split(":")[1], "AAH-abc", "short-token"):
        assert secret not in out


@pytest.mark.parametrize("agentic", [True, False], ids=["agentic", "classic"])
async def test_file_handler_receives_the_download_unaltered(harness, tmp_path, agentic):
    h = harness(agentic)
    await h.log_in()
    use_file_handler(h, tmp_path)
    content = "first line\nsecond line\nEND"
    serve_file(h, content.encode())

    await upload_document(h)

    prompt = h.claude.run_command.await_args.kwargs["prompt"]
    assert prompt.endswith(f"notes.txt\n\n{content}")


@pytest.mark.parametrize("agentic", [True, False], ids=["agentic", "classic"])
async def test_handler_does_not_download_a_document_stated_too_large(tmp_path, agentic):
    """The handler keeps the limit even without the middleware before it."""
    settings = create_test_config(approved_directory=str(tmp_path))
    update = MagicMock()
    update.message.reply_text = AsyncMock()
    update.message.chat.send_action = AsyncMock()
    document = update.message.document
    document.file_name = "notes.txt"
    document.file_size = MAX_FILE_SIZE_BYTES + 1
    document.get_file = AsyncMock()
    context = MagicMock(bot_data={"settings": settings}, user_data={})
    handler = (
        MessageOrchestrator(settings, {}).agentic_document
        if agentic
        else message.handle_document
    )

    await handler(update, context)

    document.get_file.assert_not_awaited()
    assert "too large" in str(update.message.reply_text.await_args).lower()
