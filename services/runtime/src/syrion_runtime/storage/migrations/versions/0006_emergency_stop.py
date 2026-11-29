"""Emergency stop.

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-29

One row per emergency stop (SECURITY §9). The row whose resumed_at is NULL is the active stop, and
while it exists the gateway refuses to propose, approve or run anything. Triggers allow at most one
active stop, refuse deleting a row, and allow exactly one change to a row: setting its resume, once.
Restarting the runtime changes nothing here, so a stop survives restarts.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TRIGGERS = {
    "emergency_stops_no_delete": (
        "CREATE TRIGGER emergency_stops_no_delete BEFORE DELETE ON emergency_stops "
        "BEGIN SELECT RAISE(ABORT, 'emergency stops are never deleted'); END"
    ),
    "emergency_stops_one_active": (
        "CREATE TRIGGER emergency_stops_one_active BEFORE INSERT ON emergency_stops "
        "WHEN NEW.resumed_at IS NOT NULL "
        "OR EXISTS (SELECT 1 FROM emergency_stops WHERE resumed_at IS NULL) "
        "BEGIN SELECT RAISE(ABORT, 'a stop is already active'); END"
    ),
    "emergency_stops_guarded_update": (
        "CREATE TRIGGER emergency_stops_guarded_update BEFORE UPDATE ON emergency_stops "
        "WHEN OLD.resumed_at IS NOT NULL OR NEW.resumed_at IS NULL "
        "OR NEW.id IS NOT OLD.id OR NEW.source IS NOT OLD.source "
        "OR NEW.reason IS NOT OLD.reason OR NEW.engaged_at IS NOT OLD.engaged_at "
        "BEGIN SELECT RAISE(ABORT, 'illegal emergency stop change'); END"
    ),
}


def upgrade() -> None:
    op.create_table(
        "emergency_stops",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("reason", sa.String(length=256), nullable=True),
        sa.Column("engaged_at", sa.Integer(), nullable=False),
        sa.Column("resumed_at", sa.Integer(), nullable=True),
        sa.Column("resumed_by", sa.String(length=160), nullable=True),
        sa.CheckConstraint(
            "source IN ('cli', 'dashboard', 'tray', 'hotkey')", name="ck_emergency_stops_source"
        ),
        sa.CheckConstraint(
            "(resumed_at IS NULL) = (resumed_by IS NULL)", name="ck_emergency_stops_resumed_pair"
        ),
        sa.CheckConstraint(
            "resumed_at IS NULL OR resumed_at >= engaged_at", name="ck_emergency_stops_resumed"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_emergency_stops_resumed", "emergency_stops", ["resumed_at"])
    for statement in _TRIGGERS.values():
        op.execute(statement)


def downgrade() -> None:
    for name in _TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    op.drop_index("ix_emergency_stops_resumed", table_name="emergency_stops")
    op.drop_table("emergency_stops")
