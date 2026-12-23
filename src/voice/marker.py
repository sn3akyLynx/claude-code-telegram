"""The short marker that starts every voice prompt."""

from typing import Optional, Sequence

from ..utils.languages import language_name


def voice_marker(
    detected: Optional[str], expected: Sequence[str], *, read_aloud: bool
) -> str:
    """Build the marker, naming the detected language only if it is expected.

    A misdetection, such as Norwegian heard as Danish, then leaves Claude to
    judge the language from the transcript.
    """
    name = language_name(detected)
    marker = "Voice note"
    if name in expected:
        marker += f" in {name}"
    if read_aloud:
        marker += ", reply read aloud"
    return f"[{marker}]"
