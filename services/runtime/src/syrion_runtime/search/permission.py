"""The standing permission for Chat search (ADR-0033): which sources Chat may search, for 90 days.

Each switch is one ``runtime_meta`` row, ``chatsearch.<name>``, holding ``on:<id>:<until>`` or
``off:<id>``; no row means off. ``vault``, ``chats``, ``jobs``, ``code`` and ``mail`` say which
index Chat may search; ``phone`` whether it may also search when the owner asks from a paired
phone. Mail is never searched for a message sent from a phone, whatever ``phone`` says (ADR-0064).

Turning one on needs a fresh passkey assertion on the PC over a challenge naming the switch and its
current state, like a source switch (ADR-0029), so an old assertion can't turn it on again. The
dashboard's Settings is on the PC only; ``syrion search on`` at the PC's command line may do it
too. It lasts 90 days. Turning it off is always allowed. Every change is audited.

The vault's, Job Finder's, the code projects' and mail's switches also need their source on:
switching the source off stops Chat from searching it at once, and the index forgets it.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import ClassVar, Literal

from sqlalchemy import Connection, Engine, insert, select, update

from syrion_runtime.audit.chain import append_event
from syrion_runtime.canonical import canonical_bytes, sha256_hex
from syrion_runtime.gateway.errors import ApprovalError
from syrion_runtime.sources import OWNER, AssertionVerifier, SourceError, Sources
from syrion_runtime.storage.models import RuntimeMeta

SearchName = Literal["vault", "chats", "jobs", "code", "mail", "phone"]
INDEXED: tuple[str, ...] = ("vault", "chats", "jobs", "code", "mail")  # what goes in the index
NEEDS_SOURCE = ("vault", "jobs", "code", "mail")  # switches that need their source on
PC_ONLY = ("mail",)  # never searched for a message sent from a phone (ADR-0064)
ENABLE_TYPE = "syrion.chatsearch.enable"
LASTS = timedelta(days=90)


@dataclass(frozen=True, slots=True)
class SearchSwitch:
    name: str
    label: str
    description: str


SWITCHES: dict[str, SearchSwitch] = {
    s.name: s
    for s in (
        SearchSwitch("vault", "Vault notes", "Chat may search your notes to answer you"),
        SearchSwitch("chats", "Past chats", "Chat may search your earlier conversations"),
        SearchSwitch(
            "jobs",
            "Job Finder",
            "Chat may search Job Finder's matches, newest lesson and study guides",
        ),
        SearchSwitch(
            "code",
            "Code projects",
            "Chat may search your projects' READMEs, docs, dependency files and recent commits",
        ),
        SearchSwitch(
            "mail",
            "Mail",
            "Chat may search the decoy account's mail (never Suspicious mail, never from a phone)",
        ),
        SearchSwitch(
            "phone",
            "Also from my phone",
            "Chat searches too when you ask from a paired phone",
        ),
    )
}


@dataclass(frozen=True, slots=True)
class SwitchState:
    switch: SearchSwitch
    on: bool  # switched on and not yet expired
    until: int | None  # when it ends, while on
    expired: bool  # it was on and its 90 days ran out


def switch_challenge(enable_type: str, name: str, current: str) -> str:
    return sha256_hex(
        canonical_bytes({"type": enable_type, "version": 1, "switch": name, "state": current})
    )


def enable_challenge(name: str, current: str) -> str:
    return switch_challenge(ENABLE_TYPE, name, current)


def _now() -> datetime:
    return datetime.now(UTC)


def _until(value: str | None) -> int | None:
    """When an ``on`` value ends; None for off or no row."""
    if value is None or not value.startswith("on:"):
        return None
    try:
        return int(value.rsplit(":", 1)[1])
    except ValueError:
        return None


class StandingPermission:
    """Switches that each allow one kind of read for 90 days, stored in ``runtime_meta``.

    A subclass names its ``runtime_meta`` prefix (also the prefix of its audit events), its
    switches, the source each one needs on (if any) and its challenge type.
    """

    PREFIX: ClassVar[str]
    SWITCHES: ClassVar[dict[str, SearchSwitch]]
    NEEDS: ClassVar[dict[str, str]] = {}  # switch -> the source that must be on for it
    ENABLE_TYPE: ClassVar[str]

    def __init__(
        self, engine: Engine, sources: Sources, *, clock: Callable[[], datetime] = _now
    ) -> None:
        self._engine = engine
        self._sources = sources
        self._clock = clock

    def _key(self, name: str) -> str:
        return f"{self.PREFIX}.{name}"

    def _switch(self, name: str) -> SearchSwitch:
        switch = self.SWITCHES.get(name)
        if switch is None:
            raise SourceError("unknown_switch", f"switches are {sorted(self.SWITCHES)}")
        return switch

    def _read(self, connection: Connection, name: str) -> str | None:
        return connection.execute(
            select(RuntimeMeta.value).where(RuntimeMeta.key == self._key(name))
        ).scalar_one_or_none()

    def _ts(self) -> int:
        return int(self._clock().timestamp())

    def _state(self, connection: Connection, name: str) -> SwitchState:
        until = _until(self._read(connection, name))
        live = until is not None and until > self._ts()
        source = self.NEEDS.get(name)
        if live and source is not None and not self._sources.enabled_in(connection, source):
            live = False
        expired = until is not None and until <= self._ts()
        return SwitchState(self.SWITCHES[name], live, until if live else None, expired)

    def states(self) -> list[SwitchState]:
        with self._engine.connect() as connection:
            return [self._state(connection, name) for name in self.SWITCHES]

    def allowed(self, name: str) -> bool:
        self._switch(name)
        with self._engine.connect() as connection:
            return self._state(connection, name).on

    def _write(self, connection: Connection, name: str, old: str | None, value: str) -> None:
        if old is None:
            connection.execute(insert(RuntimeMeta).values(key=self._key(name), value=value))
        else:
            connection.execute(
                update(RuntimeMeta).where(RuntimeMeta.key == self._key(name)).values(value=value)
            )

    def _audit(self, connection: Connection, event: str, name: str, actor: str) -> None:
        append_event(connection, ts=self._ts(), type=event, actor=actor, data={"switch": name})

    def disable(self, name: str, *, actor: str) -> bool:
        """Turn a switch off. False when it was already off (nothing is recorded)."""
        self._switch(name)
        with self._engine.begin() as connection:
            old = self._read(connection, name)
            if _until(old) is None:
                return False
            self._write(connection, name, old, f"off:{secrets.token_hex(8)}")
            self._audit(connection, f"{self.PREFIX}.disabled", name, actor)
        return True

    def expire(self) -> list[str]:
        """Turn off every switch whose 90 days ran out; returns their names (audited once)."""
        gone: list[str] = []
        with self._engine.begin() as connection:
            for name in self.SWITCHES:
                old = self._read(connection, name)
                until = _until(old)
                if until is not None and until <= self._ts():
                    self._write(connection, name, old, f"off:{secrets.token_hex(8)}")
                    self._audit(connection, f"{self.PREFIX}.expired", name, "runtime")
                    gone.append(name)
        return gone

    def _check_can_enable(self, connection: Connection, name: str) -> str:
        if self._state(connection, name).on:
            raise SourceError("already_on", "this switch is already on")
        source = self.NEEDS.get(name)
        if source is not None and not self._sources.enabled_in(connection, source):
            raise SourceError("source_off", f"switch the {source} source on first")
        return self._read(connection, name) or "none"

    def enable_options(self, name: str) -> str:
        """The challenge the dashboard has the owner's passkey sign."""
        self._switch(name)
        with self._engine.connect() as connection:
            current = self._check_can_enable(connection, name)
        return switch_challenge(self.ENABLE_TYPE, name, current)

    def _on_value(self) -> str:
        until = int((self._clock() + LASTS).timestamp())
        return f"on:{secrets.token_hex(8)}:{until}"

    def enable(self, name: str, credential: object, verifier: AssertionVerifier) -> str:
        """Turn a switch on with a passkey assertion over its challenge. Returns who."""
        self._switch(name)
        with self._engine.begin() as connection:
            old = self._read(connection, name)
            current = self._check_can_enable(connection, name)
            try:
                actor = verifier.verify_approval(
                    connection, switch_challenge(self.ENABLE_TYPE, name, current), credential
                )
            except ApprovalError as error:
                raise SourceError("verification_failed", error.detail) from None
            self._write(connection, name, old, self._on_value())
            self._audit(connection, f"{self.PREFIX}.enabled", name, actor)
        return actor

    def enable_at_pc(self, name: str) -> bool:
        """``syrion search on``: the owner at the PC's command line. False if already on."""
        self._switch(name)
        with self._engine.begin() as connection:
            old = self._read(connection, name)
            try:
                self._check_can_enable(connection, name)
            except SourceError as error:
                if error.code == "already_on":
                    return False
                raise
            self._write(connection, name, old, self._on_value())
            self._audit(connection, f"{self.PREFIX}.enabled", name, OWNER)
        return True


class ChatSearchPermission(StandingPermission):
    PREFIX = "chatsearch"
    SWITCHES = SWITCHES
    NEEDS: ClassVar[dict[str, str]] = {name: name for name in NEEDS_SOURCE}
    ENABLE_TYPE = ENABLE_TYPE

    def searchable(self, *, remote: bool) -> list[str]:
        """The indexed sources Chat may search for this message; none from a phone without
        the phone switch."""
        states = {s.switch.name: s.on for s in self.states()}
        if remote and not states["phone"]:
            return []
        return [name for name in INDEXED if states[name] and not (remote and name in PC_ONLY)]
