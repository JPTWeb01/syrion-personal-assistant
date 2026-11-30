"""Paired relay devices.

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-30

``relay_devices``: one row per device paired through the relay (ADR-0025). It holds the device's
X25519 public key, the passkey it registered for the relay's RP ID and the last sequence number of
each direction, which only ever go up. The envelope keys are in Credential Manager. Revoked, never
deleted, like passkeys.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "relay_devices",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("label", sa.String(length=64), nullable=False),
        sa.Column("public_key", sa.LargeBinary(), nullable=False),
        sa.Column("passkey_id", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.Integer(), nullable=False),
        sa.Column("revoked_at", sa.Integer(), nullable=True),
        sa.Column("in_seq", sa.Integer(), nullable=False),
        sa.Column("out_seq", sa.Integer(), nullable=False),
        sa.Column("status_seq", sa.Integer(), nullable=False),
        sa.CheckConstraint("length(id) = 32", name="ck_relay_devices_id_length"),
        sa.CheckConstraint("length(public_key) = 32", name="ck_relay_devices_public_key_length"),
        sa.CheckConstraint(
            "in_seq >= 0 AND out_seq >= 0 AND status_seq >= 0", name="ck_relay_devices_seq"
        ),
        sa.ForeignKeyConstraint(["passkey_id"], ["passkeys.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("passkey_id", name="uq_relay_devices_passkey_id"),
    )
    # Sequence numbers never go backwards, whatever writes the row.
    op.execute(
        """
        CREATE TRIGGER relay_devices_seq_forward
        BEFORE UPDATE OF in_seq, out_seq, status_seq ON relay_devices
        WHEN NEW.in_seq < OLD.in_seq OR NEW.out_seq < OLD.out_seq
            OR NEW.status_seq < OLD.status_seq
        BEGIN
            SELECT RAISE(ABORT, 'relay sequence numbers never go backwards');
        END
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER relay_devices_seq_forward")
    op.drop_table("relay_devices")
