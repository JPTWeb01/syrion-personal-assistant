"""Backups of notes before Syrion changes them (ADR-0030).

Before an edit or a restore replaces a note, its bytes are copied to ``<data dir>/note-backups``,
outside the vault, so they never sync to the phone or show up in a search. Each backup is two files:
``<id>.md`` with the exact bytes and ``<id>.json`` with the note's vault-relative path, SHA-256,
size and time. Backups older than 30 days are deleted when a new one is saved and when the runtime
starts. ``syrion notes backups`` lists them at the PC and ``syrion notes restore ID`` puts one back.
"""

from __future__ import annotations

import json
import os
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from syrion_runtime.canonical import sha256_hex

FOLDER = "note-backups"
KEEP = timedelta(days=30)
ID_PATTERN = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{8}$")


class BackupError(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True, slots=True)
class Backup:
    id: str
    path: str  # relative to the vault, "/" separated
    sha256: str
    bytes: int
    created: datetime


def _now() -> datetime:
    return datetime.now(UTC)


class NoteBackups:
    def __init__(self, data_dir: Path, *, clock: Callable[[], datetime] = _now) -> None:
        self.folder = data_dir / FOLDER
        self._clock = clock

    def save(self, relative: str, data: bytes) -> Backup:
        """Copy a note's bytes before it changes. Raises OSError if the copy can't be written."""
        self.folder.mkdir(mode=0o700, exist_ok=True)
        now = self._clock().astimezone(UTC).replace(microsecond=0)
        backup = Backup(
            id=f"{now:%Y%m%d-%H%M%S}-{secrets.token_hex(4)}",
            path=relative,
            sha256=sha256_hex(data),
            bytes=len(data),
            created=now,
        )
        # "x": a new file every time, never an older backup overwritten.
        with open(self.folder / f"{backup.id}.md", "xb") as content:
            content.write(data)
            content.flush()
            os.fsync(content.fileno())
        meta = {
            "path": backup.path,
            "sha256": backup.sha256,
            "bytes": backup.bytes,
            "created": int(now.timestamp()),
        }
        with open(self.folder / f"{backup.id}.json", "x", encoding="utf-8") as sidecar:
            json.dump(meta, sidecar)
        self.prune()
        return backup

    def _load(self, backup_id: str) -> Backup | None:
        try:
            meta = json.loads((self.folder / f"{backup_id}.json").read_text(encoding="utf-8"))
            return Backup(
                id=backup_id,
                path=str(meta["path"]),
                sha256=str(meta["sha256"]),
                bytes=int(meta["bytes"]),
                created=datetime.fromtimestamp(int(meta["created"]), UTC),
            )
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def list(self) -> list[Backup]:
        """Newest first. A backup whose files are damaged is left out."""
        if not self.folder.is_dir():
            return []
        found = [
            backup
            for entry in self.folder.glob("*.json")
            if ID_PATTERN.match(entry.stem) and (backup := self._load(entry.stem)) is not None
        ]
        return sorted(found, key=lambda b: (b.created, b.id), reverse=True)

    def get(self, backup_id: str) -> tuple[Backup, bytes]:
        """The backup and its bytes, checked against the recorded hash."""
        if not ID_PATTERN.match(backup_id):
            raise BackupError("not_found", "no backup has that id")
        backup = self._load(backup_id)
        if backup is None:
            raise BackupError("not_found", "no backup has that id")
        try:
            data = (self.folder / f"{backup_id}.md").read_bytes()
        except OSError:
            raise BackupError("not_found", "the backup's copy is missing") from None
        if sha256_hex(data) != backup.sha256:
            raise BackupError("damaged", "the backup's copy doesn't match its hash")
        return backup, data

    def prune(self) -> int:
        """Delete backups older than 30 days. Returns how many were deleted."""
        if not self.folder.is_dir():
            return 0
        cutoff = self._clock() - KEEP
        removed = 0
        for entry in self.folder.iterdir():
            stem = entry.stem
            if not ID_PATTERN.match(stem) or entry.suffix not in (".md", ".json"):
                continue
            try:
                created = datetime.strptime(stem[:15], "%Y%m%d-%H%M%S").replace(tzinfo=UTC)
            except ValueError:
                continue
            if created < cutoff:
                try:
                    entry.unlink()
                except OSError:
                    continue
                removed += entry.suffix == ".json"
        return removed
