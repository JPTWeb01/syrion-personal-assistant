"""The Mail agent: the decoy account's messages as plain text, and the senders seen.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-26

ADR-0064. ``mail_messages``: one row per email read from the owner's decoy Gmail account, as plain
text with the rule checks' verdict and, once the local model has read it, its category and
summary. Rows are deleted after the owner's number of days and are emptied in backups.
``mail_senders``: each address mail came from, with when it was first and last seen, so a first
contact can be told after the messages themselves are gone.

Chat search may hold mail (not Suspicious mail), so the index is made again allowing ``mail``,
keeping every passage and its embedding as migration 0016 did. Going down drops the ``mail`` rows.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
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
    """Make the index tables again allowing ``sources``, keeping every row of a source still
    allowed with its id and embedding (``mail`` rows are dropped: only going down has any)."""
    op.execute("PRAGMA secure_delete=ON")
    keep = (
        "CREATE TEMP TABLE keep_docs AS SELECT id, source, path, sha256, size, mtime, "
        "classification, indexed_at FROM search_docs WHERE source IN ("
    )
    op.execute(keep + sources + ")")  # the source names are fixed in this file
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
    _rebuild("'vault', 'chats', 'jobs', 'code', 'mail'")
    op.create_table(
        "mail_messages",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("thread_id", sa.String(length=32), nullable=False),
        sa.Column("received_at", sa.Integer(), nullable=False),
        sa.Column("fetched_at", sa.Integer(), nullable=False),
        sa.Column("sender_name", sa.String(length=200), nullable=False),
        sa.Column("sender_address", sa.String(length=320), nullable=False),
        sa.Column("reply_to", sa.String(length=320), nullable=False),
        sa.Column("recipients", sa.String(length=1000), nullable=False),
        sa.Column("subject", sa.String(length=500), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("links", sa.Text(), nullable=False),
        sa.Column("attachments", sa.Text(), nullable=False),
        sa.Column("auth", sa.String(length=200), nullable=False),
        sa.Column("labels", sa.String(length=500), nullable=False),
        sa.Column("verdict", sa.String(length=12), nullable=False),
        sa.Column("reasons", sa.Text(), nullable=False),
        sa.Column("category", sa.String(length=16), nullable=True),
        sa.Column("summary", sa.String(length=600), nullable=True),
        sa.Column("summarised_by", sa.String(length=64), nullable=True),
        sa.Column("tries", sa.Integer(), server_default="0", nullable=False),
        sa.CheckConstraint(
            "verdict IN ('safe', 'caution', 'suspicious')", name="ck_mail_messages_verdict"
        ),
        sa.CheckConstraint(
            "category IS NULL OR category IN "
            "('reply', 'bills', 'jobs', 'receipts', 'newsletters', 'other')",
            name="ck_mail_messages_category",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_mail_messages_received", "mail_messages", ["received_at"], unique=False)
    op.create_index("ix_mail_messages_sender", "mail_messages", ["sender_address"], unique=False)
    op.create_table(
        "mail_senders",
        sa.Column("address", sa.String(length=320), nullable=False),
        sa.Column("first_seen", sa.Integer(), nullable=False),
        sa.Column("last_seen", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("address"),
    )


def downgrade() -> None:
    _rebuild("'vault', 'chats', 'jobs', 'code'")
    op.drop_table("mail_senders")
    op.drop_index("ix_mail_messages_sender", table_name="mail_messages")
    op.drop_index("ix_mail_messages_received", table_name="mail_messages")
    op.drop_table("mail_messages")
