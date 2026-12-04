"""The Learning page's socket and status (ADR-0050, part 7j)."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from syrion_runtime.api.app import create_app
from syrion_runtime.learning import QUIZ_MODEL
from syrion_runtime.learning_agent import LearningAgent
from syrion_runtime.llm import LLMError
from syrion_runtime.llm.registry import ModelRegistry
from syrion_runtime.llm.types import ChatRequest, ChatResult
from syrion_runtime.settings import Settings
from syrion_runtime.tools.vault import VaultStore

from .authenticator import SoftAuthenticator
from .test_api import BASE, _enroll, _login
from .test_notes_api import _approve, _card

WS = BASE.replace("http", "ws", 1) + "/api/learning/ws"
ORIGIN = {"origin": BASE}

PLAN = (
    "---\r\ntype: study-plan\r\nweek: 2026-W49\r\n---\r\n\r\n# Study plan 2026-W49\r\n\r\n"
    "## Docker\r\n\r\nAsked for by 3 of 5 matches.\r\n\r\n"
    "- [x] Read the Dockerfile reference\r\n- [ ] Containerise the blog\r\n\r\n"
    "## Kubernetes\r\n\r\n- [ ] Read the docs\r\n- [ ] Containerise the blog\r\n"
)
OLDER = "# Study plan 2026-W48\n\n## SQL\n\n- [ ] Joins\n"
PYTHON = "---\nstatus: active\n---\n# Python\n\nA list is mutable; a tuple is not.\n"
QUESTIONS = [
    {"question": "Is a list mutable?", "answer": "Yes, a list is mutable."},
    {"question": "Is a tuple mutable?", "answer": "No, a tuple is not."},
    {"question": "Is a list mutable?", "answer": "A repeat, dropped."},
    {"question": "", "answer": "No question, dropped."},
]


@dataclass
class FakeRouter:
    registry: ModelRegistry
    content: str = json.dumps({"questions": QUESTIONS})
    error: LLMError | None = None
    requests: list[ChatRequest] = field(default_factory=list)

    def chat(self, request: ChatRequest, *, approval: str | None = None) -> ChatResult:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return ChatResult(model=QUIZ_MODEL, provider="ollama", content=self.content)


@pytest.fixture
def api(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings), base_url=BASE) as client:
        yield client


@pytest.fixture
def device(api: TestClient) -> SoftAuthenticator:
    device = SoftAuthenticator()
    _enroll(api, device)
    assert _login(api, device).status_code == 200
    return device


@pytest.fixture
def vault(api: TestClient, tmp_path: Path) -> Path:
    """Two study plans (one with Windows line endings), a RESTRICTED one and a note to quiz on."""
    vault = Path(os.path.realpath(tmp_path)) / "vault"
    study = vault / "02_Areas" / "Career" / "Study"
    study.mkdir(parents=True)
    (study / "2026-W49.md").write_bytes(PLAN.encode("utf-8"))
    (study / "2026-W48.md").write_text(OLDER, "utf-8")
    (study / "Secret.md").write_text("---\nclassification: restricted\n---\n- [ ] never\n", "utf-8")
    resources = vault / "04_Resources"
    resources.mkdir()
    (resources / "Python.md").write_text(PYTHON, "utf-8")
    (resources / "Keys.md").write_text("---\nclassification: restricted\n---\nhidden\n", "utf-8")
    vaults: VaultStore = api.app.state.vaults  # type: ignore[attr-defined]
    vaults.set(vault)
    return vault


def _agent(api: TestClient) -> LearningAgent:
    agent: LearningAgent = api.app.state.learning_agent  # type: ignore[attr-defined]
    return agent


def _router(api: TestClient, **kw: object) -> FakeRouter:
    registry = api.app.state.local_ai.router.registry  # type: ignore[attr-defined]
    router = FakeRouter(registry, **kw)  # type: ignore[arg-type]
    _agent(api).attach_router(router)  # type: ignore[arg-type]
    return router


def test_status_needs_a_session(api: TestClient) -> None:
    assert api.get("/api/learning").status_code == 401


def test_status_before_a_load(api: TestClient, device: SoftAuthenticator) -> None:
    assert api.get("/api/learning").json() == {"vault": False, "last": None, "quiz": None}


def test_the_socket_needs_a_session(api: TestClient) -> None:
    with pytest.raises(WebSocketDisconnect), api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.receive_json()


def test_the_socket_refuses_another_origin(api: TestClient, device: SoftAuthenticator) -> None:
    with (
        pytest.raises(WebSocketDisconnect),
        api.websocket_connect(WS, headers={"origin": "https://evil.example"}) as ws,
    ):
        ws.receive_json()


def test_without_the_study_folder_nothing_is_proposed(
    api: TestClient, device: SoftAuthenticator, tmp_path: Path
) -> None:
    empty = Path(os.path.realpath(tmp_path)) / "empty"
    empty.mkdir()
    api.app.state.vaults.set(empty)  # type: ignore[attr-defined]
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.send_json({"type": "read"})
        assert ws.receive_json()["code"] == "no_study_folder"
    assert not (empty / "02_Areas").exists()  # Syrion never makes folders


def test_load_then_tick_a_step(
    api: TestClient, device: SoftAuthenticator, vault: Path, settings: Settings
) -> None:
    plan = vault / "02_Areas" / "Career" / "Study" / "2026-W49.md"
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        card = _card(ws, {"type": "read"})
        approval = card["approval"]
        assert approval["tool"] == "learning.read_study"
        assert approval["agent_id"] == "learning"
        assert approval["risk_tier"] == "R0"
        assert approval["params"] == {}
        _approve(api, device, card)
        result = ws.receive_json()
        assert result["type"] == "result"
        notes = result["result"]["notes"]
        assert [n["name"] for n in notes] == ["Study plan 2026-W49", "Study plan 2026-W48"]
        week = notes[0]
        assert (week["done"], week["total"]) == (1, 4)
        assert [(s["topic"], s["text"], s["done"]) for s in week["steps"]] == [
            ("Docker", "Read the Dockerfile reference", True),
            ("Docker", "Containerise the blog", False),
            ("Kubernetes", "Read the docs", False),
            ("Kubernetes", "Containerise the blog", False),
        ]
        assert "kept" not in str(result)
        assert "Asked for by" not in str(result)  # never the rest of the note

        # The same step under two topics: the second one is ticked, not the first.
        card = _card(ws, {"type": "tick", "path": week["note"], "index": 3})
        approval = card["approval"]
        assert approval["tool"] == "obsidian.edit_note"
        assert approval["agent_id"] == "learning"
        assert approval["scope"] == "Tick in Study plan 2026-W49: Containerise the blog"
        _approve(api, device, card)
        assert ws.receive_json()["type"] == "result"
        after = ws.receive_json()
        assert after["type"] == "study"
        week_after = after["study"]["notes"][0]
        assert week_after["done"] == 2
        assert [s["done"] for s in week_after["steps"]] == [True, False, False, True]

        ws.send_json({"type": "tick", "path": week["note"], "index": 0})
        assert ws.receive_json()["code"] == "already_done"
        ws.send_json({"type": "tick", "path": "02_Areas/Career/Study/Other.md", "index": 0})
        assert ws.receive_json()["code"] == "not_loaded"

    data = plan.read_bytes()
    assert b"\n" not in data.replace(b"\r\n", b"")  # the note's own line endings kept
    text = data.decode("utf-8")
    assert "- [x] Read the Dockerfile reference\r\n- [ ] Containerise the blog\r\n" in text
    assert text.endswith("- [ ] Read the docs\r\n- [x] Containerise the blog\r\n")
    assert any((settings.data_dir / "note-backups").iterdir())  # a copy first
    shown = api.get("/api/learning").json()["last"]
    assert shown["notes"][0]["done"] == 2


def test_a_note_changed_after_the_load_is_not_overwritten(
    api: TestClient, device: SoftAuthenticator, vault: Path
) -> None:
    plan = vault / "02_Areas" / "Career" / "Study" / "2026-W48.md"
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        _approve(api, device, _card(ws, {"type": "read"}))
        ws.receive_json()
        card = _card(ws, {"type": "tick", "path": "02_Areas/Career/Study/2026-W48.md", "index": 0})
        plan.write_text(OLDER + "- [ ] Indexes\n", "utf-8")  # Syncthing brought a change
        _approve(api, device, card)
        refused = ws.receive_json()
        assert refused["type"] == "refused"
        assert refused["code"] == "changed"
    assert plan.read_text("utf-8") == OLDER + "- [ ] Indexes\n"


def test_a_quiz_from_one_note_by_the_local_model_only(
    api: TestClient, device: SoftAuthenticator, vault: Path
) -> None:
    router = _router(api)
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        card = _card(ws, {"type": "quiz", "path": "04_Resources/Python.md"})
        approval = card["approval"]
        assert approval["tool"] == "obsidian.read_note"
        assert approval["agent_id"] == "learning"
        assert approval["risk_tier"] == "R0"
        assert approval["scope"] == "Quiz me on the note 04_Resources/Python.md"
        _approve(api, device, card)
        result = ws.receive_json()
        assert result["type"] == "result"
        assert result["result"] == {"path": "04_Resources/Python.md"}  # never the note's text
        assert ws.receive_json() == {"type": "quizzing"}
        quiz = ws.receive_json()
        assert quiz["type"] == "quiz"
        assert quiz["quiz"] == {
            "note": "04_Resources/Python.md",
            "questions": QUESTIONS[:2],
            "fallback": None,
        }
    request = router.requests[0]
    assert request.model == QUIZ_MODEL
    body = request.messages[1].content
    assert body.startswith("<<<DATA\n# Python")  # fenced, without the frontmatter
    assert "status: active" not in body
    assert api.get("/api/learning").json()["quiz"]["questions"] == QUESTIONS[:2]


def test_without_the_local_model_the_page_says_why(
    api: TestClient, device: SoftAuthenticator, vault: Path
) -> None:
    _router(api, error=LLMError("model_missing"))
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        _approve(api, device, _card(ws, {"type": "quiz", "path": "04_Resources/Python.md"}))
        ws.receive_json()
        ws.receive_json()
        quiz = ws.receive_json()["quiz"]
        assert quiz["questions"] == []
        assert quiz["fallback"] == "model_missing"


def test_a_quiz_note_must_be_a_note_and_not_restricted(
    api: TestClient, device: SoftAuthenticator, vault: Path
) -> None:
    router = _router(api)
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.send_json({"type": "quiz", "path": "04_Resources"})
        assert ws.receive_json()["code"] == "not_a_note"
        ws.send_json({"type": "quiz", "path": "../outside.md"})
        assert ws.receive_json()["code"] == "invalid_path"
        ws.send_json({"type": "quiz", "path": "04_Resources/Python.md", "text": "x"})
        assert ws.receive_json()["code"] == "invalid_frame"
        _approve(api, device, _card(ws, {"type": "quiz", "path": "04_Resources/Keys.md"}))
        refused = ws.receive_json()
        assert refused["type"] == "refused"
        assert refused["code"] == "restricted"
    assert router.requests == []  # the model never saw it
