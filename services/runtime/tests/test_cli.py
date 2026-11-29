"""``syrion audit verify``, ``passkey``, ``roots``, ``stop`` and ``status``."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from syrion_runtime.audit import append_event
from syrion_runtime.cli import EXIT_BROKEN, EXIT_OK, EXIT_UNAVAILABLE, main
from syrion_runtime.storage.database import create_db_engine, upgrade_to_head


def _database(tmp_path: Path, events: int = 3) -> Path:
    path = tmp_path / "syrion.db"
    url = f"sqlite:///{path.as_posix()}"
    upgrade_to_head(url)
    engine = create_db_engine(url)
    for n in range(events):
        with engine.begin() as connection:
            append_event(connection, ts=n, type="test.event", actor="runtime", data={"n": n})
    engine.dispose()
    return path


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_intact_chain(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = _database(tmp_path)
    before = _digest(path)
    assert main(["audit", "verify", "--database", str(path)]) == EXIT_OK
    output = capsys.readouterr().out
    assert "OK: 3 events" in output
    assert "Newest event: #3" in output
    assert "Head hash:" in output
    assert _digest(path) == before  # verification never writes


def test_empty_log(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = _database(tmp_path, events=0)
    assert main(["audit", "verify", "--database", str(path)]) == EXIT_OK
    assert "empty" in capsys.readouterr().out


def test_broken_chain(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = _database(tmp_path)
    connection = sqlite3.connect(path)
    connection.execute("DROP TRIGGER audit_events_no_update")
    connection.execute("UPDATE audit_events SET actor = 'someone' WHERE seq = 2")
    connection.commit()
    connection.close()
    assert main(["audit", "verify", "--database", str(path)]) == EXIT_BROKEN
    output = capsys.readouterr().out
    assert "FAILED at event #2" in output
    assert "Events verified before the failure: 1" in output


def test_missing_database_is_not_created(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "nothing.db"
    assert main(["audit", "verify", "--database", str(path)]) == EXIT_UNAVAILABLE
    assert "No database" in capsys.readouterr().err
    assert not path.exists()


def test_database_without_audit_table(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "old.db"
    sqlite3.connect(path).close()
    assert main(["audit", "verify", "--database", str(path)]) == EXIT_UNAVAILABLE
    assert "no audit log" in capsys.readouterr().out


def test_default_database_comes_from_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from syrion_runtime.settings import get_settings

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    _database(data_dir)
    monkeypatch.setenv("SYRION_DATA_DIR", str(data_dir))
    get_settings.cache_clear()
    try:
        assert main(["audit", "verify"]) == EXIT_OK
    finally:
        get_settings.cache_clear()
    assert "OK: 3 events" in capsys.readouterr().out


def test_usage_errors_exit_nonzero() -> None:
    with pytest.raises(SystemExit) as raised:
        main(["audit"])
    assert raised.value.code == 2


# -- syrion passkey ---------------------------------------------------------------------------


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    from syrion_runtime.settings import get_settings

    path = tmp_path / "data"
    monkeypatch.setenv("SYRION_DATA_DIR", str(path))
    get_settings.cache_clear()
    yield path
    get_settings.cache_clear()


def _enrolled_passkey(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> str:
    from syrion_runtime.auth import PasskeyAuth
    from tests.auth.authenticator import SoftAuthenticator

    assert main(["passkey", "enroll"]) == EXIT_OK
    code = re.search(r"One-time code: (\S+)", capsys.readouterr().out)
    assert code is not None
    engine = create_db_engine(f"sqlite:///{(data_dir / 'syrion.db').as_posix()}")
    try:
        auth = PasskeyAuth(engine, rp_id="localhost", origins=["http://localhost:8765"])
        ceremony = auth.begin_registration(code.group(1))
        device = SoftAuthenticator()
        passkey = auth.finish_registration(
            ceremony.challenge_id, device.register(ceremony.options), "Laptop"
        )
    finally:
        engine.dispose()
    return passkey.id


def test_enroll_prints_a_code_and_where_to_use_it(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["passkey", "enroll"]) == EXIT_OK
    output = capsys.readouterr().out
    assert re.search(r"One-time code: [0-9A-Z]{5}-[0-9A-Z]{5}\n", output)
    assert "http://localhost:8765/enroll/" in output
    assert "two passkeys" in output
    assert (data_dir / "syrion.db").is_file()  # created and migrated on first use


def test_list_and_revoke(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["passkey", "list"]) == EXIT_OK
    assert "No passkeys yet" in capsys.readouterr().out
    passkey_id = _enrolled_passkey(data_dir, capsys)
    assert main(["passkey", "list"]) == EXIT_OK
    listed = capsys.readouterr().out
    assert passkey_id in listed
    assert "active" in listed
    assert main(["passkey", "revoke", passkey_id]) == EXIT_OK  # the CLI may revoke the last one
    revoked = capsys.readouterr().out
    assert "Sessions ended: 0" in revoked
    assert "No active passkeys remain" in revoked
    assert main(["passkey", "revoke", passkey_id]) == EXIT_BROKEN
    assert "No active passkey" in capsys.readouterr().err
    assert main(["audit", "verify"]) == EXIT_OK


# -- syrion roots ------------------------------------------------------------------------------


def _root_id(output: str) -> str:
    found = re.search(r"root ([0-9a-f]{32})", output)
    assert found is not None
    return found.group(1)


def test_roots_add_list_remove(
    data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    vault = tmp_path / "vault"
    (vault / "private").mkdir(parents=True)
    assert main(["roots", "list"]) == EXIT_OK
    assert "No roots yet" in capsys.readouterr().out

    assert main(["roots", "add", str(vault)]) == EXIT_OK
    added = capsys.readouterr().out
    assert "PRIVATE" in added
    assert "passkey approval" in added
    private_id = _root_id(added)

    assert main(["roots", "add", str(vault / "private"), "--restricted"]) == EXIT_OK
    assert "even with an approval" in capsys.readouterr().out

    assert main(["roots", "list"]) == EXIT_OK
    listed = capsys.readouterr().out
    assert private_id in listed
    assert "RESTRICTED" in listed

    assert main(["roots", "list", "--json"]) == EXIT_OK
    as_json = json.loads(capsys.readouterr().out)
    assert {(r["path"], r["classification"]) for r in as_json} == {
        (str(vault.resolve()), "private"),
        (str((vault / "private").resolve()), "restricted"),
    }

    assert main(["roots", "remove", private_id]) == EXIT_OK
    assert "will fail when they run" in capsys.readouterr().out
    assert main(["roots", "list"]) == EXIT_OK
    assert private_id not in capsys.readouterr().out


def test_roots_refusals_exit_nonzero(
    data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["roots", "add", str(tmp_path / "missing")]) == EXIT_BROKEN
    assert "not_found" in capsys.readouterr().err
    data_dir.mkdir(exist_ok=True)
    assert main(["roots", "add", str(data_dir)]) == EXIT_BROKEN
    assert "runtime_data" in capsys.readouterr().err
    assert main(["roots", "remove", "0" * 32]) == EXIT_BROKEN
    assert "No active root" in capsys.readouterr().err


def test_roots_changes_are_audited(
    data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "vault").mkdir()
    assert main(["roots", "add", str(tmp_path / "vault")]) == EXIT_OK
    capsys.readouterr()
    assert main(["audit", "verify"]) == EXIT_OK
    assert "OK: 1 events" in capsys.readouterr().out


# -- syrion stop / status (SECURITY §9) ---------------------------------------------------------


def test_stop_and_status(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["status"]) == EXIT_OK
    assert "no emergency stop" in capsys.readouterr().out

    assert main(["stop", "--reason", "agent misbehaving"]) == EXIT_OK
    stopped = capsys.readouterr().out
    assert "EMERGENCY STOP engaged" in stopped
    assert "Cancelled 0" in stopped
    assert "passkey" in stopped

    assert main(["status"]) == EXIT_OK
    status = capsys.readouterr().out
    assert "STOPPED since" in status
    assert "from cli" in status
    assert "agent misbehaving" in status

    assert main(["stop"]) == EXIT_OK
    assert "Already stopped" in capsys.readouterr().out


def test_stop_lists_what_was_already_running(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from syrion_runtime.gateway import PermissionGateway, ToolRegistry
    from tests.gateway.support import READ_TOOL, FakeVerifier, propose_and_approve

    url = f"sqlite:///{(data_dir / 'syrion.db').as_posix()}"
    data_dir.mkdir()
    upgrade_to_head(url)
    engine = create_db_engine(url)
    try:
        gateway = PermissionGateway(
            engine, registry=ToolRegistry([READ_TOOL]), verifier=FakeVerifier()
        )
        running = propose_and_approve(gateway, target="C:\\Vault\\running.md")
        gateway.consume(running.approval_id, running.operation_hash, "research")
        propose_and_approve(gateway, target="C:\\Vault\\waiting.md")
    finally:
        engine.dispose()
    assert main(["stop"]) == EXIT_OK
    output = capsys.readouterr().out
    assert "Cancelled 1" in output
    assert f"{running.approval_id}  test.read  agent research" in output


def test_stop_refuses_a_bad_reason(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["stop", "--reason", "x" * 300]) == EXIT_BROKEN
    assert "Not stopped" in capsys.readouterr().err
    assert main(["status"]) == EXIT_OK
    assert "no emergency stop" in capsys.readouterr().out


def test_there_is_no_command_line_resume() -> None:
    with pytest.raises(SystemExit):
        main(["resume"])
    with pytest.raises(SystemExit):
        main(["stop", "--resume"])


def test_tray_is_windows_only(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    assert main(["tray"]) == EXIT_UNAVAILABLE
    assert "Windows only" in capsys.readouterr().err
