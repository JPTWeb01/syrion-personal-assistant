"""``syrion doctor`` (ADR-0055): read-only checks with the command that fixes each problem."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from syrion_runtime import doctor
from syrion_runtime.audit import append_event
from syrion_runtime.cli import EXIT_BROKEN, EXIT_OK, main
from syrion_runtime.doctor import Check, Probes, run_checks
from syrion_runtime.gateway.stop import EmergencyStops
from syrion_runtime.llm import LLMError
from syrion_runtime.llm.registry import DEFAULT_MODEL, DEFAULT_MODELS
from syrion_runtime.settings import Settings
from syrion_runtime.storage import backup
from syrion_runtime.storage.database import create_db_engine, upgrade_to_head

LOCAL = {m.name for m in DEFAULT_MODELS if not m.cloud}
EVERYTHING = {*LOCAL, "nomic-embed-text:latest"}
NOW = datetime(2026, 12, 17, 12, tzinfo=UTC)


class FakeOllama(doctor.Ollama):
    def __init__(self, installed: set[str] | None) -> None:  # None: not running
        self._installed = installed
        self.closed = False

    def version(self) -> str | None:
        if self._installed is None:
            raise LLMError("unavailable", "Ollama is not running")
        return "0.40.0"

    def installed(self) -> set[str]:
        assert self._installed is not None
        return self._installed

    def close(self) -> None:
        self.closed = True


def probes(installed: set[str] | None = EVERYTHING, *, git: bool = True) -> Probes:
    return Probes(
        which=lambda name: f"C:/fake/{name}.exe" if git else None,
        ollama=lambda _settings: FakeOllama(installed),
        runtime_running=lambda _host, _port: False,
    )


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    dashboard = tmp_path / "dashboard"
    dashboard.mkdir()
    (dashboard / "index.html").write_text("<!doctype html>", encoding="utf-8")
    return Settings(data_dir=tmp_path / "data", dashboard_dir=dashboard, port=1031)


@pytest.fixture
def git_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor, "check_git", lambda _probes: Check("Git", "ok", "2.50"))


def _install(settings: Settings, events: int = 2) -> None:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    upgrade_to_head(settings.database_url)
    engine = create_db_engine(settings.database_url)
    for n in range(events):
        with engine.begin() as connection:
            append_event(connection, ts=n, type="test.event", actor="runtime", data={"n": n})
    engine.dispose()


def _by_name(checks: list[Check]) -> dict[str, Check]:
    return {c.name: c for c in checks}


def _sql(settings: Settings, *statements: str) -> None:
    connection = sqlite3.connect(settings.database_path)
    for statement in statements:
        connection.execute(statement)
    connection.commit()
    connection.close()


@pytest.mark.usefixtures("git_ok")
def test_a_fresh_pc_needs_the_runtime_started_and_nothing_is_created(settings: Settings) -> None:
    checks = _by_name(run_checks(settings, probes(), now=NOW))
    assert checks["Data folder"].state == "fail"
    assert checks["Database"].state == "fail"
    assert "syrion-runtime" in (checks["Database"].fix or "")
    assert checks["Audit log"].state == "warn"
    assert "Backups" not in checks
    assert "Emergency stop" not in checks
    assert not settings.data_dir.exists()


@pytest.mark.usefixtures("git_ok")
def test_a_working_install_passes_and_the_database_is_never_written(settings: Settings) -> None:
    _install(settings)
    before = hashlib.sha256(settings.database_path.read_bytes()).hexdigest()
    checks = _by_name(run_checks(settings, probes(), now=NOW))
    assert checks["Database"].state == "ok"
    assert checks["Audit log"].detail == "2 events, chain intact"
    assert checks["Emergency stop"].state == "ok"
    assert checks["Ollama"].state == "ok"
    assert checks["Chat model"].state == "ok"
    assert checks["Search model"].state == "ok"
    assert checks["Dashboard"].state == "ok"
    assert checks["Runtime"].state == "ok"
    # Optional parts warn, never fail.
    assert checks["Backups"].state == "warn"
    assert checks["Backups"].fix == "syrion backup set PATH (another drive or a synced folder)"
    assert checks["Voice"].state == "warn"
    assert not [c for c in checks.values() if c.state == "fail"]
    assert hashlib.sha256(settings.database_path.read_bytes()).hexdigest() == before


@pytest.mark.usefixtures("git_ok")
def test_ollama_not_running_fails(settings: Settings) -> None:
    _install(settings)
    checks = _by_name(run_checks(settings, probes(None), now=NOW))
    assert checks["Ollama"].state == "fail"
    assert "ollama.com" in (checks["Ollama"].fix or "")
    assert "Chat model" not in checks


@pytest.mark.usefixtures("git_ok")
def test_missing_models_say_what_to_pull(settings: Settings) -> None:
    _install(settings)
    checks = _by_name(run_checks(settings, probes({"qwen3:8b"}), now=NOW))
    assert checks["Chat model"].state == "fail"
    assert checks["Chat model"].fix == f"ollama pull {DEFAULT_MODEL}"
    assert checks["Search model"].state == "warn"
    assert checks["Search model"].fix == "ollama pull nomic-embed-text"
    assert checks["Other models"].state == "warn"
    assert "qwen3:8b" not in (checks["Other models"].fix or "")


@pytest.mark.usefixtures("git_ok")
def test_database_revisions(settings: Settings) -> None:
    _install(settings)
    _sql(settings, "UPDATE alembic_version SET version_num = '0015'")
    check = _by_name(run_checks(settings, probes(), now=NOW))["Database"]
    assert check.state == "warn"
    assert "updates the database on start" in (check.fix or "")

    _sql(settings, "UPDATE alembic_version SET version_num = '9999'")
    check = _by_name(run_checks(settings, probes(), now=NOW))["Database"]
    assert check.state == "fail"
    assert "newer Syrion" in check.detail


@pytest.mark.usefixtures("git_ok")
def test_a_broken_audit_chain_fails(settings: Settings) -> None:
    _install(settings, events=3)
    _sql(
        settings,
        "DROP TRIGGER audit_events_no_update",
        "UPDATE audit_events SET actor = 'someone' WHERE seq = 2",
    )
    check = _by_name(run_checks(settings, probes(), now=NOW))["Audit log"]
    assert check.state == "fail"
    assert "#2" in check.detail


@pytest.mark.usefixtures("git_ok")
def test_an_engaged_stop_and_old_copies_warn(settings: Settings) -> None:
    _install(settings)
    engine = create_db_engine(settings.database_url)
    EmergencyStops(engine).engage("cli", "testing")
    engine.dispose()
    (settings.data_dir / "syrion.db.before-0014").write_bytes(b"old")
    checks = _by_name(run_checks(settings, probes(), now=NOW))
    assert checks["Emergency stop"].state == "warn"
    assert checks["Old database copies"].state == "warn"
    assert "syrion.db.before-0014" in checks["Old database copies"].detail


@pytest.mark.usefixtures("git_ok")
def test_backups_fresh_and_stale(settings: Settings, tmp_path: Path) -> None:
    _install(settings)
    folder = tmp_path / "Backups"
    engine = create_db_engine(settings.database_url)
    backup.set_dir(
        engine, str(folder), data_dir=settings.data_dir, roots=[], restrict=lambda _: None
    )
    engine.dispose()
    (folder / "syrion-backup-20261216-010000.zip").write_bytes(b"zip")
    assert _by_name(run_checks(settings, probes(), now=NOW))["Backups"].state == "ok"
    later = datetime(2026, 12, 25, tzinfo=UTC)
    check = _by_name(run_checks(settings, probes(), now=later))["Backups"]
    assert check.state == "warn"
    assert "8 days old" in check.detail


def test_git_missing_warns() -> None:
    check = doctor.check_git(probes(git=False))
    assert check.state == "warn"
    assert "winget install" in (check.fix or "")


@pytest.fixture
def env_settings(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[Settings]:
    from syrion_runtime.settings import get_settings

    monkeypatch.setenv("SYRION_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("SYRION_DASHBOARD_DIR", str(settings.dashboard_dir))
    monkeypatch.setenv("SYRION_PORT", "1031")
    monkeypatch.setattr(doctor, "Probes", lambda: probes())
    get_settings.cache_clear()
    yield get_settings()
    get_settings.cache_clear()


@pytest.mark.usefixtures("git_ok")
def test_the_command_prints_fixes_and_exits_one_on_a_problem(
    env_settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["doctor"]) == EXIT_BROKEN
    out = capsys.readouterr().out
    assert "FAIL  Database" in out
    assert "Fix: start Syrion once" in out
    assert "problem(s) to fix" in out

    _install(env_settings)
    assert main(["doctor", "--json"]) == EXIT_OK
    checks = json.loads(capsys.readouterr().out)
    assert {c["name"]: c["state"] for c in checks}["Database"] == "ok"
    assert set(checks[0]) == {"name", "state", "detail", "fix"}
