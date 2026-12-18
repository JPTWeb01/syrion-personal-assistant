"""Opening listed apps and websites by name (ADR-0056, ADR-0057): the list, the message form,
the launch, the shortcut fingerprint, the browser and the CLI."""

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
        self.programs: list[str | None] = []

    def __call__(self, program: str | None, target: str) -> None:
        self.programs.append(program)
        self.opened.append(target)


CHROME = "C:/Program Files/Google/Chrome/Application/chrome.exe"


@pytest.fixture
def launcher() -> Launcher:
    return Launcher()


@pytest.fixture
def store(engine: Engine, launcher: Launcher) -> AppsStore:
    return AppsStore(engine, launch=launcher, browsers=lambda: {"chrome": CHROME})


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
    parsed = parse_open(text)
    assert parsed is not None
    assert (parsed.verb, parsed.name) == (verb, name)


def test_my_and_the_may_be_part_of_the_name(
    store: AppsStore, tmp_path: Path, launcher: Launcher
) -> None:
    parsed = parse_open("open my git projects")
    assert parsed == OpenRequest("open", "git projects", "my git projects")
    store.add("My git projects", str(tmp_path), kind="file")
    assert reply(store, parsed, remote=False, stopped=False) == "Opening My git projects."
    # Without an entry that has "my" in its name, "my" is just a word before it.
    store.add("Notes", str(tmp_path), kind="folder")
    notes = parse_open("open my notes")
    assert notes is not None
    assert reply(store, notes, remote=False, stopped=False) == "Opening Notes."
    assert launcher.opened == [str(tmp_path.resolve())] * 2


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
    assert "Macro settings" in text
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
    def broken(_program: str | None, _path: str) -> None:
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
    (menu / "Uninstall Code.lnk").write_bytes(b"L")
    assert [s.name for s in app_tools.start_menu([menu])] == ["Google Chrome", "Visual Studio Code"]


def test_a_shortcut_that_changed_is_not_opened(
    store: AppsStore, tmp_path: Path, launcher: Launcher, engine: Engine
) -> None:
    shortcut = tmp_path / "Code.lnk"
    shortcut.write_bytes(b"L-original")
    store.add("VS Code", str(shortcut))
    assert reply(store, OpenRequest("open", "VS Code"), remote=False, stopped=False) == (
        "Opening VS Code."
    )
    shortcut.write_bytes(b"L-now-runs-something-else")
    text = reply(store, OpenRequest("open", "VS Code"), remote=False, stopped=False)
    assert text is not None
    assert "shortcut changed" in text
    assert launcher.opened == [str(shortcut.resolve())]
    assert _events(engine)[-1] == ("apps.refused", {"app": "VS Code", "code": "changed"})
    # Adding it again accepts the new shortcut.
    store.add("VS Code", str(shortcut))
    assert reply(store, OpenRequest("open", "VS Code"), remote=False, stopped=False) == (
        "Opening VS Code."
    )


@pytest.mark.parametrize(
    ("text", "stored"),
    [
        ("youtube.com", "https://youtube.com"),
        (
            "HTTPS://WWW.YouTube.com/feed/subscriptions",
            "https://www.youtube.com/feed/subscriptions",
        ),
        ("http://localhost:3000", "http://localhost:3000"),
    ],
)
def test_websites_are_stored_as_addresses(store: AppsStore, text: str, stored: str) -> None:
    assert store.add("Site", text, kind="site").target == stored


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("javascript:alert(1)", "bad_url"),  # read as host "javascript", port "alert(1)"
        ("javascript://alert(1)", "not_web"),
        ("file:///C:/Windows/System32/cmd.exe", "not_web"),
        ("ms-settings://display", "not_web"),
        ("https://user:pass@example.com", "bad_url"),
        ("https://exa mple.com", "bad_url"),
        ("https://", "bad_url"),
        ("https://example.com:http", "bad_url"),
    ],
)
def test_websites_refused(store: AppsStore, text: str, code: str) -> None:
    with pytest.raises(AppRefused) as refused:
        store.add("Site", text, kind="site")
    assert refused.value.code == code


def test_a_website_opens_in_the_chosen_browser(
    store: AppsStore, launcher: Launcher, engine: Engine
) -> None:
    store.add("YouTube", "youtube.com", kind="site")
    assert store.browser() == "default"
    assert reply(store, OpenRequest("open", "youtube"), remote=False, stopped=False) == (
        "Opening YouTube."
    )
    assert store.set_browser("chrome") == "chrome"
    reply(store, OpenRequest("open", "YouTube"), remote=False, stopped=False)
    assert launcher.programs == [None, CHROME]
    assert launcher.opened == ["https://youtube.com", "https://youtube.com"]
    with pytest.raises(AppRefused) as refused:
        store.set_browser("firefox")
    assert refused.value.code == "no_browser"
    assert ("apps.browser_set", {"browser": "chrome"}) in _events(engine)


def test_a_chosen_browser_that_was_removed_is_reported(engine: Engine, launcher: Launcher) -> None:
    installed = {"chrome": CHROME}
    store = AppsStore(engine, launch=launcher, browsers=lambda: dict(installed))
    store.add("YouTube", "youtube.com", kind="site")
    store.set_browser("chrome")
    installed.clear()
    text = reply(store, OpenRequest("open", "YouTube"), remote=False, stopped=False)
    assert text is not None
    assert "browser chosen for websites isn't installed" in text
    assert launcher.opened == []


def test_a_document_and_a_folder_open_by_name(
    store: AppsStore, tmp_path: Path, launcher: Launcher
) -> None:
    budget = tmp_path / "Budget 2027.xlsx"
    budget.write_bytes(b"PK")
    added = store.add("Budget", f'"{budget}"', kind="file")
    assert (added.kind, added.target, added.sha256) == ("file", str(budget.resolve()), None)
    folder = store.add("Downloads", str(tmp_path), kind="file")
    assert folder.kind == "folder"
    assert store.is_present(added)
    assert store.is_present(folder)
    assert reply(store, OpenRequest("open", "budget"), remote=False, stopped=False) == (
        "Opening Budget."
    )
    assert reply(store, OpenRequest("open", "downloads"), remote=False, stopped=False) == (
        "Opening Downloads."
    )
    assert launcher.opened == [str(budget.resolve()), str(tmp_path.resolve())]
    assert launcher.programs == [None, None]
    # A document saved again still opens: documents aren't pinned.
    budget.write_bytes(b"PK-changed")
    reply(store, OpenRequest("open", "budget"), remote=False, stopped=False)
    assert len(launcher.opened) == 3


@pytest.mark.parametrize(
    "name",
    ["run.bat", "run.cmd", "script.ps1", "a.vbs", "a.js", "a.hta", "setup.msi", "a.scr",
     "a.reg", "a.url", "a.html", "a.svg", "macro.xlsm", "macro.docm", "noext", "a.exe"],
)  # fmt: skip
def test_only_documents_are_accepted(store: AppsStore, tmp_path: Path, name: str) -> None:
    path = tmp_path / name
    path.write_bytes(b"x")
    with pytest.raises(AppRefused) as refused:
        store.add("Thing", str(path), kind="file")
    assert refused.value.code == "not_a_document"


@pytest.mark.parametrize(
    ("path", "code"),
    [
        ("\\\\server\\share\\report.pdf", "network_path"),
        ("//server/share/report.pdf", "network_path"),
        ("report.pdf", "not_absolute"),
    ],
)
def test_files_off_this_pc_are_refused(store: AppsStore, path: str, code: str) -> None:
    with pytest.raises(AppRefused) as refused:
        store.add("Report", path, kind="file")
    assert refused.value.code == code


def test_a_missing_document_or_hidden_stream_is_refused(store: AppsStore, tmp_path: Path) -> None:
    with pytest.raises(AppRefused) as missing:
        store.add("Gone", str(tmp_path / "gone.pdf"), kind="file")
    assert missing.value.code == "not_found"
    report = tmp_path / "report.pdf"
    report.write_bytes(b"%PDF")
    with pytest.raises(AppRefused) as stream:
        store.add("Stream", f"{report}:hidden.pdf", kind="file")
    assert stream.value.code == "not_found"
    with pytest.raises(AppRefused) as not_folder:
        store.add("Folder", str(report), kind="folder")
    assert not_folder.value.code == "not_found"


def test_a_document_swapped_for_a_folder_is_not_opened(
    store: AppsStore, tmp_path: Path, launcher: Launcher
) -> None:
    notes = tmp_path / "notes.txt"
    notes.write_text("hi")
    store.add("Notes", str(notes), kind="file")
    notes.unlink()
    notes.mkdir()
    text = reply(store, OpenRequest("open", "notes"), remote=False, stopped=False)
    assert text is not None
    assert "couldn't find Notes" in text
    assert launcher.opened == []


class Verifier:
    def __init__(self, ok: bool = True) -> None:
        self.ok = ok
        self.bundles: list[str] = []

    def verify_approval(self, connection: object, bundle: str, credential: object) -> str:
        from syrion_runtime.gateway.errors import ApprovalError

        self.bundles.append(bundle)
        if not self.ok:
            raise ApprovalError("verification_failed", "no")
        return "passkey:1"


def test_adding_with_a_passkey(store: AppsStore, program: Path, engine: Engine) -> None:
    app, challenge = store.add_options(" VS  Code ", "app", str(program))
    assert app.name == "VS Code"
    verifier = Verifier()
    added = store.add_confirmed("VS Code", "app", str(program), {}, verifier)
    assert added == app
    assert verifier.bundles == [challenge]
    assert store.apps() == [app]
    with engine.connect() as connection:
        added_event = [e for e in iter_events(connection) if e.type == "apps.added"][-1]
    assert added_event.actor == "passkey:1"
    # A prompt works once.
    with pytest.raises(AppRefused) as again:
        store.add_confirmed("VS Code", "app", str(program), {}, verifier)
    assert again.value.code == "no_challenge"


def test_a_passkey_add_refused(engine: Engine, program: Path) -> None:
    stopped = [False]
    store = AppsStore(engine, stopped=lambda: stopped[0])
    store.add_options("VS Code", "app", str(program))
    with pytest.raises(AppRefused) as failed:
        store.add_confirmed("VS Code", "app", str(program), {}, Verifier(ok=False))
    assert failed.value.code == "verification_failed"
    assert store.apps() == []
    stopped[0] = True
    with pytest.raises(AppRefused) as refused:
        store.add_options("VS Code", "app", str(program))
    assert refused.value.code == "stopped"


def test_a_prompt_runs_out(engine: Engine, program: Path) -> None:
    now = [1000.0]
    store = AppsStore(engine, monotonic=lambda: now[0])
    store.add_options("VS Code", "app", str(program))
    now[0] += app_tools.ADD_LASTS + 1
    with pytest.raises(AppRefused) as expired:
        store.add_confirmed("VS Code", "app", str(program), {}, Verifier())
    assert expired.value.code == "no_challenge"


def test_an_entry_from_before_websites_still_opens(
    store: AppsStore, engine: Engine, program: Path, launcher: Launcher
) -> None:
    import json

    from sqlalchemy import insert

    from syrion_runtime.storage.models import RuntimeMeta

    with engine.begin() as connection:
        connection.execute(
            insert(RuntimeMeta).values(
                key="apps", value=json.dumps([{"name": "VS Code", "path": str(program)}])
            )
        )
    assert reply(store, OpenRequest("open", "VS Code"), remote=False, stopped=False) == (
        "Opening VS Code."
    )
    assert launcher.opened == [str(program)]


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
    assert main(["apps", "add-site", "YouTube", "youtube.com"]) == EXIT_OK
    assert "https://youtube.com" in capsys.readouterr().out
    assert main(["apps", "add-site", "Bad", "javascript:alert(1)"]) == EXIT_BROKEN
    assert main(["apps", "add-file", "Downloads", str(program.parent)]) == EXIT_OK
    assert "(folder)" in capsys.readouterr().out
    assert main(["apps", "add-file", "Bad", str(program.parent / "x.bat")]) == EXIT_BROKEN
    assert main(["apps", "browser"]) == EXIT_OK
    assert "Websites open in: default" in capsys.readouterr().out
