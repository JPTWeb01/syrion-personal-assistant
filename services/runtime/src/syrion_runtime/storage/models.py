"""ORM models. Every table is created by an Alembic migration; tests check the two match.

operations and approvals are guarded by triggers created in migration 0002 (no update or delete of
operations, only legal status transitions on approvals). Triggers are not part of this metadata."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class RuntimeMeta(Base):
    __tablename__ = "runtime_meta"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String(1024))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.current_timestamp()
    )


APPROVAL_STATUSES = (
    "pending",
    "approved",
    "denied",
    "expired",
    "cancelled",
    "consumed",
    "executed",
    "failed",
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class Operation(Base):
    """A frozen OperationRequest: its canonical bytes and the SHA-256 of those bytes."""

    __tablename__ = "operations"
    __table_args__ = (
        CheckConstraint("length(hash) = 64", name="ck_operations_hash_length"),
        CheckConstraint(_in("risk_tier", ("R0", "R1", "R2")), name="ck_operations_risk_tier"),
        CheckConstraint("expires_at > created_at", name="ck_operations_expiry"),
    )

    hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    canonical: Mapped[bytes] = mapped_column(LargeBinary)
    agent_id: Mapped[str] = mapped_column(String(160))
    tool: Mapped[str] = mapped_column(String(160))
    risk_tier: Mapped[str] = mapped_column(String(2))
    created_at: Mapped[int] = mapped_column(Integer)  # Unix seconds, UTC
    expires_at: Mapped[int] = mapped_column(Integer)


class Approval(Base):
    """The mutable approval record for one operation. agent_id and expires_at are copied from the
    operation so the consume statement can check them in its WHERE clause."""

    __tablename__ = "approvals"
    __table_args__ = (
        CheckConstraint(_in("status", APPROVAL_STATUSES), name="ck_approvals_status"),
        Index("ix_approvals_status_expires", "status", "expires_at"),
        Index("ix_approvals_agent_updated", "agent_id", "updated_at"),  # Agents page (0015)
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    operation_hash: Mapped[str] = mapped_column(
        String(64), ForeignKey("operations.hash"), unique=True
    )
    agent_id: Mapped[str] = mapped_column(String(160))
    status: Mapped[str] = mapped_column(String(16))
    expires_at: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[int] = mapped_column(Integer)
    decided_at: Mapped[int | None] = mapped_column(Integer)
    decided_by: Mapped[str | None] = mapped_column(String(256))
    consumed_at: Mapped[int | None] = mapped_column(Integer)
    finished_at: Mapped[int | None] = mapped_column(Integer)
    result_hash: Mapped[str | None] = mapped_column(String(64))
    reason: Mapped[str | None] = mapped_column(String(256))


class AuditEvent(Base):
    """One link of the hash-chained audit log (SECURITY §10). Written only through
    syrion_runtime.audit.append_event; migration 0003 adds triggers that block UPDATE and DELETE."""

    __tablename__ = "audit_events"
    __table_args__ = (
        CheckConstraint("seq >= 1", name="ck_audit_events_seq"),
        CheckConstraint("length(hash) = 64", name="ck_audit_events_hash_length"),
        CheckConstraint("length(prev_hash) = 64", name="ck_audit_events_prev_hash_length"),
        Index("ix_audit_events_approval", "approval_id"),
        Index("ix_audit_events_type_ts", "type", "ts"),  # login rate limiting (migration 0004)
        Index("ix_audit_events_actor_type_ts", "actor", "type", "ts"),  # Agents page (0015)
    )

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    ts: Mapped[int] = mapped_column(Integer)  # Unix seconds, UTC
    type: Mapped[str] = mapped_column(String(64))
    actor: Mapped[str] = mapped_column(String(160))
    approval_id: Mapped[str | None] = mapped_column(String(32))
    operation_hash: Mapped[str | None] = mapped_column(String(64))
    data: Mapped[str] = mapped_column(Text)  # RFC 8785 canonical JSON object
    prev_hash: Mapped[str] = mapped_column(String(64), unique=True)
    hash: Mapped[str] = mapped_column(String(64), unique=True)


# -- passkey login (SECURITY §7, migration 0004) ------------------------------------------------

CHALLENGE_PURPOSES = ("registration", "authentication")


class Enrollment(Base):
    """A one-time code from ``syrion passkey enroll``. Only its SHA-256 is stored."""

    __tablename__ = "enrollments"
    __table_args__ = (
        CheckConstraint("length(code_hash) = 64", name="ck_enrollments_code_hash_length"),
        CheckConstraint("expires_at > created_at", name="ck_enrollments_expiry"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[int] = mapped_column(Integer)  # Unix seconds, UTC
    expires_at: Mapped[int] = mapped_column(Integer)
    used_at: Mapped[int | None] = mapped_column(Integer)


class Passkey(Base):
    """A registered WebAuthn credential: public key only. Revoked, never deleted."""

    __tablename__ = "passkeys"
    __table_args__ = (
        CheckConstraint(
            "length(credential_id) BETWEEN 16 AND 1023", name="ck_passkeys_credential_id_length"
        ),
        CheckConstraint("sign_count >= 0", name="ck_passkeys_sign_count"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    credential_id: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    public_key: Mapped[bytes] = mapped_column(LargeBinary)  # COSE_Key
    sign_count: Mapped[int] = mapped_column(Integer)
    rp_id: Mapped[str] = mapped_column(String(253))
    label: Mapped[str] = mapped_column(String(64))
    enrollment_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("enrollments.id"), unique=True
    )
    created_at: Mapped[int] = mapped_column(Integer)
    last_used_at: Mapped[int | None] = mapped_column(Integer)
    revoked_at: Mapped[int | None] = mapped_column(Integer)


class AuthChallenge(Base):
    """A random WebAuthn challenge, valid once and for a short time."""

    __tablename__ = "auth_challenges"
    __table_args__ = (
        CheckConstraint(_in("purpose", CHALLENGE_PURPOSES), name="ck_auth_challenges_purpose"),
        CheckConstraint("length(challenge) = 32", name="ck_auth_challenges_length"),
        CheckConstraint("expires_at > created_at", name="ck_auth_challenges_expiry"),
        CheckConstraint(
            "(purpose = 'registration') = (enrollment_id IS NOT NULL)",
            name="ck_auth_challenges_enrollment",
        ),
        Index("ix_auth_challenges_expires", "expires_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    purpose: Mapped[str] = mapped_column(String(16))
    challenge: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    enrollment_id: Mapped[str | None] = mapped_column(String(32), ForeignKey("enrollments.id"))
    created_at: Mapped[int] = mapped_column(Integer)
    expires_at: Mapped[int] = mapped_column(Integer)
    used_at: Mapped[int | None] = mapped_column(Integer)


class Session(Base):
    """A dashboard login. The browser holds the token; only its SHA-256 is stored."""

    __tablename__ = "sessions"
    __table_args__ = (
        CheckConstraint("length(token_hash) = 64", name="ck_sessions_token_hash_length"),
        CheckConstraint("expires_at > created_at", name="ck_sessions_expiry"),
        Index("ix_sessions_passkey", "passkey_id"),
    )

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    passkey_id: Mapped[str] = mapped_column(String(32), ForeignKey("passkeys.id"))
    created_at: Mapped[int] = mapped_column(Integer)
    last_seen_at: Mapped[int] = mapped_column(Integer)
    expires_at: Mapped[int] = mapped_column(Integer)  # absolute limit (8 hours)
    ended_at: Mapped[int | None] = mapped_column(Integer)
    end_reason: Mapped[str | None] = mapped_column(String(32))


# -- allowed folders for file tools (SECURITY §4, migration 0005) --------------------------------

ROOT_CLASSIFICATIONS = ("private", "restricted")


class Root(Base):
    """A folder file tools may use (PRIVATE) or must never touch (RESTRICTED). Added and removed
    only at the PC with ``syrion roots``; removed rows are kept, never deleted."""

    __tablename__ = "roots"
    __table_args__ = (
        CheckConstraint(
            _in("classification", ROOT_CLASSIFICATIONS), name="ck_roots_classification"
        ),
        CheckConstraint("removed_at IS NULL OR removed_at >= created_at", name="ck_roots_removed"),
        Index(
            "ux_roots_active_path",
            "path_key",
            unique=True,
            sqlite_where=text("removed_at IS NULL"),
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    path: Mapped[str] = mapped_column(String(1024))  # canonical, as the OS reports it
    path_key: Mapped[str] = mapped_column(String(1024))  # case-folded on Windows, for uniqueness
    classification: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[int] = mapped_column(Integer)  # Unix seconds, UTC
    removed_at: Mapped[int | None] = mapped_column(Integer)


# -- emergency stop (SECURITY §9, migration 0006) -----------------------------------------------

STOP_SOURCES = ("cli", "dashboard", "tray", "hotkey")


class EmergencyStop(Base):
    """One row per emergency stop. The row with no resumed_at is the active stop; triggers allow at
    most one, refuse deleting rows and allow only one change to a row: its resume. A resume is
    signed for one stop id, so it can never end a later stop."""

    __tablename__ = "emergency_stops"
    __table_args__ = (
        CheckConstraint(_in("source", STOP_SOURCES), name="ck_emergency_stops_source"),
        CheckConstraint(
            "(resumed_at IS NULL) = (resumed_by IS NULL)", name="ck_emergency_stops_resumed_pair"
        ),
        CheckConstraint(
            "resumed_at IS NULL OR resumed_at >= engaged_at", name="ck_emergency_stops_resumed"
        ),
        Index("ix_emergency_stops_resumed", "resumed_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    source: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str | None] = mapped_column(String(256))
    engaged_at: Mapped[int] = mapped_column(Integer)  # Unix seconds, UTC
    resumed_at: Mapped[int | None] = mapped_column(Integer)
    resumed_by: Mapped[str | None] = mapped_column(String(160))


USAGE_OUTCOMES = ("ok", "error", "cancelled")


class LlmUsage(Base):
    """One row per model request: which model, how many tokens, how long and how it ended. Never
    the prompt or the reply (SECURITY §10)."""

    __tablename__ = "llm_usage"
    __table_args__ = (
        CheckConstraint(_in("outcome", USAGE_OUTCOMES), name="ck_llm_usage_outcome"),
        CheckConstraint(
            "(outcome = 'error') = (error_code IS NOT NULL)", name="ck_llm_usage_error_code"
        ),
        CheckConstraint(
            "prompt_tokens >= 0 AND completion_tokens >= 0 AND load_ms >= 0 AND duration_ms >= 0",
            name="ck_llm_usage_counts",
        ),
        Index("ix_llm_usage_at", "at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[int] = mapped_column(Integer)  # Unix seconds, UTC, when the request started
    provider: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(128))
    outcome: Mapped[str] = mapped_column(String(16))
    error_code: Mapped[str | None] = mapped_column(String(32))
    prompt_tokens: Mapped[int] = mapped_column(Integer)
    completion_tokens: Mapped[int] = mapped_column(Integer)
    load_ms: Mapped[int] = mapped_column(Integer)
    duration_ms: Mapped[int] = mapped_column(Integer)


MESSAGE_ROLES = ("user", "assistant")
MESSAGE_STATUSES = ("complete", "stopped", "error")


class Conversation(Base):
    """One chat in the dashboard. Kept until the owner deletes it (ADR-0020)."""

    __tablename__ = "conversations"
    __table_args__ = (
        CheckConstraint("length(id) = 32", name="ck_conversations_id_length"),
        CheckConstraint("updated_at >= created_at", name="ck_conversations_times"),
        Index("ix_conversations_updated_at", "updated_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    title: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[int] = mapped_column(Integer)  # Unix seconds, UTC
    updated_at: Mapped[int] = mapped_column(Integer)


class StoredMessage(Base):
    """One message of a conversation. Deleting the conversation deletes its messages."""

    __tablename__ = "chat_messages"
    __table_args__ = (
        CheckConstraint("seq >= 1", name="ck_chat_messages_seq"),
        CheckConstraint(_in("role", MESSAGE_ROLES), name="ck_chat_messages_role"),
        CheckConstraint(_in("status", MESSAGE_STATUSES), name="ck_chat_messages_status"),
        CheckConstraint("length(content) <= 200000", name="ck_chat_messages_content_length"),
        CheckConstraint(
            "role = 'assistant' OR (model IS NULL AND tool_calls IS NULL AND status = 'complete')",
            name="ck_chat_messages_user_fields",
        ),
        CheckConstraint(
            "role = 'user' OR model IS NOT NULL", name="ck_chat_messages_assistant_model"
        ),
        CheckConstraint(
            "(status = 'error') = (error_code IS NOT NULL)", name="ck_chat_messages_error_code"
        ),
        CheckConstraint(
            "attachment IS NULL OR (role = 'user' AND length(attachment) <= 100000)",
            name="ck_chat_messages_attachment",
        ),
        CheckConstraint(
            "sources IS NULL OR (role = 'assistant' AND length(sources) <= 100000)",
            name="ck_chat_messages_sources",
        ),
        UniqueConstraint("conversation_id", "seq", name="uq_chat_messages_conversation_seq"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("conversations.id", ondelete="CASCADE")
    )
    seq: Mapped[int] = mapped_column(Integer)
    role: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text)
    tool_calls: Mapped[str | None] = mapped_column(Text)  # JSON, shown only (agents: Phase 4)
    model: Mapped[str | None] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(16))
    error_code: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[int] = mapped_column(Integer)
    # JSON {kind, title, text}: what the owner attached to this message (ADR-0032).
    attachment: Mapped[str | None] = mapped_column(Text)
    # JSON [{n, source, path, heading, text, date}]: the passages an answer was given (ADR-0033).
    sources: Mapped[str | None] = mapped_column(Text)


class SearchDoc(Base):
    """One indexed note, past conversation, Job Finder item or code project file (ADR-0033,
    ADR-0054). The FTS5 table ``search_fts`` and its triggers are created by migrations 0012, 0013
    and 0016 and are not part of this metadata."""

    __tablename__ = "search_docs"
    __table_args__ = (
        CheckConstraint(
            "source IN ('vault', 'chats', 'jobs', 'code', 'mail')", name="ck_search_docs_source"
        ),
        CheckConstraint(
            "classification IN ('public', 'private')", name="ck_search_docs_classification"
        ),
        UniqueConstraint("source", "path", name="uq_search_docs_source_path"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(16))
    path: Mapped[str] = mapped_column(String(1024))
    sha256: Mapped[str] = mapped_column(String(64))
    size: Mapped[int] = mapped_column(Integer)
    mtime: Mapped[int] = mapped_column(Integer)
    classification: Mapped[str] = mapped_column(String(16))
    indexed_at: Mapped[int] = mapped_column(Integer)


class SearchChunk(Base):
    __tablename__ = "search_chunks"
    __table_args__ = (
        CheckConstraint("length(text) <= 4000", name="ck_search_chunks_text_length"),
        UniqueConstraint("doc_id", "position", name="uq_search_chunks_doc_position"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    doc_id: Mapped[int] = mapped_column(Integer, ForeignKey("search_docs.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer)
    heading: Mapped[str] = mapped_column(String(400))
    text: Mapped[str] = mapped_column(Text)
    embedding: Mapped[bytes | None] = mapped_column(LargeBinary)  # float32, unit length


CLOUD_TIERS = ("free",)  # a paid tier needs a new migration (ADR-0023)
CLOUD_OUTCOMES = ("reserved", "ok", "error", "cancelled")


class CloudUsage(Base):
    """One row per approved cloud send, reserved before it goes out (ADR-0023). Never the text."""

    __tablename__ = "cloud_usage"
    __table_args__ = (
        CheckConstraint(_in("tier", CLOUD_TIERS), name="ck_cloud_usage_tier"),
        CheckConstraint(_in("outcome", CLOUD_OUTCOMES), name="ck_cloud_usage_outcome"),
        CheckConstraint(
            "(outcome = 'error') = (error_code IS NOT NULL)", name="ck_cloud_usage_error_code"
        ),
        CheckConstraint(
            "(outcome = 'reserved') = (finished_at IS NULL)", name="ck_cloud_usage_finished"
        ),
        CheckConstraint(
            "tier <> 'free' OR charged_micro_usd = 0", name="ck_cloud_usage_free_charge"
        ),
        CheckConstraint(
            "prompt_tokens >= 0 AND completion_tokens >= 0 AND paid_equivalent_micro_usd >= 0 "
            "AND charged_micro_usd >= 0",
            name="ck_cloud_usage_counts",
        ),
        UniqueConstraint("operation_hash", name="uq_cloud_usage_operation_hash"),
        Index("ix_cloud_usage_model_at", "provider", "model", "at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    operation_hash: Mapped[str] = mapped_column(String(64))
    at: Mapped[int] = mapped_column(Integer)  # Unix seconds, UTC, when the send was reserved
    finished_at: Mapped[int | None] = mapped_column(Integer)
    provider: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(128))
    tier: Mapped[str] = mapped_column(String(8))
    outcome: Mapped[str] = mapped_column(String(16))
    error_code: Mapped[str | None] = mapped_column(String(32))
    # While reserved: the estimate and the reply limit. Once finished: what the provider reported.
    prompt_tokens: Mapped[int] = mapped_column(Integer)
    completion_tokens: Mapped[int] = mapped_column(Integer)
    paid_equivalent_micro_usd: Mapped[int] = mapped_column(Integer)
    charged_micro_usd: Mapped[int] = mapped_column(Integer)


class CloudLimit(Base):
    """A limit the owner changed with ``syrion cloud limits``; other models use the defaults."""

    __tablename__ = "cloud_limits"
    __table_args__ = (
        CheckConstraint(
            "daily_requests >= 0 AND (daily_tokens IS NULL OR daily_tokens >= 0) "
            "AND spend_cap_micro_usd >= 0",
            name="ck_cloud_limits_counts",
        ),
    )

    provider: Mapped[str] = mapped_column(String(32), primary_key=True)
    model: Mapped[str] = mapped_column(String(128), primary_key=True)
    daily_requests: Mapped[int] = mapped_column(Integer)
    daily_tokens: Mapped[int | None] = mapped_column(Integer)  # None: no daily token limit
    spend_cap_micro_usd: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[int] = mapped_column(Integer)


# -- relay devices (ADR-0025, migration 0010) ---------------------------------------------------


class RelayDevice(Base):
    """A paired remote device: its X25519 public key, its passkey for the relay's RP ID, and the
    sequence numbers of each direction. The envelope keys are in Credential Manager, never here."""

    __tablename__ = "relay_devices"
    __table_args__ = (
        CheckConstraint("length(id) = 32", name="ck_relay_devices_id_length"),
        CheckConstraint("length(public_key) = 32", name="ck_relay_devices_public_key_length"),
        CheckConstraint(
            "in_seq >= 0 AND out_seq >= 0 AND status_seq >= 0", name="ck_relay_devices_seq"
        ),
        UniqueConstraint("passkey_id", name="uq_relay_devices_passkey_id"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    label: Mapped[str] = mapped_column(String(64))
    public_key: Mapped[bytes] = mapped_column(LargeBinary)  # the device's X25519 key, raw
    passkey_id: Mapped[str] = mapped_column(String(32), ForeignKey("passkeys.id"))
    created_at: Mapped[int] = mapped_column(Integer)
    revoked_at: Mapped[int | None] = mapped_column(Integer)
    in_seq: Mapped[int] = mapped_column(Integer)  # the last seq accepted from the device
    out_seq: Mapped[int] = mapped_column(Integer)  # the last seq sent to it
    status_seq: Mapped[int] = mapped_column(Integer)  # the last status seq sent


# -- the website check (ADR-0039, migration 0014) -----------------------------------------------

WEBSITE_EVERY = (900, 3600, 21600, 86400)  # 15 minutes, an hour, 6 hours, a day
WEBSITE_STATES = ("up", "soon", "expiring", "down")


class Website(Base):
    """A site the owner added with a passkey on the PC: ``https://<host>``, its home page only."""

    __tablename__ = "websites"
    __table_args__ = (
        CheckConstraint("length(id) = 32", name="ck_websites_id_length"),
        CheckConstraint("url LIKE 'https://%'", name="ck_websites_url_https"),
        CheckConstraint("enabled IN (0, 1)", name="ck_websites_enabled"),
        CheckConstraint("every IN (900, 3600, 21600, 86400)", name="ck_websites_every"),
        UniqueConstraint("url", name="uq_websites_url"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    url: Mapped[str] = mapped_column(String(270))
    enabled: Mapped[int] = mapped_column(Integer)  # 1: ticked, checked on its timer
    every: Mapped[int] = mapped_column(Integer)  # seconds between checks
    added_at: Mapped[int] = mapped_column(Integer)


class WebsiteCheck(Base):
    """One check of a site; the runtime keeps the last 24 per site."""

    __tablename__ = "website_checks"
    __table_args__ = (
        CheckConstraint(
            "state IN ('up', 'soon', 'expiring', 'down')", name="ck_website_checks_state"
        ),
        Index("ix_website_checks_site_at", "site_id", "checked_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    site_id: Mapped[str] = mapped_column(String(32), ForeignKey("websites.id", ondelete="CASCADE"))
    checked_at: Mapped[int] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(16))
    status: Mapped[int | None] = mapped_column(Integer)  # the HTTP status of GET /
    ms: Mapped[int | None] = mapped_column(Integer)
    cert_days: Mapped[int | None] = mapped_column(Integer)  # whole days until the padlock ends
    detail: Mapped[str | None] = mapped_column(String(32))  # why it is down, as a code


MAIL_VERDICTS = ("safe", "caution", "suspicious")
MAIL_CATEGORIES = ("reply", "bills", "jobs", "receipts", "newsletters", "other")


class MailMessage(Base):
    """One email from the decoy Gmail account (ADR-0064), as plain text and the checks' results.

    Deleted after the owner's number of days (30 unless changed); emptied in backups. Nothing in
    it is HTML, an image or an attachment's content.
    """

    __tablename__ = "mail_messages"
    __table_args__ = (
        CheckConstraint(
            "verdict IN ('safe', 'caution', 'suspicious')", name="ck_mail_messages_verdict"
        ),
        CheckConstraint(
            "category IS NULL OR category IN "
            "('reply', 'bills', 'jobs', 'receipts', 'newsletters', 'other')",
            name="ck_mail_messages_category",
        ),
        Index("ix_mail_messages_received", "received_at"),
        Index("ix_mail_messages_sender", "sender_address"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)  # Gmail's message id
    thread_id: Mapped[str] = mapped_column(String(32))
    received_at: Mapped[int] = mapped_column(Integer)
    fetched_at: Mapped[int] = mapped_column(Integer)
    sender_name: Mapped[str] = mapped_column(String(200))
    sender_address: Mapped[str] = mapped_column(String(320))
    reply_to: Mapped[str] = mapped_column(String(320))
    recipients: Mapped[str] = mapped_column(String(1000))
    subject: Mapped[str] = mapped_column(String(500))
    text: Mapped[str] = mapped_column(Text)  # plain text, at most 20,000 characters
    links: Mapped[str] = mapped_column(Text)  # JSON: [{"text", "url"}], shown as plain text
    attachments: Mapped[str] = mapped_column(Text)  # JSON: [{"name", "mime", "size"}]
    auth: Mapped[str] = mapped_column(String(200))  # JSON: {"spf", "dkim", "dmarc"}
    labels: Mapped[str] = mapped_column(String(500))  # Gmail's labels, space separated
    verdict: Mapped[str] = mapped_column(String(12))
    reasons: Mapped[str] = mapped_column(Text)  # JSON: a list of plain sentences
    category: Mapped[str | None] = mapped_column(String(16))  # None until summarised
    summary: Mapped[str | None] = mapped_column(String(600))
    summarised_by: Mapped[str | None] = mapped_column(String(64))  # the local model's name
    tries: Mapped[int] = mapped_column(Integer, server_default="0")  # summary attempts


class MailSender(Base):
    """An address the decoy has had mail from, to tell a first contact; no content."""

    __tablename__ = "mail_senders"

    address: Mapped[str] = mapped_column(String(320), primary_key=True)
    first_seen: Mapped[int] = mapped_column(Integer)
    last_seen: Mapped[int] = mapped_column(Integer)


RECEIPT_STATUSES = ("waiting", "read", "failed", "confirmed")
RECEIPT_SOURCES = ("pc", "phone")
RECEIPT_PAYMENTS = ("", "cash", "debit", "credit", "other")
RECEIPT_CATEGORIES = (
    "groceries",
    "dining",
    "fuel",
    "transport",
    "shopping",
    "household",
    "health",
    "bills",
    "entertainment",
    "travel",
    "other",
)


class Receipt(Base):
    """One receipt the owner uploaded (ADR-0065): the cleaned picture and what was read from it.

    The picture is stored as a plain JPEG saved again by the runtime, without its location or any
    other hidden data. Amounts are whole cents, in the receipt's currency (CAD unless it says
    otherwise). Receipts have no other copy, so backups keep them.
    """

    __tablename__ = "receipts"
    __table_args__ = (
        CheckConstraint(
            "status IN ('waiting', 'read', 'failed', 'confirmed')", name="ck_receipts_status"
        ),
        CheckConstraint("source IN ('pc', 'phone')", name="ck_receipts_source"),
        CheckConstraint(
            "payment IN ('', 'cash', 'debit', 'credit', 'other')", name="ck_receipts_payment"
        ),
        CheckConstraint(
            "category IS NULL OR category IN ('groceries', 'dining', 'fuel', 'transport', "
            "'shopping', 'household', 'health', 'bills', 'entertainment', 'travel', 'other')",
            name="ck_receipts_category",
        ),
        Index("ix_receipts_added", "added_at"),
        Index("ix_receipts_date", "date"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    added_at: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[int] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(String(8))
    image: Mapped[bytes] = mapped_column(LargeBinary)  # JPEG, at most 1600 pixels a side
    image_sha256: Mapped[str] = mapped_column(String(64), unique=True)
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(12))
    merchant: Mapped[str] = mapped_column(String(120), server_default="")
    date: Mapped[str | None] = mapped_column(String(10))  # YYYY-MM-DD
    currency: Mapped[str] = mapped_column(String(3), server_default="CAD")
    subtotal: Mapped[int | None] = mapped_column(Integer)  # cents
    gst: Mapped[int | None] = mapped_column(Integer)
    pst: Mapped[int | None] = mapped_column(Integer)  # PST, QST or RST
    hst: Mapped[int | None] = mapped_column(Integer)
    tip: Mapped[int | None] = mapped_column(Integer)
    total: Mapped[int | None] = mapped_column(Integer)
    payment: Mapped[str] = mapped_column(String(8), server_default="")
    category: Mapped[str | None] = mapped_column(String(16))
    items: Mapped[str] = mapped_column(Text, server_default="[]")  # JSON: [{"name", "amount"}]
    note: Mapped[str] = mapped_column(String(500), server_default="")
    warnings: Mapped[str] = mapped_column(Text, server_default="[]")  # JSON: plain sentences
    read_by: Mapped[str | None] = mapped_column(String(64))  # the local model's name
    tries: Mapped[int] = mapped_column(Integer, server_default="0")
    confirmed_at: Mapped[int | None] = mapped_column(Integer)


CALENDAR_STATUSES = ("suggested", "waiting", "added", "removing", "removed", "discarded")
CALENDAR_SOURCES = ("pc", "phone", "chat", "mail", "receipt")


class CalendarEvent(Base):
    """One calendar event Syrion suggested or the owner typed in (ADR-0067).

    It goes on the Syrion calendar in the decoy Google account only after the owner approves its
    card, and comes off the same way. Times are the PC's wall clock: ``start_time`` is HH:MM, or
    NULL for an all-day event. The Google event's id is this row's id.
    """

    __tablename__ = "calendar_events"
    __table_args__ = (
        CheckConstraint(
            "status IN ('suggested', 'waiting', 'added', 'removing', 'removed', 'discarded')",
            name="ck_calendar_events_status",
        ),
        CheckConstraint(
            "source IN ('pc', 'phone', 'chat', 'mail', 'receipt')",
            name="ck_calendar_events_source",
        ),
        Index("ix_calendar_events_start", "start_date"),
        Index("ix_calendar_events_status", "status"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    created_at: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[int] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(10))
    title: Mapped[str] = mapped_column(String(200))
    start_date: Mapped[str] = mapped_column(String(10))  # YYYY-MM-DD
    start_time: Mapped[str | None] = mapped_column(String(5))  # HH:MM; NULL is all day
    end_date: Mapped[str] = mapped_column(String(10))
    end_time: Mapped[str | None] = mapped_column(String(5))
    location: Mapped[str] = mapped_column(String(200), server_default="")
    notes: Mapped[str] = mapped_column(String(1000), server_default="")
    reminder: Mapped[int | None] = mapped_column(Integer)  # minutes before; NULL is none
    read_by: Mapped[str | None] = mapped_column(String(64))  # the local model that read it
    approval_id: Mapped[str | None] = mapped_column(String(32))
    operation_hash: Mapped[str | None] = mapped_column(String(64))
    problem: Mapped[str | None] = mapped_column(String(40))  # the last refusal's code
    added_at: Mapped[int | None] = mapped_column(Integer)
