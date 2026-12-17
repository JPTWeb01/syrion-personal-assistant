"""Opening listed apps by name (ADR-0056): the list, the message form, the launch and the CLI."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine

from syrion_runtime.audit.chain import iter_events
from syrion_runtime.cli import EXIT_BROKEN, EXIT_OK, main
from syrion_runtime.storage.database import create_db_engine, upgrade_to_head
from syrion_runtime.tools import apps as app_tools
from syrion_runtime.tools.apps import AppRefused, AppsStore, OpenRequest, parse_open, reply


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    url = f"sqlite:///{(tmp_path / 'syrion.db').as_posix()}"
    upgrade_to_head(url)
    engine = create_db_engine(url)
    yield engine
    engine.dispose()


@pytest.fixture
def program(tmp_path: Path) -> Path:
    path = tmp_path / "Programs" / "Code.exe"
    path.parent.mkdir()
    path.write_bytes(b"MZ")
    return path


class Launcher:
    def __init__(self) -> None:
        self.opened: list[str] = []

    def __call__(self, path: str) -> None:
        self.opened.append(path)


@pytest.fixture
def launcher() -> Launcher:
    return Launcher()


@pytest.fixture
def store(engine: Engine, launcher: Launcher) -> AppsStore:
    return AppsStore(engine, launch=launcher)


def _events(engine: Engine) -> list[tuple[str, dict[str, object]]]:
    with engine.connect() as connection:
        return [(e.type, e.data) for e in iter_events(connection) if e.type.startswith("apps.")]


@pytest.mark.parametrize(
    ("text", "verb", "name"),
    [
        ("open VS Code", "open", "VS Code"),
        ("Open VS Code.", "open", "VS Code"),
        ("Syrion, open Spotify", "open", "Spotify"),
        ("syrion open spotify please", "open", "spotify"),
        ("Hey Syrion, launch Chrome!", "launch", "Chrome"),
        ("can you open up my Chrome app?", "open", "Chrome"),
        ("please start the Notepad application", "start", "Notepad"),
        ("open Visual Studio Code for me", "open", "Visual Studio Code"),
    ],
)
def test_open_messages(text: str, verb: str, name: str) -> None:
    assert parse_open(text) == OpenRequest(verb, name)


@pytest.mark.parametrize(
    "text",
    [
        "what does open source mean",
        "open the file I sent you and summarise the parts about the budget",  # too many words
        "how do I open VS Code?",
        "open VS Code\nand then do something else",
        "open",
        "open !!!",
        "Opening hours for the gym",
    ],
)
def test_other_messages_are_not_open_requests(text: str) -> None:
    assert parse_open(text) is None


def test_add_list_find_and_remove(store: AppsStore, program: Path, engine: Engine) -> None:
    app = store.add("  VS   Code ", str(program))
    assert app.name == "VS Code"
    assert app.path == str(program.resolve())
    assert store.apps() == [app]
    # Names match however they are written or spoken.
    assert store.find("vscode") == app
    assert store.find("V.S. Code") == app
    # Adding the same name again replaces it.
    other = program.with_name("Code2.exe")
    other.write_bytes(b"MZ")
    assert store.add("vs code", str(other)).path == str(other.resolve())
    assert len(store.apps()) == 1
    assert store.remove("VSCODE") is not None
    assert store.apps() == []
    assert store.remove("VS Code") is None
    assert [t for t, _ in _events(engine)] == ["apps.added", "apps.added", "apps.removed"]


@pytest.mark.parametrize(
    ("name", "path", "code"),
    [
        ("VS Code", "Code.exe", "not_absolute"),
        ("VS Code", "{tmp}/Programs/Code.bat", "not_a_program"),
        ("VS Code", "{tmp}/Programs/script.ps1", "not_a_program"),
        ("VS Code", "{tmp}/Programs/Missing.exe", "not_found"),
        ("", "{tmp}/Programs/Code.exe", "bad_name"),
        ("rm -rf; open", "{tmp}/Programs/Code.exe", "bad_name"),
        ("A" * 41, "{tmp}/Programs/Code.exe", "bad_name"),
    ],
)
def test_add_refuses(
    store: AppsStore, program: Path, tmp_path: Path, name: str, path: str, code: str
) -> None:
    with pytest.raises(AppRefused) as refused:
        store.add(name, path.format(tmp=tmp_path.as_posix()))
    assert refused.value.code == code
    assert store.apps() == []


def test_a_shortcut_is_a_program(store: AppsStore, tmp_path: Path) -> None:
    shortcut = tmp_path / "Chrome.lnk"
    shortcut.write_bytes(b"L")
    assert store.add("Chrome", str(shortcut)).name == "Chrome"


def test_open_launches_the_listed_path_and_audits(
    store: AppsStore, program: Path, launcher: Launcher, engine: Engine
) -> None:
    store.add("VS Code", str(program))
    assert reply(store, OpenRequest("open", "vs code"), remote=False, stopped=False) == (
        "Opening VS Code."
    )
    assert launcher.opened == [str(program.resolve())]
    assert _events(engine)[-1] == ("apps.opened", {"app": "VS Code"})


@pytest.mark.parametrize(
    ("remote", "stopped", "code", "said"),
    [
        (True, False, "remote", "only from the dashboard on your PC"),
        (False, True, "stopped", "emergency stop is on"),
    ],
)
def test_open_refused_from_a_phone_or_while_stopped(
    store: AppsStore,
    program: Path,
    launcher: Launcher,
    engine: Engine,
    remote: bool,
    stopped: bool,
    code: str,
    said: str,
) -> None:
    store.add("VS Code", str(program))
    text = reply(store, OpenRequest("open", "VS Code"), remote=remote, stopped=stopped)
    assert text is not None
    assert said in text
    assert launcher.opened == []
    assert _events(engine)[-1] == ("apps.refused", {"app": "VS Code", "code": code})


def test_an_app_not_listed_is_never_opened(
    store: AppsStore, launcher: Launcher, engine: Engine
) -> None:
    text = reply(store, OpenRequest("open", "Spotify"), remote=False, stopped=False)
    assert text is not None
    assert "isn't on your apps list" in text
    assert 'syrion apps add "Spotify" PATH' in text
    assert launcher.opened == []
    assert _events(engine)[-1] == ("apps.refused", {"code": "not_listed"})
    # "start" and "run" that name no listed app go to the model ("run the tests").
    assert reply(store, OpenRequest("run", "the tests"), remote=False, stopped=False) is None


def test_a_program_that_moved_is_not_opened(
    store: AppsStore, program: Path, launcher: Launcher
) -> None:
    store.add("VS Code", str(program))
    program.unlink()
    text = reply(store, OpenRequest("open", "VS Code"), remote=False, stopped=False)
    assert text is not None
    assert "couldn't find VS Code" in text
    assert launcher.opened == []


def test_a_launch_that_fails_is_reported(engine: Engine, program: Path) -> None:
    def broken(_path: str) -> None:
        raise OSError("no")

    store = AppsStore(engine, launch=broken)
    store.add("VS Code", str(program))
    assert reply(store, OpenRequest("open", "VS Code"), remote=False, stopped=False) == (
        "I couldn't open VS Code (failed)."
    )


def test_find_shortcuts(tmp_path: Path) -> None:
    menu = tmp_path / "Programs"
    (menu / "Visual Studio Code").mkdir(parents=True)
    (menu / "Visual Studio Code" / "Visual Studio Code.lnk").write_bytes(b"L")
    (menu / "Google Chrome.lnk").write_bytes(b"L")
    found = app_tools.find_shortcuts("studio code", [menu])
    assert [p.name for p in found] == ["Visual Studio Code.lnk"]
    assert app_tools.find_shortcuts("", [menu]) == []


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    from syrion_runtime.settings import get_settings

    path = tmp_path / "data"
    monkeypatch.setenv("SYRION_DATA_DIR", str(path))
    get_settings.cache_clear()
    yield path
    get_settings.cache_clear()


@pytest.mark.usefixtures("data_dir")
def test_the_command(program: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["apps", "list"]) == EXIT_OK
    assert "No apps yet" in capsys.readouterr().out
    assert main(["apps", "add", "VS Code", str(program)]) == EXIT_OK
    assert '"open VS Code"' in capsys.readouterr().out
    assert main(["apps", "list"]) == EXIT_OK
    assert str(program.resolve()) in capsys.readouterr().out
    assert main(["apps", "add", "VS Code", "notepad.exe"]) == EXIT_BROKEN
    assert "not_absolute" in capsys.readouterr().err
    assert main(["apps", "remove", "vscode"]) == EXIT_OK
    assert "Removed VS Code" in capsys.readouterr().out
    assert main(["apps", "remove", "vscode"]) == EXIT_BROKEN
