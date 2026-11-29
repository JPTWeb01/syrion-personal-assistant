"""Allowed folders for the file tools.

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-29

One row per folder the owner added with ``syrion roots add``: PRIVATE folders file tools may read,
RESTRICTED folders they must never touch. Triggers keep a root's path and classification fixed and
make removal permanent; rows are never deleted, so the audit log always resolves a root id.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TRIGGERS = {
    "roots_no_delete": (
        "CREATE TRIGGER roots_no_delete BEFORE DELETE ON roots "
        "BEGIN SELECT RAISE(ABORT, 'roots are removed, never deleted'); END"
    ),
    "roots_guarded_update": (
        "CREATE TRIGGER roots_guarded_update BEFORE UPDATE ON roots "
        "WHEN OLD.removed_at IS NOT NULL "
        "OR NEW.id IS NOT OLD.id OR NEW.path IS NOT OLD.path "
        "OR NEW.path_key IS NOT OLD.path_key "
        "OR NEW.classification IS NOT OLD.classification "
        "OR NEW.created_at IS NOT OLD.created_at "
        "BEGIN SELECT RAISE(ABORT, 'illegal root change'); END"
    ),
}


def upgrade() -> None:
    op.create_table(
        "roots",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("path", sa.String(length=1024), nullable=False),
        sa.Column("path_key", sa.String(length=1024), nullable=False),
        sa.Column("classification", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.Integer(), nullable=False),
        sa.Column("removed_at", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "classification IN ('private', 'restricted')", name="ck_roots_classification"
        ),
        sa.CheckConstraint(
            "removed_at IS NULL OR removed_at >= created_at", name="ck_roots_removed"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ux_roots_active_path",
        "roots",
        ["path_key"],
        unique=True,
        sqlite_where=sa.text("removed_at IS NULL"),
    )
    for statement in _TRIGGERS.values():
        op.execute(statement)


def downgrade() -> None:
    for name in _TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    op.drop_index("ux_roots_active_path", table_name="roots")
    op.drop_table("roots")
