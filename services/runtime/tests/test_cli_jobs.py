"""``syrion jobs`` (ADR-0031)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from syrion_runtime.cli import EXIT_BROKEN, EXIT_OK, main
from tests.tools.jobfinder_support import JobFinderRepo


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    from syrion_runtime.settings import get_settings

    path = tmp_path / "data"
    monkeypatch.setenv("SYRION_DATA_DIR", str(path))
    get_settings.cache_clear()
    yield path
    get_settings.cache_clear()


@pytest.fixture
def clone(tmp_path: Path) -> Path:
    repo = JobFinderRepo(Path(os.path.realpath(tmp_path)) / "jobs")
    repo.push([])
    clone = repo.make_clone()
    repo.use_https_origin("https://github.com/example/job-finder.git")
    return clone


def test_jobs_set_show_clear(
    data_dir: Path, clone: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["jobs", "show"]) == EXIT_OK
    assert "isn't set" in capsys.readouterr().out
    assert main(["jobs", "set", str(clone)]) == EXIT_OK
    assert str(clone) in capsys.readouterr().out
    assert main(["jobs", "show"]) == EXIT_OK
    out = capsys.readouterr().out
    assert f"Job Finder: {clone}" in out
    assert "source: on" in out
    assert main(["sources", "off", "jobs"]) == EXIT_OK
    capsys.readouterr()
    assert main(["jobs", "show"]) == EXIT_OK
    assert "source: off" in capsys.readouterr().out
    assert main(["jobs", "clear"]) == EXIT_OK
    assert "Job Finder cleared" in capsys.readouterr().out
    assert main(["jobs", "clear"]) == EXIT_OK
    assert "wasn't set" in capsys.readouterr().out


def test_jobs_set_refuses_a_folder_that_isnt_a_clone(
    data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "plain").mkdir()
    assert main(["jobs", "set", str(tmp_path / "plain")]) == EXIT_BROKEN
    assert "Job Finder not set (not_a_clone)" in capsys.readouterr().err
