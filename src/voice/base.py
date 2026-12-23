"""Interfaces that voice providers implement."""

from dataclasses import dataclass
from typing import Optional, Protocol


@dataclass(frozen=True)
class Transcript:
    """What a provider heard."""

    text: str
    # As the provider names it: a 2- or 3-letter code or an English name.
    language: Optional[str] = None


class TranscriptionError(Exception):
    """A voice note yielded no transcript.

    The reason is written to the log, so it must never carry audio, transcript,
    key, URL or provider response body.
    """


class SpeechError(Exception):
    """A text yielded no audio.

    The reason is written to the log, so it must never carry the text, key or
    provider response body.
    """


class Synthesizer(Protocol):
    """Speaks a text."""

    async def synthesize(self, text: str) -> bytes:
        """Return MP3 audio, or raise SpeechError."""
        ...


class Transcriber(Protocol):
    """Turns a Telegram voice note (OGG/Opus) into text."""

    async def transcribe(self, audio: bytes) -> Transcript:
        """Return the transcript, or raise TranscriptionError."""
        ...
