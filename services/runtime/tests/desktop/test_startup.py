"""Start at sign-in and the Start menu entry (ADR-0060)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from syrion_runtime.desktop import startup
from syrion_runtime.desktop.startup import Places, Shortcut

CHROME = "C:/Program Files/Google/Chrome/Application/chrome.exe"
EDGE = "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"


@pytest.fixture
def places(tmp_path: Path) -> Places:
    programs = tmp_path / "Programs"
    scripts = tmp_path / "Scripts"
    programs.mkdir()
    scripts.mkdir()
    return Places(startup=programs / "Startup", programs=programs, scripts=scripts)


class Recorder:
    def __init__(self) -> None:
        self.written: dict[Path, Shortcut] = {}

    def __call__(self, path: Path, shortcut: Shortcut) -> None:
        path.write_text("lnk", encoding="utf-8")
        self.written[path] = shortcut


def test_the_shortcuts_start_the_runtime_and_tray_and_open_chat(places: Places) -> None:
    plan = startup.plan(places, port=8765, browsers={"chrome": CHROME}, preferred="default")
    runtime = plan[places.startup / "Syrion.lnk"]
    tray = plan[places.startup / "Syrion tray.lnk"]
    chat = plan[places.programs / "Syrion.lnk"]
    assert runtime.target == places.scripts / "syrion-background.exe"
    assert runtime.arguments == ""
    assert tray.target == places.scripts / "syrion-tray.exe"
    assert chat.target == Path(CHROME)
    assert chat.arguments == "--app=http://localhost:8765/chat/"


def test_the_owner_s_browser_is_used_when_it_has_an_app_window(places: Places) -> None:
    both = {"chrome": CHROME, "edge": EDGE, "firefox": "C:/firefox.exe"}
    chat = places.programs / "Syrion.lnk"
    assert startup.plan(places, port=1, browsers=both, preferred="edge")[chat].target == Path(EDGE)
    # Firefox has no app window: Chrome, then Edge.
    plan = startup.plan(places, port=1, browsers=both, preferred="firefox")
    assert plan[chat].target == Path(CHROME)
    assert chat not in startup.plan(places, port=1, browsers={}, preferred="default")


def test_on_off_and_what_is_there(places: Places) -> None:
    write = Recorder()
    assert not startup.starts_at_sign_in(places)
    written = startup.turn_on(
        places, port=8765, browsers={"edge": EDGE}, preferred="default", write=write
    )
    assert set(written) == set(write.written)
    assert len(written) == 3
    assert startup.starts_at_sign_in(places)
    assert set(startup.present(places)) == set(written)

    other = places.startup / "Someone else.lnk"
    other.write_text("keep", encoding="utf-8")
    assert set(startup.turn_off(places)) == set(written)
    assert startup.present(places) == []
    assert other.is_file(), "only Syrion's own shortcuts are removed"
    assert startup.turn_off(places) == []


def test_with_no_chrome_or_edge_start_opens_the_dashboard_in_the_default_browser(
    places: Places,
) -> None:
    write = Recorder()
    startup.turn_on(places, port=8765, browsers={"edge": EDGE}, preferred="edge", write=write)
    assert (places.programs / "Syrion.lnk").is_file()

    written = startup.turn_on(places, port=9000, browsers={}, preferred="edge", write=write)
    url = places.programs / "Syrion.url"
    assert url in written
    assert not (places.programs / "Syrion.lnk").is_file(), "the old Chat shortcut is replaced"
    assert url.read_bytes() == b"[InternetShortcut]\r\nURL=http://localhost:9000/\r\n"

    startup.turn_on(places, port=9000, browsers={"edge": EDGE}, preferred="edge", write=write)
    assert not url.is_file()


def test_the_programs_must_be_installed(places: Places) -> None:
    assert [p.name for p in startup.missing_programs(places)] == [
        "syrion-background.exe",
        "syrion-tray.exe",
    ]
    for name in ("syrion-background.exe", "syrion-tray.exe"):
        (places.scripts / name).write_bytes(b"MZ")
    assert startup.missing_programs(places) == []


def test_places_need_appdata(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path))
    places = Places.for_this_user()
    assert places.startup == tmp_path / "Microsoft/Windows/Start Menu/Programs/Startup"
    assert places.scripts == Path(sys.executable).resolve().parent
    monkeypatch.delenv("APPDATA")
    with pytest.raises(startup.StartupError):
        Places.for_this_user()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows shortcuts")
def test_a_real_shortcut_keeps_odd_text_as_text(tmp_path: Path) -> None:
    path = tmp_path / "it's here" / "Syrion.lnk"
    path.parent.mkdir()
    shortcut = Shortcut(
        target=Path(sys.executable),
        arguments="--app=http://localhost:8765/chat/ '$(Remove-Item x)'",
        description="it's $env:USERNAME; `n",
        working_dir=tmp_path,
    )
    startup.write_lnk(path, shortcut)
    assert path.is_file()
    read = (
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:LNK); "
        "$s.Arguments; $s.Description; $s.TargetPath"
    )
    command = ["powershell", "-NoProfile", "-NonInteractive", "-Command", read]
    out = subprocess.run(  # noqa: S603 - Windows' PowerShell and a fixed script
        command,
        env={**os.environ, "LNK": str(path)},
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    assert out[0] == shortcut.arguments
    assert out[1] == shortcut.description
    assert Path(out[2]).resolve() == Path(sys.executable).resolve()
