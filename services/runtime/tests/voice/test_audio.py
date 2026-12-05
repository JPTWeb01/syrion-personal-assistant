"""The runtime reads only short 16 kHz mono 16-bit WAV, in memory (ADR-0051)."""

from __future__ import annotations

import io
import struct
import wave

import numpy as np
import pytest

from syrion_runtime.voice import MAX_SECONDS, SAMPLE_RATE, AudioError, read_wav


def wav_bytes(
    seconds: float = 1.0, *, rate: int = SAMPLE_RATE, channels: int = 1, width: int = 2
) -> bytes:
    frames = int(seconds * rate)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(width)
        wav.setframerate(rate)
        wav.writeframes(b"\x00\x10" * frames * channels * (width // 2 or 1))
    return buffer.getvalue()


def test_a_good_recording_becomes_float_samples() -> None:
    samples = read_wav(wav_bytes(1.5))
    assert samples.dtype == np.float32
    assert len(samples) == int(1.5 * SAMPLE_RATE)
    assert samples[0] == pytest.approx(0x1000 / 32768)


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (wav_bytes(rate=44_100), "audio_format"),
        (wav_bytes(channels=2), "audio_format"),
        (b"RIFF\x00\x00\x00\x00WAVEnope", "audio_format"),
        (b"not audio at all", "audio_format"),
        (b"", "audio_format"),
        (wav_bytes(0.1), "audio_too_short"),
        (wav_bytes(MAX_SECONDS + 1), "audio_too_long"),
    ],
)
def test_anything_else_is_refused(data: bytes, code: str) -> None:
    with pytest.raises(AudioError) as refused:
        read_wav(data)
    assert refused.value.code == code


def test_a_header_that_claims_more_than_the_file_holds_is_refused() -> None:
    good = bytearray(wav_bytes(1.0))
    data_at = good.index(b"data")
    struct.pack_into("<I", good, data_at + 4, SAMPLE_RATE * 2 * 5)  # claims 5 s
    with pytest.raises(AudioError):
        read_wav(bytes(good))
