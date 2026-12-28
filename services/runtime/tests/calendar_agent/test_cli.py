"""``syrion calendar connect|disconnect|status`` (ADR-0067), with a fake Google."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import Engine, select

from syrion_runtime.calendar_agent import cli
from syrion_runtime.calendar_agent import google as g
from syrion_runtime.calendar_agent.event import check
from syrion_runtime.calendar_agent.store import ADDRESS_KEY, CALENDAR_KEY, CalendarStore
from syrion_runtime.credentials import MemorySecretStore
from syrion_runtime.mail import google as mg
from syrion_runtime.mail.store import ADDRESS_KEY as MAIL_ADDRESS_KEY
from syrion_runtime.mail.store import MailStore
from syrion_runtime.storage.models import AuditEvent
from tests.calendar_agent.conftest import CLIENT, DECOY, LUNCH, REFRESH, FakeGoogle


class FakeListener:
    redirect_uri = "http://127.0.0.1:5555"

    def __init__(self) -> None:
        self.checked = False

    def wait(self, pkce: mg.Pkce, *, check: object = None) -> str:
        self.checked = check is g.check_scope
        return "auth-code"


@pytest.fixture
def client_file(tmp_path: Path) -> Path:
    path = tmp_path / "client.json"
    installed = {"client_id": CLIENT.client_id, "client_secret": CLIENT.client_secret}
    path.write_text(json.dumps({"installed": installed}), encoding="utf-8")
    return path


def _connect(
    engine: Engine,
    store: MemorySecretStore,
    fake: FakeGoogle,
    file: Path | None,
    answer: str = "yes",
) -> tuple[int, list[str], list[str]]:
    said: list[str] = []
    opened: list[str] = []
    listener = FakeListener()
    code = cli.connect(
        engine,
        store,
        file,
        ask=lambda _: answer,
        say=said.append,
        open_browser=opened.append,
        listener=listener,  # type: ignore[arg-type]
        transport=fake.transport(),
    )
    if code == cli.EXIT_OK:
        assert listener.checked
    return code, said, opened


def _events(engine: Engine, kind: str) -> int:
    with engine.connect() as c:
        return len(c.execute(select(AuditEvent.type).where(AuditEvent.type == kind)).all())


def test_connect_makes_the_syrion_calendar_and_keeps_the_sign_in(
    engine: Engine, client_file: Path
) -> None:
    store, fake = MemorySecretStore(), FakeGoogle()
    code, said, opened = _connect(engine, store, fake, client_file)
    assert code == 0
    assert opened[0].startswith(mg.AUTH_URL)
    assert "calendar.app.created" in opened[0]
    sign_in = g.load_sign_in(store)
    assert sign_in is not None
    assert sign_in.refresh_token == REFRESH
    meta = CalendarStore(engine)
    assert meta.meta(ADDRESS_KEY) == DECOY
    assert meta.meta(CALENDAR_KEY) in fake.calendars
    assert fake.made == 1
    assert any("Share" in line or "share" in line for line in said)
    assert _events(engine, "calendar.connected") == 1
    assert mg.load_sign_in(store) is None  # Mail's sign-in is untouched


def test_connecting_again_reuses_the_calendar(engine: Engine, client_file: Path) -> None:
    store, fake = MemorySecretStore(), FakeGoogle()
    _connect(engine, store, fake, client_file)
    first = CalendarStore(engine).meta(CALENDAR_KEY)
    code, said, _ = _connect(engine, store, fake, client_file)
    assert code == 0
    assert CalendarStore(engine).meta(CALENDAR_KEY) == first
    assert fake.made == 1
    assert any("made before" in line for line in said)


def test_a_different_account_forgets_the_old_events(engine: Engine, client_file: Path) -> None:
    store, fake = MemorySecretStore(), FakeGoogle()
    _connect(engine, store, fake, client_file)
    CalendarStore(engine).add("a" * 32, check(LUNCH), source="pc", read_by=None, now=1)
    fake.address = "other.decoy@gmail.com"
    code, said, _ = _connect(engine, store, fake, client_file)
    assert code == 0
    assert fake.made == 2
    assert CalendarStore(engine).listing() == []
    assert any("Forgot 1 events" in line for line in said)


def test_a_no_ends_the_sign_in_at_google(engine: Engine, client_file: Path) -> None:
    store, fake = MemorySecretStore(), FakeGoogle()
    code, _, _ = _connect(engine, store, fake, client_file, answer="no")
    assert code == cli.EXIT_BROKEN
    assert fake.revoked == [REFRESH]
    assert g.load_sign_in(store) is None
    assert CalendarStore(engine).meta(CALENDAR_KEY) is None


def test_mails_client_is_reused_and_a_different_account_is_pointed_out(
    engine: Engine,
) -> None:
    store, fake = MemorySecretStore(), FakeGoogle()
    code, said, _ = _connect(engine, store, fake, None)
    assert code == cli.EXIT_BROKEN
    assert any("Mail isn't connected" in line for line in said)
    mg.save_sign_in(store, mg.SignIn(CLIENT, "1//mail-refresh-abcdef"))
    MailStore(engine).put_meta(MAIL_ADDRESS_KEY, "mail.decoy@gmail.com")
    code, said, _ = _connect(engine, store, fake, None)
    assert code == 0
    assert any("a different account" in line for line in said)


def test_google_refusing_to_make_the_calendar_leaves_nothing(
    engine: Engine, client_file: Path
) -> None:
    store, fake = MemorySecretStore(), FakeGoogle()
    fake.api_status = 403
    code, said, _ = _connect(engine, store, fake, client_file)
    assert code == cli.EXIT_BROKEN
    assert g.load_sign_in(store) is None
    assert fake.revoked == [REFRESH]
    assert any("forbidden" in line for line in said)


def test_disconnect_and_status(engine: Engine, client_file: Path) -> None:
    store, fake = MemorySecretStore(), FakeGoogle()
    _connect(engine, store, fake, client_file)
    said: list[str] = []
    assert cli.status(engine, store, say=said.append) == 0
    assert said[0] == f"Connected:  yes, {DECOY}"
    said.clear()
    assert cli.disconnect(engine, store, say=said.append, transport=fake.transport()) == 0
    assert g.load_sign_in(store) is None
    assert CalendarStore(engine).meta(CALENDAR_KEY) is None
    assert REFRESH in fake.revoked
    assert _events(engine, "calendar.disconnected") == 1
    said.clear()
    cli.status(engine, store, say=said.append)
    assert said[0] == "Connected:  no"
    said.clear()
    assert cli.disconnect(engine, store, say=said.append, transport=fake.transport()) == 0
    assert said == ["Google Calendar wasn't connected."]
