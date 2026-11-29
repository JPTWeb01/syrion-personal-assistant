"""PermissionGateway: the only path from an agent's proposal to a tool execution (SECURITY §3).

Every state change is one conditional UPDATE inside a BEGIN IMMEDIATE transaction (see
storage.database.create_db_engine). The WHERE clause carries every condition: the right id, hash,
agent, status and an unexpired deadline. Exactly one row must change, or the step is refused. When
it is refused, a separate read works out why, so the reason never decides the outcome.

Every state change writes its audit event in the same transaction (SECURITY §10), so a change is
never committed without its record. Refused steps are recorded in a transaction of their own.
Audit events carry identifiers, hashes and reason codes only, never parameters or content.
"""

from __future__ import annotations

import hmac
import logging
import re
import secrets
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, NoReturn

from pydantic import ValidationError
from sqlalchemy import Connection, Engine, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.sql.dml import Update

from syrion_runtime.audit.chain import MAX_ACTOR, append_event
from syrion_runtime.canonical import sha256_hex
from syrion_runtime.gateway.errors import ApprovalError, ProposalError
from syrion_runtime.gateway.operation import (
    AGENT_ID_PATTERN,
    DEFAULT_TTL,
    MAX_OPERATION_BYTES,
    MAX_TTL,
    SCHEMA_VERSION,
    OperationProposal,
    OperationRequest,
)
from syrion_runtime.gateway.status import ApprovalStatus
from syrion_runtime.gateway.tools import ToolRegistry
from syrion_runtime.gateway.verifier import ApprovalVerifier, RejectAllVerifier
from syrion_runtime.storage.models import Approval, Operation

logger = logging.getLogger(__name__)

Clock = Callable[[], datetime]

MAX_REASON = 256
OWNER = "owner"
RUNTIME = "runtime"
INVALID_AGENT = "invalid-agent-id"
_OPEN = (ApprovalStatus.PENDING.value, ApprovalStatus.APPROVED.value)
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_HEX32 = re.compile(r"^[0-9a-f]{32}$")
_AGENT = re.compile(AGENT_ID_PATTERN)


def system_clock() -> datetime:
    return datetime.now(UTC)


def _ts(moment: datetime) -> int:
    return int(moment.timestamp())


def _is_sha256_hex(value: str) -> bool:
    return _HEX64.fullmatch(value) is not None


def _or_none(value: str, pattern: re.Pattern[str]) -> str | None:
    """Caller-supplied identifiers go into the audit log only when well formed."""
    return value if pattern.fullmatch(value) else None


def _agent_actor(agent_id: str) -> str:
    return agent_id if _AGENT.fullmatch(agent_id) else INVALID_AGENT


def _check_reason(reason: str) -> str:
    if not 1 <= len(reason) <= MAX_REASON:
        raise ValueError(f"reason must be 1 to {MAX_REASON} characters")
    return reason


class _IntegrityError(Exception):
    """The stored operation failed verification while being consumed."""


@dataclass(frozen=True, slots=True)
class PendingApproval:
    approval_id: str
    operation_hash: str
    operation: OperationRequest


@dataclass(frozen=True, slots=True)
class ApprovalRecord:
    approval_id: str
    operation_hash: str
    agent_id: str
    status: ApprovalStatus
    expires_at: datetime
    decided_by: str | None
    reason: str | None
    result_hash: str | None


@dataclass(frozen=True, slots=True)
class _AuditEntry:
    type: str
    actor: str
    approval_id: str | None
    operation_hash: str | None = None
    data: Mapping[str, Any] | None = None


class PermissionGateway:
    def __init__(
        self,
        engine: Engine,
        *,
        registry: ToolRegistry | None = None,
        verifier: ApprovalVerifier | None = None,
        clock: Clock = system_clock,
        ttl: timedelta = DEFAULT_TTL,
    ) -> None:
        if not timedelta(0) < ttl <= MAX_TTL:
            raise ValueError(f"ttl must be positive and at most {MAX_TTL}")
        self._engine = engine
        self._registry = registry if registry is not None else ToolRegistry()
        self._verifier: ApprovalVerifier = verifier if verifier is not None else RejectAllVerifier()
        self._clock = clock
        self._ttl = ttl

    def _now(self) -> datetime:
        now = self._clock()
        if now.tzinfo is None:
            raise ValueError("the gateway clock must return aware datetimes")
        return now.astimezone(UTC).replace(microsecond=0)

    # -- propose -----------------------------------------------------------------------------

    def propose(self, proposal: OperationProposal) -> PendingApproval:
        try:
            return self._propose(proposal)
        except ProposalError as error:
            self._record(
                _AuditEntry(
                    "operation.refused",
                    proposal.agent_id,
                    None,
                    data={"code": error.code, "tool": proposal.tool},
                )
            )
            raise

    def _propose(self, proposal: OperationProposal) -> PendingApproval:
        tool = self._registry.get(proposal.tool)
        if tool is None:
            raise ProposalError("unknown_tool", proposal.tool)
        try:
            tool.validate(proposal)
        except ValueError as error:
            raise ProposalError("invalid_params", str(error)) from error

        now = self._now()
        try:
            operation = OperationRequest.model_validate(
                {
                    **proposal.model_dump(mode="json"),
                    "schema_version": SCHEMA_VERSION,
                    "risk_tier": tool.risk_tier,
                    "reversible": tool.reversible,
                    "created_at": now,
                    "expires_at": now + self._ttl,
                    "nonce": secrets.token_urlsafe(16),
                }
            )
        except ValidationError as error:
            raise ProposalError("invalid_request", str(error)) from error

        canonical = operation.canonical()
        if len(canonical) > MAX_OPERATION_BYTES:
            raise ProposalError("too_large", f"{len(canonical)} bytes")
        operation_hash = sha256_hex(canonical)
        approval_id = secrets.token_hex(16)

        try:
            with self._engine.begin() as connection:
                connection.execute(
                    insert(Operation).values(
                        hash=operation_hash,
                        canonical=canonical,
                        agent_id=operation.agent_id,
                        tool=operation.tool,
                        risk_tier=operation.risk_tier.value,
                        created_at=_ts(operation.created_at),
                        expires_at=_ts(operation.expires_at),
                    )
                )
                connection.execute(
                    insert(Approval).values(
                        id=approval_id,
                        operation_hash=operation_hash,
                        agent_id=operation.agent_id,
                        status=ApprovalStatus.PENDING.value,
                        expires_at=_ts(operation.expires_at),
                        updated_at=_ts(now),
                    )
                )
                self._append(
                    connection,
                    now,
                    _AuditEntry(
                        "operation.proposed",
                        operation.agent_id,
                        approval_id,
                        operation_hash,
                        {"tool": operation.tool, "risk_tier": operation.risk_tier.value},
                    ),
                )
        except IntegrityError as error:
            raise ProposalError("duplicate", operation_hash) from error

        logger.info(
            "operation proposed: approval=%s hash=%s agent=%s tool=%s tier=%s",
            approval_id,
            operation_hash,
            operation.agent_id,
            operation.tool,
            operation.risk_tier.value,
        )
        return PendingApproval(approval_id, operation_hash, operation)

    # -- decide ------------------------------------------------------------------------------

    def approve(self, approval_id: str, operation_hash: str, evidence: object) -> None:
        """Approve a pending operation. The verifier checks evidence bound to operation_hash."""
        with self._refusals_audited("approve", OWNER, approval_id, operation_hash):
            record = self.get(approval_id)
            if record is None:
                raise ApprovalError("not_found")
            if not hmac.compare_digest(record.operation_hash, operation_hash):
                raise ApprovalError("hash_mismatch")
            approver = self._verifier.verify(operation_hash, evidence)
            if not 1 <= len(approver) <= MAX_ACTOR or not approver.isprintable():
                raise ApprovalError(
                    "verification_failed", "verifier returned an invalid approver id"
                )

            now = self._now()
            changed = self._transition(
                update(Approval)
                .where(
                    Approval.id == approval_id,
                    Approval.operation_hash == operation_hash,
                    Approval.status == ApprovalStatus.PENDING.value,
                    Approval.expires_at > _ts(now),
                )
                .values(
                    status=ApprovalStatus.APPROVED.value,
                    decided_at=_ts(now),
                    decided_by=approver,
                    updated_at=_ts(now),
                ),
                now,
                _AuditEntry("approval.approved", approver, approval_id, operation_hash),
            )
            if not changed:
                self._refuse(approval_id, operation_hash, None, ApprovalStatus.PENDING)
        logger.info("operation approved: approval=%s by=%s", approval_id, approver)

    def deny(self, approval_id: str, operation_hash: str, reason: str = "denied by owner") -> None:
        _check_reason(reason)
        with self._refusals_audited("deny", OWNER, approval_id, operation_hash):
            now = self._now()
            changed = self._transition(
                update(Approval)
                .where(
                    Approval.id == approval_id,
                    Approval.operation_hash == operation_hash,
                    Approval.status == ApprovalStatus.PENDING.value,
                )
                .values(
                    status=ApprovalStatus.DENIED.value,
                    decided_at=_ts(now),
                    reason=reason,
                    updated_at=_ts(now),
                ),
                now,
                _AuditEntry(
                    "approval.denied", OWNER, approval_id, operation_hash, {"reason": reason}
                ),
            )
            if not changed:
                self._refuse(approval_id, operation_hash, None, ApprovalStatus.PENDING)
        logger.info("operation denied: approval=%s", approval_id)

    def cancel(self, approval_id: str, reason: str, *, actor: str = OWNER) -> None:
        """Cancel before consumption (owner cancel, emergency stop, superseded)."""
        _check_reason(reason)
        with self._refusals_audited("cancel", actor, approval_id, None):
            now = self._now()
            if not self._cancel(approval_id, reason, actor, now):
                self._missing_or_invalid(approval_id)
        logger.info("operation cancelled: approval=%s reason=%s", approval_id, reason)

    def _cancel(self, approval_id: str, reason: str, actor: str, now: datetime) -> bool:
        return self._transition(
            update(Approval)
            .where(Approval.id == approval_id, Approval.status.in_(_OPEN))
            .values(status=ApprovalStatus.CANCELLED.value, reason=reason, updated_at=_ts(now)),
            now,
            _AuditEntry("approval.cancelled", actor, approval_id, data={"reason": reason}),
        )

    # -- consume and finish ------------------------------------------------------------------

    def consume(self, approval_id: str, operation_hash: str, agent_id: str) -> OperationRequest:
        """Use an approval exactly once and return the frozen operation to execute.

        The caller executes what this returns, never arguments the agent supplies again.
        """
        with self._refusals_audited("consume", _agent_actor(agent_id), approval_id, operation_hash):
            now = self._now()
            try:
                operation = self._consume_in_transaction(approval_id, operation_hash, agent_id, now)
            except _IntegrityError as problem:
                self._quarantine(approval_id, operation_hash, str(problem), now)
                raise ApprovalError("integrity_error", str(problem)) from None
            if operation is None:
                self._refuse(approval_id, operation_hash, agent_id, ApprovalStatus.APPROVED)
        logger.info("approval consumed: approval=%s", approval_id)
        return operation

    def _consume_in_transaction(
        self, approval_id: str, operation_hash: str, agent_id: str, now: datetime
    ) -> OperationRequest | None:
        """The atomic step. Raising _IntegrityError rolls the consumption back."""
        with self._engine.begin() as connection:
            result = connection.execute(
                update(Approval)
                .where(
                    Approval.id == approval_id,
                    Approval.status == ApprovalStatus.APPROVED.value,
                    Approval.expires_at > _ts(now),
                    Approval.operation_hash == operation_hash,
                    Approval.agent_id == agent_id,
                )
                .values(
                    status=ApprovalStatus.CONSUMED.value,
                    consumed_at=_ts(now),
                    updated_at=_ts(now),
                )
            )
            if result.rowcount != 1:
                return None
            operation = self._load_frozen(connection, operation_hash, agent_id)
            self._append(
                connection,
                now,
                _AuditEntry("approval.consumed", agent_id, approval_id, operation_hash),
            )
            return operation

    def _quarantine(
        self, approval_id: str, operation_hash: str, problem: str, now: datetime
    ) -> None:
        """Record a failed integrity check and cancel the approval, in one transaction."""
        logger.error("integrity check failed: approval=%s %s", approval_id, problem)
        with self._engine.begin() as connection:
            self._append(
                connection,
                now,
                _AuditEntry(
                    "approval.integrity_error",
                    RUNTIME,
                    approval_id,
                    operation_hash,
                    {"problem": problem[:MAX_REASON]},
                ),
            )
            cancelled = connection.execute(
                update(Approval)
                .where(Approval.id == approval_id, Approval.status.in_(_OPEN))
                .values(
                    status=ApprovalStatus.CANCELLED.value,
                    reason="integrity_error",
                    updated_at=_ts(now),
                )
            )
            if cancelled.rowcount == 1:
                self._append(
                    connection,
                    now,
                    _AuditEntry(
                        "approval.cancelled",
                        RUNTIME,
                        approval_id,
                        data={"reason": "integrity_error"},
                    ),
                )

    def mark_executed(self, approval_id: str, result_hash: str) -> None:
        if not _is_sha256_hex(result_hash):
            raise ValueError("result_hash must be a lowercase SHA-256 hex digest")
        self._finish(approval_id, ApprovalStatus.EXECUTED, result_hash=result_hash)

    def mark_failed(self, approval_id: str, reason: str) -> None:
        self._finish(approval_id, ApprovalStatus.FAILED, reason=_check_reason(reason))

    def expire_stale(self) -> int:
        """Mark every pending or approved operation past its deadline as expired."""
        now = self._now()
        with self._engine.begin() as connection:
            expired = connection.execute(
                update(Approval)
                .where(Approval.status.in_(_OPEN), Approval.expires_at <= _ts(now))
                .values(status=ApprovalStatus.EXPIRED.value, updated_at=_ts(now))
                .returning(Approval.id, Approval.operation_hash)
            ).all()
            for approval_id, operation_hash in sorted(expired):
                self._append(
                    connection,
                    now,
                    _AuditEntry("approval.expired", RUNTIME, approval_id, operation_hash),
                )
        return len(expired)

    # -- read --------------------------------------------------------------------------------

    def get(self, approval_id: str) -> ApprovalRecord | None:
        table = Approval.__table__
        with self._engine.begin() as connection:
            row = connection.execute(select(table).where(table.c.id == approval_id)).first()
        if row is None:
            return None
        values = row._mapping
        return ApprovalRecord(
            approval_id=values["id"],
            operation_hash=values["operation_hash"],
            agent_id=values["agent_id"],
            status=ApprovalStatus(values["status"]),
            expires_at=datetime.fromtimestamp(values["expires_at"], UTC),
            decided_by=values["decided_by"],
            reason=values["reason"],
            result_hash=values["result_hash"],
        )

    # -- internals ---------------------------------------------------------------------------

    @staticmethod
    def _append(connection: Connection, now: datetime, entry: _AuditEntry) -> None:
        append_event(
            connection,
            ts=_ts(now),
            type=entry.type,
            actor=entry.actor,
            approval_id=entry.approval_id,
            operation_hash=entry.operation_hash,
            data=entry.data,
        )

    def _record(self, entry: _AuditEntry) -> None:
        """Record an event that has no state change of its own (a refusal)."""
        now = self._now()
        with self._engine.begin() as connection:
            self._append(connection, now, entry)

    def _transition(self, statement: Update, now: datetime, entry: _AuditEntry) -> bool:
        """Apply a conditional UPDATE and, if exactly one row changed, its audit event."""
        with self._engine.begin() as connection:
            if connection.execute(statement).rowcount != 1:
                return False
            self._append(connection, now, entry)
            return True

    @contextmanager
    def _refusals_audited(
        self, step: str, actor: str, approval_id: str, operation_hash: str | None
    ) -> Iterator[None]:
        try:
            yield
        except ApprovalError as error:
            if error.code != "integrity_error":  # already recorded by _quarantine
                self._record(
                    _AuditEntry(
                        "approval.refused",
                        actor,
                        _or_none(approval_id, _HEX32),
                        None if operation_hash is None else _or_none(operation_hash, _HEX64),
                        {"step": step, "code": error.code},
                    )
                )
            raise

    def _missing_or_invalid(self, approval_id: str) -> NoReturn:
        raise ApprovalError("not_found" if self.get(approval_id) is None else "invalid_state")

    def _finish(
        self,
        approval_id: str,
        status: ApprovalStatus,
        *,
        result_hash: str | None = None,
        reason: str | None = None,
    ) -> None:
        data = {"result_hash": result_hash} if result_hash is not None else {"reason": reason}
        with self._refusals_audited("finish", RUNTIME, approval_id, None):
            now = self._now()
            changed = self._transition(
                update(Approval)
                .where(
                    Approval.id == approval_id,
                    Approval.status == ApprovalStatus.CONSUMED.value,
                )
                .values(
                    status=status.value,
                    finished_at=_ts(now),
                    result_hash=result_hash,
                    reason=reason,
                    updated_at=_ts(now),
                ),
                now,
                _AuditEntry(f"operation.{status.value}", RUNTIME, approval_id, data=data),
            )
            if not changed:
                self._missing_or_invalid(approval_id)
        logger.info("operation %s: approval=%s", status.value, approval_id)

    @staticmethod
    def _load_frozen(
        connection: Connection, operation_hash: str, agent_id: str
    ) -> OperationRequest:
        canonical = connection.execute(
            select(Operation.canonical).where(Operation.hash == operation_hash)
        ).scalar_one_or_none()
        if canonical is None:
            raise _IntegrityError("operation row missing")
        if not hmac.compare_digest(sha256_hex(canonical), operation_hash):
            raise _IntegrityError("stored bytes do not match the approved hash")
        try:
            operation = OperationRequest.from_canonical(canonical)
        except ValueError as error:
            raise _IntegrityError(f"stored operation is invalid: {error}") from error
        if operation.agent_id != agent_id:
            raise _IntegrityError("stored operation belongs to another agent")
        return operation

    def _refuse(
        self,
        approval_id: str,
        operation_hash: str,
        agent_id: str | None,
        expected: ApprovalStatus,
    ) -> NoReturn:
        """Explain a refused step, mark the approval expired if that is the reason, then raise."""
        now = self._now()
        record = self.get(approval_id)
        if record is None:
            raise ApprovalError("not_found")
        if not hmac.compare_digest(record.operation_hash, operation_hash):
            raise ApprovalError("hash_mismatch")
        if agent_id is not None and record.agent_id != agent_id:
            raise ApprovalError("agent_mismatch")
        if record.status is ApprovalStatus.EXPIRED:
            raise ApprovalError("expired")
        if record.status is not expected:
            raise ApprovalError("invalid_state", record.status.value)
        if record.expires_at <= now:
            self._transition(
                update(Approval)
                .where(Approval.id == approval_id, Approval.status == record.status.value)
                .values(status=ApprovalStatus.EXPIRED.value, updated_at=_ts(now)),
                now,
                _AuditEntry("approval.expired", RUNTIME, approval_id, operation_hash),
            )
            raise ApprovalError("expired")
        raise ApprovalError("invalid_state", "refused")  # pragma: no cover - raced with a writer
