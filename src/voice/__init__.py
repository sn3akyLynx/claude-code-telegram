"""Voice providers, behind small interfaces (ent_466828b0516e4a83a2dc43764d439163).

Transcription and speech are separate so each provider can be chosen on its own.
The Mistral, OpenAI and whisper.cpp transcribers are ported from upstream
(overwirehq/claude-code-telegram, src/bot/features/voice_handler.py, MIT).
"""

from .base import (
    SpeechError,
    Synthesizer,
    Transcriber,
    Transcript,
    TranscriptionError,
)
from .factory import create_synthesizer, create_transcriber
from .marker import voice_marker
from .mp3 import mp3_duration

__all__ = [
    "SpeechError",
    "Synthesizer",
    "Transcriber",
    "Transcript",
    "TranscriptionError",
    "create_synthesizer",
    "create_transcriber",
    "mp3_duration",
    "voice_marker",
]
