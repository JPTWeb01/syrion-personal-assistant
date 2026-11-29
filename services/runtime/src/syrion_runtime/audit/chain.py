"""Hash-chained, append-only audit log (SECURITY §10, ADR-0012).

Each event is hashed over its RFC 8785 canonical form, which includes the previous event's hash.
Changing, removing or reordering any event before the newest one breaks every later link.

append_event must run inside the caller's transaction, so a state change and its audit event are
committed together or not at all. Every transaction starts with BEGIN IMMEDIATE, which serializes
appends: two writers can never read the same head and fork the chain.

Known limit: someone who can write the database file can drop the triggers and delete the newest
events; the shorter chain still verifies. Detecting that needs the head hash stored elsewhere.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Connection, RowMapping, insert, select

from syrion_runtime.canonical import CanonicalError, canonical_bytes, sha256_hex
from syrion_runtime.storage.models import AuditEvent

CHAIN_VERSION = 1
GENESIS_HASH = "0" * 64
MAX_DATA_BYTES = 4096
MAX_ACTOR = 160

_TYPE = re.compile(r"^[a-z][a-z_]{0,31}(\.[a-z][a-z_]{0,31}){1,2}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_HEX32 = re.compile(r"^[0-9a-f]{32}$")


class AuditError(ValueError):
    """An event could not be recorded because it is malformed."""


@dataclass(frozen=True, slots=True)
class Event:
    seq: int
    ts: int
    type: str
    actor: str
    approval_id: str | None
    operation_hash: str | None
    data: dict[str, Any]
    prev_hash: str
    hash: str


@dataclass(frozen=True, slots=True)
class VerifyResult:
    ok: bool
    count: int
    head_seq: int
    head_hash: str
    problem: str | None = None
    problem_seq: int | None = None


def event_hash(
    *,
    seq: int,
    ts: int,
    type: str,
    actor: str,
    approval_id: str | None,
    operation_hash: str | None,
    data: Mapping[str, Any],
    prev_hash: str,
) -> str:
    return sha256_hex(
        canonical_bytes(
            {
                "v": CHAIN_VERSION,
                "seq": seq,
                "ts": ts,
                "type": type,
                "actor": actor,
                "approval_id": approval_id,
                "operation_hash": operation_hash,
                "data": dict(data),
                "prev_hash": prev_hash,
            }
        )
    )


def _check(
    type: str,
    actor: str,
    approval_id: str | None,
    operation_hash: str | None,
    data: Mapping[str, Any],
) -> bytes:
    if not _TYPE.fullmatch(type):
        raise AuditError(f"invalid event type {type!r}")
    if not 1 <= len(actor) <= MAX_ACTOR or not actor.isprintable():
        raise AuditError("actor must be 1 to 160 printable characters")
    if approval_id is not None and not _HEX32.fullmatch(approval_id):
        raise AuditError("approval_id must be 32 lowercase hex characters")
    if operation_hash is not None and not _HEX64.fullmatch(operation_hash):
        raise AuditError("operation_hash must be a lowercase SHA-256 hex digest")
    try:
        encoded = canonical_bytes(dict(data))
    except CanonicalError as error:
        raise AuditError(f"invalid event data: {error}") from error
    if len(encoded) > MAX_DATA_BYTES:
        raise AuditError("event data is too large")
    return encoded


def append_event(
    connection: Connection,
    *,
    ts: int,
    type: str,
    actor: str,
    approval_id: str | None = None,
    operation_hash: str | None = None,
    data: Mapping[str, Any] | None = None,
) -> Event:
    """Append one event in the caller's (BEGIN IMMEDIATE) transaction."""
    payload = dict(data or {})
    encoded = _check(type, actor, approval_id, operation_hash, payload)
    head = connection.execute(
        select(AuditEvent.seq, AuditEvent.hash).order_by(AuditEvent.seq.desc()).limit(1)
    ).first()
    seq, prev_hash = (1, GENESIS_HASH) if head is None else (head.seq + 1, head.hash)
    digest = event_hash(
        seq=seq,
        ts=ts,
        type=type,
        actor=actor,
        approval_id=approval_id,
        operation_hash=operation_hash,
        data=payload,
        prev_hash=prev_hash,
    )
    connection.execute(
        insert(AuditEvent).values(
            seq=seq,
            ts=ts,
            type=type,
            actor=actor,
            approval_id=approval_id,
            operation_hash=operation_hash,
            data=encoded.decode("utf-8"),
            prev_hash=prev_hash,
            hash=digest,
        )
    )
    return Event(seq, ts, type, actor, approval_id, operation_hash, payload, prev_hash, digest)


def iter_events(connection: Connection, *, after_seq: int = 0) -> Iterator[Event]:
    table = AuditEvent.__table__
    rows = connection.execute(select(table).where(table.c.seq > after_seq).order_by(table.c.seq))
    for row in rows:
        values = row._mapping
        yield Event(
            seq=values["seq"],
            ts=values["ts"],
            type=values["type"],
            actor=values["actor"],
            approval_id=values["approval_id"],
            operation_hash=values["operation_hash"],
            data=json.loads(values["data"]),
            prev_hash=values["prev_hash"],
            hash=values["hash"],
        )


def _check_row(values: RowMapping, expected_seq: int, prev_hash: str) -> tuple[str | None, str]:
    """Return (problem, recomputed hash) for one stored event."""
    seq = values["seq"]
    if seq != expected_seq:
        return f"expected event #{expected_seq}, found #{seq} (missing events)", ""
    if values["prev_hash"] != prev_hash:
        return "previous-hash link does not match the preceding event", ""
    try:
        data = json.loads(values["data"])
        if not isinstance(data, dict) or canonical_bytes(data).decode() != values["data"]:
            return "event data is not canonical", ""
    except (ValueError, CanonicalError):
        return "event data is not valid JSON", ""
    digest = event_hash(
        seq=seq,
        ts=values["ts"],
        type=values["type"],
        actor=values["actor"],
        approval_id=values["approval_id"],
        operation_hash=values["operation_hash"],
        data=data,
        prev_hash=values["prev_hash"],
    )
    if digest != values["hash"]:
        return "event content does not match its hash", ""
    return None, digest


def verify_chain(connection: Connection) -> VerifyResult:
    """Recompute every link from the first event to the newest."""
    table = AuditEvent.__table__
    expected_seq = 1
    prev_hash = GENESIS_HASH
    count = 0
    for row in connection.execute(select(table).order_by(table.c.seq)):
        values = row._mapping
        seq = values["seq"]
        problem, digest = _check_row(values, expected_seq, prev_hash)
        if problem is not None:
            return VerifyResult(False, count, expected_seq - 1, prev_hash, problem, seq)
        count += 1
        expected_seq += 1
        prev_hash = digest
    return VerifyResult(True, count, expected_seq - 1, prev_hash)
