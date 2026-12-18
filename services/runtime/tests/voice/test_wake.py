"""Wake Syrion by voice (ADR-0058): the switch, hearing the name, handing off and staying quiet."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import pytest
from sqlalchemy import Engine

from syrion_runtime.audit.chain import iter_events
from syrion_runtime.cli import EXIT_OK, main
from syrion_runtime.storage.database import create_db_engine, upgrade_to_head
from syrion_runtime.voice.audio import Samples
from syrion_runtime.voice.service import Transcript, VoiceError
from syrion_runtime.voice.wake import (
    BLOCK,
    BLOCK_SECONDS,
    SpeechGate,
    WakeListener,
    WakeRefused,
    louder,
    on_challenge,
    rms,
    wake_word,
)


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    url = f"sqlite:///{(tmp_path / 'syrion.db').as_posix()}"
    upgrade_to_head(url)
    engine = create_db_engine(url)
    yield engine
    engine.dispose()


class FakeVoice:
    def __init__(self, text: str = "Syrion") -> None:
        self.text = text
        self.heard: list[float] = []
        self.peaks: list[float] = []
        self.listen = True
        self.error: str | None = None

    def can_listen(self) -> bool:
        return self.listen

    def transcribe(self, samples: Samples) -> Transcript:
        if self.error is not None:
            raise VoiceError(self.error)
        self.heard.append(len(samples) / 16_000)
        self.peaks.append(float(np.max(np.abs(samples))))
        return Transcript(text=self.text, seconds=len(samples) / 16_000)


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


class Verifier:
    def __init__(self, ok: bool = True) -> None:
        self.ok = ok
        self.bundles: list[str] = []

    def verify_approval(self, connection: object, bundle: str, credential: object) -> str:
        from syrion_runtime.gateway.errors import ApprovalError

        self.bundles.append(bundle)
        if not self.ok:
            raise ApprovalError("verification_failed", "no")
        return "passkey:1"


def _quiet() -> Samples:
    return np.full(BLOCK, 0.001, dtype=np.float32)


def _loud() -> Samples:
    return (np.sin(np.arange(BLOCK) / 3) * 0.3).astype(np.float32)


def _say(listener: WakeListener, seconds: float = 0.8, after: float = 0.8) -> None:
    for _ in range(10):
        listener.hear(_quiet())
    for _ in range(round(seconds / BLOCK_SECONDS)):
        listener.hear(_loud())
    for _ in range(round(after / BLOCK_SECONDS)):
        listener.hear(_quiet())


def _listener(
    engine: Engine,
    voice: FakeVoice,
    opened: list[int],
    clock: Clock | None = None,
    **kwargs: object,
) -> WakeListener:
    return WakeListener(
        engine,
        voice,  # type: ignore[arg-type]
        open_chat=lambda: opened.append(1),
        monotonic=clock or Clock(),
        available=lambda: True,
        **kwargs,  # type: ignore[arg-type]
    )


# -- the name ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "rest"),
    [
        ("Syrian, what time is it?", "what time is it?"),
        ("Siri.", ""),
        ("Syrion", ""),
        ("Si Rionne, what's on today?", "what's on today?"),
        ("Siri on, what's on today?", "what's on today?"),
        ("Hey Syrion, open my tasks", "open my tasks"),
        ("  serion   ", ""),
        ("See you again, what time is it?", "what time is it?"),
        ("See you real on, what's next?", "what's next?"),
    ],
)
def test_the_name_at_the_start_wakes_her(text: str, rest: str) -> None:
    """The same cases as the dashboard's hands-free.unit.spec.ts."""
    assert wake_word(text) == rest


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Okay, so what were we talking about?",
        "The Syrian news today.",
        "Sorry, I was busy.",
        "Sir, your table is ready.",
        "Series three starts tonight.",
        "Sierra Leone",
        "Hey",
        "See you tomorrow.",
    ],
)
def test_ordinary_words_do_not(text: str) -> None:
    assert wake_word(text) is None


def test_the_gate_tells_speech_from_silence() -> None:
    gate = SpeechGate(0.1)
    for _ in range(10):
        assert gate.push(0.002) == (False, False)
    assert gate.push(0.1) == (False, False)
    assert gate.push(0.1) == (True, True)
    assert gate.push(0.08) == (True, False)
    assert rms(np.array([0.5, -0.5], dtype=np.float32)) == pytest.approx(0.5)


# -- the switch -------------------------------------------------------------------------------


def test_it_is_off_until_turned_on_with_a_passkey(engine: Engine) -> None:
    listener = _listener(engine, FakeVoice(), [])
    assert not listener.on
    assert listener.state() == "off"
    challenge = listener.on_options()
    verifier = Verifier()
    listener.on_confirmed({"id": "x"}, verifier)
    assert verifier.bundles == [challenge]
    assert listener.on
    assert listener.state() == "listening"
    # Kept across restarts.
    assert _listener(engine, FakeVoice(), []).on
    listener.turn_off("session")
    assert not _listener(engine, FakeVoice(), []).on
    with engine.connect() as connection:
        events = [(e.type, e.actor) for e in iter_events(connection)]
    assert ("voice.wake_on", "passkey:1") in events
    assert ("voice.wake_off", "session") in events


def test_each_prompt_works_once_and_not_for_long(engine: Engine) -> None:
    clock = Clock()
    listener = _listener(engine, FakeVoice(), [], clock)
    with pytest.raises(WakeRefused) as refused:
        listener.on_confirmed({}, Verifier())
    assert refused.value.code == "no_challenge"
    listener.on_options()
    clock.now += 301
    with pytest.raises(WakeRefused) as refused:
        listener.on_confirmed({}, Verifier())
    assert refused.value.code == "no_challenge"
    listener.on_options()
    with pytest.raises(WakeRefused) as refused:
        listener.on_confirmed({}, Verifier(ok=False))
    assert refused.value.code == "verification_failed"
    assert not listener.on


def test_it_cannot_be_turned_on_during_a_stop(engine: Engine) -> None:
    listener = _listener(engine, FakeVoice(), [], stopped=lambda: True)
    with pytest.raises(WakeRefused) as refused:
        listener.on_options()
    assert refused.value.code == "stopped"


def test_the_challenge_names_the_nonce() -> None:
    assert on_challenge("a") != on_challenge("b")


# -- hearing ----------------------------------------------------------------------------------


def test_the_name_opens_chat(engine: Engine) -> None:
    voice = FakeVoice("Syrion.")
    opened: list[int] = []
    listener = _listener(engine, voice, opened)
    listener.turn_on()
    _say(listener)
    assert opened == [1]
    # Only the speech went to speech-to-text, with a little from just before it.
    assert voice.heard
    assert voice.heard[0] < 1.5


def test_other_speech_opens_nothing(engine: Engine) -> None:
    voice = FakeVoice("Pass me the salt")
    opened: list[int] = []
    listener = _listener(engine, voice, opened)
    listener.turn_on()
    _say(listener)
    assert opened == []
    assert len(voice.heard) == 1


def test_only_the_first_seconds_are_checked(engine: Engine) -> None:
    voice = FakeVoice("Pass me the salt")
    listener = _listener(engine, voice, [])
    listener.turn_on()
    _say(listener, seconds=8)
    assert voice.heard[0] <= 3.0 + 1e-6


def test_nothing_is_checked_while_syrion_is_busy(engine: Engine) -> None:
    voice = FakeVoice()
    opened: list[int] = []
    listener = _listener(engine, voice, opened, busy=lambda: True)
    listener.turn_on()
    _say(listener)
    assert voice.heard == []
    assert opened == []


def test_a_busy_model_is_not_a_failure(engine: Engine) -> None:
    voice = FakeVoice()
    voice.error = "busy"
    opened: list[int] = []
    listener = _listener(engine, voice, opened)
    listener.turn_on()
    _say(listener)
    assert opened == []


def test_an_open_chat_page_gets_the_wake_instead_of_a_new_window(engine: Engine) -> None:
    clock = Clock()
    opened: list[int] = []
    listener = _listener(engine, FakeVoice(), opened, clock)
    listener.turn_on()
    assert listener.poll(hands_free=False) is False
    _say(listener)
    assert opened == []
    assert listener.poll(hands_free=False) is True
    assert listener.poll(hands_free=False) is False  # once


def test_a_closed_page_is_not_waited_for(engine: Engine) -> None:
    clock = Clock()
    opened: list[int] = []
    listener = _listener(engine, FakeVoice(), opened, clock)
    listener.turn_on()
    listener.poll(hands_free=False)
    clock.now += 7
    _say(listener)
    assert opened == [1]


def test_quiet_while_a_page_has_hands_free_and_after_a_wake(engine: Engine) -> None:
    clock = Clock()
    listener = _listener(engine, FakeVoice(), [], clock)
    listener.turn_on()
    assert listener.state() == "listening"
    listener.poll(hands_free=True)
    assert listener.state() == "paused"
    clock.now += 7
    assert listener.state() == "listening"
    _say(listener)
    assert listener.state() == "paused"  # resting after the wake
    clock.now += 9
    assert listener.state() == "listening"


def test_quiet_during_a_stop_and_unavailable_without_the_model(engine: Engine) -> None:
    stopped = [True]
    voice = FakeVoice()
    listener = _listener(engine, voice, [], stopped=lambda: stopped[0])
    listener.turn_on()
    assert listener.state() == "paused"
    stopped[0] = False
    voice.listen = False
    assert listener.state() == "unavailable"


def test_the_thread_opens_and_closes_the_microphone(engine: Engine) -> None:
    import threading

    opened = threading.Event()
    released = threading.Event()
    blocks = [_quiet() for _ in range(10)] + [_loud() for _ in range(8)] + [_quiet()] * 8

    class Mic:
        def read(self) -> Samples | None:
            return blocks.pop(0) if blocks else None

    @contextmanager
    def microphone() -> Iterator[Mic]:
        try:
            yield Mic()
        finally:
            released.set()

    listener = WakeListener(
        engine,
        FakeVoice(),  # type: ignore[arg-type]
        open_chat=opened.set,
        microphone=microphone,
        available=lambda: True,
    )
    listener.turn_on()
    listener.start()
    try:
        assert opened.wait(5)
        # After the wake it rests, so the microphone is released for the Chat page.
        assert released.wait(5)
    finally:
        listener.close()


def test_the_cli_turns_it_on_and_off(
    engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from syrion_runtime.settings import get_settings

    monkeypatch.setenv("SYRION_DATA_DIR", str(tmp_path))
    get_settings.cache_clear()
    try:
        assert main(["voice", "wake", "on"]) == EXIT_OK
        assert _listener(engine, FakeVoice(), []).on
        assert main(["voice", "wake", "status"]) == EXIT_OK
        assert main(["voice", "wake", "off"]) == EXIT_OK
        assert not _listener(engine, FakeVoice(), []).on
    finally:
        get_settings.cache_clear()


def test_a_webcam_microphone_s_quiet_speech_wakes_her(engine: Engine) -> None:
    # Measured on the owner's webcam microphone: a still room near 0.0001, "Syrion" at 0.01-0.025.
    voice, opened = FakeVoice(), []
    listener = _listener(engine, voice, opened)
    listener.turn_on()
    room = np.full(BLOCK, 0.0001, dtype=np.float32)
    speech = (np.sin(np.arange(BLOCK) / 3) * 0.013).astype(np.float32)  # rms about 0.009
    for block in [room] * 20 + [speech] * 6 + [room] * 8:
        listener.hear(block)
    assert opened == [1]
    # It was raised before being turned into text.
    assert voice.peaks
    assert voice.peaks[0] == pytest.approx(0.26, abs=0.01)


def test_the_room_alone_wakes_nothing(engine: Engine) -> None:
    voice, opened = FakeVoice(), []
    listener = _listener(engine, voice, opened)
    listener.turn_on()
    rng = np.random.default_rng(0)
    for _ in range(100):
        listener.hear((rng.standard_normal(BLOCK) * 0.0008).astype(np.float32))
    assert voice.heard == []
    assert opened == []


def test_quiet_speech_is_raised_and_loud_speech_left_alone() -> None:
    quiet = np.array([0.0, 0.05, -0.1], dtype=np.float32)
    assert float(np.max(np.abs(louder(quiet)))) == pytest.approx(0.5)
    faint = np.array([0.0, 0.001], dtype=np.float32)
    assert float(np.max(np.abs(louder(faint)))) == pytest.approx(0.02)  # at most 20 times
    loud = np.array([0.0, 0.8], dtype=np.float32)
    assert louder(loud) is loud
    silent = np.zeros(4, dtype=np.float32)
    assert louder(silent) is silent
