"""S-15: the local API rejects foreign Host and Origin headers (DNS rebinding, SECURITY §15)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from syrion_runtime.api.app import create_app
from syrion_runtime.settings import Settings


@pytest.mark.parametrize(
    "host", ["127.0.0.1:8765", "localhost:8765", "127.0.0.1", "localhost", "[::1]:8765"]
)
def test_loopback_hosts_are_accepted(client: TestClient, host: str) -> None:
    assert client.get("/api/health", headers={"host": host}).status_code == 200


@pytest.mark.parametrize(
    "host",
    ["evil.example", "evil.example:8765", "127.0.0.1.nip.io:8765", "192.168.1.10:8765", ""],
)
def test_foreign_hosts_are_rejected(client: TestClient, host: str) -> None:
    response = client.get("/api/health", headers={"host": host})
    assert response.status_code == 403
    assert response.json() == {"error": "invalid_host"}


def test_wrong_port_is_rejected(client: TestClient) -> None:
    assert client.get("/api/health", headers={"host": "127.0.0.1:9999"}).status_code == 403


def test_own_origin_is_accepted(client: TestClient) -> None:
    response = client.get("/api/health", headers={"origin": "http://127.0.0.1:8765"})
    assert response.status_code == 200


@pytest.mark.parametrize(
    "origin", ["https://evil.example", "http://localhost:3000", "null", "http://127.0.0.1:9999"]
)
def test_foreign_origins_are_rejected(client: TestClient, origin: str) -> None:
    response = client.get("/api/health", headers={"origin": origin})
    assert response.status_code == 403
    assert response.json() == {"error": "invalid_origin"}


def test_configured_dev_origin_gets_cors_headers(tmp_path: Path) -> None:
    settings = Settings(
        data_dir=tmp_path, allowed_origins=["http://localhost:3000"], website_timer=False
    )
    with TestClient(create_app(settings), base_url="http://127.0.0.1:8765") as dev_client:
        response = dev_client.get("/api/health", headers={"origin": "http://localhost:3000"})
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:3000"


def test_no_cors_headers_without_configured_origins(client: TestClient) -> None:
    response = client.get("/api/health", headers={"origin": "http://127.0.0.1:8765"})
    assert "access-control-allow-origin" not in response.headers
