"""Chat history.

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-29

Conversations and their messages for the dashboard chat (ADR-0020). Kept until the owner deletes
them; there is no automatic expiry. Deleting a conversation deletes its messages (ON DELETE
CASCADE). The audit log records that a deletion happened and how many messages went, never the text.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "conversations",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("title", sa.String(length=120), nullable=False),
        sa.Column("created_at", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.Integer(), nullable=False),
        sa.CheckConstraint("length(id) = 32", name="ck_conversations_id_length"),
        sa.CheckConstraint("updated_at >= created_at", name="ck_conversations_times"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_conversations_updated_at", "conversations", ["updated_at"])

    op.create_table(
        "chat_messages",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("conversation_id", sa.String(length=32), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("tool_calls", sa.Text(), nullable=True),
        sa.Column("model", sa.String(length=128), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("error_code", sa.String(length=32), nullable=True),
        sa.Column("created_at", sa.Integer(), nullable=False),
        sa.CheckConstraint("seq >= 1", name="ck_chat_messages_seq"),
        sa.CheckConstraint("role IN ('user', 'assistant')", name="ck_chat_messages_role"),
        sa.CheckConstraint(
            "status IN ('complete', 'stopped', 'error')", name="ck_chat_messages_status"
        ),
        sa.CheckConstraint("length(content) <= 200000", name="ck_chat_messages_content_length"),
        sa.CheckConstraint(
            "role = 'assistant' OR (model IS NULL AND tool_calls IS NULL AND status = 'complete')",
            name="ck_chat_messages_user_fields",
        ),
        sa.CheckConstraint(
            "role = 'user' OR model IS NOT NULL", name="ck_chat_messages_assistant_model"
        ),
        sa.CheckConstraint(
            "(status = 'error') = (error_code IS NOT NULL)", name="ck_chat_messages_error_code"
        ),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("conversation_id", "seq", name="uq_chat_messages_conversation_seq"),
    )


def downgrade() -> None:
    op.drop_table("chat_messages")
    op.drop_index("ix_conversations_updated_at", table_name="conversations")
    op.drop_table("conversations")
