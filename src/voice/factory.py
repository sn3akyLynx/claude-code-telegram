"""Choose voice providers from settings."""

from typing import Optional

import httpx

from ..config.settings import Settings
from .base import Synthesizer, Transcriber
from .openrouter import OpenRouterSynthesizer, OpenRouterTranscriber


def create_transcriber(
    settings: Settings, transport: Optional[httpx.AsyncBaseTransport] = None
) -> Optional[Transcriber]:
    """Return the configured transcriber, or None when voice is not set up."""
    api_key = settings.openrouter_api_key_str
    if not api_key:
        return None
    return OpenRouterTranscriber(
        api_key=api_key,
        model=settings.voice_transcription_model,
        transport=transport,
    )


def create_synthesizer(
    settings: Settings, transport: Optional[httpx.AsyncBaseTransport] = None
) -> Optional[Synthesizer]:
    """Return the configured synthesizer, or None when voice is not set up."""
    api_key = settings.openrouter_api_key_str
    if not api_key:
        return None
    return OpenRouterSynthesizer(
        api_key=api_key,
        model=settings.voice_speech_model,
        voice=settings.voice_speech_voice,
        transport=transport,
    )
