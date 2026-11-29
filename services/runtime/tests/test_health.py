from __future__ import annotations

from fastapi.testclient import TestClient

from syrion_runtime import __version__
from syrion_runtime.settings import Settings


def test_health_reports_ok(client: TestClient) -> None:
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": __version__, "database": "ok"}


def test_startup_creates_database(client: TestClient, settings: Settings) -> None:
    assert settings.database_path.is_file()


def test_interactive_docs_are_disabled(client: TestClient) -> None:
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404
