"""Upstream's transcription providers as alternatives to OpenRouter.

Specs ent_466828b0516e4a83a2dc43764d439163 and
ent_150e97644f844f15a2ff0981feab7ff8. Same seam as test_voice_notes. The
optional SDKs are faked at import, so they need not be installed, and
ffmpeg and whisper.cpp are small stand-in programs.

Ported from upstream's tests/unit/test_bot/test_voice_handler.py. Its
download size tests are covered by test_voice_notes.
"""

import asyncio
import logging
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List, Optional
from unittest.mock import AsyncMock, MagicMock

import pytest
from structlog.testing import capture_logs
from test_voice_notes import ANSWER, AUDIO, SPOKEN, Voice

from src.config import create_test_config
from src.exceptions import ConfigurationError
from src.voice import TranscriptionError, create_synthesizer, create_transcriber

NOT_SET_UP = (
    "Voice messages are not set up on this bot. Please type your message instead."
)
FAILED = "I couldn't transcribe that voice message. Please try again or type it."
KEY = "sk-provider-test-key"
DETAIL = "provider-detail-that-must-stay-private"


class FakeSDK:
    """Stands in for the ``mistralai`` or ``openai`` package."""

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, provider: str, **response: Any
    ) -> None:
        response.setdefault("text", f"  {SPOKEN}  ")
        self.call = AsyncMock(return_value=SimpleNamespace(**response))
        client = MagicMock()
        if provider == "mistral":
            client.audio.transcriptions.complete_async = self.call
            self.constructor = MagicMock(return_value=client)
            module = SimpleNamespace(Mistral=self.constructor)
            monkeypatch.setitem(sys.modules, "mistralai", module)
        else:
            client.audio.transcriptions.create = self.call
            self.constructor = MagicMock(return_value=client)
            module = SimpleNamespace(AsyncOpenAI=self.constructor)
            monkeypatch.setitem(sys.modules, "openai", module)


def bot_for(tmp_path: Path, provider: str, **settings: Any) -> Voice:
    """A bot that transcribes with ``provider`` and has no OpenRouter key."""
    settings.setdefault("openrouter_api_key", None)
    settings.setdefault(f"{provider}_api_key", KEY)
    return Voice(tmp_path, voice_provider=provider, **settings)


@pytest.mark.parametrize("provider", ["mistral", "openai"])
async def test_chosen_provider_feeds_the_voice_flow(tmp_path, monkeypatch, provider):
    sdk = FakeSDK(monkeypatch, provider)

    async with bot_for(tmp_path, provider) as bot:
        await bot.send_voice()
        await bot.send_voice()

    assert bot.sent[0] == "🎤 Heard: " + SPOKEN
    assert bot.sent[2] == ANSWER
    # No OpenRouter key: text only, and no notice about missing audio.
    assert bot.prompt == f"[Voice note]\n{SPOKEN}"
    assert len(bot.sent) == 6
    assert bot.voices == [] and bot.stt_requests == [] and bot.tts_requests == []
    sdk.constructor.assert_called_once()  # one client, reused
    assert sdk.constructor.call_args.kwargs["api_key"] == KEY
    assert sdk.call.await_count == 2


async def test_mistral_request(tmp_path, monkeypatch):
    sdk = FakeSDK(monkeypatch, "mistral", language="no")

    async with bot_for(tmp_path, "mistral") as bot:
        await bot.send_voice()

    assert sdk.call.call_args.kwargs == {
        "model": "voxtral-mini-latest",
        "file": {"content": AUDIO, "file_name": "voice.ogg"},
    }
    assert sdk.constructor.call_args.kwargs["server_url"] == "https://api.mistral.ai"
    assert bot.prompt == f"[Voice note in Norwegian]\n{SPOKEN}"


async def test_openai_request(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_BASE_URL", "https://elsewhere.example/v1")
    sdk = FakeSDK(monkeypatch, "openai", languages=[{"code": "en"}])

    async with bot_for(tmp_path, "openai") as bot:
        await bot.send_voice()

    assert sdk.call.call_args.kwargs == {
        "model": "gpt-transcribe",
        "file": ("voice.ogg", AUDIO),
    }
    assert sdk.constructor.call_args.kwargs["base_url"] == "https://api.openai.com/v1"
    assert sdk.constructor.call_args.kwargs["max_retries"] == 0
    assert bot.prompt == f"[Voice note in English]\n{SPOKEN}"


async def test_openai_whisper_is_asked_for_the_language(tmp_path, monkeypatch):
    sdk = FakeSDK(monkeypatch, "openai", language="norwegian")

    async with bot_for(
        tmp_path, "openai", voice_transcription_model="whisper-1"
    ) as bot:
        await bot.send_voice()

    assert sdk.call.call_args.kwargs["response_format"] == "verbose_json"
    assert bot.prompt == f"[Voice note in Norwegian]\n{SPOKEN}"


@pytest.mark.parametrize(
    "response",
    [{}, {"language": None}, {"languages": []}, {"languages": None}],
    ids=["absent", "null", "none-detected", "null-list"],
)
async def test_missing_language_is_left_out(tmp_path, monkeypatch, response):
    FakeSDK(monkeypatch, "openai", **response)

    async with bot_for(tmp_path, "openai") as bot:
        await bot.send_voice()

    assert bot.prompt == f"[Voice note]\n{SPOKEN}"


async def test_speech_stays_with_openrouter(tmp_path, monkeypatch):
    FakeSDK(monkeypatch, "openai")

    async with bot_for(tmp_path, "openai", openrouter_api_key="sk-or-x") as bot:
        await bot.send_voice()

    assert bot.prompt == f"[Voice note, reply read aloud]\n{SPOKEN}"
    assert len(bot.voices) == 1 and len(bot.tts_requests) == 1


async def test_voice_command_says_only_spoken_replies_are_missing(
    tmp_path, monkeypatch
):
    FakeSDK(monkeypatch, "openai")

    async with bot_for(tmp_path, "openai") as bot:
        bot.storage.get_voice_replies.return_value = True
        for text in ("/voice", "/voice on"):
            entity = {"type": "bot_command", "offset": 0, "length": 6}
            await bot.send(text=text, entities=[entity])

    assert bot.sent == [
        "Spoken replies are not set up on this bot, so nothing is spoken.",
        "Saved, but spoken replies are not set up on this bot, so nothing is spoken.",
    ]


async def test_openai_debug_logging_does_not_reach_the_log(tmp_path, monkeypatch):
    """The SDK logs the audio at DEBUG, and OPENAI_LOG raises httpx's level."""
    FakeSDK(monkeypatch, "openai")
    for name in ("openai", "httpx"):
        monkeypatch.setattr(logging.getLogger(name), "level", logging.DEBUG)

    async with bot_for(tmp_path, "openai"):
        assert logging.getLogger("openai").level == logging.INFO
        assert logging.getLogger("httpx").level == logging.WARNING


@pytest.mark.parametrize("provider", ["mistral", "openai"])
@pytest.mark.parametrize(
    "outcome, reason",
    [
        (Exception(f"Authorization: Bearer {DETAIL}"), "request failed: Exception"),
        (type("Status", (Exception,), {"status_code": 401})(DETAIL), "HTTP 401"),
        (SimpleNamespace(text="   "), "empty transcript"),
    ],
    ids=["error", "status", "empty"],
)
async def test_provider_failure_stops_the_turn(
    tmp_path, monkeypatch, provider, outcome, reason
):
    sdk = FakeSDK(monkeypatch, provider)
    sdk.call.side_effect = [outcome]

    async with bot_for(tmp_path, provider) as bot:
        with capture_logs() as logs:
            await bot.send_voice()

    assert bot.sent == [FAILED]
    bot.claude.run_command.assert_not_called()
    assert sdk.call.await_count == 1
    assert DETAIL not in str(logs)
    [entry] = [e for e in logs if e["event"] == "Voice transcription failed"]
    assert reason in entry["reason"]


@pytest.mark.parametrize("provider", ["mistral", "openai"])
async def test_sdk_request_is_abandoned_after_a_total_time(
    tmp_path, monkeypatch, provider
):
    module = "mistral" if provider == "mistral" else "openai_sdk"
    monkeypatch.setattr(f"src.voice.{module}.REQUEST_TIMEOUT_SECONDS", 0.05)
    sdk = FakeSDK(monkeypatch, provider)

    async def never(**kwargs: Any) -> None:
        await asyncio.sleep(5)

    sdk.call.side_effect = never

    async with bot_for(tmp_path, provider) as bot:
        await asyncio.wait_for(bot.send_voice(), 2)

    assert bot.sent == [FAILED]


@pytest.mark.parametrize("provider", ["mistral", "openai"])
@pytest.mark.parametrize("key", [None, "  "])
async def test_provider_without_its_key_is_not_set_up(
    tmp_path, monkeypatch, provider, key
):
    FakeSDK(monkeypatch, provider)

    with capture_logs() as logs:
        async with bot_for(
            tmp_path,
            provider,
            openrouter_api_key="sk-or-x",
            **{f"{provider}_api_key": key},
        ) as bot:
            await bot.send_voice()

    assert bot.sent == [NOT_SET_UP]
    assert bot.stt_requests == []
    assert f"{provider.upper()}_API_KEY is not set" in str(logs)


@pytest.mark.parametrize(
    "provider, package", [("mistral", "mistralai"), ("openai", "openai")]
)
async def test_missing_extra_is_not_set_up_and_the_log_names_it(
    tmp_path, monkeypatch, provider, package
):
    monkeypatch.setitem(sys.modules, package, None)  # import fails

    with capture_logs() as logs:
        async with bot_for(tmp_path, provider) as bot:
            await bot.send_voice()

    assert bot.sent == [NOT_SET_UP]
    assert f"poetry install --extras {provider}" in str(logs)
    assert "pip install" not in str(logs)  # the name is not ours on PyPI
    assert KEY not in str(logs)


async def test_mistral_debug_logging_is_silenced(tmp_path, monkeypatch, capsys):
    """The SDK's own logger would print request bodies with MISTRAL_DEBUG."""
    monkeypatch.setenv("MISTRAL_DEBUG", "1")
    sdk = FakeSDK(monkeypatch, "mistral")

    async with bot_for(tmp_path, "mistral"):
        logger = sdk.constructor.call_args.kwargs["debug_logger"]
        capsys.readouterr()
        with capture_logs() as logs:
            logger.debug("Request body: %s", DETAIL, exc_info=True)

    assert logs == []
    assert DETAIL not in "".join(capsys.readouterr())


# --- Local whisper.cpp ---


async def assert_stops(pid_file: Path) -> None:
    """The process whose PID is in the file ends soon; a zombie has ended."""
    status = Path(f"/proc/{int(pid_file.read_text())}/status")
    async with asyncio.timeout(5):
        while True:
            try:
                if "State:\tZ" in status.read_text():
                    return
            except (FileNotFoundError, ProcessLookupError):
                return
            await asyncio.sleep(0.01)


class Local:
    """Stand-ins for ffmpeg and whisper-cli, and a model file."""

    def __init__(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        ffmpeg: str = "",
        whisper: str = f"printf ' {SPOKEN}\\n'",
    ) -> None:
        self.directory = tmp_path / "stand-ins"
        self.directory.mkdir()
        self.record = tmp_path / "record"
        self.record.mkdir()
        self.scratch = tmp_path / "scratch"
        self.scratch.mkdir()
        self.model = tmp_path / "ggml-test.bin"
        self.model.write_bytes(b"model")
        # ffmpeg copies its input to its last argument.
        self._program(
            "ffmpeg",
            'for a; do [ "$p" = -i ] && in=$a; p=$a; out=$a; done\n'
            f'cp "$in" "$out"\n{ffmpeg}',
        )
        self._program("whisper-cli", whisper)
        monkeypatch.setenv("PATH", f"{self.directory}:{os.environ['PATH']}")
        monkeypatch.setattr(tempfile, "tempdir", str(self.scratch))

    def _program(self, name: str, body: str) -> None:
        path = self.directory / name
        path.write_text(
            "#!/bin/sh\n"
            f'printf "%s\\n" "$@" > {self.record}/{name}.args\n'
            f"env > {self.record}/{name}.env\n"
            f"echo $$ > {self.record}/{name}.pid\n"
            f"{body}\n"
        )
        path.chmod(0o755)

    def bot(self, tmp_path: Path, **settings: Any) -> Voice:
        settings.setdefault("whisper_cpp_model_path", str(self.model))
        settings.setdefault("openrouter_api_key", None)
        return Voice(tmp_path, voice_provider="local", **settings)

    def args(self, name: str) -> List[str]:
        return (self.record / f"{name}.args").read_text().splitlines()

    def pid(self, name: str) -> Optional[int]:
        path = self.record / f"{name}.pid"
        return int(path.read_text() or 0) or None if path.exists() else None

    def assert_gone(self, name: str) -> None:
        pid = self.pid(name)
        assert pid is not None
        with pytest.raises(ProcessLookupError):  # killed and reaped
            os.kill(pid, 0)


async def test_local_transcription_without_any_key(tmp_path, monkeypatch):
    local = Local(tmp_path, monkeypatch)

    with capture_logs() as logs:
        async with local.bot(tmp_path) as bot:
            await bot.send_voice()

    assert bot.sent == ["🎤 Heard: " + SPOKEN, "Working...", ANSWER]
    assert bot.prompt == f"[Voice note]\n{SPOKEN}"
    assert bot.voices == [] and bot.stt_requests == [] and bot.tts_requests == []
    assert SPOKEN not in str([e for e in logs if e["event"].startswith("Voice")])
    assert list(local.scratch.iterdir()) == []

    ffmpeg = local.args("ffmpeg")
    wav = ffmpeg[-1]
    ogg = wav.replace("voice.wav", "voice.ogg")
    assert ffmpeg == (
        "-nostdin -loglevel error -protocol_whitelist file -f ogg -i "
        f"{ogg} -ar 16000 -ac 1 -f wav -y {wav}"
    ).split(" ")
    assert local.args("whisper-cli") == [
        "-m",
        str(local.model),
        "-f",
        wav,
        "--no-timestamps",
        "-l",
        "auto",
    ]


async def test_local_programs_do_not_inherit_the_environment(tmp_path, monkeypatch):
    local = Local(tmp_path, monkeypatch)
    for name in ("ANTHROPIC_API_KEY", "OPENROUTER_API_KEY", "UNRELATED_SETTING"):
        monkeypatch.setenv(name, DETAIL)

    async with local.bot(tmp_path) as bot:
        await bot.send_voice()

    assert bot.sent[-1] == ANSWER
    for name in ("ffmpeg", "whisper-cli"):
        assert DETAIL not in (local.record / f"{name}.env").read_text()


async def test_local_output_that_is_not_utf8_is_tolerated(tmp_path, monkeypatch):
    local = Local(
        tmp_path,
        monkeypatch,
        whisper="printf '\\377\\376' >&2\nprintf ' one\\377\\n two\\n'",
    )

    async with local.bot(tmp_path) as bot:
        await bot.send_voice()

    assert bot.prompt == "[Voice note]\none\ufffd two"


@pytest.mark.parametrize(
    "stand_ins, reason",
    [
        ({"ffmpeg": f"echo {DETAIL} >&2; printf '\\377' >&2; exit 3"}, "ffmpeg exited"),
        ({"whisper": f"echo {DETAIL}; echo {DETAIL} >&2; exit 1"}, "whisper.cpp exit"),
        ({"whisper": "printf '  \\n'"}, "empty transcript"),
        ({"whisper": "echo ' [BLANK_AUDIO]'"}, "empty transcript"),
    ],
    ids=["ffmpeg-fails", "whisper-fails", "nothing", "silence"],
)
async def test_local_failure_stops_the_turn(tmp_path, monkeypatch, stand_ins, reason):
    local = Local(tmp_path, monkeypatch, **stand_ins)

    with capture_logs() as logs:
        async with local.bot(tmp_path) as bot:
            await bot.send_voice()

    assert bot.sent == [FAILED]
    bot.claude.run_command.assert_not_called()
    assert DETAIL not in str(logs)
    [entry] = [e for e in logs if e["event"] == "Voice transcription failed"]
    assert reason in entry["reason"]
    assert list(local.scratch.iterdir()) == []


@pytest.mark.parametrize("stuck", ["ffmpeg", "whisper"])
async def test_local_program_that_takes_too_long_is_killed(
    tmp_path, monkeypatch, stuck
):
    monkeypatch.setattr("src.voice.whisper_cpp.SUBPROCESS_TIMEOUT_SECONDS", 0.5)
    local = Local(tmp_path, monkeypatch, **{stuck: "exec sleep 30"})

    async with local.bot(tmp_path) as bot:
        await asyncio.wait_for(bot.send_voice(), 5)

    assert bot.sent == [FAILED]
    local.assert_gone("ffmpeg" if stuck == "ffmpeg" else "whisper-cli")
    assert list(local.scratch.iterdir()) == []


async def test_cancelled_local_transcription_leaves_nothing_behind(
    tmp_path, monkeypatch
):
    # A wrapper script whose child must be stopped with it.
    local = Local(
        tmp_path,
        monkeypatch,
        whisper=f"sleep 30 &\necho $! > {tmp_path}/record/child.pid\nwait",
    )
    settings = create_test_config(
        approved_directory=str(tmp_path),
        voice_provider="local",
        whisper_cpp_model_path=str(local.model),
    )
    transcriber = create_transcriber(settings)
    assert transcriber is not None

    task = asyncio.create_task(transcriber.transcribe(AUDIO))
    child = local.record / "child.pid"
    async with asyncio.timeout(5):
        while not (child.exists() and child.read_text().strip()):
            await asyncio.sleep(0.01)
    task.cancel()
    # Killing the script alone would leave this waiting for its child.
    done, _ = await asyncio.wait({task}, timeout=5)
    assert done and task.cancelled()

    local.assert_gone("whisper-cli")
    await assert_stops(child)
    assert list(local.scratch.iterdir()) == []


@pytest.mark.parametrize(
    "output, reply",
    [("", FAILED), (">/dev/null", ANSWER)],
    ids=["holds-the-output", "lets-go-of-it"],
)
async def test_child_left_by_a_finished_program_is_stopped(
    tmp_path, monkeypatch, output, reply
):
    monkeypatch.setattr("src.voice.whisper_cpp.SUBPROCESS_TIMEOUT_SECONDS", 0.5)
    child = tmp_path / "record" / "child.pid"
    local = Local(
        tmp_path,
        monkeypatch,
        whisper=f"sleep 20 {output} &\necho $! > {child}\necho text\nexit 0",
    )

    async with local.bot(tmp_path) as bot:
        await asyncio.wait_for(bot.send_voice(), 5)

    assert bot.sent[-1] == reply
    await assert_stops(child)
    assert list(local.scratch.iterdir()) == []


async def test_local_program_that_cannot_start_fails_cleanly(tmp_path, monkeypatch):
    local = Local(tmp_path, monkeypatch)
    settings = create_test_config(
        approved_directory=str(tmp_path),
        voice_provider="local",
        whisper_cpp_model_path=str(local.model),
    )
    transcriber = create_transcriber(settings)
    assert transcriber is not None
    (local.directory / "ffmpeg").unlink()

    with pytest.raises(TranscriptionError, match="ffmpeg could not be started"):
        await transcriber.transcribe(AUDIO)
    assert list(local.scratch.iterdir()) == []


@pytest.mark.parametrize(
    "missing, logged",
    [
        ("whisper-cli", "program 'whisper-cli' not found"),
        ("ffmpeg", "ffmpeg not found"),
        ("model", "model file"),
    ],
)
async def test_local_provider_missing_a_part_is_not_set_up(
    tmp_path, monkeypatch, missing, logged
):
    local = Local(tmp_path, monkeypatch)
    monkeypatch.setenv("PATH", str(local.directory))
    if missing == "model":
        local.model.unlink()
    else:
        (local.directory / missing).unlink()

    with capture_logs() as logs:
        async with local.bot(tmp_path, openrouter_api_key="sk-or-x") as bot:
            await bot.send_voice()

    assert bot.sent == [NOT_SET_UP]
    assert bot.stt_requests == []
    assert logged in str(logs)


async def test_local_binary_can_be_named_by_path(tmp_path, monkeypatch):
    local = Local(tmp_path, monkeypatch)
    renamed = tmp_path / "my-whisper"
    (local.directory / "whisper-cli").rename(renamed)

    async with local.bot(tmp_path, whisper_cpp_binary_path=str(renamed)) as bot:
        await bot.send_voice()

    assert bot.sent[-1] == ANSWER


# --- Settings ---


@pytest.mark.parametrize(
    "value, provider",
    [(None, "openrouter"), ("", "openrouter"), (" Local ", "local")],
)
def test_voice_provider_setting(tmp_path, value, provider):
    settings = create_test_config(
        approved_directory=str(tmp_path), voice_provider=value
    )

    assert settings.voice_provider == provider


def test_blank_model_setting_means_the_providers_default(tmp_path):
    settings = create_test_config(
        approved_directory=str(tmp_path),
        voice_provider="openai",
        voice_transcription_model="  \t ",
    )

    assert settings.resolved_voice_transcription_model == "gpt-transcribe"


def test_unknown_voice_provider_stops_startup(tmp_path):
    with pytest.raises((ValueError, ConfigurationError), match="VOICE_PROVIDER"):
        create_test_config(approved_directory=str(tmp_path), voice_provider="whisper")


@pytest.mark.parametrize(
    "name, path",
    [
        (None, "~/.cache/whisper-cpp/ggml-base.bin"),
        ("small", "~/.cache/whisper-cpp/ggml-small.bin"),
        ("/models/x.bin", "/models/x.bin"),
        ("~/x.bin", "~/x.bin"),
    ],
)
def test_whisper_model_setting(tmp_path, name, path):
    settings = create_test_config(
        approved_directory=str(tmp_path), whisper_cpp_model_path=name
    )

    assert settings.resolved_whisper_cpp_model_path == os.path.expanduser(path)


def test_speech_output_does_not_follow_the_transcription_provider(tmp_path):
    settings = create_test_config(
        approved_directory=str(tmp_path),
        voice_provider="local",
        openrouter_api_key="sk-or-x",
    )

    assert create_synthesizer(settings) is not None
