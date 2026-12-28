from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from syrion_runtime import credentials
from syrion_runtime.api.app import create_app
from syrion_runtime.hardware import HardwareMonitor
from syrion_runtime.settings import Settings
from tests.hardware.fakes import FakeHardware


@pytest.fixture(autouse=True)
def hardware(monkeypatch: pytest.MonkeyPatch) -> FakeHardware:
    """Every runtime and CLI built in a test sees a fake PC with room for the default model.
    Tests change the returned object to make the PC busy or unreadable."""
    fake = FakeHardware()

    def monitor(*, disk_path: Path) -> HardwareMonitor:
        return HardwareMonitor(disk_path=disk_path, host=fake.host, gpu=fake.gpu, ttl_s=0)

    monkeypatch.setattr("syrion_runtime.llm.factory.HardwareMonitor", monitor)
    return fake


@pytest.fixture(autouse=True)
def key_store(monkeypatch: pytest.MonkeyPatch) -> credentials.MemoryKeyStore:
    """Tests never read or change the real Credential Manager: every runtime and CLI built in a
    test gets this empty in-memory store, which tests can fill."""
    store = credentials.MemoryKeyStore()
    monkeypatch.setattr(credentials, "default_key_store", lambda: store)
    return store


@pytest.fixture(autouse=True)
def secret_store(monkeypatch: pytest.MonkeyPatch) -> credentials.MemorySecretStore:
    """The same for the relay secrets (ADR-0025)."""
    store = credentials.MemorySecretStore()
    monkeypatch.setattr(credentials, "default_secret_store", lambda: store)
    return store


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    # An empty dashboard directory: API tests never depend on whether the dashboard is built.
    return Settings(
        data_dir=tmp_path / "data",
        port=8765,
        dashboard_dir=tmp_path / "no-dashboard",
        search_worker=False,
        website_timer=False,
        backup_timer=False,
        wake_listener=False,
        mail_timer=False,
        receipts_reader=False,
        calendar_timer=False,
    )


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings), base_url="http://127.0.0.1:8765") as test_client:
        yield test_client
