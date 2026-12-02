"""Chat history in SQLite (ADR-0020).

Conversations are kept until the owner deletes them. A deletion is one transaction with its audit
event, which names the conversation (or "all") and how many messages went, never their text. The
connection runs with secure_delete, so SQLite overwrites the deleted text instead of leaving it in
free pages, and the write-ahead log is checkpointed afterwards so old copies do not linger there.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from sqlalchemy import Connection, Engine, delete, func, insert, select, update

from syrion_runtime.audit.chain import append_event
from syrion_runtime.chat.attachments import Attachment
from syrion_runtime.llm.types import MAX_MESSAGE_CHARS, ToolCall
from syrion_runtime.search.citations import Citation, citations_from_json, citations_json
from syrion_runtime.storage.models import Conversation, StoredMessage

MAX_TITLE = 120
MAX_CONVERSATIONS_LISTED = 200


class ChatStoreError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class ConversationSummary:
    id: str
    title: str
    created_at: int
    updated_at: int
    messages: int


@dataclass(frozen=True, slots=True)
class Message:
    seq: int
    role: str
    content: str
    tool_calls: tuple[ToolCall, ...]
    model: str | None
    status: str
    error_code: str | None
    created_at: int
    attachment: Attachment | None = None  # an owner message's attachment (ADR-0032)
    sources: tuple[Citation, ...] = ()  # where an answer's passages came from (ADR-0033)


def title_from(text: str) -> str:
    """The first line of the first message, cut to fit; "New chat" when there is nothing."""
    line = " ".join(text.split())
    if not line:
        return "New chat"
    return line if len(line) <= MAX_TITLE else line[: MAX_TITLE - 1].rstrip() + "…"


def _new_id() -> str:
    return secrets.token_hex(16)


class ChatStore:
    def __init__(self, engine: Engine, clock: Callable[[], float] = time.time) -> None:
        self._engine = engine
        self._clock = clock

    def _now(self) -> int:
        return int(self._clock())

    # -- reading -----------------------------------------------------------------------------

    def conversations(self) -> list[ConversationSummary]:
        counts = (
            select(
                StoredMessage.conversation_id,
                func.count().label("n"),
                func.max(StoredMessage.id).label("last"),  # orders ties within one second
            )
            .group_by(StoredMessage.conversation_id)
            .subquery()
        )
        query = (
            select(
                Conversation.id,
                Conversation.title,
                Conversation.created_at,
                Conversation.updated_at,
                func.coalesce(counts.c.n, 0),
            )
            .outerjoin(counts, counts.c.conversation_id == Conversation.id)
            .order_by(
                Conversation.updated_at.desc(),
                func.coalesce(counts.c.last, 0).desc(),
                Conversation.id,
            )
            .limit(MAX_CONVERSATIONS_LISTED)
        )
        with self._engine.connect() as connection:
            return [ConversationSummary(*row) for row in connection.execute(query)]

    def get(self, conversation_id: str) -> tuple[ConversationSummary, list[Message]]:
        with self._engine.connect() as connection:
            row = connection.execute(
                select(
                    Conversation.id,
                    Conversation.title,
                    Conversation.created_at,
                    Conversation.updated_at,
                ).where(Conversation.id == conversation_id)
            ).first()
            if row is None:
                raise ChatStoreError("not_found")
            messages = [
                Message(
                    seq=m.seq,
                    role=m.role,
                    content=m.content,
                    tool_calls=_load_calls(m.tool_calls),
                    model=m.model,
                    status=m.status,
                    error_code=m.error_code,
                    created_at=m.created_at,
                    attachment=Attachment.from_json(m.attachment),
                    sources=citations_from_json(m.sources),
                )
                for m in connection.execute(
                    select(StoredMessage.__table__)
                    .where(StoredMessage.conversation_id == conversation_id)
                    .order_by(StoredMessage.seq)
                )
            ]
        return ConversationSummary(*row, len(messages)), messages

    # -- writing -----------------------------------------------------------------------------

    def start(self, first_message: str) -> str:
        """A new, empty conversation titled after its first message."""
        conversation_id, now = _new_id(), self._now()
        with self._engine.begin() as connection:
            connection.execute(
                insert(Conversation).values(
                    id=conversation_id,
                    title=title_from(first_message),
                    created_at=now,
                    updated_at=now,
                )
            )
        return conversation_id

    def add_user(
        self, conversation_id: str, content: str, attachment: Attachment | None = None
    ) -> int:
        _check_content(content)
        return self._add(
            conversation_id,
            role="user",
            content=content,
            model=None,
            status="complete",
            attachment=attachment,
        )

    def add_assistant(
        self,
        conversation_id: str,
        *,
        content: str,
        model: str,
        status: str,
        error_code: str | None = None,
        tool_calls: Sequence[ToolCall] = (),
        sources: Sequence[Citation] = (),
    ) -> int:
        return self._add(
            conversation_id,
            role="assistant",
            content=content[:MAX_MESSAGE_CHARS],
            model=model,
            status=status,
            error_code=error_code,
            tool_calls=tool_calls,
            sources=sources,
        )

    def _add(
        self,
        conversation_id: str,
        *,
        role: str,
        content: str,
        model: str | None,
        status: str,
        error_code: str | None = None,
        tool_calls: Sequence[ToolCall] = (),
        attachment: Attachment | None = None,
        sources: Sequence[Citation] = (),
    ) -> int:
        now = self._now()
        calls = json.dumps([c.model_dump() for c in tool_calls]) if tool_calls else None
        with self._engine.begin() as connection:
            if not _exists(connection, conversation_id):
                raise ChatStoreError("not_found")
            last = connection.execute(
                select(func.max(StoredMessage.seq)).where(
                    StoredMessage.conversation_id == conversation_id
                )
            ).scalar()
            seq = (last or 0) + 1
            connection.execute(
                insert(StoredMessage).values(
                    conversation_id=conversation_id,
                    seq=seq,
                    role=role,
                    content=content,
                    tool_calls=calls,
                    model=model,
                    status=status,
                    error_code=error_code,
                    created_at=now,
                    attachment=None if attachment is None else attachment.to_json(),
                    sources=citations_json(sources),
                )
            )
            connection.execute(
                update(Conversation)
                .where(Conversation.id == conversation_id)
                .values(updated_at=func.max(Conversation.created_at, now))
            )
        return seq

    # -- deleting ----------------------------------------------------------------------------

    def delete(self, conversation_id: str, *, actor: str) -> int:
        """Delete one conversation and its messages; returns how many messages went."""
        now = self._now()
        with self._engine.begin() as connection:
            _secure_delete(connection)
            if not _exists(connection, conversation_id):
                raise ChatStoreError("not_found")
            count = _count(connection, conversation_id)
            connection.execute(delete(Conversation).where(Conversation.id == conversation_id))
            append_event(
                connection,
                ts=now,
                type="chat.conversation_deleted",
                actor=actor,
                data={"conversation": conversation_id, "messages": count},
            )
        self._checkpoint()
        return count

    def delete_all(self, *, actor: str) -> tuple[int, int]:
        """Delete every conversation; returns (conversations, messages)."""
        now = self._now()
        with self._engine.begin() as connection:
            _secure_delete(connection)
            conversations = connection.execute(select(func.count()).select_from(Conversation))
            n_conversations = int(conversations.scalar() or 0)
            n_messages = int(
                connection.execute(select(func.count()).select_from(StoredMessage)).scalar() or 0
            )
            connection.execute(delete(Conversation))
            append_event(
                connection,
                ts=now,
                type="chat.history_deleted",
                actor=actor,
                data={"conversations": n_conversations, "messages": n_messages},
            )
        self._checkpoint()
        return n_conversations, n_messages

    def _checkpoint(self) -> None:
        # Outside any transaction (the engine wraps every SQLAlchemy one in BEGIN IMMEDIATE), on the
        # raw connection. Best effort: a reader holding the log open only delays the copy-back to
        # the next checkpoint, and the deletion has already been committed and audited.
        raw = self._engine.raw_connection()
        try:
            cursor = raw.cursor()
            try:
                cursor.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                cursor.close()
        except sqlite3.Error:
            pass
        finally:
            raw.close()


def _check_content(content: str) -> None:
    if not content.strip():
        raise ChatStoreError("empty_message")
    if len(content) > MAX_MESSAGE_CHARS:
        raise ChatStoreError("message_too_long")


def _exists(connection: Connection, conversation_id: str) -> bool:
    found = connection.execute(
        select(Conversation.id).where(Conversation.id == conversation_id)
    ).first()
    return found is not None


def _count(connection: Connection, conversation_id: str) -> int:
    n = connection.execute(
        select(func.count())
        .select_from(StoredMessage)
        .where(StoredMessage.conversation_id == conversation_id)
    ).scalar()
    return int(n or 0)


def _secure_delete(connection: Connection) -> None:
    connection.exec_driver_sql("PRAGMA secure_delete=ON")


def _load_calls(raw: str | None) -> tuple[ToolCall, ...]:
    if raw is None:
        return ()
    return tuple(ToolCall.model_validate(c) for c in json.loads(raw))
