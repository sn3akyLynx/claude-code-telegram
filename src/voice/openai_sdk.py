"""OpenAI transcription through the optional ``openai`` 1.x SDK.

Contract: openai 1.109.1 ``audio.transcriptions.create``,
https://developers.openai.com/api/docs/guides/speech-to-text
"""

import asyncio
import logging
from typing import Any, Optional

from .base import Transcript, TranscriptionError

# Always passed: the SDK would otherwise take OPENAI_BASE_URL from the
# environment, and with it where the key and the audio go.
BASE_URL = "https://api.openai.com/v1"
REQUEST_TIMEOUT_SECONDS = 90.0


class OpenAITranscriber:
    """Transcribes voice notes through OpenAI."""

    def __init__(self, api_key: str, model: str) -> None:
        # Raises ImportError without the extra.
        from openai import AsyncOpenAI  # type: ignore[import-not-found, unused-ignore]

        # The SDK logs request options, audio included, at DEBUG; and on import
        # OPENAI_LOG makes it raise httpx's level, whose log lines carry the
        # Telegram bot token. Set both after the import.
        logging.getLogger("openai").setLevel(logging.INFO)
        logging.getLogger("httpx").setLevel(logging.WARNING)

        self._model = model
        self._client = AsyncOpenAI(
            api_key=api_key,
            base_url=BASE_URL,
            timeout=REQUEST_TIMEOUT_SECONDS,
            max_retries=0,  # a failed note is not retried
        )

    async def transcribe(self, audio: bytes) -> Transcript:
        """Return the transcript, or raise TranscriptionError."""
        options: dict[str, Any] = {}
        if self._model == "whisper-1":
            # whisper-1 names the language only in this format, which the
            # other models refuse.
            options["response_format"] = "verbose_json"
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT_SECONDS):
                response = await self._client.audio.transcriptions.create(
                    model=self._model, file=("voice.ogg", audio), **options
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
        return Transcript(text=text.strip(), language=_language(response))


def _language(response: Any) -> Optional[str]:
    """The detected language, if the model reports one.

    whisper-1 gives ``language`` ("english"); gpt-transcribe gives
    ``languages`` ([{"code": "en"}]), which may be empty.
    """
    language = getattr(response, "language", None)
    if isinstance(language, str):
        return language
    languages = getattr(response, "languages", None)
    if isinstance(languages, list) and languages and isinstance(languages[0], dict):
        code = languages[0].get("code")
        if isinstance(code, str):
            return code
    return None
