"""``syrion projects`` (ADR-0035)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from syrion_runtime.cli import EXIT_BROKEN, EXIT_OK, main


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    from syrion_runtime.settings import get_settings

    path = tmp_path / "data"
    monkeypatch.setenv("SYRION_DATA_DIR", str(path))
    get_settings.cache_clear()
    yield path
    get_settings.cache_clear()


def test_projects_set_show_clear(
    data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = Path(os.path.realpath(tmp_path)) / "git-project"
    folder.mkdir()
    assert main(["projects", "show"]) == EXIT_OK
    assert "No projects folder" in capsys.readouterr().out
    assert main(["projects", "set", str(folder)]) == EXIT_OK
    assert str(folder) in capsys.readouterr().out
    assert main(["projects", "show"]) == EXIT_OK
    out = capsys.readouterr().out
    assert f"Projects folder: {folder}" in out
    assert "source: on" in out
    assert main(["sources", "off", "code"]) == EXIT_OK
    capsys.readouterr()
    assert main(["projects", "show"]) == EXIT_OK
    assert "source: off" in capsys.readouterr().out
    assert main(["projects", "clear"]) == EXIT_OK
    assert "cleared" in capsys.readouterr().out
    assert main(["projects", "clear"]) == EXIT_OK
    assert "No projects folder was set" in capsys.readouterr().out


def test_projects_set_refuses_the_data_folder_and_a_missing_one(
    data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    assert main(["projects", "set", str(tmp_path)]) == EXIT_BROKEN
    assert "protected" in capsys.readouterr().err
    assert main(["projects", "set", str(tmp_path / "missing")]) == EXIT_BROKEN
    assert "not set" in capsys.readouterr().err
