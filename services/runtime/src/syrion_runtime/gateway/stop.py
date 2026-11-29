"""Emergency stop (SECURITY §9, ADR-0015).

Engaging a stop is one BEGIN IMMEDIATE transaction: it records the stop, cancels every pending or
approved operation, and writes the audit events. The gateway checks for an active stop inside each
transaction that proposes, approves or consumes, so once a stop commits nothing new can start.
Operations already consumed are running and cannot be taken back; they are reported as in flight.

Anyone with a shell on the PC, and a signed-in dashboard, can engage a stop: stopping only takes
authority away. Resuming gives it back, so it needs a fresh passkey assertion whose challenge is
``resume_challenge(stop_id)``. The challenge carries its own type label, so it never equals an
approval bundle hash, and it names one stop, so a resume signed for an earlier stop is refused.
"""

from __future__ import annotations

import logging
import re
import secrets
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import Connection, Engine, insert, select, update

from syrion_runtime.audit.chain import MAX_ACTOR, append_event
from syrion_runtime.canonical import canonical_bytes, sha256_hex
from syrion_runtime.gateway.errors import ApprovalError, GatewayError
from syrion_runtime.gateway.status import ApprovalStatus
from syrion_runtime.gateway.verifier import ApprovalVerifier, RejectAllVerifier
from syrion_runtime.storage.models import STOP_SOURCES, Approval, EmergencyStop, Operation

logger = logging.getLogger(__name__)

Clock = Callable[[], datetime]
StopSource = Literal["cli", "dashboard", "tray", "hotkey"]
StopCode = Literal["not_stopped", "stale_stop", "verification_failed"]
Listener = Callable[[str], None]

RESUME_TYPE = "syrion.resume"
CANCEL_REASON = "emergency_stop"
MAX_STOP_REASON = 256
MAX_IN_FLIGHT = 100
OWNER = "owner"
_OPEN = (ApprovalStatus.PENDING.value, ApprovalStatus.APPROVED.value)
_HEX32 = re.compile(r"^[0-9a-f]{32}$")


class StopError(GatewayError):
    """A refused resume. ``code`` is safe to return to the browser and to log."""

    def __init__(self, code: StopCode, detail: str = "") -> None:
        super().__init__(code, detail)


def resume_challenge(stop_id: str) -> str:
    """The hash a passkey signs to end exactly this stop."""
    return sha256_hex(canonical_bytes({"type": RESUME_TYPE, "version": 1, "stop": stop_id}))


def active_stop_id(connection: Connection) -> str | None:
    """The active stop's id, read on the caller's connection (and so inside its transaction)."""
    return connection.execute(
        select(EmergencyStop.id).where(EmergencyStop.resumed_at.is_(None))
    ).scalar_one_or_none()


def check_reason(reason: str | None) -> str | None:
    if reason is None:
        return None
    reason = reason.strip()
    if not reason:
        return None
    if len(reason) > MAX_STOP_REASON or not reason.isprintable():
        raise ValueError(f"reason must be printable text of at most {MAX_STOP_REASON} characters")
    return reason


@dataclass(frozen=True, slots=True)
class InFlight:
    """An operation consumed before the stop: it is running and could not be cancelled."""

    approval_id: str
    agent_id: str
    tool: str
    consumed_at: int


@dataclass(frozen=True, slots=True)
class StopState:
    stop_id: str
    source: str
    reason: str | None
    engaged_at: int
    in_flight: list[InFlight]


@dataclass(frozen=True, slots=True)
class EngageResult:
    stop_id: str
    already_stopped: bool
    cancelled: int
    in_flight: list[InFlight]


class EmergencyStops:
    def __init__(
        self,
        engine: Engine,
        *,
        verifier: ApprovalVerifier | None = None,
        clock: Clock | None = None,
    ) -> None:
        self._engine = engine
        self._verifier: ApprovalVerifier = verifier if verifier is not None else RejectAllVerifier()
        self._clock = clock or (lambda: datetime.now(UTC))
        self._listeners: list[Listener] = []

    def _now(self) -> int:
        now = self._clock()
        if now.tzinfo is None:
            raise ValueError("the clock must return aware datetimes")
        return int(now.timestamp())

    def add_listener(self, listener: Listener) -> None:
        """Call ``listener(stop_id)`` after a new stop commits, to cancel in-process work such as
        model requests (Phase 3). A failing listener is logged and never undoes the stop."""
        self._listeners.append(listener)

    # -- engage ------------------------------------------------------------------------------

    def engage(
        self, source: StopSource, reason: str | None = None, *, actor: str = OWNER
    ) -> EngageResult:
        if source not in STOP_SOURCES:
            raise ValueError(f"unknown stop source: {source}")
        reason = check_reason(reason)
        now = self._now()
        with self._engine.begin() as connection:
            existing = active_stop_id(connection)
            if existing is not None:
                append_event(
                    connection,
                    ts=now,
                    type="stop.repeated",
                    actor=actor,
                    data={"stop": existing, "source": source},
                )
                in_flight = _in_flight(connection)
                result = EngageResult(existing, True, 0, in_flight)
            else:
                stop_id = secrets.token_hex(16)
                connection.execute(
                    insert(EmergencyStop).values(
                        id=stop_id, source=source, reason=reason, engaged_at=now
                    )
                )
                cancelled = connection.execute(
                    update(Approval)
                    .where(Approval.status.in_(_OPEN))
                    .values(
                        status=ApprovalStatus.CANCELLED.value,
                        reason=CANCEL_REASON,
                        updated_at=now,
                    )
                    .returning(Approval.id, Approval.operation_hash)
                ).all()
                in_flight = _in_flight(connection)
                append_event(
                    connection,
                    ts=now,
                    type="stop.engaged",
                    actor=actor,
                    data={
                        "stop": stop_id,
                        "source": source,
                        "cancelled": len(cancelled),
                        "in_flight": len(in_flight),
                    },
                )
                for approval_id, operation_hash in sorted(cancelled):
                    append_event(
                        connection,
                        ts=now,
                        type="approval.cancelled",
                        actor=actor,
                        approval_id=approval_id,
                        operation_hash=operation_hash,
                        data={"reason": CANCEL_REASON, "stop": stop_id},
                    )
                result = EngageResult(stop_id, False, len(cancelled), in_flight)
        if result.already_stopped:
            logger.warning(
                "emergency stop requested again: stop=%s source=%s", result.stop_id, source
            )
            return result
        logger.warning(
            "EMERGENCY STOP engaged: stop=%s source=%s cancelled=%d in_flight=%d",
            result.stop_id,
            source,
            result.cancelled,
            len(result.in_flight),
        )
        for listener in self._listeners:
            try:
                listener(result.stop_id)
            except Exception:
                logger.exception("stop listener failed: stop=%s", result.stop_id)
        return result

    # -- read --------------------------------------------------------------------------------

    def status(self) -> StopState | None:
        with self._engine.connect() as connection:
            row = connection.execute(
                select(
                    EmergencyStop.id,
                    EmergencyStop.source,
                    EmergencyStop.reason,
                    EmergencyStop.engaged_at,
                ).where(EmergencyStop.resumed_at.is_(None))
            ).first()
            if row is None:
                return None
            return StopState(row.id, row.source, row.reason, row.engaged_at, _in_flight(connection))

    # -- resume ------------------------------------------------------------------------------

    def resume_challenge(self) -> tuple[str, str]:
        """The active stop's id and the challenge a passkey must sign to end it."""
        with self._engine.connect() as connection:
            stop_id = active_stop_id(connection)
        if stop_id is None:
            raise StopError("not_stopped")
        return stop_id, resume_challenge(stop_id)

    def resume(self, stop_id: str, evidence: object) -> str:
        """End the active stop if ``evidence`` is a passkey assertion over its resume challenge.

        The check, the verifier (which advances the passkey's counter) and the change run in one
        BEGIN IMMEDIATE transaction. Returns who resumed. Operations cancelled by the stop stay
        cancelled; agents propose them again.
        """
        with self._refusals_audited(stop_id):
            now = self._now()
            with self._engine.begin() as connection:
                active = active_stop_id(connection)
                if active is None:
                    raise StopError("not_stopped")
                if active != stop_id:
                    raise StopError("stale_stop")
                try:
                    resumer = self._verifier.verify(connection, resume_challenge(stop_id), evidence)
                except ApprovalError as error:
                    raise StopError("verification_failed", error.detail) from None
                if not 1 <= len(resumer) <= MAX_ACTOR or not resumer.isprintable():
                    raise StopError("verification_failed", "verifier returned an invalid id")
                changed = connection.execute(
                    update(EmergencyStop)
                    .where(EmergencyStop.id == stop_id, EmergencyStop.resumed_at.is_(None))
                    .values(resumed_at=now, resumed_by=resumer)
                ).rowcount
                if changed != 1:  # pragma: no cover - checked above under the write lock
                    raise StopError("not_stopped")
                append_event(
                    connection, ts=now, type="stop.resumed", actor=resumer, data={"stop": stop_id}
                )
        logger.warning("emergency stop resumed: stop=%s by=%s", stop_id, resumer)
        return resumer

    @contextmanager
    def _refusals_audited(self, stop_id: str) -> Iterator[None]:
        try:
            yield
        except StopError as error:
            data: dict[str, str] = {"code": error.code}
            if _HEX32.fullmatch(stop_id):
                data["stop"] = stop_id
            with self._engine.begin() as connection:
                append_event(
                    connection, ts=self._now(), type="stop.resume_refused", actor=OWNER, data=data
                )
            raise


def _in_flight(connection: Connection) -> list[InFlight]:
    rows = connection.execute(
        select(Approval.id, Approval.agent_id, Operation.tool, Approval.consumed_at)
        .join(Operation, Operation.hash == Approval.operation_hash)
        .where(Approval.status == ApprovalStatus.CONSUMED.value)
        .order_by(Approval.consumed_at, Approval.id)
        .limit(MAX_IN_FLIGHT)
    ).all()
    return [InFlight(row.id, row.agent_id, row.tool, row.consumed_at or 0) for row in rows]
