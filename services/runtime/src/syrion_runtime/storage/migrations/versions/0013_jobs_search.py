"""Chat search over Job Finder: the index may hold the ``jobs`` source.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-02

ADR-0033, part 6d-2. SQLite can't change a CHECK constraint in place, and rebuilding
``search_docs`` with a copy would, with foreign keys on, cascade-delete every passage anyway. The
index is a cache the indexer rebuilds from the vault, the chat history and Job Finder, so this
drops the index tables and makes them again with ``jobs`` allowed. The next indexing pass refills
them; the switches (in ``runtime_meta``) and the chat history, with its stored citations, are not
touched.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _drop() -> None:
    op.execute("PRAGMA secure_delete=ON")
    op.execute("DROP TRIGGER IF EXISTS conversations_ad_search")
    op.execute("DROP TRIGGER IF EXISTS search_chunks_ad")
    op.execute("DROP TRIGGER IF EXISTS search_chunks_ai")
    op.execute("DROP TABLE IF EXISTS search_fts")
    op.drop_table("search_chunks")
    op.drop_table("search_docs")


def _create(sources: str) -> None:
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
        sa.CheckConstraint(f"source IN ({sources})", name="ck_search_docs_source"),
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


def upgrade() -> None:
    _drop()
    _create("'vault', 'chats', 'jobs'")


def downgrade() -> None:
    _drop()
    _create("'vault', 'chats'")
