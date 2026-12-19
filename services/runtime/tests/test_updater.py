"""``syrion update`` (ADR-0062): a backup first, a fast-forward only, and a way back."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from syrion_runtime import updater
from syrion_runtime.storage.backup import BackupError
from syrion_runtime.updater import EXIT_BROKEN, EXIT_OK, PENDING_FILE, Kit

GIT = shutil.which("git")
pytestmark = pytest.mark.skipif(GIT is None, reason="needs Git")


def git(cwd: Path, *args: str) -> str:
    assert GIT is not None
    done = subprocess.run(  # noqa: S603 - test helper
        [GIT, *args], cwd=cwd, check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


def commit(repo: Path, files: dict[str, str], message: str) -> None:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)


@pytest.fixture(autouse=True)
def identity(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{name}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{name}_EMAIL", "test@example.invalid")


class World:
    """GitHub (a bare repository), this PC's copy, and a second copy to push new changes from."""

    def __init__(self, tmp_path: Path, answers: list[str] | None = None) -> None:
        self.origin = tmp_path / "origin.git"
        git(tmp_path, "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.other = tmp_path / "other"
        git(tmp_path, "clone", "-q", str(self.origin), str(self.other))
        commit(self.other, {"services/runtime/uv.lock": "1\n", "README.md": "hi\n"}, "start")
        git(self.other, "push", "-q", "origin", "HEAD:main")
        self.root = tmp_path / "pc"
        git(tmp_path, "clone", "-q", str(self.origin), str(self.root))
        self.data = tmp_path / "data"
        self.scripts = tmp_path / "Scripts"
        self.scripts.mkdir()
        self.answers = list(answers or [])
        self.running = False
        self.built = True
        self.backups: list[str] = []
        self.backup_error: BackupError | None = None
        self.events: list[str] = []
        self.ran: list[list[str]] = []
        self.failing: set[str] = set()

    def publish(self, files: dict[str, str], message: str = "new") -> None:
        commit(self.other, files, message)
        git(self.other, "push", "-q", "origin", "HEAD:main")

    def head(self) -> str:
        return git(self.root, "rev-parse", "HEAD")

    def kit(self) -> Kit:
        def backup() -> Path:
            if self.backup_error is not None:
                raise self.backup_error
            name = f"syrion-{len(self.backups)}.db"
            self.backups.append(name)
            return self.data / "backups" / name

        def ask(prompt: str) -> str:
            if not self.answers:
                raise EOFError
            return self.answers.pop(0)

        def quit_() -> int:
            self.events.append("quit")
            self.running = False
            return EXIT_OK

        def start() -> int:
            self.events.append("start")
            self.running = True
            return EXIT_OK

        def run(command: list[str], cwd: Path) -> int:
            self.ran.append([Path(command[0]).stem, *command[1:]])
            return 1 if command[1] in self.failing else 0

        return Kit(
            data_dir=self.data,
            backup=backup,
            running=lambda: self.running,
            quit=quit_,
            start=start,
            dashboard_built=lambda: self.built,
            root=lambda: self.root,
            ask=ask,
            which=lambda name: GIT if name == "git" else name,
            run=run,
            scripts=lambda: self.scripts,
            program=lambda: self.scripts / "syrion.exe",
        )


def test_up_to_date_changes_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    world = World(tmp_path)
    assert updater.update(world.kit()) == EXIT_OK
    assert "Syrion is up to date" in capsys.readouterr().out
    assert world.backups == []
    assert world.ran == []


def test_update_backs_up_closes_pulls_installs_and_checks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = World(tmp_path, answers=["y"])
    world.running = True
    world.publish({"services/runtime/uv.lock": "2\n"}, "feat: new packages")
    world.publish({"apps/dashboard/src/a.ts": "x\n", "package-lock.json": "{}\n"}, "feat: page")
    assert updater.update(world.kit()) == EXIT_OK
    out = capsys.readouterr().out
    assert "2 new change(s) on origin/main" in out
    assert "feat: new packages" in out
    assert world.head() == git(world.other, "rev-parse", "HEAD")
    assert world.backups == ["syrion-0.db"]
    assert world.events == ["quit", "start"]
    assert world.ran == [
        ["uv", "sync"],
        ["npm", "ci"],
        ["npm", "run", "dashboard:build"],
        ["syrion", "doctor"],
    ]
    assert not (world.data / PENDING_FILE).exists()


def test_only_what_changed_runs(tmp_path: Path) -> None:
    world = World(tmp_path, answers=["y"])
    world.built = False
    world.publish({"services/runtime/src/x.py": "1\n", "apps/dashboard/b.ts": "1\n"})
    assert updater.update(world.kit()) == EXIT_OK
    assert world.ran == [["syrion", "doctor"]], "no uv sync; the dashboard isn't built here"
    assert world.events == [], "Syrion wasn't running, so it isn't started"


@pytest.mark.parametrize("answers", [[], ["n"]])
def test_check_or_no_changes_nothing(tmp_path: Path, answers: list[str]) -> None:
    world = World(tmp_path, answers=answers)
    before = world.head()
    world.publish({"README.md": "new\n"})
    assert updater.update(world.kit(), check=not answers) == EXIT_OK
    assert world.head() == before
    assert world.backups == []
    assert world.ran == []


def test_changed_files_or_own_commits_refuse(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = World(tmp_path, answers=["y", "y"])
    world.publish({"README.md": "new\n"})
    (world.root / "README.md").write_text("mine\n", encoding="utf-8")
    assert updater.update(world.kit()) == EXIT_BROKEN
    assert "git stash" in capsys.readouterr().err
    git(world.root, "commit", "-q", "-am", "mine")
    assert updater.update(world.kit()) == EXIT_BROKEN
    assert "1 commit(s) of its own" in capsys.readouterr().err
    assert world.backups == []
    assert (world.root / "README.md").read_text(encoding="utf-8") == "mine\n"


def test_no_backup_means_no_update(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    world = World(tmp_path, answers=["y"])
    before = world.head()
    world.running = True
    world.backup_error = BackupError("no_folder", "no backup folder yet")
    world.publish({"README.md": "new\n"})
    assert updater.update(world.kit()) == EXIT_BROKEN
    assert "No backup made, so nothing was updated" in capsys.readouterr().err
    assert world.head() == before
    assert world.events == []


def test_a_failed_step_shows_the_way_back_and_the_next_run_finishes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = World(tmp_path, answers=["y", "y"])
    start = world.head()
    world.running = True
    world.publish({"services/runtime/uv.lock": "2\n"})
    world.failing = {"sync"}
    assert updater.update(world.kit()) == EXIT_BROKEN
    err = capsys.readouterr().err
    assert f"git reset --keep {start[:12]}" in err
    assert "syrion backup restore syrion-0.db" in err
    assert world.events == ["quit"], "not started on half-updated code"
    assert (world.data / PENDING_FILE).is_file()

    world.failing = set()
    world.ran = []
    assert updater.update(world.kit()) == EXIT_OK
    out = capsys.readouterr().out
    assert "stopped part way" in out
    assert world.ran == [["uv", "sync"], ["syrion", "doctor"]]
    assert world.backups == ["syrion-0.db"], "the first backup is the one to go back to"
    assert not (world.data / PENDING_FILE).exists()


def test_programs_in_use_are_set_aside_for_uv(tmp_path: Path) -> None:
    world = World(tmp_path, answers=["y"])
    for name in ("syrion.exe", "syrion-tray.exe"):
        (world.scripts / name).write_text("old", encoding="utf-8")
    (world.scripts / "syrion-background.exe.old").write_text("left over", encoding="utf-8")
    world.publish({"services/runtime/uv.lock": "2\n"})
    kit = world.kit()

    def uv_writes_one(command: list[str], cwd: Path) -> int:
        if command[1] == "sync":
            assert not (world.scripts / "syrion.exe").exists()
            (world.scripts / "syrion.exe").write_text("new", encoding="utf-8")
        return 0

    kit.run = uv_writes_one
    assert updater.update(kit) == EXIT_OK
    assert sorted(p.name for p in world.scripts.iterdir()) == ["syrion-tray.exe", "syrion.exe"]
    assert (world.scripts / "syrion.exe").read_text(encoding="utf-8") == "new"
    assert (world.scripts / "syrion-tray.exe").read_text(encoding="utf-8") == "old"


def test_not_a_git_copy(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    world = World(tmp_path)
    kit = world.kit()
    kit.root = lambda: None
    assert updater.update(kit) == EXIT_BROKEN
    assert "upgrade guide" in capsys.readouterr().err
