"""Cloud usage and limits.

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-30

``cloud_usage``: one row per approved cloud send (ADR-0023), keyed by the operation's hash so the
same approval can't be counted, or sent, twice. The row is reserved before the request goes out, in
the same transaction that checks the limits, and finished with the real token counts and outcome.
The text is never stored. ``tier`` can only be 'free': enabling a paid tier needs a new migration.

``cloud_limits``: only the limits the owner changed with ``syrion cloud limits``; every other model
uses the defaults in the model registry.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "cloud_usage",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("operation_hash", sa.String(length=64), nullable=False),
        sa.Column("at", sa.Integer(), nullable=False),
        sa.Column("finished_at", sa.Integer(), nullable=True),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=128), nullable=False),
        sa.Column("tier", sa.String(length=8), nullable=False),
        sa.Column("outcome", sa.String(length=16), nullable=False),
        sa.Column("error_code", sa.String(length=32), nullable=True),
        sa.Column("prompt_tokens", sa.Integer(), nullable=False),
        sa.Column("completion_tokens", sa.Integer(), nullable=False),
        sa.Column("paid_equivalent_micro_usd", sa.Integer(), nullable=False),
        sa.Column("charged_micro_usd", sa.Integer(), nullable=False),
        sa.CheckConstraint("tier IN ('free')", name="ck_cloud_usage_tier"),
        sa.CheckConstraint(
            "outcome IN ('reserved', 'ok', 'error', 'cancelled')", name="ck_cloud_usage_outcome"
        ),
        sa.CheckConstraint(
            "(outcome = 'error') = (error_code IS NOT NULL)", name="ck_cloud_usage_error_code"
        ),
        sa.CheckConstraint(
            "(outcome = 'reserved') = (finished_at IS NULL)", name="ck_cloud_usage_finished"
        ),
        sa.CheckConstraint(
            "tier <> 'free' OR charged_micro_usd = 0", name="ck_cloud_usage_free_charge"
        ),
        sa.CheckConstraint(
            "prompt_tokens >= 0 AND completion_tokens >= 0 AND paid_equivalent_micro_usd >= 0 "
            "AND charged_micro_usd >= 0",
            name="ck_cloud_usage_counts",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("operation_hash", name="uq_cloud_usage_operation_hash"),
    )
    op.create_index("ix_cloud_usage_model_at", "cloud_usage", ["provider", "model", "at"])
    op.create_table(
        "cloud_limits",
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=128), nullable=False),
        sa.Column("daily_requests", sa.Integer(), nullable=False),
        sa.Column("daily_tokens", sa.Integer(), nullable=True),
        sa.Column("spend_cap_micro_usd", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "daily_requests >= 0 AND (daily_tokens IS NULL OR daily_tokens >= 0) "
            "AND spend_cap_micro_usd >= 0",
            name="ck_cloud_limits_counts",
        ),
        sa.PrimaryKeyConstraint("provider", "model"),
    )


def downgrade() -> None:
    op.drop_table("cloud_limits")
    op.drop_index("ix_cloud_usage_model_at", table_name="cloud_usage")
    op.drop_table("cloud_usage")
