"""The only audio the runtime accepts: a short 16 kHz mono 16-bit PCM WAV, read in memory.

The dashboard converts the microphone to exactly this format, so the runtime needs no audio
decoder (FFmpeg or PyAV) for untrusted input: the standard library's ``wave`` reads the header and
the samples are copied straight into an array.
"""

from __future__ import annotations

import io
import wave

import numpy as np
import numpy.typing as npt

SAMPLE_RATE = 16_000
MAX_SECONDS = 60
MIN_SECONDS = 0.3
_HEADER_SLACK = 1024  # a RIFF header with a few extra chunks
MAX_WAV_BYTES = 44 + SAMPLE_RATE * 2 * MAX_SECONDS + _HEADER_SLACK

Samples = npt.NDArray[np.float32]


class AudioError(Exception):
    """Audio the runtime refuses. ``code`` is safe to show and to log."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def read_wav(data: bytes) -> Samples:
    """The samples of one recording, as float32 in [-1, 1), or ``AudioError``."""
    if len(data) > MAX_WAV_BYTES:
        raise AudioError("audio_too_long")
    try:
        with wave.open(io.BytesIO(data), "rb") as wav:
            if (
                wav.getcomptype() != "NONE"
                or wav.getnchannels() != 1
                or wav.getsampwidth() != 2
                or wav.getframerate() != SAMPLE_RATE
            ):
                raise AudioError("audio_format")
            frames = wav.getnframes()
            if frames > SAMPLE_RATE * MAX_SECONDS:
                raise AudioError("audio_too_long")
            raw = wav.readframes(frames)
    except (wave.Error, EOFError) as error:
        raise AudioError("audio_format") from error
    if len(raw) != frames * 2:
        raise AudioError("audio_format")  # the header claims more than the file holds
    if frames < SAMPLE_RATE * MIN_SECONDS:
        raise AudioError("audio_too_short")
    return np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
