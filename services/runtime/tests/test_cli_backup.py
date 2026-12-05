"""``syrion backup`` (ADR-0052)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from syrion_runtime.cli import EXIT_BROKEN, EXIT_OK, EXIT_UNAVAILABLE, main
from syrion_runtime.storage import backup


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    from syrion_runtime.settings import get_settings

    path = tmp_path / "data"
    monkeypatch.setenv("SYRION_DATA_DIR", str(path))
    # A port nothing listens on, so restore does not think the runtime is running.
    monkeypatch.setenv("SYRION_PORT", "1031")
    monkeypatch.setattr(backup, "limit_access", lambda _: None)
    get_settings.cache_clear()
    yield path
    get_settings.cache_clear()


def test_set_create_list_verify_and_restore(
    data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "Backups"
    assert main(["backup"]) == EXIT_OK
    assert "No backup folder yet" in capsys.readouterr().out
    assert main(["backup", "create"]) == EXIT_BROKEN
    assert "no_folder" in capsys.readouterr().err

    assert main(["backup", "set", str(folder)]) == EXIT_OK
    out = capsys.readouterr().out
    assert str(folder) in out
    assert "not encrypted" in out
    assert main(["backup", "show"]) == EXIT_OK
    assert "No backups yet." in capsys.readouterr().out

    assert main(["backup", "create"]) == EXIT_OK
    assert "never deleted" in capsys.readouterr().out
    (name,) = [p.name for p in folder.iterdir()]
    assert name.endswith("-manual.zip")
    assert main(["backup", "list"]) == EXIT_OK
    assert name in capsys.readouterr().out
    assert main(["backup", "show"]) == EXIT_OK
    assert f"Newest: {name}" in capsys.readouterr().out

    # A bare name means the file in the backup folder.
    assert main(["backup", "verify", name]) == EXIT_OK
    assert "Backup OK" in capsys.readouterr().out

    assert main(["backup", "restore", name, "--yes"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "Restored the backup" in out
    assert "syrion passkey enroll" in out
    assert list(data_dir.glob("syrion.db.before-restore-*"))


def test_restore_asks_first_and_refuses_while_syrion_runs(
    data_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    folder = tmp_path / "Backups"
    assert main(["backup", "set", str(folder)]) == EXIT_OK
    assert main(["backup", "create"]) == EXIT_OK
    (made,) = folder.iterdir()
    capsys.readouterr()

    monkeypatch.setattr("builtins.input", lambda _: "yes")
    assert main(["backup", "restore", str(made)]) == EXIT_BROKEN
    assert "Nothing was changed." in capsys.readouterr().out
    assert not list(data_dir.glob("syrion.db.before-restore-*"))

    monkeypatch.setattr(backup, "runtime_running", lambda host, port: True)
    assert main(["backup", "restore", str(made), "--yes"]) == EXIT_UNAVAILABLE
    assert "Close it first" in capsys.readouterr().err


def test_verify_says_what_is_wrong(
    data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    junk = tmp_path / "junk.zip"
    junk.write_bytes(b"nope")
    assert main(["backup", "verify", str(junk)]) == EXIT_BROKEN
    assert "Backup NOT OK (not_a_backup)" in capsys.readouterr().err
