"""The Obsidian vault and how its notes are classified (SECURITY §6, ADR-0029).

The vault is set only at the PC with ``syrion vault set``. It sits on top of roots (ADR-0014): the
vault folder becomes a PRIVATE root and its ``99_Restricted`` folder a RESTRICTED one, so the path
policy and its checked handles apply to every note tool unchanged.

A note's classification, most restrictive wins:

1. Folder: inside a RESTRICTED root, or under any folder named ``Restricted`` or ending in
   ``_Restricted`` (any case) -> RESTRICTED.
2. Frontmatter: ``classification: restricted | private | public`` in the leading ``---`` block,
   read by a line parser, never a YAML library. A block that never closes counts as PRIVATE.
3. Secret patterns: the cloud tools' detector -> RESTRICTED.
4. Otherwise PRIVATE. PUBLIC only when the frontmatter says so and nothing above applies.

Imported chats (6c, ADR-0034) live in ``05_Archive/AI Chats/ChatGPT`` and ``.../Claude``. Each of
those folders belongs to its own source switch as well as the vault's, and both start off: while
one is off, every note tool and the search index act as if the folder weren't there.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import Engine, delete, insert, select, update

from syrion_runtime.audit.chain import append_event
from syrion_runtime.storage.models import RuntimeMeta
from syrion_runtime.tools import fs
from syrion_runtime.tools.cloud import find_secret
from syrion_runtime.tools.paths import NATIVE, FileRefused, Flavour, components
from syrion_runtime.tools.roots import Classification, Root, RootError, RootStore

VAULT_KEY = "vault_path"
RESTRICTED_FOLDER = "99_Restricted"
CHATS_FOLDER = ("05_Archive", "AI Chats")
ARCHIVE_SOURCES = {"chatgpt": "ChatGPT", "claude": "Claude"}  # source -> folder in CHATS_FOLDER
FRONTMATTER_LINES = 200
OWNER = "owner"


class NoteClass(StrEnum):
    PUBLIC = "PUBLIC"
    PRIVATE = "PRIVATE"
    RESTRICTED = "RESTRICTED"


_RANK = {NoteClass.PUBLIC: 0, NoteClass.PRIVATE: 1, NoteClass.RESTRICTED: 2}


def strictest(*classes: NoteClass) -> NoteClass:
    return max(classes, key=_RANK.__getitem__)


class VaultError(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def restricted_name(name: str) -> bool:
    """A folder name that marks everything under it RESTRICTED."""
    folded = name.casefold()
    return folded == "restricted" or folded.endswith("_restricted")


def archive_source(names: Sequence[str]) -> str | None:
    """The imported-chats source a path below the vault belongs to (any case), or None."""
    if len(names) < 3:
        return None
    folded = [n.casefold() for n in names[:3]]
    if folded[:2] != [n.casefold() for n in CHATS_FOLDER]:
        return None
    for source, folder in ARCHIVE_SOURCES.items():
        if folded[2] == folder.casefold():
            return source
    return None


def hidden_name(name: str) -> bool:
    """A name no note tool shows or enters: .obsidian, .trash, .stfolder, .git and the like."""
    return name.startswith(".")


def frontmatter_class(text: str) -> NoteClass | None:
    """The classification the note's frontmatter declares, or None.

    Only a block that starts on the first line with ``---`` counts. A block that never closes is
    PRIVATE, so a stray ``---`` can't make a note PUBLIC. Several declarations: the strictest wins.
    """
    lines = text.lstrip("﻿").splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    found: list[NoteClass] = []
    for line in lines[1 : FRONTMATTER_LINES + 1]:
        if line.strip() in ("---", "..."):
            return strictest(*found) if found else None
        key, sep, value = line.partition(":")
        if not sep or key.strip().casefold() != "classification":
            continue
        word = value.strip().strip("'\"").strip().casefold()
        if word == "public":
            found.append(NoteClass.PUBLIC)
        elif word == "restricted":
            found.append(NoteClass.RESTRICTED)
        else:  # "private", or anything unrecognised
            found.append(NoteClass.PRIVATE)
    return strictest(NoteClass.PRIVATE, *found)  # the block never closed


def content_class(text: str) -> NoteClass:
    """Classification from the text alone: frontmatter and secret patterns."""
    if find_secret([text]) is not None:
        return NoteClass.RESTRICTED
    declared = frontmatter_class(text)
    return declared if declared is not None else NoteClass.PRIVATE


@dataclass(frozen=True, slots=True)
class Vault:
    path: str


def _now() -> datetime:
    return datetime.now(UTC)


class VaultStore:
    """The vault's location in ``runtime_meta``, and setting it up as roots."""

    def __init__(
        self,
        engine: Engine,
        roots: RootStore,
        *,
        clock: Callable[[], datetime] = _now,
        flavour: Flavour = NATIVE,
    ) -> None:
        self._engine = engine
        self._roots = roots
        self._clock = clock
        self.flavour = flavour

    def get(self) -> Vault | None:
        with self._engine.connect() as connection:
            path = connection.execute(
                select(RuntimeMeta.value).where(RuntimeMeta.key == VAULT_KEY)
            ).scalar_one_or_none()
        return Vault(path) if path else None

    def set(self, path: str | os.PathLike[str]) -> tuple[Vault, list[Root]]:
        """Record the vault and add the roots it needs. Returns the vault and the roots added."""
        try:
            real = fs.real_directory(os.fspath(path))
            _, names = components(real, self.flavour)
        except FileRefused as error:
            raise VaultError(error.code, error.detail) from None
        if not names:
            raise VaultError("drive_root", "choose a folder, not a whole drive")
        inside = self.flavour.inside
        current = self._roots.active()
        added: list[Root] = []
        try:
            if not any(not r.restricted and inside(real, r.path) for r in current):
                added.append(self._roots.add(real, Classification.PRIVATE))
            restricted = self.flavour.join(real, RESTRICTED_FOLDER)
            if os.path.isdir(restricted) and not any(
                r.restricted and inside(restricted, r.path) for r in current
            ):
                added.append(self._roots.add(restricted, Classification.RESTRICTED))
        except RootError as error:
            raise VaultError(error.code, error.detail) from None
        now = int(self._clock().timestamp())
        with self._engine.begin() as connection:
            exists = connection.execute(
                select(RuntimeMeta.key).where(RuntimeMeta.key == VAULT_KEY)
            ).scalar_one_or_none()
            if exists is None:
                connection.execute(insert(RuntimeMeta).values(key=VAULT_KEY, value=real))
            else:
                connection.execute(
                    update(RuntimeMeta).where(RuntimeMeta.key == VAULT_KEY).values(value=real)
                )
            append_event(
                connection,
                ts=now,
                type="vault.set",
                actor=OWNER,
                data={"root_ids": [r.id for r in added]},
            )
        return Vault(real), added

    def clear(self) -> bool:
        """Forget the vault (its roots stay until ``syrion roots remove``). False if none."""
        now = int(self._clock().timestamp())
        with self._engine.begin() as connection:
            removed = connection.execute(
                delete(RuntimeMeta).where(RuntimeMeta.key == VAULT_KEY)
            ).rowcount
            if removed:
                append_event(connection, ts=now, type="vault.cleared", actor=OWNER, data={})
        return bool(removed)

    def relative(self, vault: Vault, path: str) -> tuple[str, ...] | None:
        """The names below the vault, or None when path isn't inside it."""
        if not self.flavour.inside(path, vault.path):
            return None
        _, vault_names = components(vault.path, self.flavour)
        _, names = components(path, self.flavour)
        return names[len(vault_names) :]

    def folder_restricted(self, vault: Vault, path: str, *, folder: bool) -> bool:
        """Rule 1's name part: a folder named Restricted (or *_Restricted) on the way down.

        For a file, its folders count, not its own name; for a folder, every name counts.
        """
        names = self.relative(vault, path)
        if names is None:
            return False
        folders = names if folder else names[:-1]
        return any(restricted_name(n) for n in folders)

    def hidden(self, vault: Vault, path: str) -> bool:
        """A path under a dot-folder, or a dot-file itself."""
        names = self.relative(vault, path)
        return names is not None and any(hidden_name(n) for n in names)
