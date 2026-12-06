"""One request at a time, in memory, refused under the emergency stop (ADR-0051)."""

from __future__ import annotations

import threading
import wave
from collections.abc import Iterable
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import numpy as np
import pytest

from syrion_runtime.voice import (
    PIPER_VOICE,
    SAMPLE_RATE,
    WHISPER_MODELS,
    VoiceError,
    VoiceService,
    models,
)
from syrion_runtime.voice.audio import Samples
from syrion_runtime.voice.models import VoiceModel, model_dir
from syrion_runtime.voice.service import clean_text

SECOND: Samples = np.zeros(SAMPLE_RATE, dtype=np.float32)


def fake_install(data_dir: Path, model: VoiceModel, monkeypatch: pytest.MonkeyPatch) -> None:
    """Files with the right names; their hashes are what the test says they are."""
    folder = model_dir(data_dir, model)
    folder.mkdir(parents=True)
    hashes = {}
    for f in model.files:
        (folder / f.name).write_bytes(f.name.encode())
        hashes[str(folder / f.name)] = f.sha256
    real = models.sha256_file  # an earlier fake_install's, so both models stay installed
    monkeypatch.setattr(
        "syrion_runtime.voice.models.sha256_file", lambda p: hashes.get(str(p)) or real(p)
    )


class FakeWhisper:
    def __init__(self, words: Iterable[str] = (" Hello", " there.\n")) -> None:
        self.words = list(words)
        self.calls: list[Samples] = []
        self.gate: threading.Event | None = None

    def transcribe(self, samples: Samples) -> Iterable[str]:
        self.calls.append(samples)
        if self.gate is not None:
            self.gate.wait(5)
        return self.words


class FakePiper:
    def speak(self, text: str, wav: wave.Wave_write) -> None:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(22050)
        wav.writeframes(b"\x00\x00" * len(text))


def service(tmp_path: Path, whisper: FakeWhisper | None = None, **kw: object) -> VoiceService:
    fake = whisper or FakeWhisper()
    return VoiceService(
        tmp_path,
        transcriber=lambda _: fake,
        speaker=lambda _: FakePiper(),
        **kw,  # type: ignore[arg-type]
    )


def test_not_installed_says_so(tmp_path: Path) -> None:
    voice = service(tmp_path)
    assert not voice.can_listen()
    assert not voice.can_speak()
    for call in (lambda: voice.transcribe(SECOND), lambda: voice.speak("Hi")):
        with pytest.raises(VoiceError) as refused:
            call()
        assert refused.value.code == "voice_not_installed"


def test_transcribes_in_memory_and_cleans_the_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_install(tmp_path, WHISPER_MODELS["base.en"], monkeypatch)
    before = sorted(p for p in tmp_path.rglob("*"))
    whisper = FakeWhisper([" Show" + chr(0x202E) + " my", "\x07 tasks "])
    found = service(tmp_path, whisper).transcribe(SECOND)
    assert found.text == "Show my tasks"
    assert found.seconds == 1.0
    assert whisper.calls[0] is SECOND  # the samples themselves, never a file
    assert sorted(p for p in tmp_path.rglob("*")) == before  # nothing written


def test_a_changed_model_file_is_refused(tmp_path: Path) -> None:
    folder = model_dir(tmp_path, WHISPER_MODELS["base.en"])
    folder.mkdir(parents=True)
    for f in WHISPER_MODELS["base.en"].files:
        (folder / f.name).write_bytes(b"not the model")
    voice = service(tmp_path)
    assert voice.can_listen()
    with pytest.raises(VoiceError) as refused:
        voice.transcribe(SECOND)
    assert refused.value.code == "voice_changed"


def test_one_transcription_at_a_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_install(tmp_path, WHISPER_MODELS["base.en"], monkeypatch)
    whisper = FakeWhisper()
    whisper.gate = threading.Event()
    voice = service(tmp_path, whisper)
    first = threading.Thread(target=voice.transcribe, args=(SECOND,))
    first.start()
    while not whisper.calls:
        threading.Event().wait(0.01)
    with pytest.raises(VoiceError) as refused:
        voice.transcribe(SECOND)
    assert refused.value.code == "busy"
    whisper.gate.set()
    first.join()
    assert voice.transcribe(SECOND).text == "Hello there."


def test_speaks_a_wav(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_install(tmp_path, PIPER_VOICE, monkeypatch)
    wav = service(tmp_path).speak("Done.")
    assert wav[:4] == b"RIFF"
    assert wav[8:12] == b"WAVE"


@pytest.mark.parametrize(
    ("text", "code"),
    [("", "nothing_to_say"), ("\x00\n ", "nothing_to_say"), ("a" * 1001, "text_too_long")],
)
def test_speak_refuses_empty_or_long_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str, code: str
) -> None:
    fake_install(tmp_path, PIPER_VOICE, monkeypatch)
    with pytest.raises(VoiceError) as refused:
        service(tmp_path).speak(text)
    assert refused.value.code == code


def test_the_emergency_stop_refuses_both(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_install(tmp_path, WHISPER_MODELS["base.en"], monkeypatch)
    fake_install(tmp_path, PIPER_VOICE, monkeypatch)
    voice = service(tmp_path, stopped=lambda: True)
    for call in (lambda: voice.transcribe(SECOND), lambda: voice.speak("Hi")):
        with pytest.raises(VoiceError) as refused:
            call()
        assert refused.value.code == "stopped"


def test_clean_text_keeps_words_and_drops_control_characters() -> None:
    assert clean_text("a\tb" + chr(0x200B) + "c\r\n" + chr(0x2028) + "d", 100) == "a b c d"
    assert clean_text("x" * 10, 4) == "xxxx"


def test_replies_use_the_calmer_speaking_style(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import piper_tts

    from syrion_runtime.voice import service

    used: list[object] = []

    class FakeVoice:
        config = SimpleNamespace(length_scale=1.0, noise_scale=0.667, noise_w_scale=0.333)

        def synthesize_wav(self, text: str, wav: object, syn_config: object = None) -> None:
            used.append(syn_config)

    monkeypatch.setattr(piper_tts.PiperVoice, "load", staticmethod(lambda *_, **__: FakeVoice()))
    service._Piper(tmp_path).speak("Hello there.", cast("wave.Wave_write", None))
    style = used[0]
    assert isinstance(style, piper_tts.SynthesisConfig)
    assert style.length_scale == pytest.approx(1.06)
    assert style.noise_scale == pytest.approx(0.667)
    assert style.noise_w_scale == pytest.approx(0.333 * 1.25)
    assert style.sentence_silence == pytest.approx(0.22)
