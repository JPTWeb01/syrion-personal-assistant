"""Backups of Syrion's own data (ADR-0052).

A backup is one zip file holding ``manifest.json`` and ``syrion.db``: a consistent SQLite snapshot
taken with SQLite's online backup, so the runtime keeps running while it is made. The snapshot has
every table (approvals, the audit log, chats, the Chat search index, settings, websites, passkeys'
public keys) except dashboard sessions and passkey challenges, which are emptied so a restored copy
always needs a fresh sign-in. No secret is in the database: API keys, the relay token and the
relay's envelope keys live in Windows Credential Manager, and sessions and one-time codes are kept
only as hashes. The owner chose not to encrypt backups, so the folder is limited to the owner,
SYSTEM and Administrators, and is protected like the data folder: never a root, never readable by
any file tool.

The folder is chosen only at the PC with ``syrion backup set``. While the runtime runs it makes one
backup a day and keeps the newest ``KEEP`` of those; ``syrion backup create`` makes one by hand,
never deleted by the timer. ``syrion backup restore`` works only with the runtime closed.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import zipfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from alembic.script import ScriptDirectory
from sqlalchemy import Engine, delete, insert, select, update

from syrion_runtime import __version__
from syrion_runtime.audit.chain import append_event
from syrion_runtime.storage.database import alembic_config
from syrion_runtime.storage.models import RuntimeMeta

logger = logging.getLogger(__name__)

FORMAT = 1
DIR_KEY = "backup_dir"
LAST_KEY = "backup_last"
KEEP = 14  # automatic backups kept; the oldest beyond this are deleted
EVERY = 24 * 3600  # one automatic backup a day
STALE = 3 * 24 * 3600  # Settings warns when the newest backup is older than this
TICK = 600  # how often the timer looks
MAX_DATABASE = 64 * 1024**3  # a database bigger than this in a backup is refused, not unpacked
MAX_MANIFEST = 1024 * 1024
MEMBERS = frozenset({"manifest.json", "syrion.db"})
# Emptied in the snapshot: a restored copy needs a fresh sign-in, and holds no mail (ADR-0064):
# mail is a copy of what Gmail keeps, so a restored copy reads it again from Gmail.
EMPTIED = ("sessions", "auth_challenges", "mail_messages", "mail_senders")
# Also left out: mail's passages in the search index, and where reading Gmail had got to.
_FORGET_MAIL = (
    "DELETE FROM search_chunks WHERE doc_id IN (SELECT id FROM search_docs WHERE source = 'mail')",
    "DELETE FROM search_docs WHERE source = 'mail'",
    "DELETE FROM runtime_meta WHERE key IN ('mail.history', 'mail.last_check')",
)
NAME = re.compile(r"^syrion-backup-(\d{8}-\d{6})(-manual)?\.zip$")
_CHUNK = 1024 * 1024
_SYSTEM_SID = "S-1-5-18"
_ADMINS_SID = "S-1-5-32-544"
_SERVICE_ACCOUNT = "syrion-runtime"


class BackupError(Exception):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class BackupFile:
    name: str
    path: Path
    size: int
    created_at: datetime
    manual: bool


@dataclass(frozen=True)
class Manifest:
    created_at: str
    version: str
    schema: str
    database_bytes: int
    database_sha256: str
    tables: dict[str, int]


@dataclass(frozen=True)
class LastRun:
    at: int
    ok: bool
    file: str | None
    size: int | None
    error: str | None


def _now() -> datetime:
    return datetime.now(UTC)


# -- the folder ----------------------------------------------------------------------------------


def _inside(path: str, parent: str) -> bool:
    try:
        return os.path.commonpath([os.path.normcase(path), os.path.normcase(parent)]) == (
            os.path.normcase(parent)
        )
    except ValueError:  # different drives
        return False


def get_dir(engine: Engine) -> Path | None:
    with engine.connect() as connection:
        value = connection.execute(
            select(RuntimeMeta.value).where(RuntimeMeta.key == DIR_KEY)
        ).scalar_one_or_none()
    return Path(value) if value else None


def protected_dirs(data_dir: Path, engine: Engine | None) -> list[Path]:
    """The runtime's own folders, never a root and never readable by a file tool."""
    folder = get_dir(engine) if engine is not None else None
    return [data_dir, *([folder] if folder is not None else [])]


def _set_meta(engine: Engine, key: str, value: str | None) -> None:
    with engine.begin() as connection:
        if value is None:
            connection.execute(delete(RuntimeMeta).where(RuntimeMeta.key == key))
            return
        found = connection.execute(
            select(RuntimeMeta.key).where(RuntimeMeta.key == key)
        ).scalar_one_or_none()
        if found is None:
            connection.execute(insert(RuntimeMeta).values(key=key, value=value))
        else:
            connection.execute(
                update(RuntimeMeta).where(RuntimeMeta.key == key).values(value=value)
            )


def _audit(
    engine: Engine, event: str, actor: str, clock: Callable[[], datetime], **data: Any
) -> None:
    with engine.begin() as connection:
        append_event(connection, ts=int(clock().timestamp()), type=event, actor=actor, data=data)


def _current_user_sid() -> str:
    whoami = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32" / "whoami.exe"
    out = subprocess.run(  # noqa: S603 - a fixed system program, no shell
        [str(whoami), "/user", "/fo", "csv", "/nh"],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    ).stdout.strip()
    sid = out.rsplit(",", 1)[-1].strip().strip('"')
    if not re.fullmatch(r"S-1-[0-9-]+", sid):
        raise BackupError("acl_failed", "could not read your Windows account")
    return sid


def limit_access(folder: Path) -> None:
    """Only the owner, SYSTEM and Administrators (and syrion-runtime, if that account exists) may
    open the folder; nothing is inherited from the drive."""
    if sys.platform != "win32":
        folder.chmod(0o700)
        return
    icacls = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32" / "icacls.exe"
    grants = [f"*{sid}:(OI)(CI)F" for sid in (_current_user_sid(), _SYSTEM_SID, _ADMINS_SID)]
    result = subprocess.run(  # noqa: S603 - a fixed system program, no shell
        [str(icacls), str(folder), "/inheritance:r", "/grant:r", *grants],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if result.returncode != 0:
        raise BackupError("acl_failed", "could not limit who may open the folder (icacls failed)")
    # The runtime's own account (Set-SyrionAccess.ps1), only if it exists on this PC.
    subprocess.run(  # noqa: S603
        [str(icacls), str(folder), "/grant:r", f"{_SERVICE_ACCOUNT}:(OI)(CI)M"],
        capture_output=True,
        text=True,
        timeout=60,
    )


def set_dir(
    engine: Engine,
    path: str,
    *,
    data_dir: Path,
    roots: Sequence[str],
    clock: Callable[[], datetime] = _now,
    restrict: Callable[[Path], None] = limit_access,
) -> Path:
    """Choose the backup folder (at the PC only). It is made if missing and limited to the owner.
    It may not be, contain or sit inside the data folder or any allowed folder."""
    raw = Path(path).expanduser()
    if not raw.is_absolute():
        raise BackupError("not_absolute", "give the full path, for example H:\\Syrion-backups")
    if raw.anchor and Path(raw.anchor) == raw:
        raise BackupError("drive_root", "choose a folder, not a whole drive")
    real = os.path.realpath(raw)
    data = os.path.realpath(data_dir)
    if _inside(real, data) or _inside(data, real):
        raise BackupError("runtime_data", "keep backups outside Syrion's data folder")
    for root in roots:
        root_real = os.path.realpath(root)
        if _inside(real, root_real) or _inside(root_real, real):
            raise BackupError(
                "inside_root",
                f"the folder overlaps an allowed folder ({root}); agents could read the backups",
            )
    # Made only once every check has passed, so a refused path leaves nothing behind.
    try:
        raw.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise BackupError(
            "cannot_create", f"could not make the folder ({error.strerror})"
        ) from None
    if not raw.is_dir():
        raise BackupError("not_a_folder", "that path is a file, not a folder")
    restrict(Path(real))
    _set_meta(engine, DIR_KEY, real)
    _audit(engine, "backup.folder_set", "owner", clock, folder=real)
    return Path(real)


# -- making a backup -----------------------------------------------------------------------------


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(_CHUNK):
            digest.update(block)
    return digest.hexdigest()


def _quote(identifier: str) -> str:
    return identifier.replace('"', '""')


def _tables(connection: sqlite3.Connection) -> dict[str, int]:
    names = [
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
            "ORDER BY name"
        )
    ]
    return {
        # A backup being checked is untrusted: the name is quoted as an identifier.
        name: connection.execute(f'SELECT count(*) FROM "{_quote(name)}"').fetchone()[0]  # noqa: S608
        for name in names
    }


def _schema(connection: sqlite3.Connection) -> str:
    try:
        row = connection.execute("SELECT version_num FROM alembic_version").fetchone()
    except sqlite3.DatabaseError:
        row = None
    if row is None:
        raise BackupError("no_schema", "the database has no schema version")
    return str(row[0])


def _snapshot(source: Path, target: Path) -> None:
    src = sqlite3.connect(source, timeout=30)
    try:
        dst = sqlite3.connect(target)
        try:
            src.backup(dst)  # one step: a consistent copy while the runtime keeps writing
            dst.execute("PRAGMA journal_mode=DELETE")
            tables = {row[0] for row in dst.execute("SELECT name FROM sqlite_master")}
            for table in EMPTIED:
                if table in tables:  # a database older than a table has nothing in it to empty
                    dst.execute(f'DELETE FROM "{table}"')  # noqa: S608 - fixed names
            if "mail_messages" in tables:
                for statement in _FORGET_MAIL:
                    dst.execute(statement)
            dst.commit()
            dst.execute("VACUUM")
            if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise BackupError("snapshot_broken", "the snapshot failed SQLite's integrity check")
        finally:
            dst.close()
    finally:
        src.close()


def backup_name(at: datetime, *, manual: bool) -> str:
    return f"syrion-backup-{at.strftime('%Y%m%d-%H%M%S')}{'-manual' if manual else ''}.zip"


def create(
    database: Path, folder: Path, *, manual: bool, clock: Callable[[], datetime] = _now
) -> BackupFile:
    """Write one backup into ``folder``. Nothing half-made is left behind if it fails."""
    if not folder.is_dir():
        raise BackupError("no_folder", f"the backup folder is not there: {folder}")
    if not database.is_file():
        raise BackupError("no_database", "there is no database to back up yet")
    at = clock()
    name = backup_name(at, manual=manual)
    final = folder / name
    if final.exists():
        raise BackupError("exists", f"{name} already exists; try again in a second")
    work = Path(tempfile.mkdtemp(prefix=".syrion-backup-", dir=folder))
    partial = folder / f".{name}.{secrets.token_hex(4)}.part"
    try:
        snapshot = work / "syrion.db"
        _snapshot(database, snapshot)
        connection = sqlite3.connect(snapshot)
        try:
            schema = _schema(connection)
            tables = _tables(connection)
        finally:
            connection.close()
        manifest = {
            "format": FORMAT,
            "app": "syrion",
            "version": __version__,
            "created_at": at.isoformat(timespec="seconds"),
            "schema": schema,
            "database": {
                "name": "syrion.db",
                "bytes": snapshot.stat().st_size,
                "sha256": _sha256(snapshot),
            },
            "emptied": list(EMPTIED),
            "tables": tables,
        }
        with zipfile.ZipFile(partial, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", json.dumps(manifest, indent=2, sort_keys=True))
            archive.write(snapshot, "syrion.db")
        with partial.open("rb+") as handle:
            os.fsync(handle.fileno())
        os.replace(partial, final)
    except sqlite3.Error as error:
        raise BackupError(
            "snapshot_failed", f"SQLite could not copy the database ({error})"
        ) from None
    except OSError as error:
        raise BackupError(
            "write_failed", f"could not write the backup ({error.strerror})"
        ) from None
    finally:
        partial.unlink(missing_ok=True)
        shutil.rmtree(work, ignore_errors=True)
    return BackupFile(name, final, final.stat().st_size, at, manual)


def listing(folder: Path) -> list[BackupFile]:
    """Syrion's backups in the folder, newest first. Other files are left alone."""
    found: list[BackupFile] = []
    if not folder.is_dir():
        return found
    for entry in folder.iterdir():
        match = NAME.fullmatch(entry.name)
        if match is None or not entry.is_file():
            continue
        at = datetime.strptime(match.group(1), "%Y%m%d-%H%M%S").replace(tzinfo=UTC)
        found.append(BackupFile(entry.name, entry, entry.stat().st_size, at, bool(match.group(2))))
    return sorted(found, key=lambda b: b.created_at, reverse=True)


def prune(folder: Path, keep: int = KEEP) -> list[str]:
    """Delete automatic backups beyond the newest ``keep``. Manual ones are never deleted."""
    automatic = [b for b in listing(folder) if not b.manual]
    removed = []
    for old in automatic[keep:]:
        old.path.unlink(missing_ok=True)
        removed.append(old.name)
    return removed


# -- checking and restoring ----------------------------------------------------------------------


def _known_revisions() -> set[str]:
    script = ScriptDirectory.from_config(alembic_config("sqlite://"))
    return {revision.revision for revision in script.walk_revisions()}


def verify(path: Path, into: Path) -> Manifest:
    """Check a backup and unpack its database to ``into/syrion.db``: only the two expected files,
    the database's size and SHA-256 as the manifest says, SQLite's integrity check, a schema this
    version of Syrion knows, and the same row counts."""
    if not path.is_file():
        raise BackupError("not_found", f"no such file: {path}")
    try:
        archive = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError):
        raise BackupError("not_a_backup", "the file is not a Syrion backup (not a zip)") from None
    with archive:
        infos = archive.infolist()
        if {info.filename for info in infos} != MEMBERS or len(infos) != len(MEMBERS):
            raise BackupError("not_a_backup", "the zip does not hold exactly a Syrion backup")
        manifest_info = archive.getinfo("manifest.json")
        database_info = archive.getinfo("syrion.db")
        if manifest_info.file_size > MAX_MANIFEST:
            raise BackupError("not_a_backup", "the manifest is too large")
        try:
            raw = json.loads(archive.read(manifest_info))
            database = raw["database"]
            manifest = Manifest(
                created_at=str(raw["created_at"]),
                version=str(raw["version"]),
                schema=str(raw["schema"]),
                database_bytes=int(database["bytes"]),
                database_sha256=str(database["sha256"]),
                tables={str(k): int(v) for k, v in raw["tables"].items()},
            )
            if raw["format"] != FORMAT or raw["app"] != "syrion":
                raise ValueError
        except (ValueError, KeyError, TypeError, AttributeError):
            raise BackupError("not_a_backup", "the manifest is not a Syrion backup's") from None
        if manifest.schema not in _known_revisions():
            raise BackupError(
                "newer_backup",
                f"the backup's schema ({manifest.schema}) is unknown here; update Syrion first",
            )
        if not 0 < manifest.database_bytes <= MAX_DATABASE:
            raise BackupError("too_large", "the database in the backup is too large")
        if database_info.file_size != manifest.database_bytes:
            raise BackupError("changed", "the database's size does not match the manifest")
        target = into / "syrion.db"
        digest = hashlib.sha256()
        written = 0
        with archive.open(database_info) as source, target.open("wb") as sink:
            while block := source.read(_CHUNK):
                written += len(block)
                if written > manifest.database_bytes:
                    raise BackupError("changed", "the database is larger than the manifest says")
                digest.update(block)
                sink.write(block)
        if written != manifest.database_bytes or digest.hexdigest() != manifest.database_sha256:
            raise BackupError("changed", "the database's SHA-256 does not match the manifest")
    connection = sqlite3.connect(target)
    try:
        if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise BackupError("broken", "the database failed SQLite's integrity check")
        if _schema(connection) != manifest.schema or _tables(connection) != manifest.tables:
            raise BackupError("changed", "the database does not match its manifest")
    except sqlite3.DatabaseError:
        raise BackupError("broken", "the file in the backup is not a SQLite database") from None
    finally:
        connection.close()
    return manifest


def runtime_running(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


@dataclass(frozen=True)
class Restored:
    manifest: Manifest
    kept_as: Path | None


def restore(
    path: Path,
    *,
    data_dir: Path,
    upgrade: Callable[[str], None],
    engine_for: Callable[[str], Engine],
    clock: Callable[[], datetime] = _now,
) -> Restored:
    """Replace the database with the backup's. The runtime must be closed. The database being
    replaced is kept beside it as ``syrion.db.before-restore-<time>`` (with its -wal and -shm)."""
    data_dir.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=".restore-", dir=data_dir))
    try:
        manifest = verify(path, work)
        database = data_dir / "syrion.db"
        kept: Path | None = None
        if database.exists():
            stamp = clock().strftime("%Y%m%d-%H%M%S")
            kept = data_dir / f"syrion.db.before-restore-{stamp}"
            try:
                os.replace(database, kept)
                for suffix in ("-wal", "-shm"):
                    side = data_dir / f"syrion.db{suffix}"
                    if side.exists():
                        os.replace(side, data_dir / f"{kept.name}{suffix}")
            except PermissionError:
                raise BackupError(
                    "in_use", "the database is open in another program; close Syrion first"
                ) from None
        os.replace(work / "syrion.db", database)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    url = f"sqlite:///{database.as_posix()}"
    upgrade(url)  # an older backup is brought up to this version's schema
    engine = engine_for(url)
    try:
        _audit(
            engine,
            "backup.restored",
            "owner",
            clock,
            file=path.name,
            created_at=manifest.created_at,
            schema=manifest.schema,
        )
    finally:
        engine.dispose()
    return Restored(manifest, kept)


# -- the record of the last automatic run, and the daily timer -----------------------------------


def last_run(engine: Engine) -> LastRun | None:
    with engine.connect() as connection:
        value = connection.execute(
            select(RuntimeMeta.value).where(RuntimeMeta.key == LAST_KEY)
        ).scalar_one_or_none()
    if not value:
        return None
    try:
        raw = json.loads(value)
        return LastRun(
            at=int(raw["at"]),
            ok=bool(raw["ok"]),
            file=raw.get("file"),
            size=raw.get("size"),
            error=raw.get("error"),
        )
    except (ValueError, KeyError, TypeError):
        return None


def _record(engine: Engine, run: LastRun) -> None:
    _set_meta(
        engine,
        LAST_KEY,
        json.dumps(
            {"at": run.at, "ok": run.ok, "file": run.file, "size": run.size, "error": run.error}
        ),
    )


class BackupService:
    """One automatic backup a day while the runtime runs, into the folder from ``syrion backup
    set``. Each run and each failure is audited; the last one is shown in Settings."""

    def __init__(
        self,
        engine: Engine,
        database: Path,
        *,
        clock: Callable[[], datetime] = _now,
        keep: int = KEEP,
    ) -> None:
        self._engine = engine
        self._database = database
        self._clock = clock
        self._keep = keep

    def due(self) -> bool:
        folder = get_dir(self._engine)
        if folder is None:
            return False
        newest = next((b for b in listing(folder) if not b.manual), None)
        now = self._clock()
        return newest is None or (now - newest.created_at).total_seconds() >= EVERY

    def run_once(self, *, manual: bool = False) -> BackupFile:
        folder = get_dir(self._engine)
        at = int(self._clock().timestamp())
        if folder is None:
            raise BackupError("no_folder", "no backup folder yet: run `syrion backup set PATH`")
        actor = "owner" if manual else "runtime"
        try:
            made = create(self._database, folder, manual=manual, clock=self._clock)
        except BackupError as error:
            if not manual:
                _record(self._engine, LastRun(at, False, None, None, error.code))
            _audit(self._engine, "backup.failed", actor, self._clock, error=error.code)
            raise
        removed = [] if manual else prune(folder, self._keep)
        if not manual:
            _record(self._engine, LastRun(at, True, made.name, made.size, None))
        _audit(
            self._engine,
            "backup.created",
            actor,
            self._clock,
            file=made.name,
            bytes=made.size,
            removed=len(removed),
        )
        return made

    def run_due(self) -> BackupFile | None:
        if not self.due():
            return None
        try:
            return self.run_once()
        except BackupError as error:
            logger.warning("backup: failed (%s)", error.code)
            return None

    def status(self) -> dict[str, Any]:
        folder = get_dir(self._engine)
        files = listing(folder) if folder is not None else []
        newest = files[0] if files else None
        age = (self._clock() - newest.created_at).total_seconds() if newest else None
        last = last_run(self._engine)
        return {
            "folder": str(folder) if folder is not None else None,
            "folder_ok": folder is not None and folder.is_dir(),
            "keep": self._keep,
            "every_hours": EVERY // 3600,
            "count": len(files),
            "total_bytes": sum(f.size for f in files),
            "newest": None
            if newest is None
            else {
                "name": newest.name,
                "bytes": newest.size,
                "created_at": int(newest.created_at.timestamp()),
                "manual": newest.manual,
            },
            "stale": folder is not None and (age is None or age > STALE),
            "last_error": None if last is None or last.ok else last.error,
            "last_error_at": None if last is None or last.ok else last.at,
        }

    async def run(self) -> None:
        while True:
            # A thread can't be cancelled, so on shutdown wait for a check or backup in progress
            # to finish: the engine is disposed only after this task ends, never under it.
            work = asyncio.ensure_future(asyncio.to_thread(self.run_due))
            try:
                await asyncio.shield(work)
            except asyncio.CancelledError:
                with contextlib.suppress(Exception):
                    await work
                raise
            except Exception as error:  # noqa: BLE001 - the timer keeps going
                logger.error("backup: the timer failed (%s)", type(error).__name__)
            await asyncio.sleep(TICK)
