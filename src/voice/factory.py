"""Choose voice providers from settings."""

import os
import shutil
from pathlib import Path
from typing import Optional, Type, Union

import httpx
import structlog

from ..config.settings import Settings
from .base import Synthesizer, Transcriber
from .mistral import MistralTranscriber
from .openai_sdk import OpenAITranscriber
from .openrouter import OpenRouterSynthesizer, OpenRouterTranscriber
from .whisper_cpp import WhisperCppTranscriber

logger = structlog.get_logger()


def create_transcriber(
    settings: Settings, transport: Optional[httpx.AsyncBaseTransport] = None
) -> Optional[Transcriber]:
    """Return the chosen transcriber, or None when it is not set up.

    What is missing for a provider the operator chose is logged. ``transport``
    is for the OpenRouter provider.
    """
    if settings.voice_provider == "local":
        return _create_local(settings)
    if settings.voice_provider == "mistral":
        return _create_sdk_transcriber(
            "mistral", settings.mistral_api_key_str, MistralTranscriber, settings
        )
    if settings.voice_provider == "openai":
        return _create_sdk_transcriber(
            "openai", settings.openai_api_key_str, OpenAITranscriber, settings
        )

    api_key = settings.openrouter_api_key_str
    if not api_key:
        return None
    return OpenRouterTranscriber(
        api_key=api_key,
        model=settings.resolved_voice_transcription_model,
        transport=transport,
    )


def _create_sdk_transcriber(
    provider: str,
    api_key: Optional[str],
    transcriber: Union[Type[MistralTranscriber], Type[OpenAITranscriber]],
    settings: Settings,
) -> Optional[Transcriber]:
    """A provider whose SDK is the optional extra of the same name."""
    if not api_key:
        _not_set_up(provider, f"{provider.upper()}_API_KEY is not set")
        return None
    try:
        return transcriber(
            api_key=api_key, model=settings.resolved_voice_transcription_model
        )
    except ImportError:
        _not_set_up(
            provider,
            f"the '{provider}' extra is not installed "
            f"(in the checkout: poetry install --extras {provider}; "
            "for other installs see docs/configuration.md)",
        )
        return None


def _create_local(settings: Settings) -> Optional[Transcriber]:
    """whisper.cpp needs its program, a model file and ffmpeg on this host."""
    binary = shutil.which(settings.resolved_whisper_cpp_binary)
    ffmpeg = shutil.which("ffmpeg")
    model = Path(settings.resolved_whisper_cpp_model_path)
    if not binary:
        _not_set_up(
            "local",
            f"program '{settings.resolved_whisper_cpp_binary}' not found; "
            "set WHISPER_CPP_BINARY_PATH",
        )
    elif not ffmpeg:
        _not_set_up("local", "ffmpeg not found on PATH")
    elif not model.is_file():
        _not_set_up(
            "local", f"model file {model} not found; set WHISPER_CPP_MODEL_PATH"
        )
    else:
        return WhisperCppTranscriber(
            binary=os.path.abspath(binary),
            ffmpeg=os.path.abspath(ffmpeg),
            model_path=str(model.absolute()),
        )
    return None


def _not_set_up(provider: str, reason: str) -> None:
    logger.warning("Voice transcription not set up", provider=provider, reason=reason)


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
