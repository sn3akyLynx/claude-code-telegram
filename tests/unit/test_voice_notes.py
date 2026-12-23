"""Voice notes answered in text (spec ent_a1e18dfe434a4ff2b18e6c0797f2958a).

A Telegram update goes through the real middleware and registered agentic
handlers. Claude is faked at the integration boundary; Telegram and OpenRouter
are faked at the HTTP boundary.
"""

import base64
import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qs

import httpx
import pytest
from structlog.testing import capture_logs
from telegram import Update
from telegram.ext import Application
from telegram.request import HTTPXRequest

from src.bot.core import ClaudeCodeBot
from src.claude.sdk_integration import ClaudeResponse
from src.config import create_test_config, load_config
from src.exceptions import ConfigurationError
from src.main import create_application, quiet_library_loggers
from src.security.auth import AuthenticationManager, WhitelistAuthProvider
from src.security.rate_limiter import RateLimiter
from src.voice import create_transcriber, voice_marker

USER_ID = 123456789
BOT_TOKEN = "123456:TEST-BOT-TOKEN"
API_KEY = "sk-or-v1-test-key"
AUDIO = b"OggS fake opus audio"
SPOKEN = "Kan du sjekke testene?"


class Voice:
    """A running bot, plus everything it sends to Telegram and OpenRouter."""

    def __init__(self, tmp_path: Path, **settings: Any) -> None:
        settings.setdefault("openrouter_api_key", API_KEY)
        self.settings = create_test_config(
            approved_directory=str(tmp_path),
            agentic_mode=True,
            allowed_users=[USER_ID],
            **settings,
        )
        self.telegram: List[Dict[str, Any]] = []
        self.stt_requests: List[httpx.Request] = []
        self.stt_response: Any = httpx.Response(
            200, json={"text": SPOKEN, "language": "nor"}
        )
        self.get_file_error: Optional[str] = None
        self.errors: List[BaseException] = []

        self.claude = AsyncMock()
        self.claude.run_command.return_value = ClaudeResponse(
            content="Testene er grønne.",
            session_id="session-new",
            cost=0.01,
            duration_ms=5,
            num_turns=1,
        )
        self.storage = AsyncMock()
        self.audit = AsyncMock()
        self.deps: Dict[str, Any] = {
            "auth_manager": AuthenticationManager([WhitelistAuthProvider([USER_ID])]),
            "security_validator": MagicMock(),
            "rate_limiter": RateLimiter(self.settings),
            "audit_logger": self.audit,
            "claude_integration": self.claude,
            "storage": self.storage,
            "transcriber": create_transcriber(
                self.settings, transport=httpx.MockTransport(self._openrouter)
            ),
        }
        self.next_update_id = 0

    async def __aenter__(self) -> "Voice":
        def request() -> HTTPXRequest:
            return HTTPXRequest(
                httpx_kwargs={"transport": httpx.MockTransport(self._bot_api)}
            )

        self.app = (
            Application.builder()
            .token(BOT_TOKEN)
            .request(request())
            .get_updates_request(request())
            .build()
        )
        bot = ClaudeCodeBot(self.settings, self.deps)
        bot.app = self.app
        bot._register_handlers()
        bot._add_middleware()

        async def on_error(update: object, context: Any) -> None:
            self.errors.append(context.error)

        self.app.add_error_handler(on_error)
        await self.app.initialize()
        # The first message of a user is greeted by the auth middleware.
        await self.deps["auth_manager"].authenticate_user(USER_ID)
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.app.shutdown()
        assert self.errors == []

    def _openrouter(self, request: httpx.Request) -> httpx.Response:
        self.stt_requests.append(request)
        if isinstance(self.stt_response, Exception):
            raise self.stt_response
        return self.stt_response

    def _bot_api(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.startswith("/file/"):
            self.telegram.append({"method": "download", "url": str(request.url)})
            return httpx.Response(200, content=AUDIO)

        method = path.rsplit("/", 1)[-1]
        data = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        self.telegram.append({"method": method, **data})
        result: Any = True
        if method == "getMe":
            result = {
                "id": 123456,
                "is_bot": True,
                "first_name": "Test",
                "username": "test_bot",
            }
        elif method == "getFile":
            if self.get_file_error:
                return httpx.Response(
                    400,
                    json={
                        "ok": False,
                        "error_code": 400,
                        "description": self.get_file_error,
                    },
                )
            result = {
                "file_id": "voice-file",
                "file_unique_id": "voice-unique",
                "file_path": "voice/file_1.oga",
            }
        elif method in ("sendMessage", "editMessageText"):
            result = {
                "message_id": 1000 + len(self.telegram),
                "date": 0,
                "chat": {"id": USER_ID, "type": "private"},
                "text": data.get("text", ""),
            }
        return httpx.Response(200, json={"ok": True, "result": result})

    async def send(self, key: str = "message", **message: Any) -> None:
        """Deliver one update carrying a message from the user."""
        self.next_update_id += 1
        payload = {
            "message_id": 70 + self.next_update_id,
            "date": 0,
            "chat": {"id": USER_ID, "type": "private"},
            "from": {"id": USER_ID, "is_bot": False, "first_name": "Arne"},
            **message,
        }
        if key == "edited_message":
            payload["edit_date"] = 1
        update = Update.de_json(
            {"update_id": self.next_update_id, key: payload}, self.app.bot
        )
        await self.app.process_update(update)

    async def send_voice(self, **message: Any) -> None:
        voice = {
            "file_id": "voice-file",
            "file_unique_id": "voice-unique",
            "duration": 4,
            "mime_type": "audio/ogg",
            "file_size": message.pop("file_size", len(AUDIO)),
        }
        await self.send(voice=voice, **message)

    @property
    def sent(self) -> List[str]:
        """Texts of the messages the bot sent, in order."""
        return [c["text"] for c in self.telegram if c["method"] == "sendMessage"]

    @property
    def prompt(self) -> str:
        return str(self.claude.run_command.call_args.kwargs["prompt"])


async def test_voice_note_shows_transcript_then_claude_answers_in_text(tmp_path):
    async with Voice(tmp_path) as bot:
        await bot.send_voice()

    assert bot.sent == ["🎤 Heard: " + SPOKEN, "Working...", "Testene er grønne."]
    assert bot.prompt == "[Voice note in Norwegian]\n" + SPOKEN
    assert bot.storage.save_claude_interaction.call_args.kwargs["prompt"] == bot.prompt
    bot.audit.log_command.assert_called_once_with(
        user_id=USER_ID, command="voice_message", args=[bot.prompt], success=True
    )

    [request] = bot.stt_requests
    assert request.method == "POST"
    assert str(request.url) == "https://openrouter.ai/api/v1/audio/transcriptions"
    assert request.headers["authorization"] == f"Bearer {API_KEY}"
    assert request.headers["content-type"] == "application/json"
    assert json.loads(request.content) == {
        "model": "elevenlabs/scribe-v2",
        "input_audio": {
            "data": base64.b64encode(AUDIO).decode(),
            "format": "ogg",
        },
        "response_format": "verbose_json",
    }


async def test_forwarded_voice_note_is_answered(tmp_path):
    async with Voice(tmp_path) as bot:
        await bot.send_voice(
            forward_origin={"type": "hidden_user", "date": 0, "sender_user_name": "x"}
        )

    assert bot.sent[-1] == "Testene er grønne."


async def test_voice_note_after_new_starts_a_new_session(tmp_path):
    async with Voice(tmp_path) as bot:
        await bot.send(
            text="/new", entities=[{"type": "bot_command", "offset": 0, "length": 4}]
        )
        await bot.send_voice()

    assert bot.claude.run_command.call_args.kwargs["force_new"] is True


async def test_voice_note_in_a_project_topic_runs_in_that_project(tmp_path):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    registry = tmp_path / "projects.yaml"
    registry.write_text("projects: []\n")
    manager = AsyncMock()
    manager.resolve_project.return_value = MagicMock(
        absolute_path=project_dir, slug="project"
    )
    manager.resolve_project.return_value.name = "Project"

    async with Voice(
        tmp_path, enable_project_threads=True, projects_config_path=str(registry)
    ) as bot:
        bot.deps["project_threads_manager"] = manager
        await bot.send_voice(message_thread_id=5, is_topic_message=True)

    assert bot.claude.run_command.call_args.kwargs["working_directory"] == project_dir
    topic_bound = [
        c for c in bot.telegram if c["method"] in ("sendMessage", "sendChatAction")
    ]
    assert topic_bound
    assert {c.get("message_thread_id") for c in topic_bound[:2]} == {"5"}


async def test_activity_is_shown_before_the_audio_is_fetched(tmp_path):
    async with Voice(tmp_path) as bot:
        await bot.send_voice()

    methods = [c["method"] for c in bot.telegram if c["method"] != "getMe"]
    assert methods[:3] == ["sendChatAction", "getFile", "download"]


@pytest.mark.parametrize(
    "detected, marker",
    [
        ("nor", "[Voice note in Norwegian]"),
        ("no", "[Voice note in Norwegian]"),
        ("Norwegian", "[Voice note in Norwegian]"),
        ("nn", "[Voice note in Norwegian]"),
        ("nno", "[Voice note in Norwegian]"),
        ("nb", "[Voice note in Norwegian]"),
        ("nob", "[Voice note in Norwegian]"),
        ("eng", "[Voice note in English]"),
        ("en", "[Voice note in English]"),
        ("English", "[Voice note in English]"),
        ("dan", "[Voice note]"),
        ("Danish", "[Voice note]"),
        ("xx", "[Voice note]"),
        ("", "[Voice note]"),
        (None, "[Voice note]"),
    ],
)
async def test_marker_names_only_expected_languages(tmp_path, detected, marker):
    async with Voice(tmp_path) as bot:
        body = {"text": SPOKEN}
        if detected is not None:
            body["language"] = detected
        bot.stt_response = httpx.Response(200, json=body)
        await bot.send_voice()

    assert bot.prompt == f"{marker}\n{SPOKEN}"


async def test_expected_languages_are_configurable(tmp_path):
    async with Voice(tmp_path, voice_expected_languages="da, eng") as bot:
        bot.stt_response = httpx.Response(200, json={"text": "Hej", "language": "dan"})
        await bot.send_voice()

    assert bot.prompt == "[Voice note in Danish]\nHej"


async def test_transcription_model_is_configurable(tmp_path):
    async with Voice(tmp_path, voice_transcription_model="openai/whisper-1") as bot:
        await bot.send_voice()

    assert json.loads(bot.stt_requests[0].content)["model"] == "openai/whisper-1"


async def test_caption_of_a_voice_note_reaches_claude(tmp_path):
    async with Voice(tmp_path) as bot:
        await bot.send_voice(caption="om grenen")

    assert bot.prompt.endswith(f"{SPOKEN}\n\nCaption: om grenen")


async def test_long_transcript_is_shown_in_full(tmp_path):
    spoken = "ord " * 2500
    async with Voice(tmp_path) as bot:
        bot.stt_response = httpx.Response(200, json={"text": spoken})
        await bot.send_voice()

    shown = bot.sent[: bot.sent.index("Working...")]
    assert "".join(shown) == "🎤 Heard: " + spoken.strip()
    assert all(len(part) <= 4096 for part in shown)


FAILED = "I couldn't transcribe that voice message. Please try again or type it."
PROVIDER_DETAIL = "provider-detail-that-must-stay-private"


@pytest.mark.parametrize(
    "outcome",
    [
        httpx.Response(500, json={"error": {"message": PROVIDER_DETAIL}}),
        httpx.Response(401, json={"error": {"message": PROVIDER_DETAIL}}),
        httpx.Response(200, json={"error": {"message": PROVIDER_DETAIL}}),
        httpx.Response(200, json={"text": "   ", "language": "en"}),
        httpx.Response(200, json={"language": "en"}),
        httpx.Response(200, json=[PROVIDER_DETAIL]),
        httpx.Response(200, text=PROVIDER_DETAIL),
        httpx.ReadTimeout(PROVIDER_DETAIL),
        httpx.ConnectError(PROVIDER_DETAIL),
        RuntimeError(PROVIDER_DETAIL),
    ],
    ids=[
        "server-error",
        "bad-key",
        "error-in-200",
        "blank-text",
        "no-text",
        "not-an-object",
        "not-json",
        "timeout",
        "unreachable",
        "unexpected",
    ],
)
async def test_failed_transcription_stops_the_turn(tmp_path, outcome):
    async with Voice(tmp_path) as bot:
        bot.stt_response = outcome
        with capture_logs() as logs:
            await bot.send_voice()

    assert bot.sent == [FAILED]
    reply = [c for c in bot.telegram if c["method"] == "sendMessage"][0]
    assert "71" in reply["reply_parameters"]  # replies to the voice note
    bot.claude.run_command.assert_not_called()
    assert len(bot.stt_requests) == 1  # no retry
    assert PROVIDER_DETAIL not in str(logs)
    assert any(e["event"] == "Voice transcription failed" for e in logs)


@pytest.mark.parametrize(
    "description", ["Bad Request: file is too big", "Bad Request: wrong file_id"]
)
async def test_file_telegram_will_not_serve_stops_the_turn(tmp_path, description):
    async with Voice(tmp_path) as bot:
        bot.get_file_error = description
        await bot.send_voice()

    assert bot.sent == [FAILED]
    assert bot.stt_requests == []
    bot.claude.run_command.assert_not_called()


async def test_note_declared_over_20_mb_is_not_downloaded(tmp_path):
    async with Voice(tmp_path) as bot:
        await bot.send_voice(file_size=20 * 1024 * 1024 + 1)

    assert bot.sent == [FAILED]
    assert not [c for c in bot.telegram if c["method"] in ("getFile", "download")]
    assert bot.stt_requests == []


@pytest.mark.parametrize("key", [None, "", "  "])
async def test_without_a_key_voice_says_it_is_not_set_up(tmp_path, key):
    async with Voice(tmp_path, openrouter_api_key=key) as bot:
        await bot.send_voice()
        assert bot.sent == [
            "Voice messages are not set up on this bot. Please type your message "
            "instead."
        ]
        assert not [c for c in bot.telegram if c["method"] == "getFile"]
        bot.claude.run_command.assert_not_called()

        await bot.send(text="hello")

    assert bot.prompt == "hello"
    assert bot.sent[-1] == "Testene er grønne."


@pytest.mark.parametrize("kind", ["typed", "voice"])
async def test_voice_note_costs_the_same_rate_limit_as_a_typed_message(tmp_path, kind):
    """One charge in the middleware and one for the turn, two tokens each."""
    async with Voice(tmp_path, rate_limit_burst=4, rate_limit_window=3600) as bot:
        if kind == "typed":
            await bot.send(text="hello")
        else:
            await bot.send_voice()

    assert bot.sent[-1] == "Testene er grønne."


async def test_rate_limited_voice_note_is_not_transcribed(tmp_path):
    """Room for the middleware's charge only, none for the turn's."""
    async with Voice(tmp_path, rate_limit_burst=2, rate_limit_window=3600) as bot:
        await bot.send_voice()

    [refusal] = bot.sent
    assert "Rate limit exceeded" in refusal
    assert bot.stt_requests == []
    bot.claude.run_command.assert_not_called()


@pytest.mark.parametrize(
    "message",
    [
        {"audio": {"file_id": "a", "file_unique_id": "a", "duration": 1}},
        {
            "video_note": {
                "file_id": "v",
                "file_unique_id": "v",
                "length": 1,
                "duration": 1,
            }
        },
    ],
    ids=["audio-file", "video-note"],
)
async def test_other_recordings_are_ignored(tmp_path, message):
    async with Voice(tmp_path) as bot:
        await bot.send(**message)

    assert bot.sent == []
    assert bot.stt_requests == []
    bot.claude.run_command.assert_not_called()


async def test_edited_voice_note_is_ignored(tmp_path):
    async with Voice(tmp_path) as bot:
        await bot.send_voice(key="edited_message", caption="edited")

    assert bot.sent == []
    assert bot.stt_requests == []
    bot.claude.run_command.assert_not_called()


@pytest.fixture
def library_log_levels():
    """Restore the levels that quiet_library_loggers changes."""
    names = ("httpx", "httpcore", "telegram", "aiosqlite")
    before = {name: logging.getLogger(name).level for name in names}
    yield
    for name, level in before.items():
        logging.getLogger(name).setLevel(level)


@pytest.mark.parametrize("fails", [False, True], ids=["success", "failure"])
async def test_logs_carry_no_token_key_transcript_or_provider_body(
    tmp_path, caplog, library_log_levels, fails
):
    """Even with --debug, where the root logger lets everything through."""
    caplog.set_level(logging.DEBUG)
    quiet_library_loggers()

    async with Voice(tmp_path) as bot:
        if fails:
            bot.stt_response = httpx.Response(500, text=PROVIDER_DETAIL)
        with capture_logs() as logs:
            await bot.send_voice()

    assert [c for c in bot.telegram if c["method"] == "download"]
    written = caplog.text + str(logs)
    for secret in (BOT_TOKEN, API_KEY, SPOKEN, PROVIDER_DETAIL):
        assert secret not in written


def test_invalid_expected_languages_fail_at_startup(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", BOT_TOKEN)
    monkeypatch.setenv("TELEGRAM_BOT_USERNAME", "test_bot")
    monkeypatch.setenv("APPROVED_DIRECTORY", str(tmp_path))
    monkeypatch.setenv("ALLOWED_USERS", str(USER_ID))
    monkeypatch.setenv("OPENROUTER_API_KEY", API_KEY)
    monkeypatch.setenv("VOICE_EXPECTED_LANGUAGES", "Norwegian,Klingon")

    with pytest.raises(ConfigurationError) as failure:
        load_config()

    assert "VOICE_EXPECTED_LANGUAGES: unknown language 'Klingon'" in str(failure.value)
    assert API_KEY not in str(failure.value)
    assert BOT_TOKEN not in str(failure.value)


@pytest.mark.parametrize(
    "value, names",
    [
        ("nb,en", ["Norwegian", "English"]),
        ("Danish", ["Danish"]),
        ("", ["Norwegian", "English"]),
    ],
)
def test_expected_languages_from_the_environment(tmp_path, monkeypatch, value, names):
    monkeypatch.setenv("VOICE_EXPECTED_LANGUAGES", value)

    settings = create_test_config(approved_directory=str(tmp_path))

    assert settings.voice_expected_languages == names


@pytest.mark.parametrize(
    "read_aloud, marker",
    [
        (True, "[Voice note in Norwegian, reply read aloud]"),
        (False, "[Voice note in Norwegian]"),
    ],
)
def test_marker_can_say_the_reply_is_read_aloud(read_aloud, marker):
    assert voice_marker("nor", ["Norwegian"], read_aloud=read_aloud) == marker


async def test_application_gives_the_bot_a_transcriber(tmp_path):
    settings = create_test_config(
        approved_directory=str(tmp_path),
        allowed_users=[USER_ID],
        openrouter_api_key=API_KEY,
        database_url=f"sqlite:///{tmp_path}/bot.db",
    )

    app = await create_application(settings)
    try:
        assert app["bot"].deps["transcriber"] is not None
    finally:
        await app["storage"].close()
