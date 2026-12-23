"""OpenRouter speech (API v1): /audio/transcriptions and /audio/speech.

Contracts: https://openrouter.ai/docs/guides/overview/multimodal/stt and
https://openrouter.ai/docs/guides/overview/multimodal/tts
"""

import asyncio
import base64
from typing import Optional

import httpx

from .base import SpeechError, Transcript, TranscriptionError

TRANSCRIPTION_URL = "https://openrouter.ai/api/v1/audio/transcriptions"
SPEECH_URL = "https://openrouter.ai/api/v1/audio/speech"
# OpenRouter gives a provider 60 s; this covers the upload and response too.
REQUEST_TIMEOUT_SECONDS = 90.0


def speech_timeout(text: str) -> float:
    """Seconds to allow for speaking a text, which is never cut short.

    1,500 characters took 12 s when tested; this allows 60 s per 1,000 on top
    of a minute, up to 15 minutes.
    """
    return min(60.0 + 0.06 * len(text), 900.0)


class OpenRouterSynthesizer:
    """Speaks text through OpenRouter."""

    def __init__(
        self,
        api_key: str,
        model: str,
        voice: str,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._voice = voice
        self._transport = transport

    async def synthesize(self, text: str) -> bytes:
        """Return MP3 audio, or raise SpeechError."""
        # MP3 is asked for, as the default is raw PCM. No language or provider
        # preferences, as for transcription.
        payload = {
            "model": self._model,
            "input": text,
            "voice": self._voice,
            "response_format": "mp3",
        }
        timeout = speech_timeout(text)
        try:
            async with asyncio.timeout(timeout):
                async with httpx.AsyncClient(
                    transport=self._transport, timeout=timeout
                ) as client:
                    response = await client.post(
                        SPEECH_URL,
                        headers={"Authorization": f"Bearer {self._api_key}"},
                        json=payload,
                    )
        except (httpx.HTTPError, TimeoutError) as error:
            raise SpeechError(f"request failed: {type(error).__name__}") from None

        if response.status_code != 200:
            raise SpeechError(f"HTTP {response.status_code}")
        # An error can arrive with status 200, as JSON.
        if not response.headers.get("content-type", "").startswith("audio/"):
            raise SpeechError("response is not audio")
        if not response.content:
            raise SpeechError("empty audio")
        return response.content


class OpenRouterTranscriber:
    """Transcribes voice notes through OpenRouter."""

    def __init__(
        self,
        api_key: str,
        model: str,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._transport = transport

    async def transcribe(self, audio: bytes) -> Transcript:
        """Return the transcript, or raise TranscriptionError."""
        # No language, so the provider detects it; no provider preferences,
        # which are controlled in the OpenRouter account.
        payload = {
            "model": self._model,
            "input_audio": {
                "data": base64.b64encode(audio).decode("ascii"),
                "format": "ogg",
            },
            "response_format": "verbose_json",
        }
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT_SECONDS):
                async with httpx.AsyncClient(
                    transport=self._transport, timeout=REQUEST_TIMEOUT_SECONDS
                ) as client:
                    response = await client.post(
                        TRANSCRIPTION_URL,
                        headers={"Authorization": f"Bearer {self._api_key}"},
                        json=payload,
                    )
        except (httpx.HTTPError, TimeoutError) as error:
            raise TranscriptionError(
                f"request failed: {type(error).__name__}"
            ) from None

        if response.status_code != 200:
            raise TranscriptionError(f"HTTP {response.status_code}")
        try:
            body = response.json()
        except ValueError:
            raise TranscriptionError("response is not JSON") from None
        if not isinstance(body, dict):
            raise TranscriptionError("response is not a JSON object")
        # Errors during generation can arrive with status 200.
        if body.get("error"):
            raise TranscriptionError("HTTP 200 with an error body")

        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            raise TranscriptionError("empty transcript")
        language = body.get("language")
        return Transcript(
            text=text.strip(),
            language=language if isinstance(language, str) else None,
        )
