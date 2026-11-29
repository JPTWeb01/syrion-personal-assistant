"""The hash chain: appending, verifying, and every kind of tampering it must catch."""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from syrion_runtime.audit import (
    GENESIS_HASH,
    AuditError,
    VerifyResult,
    append_event,
    iter_events,
    verify_chain,
)
from syrion_runtime.audit.chain import event_hash
from syrion_runtime.storage.database import create_db_engine, upgrade_to_head

HASH = "ab" * 32
APPROVAL = "cd" * 16


@pytest.fixture
def database_url(tmp_path: Path) -> str:
    url = f"sqlite:///{(tmp_path / 'audit.db').as_posix()}"
    upgrade_to_head(url)
    return url


@pytest.fixture
def engine(database_url: str) -> Iterator[Engine]:
    engine = create_db_engine(database_url)
    yield engine
    engine.dispose()


def _append(connection: Connection, n: int) -> None:
    append_event(
        connection,
        ts=1_000 + n,
        type="test.event",
        actor="research",
        approval_id=APPROVAL,
        operation_hash=HASH,
        data={"n": n, "reason": "ok"},
    )


def _fill(engine: Engine, count: int = 5) -> None:
    for n in range(count):
        with engine.begin() as connection:
            _append(connection, n)


def _verify(engine: Engine) -> VerifyResult:
    with engine.connect() as connection:
        return verify_chain(connection)


def _drop_triggers(engine: Engine) -> None:
    """What an attacker with write access to the file can do."""
    with engine.begin() as connection:
        connection.execute(text("DROP TRIGGER audit_events_no_update"))
        connection.execute(text("DROP TRIGGER audit_events_no_delete"))


def _tamper(engine: Engine, statement: str) -> None:
    _drop_triggers(engine)
    with engine.begin() as connection:
        connection.exec_driver_sql(statement)  # raw SQL: JSON colons are not bind parameters


# -- appending and verifying -------------------------------------------------------------------


def test_empty_chain_verifies(engine: Engine) -> None:
    result = _verify(engine)
    assert result.ok
    assert result.count == 0
    assert result.head_hash == GENESIS_HASH


def test_events_link_to_their_predecessor(engine: Engine) -> None:
    _fill(engine, 3)
    with engine.connect() as connection:
        events = list(iter_events(connection))
        result = verify_chain(connection)
    assert [e.seq for e in events] == [1, 2, 3]
    assert events[0].prev_hash == GENESIS_HASH
    assert events[1].prev_hash == events[0].hash
    assert events[2].prev_hash == events[1].hash
    assert events[0].data == {"n": 0, "reason": "ok"}
    assert result.ok
    assert result.count == 3
    assert result.head_seq == 3
    assert result.head_hash == events[2].hash


def test_event_rolls_back_with_its_transaction(engine: Engine) -> None:
    _fill(engine, 1)
    connection = engine.connect()
    try:
        transaction = connection.begin()
        _append(connection, 99)
        transaction.rollback()  # the state change failed
    finally:
        connection.close()
    with engine.connect() as connection:
        assert [e.seq for e in iter_events(connection)] == [1]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("type", "Bad Type"),
        ("type", "single"),
        ("actor", ""),
        ("actor", "x" * 161),
        ("actor", "line\nbreak"),
        ("approval_id", "not-an-id"),
        ("operation_hash", HASH.upper()),
        ("data", {"amount": 1.5}),
        ("data", {"blob": "x" * 5000}),
    ],
)
def test_malformed_events_are_refused(engine: Engine, field: str, value: object) -> None:
    event: dict[str, object] = {
        "ts": 1,
        "type": "test.event",
        "actor": "research",
        "approval_id": None,
        "operation_hash": None,
        "data": {},
        field: value,
    }
    with pytest.raises(AuditError), engine.begin() as connection:
        append_event(connection, **event)  # type: ignore[arg-type]


def test_concurrent_writers_build_one_chain(database_url: str, engine: Engine) -> None:
    workers, per_worker = 8, 10
    barrier = threading.Barrier(workers)
    errors: list[BaseException] = []

    def write() -> None:
        own = create_db_engine(database_url)
        try:
            barrier.wait()
            for n in range(per_worker):
                with own.begin() as connection:
                    _append(connection, n)
        except BaseException as error:  # noqa: BLE001 - reported by the assertion below
            errors.append(error)
        finally:
            own.dispose()

    threads = [threading.Thread(target=write) for _ in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert errors == []
    result = _verify(engine)
    assert result.ok
    assert result.count == workers * per_worker


# -- the database refuses changes --------------------------------------------------------------


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE audit_events SET actor = 'someone-else'",
        "UPDATE audit_events SET hash = hash",
        "DELETE FROM audit_events",
        "DELETE FROM audit_events WHERE seq = (SELECT max(seq) FROM audit_events)",
    ],
)
def test_triggers_make_the_log_append_only(engine: Engine, statement: str) -> None:
    _fill(engine, 2)
    with (
        pytest.raises(DBAPIError, match="audit events are append-only"),
        engine.begin() as connection,
    ):
        connection.execute(text(statement))


def test_a_fork_cannot_be_inserted(engine: Engine) -> None:
    _fill(engine, 2)
    with pytest.raises(IntegrityError), engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO audit_events (seq, ts, type, actor, data, prev_hash, hash) "
                "SELECT 3, ts, type, actor, data, prev_hash, :h FROM audit_events WHERE seq = 2"
            ),
            {"h": "ef" * 32},
        )


# -- verification catches tampering ------------------------------------------------------------


@pytest.mark.parametrize(
    ("statement", "problem"),
    [
        ("UPDATE audit_events SET actor = 'writer' WHERE seq = 3", "does not match its hash"),
        ("UPDATE audit_events SET ts = ts + 1 WHERE seq = 3", "does not match its hash"),
        ("UPDATE audit_events SET type = 'test.other' WHERE seq = 3", "does not match its hash"),
        ("UPDATE audit_events SET approval_id = NULL WHERE seq = 3", "does not match its hash"),
        (
            """UPDATE audit_events SET data = '{"n":2,"reason":"forged"}' WHERE seq = 3""",
            "does not match its hash",
        ),
        (
            """UPDATE audit_events SET data = '{"reason":"ok", "n":2}' WHERE seq = 3""",
            "not canonical",
        ),
        ("UPDATE audit_events SET data = 'not json' WHERE seq = 3", "not valid JSON"),
        ("DELETE FROM audit_events WHERE seq = 3", "missing events"),
        ("DELETE FROM audit_events WHERE seq = 1", "missing events"),
    ],
)
def test_tampering_is_detected(engine: Engine, statement: str, problem: str) -> None:
    _fill(engine, 5)
    _tamper(engine, statement)
    result = _verify(engine)
    assert not result.ok
    assert result.problem is not None
    assert problem in result.problem


def test_rehashing_an_edited_event_breaks_the_next_link(engine: Engine) -> None:
    _fill(engine, 5)
    with engine.connect() as connection:
        third = next(e for e in iter_events(connection) if e.seq == 3)
    forged = event_hash(
        seq=3,
        ts=third.ts,
        type=third.type,
        actor="writer",
        approval_id=third.approval_id,
        operation_hash=third.operation_hash,
        data=third.data,
        prev_hash=third.prev_hash,
    )
    _drop_triggers(engine)
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE audit_events SET actor = 'writer', hash = :h WHERE seq = 3"), {"h": forged}
        )
    result = _verify(engine)
    assert not result.ok
    assert result.problem_seq == 4
    assert "previous-hash link" in (result.problem or "")


def test_reordered_events_are_detected(engine: Engine) -> None:
    _fill(engine, 5)
    _drop_triggers(engine)
    with engine.begin() as connection:
        connection.execute(text("UPDATE audit_events SET seq = 100 WHERE seq = 2"))
        connection.execute(text("UPDATE audit_events SET seq = 2 WHERE seq = 3"))
        connection.execute(text("UPDATE audit_events SET seq = 3 WHERE seq = 100"))
    result = _verify(engine)
    assert not result.ok
    assert result.problem_seq == 2


def test_known_limit_removing_the_newest_events_goes_unnoticed(engine: Engine) -> None:
    """Documented in SECURITY §10: only an external copy of the head hash detects this."""
    _fill(engine, 5)
    before = _verify(engine)
    _tamper(engine, "DELETE FROM audit_events WHERE seq >= 4")
    after = _verify(engine)
    assert after.ok
    assert after.count == 3
    assert after.head_hash != before.head_hash


# -- the hashed format (ADR-0012) --------------------------------------------------------------

VECTOR = {
    "seq": 1,
    "ts": 1767225600,
    "type": "operation.proposed",
    "actor": "research",
    "approval_id": APPROVAL,
    "operation_hash": HASH,
    "data": {"tool": "files.read", "risk_tier": "R0"},
    "prev_hash": GENESIS_HASH,
}
VECTOR_PREIMAGE = (
    '{"actor":"research","approval_id":"' + APPROVAL + '",'
    '"data":{"risk_tier":"R0","tool":"files.read"},'
    '"operation_hash":"' + HASH + '","prev_hash":"' + GENESIS_HASH + '",'
    '"seq":1,"ts":1767225600,"type":"operation.proposed","v":1}'
)


def test_known_answer_vector() -> None:
    """Pins the format: any change to the hashed fields is a new chain version."""
    expected = hashlib.sha256(VECTOR_PREIMAGE.encode()).hexdigest()
    assert expected == "d9e16be6fce716b78988d23246a0e30ca2131f6a1e2d4da722cc0050f4fb7f1f"
    assert event_hash(**VECTOR) == expected  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("seq", 2),
        ("ts", 1767225601),
        ("type", "operation.refused"),
        ("actor", "writer"),
        ("approval_id", None),
        ("operation_hash", None),
        ("data", {"tool": "files.read", "risk_tier": "R1"}),
        ("prev_hash", HASH),
    ],
)
def test_every_field_is_hashed(field: str, value: object) -> None:
    assert event_hash(**{**VECTOR, field: value}) != event_hash(**VECTOR)  # type: ignore[arg-type]
