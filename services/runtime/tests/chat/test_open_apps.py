"""Chat opens a listed app when the owner's message is "open X" (ADR-0056)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from syrion_runtime.api.chat import APP_MODEL
from syrion_runtime.chat import ChatStore
from syrion_runtime.tools.apps import AppsStore
from tests.chat.test_chat_api import (
    ORIGIN,
    WS,
    FakeOllama,
    _send,
    _text,
    _until_done,
    reply,
    signed_in,
)

__all__ = ["signed_in"]


class Launcher:
    def __init__(self) -> None:
        self.opened: list[str] = []

    def __call__(self, _program: str | None, target: str) -> None:
        self.opened.append(target)


@pytest.fixture
def launcher(signed_in: TestClient, tmp_path: Path) -> Launcher:
    program = tmp_path / "Code.exe"
    program.write_bytes(b"MZ")
    launch = Launcher()
    state = signed_in.app.state  # type: ignore[attr-defined]
    state.apps = AppsStore(state.engine, launch=launch)
    state.apps.add("VS Code", str(program))
    return launch


def _store(api: TestClient) -> ChatStore:
    store: ChatStore = api.app.state.chat  # type: ignore[attr-defined]
    return store


def test_open_opens_at_once_without_a_model(
    signed_in: TestClient, ollama: FakeOllama, launcher: Launcher
) -> None:
    with signed_in.websocket_connect(WS, headers=ORIGIN) as ws:
        _send(ws, "Syrion, open VS Code")
        frames = _until_done(ws)
    started, *_, done = frames
    assert started["model"] == APP_MODEL
    assert started["sources"] == []
    assert _text(frames) == "Opening VS Code."
    assert done["status"] == "complete"
    assert len(launcher.opened) == 1
    assert ollama.bodies == []  # no model saw it
    _, messages = _store(signed_in).get(started["conversation_id"])
    assert [(m.role, m.content, m.model) for m in messages] == [
        ("user", "Syrion, open VS Code", None),
        ("assistant", "Opening VS Code.", APP_MODEL),
    ]


def test_an_app_not_listed_is_answered_not_opened(
    signed_in: TestClient, ollama: FakeOllama, launcher: Launcher
) -> None:
    with signed_in.websocket_connect(WS, headers=ORIGIN) as ws:
        _send(ws, "open Spotify")
        frames = _until_done(ws)
    assert "isn't on your apps list" in _text(frames)
    assert launcher.opened == []
    assert ollama.bodies == []


def test_other_messages_go_to_the_model(
    signed_in: TestClient, ollama: FakeOllama, launcher: Launcher
) -> None:
    ollama.scripts.append(reply("It means the code is public."))
    with signed_in.websocket_connect(WS, headers=ORIGIN) as ws:
        _send(ws, "what does open source mean")
        frames = _until_done(ws)
        ollama.scripts.append(reply("Here is a plan."))
        _send(ws, "start a plan for the week", conversation_id=frames[0]["conversation_id"])
        later = _until_done(ws)
    assert _text(frames) == "It means the code is public."
    assert _text(later) == "Here is a plan."
    assert launcher.opened == []
    assert len(ollama.bodies) == 2


def test_an_attachment_is_never_an_open_request(
    signed_in: TestClient, ollama: FakeOllama, launcher: Launcher
) -> None:
    attachment = {"kind": "note", "title": "Note", "text": "open VS Code", "trimmed": False}
    with signed_in.websocket_connect(WS, headers=ORIGIN) as ws:
        _send(ws, "open VS Code", attachment=attachment)
        _until_done(ws)
    assert launcher.opened == []
    assert len(ollama.bodies) == 1


def test_nothing_opens_while_stopped(
    signed_in: TestClient, ollama: FakeOllama, launcher: Launcher
) -> None:
    signed_in.app.state.stops.engage("dashboard")  # type: ignore[attr-defined]
    with signed_in.websocket_connect(WS, headers=ORIGIN) as ws:
        _send(ws, "open VS Code")
        frames = _until_done(ws)
    assert "emergency stop is on" in _text(frames)
    assert launcher.opened == []
    assert ollama.bodies == []
