"""ORM models. Every table is created by an Alembic migration; tests check the two match.

operations and approvals are guarded by triggers created in migration 0002 (no update or delete of
operations, only legal status transitions on approvals). Triggers are not part of this metadata."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class RuntimeMeta(Base):
    __tablename__ = "runtime_meta"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String(1024))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.current_timestamp()
    )


APPROVAL_STATUSES = (
    "pending",
    "approved",
    "denied",
    "expired",
    "cancelled",
    "consumed",
    "executed",
    "failed",
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class Operation(Base):
    """A frozen OperationRequest: its canonical bytes and the SHA-256 of those bytes."""

    __tablename__ = "operations"
    __table_args__ = (
        CheckConstraint("length(hash) = 64", name="ck_operations_hash_length"),
        CheckConstraint(_in("risk_tier", ("R0", "R1", "R2")), name="ck_operations_risk_tier"),
        CheckConstraint("expires_at > created_at", name="ck_operations_expiry"),
    )

    hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    canonical: Mapped[bytes] = mapped_column(LargeBinary)
    agent_id: Mapped[str] = mapped_column(String(160))
    tool: Mapped[str] = mapped_column(String(160))
    risk_tier: Mapped[str] = mapped_column(String(2))
    created_at: Mapped[int] = mapped_column(Integer)  # Unix seconds, UTC
    expires_at: Mapped[int] = mapped_column(Integer)


class Approval(Base):
    """The mutable approval record for one operation. agent_id and expires_at are copied from the
    operation so the consume statement can check them in its WHERE clause."""

    __tablename__ = "approvals"
    __table_args__ = (
        CheckConstraint(_in("status", APPROVAL_STATUSES), name="ck_approvals_status"),
        Index("ix_approvals_status_expires", "status", "expires_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    operation_hash: Mapped[str] = mapped_column(
        String(64), ForeignKey("operations.hash"), unique=True
    )
    agent_id: Mapped[str] = mapped_column(String(160))
    status: Mapped[str] = mapped_column(String(16))
    expires_at: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[int] = mapped_column(Integer)
    decided_at: Mapped[int | None] = mapped_column(Integer)
    decided_by: Mapped[str | None] = mapped_column(String(256))
    consumed_at: Mapped[int | None] = mapped_column(Integer)
    finished_at: Mapped[int | None] = mapped_column(Integer)
    result_hash: Mapped[str | None] = mapped_column(String(64))
    reason: Mapped[str | None] = mapped_column(String(256))


class AuditEvent(Base):
    """One link of the hash-chained audit log (SECURITY §10). Written only through
    syrion_runtime.audit.append_event; migration 0003 adds triggers that block UPDATE and DELETE."""

    __tablename__ = "audit_events"
    __table_args__ = (
        CheckConstraint("seq >= 1", name="ck_audit_events_seq"),
        CheckConstraint("length(hash) = 64", name="ck_audit_events_hash_length"),
        CheckConstraint("length(prev_hash) = 64", name="ck_audit_events_prev_hash_length"),
        Index("ix_audit_events_approval", "approval_id"),
    )

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    ts: Mapped[int] = mapped_column(Integer)  # Unix seconds, UTC
    type: Mapped[str] = mapped_column(String(64))
    actor: Mapped[str] = mapped_column(String(160))
    approval_id: Mapped[str | None] = mapped_column(String(32))
    operation_hash: Mapped[str | None] = mapped_column(String(64))
    data: Mapped[str] = mapped_column(Text)  # RFC 8785 canonical JSON object
    prev_hash: Mapped[str] = mapped_column(String(64), unique=True)
    hash: Mapped[str] = mapped_column(String(64), unique=True)
