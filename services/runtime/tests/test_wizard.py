"""``syrion setup`` (ADR-0060): each step looks first, asks before anything big, and can rerun."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from syrion_runtime import doctor, wizard
from syrion_runtime.desktop import startup
from syrion_runtime.desktop.startup import Places, Shortcut
from syrion_runtime.doctor import Check, Probes
from syrion_runtime.llm.registry import DEFAULT_MODEL
from syrion_runtime.settings import Settings
from syrion_runtime.storage import backup
from syrion_runtime.storage.database import create_db_engine, upgrade_to_head
from syrion_runtime.wizard import EXIT_BROKEN, EXIT_OK, Kit, Wizard
from tests.test_doctor import EVERYTHING, FakeOllama


class World:
    """A fake PC: answers to the questions, Ollama's models, and whether Syrion runs."""

    def __init__(self, tmp_path: Path, answers: list[str] | None = None) -> None:
        self.answers = list(answers or [])
        self.asked: list[str] = []
        self.models: set[str] | None = set()
        self.running = False
        self.ran: list[list[str]] = []
        self.restored: list[str] = []
        self.imported: list[str] = []
        self.restore_code = EXIT_OK
        self.voice = 0
        self.enrolled = 0
        self.passkey_count = 0
        self.launched: list[Path] = []
        self.shortcuts: dict[Path, Shortcut] = {}
        self.windows = True
        self.places = Places(
            startup=tmp_path / "Programs" / "Startup",
            programs=tmp_path / "Programs",
            scripts=tmp_path / "Scripts",
        )
        self.places.programs.mkdir()
        self.places.scripts.mkdir()
        for name in ("syrion-background.exe", "syrion-tray.exe"):
            (self.places.scripts / name).write_bytes(b"MZ")

    def ask(self, prompt: str) -> str:
        self.asked.append(prompt)
        if not self.answers:
            raise EOFError
        return self.answers.pop(0)

    def run(self, command: list[str], _cwd: Path | None) -> int:
        self.ran.append(command)
        if command[1:2] == ["pull"] and self.models is not None:
            name = command[2]
            self.models.add(name if ":" in name else f"{name}:latest")
        return 0

    def write(self, path: Path, shortcut: Shortcut) -> None:
        path.write_bytes(b"lnk")
        self.shortcuts[path] = shortcut

    def launch(self, program: Path) -> None:
        self.launched.append(program)
        self.running = True

    def counter(self, name: str) -> Callable[[], int]:
        def call() -> int:
            setattr(self, name, getattr(self, name) + 1)
            return EXIT_OK

        return call

    def kit(self) -> Kit:
        def restore(path: str) -> int:
            self.restored.append(path)
            return self.restore_code

        def import_config(path: str) -> int:
            self.imported.append(path)
            return EXIT_BROKEN  # some changes refused: setup still goes on

        return Kit(
            restore=restore,
            import_config=import_config,
            voice_setup=self.counter("voice"),
            passkeys=lambda: self.passkey_count,
            enroll=self.counter("enrolled"),
            ask=self.ask,
            which=lambda name: f"C:/bin/{name}.exe",
            run=self.run,
            probes=Probes(
                which=lambda name: f"C:/bin/{name}.exe",
                ollama=lambda _settings: FakeOllama(self.models),
                runtime_running=lambda _host, _port: self.running,
            ),
            places=lambda: self.places,
            write_shortcut=self.write,
            browsers=lambda: {"edge": "C:/edge/msedge.exe"},
            launch=self.launch,
            sleep=lambda _s: None,
            windows=lambda: self.windows,
        )


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    dashboard = tmp_path / "dashboard"
    dashboard.mkdir()
    (dashboard / "index.html").write_text("<!doctype html>", encoding="utf-8")
    monkeypatch.setattr(doctor, "check_git", lambda _probes: Check("Git", "ok", "2.50"))
    monkeypatch.setattr(backup, "limit_access", lambda _path: None)
    return Settings(data_dir=tmp_path / "data", dashboard_dir=dashboard, port=1031)


def test_a_fresh_pc_with_every_default(
    settings: Settings, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = World(tmp_path)
    assert Wizard(settings, world.kit(), yes=True).run() == EXIT_OK
    out = capsys.readouterr().out

    assert world.asked == [], "--yes asks nothing"
    assert settings.database_path.is_file()
    assert world.restored == []
    pulls = [c[2] for c in world.ran if c[1] == "pull"]
    assert pulls[0] == DEFAULT_MODEL, "the chat model first"
    assert settings.search_embed_model in pulls
    assert world.voice == 0, "voice is off by default"
    assert startup.starts_at_sign_in(world.places)
    assert world.shortcuts[world.places.programs / "Syrion.lnk"].target == Path(
        "C:/edge/msedge.exe"
    )
    assert world.launched == [world.places.scripts / "syrion-background.exe"]
    assert world.enrolled == 1, "a passkey code once Syrion runs"
    assert "Skipped. Later: `syrion backup set PATH`." in out
    assert "Syrion doctor" in out


def test_running_it_again_changes_nothing(
    settings: Settings, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = World(tmp_path)
    Wizard(settings, world.kit(), yes=True).run()
    world.ran.clear()
    world.launched.clear()
    world.passkey_count = 1
    assert Wizard(settings, world.kit(), yes=True).run() == EXIT_OK
    out = capsys.readouterr().out
    assert world.ran == []
    assert world.launched == []
    assert world.enrolled == 1
    assert "Every model Syrion uses is downloaded." in out
    assert "Already on." in out
    assert "Syrion is running." in out


def test_answers_restore_a_backup_choose_a_folder_and_skip_the_rest(
    settings: Settings, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "Backups"
    world = World(
        tmp_path,
        answers=[
            '"H:\\old\\syrion-backup.zip"',  # restore this: no settings file asked for
            "n",  # no models now
            "y",  # voice: yes
            "relative/folder",  # refused: not a full path
            str(folder),
            "n",  # not at sign-in
            "n",  # don't start now
        ],
    )
    world.models = {"other:latest"}
    assert Wizard(settings, world.kit()).run() == EXIT_BROKEN  # the chat model is missing
    out = capsys.readouterr().out
    assert world.restored == ["H:\\old\\syrion-backup.zip"]
    assert world.imported == []
    assert world.ran == []
    assert f"ollama pull {DEFAULT_MODEL}" in out
    assert world.voice == 1
    assert "Not set (" in out
    engine = create_db_engine(settings.database_url)
    try:
        assert backup.get_dir(engine) == folder
    finally:
        engine.dispose()
    assert startup.present(world.places) == []
    assert world.launched == []
    assert "Start Syrion, then run `syrion passkey enroll`." in out
    assert world.answers == []


def test_starting_fresh_offers_a_settings_file(
    settings: Settings, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = World(tmp_path, answers=["", "D:\\syrion-config.json"])
    Wizard(settings, world.kit()).run()
    out = capsys.readouterr().out
    assert world.imported == ["D:\\syrion-config.json"]
    assert "Not everything was imported; see above. Setup goes on." in out
    assert "Syrion doctor" in out
    assert any("Settings file to import" in q for q in world.asked)

    world.asked.clear()
    Wizard(settings, world.kit()).run()
    assert not any("Settings file" in q for q in world.asked), "only on a PC with no data"


def test_a_failed_restore_stops_setup(
    settings: Settings, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = World(tmp_path, answers=["C:\\nowhere.zip"])
    world.restore_code = EXIT_BROKEN
    assert Wizard(settings, world.kit()).run() == EXIT_BROKEN
    assert "Setup stopped" in capsys.readouterr().out
    assert not settings.database_path.exists()


def test_an_existing_database_is_never_offered_a_restore(
    settings: Settings, tmp_path: Path
) -> None:
    settings.data_dir.mkdir()
    upgrade_to_head(settings.database_url)
    world = World(tmp_path)
    world.models = set(EVERYTHING)
    Wizard(settings, world.kit(), yes=True).run()
    assert world.restored == []


def test_the_wrong_python_stops_setup_before_anything_changes(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(doctor, "check_python", lambda: Check("Python", "fail", "3.12", "fix"))
    world = World(tmp_path)
    assert Wizard(settings, world.kit(), yes=True).run() == EXIT_BROKEN
    assert not settings.data_dir.exists()


def test_no_ollama_and_no_dashboard(
    settings: Settings, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = settings.model_copy(update={"dashboard_dir": tmp_path / "missing"})
    world = World(tmp_path)
    world.models = None  # Ollama is not running
    kit = world.kit()
    kit.which = lambda _name: None  # no npm either
    Wizard(settings, kit, yes=True).run()
    out = capsys.readouterr().out
    assert "https://ollama.com/download" in out
    assert "winget install OpenJS.NodeJS.LTS" in out
    assert world.ran == []


def test_the_dashboard_is_built_from_the_repository(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    monkeypatch.setattr(wizard, "repository_root", lambda: repo)
    settings = settings.model_copy(update={"dashboard_dir": tmp_path / "missing"})
    world = World(tmp_path)
    world.models = set(EVERYTHING)
    Wizard(settings, world.kit(), yes=True).run()
    assert world.ran[:2] == [["C:/bin/npm.exe", "ci"], ["C:/bin/npm.exe", "run", "dashboard:build"]]


def test_not_windows(
    settings: Settings, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = World(tmp_path)
    world.windows = False
    world.models = set(EVERYTHING)
    Wizard(settings, world.kit(), yes=True).run()
    assert "Windows only" in capsys.readouterr().out
    assert startup.present(world.places) == []
    assert world.launched == []
