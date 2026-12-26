"""A fake Gmail and Google sign-in served through httpx2's MockTransport, and fake local models."""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs

import httpx2
import pytest
from sqlalchemy import Engine

from syrion_runtime.credentials import MemorySecretStore
from syrion_runtime.llm import ChatRequest, ModelRegistry, ModelSpec
from syrion_runtime.llm.guard import Fit
from syrion_runtime.llm.types import ChatResult
from syrion_runtime.mail import google as g
from syrion_runtime.mail.service import MailService
from syrion_runtime.mail.store import ADDRESS_KEY, MailStore
from tests.tools.conftest import base, data_dir, engine

__all__ = ["base", "data_dir", "engine"]

NOW = 1_800_000_000
DECOY = "decoy.syrion@gmail.com"
CLIENT = g.Client("123456789-abcdefghij0123456789.apps.googleusercontent.com", "GOCSPX-secret_1234")
REFRESH = "1//refresh-token-abcdef"
ACCESS = "ya29.access-token-abcdef"


def b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def raw_message(
    message_id: str,
    *,
    sender: str = "Ana Cruz <ana@example.com>",
    subject: str = "Lunch on Friday?",
    text: str = "Are you free on Friday at noon?",
    html: str | None = None,
    labels: tuple[str, ...] = ("INBOX", "UNREAD"),
    received: int = NOW - 3600,
    reply_to: str | None = None,
    auth: str | None = "mx.google.com; spf=pass; dkim=pass; dmarc=pass",
    attachments: tuple[tuple[str, str, int], ...] = (),
) -> dict[str, Any]:
    headers = [
        {"name": "From", "value": sender},
        {"name": "To", "value": DECOY},
        {"name": "Subject", "value": subject},
    ]
    if reply_to:
        headers.append({"name": "Reply-To", "value": reply_to})
    if auth:
        headers.append({"name": "Authentication-Results", "value": auth})
    parts: list[dict[str, Any]] = [{"mimeType": "text/plain", "body": {"data": b64(text)}}]
    if html is not None:
        parts = [{"mimeType": "text/html", "body": {"data": b64(html)}}]
    for name, mime, size in attachments:
        parts.append(
            {"mimeType": mime, "filename": name, "body": {"attachmentId": "att", "size": size}}
        )
    return {
        "id": message_id,
        "threadId": message_id,
        "labelIds": list(labels),
        "internalDate": str(received * 1000),
        "payload": {"mimeType": "multipart/mixed", "headers": headers, "parts": parts},
    }


class FakeGoogle:
    """Google's token endpoint and Gmail's four reads, from what each test sets."""

    def __init__(self) -> None:
        self.address = DECOY
        self.history_id = "1000"
        self.messages: dict[str, dict[str, Any]] = {}
        self.recent_ids: list[str] = []
        self.added: list[str] = []
        self.history_gone = False
        self.token_status = 200
        self.token_error: str | None = None
        self.scope = g.SCOPE
        self.gmail_status = 200
        self.offline = False
        self.calls: list[str] = []
        self.forms: list[dict[str, list[str]]] = []
        self.revoked: list[str] = []

    def add(self, raw: dict[str, Any]) -> None:
        self.messages[raw["id"]] = raw
        self.added.append(raw["id"])
        self.recent_ids.insert(0, raw["id"])

    # -- transports
    def google(self, request: httpx2.Request) -> httpx2.Response:
        if self.offline:
            raise httpx2.ConnectError("offline")
        form = parse_qs(request.content.decode())
        self.forms.append(form)
        self.calls.append(f"{request.method} {request.url.path}")
        if request.url.path == "/revoke":
            self.revoked.append(form["token"][0])
            return httpx2.Response(200, json={})
        if self.token_status != 200:
            return httpx2.Response(self.token_status, json={"error": self.token_error})
        answer: dict[str, Any] = {"access_token": ACCESS, "expires_in": 3599, "scope": self.scope}
        if form.get("grant_type") == ["authorization_code"]:
            answer["refresh_token"] = REFRESH
        return httpx2.Response(200, json=answer)

    def gmail(self, request: httpx2.Request) -> httpx2.Response:
        if self.offline:
            raise httpx2.ConnectError("offline")
        assert request.headers["Authorization"] == f"Bearer {ACCESS}"
        assert request.method == "GET"  # read-only, always
        path = request.url.path
        self.calls.append(f"GET {path}")
        if self.gmail_status != 200:
            return httpx2.Response(self.gmail_status, json={})
        if path == "/gmail/v1/users/me/profile":
            return httpx2.Response(
                200, json={"emailAddress": self.address, "historyId": self.history_id}
            )
        if path == "/gmail/v1/users/me/messages":
            return httpx2.Response(200, json={"messages": [{"id": i} for i in self.recent_ids]})
        if path == "/gmail/v1/users/me/history":
            if self.history_gone:
                return httpx2.Response(404, json={})
            history = [{"messagesAdded": [{"message": {"id": i}}]} for i in self.added]
            return httpx2.Response(200, json={"history": history, "historyId": self.history_id})
        message_id = path.rsplit("/", 1)[-1]
        if message_id in self.messages:
            return httpx2.Response(200, json=self.messages[message_id])
        return httpx2.Response(404, json={})

    def transports(self) -> tuple[httpx2.MockTransport, httpx2.MockTransport]:
        return httpx2.MockTransport(self.google), httpx2.MockTransport(self.gmail)


PHISH_RAW = raw_message(
    "c3",
    sender="PayPal Support <service@paypa1.com>",
    subject="Your account is locked",
    text="Verify your password now at https://paypa1.com/login or your account closes today.",
    auth="mx.google.com; spf=fail; dkim=none; dmarc=fail",
)

REGISTRY = ModelRegistry()
FITS = Fit(ok=True, loaded=False, reason="fits")


class FakeModels:
    """Local models that answer with what the test sets, or a fixed sorting."""

    def __init__(self) -> None:
        self.registry = REGISTRY
        self.answers: list[str | Exception] = []
        self.requests: list[ChatRequest] = []
        self.fit = FITS

    def installed(self) -> set[str] | None:
        return None

    def assess(self, specs: list[ModelSpec]) -> dict[str, Fit]:
        return {s.name: self.fit for s in specs}

    def chat(self, request: ChatRequest) -> ChatResult:
        self.requests.append(request)
        answer: str | Exception = (
            self.answers.pop(0)
            if self.answers
            else json.dumps(
                {"category": "reply", "summary": "Ana asks about lunch.", "concern": ""}
            )
        )
        if isinstance(answer, Exception):
            raise answer
        return ChatResult(model=request.model or "", provider="ollama", content=answer)


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> int:
        return self.now


@pytest.fixture
def fake() -> FakeGoogle:
    return FakeGoogle()


@pytest.fixture
def secrets() -> MemorySecretStore:
    store = MemorySecretStore()
    g.save_sign_in(store, g.SignIn(CLIENT, REFRESH))
    return store


@pytest.fixture
def models() -> FakeModels:
    return FakeModels()


@pytest.fixture
def clock() -> Clock:
    return Clock()


class Switches:
    def __init__(self) -> None:
        self.stopped = False
        self.source = True
        self.new = 0

    def on_new(self) -> None:
        self.new += 1


@pytest.fixture
def switches() -> Switches:
    return Switches()


MakeService = Callable[..., MailService]


@pytest.fixture
def make_service(
    engine: Engine,
    secrets: MemorySecretStore,
    fake: FakeGoogle,
    models: FakeModels,
    clock: Clock,
    switches: Switches,
) -> MakeService:
    def make(*, connected: bool = True, with_models: bool = True) -> MailService:
        google, gmail = fake.transports()
        service = MailService(
            engine,
            secrets,
            stopped=lambda: switches.stopped,
            source_on=lambda: switches.source,
            models=models if with_models else None,
            on_new=switches.on_new,
            google_transport=google,
            gmail_transport=gmail,
            clock=clock,
        )
        if connected:
            MailStore(engine).put_meta(ADDRESS_KEY, DECOY)
        return service

    return make
