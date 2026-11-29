from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from syrion_runtime.api.app import create_app
from syrion_runtime.settings import Settings


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    # An empty dashboard directory: API tests never depend on whether the dashboard is built.
    return Settings(data_dir=tmp_path / "data", port=8765, dashboard_dir=tmp_path / "no-dashboard")


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings), base_url="http://127.0.0.1:8765") as test_client:
        yield test_client
