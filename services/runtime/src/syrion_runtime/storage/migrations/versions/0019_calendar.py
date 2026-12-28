"""The Calendar agent: events Syrion suggests and the owner approves onto the Syrion calendar.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-28

ADR-0067. ``calendar_events``: one row per event typed on the Calendar page or in Chat. It goes on
the Syrion calendar in the decoy Google account only after the owner approves its card, and comes
off the same way. Backups keep the table.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "calendar_events",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.Integer(), nullable=False),
        sa.Column("source", sa.String(length=8), nullable=False),
        sa.Column("status", sa.String(length=10), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("start_date", sa.String(length=10), nullable=False),
        sa.Column("start_time", sa.String(length=5), nullable=True),
        sa.Column("end_date", sa.String(length=10), nullable=False),
        sa.Column("end_time", sa.String(length=5), nullable=True),
        sa.Column("location", sa.String(length=200), server_default="", nullable=False),
        sa.Column("notes", sa.String(length=1000), server_default="", nullable=False),
        sa.Column("reminder", sa.Integer(), nullable=True),
        sa.Column("read_by", sa.String(length=64), nullable=True),
        sa.Column("approval_id", sa.String(length=32), nullable=True),
        sa.Column("operation_hash", sa.String(length=64), nullable=True),
        sa.Column("problem", sa.String(length=40), nullable=True),
        sa.Column("added_at", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "status IN ('suggested', 'waiting', 'added', 'removing', 'removed', 'discarded')",
            name="ck_calendar_events_status",
        ),
        sa.CheckConstraint(
            "source IN ('pc', 'phone', 'chat', 'mail', 'receipt')",
            name="ck_calendar_events_source",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_calendar_events_start", "calendar_events", ["start_date"], unique=False)
    op.create_index("ix_calendar_events_status", "calendar_events", ["status"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_calendar_events_status", table_name="calendar_events")
    op.drop_index("ix_calendar_events_start", table_name="calendar_events")
    op.drop_table("calendar_events")
