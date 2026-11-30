"""``syrion relay``: the token is kept in Credential Manager and only its hash is printed."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from pathlib import Path

import pytest

from syrion_runtime.audit import iter_events
from syrion_runtime.cli import EXIT_BROKEN, EXIT_OK, main
from syrion_runtime.credentials import MemorySecretStore
from syrion_runtime.relay_client import config as relay_config
from syrion_runtime.relay_client.crypto import b64url
from syrion_runtime.settings import get_settings
from syrion_runtime.storage.database import create_db_engine


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    path = tmp_path / "data"
    monkeypatch.setenv("SYRION_DATA_DIR", str(path))
    get_settings.cache_clear()
    yield path
    get_settings.cache_clear()


def _events() -> list[tuple[str, dict[str, object]]]:
    engine = create_db_engine(get_settings().database_url)
    try:
        with engine.connect() as connection:
            return [
                (e.type, e.data) for e in iter_events(connection) if e.type.startswith("relay.")
            ]
    finally:
        engine.dispose()


def test_setup_keeps_the_token_and_prints_only_its_hash(
    data_dir: Path, secret_store: MemorySecretStore, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["relay", "setup"]) == EXIT_OK
    secret = secret_store.get(relay_config.TOKEN_SECRET)
    assert secret is not None
    token = secret.reveal()
    assert len(token) == 32
    out = capsys.readouterr().out
    assert f"php bin/relay token {hashlib.sha256(token).hexdigest()}" in out
    assert b64url(token) not in out
    assert token.hex() not in out

    assert main(["relay", "setup"]) == EXIT_OK
    replaced = secret_store.get(relay_config.TOKEN_SECRET)
    assert replaced is not None
    assert replaced.reveal() != token
    assert "Replaced" in capsys.readouterr().out
    assert _events() == [
        ("relay.token_set", {"replaced": False}),
        ("relay.token_set", {"replaced": True}),
    ]


def test_enable_disable_and_status(
    data_dir: Path, secret_store: MemorySecretStore, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["relay", "status"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "not set up" in out
    assert "Device token: not set" in out

    assert main(["relay", "enable", "--url", "http://relay.example.com"]) == EXIT_BROKEN
    assert "https://" in capsys.readouterr().err

    assert main(["relay", "enable", "--url", "https://relay.example.com"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "Relay enabled: https://relay.example.com" in out
    assert "syrion relay setup" in out  # no token yet

    assert main(["relay", "status"]) == EXIT_OK
    assert "https://relay.example.com (enabled)" in capsys.readouterr().out

    assert main(["relay", "disable"]) == EXIT_OK
    assert "Relay disabled" in capsys.readouterr().out
    assert main(["relay", "disable"]) == EXIT_OK
    assert "was not enabled" in capsys.readouterr().out
    assert main(["relay", "status"]) == EXIT_OK
    assert "(disabled)" in capsys.readouterr().out
    assert _events() == [
        ("relay.enabled", {"url": "https://relay.example.com"}),
        ("relay.disabled", {}),
    ]


def test_devices_and_revoke_with_nothing_paired(
    data_dir: Path, secret_store: MemorySecretStore, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["relay", "devices"]) == EXIT_OK
    assert "No paired devices" in capsys.readouterr().out
    assert main(["relay", "revoke", "a" * 32]) == EXIT_BROKEN
    assert "No active device" in capsys.readouterr().err


def test_high_risk_approvals_from_a_phone_are_off_until_allowed_on_the_pc(
    data_dir: Path, secret_store: MemorySecretStore, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["relay", "status"]) == EXIT_OK
    assert "High-risk (R2) approvals from a phone: refused (PC only)" in capsys.readouterr().out
    assert main(["relay", "r2", "allow"]) == EXIT_OK
    assert main(["relay", "r2", "allow"]) == EXIT_OK  # no change, no second event
    assert main(["relay", "status"]) == EXIT_OK
    assert "High-risk (R2) approvals from a phone: allowed" in capsys.readouterr().out
    assert main(["relay", "r2", "deny"]) == EXIT_OK
    engine = create_db_engine(get_settings().database_url)
    try:
        assert relay_config.remote_r2(engine) is False
    finally:
        engine.dispose()
    assert _events() == [
        ("relay.remote_high_risk", {"allowed": True}),
        ("relay.remote_high_risk", {"allowed": False}),
    ]


def test_check_needs_a_configured_relay(
    data_dir: Path, secret_store: MemorySecretStore, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["relay", "check"]) == EXIT_BROKEN
    assert "not set up" in capsys.readouterr().err
