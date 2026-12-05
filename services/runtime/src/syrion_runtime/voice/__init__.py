"""Voice (ADR-0051): push-to-talk speech-to-text and spoken replies, on this PC only.

The browser records only while the owner holds or toggles the mic button, and sends 16 kHz mono
16-bit WAV to ``POST /api/voice/transcribe``. Silero VAD and faster-whisper turn it into text on the
processor, in memory: the audio is never written to disk, and nothing of it is kept once the
request ends. The text goes back to the composer, where the owner reads and edits it before
sending (T-22). Piper reads replies aloud through ``POST /api/voice/speak``.

The models are downloaded once by ``syrion voice setup``, pinned by revision and SHA-256; the
runtime itself never downloads anything for voice.
"""

from syrion_runtime.voice.audio import MAX_SECONDS, SAMPLE_RATE, AudioError, read_wav
from syrion_runtime.voice.models import PIPER_VOICE, WHISPER_MODELS, VoiceModel
from syrion_runtime.voice.service import SPEAK_CHARS, Transcript, VoiceError, VoiceService

__all__ = [
    "MAX_SECONDS",
    "PIPER_VOICE",
    "SAMPLE_RATE",
    "SPEAK_CHARS",
    "WHISPER_MODELS",
    "AudioError",
    "Transcript",
    "VoiceError",
    "VoiceModel",
    "VoiceService",
    "read_wav",
]
