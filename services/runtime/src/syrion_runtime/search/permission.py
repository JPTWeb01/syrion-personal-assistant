"""The standing permission for Chat search (ADR-0033): which sources Chat may search, for 90 days.

Each switch is one ``runtime_meta`` row, ``chatsearch.<name>``, holding ``on:<id>:<until>`` or
``off:<id>``; no row means off. ``vault``, ``chats`` and ``jobs`` say which index Chat may search;
``phone`` whether it may also search when the owner asks from a paired phone.

Turning one on needs a fresh passkey assertion on the PC over a challenge naming the switch and its
current state, like a source switch (ADR-0029), so an old assertion can't turn it on again. The
dashboard's Settings is on the PC only; ``syrion search on`` at the PC's command line may do it
too. It lasts 90 days. Turning it off is always allowed. Every change is audited.

The vault's and Job Finder's switches also need their source to be on: switching the source off
stops Chat from searching it at once, and the index forgets it.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import Connection, Engine, insert, select, update

from syrion_runtime.audit.chain import append_event
from syrion_runtime.canonical import canonical_bytes, sha256_hex
from syrion_runtime.gateway.errors import ApprovalError
from syrion_runtime.sources import OWNER, AssertionVerifier, SourceError, Sources
from syrion_runtime.storage.models import RuntimeMeta

SearchName = Literal["vault", "chats", "jobs", "phone"]
INDEXED: tuple[str, ...] = ("vault", "chats", "jobs")  # what goes in the index
NEEDS_SOURCE = ("vault", "jobs")  # switches that need the source of the same name on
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


def enable_challenge(name: str, current: str) -> str:
    return sha256_hex(
        canonical_bytes({"type": ENABLE_TYPE, "version": 1, "switch": name, "state": current})
    )


def _now() -> datetime:
    return datetime.now(UTC)


def _key(name: str) -> str:
    return f"chatsearch.{name}"


def _until(value: str | None) -> int | None:
    """When an ``on`` value ends; None for off or no row."""
    if value is None or not value.startswith("on:"):
        return None
    try:
        return int(value.rsplit(":", 1)[1])
    except ValueError:
        return None


class ChatSearchPermission:
    def __init__(
        self, engine: Engine, sources: Sources, *, clock: Callable[[], datetime] = _now
    ) -> None:
        self._engine = engine
        self._sources = sources
        self._clock = clock

    @staticmethod
    def _switch(name: str) -> SearchSwitch:
        switch = SWITCHES.get(name)
        if switch is None:
            raise SourceError("unknown_switch", f"switches are {sorted(SWITCHES)}")
        return switch

    @staticmethod
    def _read(connection: Connection, name: str) -> str | None:
        return connection.execute(
            select(RuntimeMeta.value).where(RuntimeMeta.key == _key(name))
        ).scalar_one_or_none()

    def _ts(self) -> int:
        return int(self._clock().timestamp())

    def _state(self, connection: Connection, name: str) -> SwitchState:
        until = _until(self._read(connection, name))
        live = until is not None and until > self._ts()
        if live and name in NEEDS_SOURCE and not self._sources.enabled_in(connection, name):
            live = False
        expired = until is not None and until <= self._ts()
        return SwitchState(SWITCHES[name], live, until if live else None, expired)

    def states(self) -> list[SwitchState]:
        with self._engine.connect() as connection:
            return [self._state(connection, name) for name in SWITCHES]

    def allowed(self, name: str) -> bool:
        self._switch(name)
        with self._engine.connect() as connection:
            return self._state(connection, name).on

    def searchable(self, *, remote: bool) -> list[str]:
        """The indexed sources Chat may search for this message; none from a phone without
        the phone switch."""
        states = {s.switch.name: s.on for s in self.states()}
        if remote and not states["phone"]:
            return []
        return [name for name in INDEXED if states[name]]

    def _write(self, connection: Connection, name: str, old: str | None, value: str) -> None:
        if old is None:
            connection.execute(insert(RuntimeMeta).values(key=_key(name), value=value))
        else:
            connection.execute(
                update(RuntimeMeta).where(RuntimeMeta.key == _key(name)).values(value=value)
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
            self._audit(connection, "chatsearch.disabled", name, actor)
        return True

    def expire(self) -> list[str]:
        """Turn off every switch whose 90 days ran out; returns their names (audited once)."""
        gone: list[str] = []
        with self._engine.begin() as connection:
            for name in SWITCHES:
                old = self._read(connection, name)
                until = _until(old)
                if until is not None and until <= self._ts():
                    self._write(connection, name, old, f"off:{secrets.token_hex(8)}")
                    self._audit(connection, "chatsearch.expired", name, "runtime")
                    gone.append(name)
        return gone

    def _check_can_enable(self, connection: Connection, name: str) -> str:
        if self._state(connection, name).on:
            raise SourceError("already_on", "this switch is already on")
        if name in NEEDS_SOURCE and not self._sources.enabled_in(connection, name):
            raise SourceError("source_off", f"switch the {name} source on first")
        return self._read(connection, name) or "none"

    def enable_options(self, name: str) -> str:
        """The challenge the dashboard has the owner's passkey sign."""
        self._switch(name)
        with self._engine.connect() as connection:
            current = self._check_can_enable(connection, name)
        return enable_challenge(name, current)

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
                    connection, enable_challenge(name, current), credential
                )
            except ApprovalError as error:
                raise SourceError("verification_failed", error.detail) from None
            self._write(connection, name, old, self._on_value())
            self._audit(connection, "chatsearch.enabled", name, actor)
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
            self._audit(connection, "chatsearch.enabled", name, OWNER)
        return True
