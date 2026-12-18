"""Wake Syrion by voice (ADR-0058): "Syrion", said near the PC, opens Chat with Hands-free on.

Off by default. Turning it on needs a passkey on this PC's dashboard (or ``syrion voice wake on``
at the PC); turning it off needs only the session. While it is on, a thread in the runtime keeps
Windows' default microphone open and tells speech from silence by loudness, like Hands-free in the
browser. Only the first seconds of each bit of speech go to the speech-to-text model already used
by Talk, in memory, and only to look for "Syrion" at the start. Nothing is kept or logged but
lengths and timing, and the words are never written anywhere.

When "Syrion" is heard, Chat on this PC's dashboard opens in its own window (Chrome's or Edge's
app window, otherwise the default browser) and starts Hands-free as if it had heard the name
itself. A Chat page already open gets the wake instead, so no second window opens. The listener
is quiet during an emergency stop, while a Chat page's Hands-free is on (that page has the
microphone), while Syrion speaks or replies, and for a few seconds after each wake.
"""

from __future__ import annotations

import ctypes
import logging
import math
import re
import secrets
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

import numpy as np
from sqlalchemy import Connection, Engine, delete, insert, select

from syrion_runtime.audit.chain import append_event
from syrion_runtime.canonical import canonical_bytes, sha256_hex
from syrion_runtime.gateway.errors import ApprovalError
from syrion_runtime.storage.models import RuntimeMeta
from syrion_runtime.voice.audio import SAMPLE_RATE, Samples
from syrion_runtime.voice.service import VoiceError, VoiceService

logger = logging.getLogger(__name__)

KEY = "voice.wake"
ON_TYPE = "syrion.voice.wake_on"
OWNER = "owner"
ON_LASTS = 300.0  # seconds a passkey prompt to turn it on stays valid

BLOCK = 1600  # 0.1 s at 16 kHz
BLOCK_SECONDS = BLOCK / SAMPLE_RATE
WAKE_SECONDS = 3.0  # the start of each bit of speech that is checked for the name
PRE_ROLL = 3  # blocks kept from before speech started, so the first syllable isn't cut
QUIET_END = 0.5  # seconds of quiet that end a bit of speech
REST_AFTER_WAKE = 8.0  # seconds the listener ignores the room after a wake
PAGE_SEEN = 6.0  # a Chat page that asked within this many seconds is open
HAND_OFF = 10.0  # seconds a wake waits for that page to collect it
REREAD = 5.0  # seconds between reads of the switch, which the CLI may change

State = Literal["off", "listening", "paused", "unavailable"]


class WakeRefused(Exception):  # noqa: N818 - like AppRefused, a refusal not a fault
    """A refused change. ``code`` is safe to show and to log."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code
        self.detail = detail or code


# -- telling speech from silence and finding the name (the same rules as the dashboard's) --------

MIN_SPEECH = 0.015
ABOVE_NOISE = 3.0
KEEP_SPEAKING = 0.6
START_BLOCKS = 2
LONGEST_SPEECH = 20.0
# The browser boosts the microphone (automatic gain control); the runtime reads it raw, where a
# webcam's microphone puts ordinary speech at 0.01-0.03 and a quiet room near 0.0001. So the wake
# listener's floor is lower, and quiet speech is raised before it is turned into text.
WAKE_MIN_SPEECH = 0.003
LOUDEST_GAIN = 20.0
TARGET_PEAK = 0.5


class SpeechGate:
    """Speech or silence, block by block, by loudness against the room's noise level.

    A port of ``SpeechGate`` in apps/dashboard/src/lib/hands-free-core.ts; both are tested with the
    same cases.
    """

    def __init__(self, block_seconds: float, min_speech: float = MIN_SPEECH) -> None:
        self.block_seconds = block_seconds
        self.min_speech = min_speech
        self.noise = 0.003
        self._loud = 0
        self.speaking = False
        self.quiet = 0.0
        self._spoken = 0.0

    def push(self, level: float) -> tuple[bool, bool]:
        """(speech is going on, speech started with this block)."""
        threshold = max(self.min_speech, self.noise * ABOVE_NOISE)
        is_loud = level >= (threshold * KEEP_SPEAKING if self.speaking else threshold)
        if level < self.noise:
            self.noise = max(0.001, self.noise * 0.9 + level * 0.1)
        else:
            self.noise += (level - self.noise) * 0.002
        started = False
        if is_loud:
            self._loud += 1
            if not self.speaking and self._loud >= START_BLOCKS:
                self.speaking = True
                started = True
            if self.speaking:
                self.quiet = 0.0
                self._spoken += self.block_seconds
                if self._spoken >= LONGEST_SPEECH:
                    self.noise = max(self.noise, level)
                    self.speaking = False
                    self._loud = 0
                    self._spoken = 0.0
        else:
            self._loud = 0
            self.quiet += self.block_seconds
            if self.speaking and self.quiet >= 0.3:
                self.speaking = False
                self._spoken = 0.0
        return self.speaking, started

    def reset(self) -> None:
        self._loud = 0
        self.speaking = False
        self.quiet = 0.0
        self._spoken = 0.0


def louder(samples: Samples) -> Samples:
    """Quiet speech raised so its peak is ``TARGET_PEAK``, by at most ``LOUDEST_GAIN`` times."""
    peak = float(np.max(np.abs(samples))) if len(samples) else 0.0
    if peak <= 0.0 or peak >= TARGET_PEAK:
        return samples
    gain = min(TARGET_PEAK / peak, LOUDEST_GAIN)
    return (samples * gain).astype(np.float32)


def rms(samples: Samples) -> float:
    if len(samples) == 0:
        return 0.0
    return math.sqrt(float(np.mean(np.square(samples, dtype=np.float64))))


_WAKE = re.compile(
    r"^(?:s|c|sh|z)(?:y|i|e|ee|ea|ie|igh|ei|ai|eye)?r{1,2}(?:i|y|e|ee|ia|io|ie|ea|ya|yo|eo)"
    r"(?:a|o|u|e)?(?:n|nn|ne|nne)?$"
)
_HEARD_AS = frozenset({"seeyouagain", "seeyaagain", "cyouagain", "seeyouagin", "seeyourealon"})
_GREETING = frozenset({"hey", "hi", "ok", "okay", "oh"})


def _letters(word: str) -> str:
    return re.sub(r"[^a-z]", "", word.lower())


def wake_word(text: str) -> str | None:
    """What was said after "Syrion" at the start of ``text`` ("" for the name alone), or None.

    A port of ``wakeWord`` in apps/dashboard/src/lib/hands-free-core.ts.
    """
    words = text.split()
    first = 1 if len(words) > 1 and _letters(words[0]) in _GREETING else 0
    for count in range(min(4, len(words) - first), 0, -1):
        joined = "".join(_letters(w) for w in words[first : first + count])
        if joined and (_WAKE.match(joined) or joined in _HEARD_AS):
            rest = " ".join(words[first + count :])
            return re.sub(r"^[\s,.;:!?-]+", "", rest).strip()
    return None


# -- the microphone ----------------------------------------------------------------------------


class Microphone(Protocol):
    def read(self) -> Samples | None:
        """The next 0.1 s block, or None when none is ready yet."""
        ...


MicOpener = Callable[[], AbstractContextManager[Microphone]]


class MicrophoneError(Exception):
    pass


class _WaveFormat(ctypes.Structure):
    _fields_ = [
        ("wFormatTag", ctypes.c_ushort),
        ("nChannels", ctypes.c_ushort),
        ("nSamplesPerSec", ctypes.c_uint),
        ("nAvgBytesPerSec", ctypes.c_uint),
        ("nBlockAlign", ctypes.c_ushort),
        ("wBitsPerSample", ctypes.c_ushort),
        ("cbSize", ctypes.c_ushort),
    ]


class _WaveHeader(ctypes.Structure):
    _fields_ = [
        ("lpData", ctypes.c_void_p),
        ("dwBufferLength", ctypes.c_uint),
        ("dwBytesRecorded", ctypes.c_uint),
        ("dwUser", ctypes.c_size_t),
        ("dwFlags", ctypes.c_uint),
        ("dwLoops", ctypes.c_uint),
        ("lpNext", ctypes.c_void_p),
        ("reserved", ctypes.c_size_t),
    ]


_WAVE_MAPPER = 0xFFFFFFFF
_WHDR_DONE = 0x1
_BUFFERS = 8


class _WinMicrophone:
    """Windows' default microphone through winmm's waveIn, 16 kHz mono 16-bit, no dependency."""

    _winmm: Any
    _handle: ctypes.c_void_p
    _buffers: list[ctypes.Array[ctypes.c_char]]
    _headers: list[_WaveHeader]
    _next: int

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise MicrophoneError("the wake word works on Windows only")
        winmm = ctypes.WinDLL("winmm")
        self._winmm = winmm
        handle = ctypes.c_void_p
        header = ctypes.POINTER(_WaveHeader)
        winmm.waveInOpen.argtypes = [
            ctypes.POINTER(handle),
            ctypes.c_uint,
            ctypes.POINTER(_WaveFormat),
            ctypes.c_size_t,
            ctypes.c_size_t,
            ctypes.c_uint,
        ]
        for name in ("waveInPrepareHeader", "waveInUnprepareHeader", "waveInAddBuffer"):
            getattr(winmm, name).argtypes = [handle, header, ctypes.c_uint]
        for name in ("waveInStart", "waveInReset", "waveInClose"):
            getattr(winmm, name).argtypes = [handle]
        for name in (
            "waveInOpen",
            "waveInPrepareHeader",
            "waveInUnprepareHeader",
            "waveInAddBuffer",
            "waveInStart",
            "waveInReset",
            "waveInClose",
        ):
            getattr(winmm, name).restype = ctypes.c_uint
        self._handle = handle()
        self._buffers = [ctypes.create_string_buffer(BLOCK * 2) for _ in range(_BUFFERS)]
        self._headers = [_WaveHeader() for _ in range(_BUFFERS)]
        self._next = 0

    def _check(self, result: int, call: str) -> None:
        if result != 0:
            raise MicrophoneError(f"{call} failed ({result})")

    def open(self) -> None:
        fmt = _WaveFormat(1, 1, SAMPLE_RATE, SAMPLE_RATE * 2, 2, 16, 0)
        self._check(
            self._winmm.waveInOpen(ctypes.byref(self._handle), _WAVE_MAPPER, fmt, 0, 0, 0),
            "waveInOpen",
        )
        size = ctypes.sizeof(_WaveHeader)
        for buffer, header in zip(self._buffers, self._headers, strict=True):
            header.lpData = ctypes.cast(buffer, ctypes.c_void_p)
            header.dwBufferLength = BLOCK * 2
            self._check(
                self._winmm.waveInPrepareHeader(self._handle, header, size), "waveInPrepareHeader"
            )
            self._check(self._winmm.waveInAddBuffer(self._handle, header, size), "waveInAddBuffer")
        self._check(self._winmm.waveInStart(self._handle), "waveInStart")

    def read(self) -> Samples | None:
        header = self._headers[self._next]
        if not header.dwFlags & _WHDR_DONE:
            return None
        raw = ctypes.string_at(header.lpData, header.dwBytesRecorded)
        header.dwFlags &= ~_WHDR_DONE
        self._check(
            self._winmm.waveInAddBuffer(self._handle, header, ctypes.sizeof(_WaveHeader)),
            "waveInAddBuffer",
        )
        self._next = (self._next + 1) % _BUFFERS
        return np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0

    def close(self) -> None:
        if not self._handle:
            return
        self._winmm.waveInReset(self._handle)
        size = ctypes.sizeof(_WaveHeader)
        for header in self._headers:
            self._winmm.waveInUnprepareHeader(self._handle, header, size)
        self._winmm.waveInClose(self._handle)
        self._handle = ctypes.c_void_p()


@contextmanager
def windows_microphone() -> Iterator[Microphone]:
    if sys.platform != "win32":
        raise MicrophoneError("the wake word works on Windows only")
    mic = _WinMicrophone()
    try:
        mic.open()
        yield mic
    finally:
        mic.close()


# -- opening Chat --------------------------------------------------------------------------------


def open_app_window(url: str, browsers: dict[str, str], preferred: str) -> None:
    """``url`` in Chrome's or Edge's app window (no tabs or address bar), else the default."""
    for browser in (preferred, "chrome", "edge"):
        program = browsers.get(browser)
        if program is not None and browser in ("chrome", "edge"):
            subprocess.Popen(  # noqa: S603 - an installed browser and the PC's own dashboard
                [program, f"--app={url}"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
            )
            return
    import webbrowser

    webbrowser.open(url)


# -- the listener ------------------------------------------------------------------------------


class AssertionVerifier(Protocol):
    def verify_approval(self, connection: Connection, bundle: str, credential: object) -> str: ...


def on_challenge(nonce: str) -> str:
    """The hash a passkey signs to turn the wake word on, once."""
    return sha256_hex(canonical_bytes({"type": ON_TYPE, "version": 1, "nonce": nonce}))


def _now() -> datetime:
    return datetime.now(UTC)


class WakeListener:
    def __init__(
        self,
        engine: Engine,
        voice: VoiceService,
        *,
        open_chat: Callable[[], None],
        microphone: MicOpener = windows_microphone,
        stopped: Callable[[], bool] = lambda: False,
        busy: Callable[[], bool] = lambda: False,
        available: Callable[[], bool] = lambda: sys.platform == "win32",
        monotonic: Callable[[], float] = time.monotonic,
        clock: Callable[[], datetime] = _now,
    ) -> None:
        self._engine = engine
        self._voice = voice
        self._open_chat = open_chat
        self._microphone = microphone
        self._stopped = stopped
        self._busy = busy
        self._available = available
        self._monotonic = monotonic
        self._clock = clock
        self._lock = threading.Lock()
        self._nonce: tuple[str, float] | None = None
        self._page_seen = -math.inf
        self._page_hands_free = -math.inf
        self._wake_for_page = -math.inf
        self._rest_until = -math.inf
        self._on = self._read()
        self.error: str | None = None
        self._gate = SpeechGate(BLOCK_SECONDS, WAKE_MIN_SPEECH)
        self._recent: list[Samples] = []
        self._speech: list[Samples] | None = None
        self._quit = threading.Event()
        self._thread: threading.Thread | None = None

    # -- the switch ------------------------------------------------------------------------------

    def _read(self) -> bool:
        with self._engine.connect() as connection:
            value = connection.execute(
                select(RuntimeMeta.value).where(RuntimeMeta.key == KEY)
            ).scalar_one_or_none()
        return value == "on"

    def _write(self, connection: Connection, on: bool, actor: str) -> None:
        connection.execute(delete(RuntimeMeta).where(RuntimeMeta.key == KEY))
        if on:
            connection.execute(insert(RuntimeMeta).values(key=KEY, value="on"))
        append_event(
            connection,
            ts=int(self._clock().timestamp()),
            type="voice.wake_on" if on else "voice.wake_off",
            actor=actor,
            data={},
        )
        self._on = on

    @property
    def on(self) -> bool:
        return self._on

    def turn_on(self) -> None:
        """``syrion voice wake on`` at the PC."""
        with self._engine.begin() as connection:
            self._write(connection, True, OWNER)

    def on_options(self) -> str:
        """The challenge the owner's passkey signs to turn it on."""
        if self._stopped():
            raise WakeRefused("stopped", "clear the emergency stop first")
        nonce = secrets.token_hex(16)
        with self._lock:
            self._nonce = (nonce, self._monotonic() + ON_LASTS)
        return on_challenge(nonce)

    def on_confirmed(self, credential: object, verifier: AssertionVerifier) -> None:
        if self._stopped():
            raise WakeRefused("stopped", "clear the emergency stop first")
        with self._lock:
            pending, self._nonce = self._nonce, None
        if pending is None or pending[1] <= self._monotonic():
            raise WakeRefused("no_challenge", "ask for a new passkey prompt")
        with self._engine.begin() as connection:
            try:
                actor = verifier.verify_approval(connection, on_challenge(pending[0]), credential)
            except ApprovalError as error:
                raise WakeRefused("verification_failed", error.detail) from None
            self._write(connection, True, actor)

    def turn_off(self, actor: str = OWNER) -> None:
        """Off at once: only takes the microphone away."""
        with self._engine.begin() as connection:
            self._write(connection, False, actor)

    # -- what the dashboard sees -----------------------------------------------------------------

    def state(self) -> State:
        if not self._on:
            return "off"
        if not self._available() or not self._voice.can_listen() or self.error is not None:
            return "unavailable"
        return "listening" if self._should_listen() else "paused"

    def poll(self, *, hands_free: bool) -> bool:
        """A Chat page on this PC asks every few seconds; True once when it should wake."""
        now = self._monotonic()
        with self._lock:
            self._page_seen = now
            if hands_free:
                self._page_hands_free = now
            woken = now - self._wake_for_page <= HAND_OFF
            self._wake_for_page = -math.inf
        return woken

    def _should_listen(self) -> bool:
        now = self._monotonic()
        return (
            self._on
            and not self._stopped()
            and now - self._page_hands_free > PAGE_SEEN
            and now >= self._rest_until
        )

    # -- hearing ---------------------------------------------------------------------------------

    def hear(self, block: Samples) -> None:
        """One 0.1 s block from the microphone."""
        if self._busy():
            # Syrion is speaking or replying: what the microphone hears now is not for her.
            self._gate.reset()
            self._recent.clear()
            self._speech = None
            return
        speaking, started = self._gate.push(rms(block))
        if self._speech is None:
            self._recent = [*self._recent[-(PRE_ROLL - 1) :], block]
            if started:
                self._speech = list(self._recent)
            return
        self._speech.append(block)
        heard = len(self._speech) * BLOCK_SECONDS
        if heard >= WAKE_SECONDS or (not speaking and self._gate.quiet >= QUIET_END):
            speech, self._speech = self._speech, None
            self._recent.clear()
            self._check(np.concatenate(speech))

    def _check(self, samples: Samples) -> None:
        try:
            text = self._voice.transcribe(louder(samples)).text
        except VoiceError as error:
            logger.info("wake: speech not checked (%s)", error.code)
            return
        if wake_word(text) is None:
            return
        self._gate.reset()
        now = self._monotonic()
        self._rest_until = now + REST_AFTER_WAKE
        with self._lock:
            page_open = now - self._page_seen <= PAGE_SEEN
            if page_open:
                self._wake_for_page = now
        if page_open:
            logger.info("wake: heard; the open Chat page starts Hands-free")
            return
        logger.info("wake: heard; opening Chat")
        try:
            self._open_chat()
        except Exception as error:  # noqa: BLE001 - reported by type, the listener keeps going
            logger.warning("wake: couldn't open Chat: %s", type(error).__name__)

    # -- running ---------------------------------------------------------------------------------

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="syrion-wake", daemon=True)
            self._thread.start()

    def close(self) -> None:
        self._quit.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def _ready(self) -> bool:
        return self._should_listen() and self._available() and self._voice.can_listen()

    def refresh(self) -> None:
        """Read the switch again: ``syrion voice wake`` may have changed it at the PC."""
        try:
            self._on = self._read()
        except Exception as error:  # noqa: BLE001 - keep the last known state
            logger.warning("wake: couldn't read the switch: %s", type(error).__name__)

    def _loop(self) -> None:
        failures = 0
        checked = -math.inf
        while not self._quit.is_set():
            if self._monotonic() - checked >= REREAD:
                self.refresh()
                checked = self._monotonic()
            if not self._ready():
                self._quit.wait(0.5)
                continue
            try:
                with self._microphone() as mic:
                    self.error = None
                    failures = 0
                    logger.info("wake: listening")
                    self._listen(mic)
                    logger.info("wake: microphone closed")
            except Exception as error:  # noqa: BLE001 - no microphone, or it went away
                failures += 1
                self.error = type(error).__name__
                logger.warning("wake: microphone failed: %s", self.error)
            self._gate.reset()
            self._recent.clear()
            self._speech = None
            # Try again after a while: a headset may be plugged back in.
            if failures:
                self._quit.wait(min(60.0, 5.0 * failures))
                self.error = None

    def _listen(self, mic: Microphone) -> None:
        checked = self._monotonic()
        while not self._quit.is_set() and self._ready():
            if self._monotonic() - checked >= REREAD:
                self.refresh()
                checked = self._monotonic()
            block = mic.read()
            if block is None:
                self._quit.wait(0.02)
                continue
            self.hear(block)
