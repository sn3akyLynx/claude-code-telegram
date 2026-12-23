"""OpenRouter speech-to-text (API v1, POST /audio/transcriptions).

Contract: https://openrouter.ai/docs/guides/overview/multimodal/stt
"""

import asyncio
import base64
from typing import Optional

import httpx

from .base import Transcript, TranscriptionError

TRANSCRIPTION_URL = "https://openrouter.ai/api/v1/audio/transcriptions"
# OpenRouter gives a provider 60 s; this covers the upload and response too.
REQUEST_TIMEOUT_SECONDS = 90.0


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
