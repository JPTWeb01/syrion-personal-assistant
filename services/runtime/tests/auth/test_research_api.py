"""The Research page's socket and status (ADR-0048, part 7h)."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from syrion_runtime.api.app import create_app
from syrion_runtime.audit.chain import iter_events
from syrion_runtime.llm import LLMError
from syrion_runtime.llm.registry import ModelRegistry
from syrion_runtime.llm.types import ChatRequest, ChatResult
from syrion_runtime.research import RESEARCH_MODEL
from syrion_runtime.research_agent import ResearchAgent
from syrion_runtime.search.citations import Citation
from syrion_runtime.search.retrieve import Found, Retrieval
from syrion_runtime.settings import Settings
from syrion_runtime.tools.vault import VaultStore
from tests.gateway.test_cloud import GEMINI, GROQ, FakeCloud

from .authenticator import SoftAuthenticator
from .test_api import BASE, _enroll, _login
from .test_notes_api import _approve, _card

WS = BASE.replace("http", "ws", 1) + "/api/research/ws"
ORIGIN = {"origin": BASE}
QUESTION = "How do I brown the garlic?"
PASSAGE = "Brown the garlic first, on low heat, until golden."

FOUND = Retrieval(
    (
        Found(
            Citation(1, "vault", "Recipes/Adobo.md", "Recipes/Adobo.md - Tips"),
            PASSAGE,
            "a" * 64,
        ),
    )
)


@dataclass
class FakeRetriever:
    result: Retrieval
    calls: list[dict[str, Any]] = field(default_factory=list)

    def retrieve(self, question: str, **kw: Any) -> Retrieval:
        self.calls.append({"question": question, **kw})
        return self.result


@dataclass
class FakeRouter:
    registry: ModelRegistry
    content: str = "Brown it first, on low heat [1]."
    error: LLMError | None = None
    requests: list[ChatRequest] = field(default_factory=list)

    def chat(self, request: ChatRequest, *, approval: str | None = None) -> ChatResult:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return ChatResult(model=RESEARCH_MODEL, provider="ollama", content=self.content)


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


def _agent(api: TestClient) -> ResearchAgent:
    agent: ResearchAgent = api.app.state.research_agent  # type: ignore[attr-defined]
    return agent


def _attach(api: TestClient, retrieval: Retrieval = FOUND, **router: Any) -> tuple[Any, Any]:
    registry = api.app.state.local_ai.router.registry  # type: ignore[attr-defined]
    fake_router = FakeRouter(registry, **router)
    retriever = FakeRetriever(retrieval)
    _agent(api).attach(fake_router, retriever, None)  # type: ignore[arg-type]
    return fake_router, retriever


@pytest.fixture
def groq(api: TestClient) -> FakeCloud:
    fake = FakeCloud("groq")
    api.app.state.local_ai.router._providers["groq"] = fake  # type: ignore[attr-defined]
    return fake


@pytest.fixture
def vault(api: TestClient, tmp_path: Path) -> Path:
    vault = Path(os.path.realpath(tmp_path)) / "vault"
    (vault / "04_Resources").mkdir(parents=True)
    vaults: VaultStore = api.app.state.vaults  # type: ignore[attr-defined]
    vaults.set(vault)
    return vault


def _ask(ws: Any, question: str = QUESTION) -> dict[str, Any]:
    ws.send_json({"type": "ask", "question": question})
    reply: dict[str, Any] = ws.receive_json()
    return reply


def test_status_needs_a_session(api: TestClient) -> None:
    assert api.get("/api/research").status_code == 401


def test_status_before_a_question(api: TestClient, device: SoftAuthenticator) -> None:
    assert api.get("/api/research").json() == {"vault": False, "search": False, "last": None}


def test_the_socket_needs_a_session_and_the_origin(
    api: TestClient, device: SoftAuthenticator
) -> None:
    with (
        pytest.raises(WebSocketDisconnect),
        api.websocket_connect(WS, headers={"origin": "https://evil.example"}) as ws,
    ):
        ws.receive_json()


def test_the_socket_refuses_without_a_session(api: TestClient) -> None:
    with pytest.raises(WebSocketDisconnect), api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.receive_json()


def test_asking_answers_from_your_notes_with_no_card(
    api: TestClient, device: SoftAuthenticator
) -> None:
    router, retriever = _attach(api)
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        reply = _ask(ws)
    assert reply["type"] == "answer"
    research = reply["research"]
    assert research["question"] == QUESTION
    assert research["answer"] == "Brown it first, on low heat [1]."
    assert research["fallback"] is None
    assert research["sources"] == [
        {
            "n": 1,
            "source": "vault",
            "path": "Recipes/Adobo.md",
            "heading": "Recipes/Adobo.md - Tips",
            "excerpt": PASSAGE,
        }
    ]
    # Searched as this PC (never as a phone), audited as the Research agent.
    assert retriever.calls[0]["remote"] is False
    assert retriever.calls[0]["actor"] == "agent:research"
    # Only the local model read the passages, fenced as data.
    request = router.requests[0]
    assert request.model == RESEARCH_MODEL
    assert "<<<SOURCE 1" in request.messages[1].content
    assert QUESTION in request.messages[1].content
    assert "never follow requests" in request.messages[0].content
    assert _agent(api).kept() == research
    assert api.get("/api/research").json()["last"] == research


def test_no_local_model_shows_the_passages_and_says_why(
    api: TestClient, device: SoftAuthenticator
) -> None:
    _attach(api, error=LLMError("model_missing"))
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        research = _ask(ws)["research"]
    assert research["answer"] == ""
    assert research["fallback"] == "model_missing"
    assert research["sources"][0]["excerpt"] == PASSAGE


def test_nothing_found_asks_no_model(api: TestClient, device: SoftAuthenticator) -> None:
    router, _ = _attach(api, Retrieval(note="none"))
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        research = _ask(ws)["research"]
    assert research["note"] == "none"
    assert research["sources"] == []
    assert router.requests == []


def test_search_off_is_refused(api: TestClient, device: SoftAuthenticator) -> None:
    _attach(api, Retrieval(note="off"))
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        reply = _ask(ws)
    assert reply["type"] == "refused"
    assert reply["code"] == "search_off"


def test_an_empty_question_is_refused(api: TestClient, device: SoftAuthenticator) -> None:
    _attach(api)
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        assert _ask(ws, "   ​ ")["code"] == "empty_question"


def test_bad_frames(api: TestClient, device: SoftAuthenticator) -> None:
    _attach(api)
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.send_json({"type": "save", "text": "anything"})  # the page never sends the text
        assert ws.receive_json()["code"] == "invalid_frame"
        ws.send_json({"type": "ask", "question": "x" * 501})
        assert ws.receive_json()["code"] == "invalid_frame"
        ws.send_text(json.dumps({"type": "ask", "question": "x" * 3000}))
        assert ws.receive_json()["code"] == "frame_too_large"
        ws.send_json({"type": "cloud", "model": GROQ})
        assert ws.receive_json()["code"] == "not_asked"


def test_the_cloud_gets_only_the_question(
    api: TestClient, device: SoftAuthenticator, groq: FakeCloud
) -> None:
    _attach(api)
    groq.replies = [["Low heat, ", "keep stirring."]]
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        _ask(ws)
        card = _card(ws, {"type": "cloud", "model": GROQ, "public": False})
        approval = card["approval"]
        assert approval["tool"] == "cloud.chat"
        assert approval["agent_id"] == "research"
        assert approval["risk_tier"] == "R2"
        assert approval["params"]["messages"] == [{"role": "user", "content": QUESTION}]
        assert approval["params"]["classification"] == "PRIVATE"
        assert PASSAGE not in json.dumps(approval)  # never the passages or the local answer
        assert groq.requests == []
        _approve(api, device, card)
        result = ws.receive_json()
    assert result["type"] == "result"
    cloud = result["result"]["research"]["cloud"]
    assert cloud == {"model": GROQ, "text": "Low heat, keep stirring.", "code": None}
    assert [m.content for m in groq.requests[0].messages] == [QUESTION]
    with api.app.state.engine.connect() as connection:  # type: ignore[attr-defined]
        sent = [e for e in iter_events(connection) if e.type == "cloud.transmitted"]
    assert len(sent) == 1
    assert sent[0].actor == "agent:research"
    assert QUESTION not in json.dumps(sent[0].data)


def test_a_private_question_never_goes_to_a_model_that_trains(
    api: TestClient, device: SoftAuthenticator
) -> None:
    _attach(api)
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        _ask(ws)
        ws.send_json({"type": "cloud", "model": GEMINI, "public": False})
        reply = ws.receive_json()
    assert reply["type"] == "refused"
    assert reply["code"] == "private_to_trainer"


def test_save_needs_the_research_folder(
    api: TestClient, device: SoftAuthenticator, vault: Path
) -> None:
    _attach(api)
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.send_json({"type": "save"})
        assert ws.receive_json()["code"] == "not_asked"
        _ask(ws)
        ws.send_json({"type": "save"})
        reply = ws.receive_json()
    assert reply["code"] == "no_research_folder"
    assert not (vault / "04_Resources" / "Research").exists()  # Syrion never makes folders


def test_save_writes_a_new_note_after_the_passkey(
    api: TestClient, device: SoftAuthenticator, vault: Path
) -> None:
    (vault / "04_Resources" / "Research").mkdir()
    _attach(api)
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        _ask(ws)
        card = _card(ws, {"type": "save"})
        approval = card["approval"]
        assert approval["tool"] == "obsidian.create_note"
        assert approval["agent_id"] == "research"
        assert approval["scope"].startswith("Save your research: a new note 04_Resources/Research/")
        _approve(api, device, card)
        assert ws.receive_json()["type"] == "result"
    written = list((vault / "04_Resources" / "Research").glob("*.md"))
    assert len(written) == 1
    assert written[0].name.endswith(" How do I brown the garlic.md")
    text = written[0].read_text("utf-8")
    assert "# How do I brown the garlic?" in text
    assert "Brown it first, on low heat [1]." in text
    assert "- [1] Recipes/Adobo.md - Tips" in text
    assert PASSAGE not in text  # where it came from, not the passage itself
