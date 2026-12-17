"""Chat search over code projects: the index may hold the ``code`` source.

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-16

ADR-0054. SQLite can't change a CHECK constraint in place. Migration 0013 dropped the index and let
the indexer refill it; by now the index can hold 20,000 passages whose embeddings took the CPU a
long while, so this one keeps them: the rows are copied aside, the tables made again with ``code``
allowed, and the rows put back, which refills the FTS5 table through its insert trigger. The
switches (in ``runtime_meta``) and the chat history, with its stored citations, are not touched.
Going down drops the ``code`` rows and keeps the rest.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _drop() -> None:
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


def _rebuild(sources: str) -> None:
    """Make the index tables again allowing ``sources``, keeping every vault, chat and Job Finder
    row with its id and embedding (``code`` rows are dropped: only going down has any)."""
    op.execute("PRAGMA secure_delete=ON")
    op.execute(
        "CREATE TEMP TABLE keep_docs AS SELECT id, source, path, sha256, size, mtime, "
        "classification, indexed_at FROM search_docs WHERE source IN ('vault', 'chats', 'jobs')"
    )
    op.execute(
        "CREATE TEMP TABLE keep_chunks AS SELECT id, doc_id, position, heading, text, embedding "
        "FROM search_chunks WHERE doc_id IN (SELECT id FROM keep_docs)"
    )
    _drop()
    _create(sources)
    op.execute(
        "INSERT INTO search_docs (id, source, path, sha256, size, mtime, classification, "
        "indexed_at) SELECT id, source, path, sha256, size, mtime, classification, indexed_at "
        "FROM keep_docs"
    )
    op.execute(
        "INSERT INTO search_chunks (id, doc_id, position, heading, text, embedding) "
        "SELECT id, doc_id, position, heading, text, embedding FROM keep_chunks ORDER BY id"
    )
    op.execute("DROP TABLE keep_chunks")
    op.execute("DROP TABLE keep_docs")


def upgrade() -> None:
    _rebuild("'vault', 'chats', 'jobs', 'code'")


def downgrade() -> None:
    _rebuild("'vault', 'chats', 'jobs'")
