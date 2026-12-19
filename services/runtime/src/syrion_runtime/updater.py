"""``syrion update``: bring this PC's Syrion up to date from GitHub (ADR-0062).

It looks before it acts. The copy of the code must be a Git checkout on a branch that follows one on
GitHub, with no changed files and no commits of its own, so the update is a fast-forward and
nothing of the owner's is lost. It lists the new changes and what it will do, and asks.

Then, in order: a backup by hand (never pruned); close Syrion if it runs; get the changes
(``git merge --ff-only``); ``uv sync`` when the Python packages changed; ``npm ci`` and the
dashboard build when the dashboard changed and is built here; start Syrion again if it was
running; and ``syrion doctor``, from the new code, as the last word.

A step that fails stops the update and prints the way back: ``git reset --keep`` to the commit it
started from, ``uv sync``, and the backup it made. A note in the data folder remembers an update
that stopped part way, so the next ``syrion update`` finishes the steps it skipped.

Windows doesn't let a running program be replaced, and ``syrion.exe`` runs this update. So before
``uv sync``, ``syrion*.exe`` are renamed to ``*.exe.old`` (Windows allows that); uv writes new
ones, and the old are deleted then or by the next update.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from syrion_runtime.desktop import startup
from syrion_runtime.storage.backup import BackupError

EXIT_OK = 0
EXIT_BROKEN = 1
PENDING_FILE = "update-pending.json"
RUNTIME_DIR = Path("services") / "runtime"
PYTHON_FILES = ("services/runtime/pyproject.toml", "services/runtime/uv.lock")
NPM_FILES = ("package.json", "package-lock.json")
DASHBOARD_DIRS = ("apps/dashboard/", "packages/")
SHOWN_COMMITS = 20
LEFTOVER = ".old"


def _capture(command: list[str], cwd: Path) -> tuple[int, str]:
    """Run a command quietly; its exit code and output (stdout, then stderr)."""
    try:
        done = subprocess.run(  # noqa: S603 - fixed tools
            command, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace"
        )
    except OSError as error:
        return 1, str(error)
    return done.returncode, (done.stdout + done.stderr).strip()


def _run(command: list[str], cwd: Path) -> int:
    """Run a command with its output shown as it comes; its exit code."""
    try:
        return subprocess.run(command, cwd=cwd, check=False).returncode  # noqa: S603 - fixed tools
    except OSError as error:
        print(f"  {command[0]} did not run: {error}")
        return 1


def repository_root() -> Path | None:
    """The Git checkout holding this runtime, if it is run from one."""
    root = Path(__file__).resolve().parents[4]
    return root if (root / ".git").exists() and (root / RUNTIME_DIR).is_dir() else None


def syrion_program() -> Path:
    name = "syrion.exe" if sys.platform == "win32" else "syrion"
    return startup.scripts_dir() / name


@dataclass
class Kit:
    """The outside world, replaceable in tests. ``cli`` fills in the commands it already has."""

    data_dir: Path
    backup: Callable[[], Path]  # raises BackupError
    running: Callable[[], bool]
    quit: Callable[[], int]
    start: Callable[[], int]
    dashboard_built: Callable[[], bool]
    root: Callable[[], Path | None] = repository_root
    ask: Callable[[str], str] = input
    which: Callable[[str], str | None] = shutil.which
    capture: Callable[[list[str], Path], tuple[int, str]] = _capture
    run: Callable[[list[str], Path], int] = _run
    scripts: Callable[[], Path] = startup.scripts_dir
    program: Callable[[], Path] = syrion_program


@dataclass(frozen=True, slots=True)
class Pending:
    """An update that stopped part way: where it started, and the backup made before it."""

    start: str
    backup: str


@dataclass(frozen=True, slots=True)
class Incoming:
    commits: list[str]
    files: list[str]

    @property
    def python(self) -> bool:
        return any(name in PYTHON_FILES for name in self.files)

    @property
    def npm(self) -> bool:
        return any(name.split("/")[-1] in NPM_FILES for name in self.files)

    @property
    def dashboard(self) -> bool:
        return self.npm or any(name.startswith(DASHBOARD_DIRS) for name in self.files)


class UpdateError(Exception):
    """A step failed; its message is already printed."""


def _lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.strip()]


class Updater:
    def __init__(self, kit: Kit) -> None:
        self._kit = kit
        self._root = Path()
        self._git = ""

    # -- pending note ----------------------------------------------------------------------------

    @property
    def _pending_path(self) -> Path:
        return self._kit.data_dir / PENDING_FILE

    def _pending(self) -> Pending | None:
        try:
            data = json.loads(self._pending_path.read_text(encoding="utf-8"))
            return Pending(start=str(data["start"]), backup=str(data["backup"]))
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _remember(self, pending: Pending) -> None:
        self._kit.data_dir.mkdir(parents=True, exist_ok=True)
        text = json.dumps({"start": pending.start, "backup": pending.backup})
        self._pending_path.write_text(text + "\n", encoding="utf-8")

    def _forget(self) -> None:
        self._pending_path.unlink(missing_ok=True)

    # -- git -------------------------------------------------------------------------------------

    def git(self, *args: str) -> tuple[int, str]:
        return self._kit.capture([self._git, *args], self._root)

    def _must(self, *args: str) -> str:
        code, out = self.git(*args)
        if code != 0:
            print(f"`git {' '.join(args)}` failed: {out}", file=sys.stderr)
            raise UpdateError
        return out

    # -- the update ------------------------------------------------------------------------------

    def run(self, *, check: bool = False, yes: bool = False) -> int:
        try:
            return self._update(check=check, yes=yes)
        except UpdateError:
            return EXIT_BROKEN

    def _look(self) -> tuple[str, int]:
        """Check the copy can be updated safely; the branch it follows, and how far behind."""
        root = self._kit.root()
        git = self._kit.which("git")
        if root is None or git is None:
            print(
                "This Syrion isn't a Git copy of the code, or Git isn't installed, so it",
                file=sys.stderr,
            )
            print(
                "can't update itself. See the upgrade guide in docs/DEPLOYMENT.md.", file=sys.stderr
            )
            raise UpdateError
        self._root, self._git = root, git
        code, branch = self.git("symbolic-ref", "--short", "-q", "HEAD")
        if code != 0:
            print(
                "The code isn't on a branch. Run `git switch main`, then update.", file=sys.stderr
            )
            raise UpdateError
        code, upstream = self.git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
        if code != 0:
            print(f"Branch {branch} doesn't follow a branch on GitHub.", file=sys.stderr)
            print("Run `git switch main`, then update.", file=sys.stderr)
            raise UpdateError
        changed = _lines(self._must("status", "--porcelain", "--untracked-files=no"))
        if changed:
            print("These files of the code were changed on this PC:", file=sys.stderr)
            for line in changed[:10]:
                print(f"  {line}", file=sys.stderr)
            print("Keep them with `git stash` (or undo them), then update.", file=sys.stderr)
            raise UpdateError
        print(f"Looking for updates on {upstream}...")
        code, out = self.git("fetch", "--quiet")
        if code != 0:
            print(f"Couldn't reach GitHub: {out}", file=sys.stderr)
            raise UpdateError
        ahead = int(self._must("rev-list", "--count", "@{u}..HEAD"))
        if ahead:
            print(
                f"This copy has {ahead} commit(s) of its own that aren't on {upstream},",
                file=sys.stderr,
            )
            print(
                "so it can't be updated safely. Push them, or move them to another branch.",
                file=sys.stderr,
            )
            raise UpdateError
        return upstream, int(self._must("rev-list", "--count", "HEAD..@{u}"))

    def _plan(self, incoming: Incoming, *, running: bool, pending: Pending | None) -> list[str]:
        built = self._kit.dashboard_built()
        steps = [] if pending else ["make a backup of your data"]
        if running:
            steps.append("close Syrion")
        if incoming.commits:
            steps.append("get the new code")
        if incoming.python:
            steps.append("install the updated Python packages (uv sync)")
        if incoming.dashboard and built:
            if incoming.npm:
                steps.append("install the dashboard's packages (npm ci)")
            steps.append("build the dashboard again")
        if running:
            steps.append("start Syrion again")
        steps.append("check everything (syrion doctor)")
        return steps

    def _update(self, *, check: bool, yes: bool) -> int:
        upstream, behind = self._look()
        pending = self._pending()
        if behind == 0 and pending is None:
            head = self._must("rev-parse", "--short", "HEAD")
            print(f"Syrion is up to date ({head}).")
            return EXIT_OK
        start = pending.start if pending else self._must("rev-parse", "HEAD")
        commits = _lines(self._must("log", "--format=%h %s", "HEAD..@{u}")) if behind else []
        files = _lines(self._must("diff", "--name-only", start, "@{u}"))
        incoming = Incoming(commits=commits, files=files)
        if pending:
            print(f"The last update stopped part way (it started at {pending.start[:7]}).")
        if commits:
            print(f"{len(commits)} new change(s) on {upstream}:")
            for line in commits[:SHOWN_COMMITS]:
                print(f"  {line}")
            if len(commits) > SHOWN_COMMITS:
                print(f"  ... and {len(commits) - SHOWN_COMMITS} more")
        running = self._kit.running()
        steps = self._plan(incoming, running=running, pending=pending)
        print("The update will:")
        for number, step in enumerate(steps, 1):
            print(f"  {number}. {step}")
        if check:
            print("Run `syrion update` to install it.")
            return EXIT_OK
        self._tools(incoming)
        if not yes and not self._confirm("Update now?"):
            print("Nothing changed.")
            return EXIT_OK
        if pending is None:
            pending = Pending(start=start, backup=self._backup())
        self._remember(pending)
        if running and self._kit.quit() != EXIT_OK:
            print("Nothing else changed. Close Syrion, then update again.", file=sys.stderr)
            raise UpdateError
        try:
            self._apply(incoming)
        except UpdateError:
            self._way_back(pending)
            raise
        self._forget()
        print("Updated.")
        if running and self._kit.start() != EXIT_OK:
            print(
                "Start it with `syrion runtime start`; if it won't start, see above.",
                file=sys.stderr,
            )
        print()
        return self._kit.run([str(self._kit.program()), "doctor"], self._root)

    def _confirm(self, question: str) -> bool:
        try:
            answer = self._kit.ask(f"{question} [y/N] ").strip().lower()
        except EOFError:
            return False
        return answer in ("y", "yes")

    def _tools(self, incoming: Incoming) -> None:
        if incoming.python and self._kit.which("uv") is None:
            print(
                "The update changes the Python packages and needs uv, which isn't on PATH.",
                file=sys.stderr,
            )
            raise UpdateError
        if incoming.dashboard and self._kit.dashboard_built() and self._kit.which("npm") is None:
            print("The update changes the dashboard and needs npm (Node.js LTS):", file=sys.stderr)
            print("winget install OpenJS.NodeJS.LTS, then update again.", file=sys.stderr)
            raise UpdateError

    def _backup(self) -> str:
        try:
            made = self._kit.backup()
        except BackupError as error:
            print(f"No backup made, so nothing was updated: {error.detail}", file=sys.stderr)
            raise UpdateError from error
        print(f"Backup made: {made}")
        return made.name

    def _apply(self, incoming: Incoming) -> None:
        if incoming.commits:
            self._must("merge", "--ff-only", "--quiet", "@{u}")
            print(f"Code updated to {self._must('rev-parse', '--short', 'HEAD')}.")
        if incoming.python:
            self._step(["uv", "sync"], self._root / RUNTIME_DIR, python=True)
        if incoming.dashboard and self._kit.dashboard_built():
            if incoming.npm:
                self._step(["npm", "ci"], self._root)
            self._step(["npm", "run", "dashboard:build"], self._root)

    def _step(self, command: list[str], cwd: Path, *, python: bool = False) -> None:
        tool = self._kit.which(command[0]) or command[0]
        print(f"Running `{' '.join(command)}`...")
        moved = self._set_aside() if python else []
        code = self._kit.run([tool, *command[1:]], cwd)
        if python:
            self._clear(moved)
        if code != 0:
            print(f"`{' '.join(command)}` failed; see its output above.", file=sys.stderr)
            raise UpdateError

    # -- programs in use (Windows) ---------------------------------------------------------------

    def _set_aside(self) -> list[tuple[Path, Path]]:
        """Rename ``syrion*.exe`` out of uv's way: Windows can rename a running program."""
        moved: list[tuple[Path, Path]] = []
        for program in sorted(self._kit.scripts().glob("syrion*.exe")):
            old = program.with_name(program.name + LEFTOVER)
            try:
                old.unlink(missing_ok=True)
                program.rename(old)
            except OSError:
                continue
            moved.append((program, old))
        return moved

    @staticmethod
    def _clear(moved: list[tuple[Path, Path]]) -> None:
        """Put back what uv didn't write again; delete the rest (one still running stays)."""
        for program, old in moved:
            try:
                if program.exists():
                    old.unlink()
                else:
                    old.rename(program)
            except OSError:
                continue

    def clean_leftovers(self) -> None:
        for old in self._kit.scripts().glob(f"syrion*.exe{LEFTOVER}"):
            try:
                old.unlink()
            except OSError:
                continue

    def _way_back(self, pending: Pending) -> None:
        print(file=sys.stderr)
        print("The update stopped part way. Fix what is shown above, then run", file=sys.stderr)
        print(
            "`syrion update` again to finish it. Or go back to the version you had:",
            file=sys.stderr,
        )
        print(f"  git reset --keep {pending.start[:12]}", file=sys.stderr)
        print("  (in services\\runtime) uv sync, then uv run syrion runtime start", file=sys.stderr)
        print(
            "and if Syrion then won't start, put your data back as it was before the update:",
            file=sys.stderr,
        )
        print(f"  uv run syrion backup restore {pending.backup}", file=sys.stderr)


def update(kit: Kit, *, check: bool = False, yes: bool = False) -> int:
    updater = Updater(kit)
    updater.clean_leftovers()
    return updater.run(check=check, yes=yes)
