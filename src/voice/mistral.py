"""Mistral (Voxtral) transcription through the optional ``mistralai`` 1.x SDK.

Contract: mistralai 1.12.4 ``audio.transcriptions.complete_async``,
https://docs.mistral.ai/api/endpoint/audio/transcriptions
"""

import asyncio
from typing import Any

from .base import Transcript, TranscriptionError

SERVER_URL = "https://api.mistral.ai"
REQUEST_TIMEOUT_SECONDS = 90.0


class _SilentLogger:
    """Replaces the SDK's debug logger, which MISTRAL_DEBUG would otherwise
    set to log request and response bodies."""

    def debug(self, msg: str, *args: Any, **kwargs: Any) -> None:
        pass


class MistralTranscriber:
    """Transcribes voice notes through Mistral."""

    def __init__(self, api_key: str, model: str) -> None:
        # Raises ImportError without the extra. 2.x, which has no
        # ``mistralai.Mistral``, is refused the same way.
        from mistralai import Mistral  # type: ignore[import-not-found, unused-ignore]

        self._model = model
        self._client = Mistral(
            api_key=api_key,
            server_url=SERVER_URL,
            timeout_ms=int(REQUEST_TIMEOUT_SECONDS * 1000),
            debug_logger=_SilentLogger(),
        )

    async def transcribe(self, audio: bytes) -> Transcript:
        """Return the transcript, or raise TranscriptionError."""
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT_SECONDS):
                response = await self._client.audio.transcriptions.complete_async(
                    model=self._model,
                    file={"content": audio, "file_name": "voice.ogg"},
                )
        except Exception as error:
            # The error's text can hold the response body: keep only the status.
            status = getattr(error, "status_code", None)
            reason = (
                f"HTTP {status}" if isinstance(status, int) else type(error).__name__
            )
            raise TranscriptionError(f"request failed: {reason}") from None

        text = getattr(response, "text", None)
        if not isinstance(text, str) or not text.strip():
            raise TranscriptionError("empty transcript")
        language = getattr(response, "language", None)
        return Transcript(
            text=text.strip(),
            language=language if isinstance(language, str) else None,
        )
