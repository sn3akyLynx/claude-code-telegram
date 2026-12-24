"""Local transcription with ffmpeg and whisper.cpp; nothing leaves the host.

Contract: whisper.cpp ``whisper-cli``,
https://github.com/ggml-org/whisper.cpp/tree/master/examples/cli
"""

import asyncio
import os
import signal
import tempfile
from pathlib import Path
from typing import Dict

from .base import Transcript, TranscriptionError

# For each of the two programs.
SUBPROCESS_TIMEOUT_SECONDS = 120.0
# All a child gets: enough to find libraries, devices and temporary space. It
# handles a file from outside, and the bot's environment can hold secrets.
_ENVIRONMENT = (
    "PATH",
    "HOME",
    "TMPDIR",
    "LANG",
    "LC_ALL",
    "LD_LIBRARY_PATH",
    "CUDA_VISIBLE_DEVICES",
)
# What whisper.cpp prints for silence.
_NO_SPEECH = "[BLANK_AUDIO]"


class WhisperCppTranscriber:
    """Transcribes voice notes on this host."""

    def __init__(self, binary: str, ffmpeg: str, model_path: str) -> None:
        self._binary = binary
        self._ffmpeg = ffmpeg
        self._model_path = model_path

    async def transcribe(self, audio: bytes) -> Transcript:
        """Return the transcript, or raise TranscriptionError.

        The audio needs files here; they are deleted however this ends.
        whisper.cpp's language guess is only in its log, so none is returned.
        """
        try:
            with tempfile.TemporaryDirectory(prefix="voice_") as directory:
                ogg = Path(directory) / "voice.ogg"
                wav = Path(directory) / "voice.wav"
                ogg.write_bytes(audio)
                # The input is from outside, so ffmpeg is told what it is and
                # may open local files only.
                await _run(
                    "ffmpeg",
                    self._ffmpeg,
                    "-nostdin",
                    "-loglevel",
                    "error",
                    "-protocol_whitelist",
                    "file",
                    "-f",
                    "ogg",
                    "-i",
                    str(ogg),
                    "-ar",
                    "16000",
                    "-ac",
                    "1",
                    "-f",
                    "wav",
                    "-y",
                    str(wav),
                )
                output = await _run(
                    "whisper.cpp",
                    self._binary,
                    "-m",
                    self._model_path,
                    "-f",
                    str(wav),
                    "--no-timestamps",
                    "-l",
                    "auto",
                )
        except OSError as error:
            raise TranscriptionError(f"failed: {type(error).__name__}") from None

        lines = output.decode("utf-8", errors="replace").replace(_NO_SPEECH, "")
        text = " ".join(line.strip() for line in lines.splitlines() if line.strip())
        if not text:
            raise TranscriptionError("empty transcript")
        return Transcript(text=text)


async def _run(name: str, *command: str) -> bytes:
    """Run a program without a shell and return what it printed.

    Its error output is discarded, as it can quote the audio's content. It is
    reaped, and nothing it started outlives this call, also when it takes too
    long or the caller is cancelled.
    """
    environment: Dict[str, str] = {
        key: os.environ[key] for key in _ENVIRONMENT if key in os.environ
    }
    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=environment,
            start_new_session=True,
        )
    except OSError as error:
        raise TranscriptionError(
            f"{name} could not be started: {type(error).__name__}"
        ) from None

    try:
        async with asyncio.timeout(SUBPROCESS_TIMEOUT_SECONDS):
            output, _ = await process.communicate()
    except TimeoutError:
        raise TranscriptionError(f"{name} timed out") from None
    finally:
        # Also after the program has exited: what it started may still run. The
        # group is its own, and Linux does not reuse its ID while it has members.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass  # nothing left
        if process.returncode is None:
            await process.wait()

    if process.returncode != 0:
        raise TranscriptionError(f"{name} exited with {process.returncode}")
    return output
