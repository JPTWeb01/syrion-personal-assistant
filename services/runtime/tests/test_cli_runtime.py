"""``syrion runtime`` and ``syrion startup`` (ADR-0060)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from syrion_runtime.cli import EXIT_BROKEN, EXIT_OK, EXIT_UNAVAILABLE, main
from syrion_runtime.desktop import background, startup
from syrion_runtime.desktop.startup import Places, Shortcut
from syrion_runtime.storage import backup


class FakeRuntime:
    """Whether the runtime answers; ``launch`` starts it, a quit request closes it."""

    def __init__(self, data_dir: Path, *, running: bool = False, obeys: bool = True) -> None:
        self.data_dir = data_dir
        self.running = running
        self.obeys = obeys
        self.launched: list[Path] = []

    def answers(self, _host: str, _port: int) -> bool:
        if self.obeys and (self.data_dir / background.QUIT_FILE).exists():
            (self.data_dir / background.QUIT_FILE).unlink()
            self.running = False
        return self.running

    def launch(self, program: Path) -> None:
        self.launched.append(program)
        self.running = True


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    from syrion_runtime.settings import get_settings

    path = tmp_path / "data"
    monkeypatch.setenv("SYRION_DATA_DIR", str(path))
    monkeypatch.setattr(startup, "supported", lambda: True)
    monkeypatch.setattr(background.time, "sleep", lambda _s: None)
    get_settings.cache_clear()
    yield path
    get_settings.cache_clear()


@pytest.fixture
def places(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Places:
    places = Places(
        startup=tmp_path / "Programs" / "Startup",
        programs=tmp_path / "Programs",
        scripts=tmp_path / "Scripts",
    )
    places.programs.mkdir()
    places.scripts.mkdir()
    for name in ("syrion-background.exe", "syrion-tray.exe"):
        (places.scripts / name).write_bytes(b"MZ")
    monkeypatch.setattr(Places, "for_this_user", classmethod(lambda _cls: places))
    return places


def fake_runtime(monkeypatch: pytest.MonkeyPatch, runtime: FakeRuntime) -> FakeRuntime:
    monkeypatch.setattr(backup, "runtime_running", runtime.answers)
    monkeypatch.setattr(background, "launch", runtime.launch)
    return runtime


def test_start_and_quit(
    data_dir: Path,
    places: Places,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runtime = fake_runtime(monkeypatch, FakeRuntime(data_dir))
    assert main(["runtime", "status"]) == EXIT_OK
    assert "not running" in capsys.readouterr().out

    assert main(["runtime", "start"]) == EXIT_OK
    assert runtime.launched == [places.scripts / "syrion-background.exe"]
    assert "running: http://localhost:8765/" in capsys.readouterr().out
    assert main(["runtime", "start"]) == EXIT_OK
    assert "already running" in capsys.readouterr().out
    assert len(runtime.launched) == 1

    assert main(["runtime", "restart"]) == EXIT_OK
    assert len(runtime.launched) == 2
    capsys.readouterr()

    assert main(["runtime", "quit"]) == EXIT_OK
    assert "Syrion closed." in capsys.readouterr().out
    assert not runtime.running
    assert main(["runtime", "quit"]) == EXIT_OK
    assert "not running" in capsys.readouterr().out


def test_quit_says_when_the_runtime_does_not_close(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_runtime(monkeypatch, FakeRuntime(data_dir, running=True, obeys=False))
    assert main(["runtime", "quit"]) == EXIT_BROKEN
    assert "Task Manager" in capsys.readouterr().err


def test_start_needs_the_program_and_an_answer(
    data_dir: Path,
    places: Places,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runtime = fake_runtime(monkeypatch, FakeRuntime(data_dir))
    monkeypatch.setattr(background, "launch", runtime.launched.append)  # starts, never answers
    assert main(["runtime", "start"]) == EXIT_BROKEN
    assert "runtime.log" in capsys.readouterr().err

    (places.scripts / "syrion-background.exe").unlink()
    assert main(["runtime", "start"]) == EXIT_UNAVAILABLE
    assert "uv sync" in capsys.readouterr().err


def test_startup_on_show_and_off(
    data_dir: Path,
    places: Places,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_runtime(monkeypatch, FakeRuntime(data_dir))
    written: dict[Path, Shortcut] = {}

    def write(path: Path, shortcut: Shortcut) -> None:
        path.write_bytes(b"lnk")
        written[path] = shortcut

    monkeypatch.setattr(startup, "write_lnk", write)
    assert main(["startup"]) == EXIT_OK
    assert "does not start at sign-in" in capsys.readouterr().out

    assert main(["startup", "on"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "syrion runtime start" in out
    assert places.startup / "Syrion.lnk" in written
    assert written[places.startup / "Syrion tray.lnk"].target == places.scripts / "syrion-tray.exe"

    assert main(["startup", "show"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "starts when you sign in" in out
    assert str(places.startup / "Syrion.lnk") in out

    assert main(["startup", "off"]) == EXIT_OK
    assert "no longer starts" in capsys.readouterr().out
    assert startup.present(places) == []
    assert main(["startup", "off"]) == EXIT_OK
    assert "Nothing to remove" in capsys.readouterr().out


def test_startup_needs_uv_sync_first(
    data_dir: Path, places: Places, capsys: pytest.CaptureFixture[str]
) -> None:
    (places.scripts / "syrion-tray.exe").unlink()
    assert main(["startup", "on"]) == EXIT_UNAVAILABLE
    assert "syrion-tray.exe" in capsys.readouterr().err
    assert startup.present(places) == []


def test_windows_only(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(startup, "supported", lambda: False)
    for argv in (["startup", "on"], ["startup", "off"], ["startup"], ["runtime", "start"]):
        assert main(argv) == EXIT_UNAVAILABLE
        assert "Windows only" in capsys.readouterr().err
