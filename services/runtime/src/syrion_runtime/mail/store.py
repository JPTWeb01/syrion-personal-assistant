"""The stored mail (ADR-0064): messages as plain text, senders seen, and the agent's settings.

``runtime_meta`` holds ``mail.address`` (the decoy account, recorded at connect), ``mail.history``
(Gmail's history id to read from next), ``mail.keep_days`` (how long mail is kept, 7 to 365 days,
30 unless changed) and ``mail.last_check`` (when, and how the last check went).
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Connection, Engine, delete, func, insert, or_, select, update

from syrion_runtime.mail.checks import Check
from syrion_runtime.mail.parse import Mail
from syrion_runtime.storage.models import MAIL_CATEGORIES, MailMessage, MailSender, RuntimeMeta

ADDRESS_KEY = "mail.address"
HISTORY_KEY = "mail.history"
KEEP_KEY = "mail.keep_days"
LAST_CHECK_KEY = "mail.last_check"
META_KEYS = (ADDRESS_KEY, HISTORY_KEY, KEEP_KEY, LAST_CHECK_KEY)
DEFAULT_KEEP = 30
MIN_KEEP, MAX_KEEP = 7, 365
MAX_TRIES = 3  # a message the model fails to summarise this many times is left unsummarised
LIST_LIMIT = 200


@dataclass(frozen=True, slots=True)
class Stored:
    id: str
    thread_id: str
    received_at: int
    sender_name: str
    sender_address: str
    reply_to: str
    recipients: str
    subject: str
    text: str
    links: list[dict[str, str]]
    attachments: list[dict[str, Any]]
    auth: dict[str, str]
    labels: list[str]
    verdict: str
    reasons: list[str]
    category: str | None
    summary: str | None
    summarised_by: str | None

    def brief(self) -> dict[str, Any]:
        """What a list shows: no body, no links."""
        return {
            "id": self.id,
            "received_at": self.received_at,
            "sender_name": self.sender_name,
            "sender_address": self.sender_address,
            "subject": self.subject,
            "verdict": self.verdict,
            "reasons": self.reasons,
            "category": self.category,
            "summary": self.summary,
            "attachments": len(self.attachments),
        }

    def full(self) -> dict[str, Any]:
        return {
            **self.brief(),
            "thread_id": self.thread_id,
            "reply_to": self.reply_to,
            "recipients": self.recipients,
            "text": self.text,
            "links": self.links,
            "attachments": self.attachments,
            "auth": self.auth,
            "labels": self.labels,
            "summarised_by": self.summarised_by,
        }


def _loads(value: str, fallback: Any) -> Any:
    try:
        loaded = json.loads(value)
    except ValueError:
        return fallback
    return loaded if isinstance(loaded, type(fallback)) else fallback


def _stored(row: Any) -> Stored:
    return Stored(
        id=row.id,
        thread_id=row.thread_id,
        received_at=row.received_at,
        sender_name=row.sender_name,
        sender_address=row.sender_address,
        reply_to=row.reply_to,
        recipients=row.recipients,
        subject=row.subject,
        text=row.text,
        links=_loads(row.links, []),
        attachments=_loads(row.attachments, []),
        auth=_loads(row.auth, {}),
        labels=row.labels.split(),
        verdict=row.verdict,
        reasons=_loads(row.reasons, []),
        category=row.category,
        summary=row.summary,
        summarised_by=row.summarised_by,
    )


def get_meta(connection: Connection, key: str) -> str | None:
    return connection.execute(
        select(RuntimeMeta.value).where(RuntimeMeta.key == key)
    ).scalar_one_or_none()


def set_meta(connection: Connection, key: str, value: str) -> None:
    if get_meta(connection, key) is None:
        connection.execute(insert(RuntimeMeta).values(key=key, value=value))
    else:
        connection.execute(update(RuntimeMeta).where(RuntimeMeta.key == key).values(value=value))


def drop_meta(connection: Connection, key: str) -> None:
    connection.execute(delete(RuntimeMeta).where(RuntimeMeta.key == key))


def check_keep(days: int) -> int:
    if not MIN_KEEP <= days <= MAX_KEEP:
        raise ValueError(f"mail is kept {MIN_KEEP} to {MAX_KEEP} days")
    return days


class MailStore:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    # -- settings --------------------------------------------------------------------------------

    def meta(self, key: str) -> str | None:
        with self._engine.connect() as connection:
            return get_meta(connection, key)

    def put_meta(self, key: str, value: str) -> None:
        with self._engine.begin() as connection:
            set_meta(connection, key, value)

    def keep_days(self) -> int:
        value = self.meta(KEEP_KEY)
        try:
            return check_keep(int(value)) if value is not None else DEFAULT_KEEP
        except ValueError:
            return DEFAULT_KEEP

    def last_check(self) -> dict[str, Any] | None:
        value = self.meta(LAST_CHECK_KEY)
        loaded = _loads(value, {}) if value is not None else {}
        return loaded or None

    # -- messages --------------------------------------------------------------------------------

    def known(self, ids: Iterable[str]) -> set[str]:
        wanted = list(ids)
        if not wanted:
            return set()
        with self._engine.connect() as connection:
            return set(
                connection.execute(select(MailMessage.id).where(MailMessage.id.in_(wanted)))
                .scalars()
                .all()
            )

    def first_contact(self, address: str) -> bool:
        """True when the decoy has never had mail from this address before."""
        with self._engine.connect() as connection:
            return (
                connection.execute(
                    select(MailSender.address).where(MailSender.address == address)
                ).first()
                is None
            )

    def add(self, mail: Mail, result: Check, now: int) -> bool:
        """Store one message and remember its sender. False when it was already stored."""
        with self._engine.begin() as connection:
            if connection.execute(select(MailMessage.id).where(MailMessage.id == mail.id)).first():
                return False
            connection.execute(
                insert(MailMessage).values(
                    id=mail.id,
                    thread_id=mail.thread_id,
                    received_at=mail.received_at,
                    fetched_at=now,
                    sender_name=mail.sender_name,
                    sender_address=mail.sender_address,
                    reply_to=mail.reply_to,
                    recipients=mail.recipients,
                    subject=mail.subject,
                    text=mail.text,
                    links=json.dumps([{"text": x.text, "url": x.url} for x in mail.links]),
                    attachments=json.dumps(
                        [{"name": a.name, "mime": a.mime, "size": a.size} for a in mail.attachments]
                    ),
                    auth=json.dumps(mail.auth)[:200],
                    labels=" ".join(sorted(mail.labels))[:500],
                    verdict=result.verdict,
                    reasons=json.dumps(list(result.reasons)),
                )
            )
            if mail.sender_address:
                seen = connection.execute(
                    select(MailSender.address).where(MailSender.address == mail.sender_address)
                ).first()
                if seen is None:
                    connection.execute(
                        insert(MailSender).values(
                            address=mail.sender_address,
                            first_seen=mail.received_at,
                            last_seen=mail.received_at,
                        )
                    )
                else:
                    connection.execute(
                        update(MailSender)
                        .where(MailSender.address == mail.sender_address)
                        .values(last_seen=func.max(MailSender.last_seen, mail.received_at))
                    )
        return True

    def pending_summaries(self, limit: int) -> list[Stored]:
        """Messages the model hasn't summarised yet, newest first; not ones it failed thrice."""
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(MailMessage)
                .where(MailMessage.category.is_(None), MailMessage.tries < MAX_TRIES)
                .order_by(MailMessage.received_at.desc())
                .limit(limit)
            ).all()
        return [_stored(row) for row in rows]

    def set_summary(
        self, message_id: str, *, category: str, summary: str, model: str, check: Check
    ) -> None:
        if category not in MAIL_CATEGORIES:
            category = "other"
        with self._engine.begin() as connection:
            connection.execute(
                update(MailMessage)
                .where(MailMessage.id == message_id)
                .values(
                    category=category,
                    summary=summary[:600],
                    summarised_by=model[:64],
                    verdict=check.verdict,
                    reasons=json.dumps(list(check.reasons)),
                )
            )

    def failed_summary(self, message_id: str) -> None:
        with self._engine.begin() as connection:
            connection.execute(
                update(MailMessage)
                .where(MailMessage.id == message_id)
                .values(tries=MailMessage.tries + 1)
            )

    def messages(
        self,
        *,
        verdict: str | None = None,
        category: str | None = None,
        since: int | None = None,
        limit: int = LIST_LIMIT,
    ) -> list[Stored]:
        query = select(MailMessage)
        if verdict is not None:
            query = query.where(MailMessage.verdict == verdict)
        if category == "unsorted":
            query = query.where(MailMessage.category.is_(None))
        elif category is not None:
            query = query.where(MailMessage.category == category)
        if since is not None:
            query = query.where(MailMessage.received_at >= since)
        query = query.order_by(MailMessage.received_at.desc(), MailMessage.id).limit(
            max(1, min(limit, LIST_LIMIT))
        )
        with self._engine.connect() as connection:
            return [_stored(row) for row in connection.execute(query).all()]

    def get(self, message_id: str) -> Stored | None:
        with self._engine.connect() as connection:
            row = connection.execute(
                select(MailMessage).where(MailMessage.id == message_id)
            ).one_or_none()
        return _stored(row) if row is not None else None

    def for_index(self) -> list[Stored]:
        """Mail Chat search may hold: everything but Suspicious mail."""
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(MailMessage).where(MailMessage.verdict != "suspicious")
            ).all()
        return [_stored(row) for row in rows]

    def counts(self, since: int | None = None) -> dict[str, Any]:
        query = select(MailMessage.verdict, MailMessage.category, func.count()).group_by(
            MailMessage.verdict, MailMessage.category
        )
        if since is not None:
            query = query.where(MailMessage.received_at >= since)
        verdicts = {"safe": 0, "caution": 0, "suspicious": 0}
        categories: dict[str, int] = dict.fromkeys((*MAIL_CATEGORIES, "unsorted"), 0)
        total = 0
        with self._engine.connect() as connection:
            for verdict, category, count in connection.execute(query).all():
                total += count
                verdicts[verdict] = verdicts.get(verdict, 0) + count
                categories[category or "unsorted"] += count
        return {"total": total, "verdicts": verdicts, "categories": categories}

    def purge(self, before: int) -> int:
        """Delete mail received before this time, and senders not seen since. Returns how many."""
        with self._engine.begin() as connection:
            gone = connection.execute(
                delete(MailMessage).where(MailMessage.received_at < before)
            ).rowcount
            connection.execute(
                delete(MailSender).where(MailSender.last_seen < before - 365 * 86400)
            )
        return int(gone or 0)

    def clear(self, connection: Connection) -> int:
        """Everything the Mail agent stored, for a disconnect: messages, senders, history."""
        gone = connection.execute(delete(MailMessage)).rowcount
        connection.execute(delete(MailSender))
        for key in (HISTORY_KEY, ADDRESS_KEY, LAST_CHECK_KEY):
            drop_meta(connection, key)
        return int(gone or 0)

    def search_terms(self, words: str, limit: int = 50) -> list[Stored]:
        """A plain filter for the Mail page: subject, sender or summary containing the words."""
        like = f"%{words.strip()[:100]}%"
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(MailMessage)
                .where(
                    or_(
                        MailMessage.subject.like(like),
                        MailMessage.sender_address.like(like),
                        MailMessage.sender_name.like(like),
                        MailMessage.summary.like(like),
                    )
                )
                .order_by(MailMessage.received_at.desc())
                .limit(limit)
            ).all()
        return [_stored(row) for row in rows]
