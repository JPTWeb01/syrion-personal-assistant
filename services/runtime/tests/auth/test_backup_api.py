"""Settings → Backups reads the backup status for a dashboard session (ADR-0052)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from syrion_runtime.api.app import create_app
from syrion_runtime.settings import Settings
from syrion_runtime.storage import backup

from .authenticator import SoftAuthenticator
from .test_api import BASE, _enroll, _login


@pytest.fixture
def api(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings), base_url=BASE) as client:
        yield client


def test_backup_status_needs_a_session(api: TestClient) -> None:
    assert api.get("/api/backup").status_code == 401


def test_backup_status(api: TestClient, settings: Settings, tmp_path: Path) -> None:
    device = SoftAuthenticator()
    _enroll(api, device)
    assert _login(api, device).status_code == 200
    body = api.get("/api/backup").json()
    assert body["folder"] is None
    assert body["stale"] is False
    assert body["newest"] is None

    engine = api.app.state.engine  # type: ignore[attr-defined]
    folder = backup.set_dir(
        engine,
        str(tmp_path / "Backups"),
        data_dir=settings.data_dir,
        roots=[],
        restrict=lambda _: None,
    )
    api.app.state.backups.run_once()  # type: ignore[attr-defined]
    body = api.get("/api/backup").json()
    assert body["folder"] == str(folder)
    assert body["folder_ok"] is True
    assert body["count"] == 1
    assert body["keep"] == 14
    assert body["every_hours"] == 24
    assert body["newest"]["manual"] is False
    assert body["last_error"] is None
