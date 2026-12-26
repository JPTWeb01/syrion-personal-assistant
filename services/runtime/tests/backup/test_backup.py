"""Backups of Syrion's own data (ADR-0052): what goes in, what is checked, what is kept."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import subprocess
import sys
import threading
import time
import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import Engine, insert, select, text

from syrion_runtime.audit.chain import append_event, iter_events, verify_chain
from syrion_runtime.mail.checks import Check
from syrion_runtime.mail.parse import parse
from syrion_runtime.mail.store import MailStore
from syrion_runtime.storage import backup
from syrion_runtime.storage.backup import BackupError, BackupService
from syrion_runtime.storage.database import (
    alembic_config,
    create_db_engine,
    head_revision,
    upgrade_to_head,
)
from syrion_runtime.storage.models import Enrollment, Passkey, Session
from syrion_runtime.tools.roots import Classification, RootError, RootStore
from tests.mail.conftest import NOW, raw_message

T0 = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)


class Clock:
    def __init__(self, at: datetime = T0) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    path = tmp_path / "data"
    path.mkdir()
    return path


@pytest.fixture
def engine(data_dir: Path) -> Iterator[Engine]:
    url = f"sqlite:///{(data_dir / 'syrion.db').as_posix()}"
    upgrade_to_head(url)
    engine = create_db_engine(url)
    with engine.begin() as connection:
        connection.execute(
            insert(Enrollment).values(
                id="e" * 32, code_hash="c" * 64, created_at=1, expires_at=2, used_at=1
            )
        )
        connection.execute(
            insert(Passkey).values(
                id="p" * 32,
                credential_id=b"x" * 16,
                public_key=b"key",
                sign_count=0,
                rp_id="localhost",
                label="PC",
                enrollment_id="e" * 32,
                created_at=1,
            )
        )
        connection.execute(
            insert(Session).values(
                token_hash="t" * 64,
                passkey_id="p" * 32,
                created_at=1,
                last_seen_at=1,
                expires_at=2,
            )
        )
        append_event(connection, ts=1, type="test.event", actor="owner", data={"n": 1})
    yield engine
    engine.dispose()


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    path = tmp_path / "backups"
    path.mkdir()
    return path


def _no_acl(_: Path) -> None:
    pass


def test_a_backup_holds_a_checked_snapshot_without_sessions(
    engine: Engine, data_dir: Path, folder: Path, tmp_path: Path
) -> None:
    made = backup.create(data_dir / "syrion.db", folder, manual=False, clock=Clock())
    assert made.name == "syrion-backup-20261205-090000.zip"
    assert not made.manual
    with zipfile.ZipFile(made.path) as archive:
        assert sorted(archive.namelist()) == ["manifest.json", "syrion.db"]
        manifest = json.loads(archive.read("manifest.json"))
    assert manifest["schema"] == head_revision()
    assert manifest["tables"]["sessions"] == 0
    assert manifest["tables"]["passkeys"] == 1
    assert manifest["tables"]["audit_events"] == 1
    # Nothing half-made is left in the folder.
    assert [p.name for p in folder.iterdir()] == [made.name]
    # The live database still has its session.
    with engine.connect() as connection:
        assert connection.execute(select(Session.token_hash)).all()

    into = tmp_path / "check"
    into.mkdir()
    checked = backup.verify(made.path, into)
    assert checked.tables == manifest["tables"]
    copy = sqlite3.connect(into / "syrion.db")
    try:
        assert copy.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        assert copy.execute("SELECT count(*) FROM auth_challenges").fetchone()[0] == 0
    finally:
        copy.close()


def test_a_backup_holds_no_mail(
    engine: Engine, data_dir: Path, folder: Path, tmp_path: Path
) -> None:
    """ADR-0064: mail, its senders, its index rows and its Gmail bookmark stay out of backups."""
    mail = parse(raw_message("a1"))
    assert mail is not None
    MailStore(engine).add(mail, Check("safe"), NOW)
    with engine.begin() as c:
        c.execute(
            text(
                "INSERT INTO search_docs(id, source, path, sha256, size, mtime, classification, "
                "indexed_at) VALUES (5, 'mail', 'a1', :s, 1, 1, 'private', 1)"
            ),
            {"s": "0" * 64},
        )
        c.execute(
            text(
                "INSERT INTO search_chunks(id, doc_id, position, heading, text) "
                "VALUES (9, 5, 0, 'Ana: Lunch', 'Are you free?')"
            )
        )
        c.execute(text("INSERT INTO runtime_meta(key, value) VALUES ('mail.history', '77')"))
    made = backup.create(data_dir / "syrion.db", folder, manual=True, clock=Clock())
    into = tmp_path / "check"
    into.mkdir()
    checked = backup.verify(made.path, into)
    assert checked.tables["mail_messages"] == 0
    copy = sqlite3.connect(into / "syrion.db")
    try:
        for query in (
            "SELECT count(*) FROM search_docs WHERE source = 'mail'",
            "SELECT count(*) FROM search_chunks",
            "SELECT count(*) FROM search_fts WHERE search_fts MATCH 'free'",
            "SELECT count(*) FROM runtime_meta WHERE key LIKE 'mail.%'",
        ):
            assert copy.execute(query).fetchone()[0] == 0, query
    finally:
        copy.close()
    with engine.connect() as c:  # the live database keeps its mail
        assert c.execute(text("SELECT count(*) FROM mail_messages")).scalar() == 1


def _rewrite(source: Path, target: Path, **changes: bytes | str) -> None:
    with zipfile.ZipFile(source) as old, zipfile.ZipFile(target, "w") as new:
        for name in old.namelist():
            if name in changes:
                continue
            new.writestr(name, old.read(name))
        for name, data in changes.items():
            new.writestr(name, data)


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ("extra", "not_a_backup"),
        ("database", "changed"),
        ("manifest", "not_a_backup"),
        ("schema", "newer_backup"),
        ("size", "changed"),
    ],
)
def test_verify_refuses_a_changed_backup(
    engine: Engine, data_dir: Path, folder: Path, tmp_path: Path, change: str, code: str
) -> None:
    made = backup.create(data_dir / "syrion.db", folder, manual=True, clock=Clock())
    with zipfile.ZipFile(made.path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        database = archive.read("syrion.db")
    bad = tmp_path / "bad.zip"
    if change == "extra":
        _rewrite(made.path, bad, **{"../evil.txt": "x"})
    elif change == "database":
        flipped = bytearray(database)
        flipped[-1] ^= 0xFF
        _rewrite(made.path, bad, **{"syrion.db": bytes(flipped)})
    elif change == "manifest":
        _rewrite(made.path, bad, **{"manifest.json": "{}"})
    elif change == "schema":
        manifest["schema"] = "9999"
        _rewrite(made.path, bad, **{"manifest.json": json.dumps(manifest)})
    else:
        manifest["database"]["bytes"] += 1
        _rewrite(made.path, bad, **{"manifest.json": json.dumps(manifest)})
    into = tmp_path / "check"
    into.mkdir()
    with pytest.raises(BackupError) as error:
        backup.verify(bad, into)
    assert error.value.code == code


def test_verify_refuses_what_is_not_a_backup(tmp_path: Path) -> None:
    junk = tmp_path / "junk.zip"
    junk.write_bytes(b"not a zip")
    with pytest.raises(BackupError) as error:
        backup.verify(junk, tmp_path)
    assert error.value.code == "not_a_backup"
    with pytest.raises(BackupError) as error:
        backup.verify(tmp_path / "missing.zip", tmp_path)
    assert error.value.code == "not_found"


def test_prune_keeps_the_newest_daily_backups_and_every_manual_one(folder: Path) -> None:
    for day in range(20):
        at = T0 - timedelta(days=day)
        (folder / backup.backup_name(at, manual=False)).write_bytes(b"x")
    manual = folder / backup.backup_name(T0 - timedelta(days=30), manual=True)
    manual.write_bytes(b"x")
    other = folder / "notes.txt"
    other.write_text("mine")
    removed = backup.prune(folder, keep=14)
    assert len(removed) == 6
    left = backup.listing(folder)
    assert len([b for b in left if not b.manual]) == 14
    assert left[0].created_at == T0
    assert manual.exists()
    assert other.exists()


def test_the_daily_timer_runs_once_a_day_and_records_failures(
    engine: Engine, data_dir: Path, folder: Path
) -> None:
    clock = Clock()
    service = BackupService(engine, data_dir / "syrion.db", clock=clock, keep=2)
    assert not service.due()  # no folder yet
    assert service.status()["folder"] is None
    assert service.status()["stale"] is False

    backup.set_dir(engine, str(folder), data_dir=data_dir, roots=[], restrict=_no_acl)
    assert service.due()
    assert service.run_due() is not None
    assert not service.due()
    clock.at += timedelta(hours=23)
    assert service.run_due() is None
    clock.at += timedelta(hours=1)
    assert service.run_due() is not None
    clock.at += timedelta(days=1)
    service.run_due()
    status = service.status()
    assert status["count"] == 2  # keep=2
    assert status["newest"]["created_at"] == int(clock.at.timestamp())
    assert status["stale"] is False
    assert status["last_error"] is None

    # The drive is gone: the failure is recorded and audited, and the timer goes on.
    for item in folder.iterdir():
        item.unlink()
    folder.rmdir()
    clock.at += timedelta(days=4)
    assert service.run_due() is None
    status = service.status()
    assert status["folder_ok"] is False
    assert status["last_error"] == "no_folder"
    assert status["stale"] is True
    with engine.connect() as connection:
        types = [e.type for e in iter_events(connection)]
        assert verify_chain(connection).ok
    assert types.count("backup.created") == 3
    assert types[-1] == "backup.failed"
    assert "backup.folder_set" in types


def test_stopping_the_timer_waits_for_a_check_in_progress(engine: Engine, data_dir: Path) -> None:
    started = threading.Event()
    finished: list[bool] = []

    class Slow(BackupService):
        def run_due(self) -> None:  # type: ignore[override]
            started.set()
            time.sleep(0.3)
            finished.append(True)

    async def stop_mid_check() -> None:
        task = asyncio.create_task(Slow(engine, data_dir / "syrion.db").run())
        await asyncio.to_thread(started.wait)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # Shutdown disposes the engine only after this, so no thread may still be using it.
        assert finished == [True]

    asyncio.run(stop_mid_check())


def test_the_folder_is_checked_and_kept_away_from_file_tools(
    engine: Engine, data_dir: Path, tmp_path: Path
) -> None:
    restricted: list[Path] = []
    vault = tmp_path / "Documents" / "Vault"
    vault.mkdir(parents=True)
    roots = [str(vault)]
    for path, code in [
        ("relative\\folder", "not_absolute"),
        (str(data_dir / "backups"), "runtime_data"),
        (str(vault / "backups"), "inside_root"),
        (str(tmp_path / "Documents"), "inside_root"),  # holds the vault
    ]:
        with pytest.raises(BackupError) as error:
            backup.set_dir(engine, path, data_dir=data_dir, roots=roots, restrict=restricted.append)
        assert error.value.code == code, path
    assert restricted == []
    # A refused folder is not made.
    assert not (data_dir / "backups").exists()
    assert not (vault / "backups").exists()
    with pytest.raises(BackupError) as error:
        backup.set_dir(
            engine, Path(tmp_path.anchor).as_posix(), data_dir=data_dir, roots=[], restrict=_no_acl
        )
    assert error.value.code == "drive_root"

    chosen = backup.set_dir(
        engine,
        str(tmp_path / "Backups"),
        data_dir=data_dir,
        roots=roots,
        restrict=restricted.append,
    )
    assert restricted == [chosen]
    assert backup.get_dir(engine) == chosen
    protected = backup.protected_dirs(data_dir, engine)
    assert protected == [data_dir, chosen]
    store = RootStore(engine, protected=protected)
    with pytest.raises(RootError) as refused:
        store.add(chosen, Classification.PRIVATE)
    assert refused.value.code == "runtime_data"


def test_restore_replaces_the_database_and_keeps_the_old_one(
    engine: Engine, data_dir: Path, folder: Path
) -> None:
    made = backup.create(data_dir / "syrion.db", folder, manual=True, clock=Clock())
    with engine.begin() as connection:
        append_event(connection, ts=2, type="test.after", actor="owner")
    engine.dispose()

    restored = backup.restore(
        made.path,
        data_dir=data_dir,
        upgrade=upgrade_to_head,
        engine_for=create_db_engine,
        clock=Clock(T0 + timedelta(hours=1)),
    )
    assert restored.kept_as == data_dir / "syrion.db.before-restore-20261205-100000"
    assert restored.kept_as.exists()
    fresh = create_db_engine(f"sqlite:///{(data_dir / 'syrion.db').as_posix()}")
    try:
        with fresh.connect() as connection:
            types = [e.type for e in iter_events(connection)]
            assert verify_chain(connection).ok
            assert connection.execute(select(Session.token_hash)).all() == []
            assert connection.execute(select(Passkey.id)).all() == [("p" * 32,)]
    finally:
        fresh.dispose()
    assert types == ["test.event", "backup.restored"]  # the event after the backup is gone
    assert not list(data_dir.glob(".restore-*"))


def test_an_older_backup_is_brought_up_to_date(
    data_dir: Path, folder: Path, tmp_path: Path
) -> None:
    old = tmp_path / "old"
    old.mkdir()
    url = f"sqlite:///{(old / 'syrion.db').as_posix()}"
    command.upgrade(alembic_config(url), "0013")
    made = backup.create(old / "syrion.db", folder, manual=True, clock=Clock())
    restored = backup.restore(
        made.path, data_dir=data_dir, upgrade=upgrade_to_head, engine_for=create_db_engine
    )
    assert restored.manifest.schema == "0013"
    assert restored.kept_as is None  # nothing was there
    copy = sqlite3.connect(data_dir / "syrion.db")
    try:
        assert (
            copy.execute("SELECT version_num FROM alembic_version").fetchone()[0] == head_revision()
        )
    finally:
        copy.close()


def test_a_bad_backup_leaves_the_database_alone(
    engine: Engine, data_dir: Path, tmp_path: Path
) -> None:
    junk = tmp_path / "junk.zip"
    junk.write_bytes(b"nope")
    engine.dispose()
    before = (data_dir / "syrion.db").read_bytes()
    with pytest.raises(BackupError):
        backup.restore(
            junk, data_dir=data_dir, upgrade=upgrade_to_head, engine_for=create_db_engine
        )
    assert (data_dir / "syrion.db").read_bytes() == before
    assert not list(data_dir.glob("syrion.db.before-restore-*"))


@pytest.mark.skipif(sys.platform != "win32", reason="Windows permissions")
def test_the_folder_is_limited_to_the_owner(tmp_path: Path) -> None:
    folder = tmp_path / "Backups"
    folder.mkdir()
    backup.limit_access(folder)
    shown = subprocess.run(  # noqa: S603
        ["icacls", str(folder)],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "(I)" not in shown  # nothing inherited from the drive
    assert "Everyone" not in shown
    assert "Users:" not in shown.replace("BUILTIN\\Administrators", "")
