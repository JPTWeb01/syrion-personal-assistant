"""``syrion setup``: set Syrion up on this PC, one question at a time (ADR-0060).

Every step looks before it acts and skips what is already done, so the wizard can run again at any
time, after an update or on a PC that is half set up. It asks before anything big (a download, a
build, a restore) and never deletes anything. ``--yes`` takes each question's default, for the
installer; a question that needs a path is then skipped.

The steps:

1. Python and Git, from ``syrion doctor``'s checks;
2. the data folder and database: on a PC with no database yet, restore a backup, or start fresh
   and import a settings file from ``syrion config export`` (ADR-0061);
3. the dashboard: build it if it is missing;
4. Ollama: say how to install it, or download the models it lacks;
5. voice: download its models (optional, off by default);
6. backups: choose the folder for the daily backup;
7. start at sign-in and a Start menu entry, then start Syrion now;
8. a passkey, when there is none;
9. ``syrion doctor``, as the last word.
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from syrion_runtime import doctor
from syrion_runtime.desktop import background, startup
from syrion_runtime.llm import LLMError
from syrion_runtime.llm.registry import DEFAULT_MODEL, DEFAULT_MODELS
from syrion_runtime.settings import Settings
from syrion_runtime.storage import backup as backups
from syrion_runtime.storage.backup import BackupError
from syrion_runtime.storage.database import create_db_engine, ensure_data_dir, upgrade_to_head
from syrion_runtime.tools.apps import AppsStore, installed_browsers
from syrion_runtime.tools.roots import RootStore
from syrion_runtime.voice import PIPER_VOICE, WHISPER_MODELS
from syrion_runtime.voice import models as voice_models

EXIT_OK = 0
EXIT_BROKEN = 1
START_WAIT_S = 60.0


def _run(command: list[str], cwd: Path | None) -> int:
    """Run a command with its output shown as it comes; its exit code."""
    try:
        return subprocess.run(command, cwd=cwd, check=False).returncode  # noqa: S603 - fixed tools
    except OSError as error:
        print(f"  {command[0]} did not run: {error}")
        return 1


@dataclass
class Kit:
    """The outside world, replaceable in tests. ``cli`` fills in the commands it already has."""

    restore: Callable[[str], int]
    import_config: Callable[[str], int]
    voice_setup: Callable[[], int]
    passkeys: Callable[[], int]
    enroll: Callable[[], int]
    ask: Callable[[str], str] = input
    which: Callable[[str], str | None] = shutil.which
    run: Callable[[list[str], Path | None], int] = _run
    probes: doctor.Probes = field(default_factory=doctor.Probes)
    places: Callable[[], startup.Places] = startup.Places.for_this_user
    write_shortcut: startup.WriteShortcut = startup.write_lnk
    browsers: Callable[[], dict[str, str]] = installed_browsers
    launch: Callable[[Path], None] = background.launch
    sleep: Callable[[float], None] | None = None
    windows: Callable[[], bool] = startup.supported


class Wizard:
    def __init__(self, settings: Settings, kit: Kit, *, yes: bool = False) -> None:
        self._settings = settings
        self._kit = kit
        self._yes = yes

    # -- asking --------------------------------------------------------------------------------

    def _answer(self, prompt: str) -> str | None:
        if self._yes:
            return None
        try:
            return self._kit.ask(prompt).strip()
        except EOFError:
            return None

    def confirm(self, question: str, *, default: bool) -> bool:
        hint = "[Y/n]" if default else "[y/N]"
        answer = self._answer(f"{question} {hint} ")
        if not answer:
            if self._yes:
                print(f"{question} {hint} {'yes' if default else 'no'}")
            return default
        return answer.lower() in ("y", "yes")

    def text(self, question: str) -> str:
        answer = self._answer(f"{question}: ")
        return (answer or "").strip().strip('"')

    @staticmethod
    def heading(number: int, title: str) -> None:
        print()
        print(f"{number}. {title}")

    # -- the steps -----------------------------------------------------------------------------

    def run(self) -> int:
        print("Syrion setup. Every step can be run again later; nothing is deleted.")
        steps: list[Callable[[], bool]] = [
            self.check_tools,
            self.database,
            self.dashboard,
            self.ollama,
            self.voice,
            self.backups,
            self.start_at_sign_in,
            self.passkey,
        ]
        for step in steps:
            if not step():
                print()
                print("Setup stopped. Fix what is shown above, then run `syrion setup` again.")
                return EXIT_BROKEN
        self.heading(len(steps) + 1, "Final check (syrion doctor)")
        checks = doctor.run_checks(self._settings, self._kit.probes)
        print(doctor.report(checks))
        return EXIT_BROKEN if any(c.state == "fail" for c in checks) else EXIT_OK

    def check_tools(self) -> bool:
        self.heading(1, "Python and Git")
        python = doctor.check_python()
        git = doctor.check_git(self._kit.probes)
        for check in (python, git):
            print(f"  {check.name}: {check.detail}")
            if check.state != "ok" and check.fix:
                print(f"  Fix: {check.fix}")
        return python.state == "ok"

    def database(self) -> bool:
        self.heading(2, "Your data")
        settings = self._settings
        fresh = not settings.database_path.is_file()
        if fresh:
            print(f"  No Syrion data on this PC yet ({settings.data_dir}).")
            print("  To bring your data from another PC, give the path of a backup file made there")
            print("  with `syrion backup create` (copy it to this PC first).")
            path = self.text("  Backup file to restore (Enter to start fresh)")
            if path:
                if self._kit.restore(path) != EXIT_OK:
                    return False
                fresh = False
        ensure_data_dir(settings.data_dir)
        upgrade_to_head(settings.database_url)
        print(f"  Database ready: {settings.database_path}")
        if fresh:
            print(
                "  To start fresh with your settings from another PC, give the path of a file made"
            )
            print("  there with `syrion config export` (ADR-0061).")
            path = self.text("  Settings file to import (Enter to skip)")
            if path and self._kit.import_config(path) != EXIT_OK:
                print("  Not everything was imported; see above. Setup goes on.")
        return True

    def dashboard(self) -> bool:
        self.heading(3, "Dashboard")
        settings = self._settings
        if settings.dashboard_path is not None:
            print(f"  Built: {settings.dashboard_path}")
            return True
        root = repository_root()
        npm = self._kit.which("npm")
        if root is None or npm is None:
            print("  Not built, and this step can't build it here.")
            print("  Fix: install Node.js LTS (winget install OpenJS.NodeJS.LTS), then at the")
            print("  repository root run `npm ci` and `npm run dashboard:build`.")
            return True
        if not self.confirm("  Not built yet. Build it now (a few minutes)?", default=True):
            print("  Skipped. Later, at the repository root: `npm ci`, `npm run dashboard:build`.")
            return True
        for command in ([npm, "ci"], [npm, "run", "dashboard:build"]):
            if self._kit.run(command, root) != 0:
                print(f"  `npm {' '.join(command[1:])}` failed; see its output above.")
                return False
        print("  Built.")
        return True

    def ollama(self) -> bool:
        self.heading(4, "Local AI (Ollama)")
        settings = self._settings
        ollama = self._kit.probes.ollama(settings)
        try:
            try:
                version = ollama.version()
                installed = ollama.installed()
            except LLMError as error:
                print(f"  Not reachable at {settings.ollama_url} ({error.detail or error.code}).")
                print("  Install it from https://ollama.com/download (or `winget install")
                print("  Ollama.Ollama`), start it, then run `syrion setup` again for the models.")
                return True
        finally:
            ollama.close()
        print(f"  Ollama {version} is running." if version else "  Ollama is running.")
        local = [m.name for m in DEFAULT_MODELS if not m.cloud]
        wanted = [DEFAULT_MODEL, *[m for m in local if m != DEFAULT_MODEL]]
        wanted.append(settings.search_embed_model)
        missing = [m for m in dict.fromkeys(wanted) if not _pulled(m, installed)]
        if not missing:
            print("  Every model Syrion uses is downloaded.")
            return True
        print(f"  Not downloaded yet: {', '.join(missing)}")
        print("  (several GB in all; Chat needs " + DEFAULT_MODEL + ", the others make it better)")
        if not self.confirm("  Download them now?", default=True):
            print("  Skipped. Later: " + "; ".join(f"ollama pull {m}" for m in missing))
            return True
        program = self._kit.which("ollama")
        if program is None:
            print("  The ollama command isn't on PATH. Run: ollama pull " + " ".join(missing))
            return True
        for model in missing:
            print(f"  ollama pull {model}")
            if self._kit.run([program, "pull", model], None) != 0:
                print(f"  {model} did not download; run `ollama pull {model}` later.")
        return True

    def voice(self) -> bool:
        self.heading(5, "Voice (optional)")
        settings = self._settings
        models = (WHISPER_MODELS[settings.voice_model], PIPER_VOICE)
        if all(voice_models.installed(settings.data_dir, m) for m in models):
            print("  Installed.")
            return True
        size = sum(m.approx_mb for m in models)
        print("  Talk, Read aloud, Hands-free and wake by voice need two speech models.")
        if self.confirm(f"  Download them now (about {size} MB)?", default=False):
            if self._kit.voice_setup() != EXIT_OK:
                print("  Voice was not set up; run `syrion voice setup` later.")
        else:
            print("  Skipped. Later: `syrion voice setup`.")
        return True

    def backups(self) -> bool:
        self.heading(6, "Daily backups")
        settings = self._settings
        engine = create_db_engine(settings.database_url)
        try:
            folder = backups.get_dir(engine)
            if folder is not None:
                print(f"  Folder: {folder}")
                return True
            print("  Choose a folder on another drive or a synced folder, for example")
            print("  H:\\Syrion-backups. Backups are not encrypted; only you can open the folder.")
            while path := self.text("  Backup folder (Enter to skip)"):
                roots = [r.path for r in RootStore(engine).active()]
                try:
                    chosen = backups.set_dir(engine, path, data_dir=settings.data_dir, roots=roots)
                except BackupError as error:
                    print(f"  Not set ({error.code}): {error.detail}")
                    continue
                print(f"  Folder set: {chosen}. One backup a day while Syrion runs.")
                return True
            print("  Skipped. Later: `syrion backup set PATH`.")
            return True
        finally:
            engine.dispose()

    def start_at_sign_in(self) -> bool:
        self.heading(7, "Start Syrion when you sign in")
        settings = self._settings
        if not self._kit.windows():
            print("  Windows only. Start it with `uv run syrion-runtime`.")
            return True
        places = self._kit.places()
        if missing := startup.missing_programs(places):
            print(f"  Missing {', '.join(p.name for p in missing)}: run `uv sync` first.")
            return True
        if startup.starts_at_sign_in(places):
            print("  Already on.")
        elif self.confirm(
            "  Start Syrion and its tray icon at sign-in, with a Syrion entry in Start?",
            default=True,
        ):
            engine = create_db_engine(settings.database_url)
            try:
                preferred = AppsStore(engine).browser()
            finally:
                engine.dispose()
            try:
                written = startup.turn_on(
                    places,
                    port=settings.port,
                    browsers=self._kit.browsers(),
                    preferred=preferred,
                    write=self._kit.write_shortcut,
                )
            except (startup.StartupError, OSError) as error:
                print(f"  Not turned on: {error}")
                return True
            for path in written:
                print(f"  Added {path}")
        else:
            print("  Skipped. Later: `syrion startup on`.")
        probes = self._kit.probes
        if probes.runtime_running(settings.host, settings.port):
            print("  Syrion is running.")
            return True
        if not self.confirm("  Start Syrion now?", default=True):
            return True
        self._kit.launch(startup.program(places, "syrion-background"))
        if background.wait_until(
            lambda: probes.runtime_running(settings.host, settings.port),
            START_WAIT_S,
            sleep=self._kit.sleep,
        ):
            print(f"  Started: http://localhost:{settings.port}/")
        else:
            print(f"  It didn't answer within a minute; see {settings.data_dir / 'runtime.log'}.")
        return True

    def passkey(self) -> bool:
        self.heading(8, "Passkey")
        if self._kit.passkeys() > 0:
            print("  You have a passkey. On a new PC, add one with `syrion passkey enroll`.")
            return True
        settings = self._settings
        if not self._kit.probes.runtime_running(settings.host, settings.port):
            print("  None yet. Start Syrion, then run `syrion passkey enroll`.")
            return True
        print("  None yet. Add one in the browser with this code:")
        self._kit.enroll()
        return True


def _pulled(name: str, installed: set[str]) -> bool:
    return (name if ":" in name else f"{name}:latest") in installed


def repository_root() -> Path | None:
    """The repository holding this runtime, if it is run from one (it has the dashboard)."""
    root = Path(__file__).resolve().parents[4]
    return root if (root / "apps" / "dashboard" / "package.json").is_file() else None
