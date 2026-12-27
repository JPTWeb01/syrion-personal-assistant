"""The Receipts agent: receipts the owner uploads, their cleaned pictures and what was read.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-27

ADR-0065. ``receipts``: one row per receipt uploaded from the PC or a paired phone. The picture is
stored as a plain JPEG the runtime saved again (no location or other hidden data), with what the
local vision model read from it and what the owner corrected and confirmed. Amounts are whole
cents. Backups keep the table: receipts have no other copy.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "receipts",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("added_at", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.Integer(), nullable=False),
        sa.Column("source", sa.String(length=8), nullable=False),
        sa.Column("image", sa.LargeBinary(), nullable=False),
        sa.Column("image_sha256", sa.String(length=64), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=12), nullable=False),
        sa.Column("merchant", sa.String(length=120), server_default="", nullable=False),
        sa.Column("date", sa.String(length=10), nullable=True),
        sa.Column("currency", sa.String(length=3), server_default="CAD", nullable=False),
        sa.Column("subtotal", sa.Integer(), nullable=True),
        sa.Column("gst", sa.Integer(), nullable=True),
        sa.Column("pst", sa.Integer(), nullable=True),
        sa.Column("hst", sa.Integer(), nullable=True),
        sa.Column("tip", sa.Integer(), nullable=True),
        sa.Column("total", sa.Integer(), nullable=True),
        sa.Column("payment", sa.String(length=8), server_default="", nullable=False),
        sa.Column("category", sa.String(length=16), nullable=True),
        sa.Column("items", sa.Text(), server_default="[]", nullable=False),
        sa.Column("note", sa.String(length=500), server_default="", nullable=False),
        sa.Column("warnings", sa.Text(), server_default="[]", nullable=False),
        sa.Column("read_by", sa.String(length=64), nullable=True),
        sa.Column("tries", sa.Integer(), server_default="0", nullable=False),
        sa.Column("confirmed_at", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "status IN ('waiting', 'read', 'failed', 'confirmed')", name="ck_receipts_status"
        ),
        sa.CheckConstraint("source IN ('pc', 'phone')", name="ck_receipts_source"),
        sa.CheckConstraint(
            "payment IN ('', 'cash', 'debit', 'credit', 'other')", name="ck_receipts_payment"
        ),
        sa.CheckConstraint(
            "category IS NULL OR category IN ('groceries', 'dining', 'fuel', 'transport', "
            "'shopping', 'household', 'health', 'bills', 'entertainment', 'travel', 'other')",
            name="ck_receipts_category",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("image_sha256"),
    )
    op.create_index("ix_receipts_added", "receipts", ["added_at"], unique=False)
    op.create_index("ix_receipts_date", "receipts", ["date"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_receipts_date", table_name="receipts")
    op.drop_index("ix_receipts_added", table_name="receipts")
    op.drop_table("receipts")
