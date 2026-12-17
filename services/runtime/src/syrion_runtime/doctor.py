"""``syrion doctor``: check everything Syrion needs on this PC and say how to fix what is wrong
(ADR-0055).

Every check is read-only. The database is opened with ``mode=ro`` and never created or migrated,
Ollama is only asked what it has, and nothing is downloaded or started. So the doctor is safe to
run at any time, with the runtime running or not, and it is the smoke test of a new install.

Each check ends in ``ok``, ``warn`` (Syrion works, with less) or ``fail`` (something Syrion needs
is missing or broken). A ``warn`` or ``fail`` carries the command that fixes it.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine, inspect, select, text

from syrion_runtime import __version__
from syrion_runtime.audit.chain import verify_chain
from syrion_runtime.llm import LLMError
from syrion_runtime.llm.ollama import OllamaProvider
from syrion_runtime.llm.registry import DEFAULT_MODEL, DEFAULT_MODELS
from syrion_runtime.settings import Settings
from syrion_runtime.storage import backup as backups
from syrion_runtime.storage.database import alembic_config
from syrion_runtime.storage.models import EmergencyStop
from syrion_runtime.voice import PIPER_VOICE, WHISPER_MODELS
from syrion_runtime.voice import models as voice_models

State = Literal["ok", "warn", "fail"]
PYTHON = (3, 13)


@dataclass(frozen=True, slots=True)
class Check:
    name: str
    state: State
    detail: str
    fix: str | None = None


class Ollama:
    """What the doctor asks Ollama; tests pass a fake."""

    def __init__(self, settings: Settings) -> None:
        self._provider = OllamaProvider(settings.ollama_url, connect_timeout_s=2.0)

    def version(self) -> str | None:
        """Its version, or raise LLMError when it is not running."""
        health = self._provider.health()
        if not health.ok:
            raise LLMError("unavailable", health.detail or "Ollama did not answer")
        return health.version

    def installed(self) -> set[str]:
        return self._provider.installed()

    def close(self) -> None:
        self._provider.close()


@dataclass(frozen=True, slots=True)
class Probes:
    """The outside world, replaceable in tests."""

    which: Callable[[str], str | None] = shutil.which
    ollama: Callable[[Settings], Ollama] = Ollama
    runtime_running: Callable[[str, int], bool] = backups.runtime_running


def _read_only(path: Path) -> Engine:
    """Open the database read-only, so the doctor can never change or create it."""
    url = f"sqlite+pysqlite:///file:{quote(path.resolve().as_posix())}?mode=ro&uri=true"
    return create_engine(url)


@contextmanager
def _database(settings: Settings) -> Iterator[Engine | None]:
    if not settings.database_path.is_file():
        yield None
        return
    engine = _read_only(settings.database_path)
    try:
        yield engine
    finally:
        engine.dispose()


def check_python() -> Check:
    found = sys.version_info[:2]
    version = ".".join(str(n) for n in sys.version_info[:3])
    if found == PYTHON:
        return Check("Python", "ok", version)
    wanted = ".".join(str(n) for n in PYTHON)
    return Check(
        "Python",
        "fail",
        f"{version}, but Syrion needs {wanted}",
        f"uv python install {wanted}, then uv sync in services/runtime",
    )


def check_git(probes: Probes) -> Check:
    git = probes.which("git")
    if git is None:
        return Check(
            "Git",
            "warn",
            "not found: code projects, Chat search over them and Job Finder need it",
            "winget install --id Git.Git -e",
        )
    try:
        out = subprocess.run(  # noqa: S603 - a fixed command, no shell
            [git, "--version"], capture_output=True, text=True, timeout=10, check=True
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return Check("Git", "warn", f"{git} did not run", "reinstall Git")
    return Check("Git", "ok", out.removeprefix("git version ").strip() or git)


def check_data_dir(settings: Settings) -> Check:
    path = settings.data_dir
    if path.is_dir():
        return Check("Data folder", "ok", str(path))
    return Check(
        "Data folder",
        "fail",
        f"{path} does not exist",
        "start Syrion once (uv run syrion-runtime) to create it",
    )


def _revisions() -> tuple[str, set[str]]:
    script = ScriptDirectory.from_config(alembic_config("sqlite://"))
    head = script.get_current_head()
    if head is None:  # the migrations ship with the package
        raise RuntimeError("no schema migrations found")
    return head, {r.revision for r in script.walk_revisions()}


def check_database(engine: Engine | None, settings: Settings) -> Check:
    if engine is None:
        return Check(
            "Database",
            "fail",
            f"no database at {settings.database_path}",
            "start Syrion once (uv run syrion-runtime) to create it, or restore a backup with "
            "syrion backup restore FILE",
        )
    head, known = _revisions()
    try:
        with engine.connect() as connection:
            if not inspect(connection).has_table("alembic_version"):
                current = None
            else:
                current = connection.execute(
                    text("SELECT version_num FROM alembic_version")
                ).scalar_one_or_none()
            connection.execute(text("PRAGMA quick_check")).scalar_one()
    except Exception as error:  # noqa: BLE001 - any failure to read it is the finding
        return Check(
            "Database",
            "fail",
            f"cannot read {settings.database_path} ({type(error).__name__})",
            "close other programs using it, or restore a backup with syrion backup restore FILE",
        )
    if current == head:
        return Check("Database", "ok", f"{settings.database_path}, revision {head}")
    if current is None or current in known:
        return Check(
            "Database",
            "warn",
            f"revision {current or 'none'}; this Syrion is at {head}",
            "start Syrion (uv run syrion-runtime): it updates the database on start",
        )
    return Check(
        "Database",
        "fail",
        f"revision {current} is from a newer Syrion than this one ({head})",
        "update Syrion (git pull, then uv sync) before starting it",
    )


def check_audit(engine: Engine | None) -> Check:
    if engine is None:
        return Check("Audit log", "warn", "no database yet")
    try:
        with engine.connect() as connection:
            if not inspect(connection).has_table("audit_events"):
                return Check("Audit log", "warn", "no audit log yet", "start Syrion once")
            result = verify_chain(connection)
    except Exception as error:  # noqa: BLE001 - reported, never raised
        return Check("Audit log", "fail", f"could not be read ({type(error).__name__})")
    if not result.ok:
        return Check(
            "Audit log",
            "fail",
            f"chain broken at event #{result.problem_seq}: {result.problem}",
            "see SECURITY.md (audit log) before using Syrion; syrion audit verify shows details",
        )
    return Check("Audit log", "ok", f"{result.count} events, chain intact")


def check_stop(engine: Engine | None) -> Check | None:
    if engine is None:
        return None
    try:
        with engine.connect() as connection:
            if not inspect(connection).has_table("emergency_stops"):
                return None
            active = connection.execute(
                select(EmergencyStop.id).where(EmergencyStop.resumed_at.is_(None))
            ).first()
    except Exception:  # noqa: BLE001 - the database check reports read failures
        return None
    if active is None:
        return Check("Emergency stop", "ok", "not engaged")
    return Check(
        "Emergency stop",
        "warn",
        "engaged: Syrion refuses every action until you resume",
        "resume with a passkey in the dashboard (syrion status shows why it stopped)",
    )


def check_backups(engine: Engine | None, now: datetime) -> Check | None:
    if engine is None:
        return None
    try:
        folder = backups.get_dir(engine)
        last = backups.last_run(engine)
    except Exception:  # noqa: BLE001 - an old database without the table: the database check
        return None
    if folder is None:
        return Check(
            "Backups",
            "warn",
            "no backup folder chosen, so nothing is backed up",
            "syrion backup set PATH (another drive or a synced folder)",
        )
    if not folder.is_dir():
        return Check(
            "Backups",
            "warn",
            f"{folder} not found",
            "reconnect the drive or syrion backup set PATH",
        )
    files = backups.listing(folder)
    if last is not None and not last.ok:
        return Check(
            "Backups",
            "warn",
            f"the last automatic backup failed ({last.error})",
            "syrion backup create, and read what it says",
        )
    if not files:
        return Check("Backups", "warn", f"none yet in {folder}", "syrion backup create")
    age = (now - files[0].created_at).total_seconds()
    if age > backups.STALE:
        days = int(age // 86400)
        return Check("Backups", "warn", f"the newest is {days} days old", "syrion backup create")
    return Check("Backups", "ok", f"{len(files)} in {folder}, newest {files[0].name}")


def check_old_copies(settings: Settings) -> Check | None:
    """Copies the runtime left before older migrations: unencrypted, outside the backups."""
    if not settings.data_dir.is_dir():
        return None
    old = sorted(p.name for p in settings.data_dir.glob("syrion.db.before-*") if p.is_file())
    if not old:
        return None
    return Check(
        "Old database copies",
        "warn",
        f"{len(old)} copies from before past updates ({', '.join(old)}): they hold old chats "
        "and the audit log, outside the backups",
        f"once a backup exists, delete them from {settings.data_dir}",
    )


def _pulled(name: str, installed: set[str]) -> bool:
    return (name if ":" in name else f"{name}:latest") in installed


def check_ollama(settings: Settings, probes: Probes) -> list[Check]:
    ollama = probes.ollama(settings)
    try:
        try:
            version = ollama.version()
            installed = ollama.installed()
        except LLMError as error:
            return [
                Check(
                    "Ollama",
                    "fail",
                    f"not reachable at {settings.ollama_url} ({error.detail or error.code})",
                    "start Ollama, or install it from https://ollama.com/download",
                )
            ]
    finally:
        ollama.close()
    checks = [Check("Ollama", "ok", f"{version or 'running'} at {settings.ollama_url}")]
    local = [m.name for m in DEFAULT_MODELS if not m.cloud]
    if _pulled(DEFAULT_MODEL, installed):
        checks.append(Check("Chat model", "ok", DEFAULT_MODEL))
    else:
        checks.append(
            Check(
                "Chat model", "fail", f"{DEFAULT_MODEL} not pulled", f"ollama pull {DEFAULT_MODEL}"
            )
        )
    others = [m for m in local if m != DEFAULT_MODEL and not _pulled(m, installed)]
    if others:
        checks.append(
            Check(
                "Other models",
                "warn",
                f"not pulled: {', '.join(others)} (Syrion uses the chat model instead)",
                "ollama pull " + " ".join(others),
            )
        )
    else:
        checks.append(
            Check("Other models", "ok", ", ".join(m for m in local if m != DEFAULT_MODEL))
        )
    embed = settings.search_embed_model
    if _pulled(embed, installed):
        checks.append(Check("Search model", "ok", embed))
    else:
        checks.append(
            Check(
                "Search model",
                "warn",
                f"{embed} not pulled: Chat search finds words only, not meaning",
                f"ollama pull {embed}",
            )
        )
    return checks


def check_dashboard(settings: Settings) -> Check:
    path = settings.dashboard_path
    if path is not None:
        return Check("Dashboard", "ok", f"built at {path}")
    return Check(
        "Dashboard",
        "fail",
        "not built, so the runtime has no dashboard to serve",
        "npm ci at the repository root, then npm run build in apps/dashboard",
    )


def check_voice(settings: Settings) -> Check:
    stt = WHISPER_MODELS[settings.voice_model]
    missing = [
        label
        for label, model in (
            (f"speech-to-text {settings.voice_model}", stt),
            ("spoken replies", PIPER_VOICE),
        )
        if not voice_models.installed(settings.data_dir, model)
    ]
    if not missing:
        return Check("Voice", "ok", f"speech-to-text {settings.voice_model} and spoken replies")
    return Check(
        "Voice",
        "warn",
        f"not installed: {', '.join(missing)} (voice is optional)",
        "syrion voice setup",
    )


def check_runtime(settings: Settings, probes: Probes) -> Check:
    address = f"http://{settings.host}:{settings.port}"
    if probes.runtime_running(settings.host, settings.port):
        return Check("Runtime", "ok", f"running at {address}")
    return Check(
        "Runtime",
        "ok",
        f"not running (it would listen at {address}); start it with uv run syrion-runtime",
    )


def run_checks(
    settings: Settings, probes: Probes | None = None, *, now: datetime | None = None
) -> list[Check]:
    probes = probes or Probes()
    now = now or datetime.now(UTC)
    checks = [check_python(), check_git(probes), check_data_dir(settings)]
    with _database(settings) as engine:
        checks.append(check_database(engine, settings))
        checks.append(check_audit(engine))
        checks.extend(c for c in (check_stop(engine), check_backups(engine, now)) if c)
    old = check_old_copies(settings)
    if old is not None:
        checks.append(old)
    checks.extend(check_ollama(settings, probes))
    checks.append(check_dashboard(settings))
    checks.append(check_voice(settings))
    checks.append(check_runtime(settings, probes))
    return checks


MARK = {"ok": "ok  ", "warn": "WARN", "fail": "FAIL"}


def report(checks: list[Check]) -> str:
    width = max(len(c.name) for c in checks)
    lines = [f"Syrion doctor {__version__}", ""]
    for check in checks:
        lines.append(f"  {MARK[check.state]}  {check.name:<{width}}  {check.detail}")
        if check.fix and check.state != "ok":
            lines.append(f"        {'':<{width}}  Fix: {check.fix}")
    fails = sum(c.state == "fail" for c in checks)
    warns = sum(c.state == "warn" for c in checks)
    lines.append("")
    if fails:
        lines.append(f"{fails} problem(s) to fix, {warns} warning(s).")
    elif warns:
        lines.append(f"Syrion can run. {warns} warning(s) above.")
    else:
        lines.append("Everything Syrion needs is in place.")
    return "\n".join(lines)


def as_json(checks: list[Check]) -> list[dict[str, str | None]]:
    return [asdict(c) for c in checks]
