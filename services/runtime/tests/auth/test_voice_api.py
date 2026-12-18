"""Voice routes (ADR-0051): a session, our own Origin, strict limits, nothing kept."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from syrion_runtime.api.app import create_app
from syrion_runtime.gateway.stop import EmergencyStops
from syrion_runtime.settings import Settings
from syrion_runtime.voice import PIPER_VOICE, WHISPER_MODELS, VoiceService
from tests.voice.test_audio import wav_bytes
from tests.voice.test_service import FakePiper, FakeWhisper, fake_install

from .authenticator import SoftAuthenticator
from .test_api import BASE, _enroll, _login

ORIGIN = {"origin": BASE}
WAV = {"origin": BASE, "content-type": "audio/wav"}


@pytest.fixture
def api(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings), base_url=BASE) as client:
        yield client


@pytest.fixture
def signed_in(api: TestClient) -> TestClient:
    device = SoftAuthenticator()
    _enroll(api, device)
    assert _login(api, device).status_code == 200
    return api


@pytest.fixture
def whisper(
    signed_in: TestClient, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> FakeWhisper:
    fake_install(settings.data_dir, WHISPER_MODELS["base.en"], monkeypatch)
    fake_install(settings.data_dir, PIPER_VOICE, monkeypatch)
    fake = FakeWhisper()
    state = signed_in.app.state  # type: ignore[attr-defined]
    state.voice = VoiceService(
        settings.data_dir,
        transcriber=lambda _: fake,
        speaker=lambda _: FakePiper(),
        stopped=lambda: state.stops.status() is not None,
    )
    return fake


def test_every_route_needs_a_session(api: TestClient) -> None:
    assert api.get("/api/voice").status_code == 401
    assert api.post("/api/voice/transcribe", content=wav_bytes(), headers=WAV).status_code == 401
    assert api.post("/api/voice/speak", json={"text": "Hi"}, headers=ORIGIN).status_code == 401


def test_status_before_setup(signed_in: TestClient) -> None:
    assert signed_in.get("/api/voice").json() == {
        "listen": False,
        "speak": False,
        "model": "base.en",
        "max_seconds": 60,
        "speak_chars": 1000,
    }
    refused = signed_in.post("/api/voice/transcribe", content=wav_bytes(), headers=WAV)
    assert (refused.status_code, refused.json()) == (409, {"error": "voice_not_installed"})


def test_transcribes_and_keeps_nothing(
    signed_in: TestClient, whisper: FakeWhisper, settings: Settings
) -> None:
    assert signed_in.get("/api/voice").json()["listen"] is True
    before = sorted(settings.data_dir.rglob("*"))
    response = signed_in.post("/api/voice/transcribe", content=wav_bytes(2.0), headers=WAV)
    assert response.status_code == 200, response.text
    assert response.json() == {"text": "Hello there.", "seconds": 2.0}
    assert len(whisper.calls[0]) == 32_000
    # No audio file anywhere in the data directory; the database may have changed, nothing else.
    after = sorted(settings.data_dir.rglob("*"))
    assert [p for p in after if p not in before and not p.name.startswith("syrion.db")] == []


@pytest.mark.parametrize(
    ("headers", "body", "status", "code"),
    [
        ({"origin": "http://evil.example", "content-type": "audio/wav"}, wav_bytes(), 403, None),
        ({"content-type": "audio/wav"}, wav_bytes(), 403, "invalid_origin"),
        ({"origin": BASE, "content-type": "audio/webm"}, wav_bytes(), 400, "audio_format"),
        (WAV, wav_bytes(rate=48_000), 400, "audio_format"),
        (WAV, wav_bytes(0.1), 400, "audio_too_short"),
        (WAV, wav_bytes(61), 413, "audio_too_long"),
        (WAV, b"RIFF" + b"\x00" * 3_000_000, 413, "audio_too_long"),
    ],
)
def test_transcribe_refuses(
    signed_in: TestClient,
    whisper: FakeWhisper,
    headers: dict[str, str],
    body: bytes,
    status: int,
    code: str | None,
) -> None:
    response = signed_in.post("/api/voice/transcribe", content=body, headers=headers)
    assert response.status_code == status
    if code is not None:
        assert response.json() == {"error": code}
    assert whisper.calls == []


def test_speaks_with_no_cache(signed_in: TestClient, whisper: FakeWhisper) -> None:
    response = signed_in.post("/api/voice/speak", json={"text": "Done."}, headers=ORIGIN)
    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/wav"
    assert response.headers["cache-control"] == "no-store"
    assert response.content[:4] == b"RIFF"


@pytest.mark.parametrize(
    ("body", "headers", "status"),
    [
        ({"text": "a" * 1001}, ORIGIN, 422),
        ({"text": ""}, ORIGIN, 422),
        ({"text": "Hi", "voice": "other"}, ORIGIN, 422),
        ({"text": "Hi"}, {"origin": "http://evil.example"}, 403),
    ],
)
def test_speak_refuses(
    signed_in: TestClient,
    whisper: FakeWhisper,
    body: dict[str, str],
    headers: dict[str, str],
    status: int,
) -> None:
    assert signed_in.post("/api/voice/speak", json=body, headers=headers).status_code == status


def test_the_emergency_stop_refuses_voice(signed_in: TestClient, whisper: FakeWhisper) -> None:
    stops: EmergencyStops = signed_in.app.state.stops  # type: ignore[attr-defined]
    stops.engage("cli", "test")
    response = signed_in.post("/api/voice/transcribe", content=wav_bytes(), headers=WAV)
    assert (response.status_code, response.json()) == (409, {"error": "stopped"})
    response = signed_in.post("/api/voice/speak", json={"text": "Hi"}, headers=ORIGIN)
    assert (response.status_code, response.json()) == (409, {"error": "stopped"})


def test_pages_may_use_the_microphone_but_no_other_device(signed_in: TestClient) -> None:
    policy = signed_in.get("/api/health").headers["permissions-policy"]
    assert "microphone=(self)" in policy
    assert "camera=()" in policy
    assert "geolocation=()" in policy


def test_no_voice_route_through_the_relay(tmp_path: Path) -> None:
    # A phone has its own sealed voice requests (ADR-0059), never the PC's HTTP routes.
    from syrion_runtime.relay_client import dispatch

    assert "/api/voice" not in Path(dispatch.__file__).read_text(encoding="utf-8")
    voice = {name for name in dispatch.Dispatcher._HANDLERS if "voice" in name}
    assert voice == {"voice.status", "voice.hear", "voice.speak", "voice.part"}
