"""The dashboard chat: the WebSocket at /api/chat/ws and the history routes (ADR-0020)."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from starlette.testclient import WebSocketTestSession
from starlette.websockets import WebSocketDisconnect

from syrion_runtime.api.app import create_app
from syrion_runtime.audit.chain import iter_events
from syrion_runtime.chat import ChatStore
from syrion_runtime.llm import OllamaProvider
from syrion_runtime.llm.registry import DEFAULT_MODELS, INSTRUCT_4B
from syrion_runtime.settings import Settings
from tests.auth.authenticator import SoftAuthenticator
from tests.auth.test_api import BASE, JSON_ORIGIN, _enroll, _login
from tests.hardware.fakes import FakeHardware, gpus

WS = BASE.replace("http", "ws", 1) + "/api/chat/ws"
ORIGIN = {"origin": BASE}


def line(content: str = "", *, done: bool = False, **message: Any) -> str:
    return json.dumps(
        {"message": {"role": "assistant", "content": content, **message}, "done": done}
    )


def reply(*parts: str) -> list[Any]:
    return [*(line(p) for p in parts), line(done=True)]


class FakeOllama:
    """Ollama's HTTP API. Each chat is answered by the next script: lines to stream, and Events
    to wait on (a model still loading, or a pause between tokens)."""

    def __init__(self) -> None:
        self.scripts: list[list[Any]] = []
        self.bodies: list[dict[str, Any]] = []
        self.gates: list[threading.Event] = []
        self.finished = threading.Event()
        self.installed = [m.name for m in DEFAULT_MODELS]  # what /api/tags lists

    def gate(self) -> threading.Event:
        event = threading.Event()
        self.gates.append(event)
        return event

    def release(self) -> None:
        for gate in self.gates:
            gate.set()

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        if path == "/api/version":
            return httpx2.Response(200, json={"version": "0.40.16"})
        if path == "/api/tags":
            return httpx2.Response(200, json={"models": [{"name": n} for n in self.installed]})
        if path == "/api/ps":
            return httpx2.Response(200, json={"models": []})
        self.bodies.append(json.loads(request.content))
        script = self.scripts.pop(0) if self.scripts else reply("ok")

        def body() -> Iterator[bytes]:
            try:
                for item in script:
                    if isinstance(item, threading.Event):
                        assert item.wait(10), "a test gate was never released"
                    else:
                        yield (item + "\n").encode()
            finally:
                self.finished.set()

        return httpx2.Response(200, content=body())


@pytest.fixture
def ollama(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeOllama]:
    fake = FakeOllama()

    def provider(url: str, **kwargs: Any) -> OllamaProvider:
        return OllamaProvider(url, transport=httpx2.MockTransport(fake.handler), **kwargs)

    monkeypatch.setattr("syrion_runtime.llm.factory.OllamaProvider", provider)
    yield fake
    fake.release()


@pytest.fixture
def api(settings: Settings, ollama: FakeOllama) -> Iterator[TestClient]:
    with TestClient(create_app(settings), base_url=BASE) as client:
        yield client


@pytest.fixture
def signed_in(api: TestClient) -> TestClient:
    device = SoftAuthenticator()
    _enroll(api, device)
    assert _login(api, device).status_code == 200
    return api


def _store(api: TestClient) -> ChatStore:
    store: ChatStore = api.app.state.chat  # type: ignore[attr-defined]
    return store


def _engine(api: TestClient) -> Engine:
    engine: Engine = api.app.state.engine  # type: ignore[attr-defined]
    return engine


def _send(ws: WebSocketTestSession, content: str, **extra: Any) -> None:
    ws.send_json({"type": "send", "content": content, **extra})


def _until_done(ws: WebSocketTestSession) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    while True:
        frame: dict[str, Any] = ws.receive_json()
        frames.append(frame)
        if frame["type"] in ("done", "refused"):
            return frames


def _text(frames: list[dict[str, Any]]) -> str:
    return "".join(f["content"] for f in frames if f["type"] == "delta")


# -- the handshake --------------------------------------------------------------------------------


def test_the_socket_needs_a_session(api: TestClient) -> None:
    with pytest.raises(WebSocketDisconnect) as closed, api.websocket_connect(WS, headers=ORIGIN):
        pass
    assert closed.value.code == 1008


@pytest.mark.parametrize(
    "headers", [{}, {"origin": "http://evil.example"}, {"origin": "null"}], ids=str
)
def test_the_socket_needs_our_origin(signed_in: TestClient, headers: dict[str, str]) -> None:
    # A cross-site page gets the owner's cookie on a WebSocket handshake; only the Origin tells.
    with (
        pytest.raises(WebSocketDisconnect) as closed,
        signed_in.websocket_connect(WS, headers=headers),
    ):
        pass
    assert closed.value.code == 1008


def test_a_session_that_ends_closes_the_socket(signed_in: TestClient) -> None:
    with signed_in.websocket_connect(WS, headers=ORIGIN) as ws:
        assert signed_in.post("/api/auth/logout", json={}, headers=JSON_ORIGIN).status_code < 300
        _send(ws, "hello")
        assert ws.receive_json() == {"type": "error", "code": "unauthenticated"}
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
        assert closed.value.code == 1008
    assert _store(signed_in).conversations() == []


# -- a reply --------------------------------------------------------------------------------------


def test_a_reply_streams_and_is_saved(signed_in: TestClient, ollama: FakeOllama) -> None:
    ollama.scripts.append(reply("Hello", ", owner", "."))
    with signed_in.websocket_connect(WS, headers=ORIGIN) as ws:
        _send(ws, "Hi Syrion")
        frames = _until_done(ws)
    started, *_, done = frames
    assert started["type"] == "started"
    assert started["model"] == INSTRUCT_4B  # the default when none is chosen
    assert started["seq"] == 1
    assert started["context_messages"] == 0
    assert _text(frames) == "Hello, owner."
    assert done == {
        "type": "done",
        "status": "complete",
        "seq": 2,
        "error_code": None,
        "detail": "",
    }
    summary, messages = _store(signed_in).get(started["conversation_id"])
    assert summary.title == "Hi Syrion"
    assert [(m.role, m.content, m.model, m.status) for m in messages] == [
        ("user", "Hi Syrion", None, "complete"),
        ("assistant", "Hello, owner.", INSTRUCT_4B, "complete"),
    ]


def test_a_follow_up_sends_the_history(signed_in: TestClient, ollama: FakeOllama) -> None:
    ollama.scripts += [reply("Paris."), reply("About 2.1 million.")]
    with signed_in.websocket_connect(WS, headers=ORIGIN) as ws:
        _send(ws, "Capital of France?")
        conversation = _until_done(ws)[0]["conversation_id"]
        _send(ws, "Population?", conversation_id=conversation)
        frames = _until_done(ws)
    assert frames[0]["conversation_id"] == conversation
    assert frames[0]["context_messages"] == 2
    system, *rest = ollama.bodies[1]["messages"]
    # The local model is told it is Syrion first (ADR-0053), then the history and the new message.
    assert system["role"] == "system"
    assert system["content"].startswith("You are Syrion, the personal assistant")
    assert [m["content"] for m in rest] == [
        "Capital of France?",
        "Paris.",
        "Population?",
    ]
    assert _store(signed_in).get(conversation)[0].messages == 4


def test_the_chosen_model_is_used(signed_in: TestClient, ollama: FakeOllama) -> None:
    with signed_in.websocket_connect(WS, headers=ORIGIN) as ws:
        _send(ws, "Summarise this", model="gemma3:4b")
        frames = _until_done(ws)
    assert frames[0]["model"] == "gemma3:4b"
    assert ollama.bodies[0]["model"] == "gemma3:4b"


def test_tool_calls_are_shown_not_run(signed_in: TestClient, ollama: FakeOllama) -> None:
    call = {"function": {"name": "delete_file", "arguments": {"path": "C:/notes.txt"}}}
    ollama.scripts.append([line(tool_calls=[call]), line(done=True)])
    with signed_in.websocket_connect(WS, headers=ORIGIN) as ws:
        _send(ws, "Clean up my notes")
        frames = _until_done(ws)
    [shown] = [f for f in frames if f["type"] == "tool_calls"]
    assert shown["calls"] == [{"name": "delete_file", "arguments": {"path": "C:/notes.txt"}}]
    assert "tools" not in ollama.bodies[0]  # the chat offers the model no tools
    assert len(ollama.bodies) == 1  # nothing was run and sent back
    _, messages = _store(signed_in).get(frames[0]["conversation_id"])
    assert messages[-1].tool_calls[0].name == "delete_file"
    with _engine(signed_in).connect() as connection:
        assert not [e for e in iter_events(connection) if e.type.startswith("tool.")]


# -- refusals store nothing -----------------------------------------------------------------------


def test_a_model_that_does_not_fit_is_refused_with_the_ones_that_do(
    signed_in: TestClient, ollama: FakeOllama, hardware: FakeHardware
) -> None:
    hardware.gpu.status = gpus(free_gib=3.5)
    with signed_in.websocket_connect(WS, headers=ORIGIN) as ws:
        _send(ws, "Hello")
        [refused] = _until_done(ws)
    assert refused["type"] == "refused"
    assert refused["code"] == "insufficient_resources"
    assert "gemma3:4b" in refused["detail"]  # the one that fits now
    assert ollama.bodies == []
    assert _store(signed_in).conversations() == []  # the owner still has their text to resend


# -- Auto: the best local model that fits now (ADR-0063) -------------------------------------------


@pytest.mark.parametrize(
    ("free_gib", "picked"),
    [
        (6.0, "qwen3:8b"),  # room for the best replies
        (4.3, INSTRUCT_4B),  # the owner's PC on a busy day: qwen3:8b needs about 5.7 GiB
        (3.5, "gemma3:4b"),  # only the smallest fits
    ],
)
def test_auto_picks_the_best_model_that_fits_now(
    signed_in: TestClient, ollama: FakeOllama, hardware: FakeHardware, free_gib: float, picked: str
) -> None:
    hardware.gpu.status = gpus(free_gib=free_gib)
    with signed_in.websocket_connect(WS, headers=ORIGIN) as ws:
        _send(ws, "Hello", model="auto")
        frames = _until_done(ws)
    assert frames[0]["model"] == picked  # each reply shows the model Auto chose
    assert ollama.bodies[0]["model"] == picked
    _, messages = _store(signed_in).get(frames[0]["conversation_id"])
    assert messages[-1].model == picked


def test_auto_refuses_when_no_local_model_fits(
    signed_in: TestClient, ollama: FakeOllama, hardware: FakeHardware
) -> None:
    hardware.gpu.status = gpus(free_gib=2.0)
    with signed_in.websocket_connect(WS, headers=ORIGIN) as ws:
        _send(ws, "Hello", model="auto")
        [refused] = _until_done(ws)
    assert refused["code"] == "insufficient_resources"
    assert "no local model fits now" in refused["detail"]
    assert "gemma3:4b needs about" in refused["detail"]  # why, for each model
    assert ollama.bodies == []
    assert _store(signed_in).conversations() == []


def test_auto_skips_a_model_that_is_not_installed(
    signed_in: TestClient, ollama: FakeOllama
) -> None:
    ollama.installed.remove("qwen3:8b")
    with signed_in.websocket_connect(WS, headers=ORIGIN) as ws:
        _send(ws, "Hello", model="auto")
        frames = _until_done(ws)
    assert frames[0]["model"] == INSTRUCT_4B


def test_auto_moves_to_a_longer_context_when_the_conversation_grows(
    signed_in: TestClient, ollama: FakeOllama
) -> None:
    with signed_in.websocket_connect(WS, headers=ORIGIN) as ws:
        _send(ws, "a" * 5000, model="auto")
        first = _until_done(ws)
        # qwen3:8b holds 4,096 tokens: this message fits on its own, but not with the first one.
        _send(ws, "b" * 3000, model="auto", conversation_id=first[0]["conversation_id"])
        second = _until_done(ws)
    assert first[0]["model"] == "qwen3:8b"
    assert second[0]["model"] == INSTRUCT_4B
    assert second[0]["context_messages"] == 2  # nothing was left out


def test_auto_never_picks_a_cloud_model(
    signed_in: TestClient, ollama: FakeOllama, hardware: FakeHardware
) -> None:
    hardware.gpu.status = gpus(free_gib=2.0)
    with signed_in.websocket_connect(WS, headers=ORIGIN) as ws:
        _send(ws, "Hello", model="auto")
        [refused] = _until_done(ws)
    assert refused["type"] == "refused"  # not an approval card for a cloud model
    assert "gpt-oss" not in refused["detail"]
    assert "gemini" not in refused["detail"]


def test_an_unknown_model_is_refused(signed_in: TestClient, ollama: FakeOllama) -> None:
    with signed_in.websocket_connect(WS, headers=ORIGIN) as ws:
        _send(ws, "Hello", model="llama-unknown")
        [refused] = _until_done(ws)
    assert refused["code"] == "unknown_model"
    assert _store(signed_in).conversations() == []


def test_while_stopped_nothing_is_sent(signed_in: TestClient, ollama: FakeOllama) -> None:
    signed_in.app.state.stops.engage("dashboard")  # type: ignore[attr-defined]
    with signed_in.websocket_connect(WS, headers=ORIGIN) as ws:
        _send(ws, "Hello")
        [refused] = _until_done(ws)
    assert refused["code"] == "stopped"
    assert ollama.bodies == []
    assert _store(signed_in).conversations() == []


def test_an_unknown_conversation_is_refused(signed_in: TestClient) -> None:
    with signed_in.websocket_connect(WS, headers=ORIGIN) as ws:
        _send(ws, "Hello", conversation_id="0" * 32)
        [refused] = _until_done(ws)
    assert refused == {"type": "refused", "code": "not_found", "detail": ""}


@pytest.mark.parametrize(
    "frame",
    [
        "not json",
        json.dumps(["send"]),
        json.dumps({"type": "shout"}),
        json.dumps({"type": "send", "content": ""}),
        json.dumps({"type": "send", "content": "hi", "conversation_id": "../etc"}),
    ],
)
def test_malformed_frames_are_answered_not_fatal(signed_in: TestClient, frame: str) -> None:
    with signed_in.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.send_text(frame)
        assert ws.receive_json() == {"type": "error", "code": "invalid_frame"}
        _send(ws, "still here?")
        assert _until_done(ws)[-1]["status"] == "complete"


# -- stopping a reply -----------------------------------------------------------------------------


def test_stop_ends_a_reply_and_keeps_what_arrived(
    signed_in: TestClient, ollama: FakeOllama
) -> None:
    pause = ollama.gate()
    ollama.scripts.append([line("The first"), line(" part"), pause, *reply(" never seen")])
    with signed_in.websocket_connect(WS, headers=ORIGIN) as ws:
        _send(ws, "Tell me a long story")
        assert ws.receive_json()["type"] == "started"
        assert ws.receive_json()["content"] == "The first"
        assert ws.receive_json()["content"] == " part"
        ws.send_json({"type": "stop"})
        done = ws.receive_json()
        assert (done["type"], done["status"]) == ("done", "stopped")
        pause.set()
        _send(ws, "Shorter, please", conversation_id=None)
        assert _until_done(ws)[-1]["status"] == "complete"  # the chat carries on
    assert ollama.finished.wait(5)
    [first, _] = _store(signed_in).conversations()[::-1]
    _, messages = _store(signed_in).get(first.id)
    assert (messages[-1].content, messages[-1].status) == ("The first part", "stopped")


def test_a_second_message_while_replying_is_busy(signed_in: TestClient, ollama: FakeOllama) -> None:
    pause = ollama.gate()
    ollama.scripts.append([line("Thinking"), pause, *reply("...")])
    with signed_in.websocket_connect(WS, headers=ORIGIN) as ws:
        _send(ws, "First")
        assert ws.receive_json()["type"] == "started"
        assert ws.receive_json()["type"] == "delta"
        _send(ws, "Second")
        assert ws.receive_json() == {"type": "error", "code": "busy"}
        pause.set()
        assert _until_done(ws)[-1]["status"] == "complete"
    assert len(ollama.bodies) == 1


def test_the_emergency_stop_ends_a_reply_while_the_model_loads(
    signed_in: TestClient, ollama: FakeOllama
) -> None:
    loading = ollama.gate()  # Ollama sends nothing until the model is in memory
    ollama.scripts.append([loading, *reply("too late")])
    with signed_in.websocket_connect(WS, headers=ORIGIN) as ws:
        _send(ws, "Hello")
        started = ws.receive_json()
        assert started["type"] == "started"
        began = time.monotonic()
        signed_in.app.state.stops.engage("hotkey")  # type: ignore[attr-defined]
        done = ws.receive_json()
        assert time.monotonic() - began < 3  # within the 0.5 s poll, not when loading ends
        assert (done["type"], done["status"]) == ("done", "stopped")
        loading.set()
    assert ollama.finished.wait(5)  # the worker read again, saw the cancel and hung up
    _, messages = _store(signed_in).get(started["conversation_id"])
    assert (messages[-1].content, messages[-1].status) == ("", "stopped")


def test_closing_the_chat_stops_the_reply(signed_in: TestClient, ollama: FakeOllama) -> None:
    pause = ollama.gate()
    ollama.scripts.append([line("Half"), pause, *reply(" and the rest")])
    with signed_in.websocket_connect(WS, headers=ORIGIN) as ws:
        _send(ws, "Hello")
        started = ws.receive_json()
        assert ws.receive_json()["content"] == "Half"
        # Close from inside the block: leaving it cancels the server task right after the close,
        # which on a slow runner can come before the stopped reply is saved.
        ws.close()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            _, messages = _store(signed_in).get(started["conversation_id"])
            if len(messages) == 2:
                break
            time.sleep(0.05)
    pause.set()
    assert ollama.finished.wait(5)
    assert (messages[-1].content, messages[-1].status) == ("Half", "stopped")


def test_a_failed_reply_is_kept_with_its_code(signed_in: TestClient, ollama: FakeOllama) -> None:
    ollama.scripts.append([line("Par"), json.dumps({"error": "out of memory"})])
    with signed_in.websocket_connect(WS, headers=ORIGIN) as ws:
        _send(ws, "Hello")
        frames = _until_done(ws)
    done = frames[-1]
    assert (done["status"], done["error_code"]) == ("error", "provider_error")
    assert "out of memory" in done["detail"]
    _, messages = _store(signed_in).get(frames[0]["conversation_id"])
    assert (messages[-1].content, messages[-1].error_code) == ("Par", "provider_error")


# -- history routes -------------------------------------------------------------------------------


def _chat(api: TestClient, *texts: str) -> str:
    conversation: str | None = None
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        for text in texts:
            _send(ws, text, conversation_id=conversation)
            conversation = _until_done(ws)[0]["conversation_id"]
    assert conversation is not None
    return conversation


def test_history_list_read_and_delete(signed_in: TestClient) -> None:
    first = _chat(signed_in, "first", "again")
    second = _chat(signed_in, "second")
    listed = signed_in.get("/api/chat/conversations").json()["conversations"]
    assert [(c["id"], c["messages"]) for c in listed] == [(second, 2), (first, 4)]
    detail = signed_in.get(f"/api/chat/conversations/{first}").json()
    assert [m["content"] for m in detail["messages"]][::2] == ["first", "again"]
    assert detail["messages"][1]["model"] == INSTRUCT_4B

    deleted = signed_in.post(
        f"/api/chat/conversations/{first}/delete", json={}, headers=JSON_ORIGIN
    )
    assert deleted.json() == {"conversations": 1, "messages": 4}
    assert signed_in.get(f"/api/chat/conversations/{first}").status_code == 404
    again = signed_in.post(f"/api/chat/conversations/{first}/delete", json={}, headers=JSON_ORIGIN)
    assert (again.status_code, again.json()) == (404, {"error": "not_found"})


def test_delete_all_needs_confirmation(signed_in: TestClient) -> None:
    _chat(signed_in, "one")
    _chat(signed_in, "two")
    path = "/api/chat/conversations/delete-all"
    assert signed_in.post(path, json={}, headers=JSON_ORIGIN).status_code == 422
    assert signed_in.post(path, json={"confirm": False}, headers=JSON_ORIGIN).status_code == 422
    response = signed_in.post(path, json={"confirm": True}, headers=JSON_ORIGIN)
    assert response.json() == {"conversations": 2, "messages": 4}
    assert signed_in.get("/api/chat/conversations").json() == {"conversations": []}


def test_deletes_need_our_origin(signed_in: TestClient) -> None:
    conversation = _chat(signed_in, "keep")
    for path, body in [
        (f"/api/chat/conversations/{conversation}/delete", {}),
        ("/api/chat/conversations/delete-all", {"confirm": True}),
    ]:
        assert signed_in.post(path, json=body).status_code == 403
    assert len(signed_in.get("/api/chat/conversations").json()["conversations"]) == 1


def test_a_bad_conversation_id_is_rejected(signed_in: TestClient) -> None:
    assert signed_in.get("/api/chat/conversations/not-an-id").status_code == 422


# -- Chat search (ADR-0033) -------------------------------------------------------------------


@pytest.fixture
def searchable(signed_in: TestClient, tmp_path: Any) -> TestClient:
    import os
    from pathlib import Path

    root = Path(os.path.realpath(tmp_path)) / "vault"
    (root / "Recipes").mkdir(parents=True)
    (root / "Recipes" / "Adobo.md").write_text(
        "# Adobo\nUse cane vinegar and plenty of garlic.\n", encoding="utf-8"
    )
    signed_in.app.state.vaults.set(root)  # type: ignore[attr-defined]
    search = signed_in.app.state.search  # type: ignore[attr-defined]
    assert search.permission.enable_at_pc("vault")
    search.indexer.run_pass()
    return signed_in


def test_an_answer_uses_and_cites_what_search_found(
    searchable: TestClient, ollama: FakeOllama
) -> None:
    ollama.scripts.append(reply("Cane vinegar [1]."))
    with searchable.websocket_connect(WS, headers=ORIGIN) as ws:
        _send(ws, "Which vinegar for adobo?")
        frames = _until_done(ws)
    started = frames[0]
    assert started["search"] is None
    assert [(s["n"], s["source"], s["path"]) for s in started["sources"]] == [
        (1, "vault", "Recipes/Adobo.md")
    ]
    sent = ollama.bodies[0]["messages"][-1]["content"]
    assert "<<<SOURCE 1: Recipes/Adobo.md" in sent
    assert sent.endswith("Which vinegar for adobo?")
    detail = searchable.get(f"/api/chat/conversations/{started['conversation_id']}").json()
    answer = detail["messages"][-1]
    assert answer["sources"] == [
        {
            "n": 1,
            "source": "vault",
            "path": "Recipes/Adobo.md",
            "heading": f"Recipes/Adobo.md {chr(0x203A)} Adobo",
        }
    ]
    assert detail["messages"][0]["content"] == "Which vinegar for adobo?"  # stored as typed
    assert "garlic" not in json.dumps(answer["sources"])


def test_unticked_search_reads_nothing(searchable: TestClient, ollama: FakeOllama) -> None:
    with searchable.websocket_connect(WS, headers=ORIGIN) as ws:
        _send(ws, "Which vinegar for adobo?", search=False)
        frames = _until_done(ws)
    assert (frames[0]["search"], frames[0]["sources"]) == ("skipped", [])
    assert "SOURCE" not in ollama.bodies[0]["messages"][-1]["content"]


def test_auto_keeps_room_for_what_search_may_add(
    searchable: TestClient, ollama: FakeOllama
) -> None:
    long = "a" * 5000  # qwen3:8b takes this alone (search off), but not with passages too
    with searchable.websocket_connect(WS, headers=ORIGIN) as ws:
        _send(ws, long, model="auto")
        searched = _until_done(ws)
        _send(ws, long, model="auto", search=False)
        unticked = _until_done(ws)
    assert searched[0]["model"] == INSTRUCT_4B
    assert unticked[0]["model"] == "qwen3:8b"


def test_search_off_says_so(signed_in: TestClient, ollama: FakeOllama) -> None:
    with signed_in.websocket_connect(WS, headers=ORIGIN) as ws:
        _send(ws, "Which vinegar for adobo?")
        frames = _until_done(ws)
    assert (frames[0]["search"], frames[0]["sources"]) == ("off", [])
