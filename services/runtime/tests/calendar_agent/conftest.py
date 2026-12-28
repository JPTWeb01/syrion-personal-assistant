"""A fake Google Calendar and sign-in on httpx2's MockTransport, a real gateway, fake models."""

from __future__ import annotations

import base64
import datetime as dt
import json
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs, unquote

import httpx2
import pytest
from sqlalchemy import Engine

from syrion_runtime.calendar_agent import google as g
from syrion_runtime.calendar_agent.service import CalendarService
from syrion_runtime.calendar_agent.store import ADDRESS_KEY, CALENDAR_KEY, CalendarStore
from syrion_runtime.calendar_agent.tools import calendar_tools, connector
from syrion_runtime.credentials import MemorySecretStore
from syrion_runtime.gateway import PermissionGateway, ToolRegistry
from syrion_runtime.llm import ChatRequest, ModelRegistry, ModelSpec
from syrion_runtime.llm.guard import Fit
from syrion_runtime.llm.types import ChatResult
from syrion_runtime.mail import google as mg
from tests.gateway.support import FakeClock, FakeVerifier, evidence_for
from tests.tools.conftest import base, data_dir, engine

__all__ = ["base", "data_dir", "engine"]

NOW = 1_800_000_000
TODAY = dt.date(2026, 12, 28)
TZ = dt.timezone(dt.timedelta(hours=-7))
DECOY = "decoy.syrion@gmail.com"
PERSONAL = "me.personal@gmail.com"
CAL_ID = "c0ffee1234@group.calendar.google.com"
CLIENT = mg.Client(
    "123456789-abcdefghij0123456789.apps.googleusercontent.com", "GOCSPX-secret_1234"
)
REFRESH = "1//refresh-token-abcdef"
ACCESS = "ya29.access-token-abcdef"

LUNCH = {
    "title": "Lunch with Ana",
    "start_date": "2026-12-29",
    "start_time": "12:00",
    "end_date": "2026-12-29",
    "end_time": "13:00",
    "location": "Corner Cafe",
    "notes": "",
    "reminder": 30,
}


def id_token(email: str, verified: bool = True) -> str:
    def part(data: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")

    return f"{part({'alg': 'RS256'})}.{part({'email': email, 'email_verified': verified})}.sig"


class FakeGoogle:
    """Google's token endpoint and the Calendar API calls Syrion makes."""

    def __init__(self) -> None:
        self.address = DECOY
        self.scope = g.SCOPE
        self.calendars: dict[str, dict[str, dict[str, Any]]] = {}
        self.made = 0
        self.busy: dict[str, dict[str, Any]] = {}
        self.api_status = 200
        self.offline = False
        self.calls: list[str] = []
        self.bodies: list[dict[str, Any]] = []
        self.revoked: list[str] = []

    def route(self, request: httpx2.Request) -> httpx2.Response:
        if self.offline:
            raise httpx2.ConnectError("offline")
        if request.url.host == "oauth2.googleapis.com":
            return self._token(request)
        return self._api(request)

    def _token(self, request: httpx2.Request) -> httpx2.Response:
        form = parse_qs(request.content.decode())
        self.calls.append(f"{request.method} {request.url.path}")
        if request.url.path == "/revoke":
            self.revoked.append(form["token"][0])
            return httpx2.Response(200, json={})
        answer: dict[str, Any] = {"access_token": ACCESS, "expires_in": 3599, "scope": self.scope}
        if form.get("grant_type") == ["authorization_code"]:
            answer["refresh_token"] = REFRESH
            answer["id_token"] = id_token(self.address)
        return httpx2.Response(200, json=answer)

    def _api(self, request: httpx2.Request) -> httpx2.Response:
        assert request.headers["Authorization"] == f"Bearer {ACCESS}"
        path = unquote(request.url.path).removeprefix("/calendar/v3")
        self.calls.append(f"{request.method} {path}")
        body = json.loads(request.content) if request.content else {}
        if body:
            self.bodies.append(body)
        if self.api_status != 200:
            return httpx2.Response(self.api_status, json={"error": {"errors": []}})
        if path == "/calendars" and request.method == "POST":
            self.made += 1
            new = f"c0ffee{self.made:04d}@group.calendar.google.com"
            self.calendars[new] = {}
            return httpx2.Response(200, json={"id": new, "summary": body["summary"]})
        if path == "/freeBusy":
            found = {item["id"]: self.busy.get(item["id"], {"busy": []}) for item in body["items"]}
            return httpx2.Response(200, json={"calendars": found})
        parts = path.split("/")  # "", "calendars", id, ["events", [event]]
        events = self.calendars.get(parts[2])
        if events is None:
            return httpx2.Response(404, json={})
        if len(parts) == 3:
            return httpx2.Response(200, json={"id": parts[2]})
        if request.method == "POST":
            if body["id"] in events:
                return httpx2.Response(409, json={})
            events[body["id"]] = body
            return httpx2.Response(200, json=body)
        if request.method == "DELETE":
            if events.pop(parts[4], None) is None:
                return httpx2.Response(410, json={})
            return httpx2.Response(204)
        raise AssertionError(f"unexpected {request.method} {path}")

    def transport(self) -> httpx2.MockTransport:
        return httpx2.MockTransport(self.route)


REGISTRY = ModelRegistry()
FITS = Fit(ok=True, loaded=False, reason="fits")


class FakeModels:
    def __init__(self) -> None:
        self.registry = REGISTRY
        self.answers: list[str | Exception] = []
        self.requests: list[ChatRequest] = []

    def installed(self) -> set[str] | None:
        return None

    def assess(self, specs: list[ModelSpec]) -> dict[str, Fit]:
        return {s.name: FITS for s in specs}

    def chat(self, request: ChatRequest) -> ChatResult:
        self.requests.append(request)
        answer = self.answers.pop(0) if self.answers else "{}"
        if isinstance(answer, Exception):
            raise answer
        return ChatResult(model=request.model or "", provider="ollama", content=answer)


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> int:
        return self.now


class Stop:
    def __init__(self) -> None:
        self.stopped = False


@pytest.fixture
def fake() -> FakeGoogle:
    google = FakeGoogle()
    google.calendars[CAL_ID] = {}
    return google


@pytest.fixture
def secrets() -> MemorySecretStore:
    store = MemorySecretStore()
    g.save_sign_in(store, mg.SignIn(CLIENT, REFRESH))
    return store


@pytest.fixture
def connected(engine: Engine) -> None:
    store = CalendarStore(engine)
    store.put_meta(ADDRESS_KEY, DECOY)
    store.put_meta(CALENDAR_KEY, CAL_ID)


@pytest.fixture
def models() -> FakeModels:
    return FakeModels()


@pytest.fixture
def stop() -> Stop:
    return Stop()


@pytest.fixture
def gate_clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def gateway(
    engine: Engine, secrets: MemorySecretStore, fake: FakeGoogle, gate_clock: FakeClock
) -> PermissionGateway:
    tools = calendar_tools(engine, secrets, transport=fake.transport(), tz=TZ)
    return PermissionGateway(
        engine, registry=ToolRegistry(tools), verifier=FakeVerifier(), clock=gate_clock
    )


MakeService = Callable[..., CalendarService]


@pytest.fixture
def make_service(
    engine: Engine,
    secrets: MemorySecretStore,
    gateway: PermissionGateway,
    fake: FakeGoogle,
    models: FakeModels,
    stop: Stop,
) -> MakeService:
    def make(*, with_models: bool = True) -> CalendarService:
        return CalendarService(
            engine,
            secrets,
            gateway,
            connector(engine, secrets, transport=fake.transport()),
            stopped=lambda: stop.stopped,
            models=models if with_models else None,
            clock=Clock(),
            today=lambda: TODAY,
            tz=TZ,
        )

    return make


@pytest.fixture
def service(make_service: MakeService, connected: None) -> CalendarService:
    return make_service()


def approve(gateway: PermissionGateway, approval_id: str | None) -> str:
    assert approval_id is not None
    record = gateway.get(approval_id)
    assert record is not None
    gateway.approve(approval_id, record.operation_hash, evidence_for(record.operation_hash))
    return record.operation_hash
