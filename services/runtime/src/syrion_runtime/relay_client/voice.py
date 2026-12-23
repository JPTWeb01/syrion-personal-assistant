"""Voice on a paired device, through the relay (ADR-0059).

The device's own microphone and speaker, the PC's speech models: the same Talk, Hands-free and
Read aloud as on the PC's dashboard. Sealed messages hold at most 32 KiB, so sound travels in
parts of at most ``PART_BYTES``:

  voice.status                              what the PC's dashboard's ``GET /api/voice`` says
  voice.hear {clip, part, parts, audio}     one part of a recording: 16 kHz mono G.711 mu-law,
                                            base64url. The part that completes the clip is
                                            answered with ``{text, seconds}``, the others with
                                            ``{received}``.
  voice.speak {text, format}                a piece of a reply, spoken by the PC's voice and
                                            compressed (``opus`` in Ogg, or ``aac`` in MP4 for a
                                            browser without Opus): ``{format, audio, parts}``,
                                            plus a ``clip`` when there is more than one part
  voice.part {clip, part}                   one more part of the last spoken piece

Mu-law needs no decoder: a 256-entry table turns it into samples, so the PC still runs no audio
decoder on what a device sends (ADR-0051). Only the PC's own speech goes through PyAV's encoder.
Nothing is stored: a recording's parts wait in memory for at most ``KEEP_SECONDS``, one per
device, and so do the parts of the last spoken piece.
"""

from __future__ import annotations

import io
import secrets
import threading
import time
import wave
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel, Field

from syrion_runtime.relay_client.crypto import CryptoError, b64url, b64url_decode
from syrion_runtime.voice import VoiceService
from syrion_runtime.voice.audio import MIN_SECONDS, SAMPLE_RATE, Samples
from syrion_runtime.voice.service import SPEAK_CHARS

PART_BYTES = 22 * 1024  # base64url, inside one sealed message with room to spare
MAX_SECONDS = 60  # one recording, as on the PC: at most 43 parts
MAX_PARTS = -(-SAMPLE_RATE * MAX_SECONDS // PART_BYTES)
KEEP_SECONDS = 60.0
OPUS_RATE = 24_000
OPUS_BITRATE = 16_000  # speech; about 10 s of it fits in one part
AAC_BITRATE = 24_000

Format = Literal["opus", "aac"]
_CLIP = r"^[0-9a-f]{32}$"


class RemoteVoiceError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _Hear(BaseModel):
    clip: str = Field(pattern=_CLIP)
    part: int = Field(ge=0, lt=MAX_PARTS)
    parts: int = Field(ge=1, le=MAX_PARTS)
    audio: str = Field(min_length=1, max_length=-(-PART_BYTES // 3) * 4)


class _Speak(BaseModel):
    text: str = Field(min_length=1, max_length=SPEAK_CHARS * 2)
    format: Format = "opus"


class _Part(BaseModel):
    clip: str = Field(pattern=_CLIP)
    part: int = Field(ge=1, lt=1024)


def _mu_law_table() -> Samples:
    """G.711 mu-law byte -> sample in [-1, 1)."""
    codes = ~np.arange(256, dtype=np.int32) & 0xFF
    exponent = (codes >> 4) & 0x07
    mantissa = codes & 0x0F
    magnitude = (((mantissa << 3) + 0x84) << exponent) - 0x84
    table: Samples = (np.where(codes & 0x80, -magnitude, magnitude) / 32768.0).astype(np.float32)
    return table


MU_LAW = _mu_law_table()


def from_mu_law(data: bytes) -> Samples:
    return MU_LAW[np.frombuffer(data, dtype=np.uint8)]


def compress(wav: bytes, fmt: Format) -> bytes:
    """The PC's own speech (Piper's WAV) as Opus in Ogg or AAC in MP4."""
    import av  # PyAV comes with faster-whisper; imported only when a device asks to hear

    with wave.open(io.BytesIO(wav), "rb") as reader:
        rate = reader.getframerate()
        pcm = np.frombuffer(reader.readframes(reader.getnframes()), dtype="<i2")
    out = io.BytesIO()
    with av.open(out, mode="w", format="ogg" if fmt == "opus" else "mp4") as container:
        stream = container.add_stream(
            "libopus" if fmt == "opus" else "aac", rate=OPUS_RATE, layout="mono"
        )
        stream.bit_rate = OPUS_BITRATE if fmt == "opus" else AAC_BITRATE
        frame = av.AudioFrame.from_ndarray(pcm.reshape(1, -1), format="s16", layout="mono")
        frame.sample_rate = rate
        for packet in stream.encode(frame):
            container.mux(packet)
        for packet in stream.encode(None):
            container.mux(packet)
    return out.getvalue()


@dataclass
class _Clip:
    clip: str
    parts: list[bytes | None]
    at: float
    size: int = 0


@dataclass
class _Spoken:
    clip: str
    parts: list[str]
    at: float
    sent: set[int] = field(default_factory=set)


class RemoteVoice:
    def __init__(
        self,
        voice: VoiceService,
        *,
        compressor: Callable[[bytes, Format], bytes] = compress,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._voice = voice
        self._compress = compressor
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._hearing: dict[str, _Clip] = {}
        self._spoken: dict[str, _Spoken] = {}

    def status(self) -> dict[str, Any]:
        return {
            "listen": self._voice.can_listen(),
            "speak": self._voice.can_speak(),
            "model": self._voice.whisper_name,
            "max_seconds": MAX_SECONDS,
            "speak_chars": SPEAK_CHARS,
        }

    def _forget_old(self) -> None:
        now = self._monotonic()
        for store in (self._hearing, self._spoken):
            for device in [d for d, v in store.items() if now - v.at > KEEP_SECONDS]:
                del store[device]

    # -- the device's microphone -----------------------------------------------------------------

    def hear(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        body = _Hear.model_validate({k: message.get(k) for k in ("clip", "part", "parts", "audio")})
        if body.part >= body.parts:
            raise ValueError("part out of range")
        try:
            audio = b64url_decode(body.audio, max_chars=len(body.audio))
        except CryptoError:
            raise ValueError("audio is not base64url") from None
        if not audio or len(audio) > PART_BYTES:
            raise ValueError("bad part size")
        with self._lock:
            self._forget_old()
            clip = self._hearing.get(device)
            if clip is None or clip.clip != body.clip or len(clip.parts) != body.parts:
                # A new recording replaces one this device left unfinished.
                clip = _Clip(body.clip, [None] * body.parts, self._monotonic())
                self._hearing[device] = clip
            if clip.parts[body.part] is None:
                clip.parts[body.part] = audio
                clip.size += len(audio)
            if clip.size > SAMPLE_RATE * MAX_SECONDS:
                del self._hearing[device]
                raise RemoteVoiceError("audio_too_long")
            if any(part is None for part in clip.parts):
                return {"received": body.part}
            del self._hearing[device]
            data = b"".join(part for part in clip.parts if part is not None)
        if len(data) < SAMPLE_RATE * MIN_SECONDS:
            raise RemoteVoiceError("audio_too_short")
        found = self._voice.transcribe(from_mu_law(data))
        return {"text": found.text, "seconds": found.seconds}

    # -- the device's speaker --------------------------------------------------------------------

    def speak(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        body = _Speak.model_validate({k: message[k] for k in ("text", "format") if k in message})
        wav = self._voice.speak(body.text)
        encoded = b64url(self._compress(wav, body.format))
        parts = [encoded[i : i + PART_BYTES] for i in range(0, len(encoded), PART_BYTES)]
        answer: dict[str, Any] = {"format": body.format, "audio": parts[0], "parts": len(parts)}
        with self._lock:
            self._forget_old()
            self._spoken.pop(device, None)
            if len(parts) > 1:
                clip = secrets.token_hex(16)
                self._spoken[device] = _Spoken(clip, parts, self._monotonic(), {0})
                answer["clip"] = clip
        return answer

    def part(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        body = _Part.model_validate({k: message.get(k) for k in ("clip", "part")})
        with self._lock:
            self._forget_old()
            spoken = self._spoken.get(device)
            if spoken is None or spoken.clip != body.clip or body.part >= len(spoken.parts):
                raise RemoteVoiceError("gone")
            spoken.sent.add(body.part)
            audio = spoken.parts[body.part]
            if len(spoken.sent) == len(spoken.parts):
                del self._spoken[device]
        return {"audio": audio}
