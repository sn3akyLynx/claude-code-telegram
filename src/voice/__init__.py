"""Voice providers, behind small interfaces (ent_466828b0516e4a83a2dc43764d439163).

Transcription and speech are separate so each provider can be chosen on its own.
"""

from .base import Transcriber, Transcript, TranscriptionError
from .factory import create_transcriber
from .marker import voice_marker

__all__ = [
    "Transcriber",
    "Transcript",
    "TranscriptionError",
    "create_transcriber",
    "voice_marker",
]
