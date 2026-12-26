"""What the Mail agent keeps (ADR-0064)."""

from __future__ import annotations

from sqlalchemy import Engine

from syrion_runtime.mail.checks import Check
from syrion_runtime.mail.parse import parse
from syrion_runtime.mail.store import KEEP_KEY, MailStore
from tests.mail.conftest import NOW, raw_message


def _add(store: MailStore, message_id: str, verdict: str = "safe", **kwargs: object) -> None:
    mail = parse(raw_message(message_id, **kwargs))  # type: ignore[arg-type]
    assert mail is not None
    store.add(mail, Check(verdict, ("why",) if verdict != "safe" else ()), NOW)  # type: ignore[arg-type]


def test_a_message_is_kept_once_and_its_sender_remembered(engine: Engine) -> None:
    store = MailStore(engine)
    assert store.first_contact("ana@example.com") is True
    _add(store, "a1")
    _add(store, "a1")
    assert store.known(["a1", "b2"]) == {"a1"}
    assert store.first_contact("ana@example.com") is False
    assert store.counts()["total"] == 1


def test_lists_filter_by_verdict_and_category(engine: Engine) -> None:
    store = MailStore(engine)
    _add(store, "a1")
    _add(store, "b2", "suspicious", subject="Win a prize")
    store.set_summary("a1", category="bills", summary="Pay it.", model="m", check=Check("safe"))
    assert [m.id for m in store.messages(verdict="suspicious")] == ["b2"]
    assert [m.id for m in store.messages(category="bills")] == ["a1"]
    assert [m.id for m in store.messages(category="unsorted")] == ["b2"]
    assert [m.id for m in store.search_terms("prize")] == ["b2"]
    assert [m.id for m in store.for_index()] == ["a1"]  # suspicious mail is never indexed
    counts = store.counts()
    assert counts["verdicts"]["suspicious"] == 1
    assert counts["categories"]["bills"] == 1
    assert counts["categories"]["unsorted"] == 1


def test_the_days_kept_are_checked(engine: Engine) -> None:
    store = MailStore(engine)
    assert store.keep_days() == 30
    store.put_meta(KEEP_KEY, "3")
    assert store.keep_days() == 30  # out of range: the default
    store.put_meta(KEEP_KEY, "90")
    assert store.keep_days() == 90


def test_clear_forgets_everything(engine: Engine) -> None:
    store = MailStore(engine)
    _add(store, "a1")
    with engine.begin() as connection:
        assert store.clear(connection) == 1
    assert store.counts()["total"] == 0
    assert store.first_contact("ana@example.com") is True
