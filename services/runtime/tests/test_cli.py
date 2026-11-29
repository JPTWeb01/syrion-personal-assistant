"""``syrion audit verify``."""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest

from syrion_runtime.audit import append_event
from syrion_runtime.cli import EXIT_BROKEN, EXIT_OK, EXIT_UNAVAILABLE, main
from syrion_runtime.storage.database import create_db_engine, upgrade_to_head


def _database(tmp_path: Path, events: int = 3) -> Path:
    path = tmp_path / "syrion.db"
    url = f"sqlite:///{path.as_posix()}"
    upgrade_to_head(url)
    engine = create_db_engine(url)
    for n in range(events):
        with engine.begin() as connection:
            append_event(connection, ts=n, type="test.event", actor="runtime", data={"n": n})
    engine.dispose()
    return path


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_intact_chain(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = _database(tmp_path)
    before = _digest(path)
    assert main(["audit", "verify", "--database", str(path)]) == EXIT_OK
    output = capsys.readouterr().out
    assert "OK: 3 events" in output
    assert "Newest event: #3" in output
    assert "Head hash:" in output
    assert _digest(path) == before  # verification never writes


def test_empty_log(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = _database(tmp_path, events=0)
    assert main(["audit", "verify", "--database", str(path)]) == EXIT_OK
    assert "empty" in capsys.readouterr().out


def test_broken_chain(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = _database(tmp_path)
    connection = sqlite3.connect(path)
    connection.execute("DROP TRIGGER audit_events_no_update")
    connection.execute("UPDATE audit_events SET actor = 'someone' WHERE seq = 2")
    connection.commit()
    connection.close()
    assert main(["audit", "verify", "--database", str(path)]) == EXIT_BROKEN
    output = capsys.readouterr().out
    assert "FAILED at event #2" in output
    assert "Events verified before the failure: 1" in output


def test_missing_database_is_not_created(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "nothing.db"
    assert main(["audit", "verify", "--database", str(path)]) == EXIT_UNAVAILABLE
    assert "No database" in capsys.readouterr().err
    assert not path.exists()


def test_database_without_audit_table(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "old.db"
    sqlite3.connect(path).close()
    assert main(["audit", "verify", "--database", str(path)]) == EXIT_UNAVAILABLE
    assert "no audit log" in capsys.readouterr().out


def test_default_database_comes_from_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from syrion_runtime.settings import get_settings

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    _database(data_dir)
    monkeypatch.setenv("SYRION_DATA_DIR", str(data_dir))
    get_settings.cache_clear()
    try:
        assert main(["audit", "verify"]) == EXIT_OK
    finally:
        get_settings.cache_clear()
    assert "OK: 3 events" in capsys.readouterr().out


def test_usage_errors_exit_nonzero() -> None:
    with pytest.raises(SystemExit) as raised:
        main(["audit"])
    assert raised.value.code == 2
