"""``syrion mail connect|disconnect|status|keep`` (ADR-0064), with a fake Google."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, select

from syrion_runtime.credentials import MemorySecretStore
from syrion_runtime.mail import cli
from syrion_runtime.mail import google as g
from syrion_runtime.mail.checks import Check
from syrion_runtime.mail.parse import parse
from syrion_runtime.mail.store import ADDRESS_KEY, HISTORY_KEY, KEEP_KEY, MailStore
from syrion_runtime.search.chunks import Passage
from syrion_runtime.search.index import SearchIndex
from syrion_runtime.storage.models import AuditEvent
from tests.mail.conftest import CLIENT, DECOY, NOW, REFRESH, FakeGoogle, raw_message


class FakeListener:
    redirect_uri = "http://127.0.0.1:5555"

    def __init__(self) -> None:
        self.pkce: g.Pkce | None = None

    def wait(self, pkce: g.Pkce) -> str:
        self.pkce = pkce
        return "auth-code"


@pytest.fixture
def client_file(tmp_path: Path) -> Path:
    path = tmp_path / "client.json"
    installed = {"client_id": CLIENT.client_id, "client_secret": CLIENT.client_secret}
    path.write_text(json.dumps({"installed": installed}), encoding="utf-8")
    return path


def _connect(
    engine: Engine, store: MemorySecretStore, fake: FakeGoogle, file: Path, answer: str = "yes"
) -> tuple[int, list[str], list[str]]:
    said: list[str] = []
    opened: list[str] = []
    code = cli.connect(
        engine,
        store,
        file,
        ask=lambda _: answer,
        say=said.append,
        open_browser=opened.append,
        listener=FakeListener(),  # type: ignore[arg-type]
        transport=_one_transport(fake),
    )
    return code, said, opened


def _one_transport(fake: FakeGoogle) -> Any:
    """Google and Gmail on one mock: the CLI is given one transport for both."""
    import httpx2

    def route(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "oauth2.googleapis.com":
            return fake.google(request)
        return fake.gmail(request)

    return httpx2.MockTransport(route)


def _events(engine: Engine, kind: str) -> int:
    with engine.connect() as c:
        return len(c.execute(select(AuditEvent.type).where(AuditEvent.type == kind)).all())


def test_connect_keeps_the_sign_in_after_the_owner_confirms(
    engine: Engine, client_file: Path
) -> None:
    store, fake = MemorySecretStore(), FakeGoogle()
    code, said, opened = _connect(engine, store, fake, client_file)
    assert code == 0
    assert opened
    assert opened[0].startswith(g.AUTH_URL)
    sign_in = g.load_sign_in(store)
    assert sign_in is not None
    assert sign_in.refresh_token == REFRESH
    assert MailStore(engine).meta(ADDRESS_KEY) == DECOY
    assert any("syrion sources on mail" in line for line in said)
    assert _events(engine, "mail.connected") == 1
    assert REFRESH not in "\n".join(said)


def test_connect_without_yes_ends_the_sign_in(engine: Engine, client_file: Path) -> None:
    store, fake = MemorySecretStore(), FakeGoogle()
    code, _, _ = _connect(engine, store, fake, client_file, answer="no")
    assert code == 1
    assert g.load_sign_in(store) is None
    assert fake.revoked == [REFRESH]
    assert MailStore(engine).meta(ADDRESS_KEY) is None


def test_connect_refuses_a_bad_file_or_too_much_access(
    engine: Engine, client_file: Path, tmp_path: Path
) -> None:
    store, fake = MemorySecretStore(), FakeGoogle()
    bad = tmp_path / "web.json"
    bad.write_text(json.dumps({"web": {}}), encoding="utf-8")
    assert _connect(engine, store, fake, bad)[0] == 1
    assert _connect(engine, store, fake, tmp_path / "missing.json")[0] == 1
    fake.scope = "https://mail.google.com/"
    assert _connect(engine, store, fake, client_file)[0] == 1
    assert g.load_sign_in(store) is None


def test_a_different_account_replaces_the_old_ones_mail(engine: Engine, client_file: Path) -> None:
    store, fake = MemorySecretStore(), FakeGoogle()
    mail_store = MailStore(engine)
    mail_store.put_meta(ADDRESS_KEY, "old.decoy@gmail.com")
    mail_store.put_meta(HISTORY_KEY, "55")
    mail = parse(raw_message("a1"))
    assert mail is not None
    mail_store.add(mail, Check("safe"), NOW)
    code, said, _ = _connect(engine, store, fake, client_file)
    assert code == 0
    assert mail_store.counts()["total"] == 0
    assert mail_store.meta(HISTORY_KEY) is None
    assert any("old.decoy@gmail.com" in line for line in said)


def test_disconnect_revokes_and_deletes_everything(engine: Engine) -> None:
    store, fake = MemorySecretStore(), FakeGoogle()
    g.save_sign_in(store, g.SignIn(CLIENT, REFRESH))
    mail_store = MailStore(engine)
    mail_store.put_meta(ADDRESS_KEY, DECOY)
    mail = parse(raw_message("a1"))
    assert mail is not None
    mail_store.add(mail, Check("safe"), NOW)
    SearchIndex(engine).put(
        "mail",
        "a1",
        sha256="0" * 64,
        size=1,
        mtime=1,
        classification="private",
        passages=[Passage("Ana: Lunch", "Are you free?")],
    )
    said: list[str] = []
    assert cli.disconnect(engine, store, say=said.append, transport=_one_transport(fake)) == 0
    assert fake.revoked == [REFRESH]
    assert g.load_sign_in(store) is None
    assert mail_store.counts()["total"] == 0
    assert mail_store.meta(ADDRESS_KEY) is None
    assert SearchIndex(engine).documents("mail") == {}
    assert _events(engine, "mail.disconnected") == 1
    assert "Deleted 1 messages" in said[-1]


def test_status_and_keep(engine: Engine) -> None:
    said: list[str] = []
    assert cli.status(engine, MemorySecretStore(), say=said.append) == 0
    assert said[0].endswith("no")
    assert cli.keep(engine, 3, say=said.append) == 1
    assert cli.keep(engine, 60, say=said.append) == 0
    assert MailStore(engine).meta(KEEP_KEY) == "60"
    assert _events(engine, "mail.keep") == 1
