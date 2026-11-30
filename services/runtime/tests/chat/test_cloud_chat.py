"""The chat socket with a cloud model (ADR-0022): a card first, the passkey, then one request."""

from __future__ import annotations

import time
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketTestSession

from syrion_runtime.audit.chain import iter_events
from syrion_runtime.gateway import ApprovalStatus, PermissionGateway
from syrion_runtime.llm import LLMError
from tests.auth.authenticator import SoftAuthenticator
from tests.auth.test_api import _enroll, _login, _post
from tests.gateway.test_cloud import GEMINI, GROQ, FakeCloud

from .test_chat_api import ORIGIN, WS, FakeOllama, _engine, _send, _store, _text, _until_done


@pytest.fixture
def device(api: TestClient) -> SoftAuthenticator:
    device = SoftAuthenticator()
    _enroll(api, device)
    assert _login(api, device).status_code == 200
    return device


@pytest.fixture
def groq(api: TestClient) -> FakeCloud:
    fake = FakeCloud("groq")
    api.app.state.local_ai.router._providers["groq"] = fake  # type: ignore[attr-defined]
    return fake


@pytest.fixture
def gemini(api: TestClient) -> FakeCloud:
    fake = FakeCloud("gemini")
    api.app.state.local_ai.router._providers["gemini"] = fake  # type: ignore[attr-defined]
    return fake


def _gateway(api: TestClient) -> PermissionGateway:
    gateway: PermissionGateway = api.app.state.gateway  # type: ignore[attr-defined]
    return gateway


def _card(ws: WebSocketTestSession, text: str = "Plan my week", **extra: Any) -> dict[str, Any]:
    _send(ws, text, model=GROQ, **extra)
    frame: dict[str, Any] = ws.receive_json()
    assert frame["type"] == "approval_needed", frame
    return frame


def _approve(api: TestClient, device: SoftAuthenticator, frame: dict[str, Any]) -> None:
    item = frame["approval"]
    selection = [{"approval_id": item["approval_id"], "operation_hash": item["operation_hash"]}]
    options = _post(api, "/api/approvals/options", {"items": selection}).json()
    body = {"items": selection, "credential": device.login(options["options"])}
    assert _post(api, "/api/approvals/approve", body).status_code == 200


def _id(frame: dict[str, Any]) -> str:
    approval_id: str = frame["approval"]["approval_id"]
    return approval_id


def _cancelled(api: TestClient, frame: dict[str, Any]) -> str | None:
    """Wait for a card closed with the socket: the chat cancels it after the socket has gone."""
    deadline = time.monotonic() + 5
    while True:
        record = _gateway(api).get(_id(frame))
        assert record is not None
        if record.status is ApprovalStatus.CANCELLED or time.monotonic() > deadline:
            assert record.status is ApprovalStatus.CANCELLED
            return record.reason
        time.sleep(0.01)


def _transmitted(api: TestClient) -> list[Any]:
    with _engine(api).connect() as connection:
        return [e for e in iter_events(connection) if e.type == "cloud.transmitted"]


def test_a_cloud_message_waits_for_a_card_then_streams(
    api: TestClient, device: SoftAuthenticator, groq: FakeCloud
) -> None:
    groq.replies = [["Mon", "day"]]
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        frame = _card(ws)
        assert frame["context_messages"] == 0
        item = frame["approval"]
        assert item["tool"] == "cloud.chat"
        assert item["risk_tier"] == "R2"
        assert groq.requests == []
        assert _store(api).conversations() == []  # nothing stored before the approval
        _approve(api, device, frame)
        ws.send_json({"type": "approved", "approval_id": _id(frame)})
        frames = _until_done(ws)
    assert frames[0]["type"] == "started"
    assert frames[0]["model"] == GROQ
    assert _text(frames) == "Monday"
    assert frames[-1]["status"] == "complete"
    assert len(groq.requests) == 1
    _, messages = _store(api).get(frames[0]["conversation_id"])
    assert [(m.role, m.content) for m in messages] == [
        ("user", "Plan my week"),
        ("assistant", "Monday"),
    ]
    (event,) = _transmitted(api)
    assert event.data["outcome"] == "complete"


def test_approved_without_the_passkey_sends_nothing(
    api: TestClient, device: SoftAuthenticator, groq: FakeCloud
) -> None:
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        frame = _card(ws)
        ws.send_json({"type": "approved", "approval_id": _id(frame)})
        refused = ws.receive_json()
        assert refused["type"] == "refused"
        assert refused["code"] == "invalid_state"
    assert groq.requests == []
    assert _store(api).conversations() == []
    assert _transmitted(api) == []
    record = _gateway(api).get(_id(frame))
    assert record is not None
    assert record.status is ApprovalStatus.CANCELLED


def test_discarding_a_card_sends_and_stores_nothing(
    api: TestClient, device: SoftAuthenticator, groq: FakeCloud
) -> None:
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        frame = _card(ws)
        ws.send_json({"type": "discard", "approval_id": _id(frame)})
        assert ws.receive_json() == {"type": "refused", "code": "discarded", "detail": ""}
    record = _gateway(api).get(_id(frame))
    assert record is not None
    assert record.status is ApprovalStatus.CANCELLED
    assert groq.requests == []
    assert _store(api).conversations() == []


def test_a_card_must_be_decided_before_the_next_message(
    api: TestClient, device: SoftAuthenticator, groq: FakeCloud
) -> None:
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        frame = _card(ws)
        _send(ws, "another")
        assert ws.receive_json() == {"type": "error", "code": "busy"}
        ws.send_json({"type": "approved", "approval_id": "0" * 32})
        assert ws.receive_json() == {"type": "error", "code": "invalid_frame"}
        ws.send_json({"type": "discard", "approval_id": _id(frame)})
        assert ws.receive_json()["code"] == "discarded"


def test_closing_the_chat_cancels_a_waiting_card(
    api: TestClient, device: SoftAuthenticator, groq: FakeCloud
) -> None:
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        frame = _card(ws)
    assert _cancelled(api, frame) == "chat closed"


def test_a_provider_failure_is_refused_for_the_owner_to_choose(
    api: TestClient, device: SoftAuthenticator, groq: FakeCloud, gemini: FakeCloud
) -> None:
    groq.replies = [LLMError("rate_limited", "the free daily limit resets at 00:00 UTC")]
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        frame = _card(ws)
        _approve(api, device, frame)
        ws.send_json({"type": "approved", "approval_id": _id(frame)})
        refused = ws.receive_json()
    assert refused["type"] == "refused"
    assert refused["code"] == "rate_limited"
    assert "00:00 UTC" in refused["detail"]
    assert len(groq.requests) == 1
    assert gemini.requests == []
    assert _store(api).conversations() == []
    (event,) = _transmitted(api)
    assert event.data["code"] == "rate_limited"


def test_private_content_to_gemini_is_refused_before_a_card(
    api: TestClient, device: SoftAuthenticator, gemini: FakeCloud
) -> None:
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        _send(ws, "Plan my week", model=GEMINI)
        assert ws.receive_json()["code"] == "private_to_trainer"
        _send(ws, "What is a haiku?", model=GEMINI, public=True)
        frame = ws.receive_json()
        assert frame["type"] == "approval_needed"
    _cancelled(api, frame)
    assert gemini.requests == []


def test_a_secret_is_refused_without_repeating_it(
    api: TestClient, device: SoftAuthenticator, groq: FakeCloud
) -> None:
    secret = "gsk_" + "Z" * 40
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        _send(ws, f"use {secret}", model=GROQ)
        refused = ws.receive_json()
    assert refused["code"] == "restricted"
    assert secret not in str(refused)
    assert _gateway(api).list_pending() == []


def test_a_missing_key_is_said_before_a_card(
    api: TestClient, device: SoftAuthenticator, groq: FakeCloud
) -> None:
    groq.key = False
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        _send(ws, "Plan my week", model=GROQ)
        refused = ws.receive_json()
    assert refused["code"] == "not_configured"
    assert _gateway(api).list_pending() == []


def test_the_history_goes_only_when_chosen(
    api: TestClient, device: SoftAuthenticator, groq: FakeCloud, ollama: FakeOllama
) -> None:
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        _send(ws, "Hi")
        conversation = _until_done(ws)[0]["conversation_id"]
        full = _card(ws, conversation_id=conversation)
        assert full["context_messages"] == 2
        ws.send_json({"type": "discard", "approval_id": _id(full)})
        ws.receive_json()
        new = _card(ws, conversation_id=conversation, history="new")
        assert new["context_messages"] == 0
        assert new["approval"]["params"]["messages"] == [
            {"role": "user", "content": "Plan my week"}
        ]
    _cancelled(api, new)


def test_a_used_up_daily_limit_is_said_before_a_card(
    api: TestClient, device: SoftAuthenticator, groq: FakeCloud, gemini: FakeCloud
) -> None:
    api.app.state.cloud_usage.set_limits(GROQ, daily_requests=0)  # type: ignore[attr-defined]
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        _send(ws, "Plan my week", model=GROQ)
        refused = ws.receive_json()
    assert refused["type"] == "refused"
    assert refused["code"] == "daily_limit"
    assert "syrion cloud limits" in refused["detail"]
    assert _gateway(api).list_pending() == []
    assert groq.requests == []
    assert gemini.requests == []  # never another model: the owner chooses (ADR-0009)
