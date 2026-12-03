"""The website check: the owner's sites and their last checks.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-03

ADR-0039, part 7d. ``websites``: one row per site the owner added with a passkey on the PC, as
``https://<host>``, ticked or not, and how often it is checked. ``website_checks``: the result of
each check, at most the last 24 per site (the runtime deletes older ones), and gone with its site.
Only new tables: nothing that exists is changed.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "websites",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("url", sa.String(length=270), nullable=False),
        sa.Column("enabled", sa.Integer(), nullable=False),
        sa.Column("every", sa.Integer(), nullable=False),
        sa.Column("added_at", sa.Integer(), nullable=False),
        sa.CheckConstraint("length(id) = 32", name="ck_websites_id_length"),
        sa.CheckConstraint("url LIKE 'https://%'", name="ck_websites_url_https"),
        sa.CheckConstraint("enabled IN (0, 1)", name="ck_websites_enabled"),
        sa.CheckConstraint("every IN (900, 3600, 21600, 86400)", name="ck_websites_every"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("url", name="uq_websites_url"),
    )
    op.create_table(
        "website_checks",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("site_id", sa.String(length=32), nullable=False),
        sa.Column("checked_at", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("status", sa.Integer(), nullable=True),
        sa.Column("ms", sa.Integer(), nullable=True),
        sa.Column("cert_days", sa.Integer(), nullable=True),
        sa.Column("detail", sa.String(length=32), nullable=True),
        sa.CheckConstraint(
            "state IN ('up', 'soon', 'expiring', 'down')", name="ck_website_checks_state"
        ),
        sa.ForeignKeyConstraint(["site_id"], ["websites.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_website_checks_site_at", "website_checks", ["site_id", "checked_at"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_website_checks_site_at", table_name="website_checks")
    op.drop_table("website_checks")
    op.drop_table("websites")
