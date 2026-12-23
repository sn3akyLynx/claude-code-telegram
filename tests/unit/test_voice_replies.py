"""Spoken replies to voice notes (spec ent_a1e18dfe434a4ff2b18e6c0797f2958a).

Uses the same seam as test_voice_notes: a Telegram update in, with Claude faked
at the integration boundary and Telegram and OpenRouter at the HTTP boundary.
"""

import asyncio
import json

import httpx
import pytest
from structlog.testing import capture_logs
from test_voice_notes import ANSWER, API_KEY, MP3, SPOKEN, Voice

from src.claude.sdk_integration import ClaudeResponse
from src.voice import mp3_duration

FAILED = "I couldn't send the voice reply."
BLOCKED = (
    "I couldn't send the voice reply: your Telegram privacy settings block "
    "voice messages from this bot."
)
TIMED_OUT = "Sending the voice reply timed out. It may still arrive."
DETAIL = "provider-detail-that-must-stay-private"


def answer(content: str, **kwargs: object) -> ClaudeResponse:
    return ClaudeResponse(
        content=content,
        session_id="session-new",
        cost=0.01,
        duration_ms=5,
        num_turns=1,
        **kwargs,  # type: ignore[arg-type]
    )


def speech_text(bot: Voice) -> str:
    [request] = bot.tts_requests
    return str(json.loads(request.content)["input"])


async def test_voice_note_is_answered_in_text_and_then_aloud(tmp_path):
    async with Voice(tmp_path) as bot:
        await bot.send_voice()

    assert bot.sent == ["🎤 Heard: " + SPOKEN, "Working...", ANSWER]
    methods = [c["method"] for c in bot.telegram]
    last_text = len(methods) - 1 - methods[::-1].index("sendMessage")
    assert methods.index("sendVoice") > last_text
    assert methods[last_text + 1 : methods.index("sendVoice")] == ["sendChatAction"]
    [voice] = bot.voices
    assert voice["voice"] == ("reply.mp3", MP3)
    assert voice["duration"] == "3"
    assert "71" in voice["reply_parameters"]

    [request] = bot.tts_requests
    assert str(request.url) == "https://openrouter.ai/api/v1/audio/speech"
    assert request.headers["authorization"] == f"Bearer {API_KEY}"
    assert json.loads(request.content) == {
        "model": "elevenlabs/eleven-v4-turbo",
        "input": ANSWER,
        "voice": "george",
        "response_format": "mp3",
    }


async def test_speech_model_and_voice_are_configurable(tmp_path):
    async with Voice(
        tmp_path, voice_speech_model="some/tts", voice_speech_voice="sarah"
    ) as bot:
        await bot.send_voice()

    body = json.loads(bot.tts_requests[0].content)
    assert (body["model"], body["voice"]) == ("some/tts", "sarah")


async def test_record_voice_is_shown_while_waiting(tmp_path):
    async with Voice(tmp_path) as bot:
        await bot.send_voice()

    actions = [c.get("action") for c in bot.telegram]
    assert "record_voice" in actions


async def test_typed_message_is_answered_in_text_only(tmp_path):
    async with Voice(tmp_path) as bot:
        await bot.send(text="hello")

    assert bot.sent == ["Working...", ANSWER]
    assert bot.tts_requests == []
    assert bot.voices == []


async def test_with_the_host_setting_off_nothing_is_spoken(tmp_path):
    async with Voice(tmp_path, enable_voice_replies=False) as bot:
        await bot.send_voice()

    assert bot.sent == ["🎤 Heard: " + SPOKEN, "Working...", ANSWER]
    assert bot.prompt == f"[Voice note in Norwegian]\n{SPOKEN}"
    assert bot.tts_requests == []
    assert bot.voices == []


async def test_reply_and_audio_go_to_the_topic_of_the_voice_note(tmp_path, monkeypatch):
    monkeypatch.setattr("src.bot.orchestrator.TYPING_INTERVAL_SECONDS", 0.01)

    async def slow_run(**_: object) -> ClaudeResponse:
        await asyncio.sleep(0.1)
        return answer(ANSWER)

    async with Voice(tmp_path) as bot:
        bot.claude.run_command.side_effect = slow_run
        await bot.send_voice(
            message_thread_id=5,
            is_topic_message=True,
            chat={"id": -100, "type": "supergroup", "is_forum": True},
        )

    topic_bound = [
        c
        for c in bot.telegram
        if c["method"] in ("sendMessage", "sendChatAction", "sendVoice")
    ]
    assert len([c for c in topic_bound if c.get("action") == "typing"]) > 3
    assert {c.get("message_thread_id") for c in topic_bound} == {"5"}


async def test_whole_reply_is_spoken_with_time_to_match(tmp_path):
    reply = "# Heading\n\n```py\nprint(1)\n```\n" + "En lang setning. " * 500
    async with Voice(tmp_path) as bot:
        bot.claude.run_command.return_value = answer(reply)
        await bot.send_voice()

    assert speech_text(bot) == reply
    assert bot.tts_requests[0].extensions["timeout"]["read"] >= 300
    assert bot.voices[0]["timeouts"]["write"] >= 120
    assert bot.voices[0]["timeouts"]["read"] >= 120


SECRETS = [
    "sk-or-v1-" + "0a1b2c3d4e5f6789" * 4,
    "sk-ant-api03-" + "aB3xK9mQ7pL2wR8tY5vN1cZ4" * 3,
    "ghp_" + "aB3xK9mQ7pL2wR8tY5vN1cZ4aB3xK9mQ7pL2",
    "AKIAIOSFODNN7EXAMQLE",
    "7123456789:AAHaB3xK9mQ7pL2wR8tY5vN1cZ4aB3xK9mQ",
    "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I",
    "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA7\n-----END RSA PRIVATE KEY-----",
    "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQ",
    'password = "hunter2hunter2"',
    "passord: 'Sommer2026!'",
    '"client_secret": "abc123def456"',
    "SECRET_KEY = `s3cr3t-value`",
    'API_KEY="abc123def456"',
    "--password Sommer2026!x",
    "--token=abcdefghijkl",
    "Bearer abc123def456ghi789",
    "Basic dXNlcjpwYXNz",
    "://bob:s3cretpw@",
]


@pytest.mark.parametrize("secret", SECRETS)
async def test_secrets_are_dropped_whole_from_speech_only(tmp_path, secret):
    reply = f"Her er den: {secret}\nFerdig."
    async with Voice(tmp_path) as bot:
        bot.claude.run_command.return_value = answer(reply)
        await bot.send_voice()

    assert speech_text(bot) == "Her er den: \nFerdig."
    # The chat text keeps it.
    assert any("Ferdig." in text and "Her er den" in text for text in bot.sent)


async def test_telegram_token_in_a_url_is_dropped(tmp_path):
    token = "7123456789:AAHaB3xK9mQ7pL2wR8tY5vN1cZ4aB3xK9mQ"
    async with Voice(tmp_path) as bot:
        bot.claude.run_command.return_value = answer(
            f"https://api.telegram.org/bot{token}/getMe"
        )
        await bot.send_voice()

    assert speech_text(bot) == "https://api.telegram.org/bot/getMe"


@pytest.mark.parametrize(
    "sentence",
    [
        "I rotated the API key and the token now works. The password reset is fixed.",
        "Nøkkelen ligger i innstillingene, og passordet må byttes i morgen.",
        "The key is stored in the config file, and the secret is: nobody reads it.",
        "Set password = none and token: optional in the config.",
        "Basic knowledge is enough; the API uses Bearer authentication.",
        "Basic TypeScript and Basic internationalization are covered.",
        "Use the --password argument, or --token instead.",
        "The task-specific-configuration-loader and risk-assessment-framework-v2.",
        "See http://localhost:8080 and mail arne@example.com about it.",
        "Commit 21d16bd9dd403a79119a5738ecbe2493b75d62d9 is on development.",
        "A key file starts with -----BEGIN PRIVATE KEY----- and then base64.",
        "Kan du sjekke arbeidsmiljøinspeksjonsrapporten?",
    ],
)
async def test_ordinary_sentences_are_spoken_unaltered(tmp_path, sentence):
    async with Voice(tmp_path) as bot:
        bot.claude.run_command.return_value = answer(sentence)
        await bot.send_voice()

    assert speech_text(bot) == sentence


@pytest.mark.parametrize(
    "content", ["", "  \n", 'password = "hunter2hunter2"'], ids=["none", "blank", "key"]
)
async def test_reply_with_nothing_to_say_is_not_sent_to_speech(tmp_path, content):
    async with Voice(tmp_path) as bot:
        bot.claude.run_command.return_value = answer(content)
        await bot.send_voice()

    assert bot.tts_requests == []
    assert bot.voices == []
    assert FAILED not in bot.sent


@pytest.mark.parametrize(
    "outcome",
    [
        answer("partial", is_error=True, error_type="error_max_turns"),
        RuntimeError("boom"),
    ],
    ids=["error-result", "exception"],
)
async def test_claude_failures_are_not_spoken(tmp_path, outcome):
    async with Voice(tmp_path) as bot:
        if isinstance(outcome, Exception):
            bot.claude.run_command.side_effect = outcome
        else:
            bot.claude.run_command.return_value = outcome
        await bot.send_voice()

    assert bot.tts_requests == []
    assert bot.voices == []


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500, json={"error": {"message": DETAIL}}),
        httpx.Response(200, json={"error": {"message": DETAIL}}),
        httpx.Response(500, content=MP3, headers={"content-type": "audio/mpeg"}),
        httpx.Response(200, content=b"", headers={"content-type": "audio/mpeg"}),
        httpx.Response(200, content=MP3),
        httpx.ReadTimeout(DETAIL),
        httpx.ConnectError(DETAIL),
        RuntimeError(DETAIL),
    ],
    ids=[
        "server",
        "json-200",
        "audio-500",
        "empty",
        "untyped",
        "timeout",
        "unreachable",
        "bug",
    ],
)
async def test_failed_speech_adds_one_line_after_the_text(tmp_path, response):
    async with Voice(tmp_path) as bot:
        bot.tts_response = response
        with capture_logs() as logs:
            await bot.send_voice()

    assert bot.sent[-2:] == [ANSWER, FAILED]
    assert bot.voices == []
    assert len(bot.tts_requests) == 1
    assert DETAIL not in str(logs)
    assert any(e["event"] == "Voice reply failed" for e in logs)


async def test_speech_is_abandoned_after_a_total_time(tmp_path, monkeypatch):
    monkeypatch.setattr("src.voice.openrouter.speech_timeout", lambda _: 0.05)

    async def never(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)
        return httpx.Response(200)

    async with Voice(tmp_path) as bot:
        bot.deps["synthesizer"] = type(bot.deps["synthesizer"])(
            api_key=API_KEY,
            model="m",
            voice="v",
            transport=httpx.MockTransport(never),
        )
        await asyncio.wait_for(bot.send_voice(), 2)

    assert bot.sent[-1] == FAILED


@pytest.mark.parametrize(
    "error, notice",
    [
        ("Bad Request: VOICE_MESSAGES_FORBIDDEN", BLOCKED),
        ("Bad Request: User restricted receiving of voice note messages", BLOCKED),
        ("Bad Request: something else", FAILED),
        (httpx.ConnectError(DETAIL), FAILED),
        (httpx.WriteTimeout(DETAIL), TIMED_OUT),
    ],
    ids=["privacy", "premium-privacy", "refused", "network", "timeout"],
)
async def test_failed_upload_adds_one_line_and_is_not_resent(tmp_path, error, notice):
    async with Voice(tmp_path) as bot:
        bot.voice_error = error
        with capture_logs() as logs:
            await bot.send_voice()

    assert bot.sent[-2:] == [ANSWER, notice]
    assert len(bot.voices) == 1
    assert DETAIL not in str(logs)


async def test_answer_is_spoken_when_its_text_could_not_be_delivered(tmp_path):
    async with Voice(tmp_path) as bot:
        bot.send_text_error = ANSWER
        await bot.send_voice()

    assert bot.sent[-1].startswith("Failed to deliver response")
    assert len(bot.voices) == 1


@pytest.mark.parametrize(
    "audio, seconds",
    [
        # An ID3v2 tag is skipped, then junk between tag and frames.
        (b"ID3\x04\x00\x00\x00\x00\x01\x00" + bytes(128) + b"junk" + MP3, 3),
        # MPEG-2 Layer III, 64 kbit/s at 24 kHz: 24 ms a frame.
        ((b"\xff\xf3\x84\x00" + bytes(188)) * 250, 6),
        # Bytes in the tag that look like frames do not count.
        (b"ID3\x04\x00\x00\x00\x02\x45\x64" + MP3 + MP3, 3),
        (MP3[:417], 1),
        (b"not audio at all" * 100, None),
        (b"", None),
    ],
    ids=["id3", "mpeg2", "frames-in-id3", "one-frame", "garbage", "empty"],
)
def test_mp3_duration_is_read_from_the_frames(audio, seconds):
    assert mp3_duration(audio) == seconds
