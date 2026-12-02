"""Chat search: the local index and the sources an answer was given.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-02

ADR-0033. ``search_docs`` holds one row per indexed note or past conversation, with the SHA-256
it had when indexed; ``search_chunks`` its passages, each with an embedding (float32 bytes, or
NULL until the embedding model is there). ``search_fts`` is an FTS5 index over the passages'
headings and text for keyword search, kept in step by triggers. Deleting a conversation deletes
its document, and a document's passages go with it.

``chat_messages.sources``: the passages an answer was given, as JSON, on assistant messages only.
An ``ADD COLUMN``: existing rows get NULL and nothing is copied or rewritten.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "search_docs",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("path", sa.String(1024), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("mtime", sa.Integer(), nullable=False),
        sa.Column("classification", sa.String(16), nullable=False),
        sa.Column("indexed_at", sa.Integer(), nullable=False),
        sa.CheckConstraint("source IN ('vault', 'chats')", name="ck_search_docs_source"),
        sa.CheckConstraint(
            "classification IN ('public', 'private')", name="ck_search_docs_classification"
        ),
        sa.UniqueConstraint("source", "path", name="uq_search_docs_source_path"),
    )
    op.create_table(
        "search_chunks",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "doc_id",
            sa.Integer(),
            sa.ForeignKey("search_docs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("heading", sa.String(400), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("embedding", sa.LargeBinary(), nullable=True),
        sa.CheckConstraint("length(text) <= 4000", name="ck_search_chunks_text_length"),
        sa.UniqueConstraint("doc_id", "position", name="uq_search_chunks_doc_position"),
    )
    op.execute(
        "CREATE VIRTUAL TABLE search_fts USING fts5("
        "heading, text, content='search_chunks', content_rowid='id', "
        "tokenize='unicode61 remove_diacritics 2')"
    )
    op.execute(
        "CREATE TRIGGER search_chunks_ai AFTER INSERT ON search_chunks BEGIN "
        "INSERT INTO search_fts(rowid, heading, text) VALUES (new.id, new.heading, new.text); END"
    )
    op.execute(
        "CREATE TRIGGER search_chunks_ad AFTER DELETE ON search_chunks BEGIN "
        "INSERT INTO search_fts(search_fts, rowid, heading, text) "
        "VALUES ('delete', old.id, old.heading, old.text); END"
    )
    op.execute(
        "CREATE TRIGGER conversations_ad_search AFTER DELETE ON conversations BEGIN "
        "DELETE FROM search_docs WHERE source = 'chats' AND path = old.id; END"
    )
    op.execute(
        "ALTER TABLE chat_messages ADD COLUMN sources TEXT "
        "CONSTRAINT ck_chat_messages_sources "
        "CHECK (sources IS NULL OR (role = 'assistant' AND length(sources) <= 100000))"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE chat_messages DROP COLUMN sources")
    op.execute("DROP TRIGGER conversations_ad_search")
    op.execute("DROP TRIGGER search_chunks_ad")
    op.execute("DROP TRIGGER search_chunks_ai")
    op.execute("DROP TABLE search_fts")
    op.drop_table("search_chunks")
    op.drop_table("search_docs")
