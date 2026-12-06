"""Speech-to-text and text-to-speech, one request at a time each, in memory only.

The models load on first use from the folders ``syrion voice setup`` filled, after their hashes
are checked, and stay loaded. Neither the audio nor the transcript is logged or stored: the
transcript goes back to the browser, where the owner reviews it like typed text (T-22).
"""

from __future__ import annotations

import io
import logging
import os
import threading
import time
import unicodedata
import wave
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from syrion_runtime.voice.audio import SAMPLE_RATE, Samples
from syrion_runtime.voice.models import (
    PIPER_VOICE,
    WHISPER_MODELS,
    ModelError,
    VoiceModel,
    installed,
    verify,
)

logger = logging.getLogger(__name__)

SPEAK_CHARS = 1000  # one request; the dashboard reads a long reply in pieces
TRANSCRIPT_CHARS = 4000


class VoiceError(Exception):
    """A refused voice request. ``code`` is safe to show and to log."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class Transcript:
    text: str  # empty when no speech was heard
    seconds: float  # the recording's length


class Transcriber(Protocol):
    def transcribe(self, samples: Samples) -> Iterable[str]: ...


class Speaker(Protocol):
    def speak(self, text: str, wav: wave.Wave_write) -> None: ...


class _Whisper:
    def __init__(self, folder: Path) -> None:
        from faster_whisper import WhisperModel

        threads = min(8, max(1, (os.cpu_count() or 2) // 2))
        self._model = WhisperModel(
            str(folder),
            device="cpu",
            compute_type="int8",
            cpu_threads=threads,
            local_files_only=True,
        )

    def transcribe(self, samples: Samples) -> Iterable[str]:
        segments, _ = self._model.transcribe(
            samples, language="en", vad_filter=True, condition_on_previous_text=False
        )
        return (segment.text for segment in segments)


# A calmer, less even delivery than Piper's defaults: about 6% slower, a little more variety in
# the length of each sound, and a short pause between sentences.
PACE = 1.06
RHYTHM = 1.25
SENTENCE_PAUSE = 0.22  # seconds


class _Piper:
    def __init__(self, folder: Path) -> None:
        from piper_tts import PiperVoice, SynthesisConfig

        self._voice = PiperVoice.load(folder / "voice.onnx", config_path=folder / "voice.onnx.json")
        config = self._voice.config
        self._style = SynthesisConfig(
            length_scale=(config.length_scale or 1.0) * PACE,
            noise_scale=config.noise_scale,
            noise_w_scale=min(1.0, (config.noise_w_scale or 0.8) * RHYTHM),
            sentence_silence=SENTENCE_PAUSE,
        )

    def speak(self, text: str, wav: wave.Wave_write) -> None:
        self._voice.synthesize_wav(text, wav, syn_config=self._style)


def _whisper_factory(folder: Path) -> Transcriber:
    return _Whisper(folder)


def _piper_factory(folder: Path) -> Speaker:
    return _Piper(folder)


def clean_text(text: str, limit: int) -> str:
    """Printable text only: no control or format characters, spaces collapsed, at most ``limit``."""
    kept = "".join(" " if unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") else c for c in text)
    return " ".join(kept.split())[:limit]


class VoiceService:
    def __init__(
        self,
        data_dir: Path,
        whisper: str = "base.en",
        *,
        transcriber: Callable[[Path], Transcriber] = _whisper_factory,
        speaker: Callable[[Path], Speaker] = _piper_factory,
        stopped: Callable[[], bool] = lambda: False,
    ) -> None:
        self._data_dir = data_dir
        self._whisper = WHISPER_MODELS[whisper]
        self.whisper_name = whisper
        self._make_transcriber = transcriber
        self._make_speaker = speaker
        self._stopped = stopped
        self._transcriber: Transcriber | None = None
        self._speaker: Speaker | None = None
        self._listen_lock = threading.Lock()
        self._speak_lock = threading.Lock()

    def can_listen(self) -> bool:
        return installed(self._data_dir, self._whisper)

    def can_speak(self) -> bool:
        return installed(self._data_dir, PIPER_VOICE)

    def transcribe(self, samples: Samples) -> Transcript:
        if self._stopped():
            raise VoiceError("stopped")
        if not self._listen_lock.acquire(blocking=False):
            raise VoiceError("busy")
        try:
            if self._transcriber is None:
                self._transcriber = self._make_transcriber(self._load(self._whisper))
            started = time.monotonic()
            text = clean_text(" ".join(self._transcriber.transcribe(samples)), TRANSCRIPT_CHARS)
            seconds = len(samples) / SAMPLE_RATE
            # Lengths and timing only, never the words.
            logger.info(
                "voice: %.1f s of audio transcribed in %.1f s",
                seconds,
                time.monotonic() - started,
            )
            return Transcript(text=text, seconds=round(seconds, 1))
        finally:
            self._listen_lock.release()

    def speak(self, text: str) -> bytes:
        if self._stopped():
            raise VoiceError("stopped")
        cleaned = clean_text(text, SPEAK_CHARS + 1)
        if not cleaned:
            raise VoiceError("nothing_to_say")
        if len(cleaned) > SPEAK_CHARS:
            raise VoiceError("text_too_long")
        if not self._speak_lock.acquire(blocking=False):
            raise VoiceError("busy")
        try:
            if self._speaker is None:
                self._speaker = self._make_speaker(self._load(PIPER_VOICE))
            buffer = io.BytesIO()
            with wave.open(buffer, "wb") as wav:
                self._speaker.speak(cleaned, wav)
            return buffer.getvalue()
        finally:
            self._speak_lock.release()

    def _load(self, model: VoiceModel) -> Path:
        try:
            return verify(self._data_dir, model)
        except ModelError as error:
            if error.code == "hash_mismatch":
                logger.warning("voice: %s; run `syrion voice setup` again", error)
            raise VoiceError(
                "voice_changed" if error.code == "hash_mismatch" else "voice_not_installed"
            ) from error
