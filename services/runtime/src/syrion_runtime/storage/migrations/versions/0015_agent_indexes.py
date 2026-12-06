"""Indexes for the Agents page.

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-06

Phase 10, performance. The Agents page asks, for each agent, for its approvals and its audit events
of the last days. Without an index on the agent, each question read the whole of ``approvals`` and
most of ``audit_events``: about a second for the page after five years of use at the owner's pace.
Two indexes only: no row is changed, and the audit log's UPDATE and DELETE triggers are untouched.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_approvals_agent_updated", "approvals", ["agent_id", "updated_at"])
    op.create_index("ix_audit_events_actor_type_ts", "audit_events", ["actor", "type", "ts"])


def downgrade() -> None:
    op.drop_index("ix_audit_events_actor_type_ts", table_name="audit_events")
    op.drop_index("ix_approvals_agent_updated", table_name="approvals")
