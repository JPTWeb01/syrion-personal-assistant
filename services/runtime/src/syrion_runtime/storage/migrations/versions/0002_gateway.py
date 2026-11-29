"""Permission Gateway: operations and approvals, with integrity triggers.

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-28

The legal status transitions are written out here rather than imported, so a later code change
cannot alter what an applied migration created. tests/gateway/test_storage.py checks this list
against syrion_runtime.gateway.status.TRANSITIONS.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STATUSES = (
    "pending",
    "approved",
    "denied",
    "expired",
    "cancelled",
    "consumed",
    "executed",
    "failed",
)

ALLOWED_TRANSITIONS = (
    ("approved", "cancelled"),
    ("approved", "consumed"),
    ("approved", "expired"),
    ("consumed", "executed"),
    ("consumed", "failed"),
    ("pending", "approved"),
    ("pending", "cancelled"),
    ("pending", "denied"),
    ("pending", "expired"),
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    op.create_table(
        "operations",
        sa.Column("hash", sa.String(length=64), nullable=False),
        sa.Column("canonical", sa.LargeBinary(), nullable=False),
        sa.Column("agent_id", sa.String(length=160), nullable=False),
        sa.Column("tool", sa.String(length=160), nullable=False),
        sa.Column("risk_tier", sa.String(length=2), nullable=False),
        sa.Column("created_at", sa.Integer(), nullable=False),
        sa.Column("expires_at", sa.Integer(), nullable=False),
        sa.CheckConstraint("length(hash) = 64", name="ck_operations_hash_length"),
        sa.CheckConstraint(_in("risk_tier", ("R0", "R1", "R2")), name="ck_operations_risk_tier"),
        sa.CheckConstraint("expires_at > created_at", name="ck_operations_expiry"),
        sa.PrimaryKeyConstraint("hash"),
    )
    op.create_table(
        "approvals",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("operation_hash", sa.String(length=64), nullable=False),
        sa.Column("agent_id", sa.String(length=160), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("expires_at", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.Integer(), nullable=False),
        sa.Column("decided_at", sa.Integer(), nullable=True),
        sa.Column("decided_by", sa.String(length=256), nullable=True),
        sa.Column("consumed_at", sa.Integer(), nullable=True),
        sa.Column("finished_at", sa.Integer(), nullable=True),
        sa.Column("result_hash", sa.String(length=64), nullable=True),
        sa.Column("reason", sa.String(length=256), nullable=True),
        sa.CheckConstraint(_in("status", STATUSES), name="ck_approvals_status"),
        sa.ForeignKeyConstraint(["operation_hash"], ["operations.hash"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("operation_hash"),
    )
    op.create_index("ix_approvals_status_expires", "approvals", ["status", "expires_at"])

    # An approved operation can never change or disappear.
    op.execute(
        "CREATE TRIGGER operations_no_update BEFORE UPDATE ON operations "
        "BEGIN SELECT RAISE(ABORT, 'operations are immutable'); END"
    )
    op.execute(
        "CREATE TRIGGER operations_no_delete BEFORE DELETE ON operations "
        "BEGIN SELECT RAISE(ABORT, 'operations are immutable'); END"
    )
    # Approval records keep their binding and their history.
    op.execute(
        "CREATE TRIGGER approvals_binding_fixed "
        "BEFORE UPDATE OF id, operation_hash, agent_id, expires_at ON approvals "
        "BEGIN SELECT RAISE(ABORT, 'approval binding is immutable'); END"
    )
    op.execute(
        "CREATE TRIGGER approvals_no_delete BEFORE DELETE ON approvals "
        "BEGIN SELECT RAISE(ABORT, 'approvals cannot be deleted'); END"
    )
    pairs = ", ".join(f"('{old}', '{new}')" for old, new in ALLOWED_TRANSITIONS)
    op.execute(
        "CREATE TRIGGER approvals_legal_transition BEFORE UPDATE OF status ON approvals "
        f"WHEN (OLD.status, NEW.status) NOT IN (VALUES {pairs}) "
        "BEGIN SELECT RAISE(ABORT, 'illegal approval status transition'); END"
    )


def downgrade() -> None:
    op.drop_index("ix_approvals_status_expires", table_name="approvals")
    op.drop_table("approvals")
    op.drop_table("operations")
