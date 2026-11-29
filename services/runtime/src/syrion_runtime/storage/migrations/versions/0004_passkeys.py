"""Passkey login: enrollment codes, passkeys, WebAuthn challenges and sessions.

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-29

Only hashes and public keys are stored: enrollment codes and session tokens as SHA-256, passkeys as
their COSE public key. Triggers keep a passkey's identity fixed, its signature counter rising and
its revocation permanent, and make every one-time value (code, challenge) usable once.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TRIGGERS = {
    "passkeys_no_delete": (
        "CREATE TRIGGER passkeys_no_delete BEFORE DELETE ON passkeys "
        "BEGIN SELECT RAISE(ABORT, 'passkeys are revoked, never deleted'); END"
    ),
    "passkeys_guarded_update": (
        "CREATE TRIGGER passkeys_guarded_update BEFORE UPDATE ON passkeys "
        "WHEN NEW.id IS NOT OLD.id "
        "OR NEW.credential_id IS NOT OLD.credential_id "
        "OR NEW.public_key IS NOT OLD.public_key "
        "OR NEW.rp_id IS NOT OLD.rp_id "
        "OR NEW.enrollment_id IS NOT OLD.enrollment_id "
        "OR NEW.created_at IS NOT OLD.created_at "
        "OR NEW.sign_count < OLD.sign_count "
        "OR (OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS NOT OLD.revoked_at) "
        "BEGIN SELECT RAISE(ABORT, 'illegal passkey change'); END"
    ),
    "enrollments_used_once": (
        "CREATE TRIGGER enrollments_used_once BEFORE UPDATE ON enrollments "
        "WHEN OLD.used_at IS NOT NULL "
        "OR NEW.id IS NOT OLD.id OR NEW.code_hash IS NOT OLD.code_hash "
        "OR NEW.created_at IS NOT OLD.created_at OR NEW.expires_at > OLD.expires_at "
        "BEGIN SELECT RAISE(ABORT, 'enrollment codes are used once'); END"
    ),
    "auth_challenges_used_once": (
        "CREATE TRIGGER auth_challenges_used_once BEFORE UPDATE ON auth_challenges "
        "WHEN OLD.used_at IS NOT NULL "
        "OR NEW.id IS NOT OLD.id OR NEW.challenge IS NOT OLD.challenge "
        "OR NEW.purpose IS NOT OLD.purpose OR NEW.enrollment_id IS NOT OLD.enrollment_id "
        "OR NEW.created_at IS NOT OLD.created_at OR NEW.expires_at IS NOT OLD.expires_at "
        "BEGIN SELECT RAISE(ABORT, 'challenges are used once'); END"
    ),
    "sessions_guarded_update": (
        "CREATE TRIGGER sessions_guarded_update BEFORE UPDATE ON sessions "
        "WHEN OLD.ended_at IS NOT NULL "
        "OR NEW.token_hash IS NOT OLD.token_hash OR NEW.passkey_id IS NOT OLD.passkey_id "
        "OR NEW.created_at IS NOT OLD.created_at OR NEW.expires_at IS NOT OLD.expires_at "
        "OR NEW.last_seen_at < OLD.last_seen_at "
        "BEGIN SELECT RAISE(ABORT, 'illegal session change'); END"
    ),
}


def upgrade() -> None:
    op.create_table(
        "enrollments",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.Integer(), nullable=False),
        sa.Column("expires_at", sa.Integer(), nullable=False),
        sa.Column("used_at", sa.Integer(), nullable=True),
        sa.CheckConstraint("length(code_hash) = 64", name="ck_enrollments_code_hash_length"),
        sa.CheckConstraint("expires_at > created_at", name="ck_enrollments_expiry"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("code_hash"),
    )
    op.create_table(
        "passkeys",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("credential_id", sa.LargeBinary(), nullable=False),
        sa.Column("public_key", sa.LargeBinary(), nullable=False),
        sa.Column("sign_count", sa.Integer(), nullable=False),
        sa.Column("rp_id", sa.String(length=253), nullable=False),
        sa.Column("label", sa.String(length=64), nullable=False),
        sa.Column("enrollment_id", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.Integer(), nullable=False),
        sa.Column("last_used_at", sa.Integer(), nullable=True),
        sa.Column("revoked_at", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "length(credential_id) BETWEEN 16 AND 1023", name="ck_passkeys_credential_id_length"
        ),
        sa.CheckConstraint("sign_count >= 0", name="ck_passkeys_sign_count"),
        sa.ForeignKeyConstraint(["enrollment_id"], ["enrollments.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("credential_id"),
        sa.UniqueConstraint("enrollment_id"),
    )
    op.create_table(
        "auth_challenges",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("purpose", sa.String(length=16), nullable=False),
        sa.Column("challenge", sa.LargeBinary(), nullable=False),
        sa.Column("enrollment_id", sa.String(length=32), nullable=True),
        sa.Column("created_at", sa.Integer(), nullable=False),
        sa.Column("expires_at", sa.Integer(), nullable=False),
        sa.Column("used_at", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "purpose IN ('registration', 'authentication')", name="ck_auth_challenges_purpose"
        ),
        sa.CheckConstraint("length(challenge) = 32", name="ck_auth_challenges_length"),
        sa.CheckConstraint("expires_at > created_at", name="ck_auth_challenges_expiry"),
        sa.CheckConstraint(
            "(purpose = 'registration') = (enrollment_id IS NOT NULL)",
            name="ck_auth_challenges_enrollment",
        ),
        sa.ForeignKeyConstraint(["enrollment_id"], ["enrollments.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("challenge"),
    )
    op.create_index("ix_auth_challenges_expires", "auth_challenges", ["expires_at"])
    op.create_table(
        "sessions",
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("passkey_id", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.Integer(), nullable=False),
        sa.Column("last_seen_at", sa.Integer(), nullable=False),
        sa.Column("expires_at", sa.Integer(), nullable=False),
        sa.Column("ended_at", sa.Integer(), nullable=True),
        sa.Column("end_reason", sa.String(length=32), nullable=True),
        sa.CheckConstraint("length(token_hash) = 64", name="ck_sessions_token_hash_length"),
        sa.CheckConstraint("expires_at > created_at", name="ck_sessions_expiry"),
        sa.ForeignKeyConstraint(["passkey_id"], ["passkeys.id"]),
        sa.PrimaryKeyConstraint("token_hash"),
    )
    op.create_index("ix_sessions_passkey", "sessions", ["passkey_id"])
    op.create_index("ix_audit_events_type_ts", "audit_events", ["type", "ts"])
    for statement in _TRIGGERS.values():
        op.execute(statement)


def downgrade() -> None:
    for name in _TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    op.drop_index("ix_audit_events_type_ts", table_name="audit_events")
    op.drop_index("ix_sessions_passkey", table_name="sessions")
    op.drop_table("sessions")
    op.drop_index("ix_auth_challenges_expires", table_name="auth_challenges")
    op.drop_table("auth_challenges")
    op.drop_table("passkeys")
    op.drop_table("enrollments")
