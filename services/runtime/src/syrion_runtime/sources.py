"""Source switches (ADR-0029): what Syrion may use right now, within what the PC commands allow.

A switch never adds a folder or lifts a restriction; roots and the vault stay with ``syrion roots``
and ``syrion vault`` at the PC. Turning a source off is always allowed, because it only takes
authority away. Turning one on from the dashboard needs a fresh passkey assertion from the PC's own
passkeys over a challenge that names the source and its current state, so an assertion can't be
replayed after the switch changes again. The command line at the PC may do either, like ``roots``.

Each switch is one ``runtime_meta`` row, ``source.<name>``, holding ``on:<id>`` or ``off:<id>``.
No row means the source's default: on, except the imported ChatGPT and Claude chats (6c) and Mail
(ADR-0064), which start off. Every change is audited with its audit event in one transaction.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, Protocol

from sqlalchemy import Connection, Engine, insert, select, update

from syrion_runtime.audit.chain import append_event
from syrion_runtime.canonical import canonical_bytes, sha256_hex
from syrion_runtime.gateway.errors import ApprovalError
from syrion_runtime.storage.models import RuntimeMeta

SourceName = Literal["vault", "jobs", "groq", "gemini", "chatgpt", "claude", "code", "mail"]
ENABLE_TYPE = "syrion.source.enable"
OWNER = "owner"


@dataclass(frozen=True, slots=True)
class SourceInfo:
    name: SourceName
    label: str
    description: str
    default_on: bool = True


SOURCES: dict[str, SourceInfo] = {
    info.name: info
    for info in (
        SourceInfo("vault", "Vault notes", "Search and open notes in your Obsidian vault"),
        SourceInfo("jobs", "Job Finder", "Read Job Finder's matches from its GitHub repository"),
        SourceInfo("groq", "Groq", "Cloud chat with Groq models (each message needs approval)"),
        SourceInfo(
            "gemini", "Gemini", "Cloud chat with Gemini models (each message needs approval)"
        ),
        SourceInfo(
            "chatgpt",
            "ChatGPT chats",
            "Use the ChatGPT conversations imported into 05_Archive\\AI Chats\\ChatGPT",
            default_on=False,
        ),
        SourceInfo(
            "claude",
            "Claude chats",
            "Use the Claude conversations imported into 05_Archive\\AI Chats\\Claude",
            default_on=False,
        ),
        SourceInfo(
            "code",
            "Code projects",
            "Read your projects' committed READMEs, docs, dependency files and recent commits",
        ),
        SourceInfo(
            "mail",
            "Mail",
            "Read the decoy Gmail account connected with `syrion mail connect` (read-only)",
            default_on=False,
        ),
    )
}


class SourceError(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


class AssertionVerifier(Protocol):
    """The local PasskeyAuth: checks an assertion over a challenge and advances the counter."""

    def verify_approval(self, connection: Connection, bundle: str, credential: object) -> str: ...


@dataclass(frozen=True, slots=True)
class SourceState:
    info: SourceInfo
    enabled: bool


def _now() -> datetime:
    return datetime.now(UTC)


def _key(name: str) -> str:
    return f"source.{name}"


def _state(current: str | None) -> str:
    """The state an enable challenge names: the row, or "default" for a source never switched.
    The first change writes a row with a fresh id, so that challenge can't be used twice."""
    return current if current is not None else "default"


def enable_challenge(name: str, current: str) -> str:
    """The hash a passkey signs to turn exactly this source on from exactly this state."""
    return sha256_hex(
        canonical_bytes({"type": ENABLE_TYPE, "version": 1, "source": name, "state": current})
    )


class Sources:
    def __init__(self, engine: Engine, *, clock: Callable[[], datetime] = _now) -> None:
        self._engine = engine
        self._clock = clock

    @staticmethod
    def _info(name: str) -> SourceInfo:
        info = SOURCES.get(name)
        if info is None:
            raise SourceError("unknown_source", f"sources are {sorted(SOURCES)}")
        return info

    @staticmethod
    def _read(connection: Connection, name: str) -> str | None:
        return connection.execute(
            select(RuntimeMeta.value).where(RuntimeMeta.key == _key(name))
        ).scalar_one_or_none()

    @staticmethod
    def _on(value: str | None, info: SourceInfo | None = None) -> bool:
        if value is None:
            return info is None or info.default_on
        return value.startswith("on:")

    def enabled(self, name: str) -> bool:
        info = self._info(name)
        with self._engine.connect() as connection:
            return self._on(self._read(connection, name), info)

    def enabled_in(self, connection: Connection, name: str) -> bool:
        """``enabled`` inside a transaction the caller already holds."""
        info = self._info(name)
        return self._on(self._read(connection, name), info)

    def states(self) -> list[SourceState]:
        with self._engine.connect() as connection:
            return [
                SourceState(info, self._on(self._read(connection, info.name), info))
                for info in SOURCES.values()
            ]

    def _write(self, connection: Connection, name: str, old: str | None, state: str) -> None:
        value = f"{state}:{secrets.token_hex(8)}"
        if old is None:
            connection.execute(insert(RuntimeMeta).values(key=_key(name), value=value))
        else:
            connection.execute(
                update(RuntimeMeta).where(RuntimeMeta.key == _key(name)).values(value=value)
            )

    def _audit(self, connection: Connection, event: str, name: str, actor: str) -> None:
        append_event(
            connection,
            ts=int(self._clock().timestamp()),
            type=event,
            actor=actor,
            data={"source": name},
        )

    def disable(self, name: str, *, actor: str) -> bool:
        """Turn a source off. Returns False when it was already off (nothing is recorded)."""
        info = self._info(name)
        with self._engine.begin() as connection:
            old = self._read(connection, name)
            if not self._on(old, info):
                return False
            self._write(connection, name, old, "off")
            self._audit(connection, "source.disabled", name, actor)
        return True

    def enable_options(self, name: str) -> str:
        """The challenge the dashboard has the owner's passkey sign. Refused if already on."""
        info = self._info(name)
        with self._engine.connect() as connection:
            current = self._read(connection, name)
        if self._on(current, info):
            raise SourceError("already_on", "this source is already on")
        return enable_challenge(name, _state(current))

    def enable(self, name: str, credential: object, verifier: AssertionVerifier) -> str:
        """Turn a source on with a passkey assertion over its enable challenge. Returns who."""
        info = self._info(name)
        with self._engine.begin() as connection:
            current = self._read(connection, name)
            if self._on(current, info):
                raise SourceError("already_on", "this source is already on")
            try:
                actor = verifier.verify_approval(
                    connection, enable_challenge(name, _state(current)), credential
                )
            except ApprovalError as error:
                raise SourceError("verification_failed", error.detail) from None
            self._write(connection, name, current, "on")
            self._audit(connection, "source.enabled", name, actor)
        return actor

    def enable_at_pc(self, name: str) -> bool:
        """``syrion sources on``: the owner at the PC's command line. False if already on."""
        info = self._info(name)
        with self._engine.begin() as connection:
            current = self._read(connection, name)
            if self._on(current, info):
                return False
            self._write(connection, name, current, "on")
            self._audit(connection, "source.enabled", name, OWNER)
        return True
