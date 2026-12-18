"""Voice on a paired phone (ADR-0059): its microphone and speaker, the PC's speech models."""

from __future__ import annotations

import io
import json
import wave
from dataclasses import dataclass, field
from typing import Any, cast

import numpy as np
import pytest

from syrion_runtime.relay_client import crypto
from syrion_runtime.relay_client.voice import (
    MAX_PARTS,
    MU_LAW,
    PART_BYTES,
    RemoteVoice,
    compress,
    from_mu_law,
)
from syrion_runtime.voice import SAMPLE_RATE, VoiceError, VoiceService
from syrion_runtime.voice.audio import Samples
from syrion_runtime.voice.service import Transcript

from .conftest import World
from .support import SimPhone

CLIP = "ab" * 16


def mu_law(samples: Samples) -> bytes:
    """G.711 mu-law, as the dashboard writes it (voice-remote.ts)."""
    pcm = np.clip(np.round(samples * 32768), -32768, 32767).astype(np.int32)
    sign = np.where(pcm < 0, 0x80, 0)
    magnitude = np.minimum(np.abs(pcm), 32635) + 0x84
    exponent = np.floor(np.log2(magnitude >> 7 | 1)).astype(np.int32)
    exponent = np.minimum(exponent, 7)
    mantissa = (magnitude >> (exponent + 3)) & 0x0F
    return bytes((~(sign | (exponent << 4) | mantissa) & 0xFF).astype(np.uint8))


def tone(seconds: float) -> Samples:
    t = np.arange(int(SAMPLE_RATE * seconds)) / SAMPLE_RATE
    return (0.3 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)


def piper_wav(seconds: float) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(22050)
        t = np.arange(int(22050 * seconds)) / 22050
        wav.writeframes((np.sin(2 * np.pi * 220 * t) * 8000).astype("<i2").tobytes())
    return buffer.getvalue()


@dataclass
class FakeVoice:
    heard: list[Samples] = field(default_factory=list)
    said: list[str] = field(default_factory=list)
    refuse: str | None = None
    whisper_name: str = "base.en"

    def can_listen(self) -> bool:
        return True

    def can_speak(self) -> bool:
        return True

    def transcribe(self, samples: Samples) -> Transcript:
        if self.refuse:
            raise VoiceError(self.refuse)
        self.heard.append(samples)
        return Transcript(text="Syrion, what's on today?", seconds=round(len(samples) / 16000, 1))

    def speak(self, text: str) -> bytes:
        if self.refuse:
            raise VoiceError(self.refuse)
        self.said.append(text)
        return piper_wav(len(text) / 15)


@dataclass
class Setup:
    world: World
    phone: SimPhone
    voice: FakeVoice
    compressed: list[str]

    def ask(self, kind: str, **body: Any) -> dict[str, Any]:
        [answer] = self.world.send(self.phone, {"type": kind, "rid": "r", **body})
        assert answer["type"] == "result"
        return answer

    def hear(self, audio: bytes, parts: int | None = None) -> list[dict[str, Any]]:
        chunks = [audio[i : i + PART_BYTES] for i in range(0, len(audio), PART_BYTES)]
        count = parts or len(chunks)
        return [
            self.ask("voice.hear", clip=CLIP, part=n, parts=count, audio=crypto.b64url(chunk))
            for n, chunk in enumerate(chunks)
        ]


@pytest.fixture
def setup(world: World) -> Setup:
    voice = FakeVoice()
    compressed: list[str] = []

    def fake_compress(wav: bytes, fmt: str) -> bytes:
        compressed.append(fmt)
        return wav[: len(wav) // 10]  # about as small as the real thing

    world.voice = RemoteVoice(cast(VoiceService, voice), compressor=fake_compress)
    phone = SimPhone()
    world.pair(phone)
    return Setup(world, phone, voice, compressed)


def test_the_phone_sees_what_the_pc_can_do(setup: Setup) -> None:
    answer = setup.ask("voice.status")
    assert answer["ok"] is True
    assert answer["listen"] is True
    assert answer["speak"] is True
    assert answer["model"] == "base.en"
    assert answer["max_seconds"] == 60


def test_a_recording_in_parts_is_heard_once_complete(setup: Setup) -> None:
    sound = tone(3.0)
    answers = setup.hear(mu_law(sound))
    assert len(answers) == 3
    assert [a.get("received") for a in answers[:-1]] == [0, 1]
    assert answers[-1]["text"] == "Syrion, what's on today?"
    assert answers[-1]["seconds"] == 3.0
    [heard] = setup.voice.heard
    assert heard.dtype == np.float32
    assert np.max(np.abs(heard - sound)) < 0.01  # mu-law keeps speech close


def test_short_long_and_broken_recordings_are_refused(setup: Setup) -> None:
    [short] = setup.hear(mu_law(tone(0.1)))
    assert short["error"] == "audio_too_short"
    bad = setup.ask("voice.hear", clip=CLIP, part=0, parts=1, audio="not base64!")
    assert bad["error"] == "bad_request"
    beyond = setup.ask("voice.hear", clip=CLIP, part=2, parts=2, audio="AAAA")
    assert beyond["error"] == "bad_request"
    many = setup.ask("voice.hear", clip=CLIP, part=0, parts=MAX_PARTS + 1, audio="AAAA")
    assert many["error"] == "bad_request"
    assert setup.voice.heard == []


def test_a_new_recording_replaces_an_unfinished_one(setup: Setup) -> None:
    second = crypto.b64url(mu_law(tone(1.0)))
    first = setup.ask("voice.hear", clip=CLIP, part=0, parts=2, audio=second)
    assert first["received"] == 0
    other = "cd" * 16
    assert setup.ask("voice.hear", clip=other, part=0, parts=1, audio=second)["text"]
    late = setup.ask("voice.hear", clip=CLIP, part=1, parts=2, audio=second)
    assert late["received"] == 1  # the first recording's start was dropped
    assert len(setup.voice.heard) == 1


def test_a_short_piece_comes_back_in_one_message(setup: Setup) -> None:
    answer = setup.ask("voice.speak", text="Good morning.", format="aac")
    assert answer["ok"] is True
    assert answer["format"] == "aac"
    assert answer["parts"] == 1
    assert "clip" not in answer
    assert crypto.b64url_decode(answer["audio"], max_chars=PART_BYTES)[:4] == b"RIFF"
    assert setup.voice.said == ["Good morning."]
    assert setup.compressed == ["aac"]


def test_a_long_piece_comes_back_in_parts(setup: Setup) -> None:
    answer = setup.ask("voice.speak", text="A longer sentence to read. " * 4)
    assert answer["format"] == "opus"
    assert answer["parts"] > 1
    rest = [
        setup.ask("voice.part", clip=answer["clip"], part=n)["audio"]
        for n in range(1, answer["parts"])
    ]
    audio = crypto.b64url_decode("".join([answer["audio"], *rest]), max_chars=10**7)
    assert audio[:4] == b"RIFF"
    again = setup.ask("voice.part", clip=answer["clip"], part=1)
    assert again["error"] == "gone"  # every part was sent: forgotten


def test_the_pc_s_refusals_reach_the_phone(setup: Setup) -> None:
    setup.voice.refuse = "stopped"
    assert setup.ask("voice.speak", text="Hi")["error"] == "stopped"
    [heard] = setup.hear(mu_law(tone(1.0)))
    assert heard["error"] == "stopped"


def test_without_voice_the_phone_is_told_so(world: World) -> None:
    phone = SimPhone()
    world.pair(phone)
    [answer] = world.send(phone, {"type": "voice.status", "rid": "r"})
    assert answer["error"] == "unavailable"


def test_a_full_part_fits_one_sealed_message() -> None:
    biggest = {
        "type": "voice.hear",
        "rid": "f" * 32,
        "clip": CLIP,
        "part": MAX_PARTS - 1,
        "parts": MAX_PARTS,
        "audio": crypto.b64url(bytes(PART_BYTES)),
    }
    assert len(json.dumps(biggest).encode()) < crypto.MAX_PLAINTEXT
    answer = {
        "type": "result",
        "rid": "f" * 64,
        "ok": True,
        "format": "opus",
        "audio": "A" * PART_BYTES,
        "parts": 99,
        "clip": CLIP,
    }
    assert len(json.dumps(answer).encode()) < crypto.MAX_PLAINTEXT


def test_mu_law_matches_g711() -> None:
    assert MU_LAW[0xFF] == 0
    assert MU_LAW[0x80] == pytest.approx(32124 / 32768)
    assert MU_LAW[0x00] == pytest.approx(-32124 / 32768)
    assert from_mu_law(bytes([0xFF, 0x7F])).tolist() == [0.0, 0.0]


@pytest.mark.parametrize(("fmt", "magic"), [("opus", b"OggS"), ("aac", b"ftyp")])
def test_her_voice_is_compressed_for_the_phone(fmt: str, magic: bytes) -> None:
    wav = piper_wav(5.0)
    data = compress(wav, fmt)  # type: ignore[arg-type]
    assert magic in data[:12]
    assert len(data) < len(wav) / 8
    assert len(crypto.b64url(data)) < 2 * PART_BYTES  # five seconds: one or two parts
