"""Chat message attachments.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-02

``chat_messages.attachment``: what the owner attached to a message (ADR-0032), as JSON
``{kind, title, text}``, so a conversation reopened later still has it. Only an owner's message
can have one. It is deleted with its conversation, under the same secure_delete as the text.

One ``ALTER TABLE ... ADD COLUMN``: existing rows get NULL and nothing is copied or rewritten.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE chat_messages ADD COLUMN attachment TEXT "
        "CONSTRAINT ck_chat_messages_attachment "
        "CHECK (attachment IS NULL OR (role = 'user' AND length(attachment) <= 100000))"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE chat_messages DROP COLUMN attachment")
